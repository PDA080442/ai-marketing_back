"""
Эвристики для случаев, когда LLM дал пустой/ошибочный ответ
или когда нужно быстро подлить базовые проблемы/рекомендации

Важно:
    Не меняем внешний контракт функций
    Все структуры данных нормализованы под сериализацию в БД (ограничения длин и т.п.)
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence
from collections import defaultdict


# ============================================================================
# Вспомогательные конструкторы/константы
# ============================================================================


def _mk_problem(
    pid: str,
    title: str,
    details: str,
    category: str,
    severity: str = "medium",
    excerpt: str = "",
    selector: str = "",
    occurrences: int = 1,
) -> Dict[str, Any]:
    """
    Унифицированный конструктор проблемы с обрезанием полей до безопасных длин
    """
    return {
        "id": pid[:64],
        "title": title[:512],
        "details": details,
        "category": category,
        "severity": severity,
        "excerpt": (excerpt or "")[:500],
        "selector": selector,
        "occurrences": int(occurrences or 1),
    }


# Признаки защитной страницы вместо нормального HTML (Cloudflare и т.п.)
_CF_MARKERS: tuple[str, ...] = (
    "Verifying you are human",
    "review the security of your connection",
    "Cloudflare",
)

# Набор простых CTA-маркеров, по которым проверяем отсутствие явной кнопки/призыва
_CTA_KWS: tuple[str, ...] = (
    "sign up",
    "sign in",
    "start",
    "get started",
    "buy",
    "add to cart",
    "subscribe",
    "try",
    "create account",
    "start exploring",
)

# Типовой слабый заголовок страницы
_GENERIC_TITLES = {"example domain", "home", "index"}


# ============================================================================
# ПРОБЛЕМЫ (эвристики)
# ============================================================================


def basic_problems(
    ctx: Dict[str, Any], full_text_or_chunks: str | Sequence[str]
) -> List[Dict[str, Any]]:
    """
    Минимальный набор проблем, чтобы фронт не видел пустоту
    Принимает либо строку (весь текст), либо список чанков

    Возвращает список нормализованных проблем
    """
    # Собираем цельный текст
    if isinstance(full_text_or_chunks, (list, tuple)):
        full = "\n".join(x for x in full_text_or_chunks if x).strip()
    else:
        full = (full_text_or_chunks or "").strip()

    probs: List[Dict[str, Any]] = []

    # Безопасно достаём ключи из контекста
    if isinstance(ctx, dict):
        title = (ctx.get("title") or "").strip()
        desc = (ctx.get("description") or "").strip()
        h1 = (ctx.get("h1") or "").strip()
    else:
        title = desc = h1 = ""

    # 0) Страница пустая/короткая
    if len(full) < 100:
        probs.append(
            _mk_problem(
                "thin-content",
                "Thin or missing on-page content",
                "Very little text detected on the page. Add clear value proposition and supporting copy.",
                "Content",
                "high",
                excerpt=full[:200],
            )
        )

    # 1) Cloudflare / bot-check
    if any(m in full for m in _CF_MARKERS):
        probs.append(
            _mk_problem(
                "bot-check-blocks-content",
                "Bot protection blocks content",
                "The page shows a bot check / interstitial. Server-side rendering or allowlisting needed for crawlers.",
                "Performance",
                "critical",
                excerpt=full[:200],
            )
        )

    # 2) Нет явного CTA
    full_low = full.lower()
    has_cta_kw = any(k in full_low for k in _CTA_KWS)
    if not has_cta_kw and len(full) >= 100:
        probs.append(
            _mk_problem(
                "missing-primary-cta",
                "Missing primary call-to-action",
                "No clear primary CTA detected (e.g., 'Sign up', 'Get started'). Add one prominent primary action.",
                "CTA",
                "high",
            )
        )

    # 3) Слабые метаданные (title/description)
    if not title or title.lower() in _GENERIC_TITLES:
        probs.append(
            _mk_problem(
                "weak-title",
                "Weak or generic title",
                "Meta title is empty or too generic. Use a descriptive, benefit-led title.",
                "SEO",
                "medium",
                excerpt=title,
            )
        )

    if not desc:
        probs.append(
            _mk_problem(
                "missing-description",
                "Missing meta description",
                "No meta description detected. Add a concise, benefit-led description (140–160 chars).",
                "SEO",
                "low",
            )
        )

    # 4) Нет H1
    if not h1:
        probs.append(
            _mk_problem(
                "missing-h1",
                "Missing H1 heading",
                "No H1 detected in metadata. Ensure a single, clear H1 with the value proposition.",
                "Headings",
                "medium",
            )
        )

    # Дедуп по (title|category), чтобы не плодить похожие карточки
    seen: set[str] = set()
    uniq: List[Dict[str, Any]] = []
    for p in probs:
        key = f"{p['title'].lower().strip()}|{p['category'].lower().strip()}"
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    return uniq


# ============================================================================
# РЕКОМЕНДАЦИИ (эвристики)
# ============================================================================


def _prio_from_sev(sev: str) -> str:
    """
    Маппинг severity → priority (строкой).
    Стараемся сохранять семантику «как есть».
    """
    m = {
        "critical": "critical",
        "high": "high",
        "medium": "medium",
        "low": "low",
        "info": "info",
    }
    return m.get((sev or "medium").lower(), "medium")


def _impact_from_sev(sev: str) -> float:
    """Грубая оценка impact по severity (0.2..1.0)"""
    m = {"critical": 1.0, "high": 0.8, "medium": 0.6, "low": 0.4, "info": 0.2}
    return float(m.get((sev or "medium").lower(), 0.6))


def basic_recommendations(
    ctx: Dict[str, Any], problems: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """
    Быстро строим понятные «с чего начать» рекомендации на базе проблем
    Схема рекомендации:
        { id, title, details, category, priority, impact, effort, excerpt }
    """
    recs: List[Dict[str, Any]] = []

    def add(
        pid: str,
        title: str,
        details: str,
        category: str,
        sev: str,
        effort: str = "low",
        excerpt: str = "",
    ) -> None:
        recs.append(
            {
                "id": pid[:64],
                "title": title[:512],
                "details": details,
                "category": category,
                "priority": _prio_from_sev(sev),
                "impact": _impact_from_sev(sev),
                "effort": effort,  # строка (в модели — тоже str)
                "excerpt": (excerpt or "")[:500],
            }
        )

    # Группируем проблемы по категориям для простых «одна ключевая рекомендация на категорию»
    by_cat: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in problems or []:
        by_cat[(p.get("category") or "CRO").strip() or "CRO"].append(p)

    # CTA
    for p in by_cat.get("CTA", []):
        add(
            "reco-primary-cta",
            "Add a clear, prominent primary CTA",
            "Place a single primary CTA above the fold with an action label (e.g., “Get started”). Use strong contrast and a roomy hit area.",
            "CTA",
            p.get("severity") or "high",
            effort="low",
            excerpt=p.get("excerpt") or "",
        )
        break  # одной рекомендации по категории достаточно

    # Headings
    for p in by_cat.get("Headings", []):
        add(
            "reco-h1",
            "Introduce a single, meaningful H1",
            "Add one H1 that states the value proposition. Keep it short (≤60 chars) and scannable.",
            "Headings",
            p.get("severity") or "medium",
            effort="low",
            excerpt=p.get("excerpt") or "",
        )
        break

    # SEO
    for p in by_cat.get("SEO", []):
        add(
            "reco-meta",
            "Fix meta title & description",
            "Write a benefit-led title (≤60 chars) and a 150–160 char description; include primary keyword naturally.",
            "SEO",
            p.get("severity") or "medium",
            effort="low",
            excerpt=p.get("excerpt") or "",
        )
        break

    # Accessibility
    for p in by_cat.get("Accessibility", []):
        add(
            "reco-alt-contrast",
            "Add alt text and check contrast",
            "Provide alt text for all key images/icons. Ensure button/text contrast passes WCAG AA.",
            "Accessibility",
            p.get("severity") or "medium",
            effort="low",
            excerpt=p.get("excerpt") or "",
        )
        break

    # Performance
    for p in by_cat.get("Performance", []):
        add(
            "reco-perf",
            "Trim blocking assets & lazy-load media",
            "Compress images (WebP/AVIF), defer non-critical JS, enable HTTP caching, and lazy-load offscreen media.",
            "Performance",
            p.get("severity") or "high",
            effort="medium",
            excerpt=p.get("excerpt") or "",
        )
        break

    # Copy
    for p in by_cat.get("Copy", []):
        add(
            "reco-hero-copy",
            "Tighten hero copy and highlight benefits",
            "Reduce hero copy to 1–2 short lines and add a 3-bullet benefit list near the CTA.",
            "Copy",
            p.get("severity") or "medium",
            effort="low",
            excerpt=p.get("excerpt") or "",
        )
        break

    # CRO (всегда полезная общая рекомендация)
    add(
        "reco-abtest-cta",
        "A/B test CTA label and placement",
        "Run a simple A/B test on CTA wording and above-the-fold placement to validate conversion uplift.",
        "CRO",
        "medium",
        effort="low",
    )

    # Дедуп по (title|category)
    seen: set[str] = set()
    uniq: List[Dict[str, Any]] = []
    for r in recs:
        key = f"{r['title'].lower().strip()}|{r['category'].lower().strip()}"
        if key not in seen:
            seen.add(key)
            uniq.append(r)
    return uniq
