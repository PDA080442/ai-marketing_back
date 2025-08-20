# crawl/services/ai/prompts.py
from __future__ import annotations
from typing import Dict, List, Literal, TypedDict

RecommendationPriority = Literal["critical", "high", "medium", "low", "info"]
ProblemSeverity = Literal["critical", "high", "medium", "low", "info"]

CATEGORIES = [
    "CRO",
    "CTA",
    "Headings",
    "Copy",
    "VisualHierarchy",
    "UX",
    "SEO",
    "Performance",
    "Accessibility",
]


class SiteContext(TypedDict):
    url: str
    title: str | None
    description: str | None
    h1: str | None
    h2: List[str]
    meta: dict
    viewport: dict


SYSTEM_PROMPT = (
    "You are a senior CRO specialist. Analyze webpages and output STRICT JSON only. "
    "When pointing to text evidence, always include the exact chunk index and character range. "
    "Return ONLY raw JSON. No code fences, no markdown, no explanations."
)

RECOMMENDATION_ITEM_SCHEMA = {
    "id": "string (slug/uuid-like, <= 64 chars)",
    "title": "string (<= 512)",
    "details": "string (actionable, 1–3 bullet-like suggestions in plain text)",
    "category": f"one of {CATEGORIES}",
    "priority": 'one of ["critical","high","medium","low","info"]',
    "impact": "number 0..1 (nullable)",
    "effort": "number 0..1 (nullable)",
    "excerpt": "string",
    "evidence": {"chunk": "int", "start": "int", "end": "int"},
}

PROBLEM_ITEM_SCHEMA = {
    "id": "string (slug/uuid-like, <= 64 chars)",
    "title": "string (<= 512)",
    "details": "string (what’s wrong & why it hurts CRO)",
    "category": f"one of {CATEGORIES}",
    "severity": 'one of ["critical","high","medium","low","info"]',
    "excerpt": "string",
    "evidence": {"chunk": "int", "start": "int", "end": "int"},
}


def _schema_block() -> str:
    return (
        "Output MUST be a JSON object with EXACTLY these keys:\n"
        "{\n"
        '  "problems": [ PROBLEM_ITEM, ... ],\n'
        '  "recommendations": [ RECOMMENDATION_ITEM, ... ],\n'
        '  "score": { "score": number 0..100 }\n'
        "}\n\n"
        f"PROBLEM_ITEM: {PROBLEM_ITEM_SCHEMA}\n"
        f"RECOMMENDATION_ITEM: {RECOMMENDATION_ITEM_SCHEMA}\n"
        "No extra keys. No markdown. No explanations."
    )


CATEGORY_TEMPLATES: Dict[str, str] = {
    "CTA": "Assess presence, clarity, prominence of primary CTA; placement, label, contrast.",
    "Headings": "Evaluate H1/H2 for value proposition clarity and scannability; propose rewrites.",
    "Copy": "Review hero copy and benefits; suggest concise, benefit-led improvements with rewrites.",
    "VisualHierarchy": "Identify distractions and weak contrast; propose layout tweaks.",
    "UX": "Find friction in nav/forms/modals and propose low-effort fixes.",
    "SEO": "Check title/description presence and relevance; propose one-line rewrites.",
    "Performance": "Infer heavy assets and blocking scripts; realistic optimizations.",
    "Accessibility": "Alt text, contrast, focus states; concrete fixes.",
    "CRO": "Synthesize top 1–3 high-impact CRO actions.",
}


def build_header_message(
    ctx: SiteContext, categories: List[str] | None = None
) -> List[dict]:
    cats = categories or CATEGORIES
    focus = "\n".join(
        [f"- {c}: {CATEGORY_TEMPLATES[c]}" for c in cats if c in CATEGORY_TEMPLATES]
    )
    header = (
        f"URL: {ctx.get('url')}\n"
        f"TITLE: {ctx.get('title')}\n"
        f"DESCRIPTION: {ctx.get('description')}\n"
        f"H1: {ctx.get('h1')}\n"
        f"H2: {', '.join(ctx.get('h2', []))}\n"
        f"VIEWPORT: {ctx.get('viewport')}\n"
        f"META_KEYS: {list((ctx.get('meta') or {}).keys())}\n\n"
        f"Focus:\n{focus}\n\n" + _schema_block()
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": header},
    ]


def build_chunk_message(chunk_index: int, chunk_text: str) -> dict:
    # Каждый чанк идёт отдельно. Никаких усечений.
    return {"role": "user", "content": f"CHUNK {chunk_index} CONTENT:\n{chunk_text}"}
