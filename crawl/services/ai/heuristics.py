# crawl/services/ai/heuristics.py
from __future__ import annotations
from typing import Dict, List, Union


def _mk_problem(
    pid: str,
    title: str,
    details: str,
    category: str,
    severity: str = "medium",
    excerpt: str = "",
    selector: str = "",
    occurrences: int = 1,
) -> Dict:
    return {
        "id": pid[:64],
        "title": title[:512],
        "details": details,
        "category": category,
        "severity": severity,
        "excerpt": excerpt[:500],
        "selector": selector,
        "occurrences": occurrences,
    }


_CF_MARKERS = (
    "Verifying you are human",
    "review the security of your connection",
    "Cloudflare",
)


def _to_full_text(chunks_texts: Union[List[str], str]) -> str:
    """Надёжно приводим вход к единой строке."""
    if isinstance(chunks_texts, list):
        return "\n".join(chunks_texts or []).strip()
    if isinstance(chunks_texts, str):
        return chunks_texts.strip()
    return ""


def basic_problems(ctx: Dict, chunks_texts: Union[List[str], str]) -> List[Dict]:
    """
    Минимальный набор проблем, чтобы фронт не видел пустоту.
    """
    probs: List[Dict] = []

    full = _to_full_text(chunks_texts)
    title = (ctx.get("title") or "") if isinstance(ctx, dict) else ""
    desc = ctx.get("description") or ""
    h1 = ctx.get("h1") or ""

    # 0) Страница пустая/очень короткая → плохой контент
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

    # 1) Cloudflare / bot-check → нет нормального HTML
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

    # 2) Нет явного CTA (простая эвристика по ключевым словам)
    has_cta_kw = any(
        k in full.lower()
        for k in [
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
        ]
    )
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

    # 3) Тайтл/описание: пусто/шаблонно
    if not title or title.strip().lower() in {"example domain", "home", "index"}:
        probs.append(
            _mk_problem(
                "weak-title",
                "Weak or generic title",
                "Meta title is empty or too generic. Use a descriptive, benefit-led title.",
                "SEO",
                "medium",
                excerpt=title or "",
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

    # Уберём дубликаты по (title|category)
    uniq = {}
    for p in probs:
        key = p["title"].lower().strip() + "|" + p["category"].lower().strip()
        if key not in uniq:
            uniq[key] = p
    return list(uniq.values())
