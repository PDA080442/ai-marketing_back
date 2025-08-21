# crawl/services/ai/analyzer.py
from __future__ import annotations

import re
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


def _safe_float(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except Exception:
        return default


def _join_chunks_text(chunks: List[Tuple[int, str]]) -> str:
    return "\n".join(t for _, t in chunks).strip()


def _count_cta(text: str) -> int:
    kws = [
        r"\bget started\b",
        r"\bsign up\b",
        r"\bbuy now\b",
        r"\bsubscribe\b",
        r"\btry( now)?\b",
        r"\bstart( now)?\b",
        r"\bcontact us\b",
        r"\badd to cart\b",
        r"\bsign in\b",
        # ru
        r"\bзарегистрируй(тесь|ся)\b",
        r"\bоформить заказ\b",
        r"\bкупить\b",
        r"\bначать\b",
        r"\bподписать(ся)?\b",
        r"\bузнать подробнее\b",
    ]
    c = 0
    low = text.lower()
    for p in kws:
        if re.search(p, low):
            c += 1
    return c


def _heuristic_score(
    ctx: Dict[str, Any], texts: List[str], problems: List[Dict[str, Any]]
) -> int:
    """
    «Реалистичный» балл без LLM.
    Сигналы:
      + мета (title/description/H1/H2)
      + CTA-ключи
      + длина контента
      - штрафы за проблемы (severity * weight * occurrences)
    """
    total_text = "\n".join(texts or []).strip()
    L = len(total_text)

    # База
    score = 80.0  # базовый «нормальный» уровень

    # Метаданные
    if (ctx.get("title") or "").strip():
        score += 4
    else:
        score -= 6

    if (ctx.get("description") or "").strip():
        score += 3
    else:
        score -= 3

    if (ctx.get("h1") or "").strip():
        score += 3
    else:
        score -= 5

    h2n = len(ctx.get("h2") or [])
    if h2n:
        score += min(3, h2n)  # максимум +3

    # CTA
    cta_hits = _count_cta(total_text)
    if cta_hits >= 2:
        score += 4
    elif cta_hits == 1:
        score += 2
    else:
        score -= 4

    # Длина контента
    if L < 300:
        score -= 15
    elif L < 1000:
        score -= 6
    elif L > 5000:
        score += 3  # много инфы — лёгкий плюс

    # Штрафы за проблемы
    sev_w = {"info": 1.0, "low": 3.0, "medium": 7.0, "high": 12.0, "critical": 20.0}
    penalty = 0.0
    for p in problems or []:
        s = str(p.get("severity", "medium")).lower()
        occ = int(p.get("occurrences") or 1)
        penalty += sev_w.get(s, 6.0) * min(occ, 5)
    # ограничим «ядовитость» штрафа
    penalty = min(45.0, penalty * 1.0)
    score -= penalty

    # Нормировка
    score = max(0.0, min(100.0, score))
    return int(round(score))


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
                    imp = _safe_float(x.get("impact"), 0.0)
                    eff = _safe_float(x.get("effort"), 0.5)
                    return imp / max(eff, 0.001)

                if ratio(r) > ratio(cur):
                    self.recos[key] = r

        # score — копим только когда он действительно пришёл от модели
        sc = payload.get("score", {}).get("score")
        if isinstance(sc, (int, float)) and sc != 60.0:
            # 60 часто наш дефолт — не хотим усреднять его
            self.scores.append(float(sc))

    def build(self) -> Dict[str, Any]:
        score = round(sum(self.scores) / len(self.scores), 1) if self.scores else None
        return {
            "problems": list(self.problems.values()),
            "recommendations": list(self.recos.values()),
            "score": {"score": score},  # финальная нормализация ниже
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
                "impact": _safe_float(r.get("impact"), 0.0),
                "effort": str(r.get("effort") or ""),
                "excerpt": (r.get("excerpt") or "")[:500],
            },
        )

    # Score
    val = payload.get("score", {}).get("score")
    if isinstance(val, (int, float)):
        ProblemScore.objects.update_or_create(
            snapshot=snapshot,
            defaults={"token": token_norm, "score": int(round(val))},
        )


# ---------------------------- main ----------------------------


def analyze_snapshot_full(
    snapshot_id: int, categories: List[str] | None = None
) -> Dict[str, Any]:
    """
    Полный анализ снапшота:
      - гарантируем чанки;
      - MAP по чанкам → REDUCE;
      - если LLM недоступен → используем эвристику проблем и считаем балл сами;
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
            "score": {"score": None},
        }

        # Если у ответа есть __debug со статусом != 200 (429, 5xx и т.п.) —
        # не учитываем модельный score.
        dbg = payload.get("__debug", {})
        if isinstance(dbg, dict) and int(dbg.get("status") or 200) != 200:
            payload = dict(payload)
            payload["score"] = {"score": None}

        acc.add_items(payload)

    final_payload = acc.build()

    # --- Фоллбек проблем (если пусто)
    if not final_payload.get("problems"):
        heur_problems = basic_problems(
            ctx, [_t for _, _t in chunks] or (snap.text or "")
        )
        final_payload["problems"] = heur_problems

    # --- Фоллбек рекомендаций (если пусто)
    if not final_payload.get("recommendations"):
        final_payload["recommendations"] = basic_recommendations(
            ctx, final_payload.get("problems") or []
        )

    # --- Балл: если от модели не пришло ничего годного — считаем сами
    if not isinstance(final_payload.get("score", {}).get("score"), (int, float)):
        texts = [t for _, t in chunks] or [(snap.text or "")]
        final_payload["score"] = {
            "score": _heuristic_score(ctx, texts, final_payload["problems"])
        }

    # Запись в БД
    _write_results(snap, token=token, payload=final_payload)
    return final_payload
