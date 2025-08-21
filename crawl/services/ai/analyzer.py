# crawl/services/ai/analyzer.py
from __future__ import annotations

import hashlib
import logging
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
from .prompts import build_header_message, build_chunk_message, CATEGORIES
from crawl.services.text.chunk_store import ensure_chunks_for_snapshot
from crawl.services.ai.mistral_client import chat_json
from .heuristics import basic_problems

log = logging.getLogger(__name__)

# ---------------------------- utils ----------------------------


def _slug16(seed: str) -> str:
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


@dataclass
class Accumulator:
    problems: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    recos: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    scores: List[float] = field(default_factory=list)

    def add_items(self, payload: Dict[str, Any]) -> None:
        # problems
        for p in payload.get("problems") or []:
            key = (p.get("title", "") + "|" + p.get("category", "")).lower().strip()
            cur = self.problems.get(key)
            if not cur:
                self.problems[key] = p
            else:
                order = ["info", "low", "medium", "high", "critical"]
                if order.index(p.get("severity", "medium")) > order.index(
                    cur.get("severity", "medium")
                ):
                    self.problems[key] = p

        # recommendations (оставим сбор — фронту сейчас не критично)
        for r in payload.get("recommendations") or []:
            key = (r.get("title", "") + "|" + r.get("category", "")).lower().strip()
            cur = self.recos.get(key)
            if not cur:
                self.recos[key] = r
            else:

                def ratio(x: Dict[str, Any]) -> float:
                    try:
                        imp = float(x.get("impact") or 0)
                        eff = float(x.get("effort") or 0.001)
                        return imp / eff
                    except Exception:
                        return 0.0

                if ratio(r) > ratio(cur):
                    self.recos[key] = r

        # score
        sc = payload.get("score", {}).get("score")
        if isinstance(sc, (int, float)):
            self.scores.append(float(sc))

    def build(self) -> Dict[str, Any]:
        score = round(sum(self.scores) / len(self.scores), 1) if self.scores else None
        return {
            "problems": list(self.problems.values()),
            "recommendations": list(self.recos.values()),
            # важное: не фиксируем 60 здесь — пусть будет None, а потом посчитаем эвристически
            "score": {"score": score},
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
    qs = PageTextChunk.objects.filter(snapshot=snapshot).order_by("index")
    return [(c.index, c.content) for c in qs]


def _call_model(messages: List[dict]) -> Dict[str, Any]:
    """
    Безопасный вызов LLM: любые ошибки/429/кривой JSON -> пустой payload.
    (Важно не возвращать здесь {score:60}, чтобы не «прибивать» среднее к 60.)
    """
    try:
        resp = chat_json(
            messages
        )  # ожидаем dict с keys: problems, recommendations, score
        return resp if isinstance(resp, dict) else {}
    except Exception as e:
        log.warning("LLM error in _call_model: %s. Falling back to empty payload.", e)
        return {}


def _apply_heuristics(
    ctx: Dict[str, Any], chunks_texts: List[str]
) -> List[Dict[str, Any]]:
    """
    Фоллбек, когда LLM вернул пусто/упал: отдаём базовые проблемы.
    """
    full_text = "\n".join(chunks_texts).strip()
    try:
        # совместимо с сигнатурой basic_problems(ctx, chunks_texts)
        probs = basic_problems(ctx, [full_text])
    except TypeError:
        try:
            probs = basic_problems(ctx, full_text)  # type: ignore[arg-type]
        except Exception:
            probs = []
    except Exception:
        probs = []

    normed: List[Dict[str, Any]] = []
    for p in probs or []:
        normed.append(
            {
                "id": (
                    p.get("id") or _slug16(p.get("title", "") + p.get("category", ""))
                )[:64],
                "title": (p.get("title") or "")[:512],
                "details": p.get("details") or "",
                "category": p.get("category") or "CRO",
                "severity": p.get("severity") or "medium",
                "selector": p.get("selector") or "",
                "occurrences": int(p.get("occurrences") or 1),
                "excerpt": (p.get("excerpt") or "")[:500],
            }
        )
    return normed


def _heuristic_score(problems: List[Dict[str, Any]]) -> int:
    """
    Простой эвристический скор от тяжести проблем.
    Чем тяжелее и их больше — тем ниже балл.
    """
    weight = {"critical": 30, "high": 20, "medium": 10, "low": 5, "info": 0}
    penalty = 0
    for p in problems or []:
        sev = str(p.get("severity", "medium")).lower()
        occ = int(p.get("occurrences") or 1)
        penalty += weight.get(sev, 10) * max(
            1, min(occ, 5)
        )  # ограничим вклад occurrence
    score = max(0, min(100, 100 - penalty))
    return int(score)


# ---------------------------- write ----------------------------


@transaction.atomic
def _write_results(snapshot: PageSnapshot, token: str, payload: Dict[str, Any]) -> None:
    token_norm = (token or "").replace("-", "")

    # Problems
    for p in payload.get("problems") or []:
        ext_id = (p.get("id") or _slug16(p.get("title", "") + p.get("category", "")))[
            :64
        ]
        Problem.objects.update_or_create(
            snapshot=snapshot,
            token=token_norm,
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

    # Recommendations (не критично сейчас, но пусть пишутся)
    for r in payload.get("recommendations") or []:
        ext_id = (r.get("id") or _slug16(r.get("title", "") + r.get("category", "")))[
            :64
        ]
        Recommendation.objects.update_or_create(
            snapshot=snapshot,
            token=token_norm,
            ext_id=ext_id,
            defaults={
                "title": (r.get("title") or "")[:512],
                "details": r.get("details") or "",
                "category": r.get("category") or "CRO",
                "priority": r.get("priority") or "medium",
                "impact": float(r.get("impact") or 0.0),
                "effort": str(r.get("effort") or ""),
                "excerpt": (r.get("excerpt") or "")[:500],
            },
        )

    # Score (unique по snapshot)
    val = payload.get("score", {}).get("score")
    if isinstance(val, (int, float)):
        ProblemScore.objects.update_or_create(
            snapshot=snapshot,
            defaults={"token": token_norm, "score": int(val)},
        )


# ---------------------------- main ----------------------------


def analyze_snapshot_full(
    snapshot_id: int, categories: List[str] | None = None
) -> Dict[str, Any]:
    """
    Полный анализ снапшота:
      - гарантируем чанки;
      - MAP по чанкам → REDUCE;
      - безопасный вызов LLM;
      - фоллбек-эвристики, если пусто;
      - считаем «живой» score (а не 60 по умолчанию);
      - запись результатов.
    """
    snap = PageSnapshot.objects.select_related("job__scan").get(id=snapshot_id)

    # токен из Scan; фронт может слать с дефисами, мы пишем без
    scan = getattr(snap.job, "scan", None)
    token = str(getattr(scan, "token", "") or "")

    # Чанки
    num = ensure_chunks_for_snapshot(
        snap, max_tokens=1200, min_tokens=300, overlap_sentences=1
    )
    if num == 0:
        PageTextChunk.objects.update_or_create(
            snapshot=snap, index=0, defaults={"content": (snap.text or "").strip()}
        )

    ctx = _collect_site_ctx(snap)
    messages = build_header_message(ctx, categories=categories or CATEGORIES)

    acc = Accumulator()
    chunks = _all_chunks(snap)
    log.warning("[ANALYZE] snapshot=%s chunks=%d", snap.id, len(chunks))

    # MAP → REDUCE
    for i, text in chunks:
        msgs = messages + [build_chunk_message(i, text)]
        payload = _call_model(msgs)  # всегда dict, даже при ошибках LLM
        acc.add_items(payload)

    final_payload = acc.build()

    # Если проблем нет — добавим эвристики (например, при 429)
    if not final_payload.get("problems"):
        heur = _apply_heuristics(ctx, [t for _, t in chunks])
        if heur:
            final_payload["problems"] = heur

    # «Живой» score: если LLM не дал валидного числа — считаем по проблемам
    sc = final_payload.get("score", {}).get("score")
    if not isinstance(sc, (int, float)):
        sc = _heuristic_score(final_payload.get("problems") or [])
        final_payload["score"] = {"score": sc}

    _write_results(snap, token=token, payload=final_payload)
    log.warning(
        "[WRITE] snapshot=%s problems=%d score=%s",
        snap.id,
        len(final_payload.get("problems") or []),
        final_payload.get("score", {}).get("score"),
    )
    return final_payload
