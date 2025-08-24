from __future__ import annotations

from typing import Dict, List, Literal, TypedDict

# ---------------------------------------------------------------------------
# Типы и константы
# ---------------------------------------------------------------------------

RecommendationPriority = Literal["critical", "high", "medium", "low", "info"]
ProblemSeverity = Literal["critical", "high", "medium", "low", "info"]

# Набор категорий, по которым просим модель оценивать страницу
# Порядок важен только косметически (для вывода в prompt)
CATEGORIES: List[str] = [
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


class SiteContext(TypedDict, total=False):
    """
    Минимальный контекст страницы, который передаём модели
    Все поля опциональны - чтобы удобно было заполнять частично
    """

    url: str
    title: str | None
    description: str | None
    h1: str | None
    h2: List[str]
    meta: dict
    viewport: dict


# Короткая системная инструкция: строгий JSON, никаких комментариев/markdown.
SYSTEM_PROMPT = (
    "You are an expert in website auditing (SEO, CRO, UX, Accessibility, Performance).\n"
    "Answer ONLY with valid JSON without markdown fences and text outside the object.\n"
    "The structure of the answer is strictly fixed.\n"
    "Also, I want you to answer only in English.\n",
    "Important rules:\n",
    "1. All fields MUST be in English.  \n",
    "2. Even if the original text (headings, excerpts, or content) is in another language, ALWAYS translate it into English.\n",
    "3. Never copy input text as-is if it is not English. Translate instead.\n",
    "4. Do only what I said",
)

# Небольшая «схема» для модели — не валидатор, а подсказка о формате.
RECOMMENDATION_ITEM_SCHEMA: Dict[str, object] = {
    "id": "string (slug/uuid-like, <=64)",
    "title": "string (<=512)",
    "details": "string (actionable; 1–3 пункта обычным текстом)",
    "category": f"one of {CATEGORIES}",
    "priority": 'one of ["critical","high","medium","low","info"]',
    "impact": "number 0..1 (nullable)",
    "effort": "number 0..1 (nullable)",
    "excerpt": "string",
    "evidence": {"chunk": "int", "start": "int", "end": "int"},
}

PROBLEM_ITEM_SCHEMA: Dict[str, object] = {
    "id": "string (slug/uuid-like, <=64)",
    "title": "string (<=512)",
    "details": "string (что не так и почему это бьёт по конверсии/UX/SEO)",
    "category": f"one of {CATEGORIES}",
    "severity": 'one of ["critical","high","medium","low","info"]',
    "excerpt": "string",
    "evidence": {"chunk": "int", "start": "int", "end": "int"},
}


def _schema_block() -> str:
    """
    Текстовая подсказка для модели с ожидаемой структурой JSON
    Отдельной функцией, чтобы не загромождать логику сборки сообщений
    """
    return (
        "Формат ответа (СТРОГО JSON):\n"
        "{\n"
        '  "problems": [ PROBLEM_ITEM, ... ],\n'
        '  "recommendations": [ RECOMMENDATION_ITEM, ... ],\n'
        '  "score": { "score": number 0..100 }\n'
        "}\n\n"
        f"PROBLEM_ITEM = {PROBLEM_ITEM_SCHEMA}\n"
        f"RECOMMENDATION_ITEM = {RECOMMENDATION_ITEM_SCHEMA}\n\n"
        "⚠️ Запрещено возвращать текст вне JSON и markdown-оградки."
    )


# Короткие подсказки по фокусу анализа для каждой категории
CATEGORY_TEMPLATES: Dict[str, str] = {
    "CTA": "Проверь наличие/ясность/заметность основного CTA: размещение, текст, контраст.",
    "Headings": "Оцени H1/H2: формулировка ценностного предложения, сканируемость; предложи переформулировки.",
    "Copy": "Проверь геро-текст и бенефиты: сделай короче, конкретнее; предложи улучшенные формулировки.",
    "VisualHierarchy": "Найди отвлекающие элементы и слабый контраст; предложи точечные правки layout/типографики.",
    "UX": "Выяви трение в навигации/формах/модалках и предложи простые фиксы.",
    "SEO": "Проверь title/description: наличие и релевантность; предложи по одной строке-замене.",
    "Performance": "Предположи тяжёлые ассеты/блокирующий JS; предложи реалистичные оптимизации.",
    "Accessibility": "Проверь alt-тексты, контраст, фокус; предложи конкретные улучшения.",
    "CRO": "Синтезируй 1–3 самых сильных действий для роста конверсии.",
}


# ---------------------------------------------------------------------------
# Сборка сообщений для LLM
# ---------------------------------------------------------------------------


def build_header_message(
    ctx: SiteContext, categories: List[str] | None = None
) -> List[dict]:
    """
    Собирает якорное сообщение для модели: краткий контекст страницы,
    фокус-области и жёсткая схема ожидаемого JSON-ответа

    Возвращает список сообщений для Chat API:
        [ {"role":"system", ...}, {"role":"user", ...} ]
    """
    cats = categories or CATEGORIES

    # Безопасно собираем список фокусов только для известных категорий
    focus_lines = [
        f"- {c}: {CATEGORY_TEMPLATES[c]}" for c in cats if c in CATEGORY_TEMPLATES
    ]
    focus = "\n".join(focus_lines)

    # H2 форматируем компактно (через запятую), ключи meta - только список имён
    h2_list = ctx.get("h2", []) or []
    meta_keys = list((ctx.get("meta") or {}).keys())

    header = (
        f"URL: {ctx.get('url')}\n"
        f"TITLE: {ctx.get('title')}\n"
        f"DESCRIPTION: {ctx.get('description')}\n"
        f"H1: {ctx.get('h1')}\n"
        f"H2: {', '.join(h2_list)}\n"
        f"VIEWPORT: {ctx.get('viewport')}\n"
        f"META_KEYS: {meta_keys}\n\n"
        f"Focus:\n{focus}\n\n"
        f"{_schema_block()}"
    )

    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": header},
    ]


def build_chunk_message(chunk_index: int, chunk_text: str) -> dict:
    """
    Сообщение с содержимым одного текстового чанка страницы
    Важно: передаём чанк целиком (без усечений), чтобы модель могла привязывать evidence по офсетам
    """
    return {"role": "user", "content": f"CHUNK {chunk_index} CONTENT:\n{chunk_text}"}
