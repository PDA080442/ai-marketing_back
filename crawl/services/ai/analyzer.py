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


# ============================================================================
# Константы и преднастройки
# ============================================================================

# Порядок и веса важности проблем (используем и для дедупликации, и для штрафов)
SEVERITY_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
SEVERITY_PENALTY = {
    "info": 1.0,
    "low": 3.0,
    "medium": 7.0,
    "high": 12.0,
    "critical": 20.0,
}

# Базовые параметры расчёта score (эвристика, когда LLM не дал результата)
BASELINE_SCORE = 80.0
DEFAULT_SCORE_IF_EMPTY = 60  # отдаём 60, если данных совсем нет

# Компилируем CTA-шаблоны один раз.
CTA_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\bget started\b",
        r"\bsign up\b",
        r"\bbuy now\b",
        r"\bsubscribe\b",
        r"\btry( now)?\b",
        r"\bstart( now)?\b",
        r"\bcontact us\b",
        r"\badd to cart\b",
        r"\bsign in\b",
        # RU
        r"\bзарегистрируй(тесь|ся)\b",
        r"\bоформить заказ\b",
        r"\bкупить\b",
        r"\bначать\b",
        r"\bподписать(ся)?\b",
        r"\bузнать подробнее\b",
    ]
)


# ============================================================================
# Утилиты
# ============================================================================


def _slug16(seed: str) -> str:
    """Короткий стабильный идентификатор (исп. как внешний id)"""
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


def _safe_float(x: Any, default: float = 0.0) -> float:
    """Надёжно приводим к float, не падая на мусоре"""
    try:
        return float(x)
    except Exception:
        return default


def _count_cta(text: str) -> int:
    """Подсчёт вхождений CTA по набору предкомпилированных регэкспов"""
    return sum(1 for pat in CTA_PATTERNS if pat.search(text or ""))


def _heuristic_score(
    ctx: Dict[str, Any], texts: List[str], problems: List[Dict[str, Any]]
) -> int:
    """
    Эвристический скор страницы (fallback, когда у LLM нет валидного значения)
    Сигналы:
      + мета (title / description / H1 / H2)
      + CTA-ключи
      + длина контента
      − штрафы за обнаруженные проблемы (severity * weight * occurrences)
    """
    total_text = "\n".join(texts or []).strip()
    L = len(total_text)

    score = BASELINE_SCORE

    # Метаданные - простые бинарные сигналы
    score += 4 if (ctx.get("title") or "").strip() else -6
    score += 3 if (ctx.get("description") or "").strip() else -3
    score += 3 if (ctx.get("h1") or "").strip() else -5

    h2n = len(ctx.get("h2") or [])
    if h2n:
        score += min(3, h2n)  # максимум +3

    # CTA
    cta_hits = _count_cta(total_text)
    score += 4 if cta_hits >= 2 else (2 if cta_hits == 1 else -4)

    # Длина контента
    if L < 300:
        score -= 15
    elif L < 1000:
        score -= 6
    elif L > 5000:
        score += 3  # большой объём - условный небольшой плюс

    # Штрафы за проблемы
    penalty = 0.0
    for p in problems or []:
        sev = str(p.get("severity", "medium")).lower()
        occ = int(p.get("occurrences") or 1)
        penalty += SEVERITY_PENALTY.get(sev, SEVERITY_PENALTY["medium"]) * min(occ, 5)

    # Ограничиваем ядовитость штрафа, нормируем итог
    score = max(0.0, min(100.0, score - min(45.0, penalty)))
    return int(round(score))


# ============================================================================
# Аккумулятор результатов MAP→REDUCE
# ============================================================================


@dataclass
class Accumulator:
    """
    Схлопывает (dedupe/merge) результаты по чанкам:
        проблемы - по (title|category), берём большую severity
        рекомендации - по (title|category), берём большее impact/effort
        score - усредняем только валидные модельные значения (игнор дефолта 60)
    """

    problems: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    recos: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    scores: List[float] = field(default_factory=list)

    def add_items(self, payload: Dict[str, Any]) -> None:
        # Проблемы
        for p in payload.get("problems") or []:
            key = (p.get("title", "") + "|" + p.get("category", "")).lower().strip()
            cur = self.problems.get(key)
            if not cur:
                self.problems[key] = p
            else:
                cur_rank = SEVERITY_ORDER.get(
                    str(cur.get("severity", "medium")).lower(), 2
                )
                new_rank = SEVERITY_ORDER.get(
                    str(p.get("severity", "medium")).lower(), 2
                )
                if new_rank > cur_rank:  # берём более серьёзную проблему
                    self.problems[key] = p

        # Рекомендации
        for r in payload.get("recommendations") or []:
            key = (r.get("title", "") + "|" + r.get("category", "")).lower().strip()
            cur = self.recos.get(key)
            if not cur:
                self.recos[key] = r
            else:

                def ratio(x: Dict[str, Any]) -> float:
                    return _safe_float(x.get("impact"), 0.0) / max(
                        _safe_float(x.get("effort"), 0.5), 0.001
                    )

                if ratio(r) > ratio(cur):
                    self.recos[key] = r

        # Score - копим только «настоящие» значения от модели
        sc = payload.get("score", {}).get("score")
        if isinstance(sc, (int, float)) and sc != DEFAULT_SCORE_IF_EMPTY:
            self.scores.append(float(sc))

    def build(self) -> Dict[str, Any]:
        score = round(sum(self.scores) / len(self.scores), 1) if self.scores else None
        return {
            "problems": list(self.problems.values()),
            "recommendations": list(self.recos.values()),
            "score": {"score": score},  # финальную подстановку сделаем позже
        }


