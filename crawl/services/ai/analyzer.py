# crawl/services/ai/analyzer.py
from __future__ import annotations
import json, hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple
from django.db import transaction
from crawl.models import (
    PageSnapshot,
    Problem,
    ProblemScore,
    Recommendation,
    PageTextChunk,
)
from .mistral_client import MistralClient
from .prompts import build_header_message, build_chunk_message, CATEGORIES
from crawl.services.text.chunk_store import ensure_chunks_for_snapshot
from crawl.models import PageTextChunk
from crawl.services.ai.mistral_client import chat_json


def analyze_snapshot_full(snapshot_id: int) -> None:
    ...
    snapshot = PageSnapshot.objects.get(pk=snapshot_id)

    # 1) гарантируем чанки
    num = ensure_chunks_for_snapshot(
        snapshot,
        max_tokens=1200,  # подбирается под модель/порог
        min_tokens=300,
        overlap_sentences=1,  # 0..2 — в зависимости от разрыва тем
    )
    if num == 0:
        # запасной 1-чанк из всего текста
        PageTextChunk.objects.update_or_create(
            snapshot=snapshot, index=0, defaults={"text": (snapshot.text or "").strip()}
        )

    # 2) дальше — обычная MAP → REDUCE логика по PageTextChunk
    chunks = PageTextChunk.objects.filter(snapshot=snapshot).order_by("index")


def _slug16(seed: str) -> str:
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


def _parse_json(s: str) -> Dict[str, Any]:
    start = s.find("{")
    end = s.rfind("}")
    data = s[start : end + 1] if start != -1 and end != -1 else s
    return json.loads(data)


@dataclass
class Accumulator:
    problems: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    recos: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    scores: List[float] = field(default_factory=list)

    def add_items(self, payload: Dict[str, Any]):
        for p in payload.get("problems") or []:
            key = (p.get("title", "") + "|" + p.get("category", "")).lower().strip()
            cur = self.problems.get(key)
            if not cur:
                self.problems[key] = p
            else:
                # Повышаем severity при конфликте (critical > ... > info)
                order = ["info", "low", "medium", "high", "critical"]
                if order.index(p.get("severity", "medium")) > order.index(
                    cur.get("severity", "medium")
                ):
                    self.problems[key] = p
        for r in payload.get("recommendations") or []:
            key = (r.get("title", "") + "|" + r.get("category", "")).lower().strip()
            cur = self.recos.get(key)
            if not cur:
                self.recos[key] = r
            else:
                # Берём вариант с большим impact - effort ratio
                def ratio(x):
                    try:
                        imp = float(x.get("impact") or 0)
                        eff = float(x.get("effort") or 0.001)
                        return imp / eff
                    except Exception:
                        return 0.0

                if ratio(r) > ratio(cur):
                    self.recos[key] = r
        sc = payload.get("score", {}).get("score")
        if isinstance(sc, (int, float)):
            self.scores.append(float(sc))

    def build(self) -> Dict[str, Any]:
        score = round(sum(self.scores) / len(self.scores), 1) if self.scores else None
        return {
            "problems": list(self.problems.values()),
            "recommendations": list(self.recos.values()),
            "score": {"score": score if score is not None else 60.0},
        }


def _collect_site_ctx(snapshot: PageSnapshot) -> Dict[str, Any]:
    meta = snapshot.meta or {}
    h2 = meta.get("h2") or []
    if isinstance(h2, str):
        h2 = [h2]
    return {
        "url": snapshot.final_url or snapshot.url,
        "title": meta.get("title"),
        "description": meta.get("description"),
        "h1": (meta.get("h1") or "")[:200],
        "h2": [str(x) for x in h2],
        "meta": meta,
        "viewport": snapshot.viewport or {},
    }


def _all_chunks(snapshot: PageSnapshot) -> List[Tuple[int, str]]:
    # ВАЖНО: без усечений — возвращаем весь текст каждого чанка
    qs = PageTextChunk.objects.filter(snapshot=snapshot).order_by("index")
    return [(c.index, c.content) for c in qs]


def _call_model(messages: List[dict]) -> Dict[str, Any]:
    # chat_json сам возвращает dict с keys: problems, recommendations, score
    return chat_json(messages)


@transaction.atomic
def _write_results(snapshot: PageSnapshot, token: str, payload: Dict[str, Any]) -> None:
    # Проблемы
    for p in payload.get("problems") or []:
        ext_id = (p.get("id") or _slug16(p.get("title", "") + p.get("category", "")))[
            :64
        ]
        Problem.objects.update_or_create(
            snapshot=snapshot,
            token=token,
            ext_id=ext_id,
            defaults={
                "title": (p.get("title") or "")[:512],
                "details": p.get("details") or "",
                "category": p.get("category") or "CRO",
                "severity": p.get("severity") or "medium",
                "selector": p.get("selector") or "",
                "occurrences": int(p.get("occurrences") or 1),
                "excerpt": (p.get("excerpt") or "")[:500],
            },
        )

    # Рекомендации
    for r in payload.get("recommendations") or []:
        ext_id = (r.get("id") or _slug16(r.get("title", "") + r.get("category", "")))[
            :64
        ]
        Recommendation.objects.update_or_create(
            snapshot=snapshot,
            token=token,
            ext_id=ext_id,
            defaults={
                "title": (r.get("title") or "")[:512],
                "details": r.get("details") or "",
                "category": r.get("category") or "CRO",
                "priority": r.get("priority") or "medium",
                "impact": float(r.get("impact") or 0.0),
                "effort": str(r.get("effort") or ""),  # CharField
                "excerpt": (r.get("excerpt") or "")[:500],
            },
        )

    # Score
    val = payload.get("score", {}).get("score")
    if isinstance(val, (int, float)):
        ProblemScore.objects.update_or_create(
            snapshot=snapshot,
            token=token,
            defaults={"score": int(val)},
        )


def analyze_snapshot_full(
    snapshot_id: int, categories: List[str] | None = None
) -> Dict[str, Any]:
    snap = PageSnapshot.objects.select_related("job").get(id=snapshot_id)
    token = getattr(getattr(snap, "job", None), "scan", None).token
    token = token.hex if hasattr(token, "hex") else str(token)

    ctx = _collect_site_ctx(snap)
    messages = build_header_message(ctx, categories=categories or CATEGORIES)

    acc = Accumulator()
    # MAP: каждый чанк — отдельный вызов, без усечений
    for i, text in _all_chunks(snap):
        msgs = messages + [build_chunk_message(i, text)]
        payload = _call_model(msgs) or {
            "problems": [],
            "recommendations": [],
            "score": {"score": 60.0},
        }
        acc.add_items(payload)

    # REDUCE: агрегируем и пишем
    final_payload = acc.build()
    _write_results(snap, token=token, payload=final_payload)
    return final_payload
