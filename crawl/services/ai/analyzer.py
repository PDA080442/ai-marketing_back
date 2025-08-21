# crawl/services/ai/analyzer.py
from __future__ import annotations

import hashlib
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
from .heuristics import basic_problems, basic_recommendations


# ---------------------------- utils ----------------------------


def _slug16(seed: str) -> str:
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


def _score_from_problems(problems: List[Dict[str, Any]]) -> int:
    """
    Детерминированный расчёт CRO-оценки из списка проблем.
    Простая модель штрафов по severity + учёт occurrences (с мягким ростом).
    """
    # Базово 100, снимаем штрафы.
    penalties = {
        "critical": 22,
        "high": 12,
        "medium": 6,
        "low": 2,
        "info": 0,
    }
    score = 100.0
    for p in problems or []:
        sev = str(p.get("severity") or "medium").lower()
        occ = p.get("occurrences")
        try:
            occ = int(occ) if occ is not None else 1
        except Exception:
            occ = 1
        occ = max(1, min(occ, 10))  # ограничим от выбросов
        base_penalty = penalties.get(sev, 6)
        # мягкая функция усиления штрафа по повторяемости
        mult = 1.0 + 0.35 * (occ - 1) ** 0.6
        score -= base_penalty * mult
    return max(1, min(100, round(score)))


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

        # recommendations
        for r in payload.get("recommendations") or []:
            key = (r.get("title", "") + "|" + r.get("category", "")).lower().strip()
            cur = self.recos.get(key)
            if not cur:
                self.recos[key] = r
            else:

                def ratio(x: Dict[str, Any]) -> float:
                    try:
                        imp = float(x.get("impact") or 0)
                        # effort может быть строкой уровня "low/medium/high" — защитимся:
                        eff_raw = x.get("effort")
                        if isinstance(eff_raw, (int, float)) or (
                            isinstance(eff_raw, str)
                            and eff_raw.replace(".", "", 1).isdigit()
                        ):
                            eff = float(eff_raw)
                        else:
                            eff = 0.5
                        return imp / max(eff, 0.001)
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
    qs = PageTextChunk.objects.filter(snapshot=snapshot).order_by("index")
    return [(c.index, c.content) for c in qs]


def _call_model(messages: List[dict]) -> Dict[str, Any]:
    # chat_json оборачивает запрос к OpenRouter (Mistral) и отдаёт JSON
    return chat_json(messages)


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

    # Recommendations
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

    # Score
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
      - фоллбек-эвристики, если LLM дал пустые проблемы/рекомендации;
      - детерминированный score по проблемам, если у LLM нет / он дефолтный;
      - запись результатов (token нормализуется при записи).
    """
    snap = PageSnapshot.objects.select_related("job__scan").get(id=snapshot_id)

    # Токен берём из Scan; фронт шлёт с дефисами, в БД пишем без дефисов.
    scan = getattr(snap.job, "scan", None)
    token = str(getattr(scan, "token", "") or "")

    # Гарантируем чанки
    num = ensure_chunks_for_snapshot(
        snap, max_tokens=1200, min_tokens=300, overlap_sentences=1
    )
    if num == 0:
        PageTextChunk.objects.update_or_create(
            snapshot=snap,
            index=0,
            defaults={"content": (snap.text or "").strip()},
        )

    # Контекст + базовые сообщения
    ctx = _collect_site_ctx(snap)
    messages = build_header_message(ctx, categories=categories or CATEGORIES)

    # MAP → REDUCE
    acc = Accumulator()
    chunks = _all_chunks(snap)
    for i, text in chunks:
        msgs = messages + [build_chunk_message(i, text)]
        payload = _call_model(msgs) or {
            "problems": [],
            "recommendations": [],
            "score": {"score": 60.0},
        }
        acc.add_items(payload)

    final_payload = acc.build()

    # --- Фоллбек проблем (если пусто)
    if not final_payload.get("problems"):
        heur_problems = basic_problems(ctx, [t for _, t in chunks] or (snap.text or ""))
        final_payload["problems"] = heur_problems

    # --- Фоллбек рекомендаций (если пусто)
    if not final_payload.get("recommendations"):
        final_payload["recommendations"] = basic_recommendations(
            ctx, final_payload.get("problems") or []
        )

    # --- Реальный score: если у модели нет/дефолт 60 → считаем по проблемам
    llm_score = final_payload.get("score", {}).get("score")
    if not isinstance(llm_score, (int, float)) or int(llm_score) == 60:
        final_payload["score"] = {
            "score": _score_from_problems(final_payload["problems"])
        }

    # Запись в БД
    _write_results(snap, token=token, payload=final_payload)
    return final_payload