# ============================================================================
# Извлечение контекста/текста + вызов модели
# ============================================================================


def _collect_site_ctx(snapshot: PageSnapshot) -> Dict[str, Any]:
    """Извлекаем компактный контекст сайта из snapshot.meta"""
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
    """Возвращает пары (index, content) всех текстовых чанков снапшота по порядку"""
    qs = PageTextChunk.objects.filter(snapshot=snapshot).order_by("index")
    return [(c.index, c.content) for c in qs]


def _call_model(messages: List[dict]) -> Dict[str, Any]:
    """
    Тонкая обёртка над клиентом: chat_json уже делает устойчивый разбор и возвращает словарь
    """
    return chat_json(messages)


# ============================================================================
# Запись результатов в БД
# ============================================================================


@transaction.atomic
def _write_results(snapshot: PageSnapshot, token: str, payload: Dict[str, Any]) -> None:
    """Сохраняем Problems / Recommendations / Score для снапшота"""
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


# ============================================================================
# Основной пайплайн анализа
# ============================================================================


def analyze_snapshot_full(
    snapshot_id: int, categories: List[str] | None = None
) -> Dict[str, Any]:
    """
    Полный анализ одного снапшота:
      1) Гарантируем чанки (если пусто — создаём из snapshot.text)
      2) MAP по чанкам: LLM получает заголовок и конкретный чанк
      3) REDUCE: схлопываем проблемы/рекомендации + усредняем score
      4) Фоллбеки: если LLM молчит -> базовые проблемы/рекомендации + эвристический score
      5) Пишем всё в БД
    """
    snap = PageSnapshot.objects.select_related("job__scan").get(id=snapshot_id)

    # Токен берём из Scan; в БД храним без дефисов
    scan = getattr(snap.job, "scan", None)
    token = str(getattr(scan, "token", "") or "")

    # Шаг 1: гарантируем чанки
    num = ensure_chunks_for_snapshot(
        snap, max_tokens=1200, min_tokens=300, overlap_sentences=1
    )
    if num == 0:
        # Fallback: один чанк из всего текста
        PageTextChunk.objects.update_or_create(
            snapshot=snap,
            index=0,
            defaults={"content": (snap.text or "").strip()},
        )

    # Подготовка контекста и системного промпта
    ctx = _collect_site_ctx(snap)
    messages = build_header_message(ctx, categories=categories or CATEGORIES)

    # Шаг 2-3: MAP -> REDUCE
    acc = Accumulator()
    chunks = _all_chunks(snap)
    for i, text in chunks:
        msgs = messages + [build_chunk_message(i, text)]
        payload = _call_model(msgs) or {
            "problems": [],
            "recommendations": [],
            "score": {"score": None},
        }

        # Если в отладке видим ошибку ответа (429/5xx) - игнорируем модельный score
        dbg = payload.get("__debug", {})
        if isinstance(dbg, dict) and int(dbg.get("status") or 200) != 200:
            payload = dict(payload)
            payload["score"] = {"score": None}

        acc.add_items(payload)

    final_payload = acc.build()

    # Шаг 4a: фоллбек проблем - если пусто, применяем простые эвристики
    if not final_payload.get("problems"):
        chunk_texts: List[str] = [t for _, t in chunks]
        if not chunk_texts:
            chunk_texts = [snap.text or ""]
        final_payload["problems"] = basic_problems(ctx, chunk_texts)

    # Шаг 4b: фоллбек рекомендаций - если пусто, строим из проблем/контекста
    if not final_payload.get("recommendations"):
        final_payload["recommendations"] = basic_recommendations(
            ctx, final_payload.get("problems") or []
        )

    # Шаг 4c: фоллбек score - если у модели нет валидного числа, считаем сами
    if not isinstance(final_payload.get("score", {}).get("score"), (int, float)):
        texts_for_score = [t for _, t in chunks] or [snap.text or ""]
        final_payload["score"] = {
            "score": _heuristic_score(ctx, texts_for_score, final_payload["problems"])
        }

    # Шаг 5: запись в БД
    _write_results(snap, token=token, payload=final_payload)
    return final_payload
