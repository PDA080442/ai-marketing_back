from __future__ import annotations

"""
Лёгкий сканер только секции <head>:
    meta (charset, name/property/http-equiv/itemprop + content)
    link (rel ∈ белом списке)
    script[type="application/ld+json"] (вытягиваем ключевые поля)

Цель — быстро собрать полезные пары (key, value) без тяжёлого разбора всего DOM
Возвращаемый формат: list[tuple[str, str]]

Примеры ключей:
    "charset"
    "canonical"
    "alternate:en"
    "icon"
    "manifest"
- "ldjson:name", "ldjson:@type", "ldjson:publisher", ...
"""

from html import unescape
from html.parser import HTMLParser
import json
import re
from typing import List, Tuple


# --- Константы ---

# Какие <link rel="..."> мы считаем полезными
ALLOWED_LINK_RELS = {
    "icon",
    "canonical",
    "alternate",
    "apple-touch-icon",
    "mask-icon",
    "manifest",
    "image_src",
}

# Ключи из JSON-LD, которые обычно полезны
LDJSON_SCALAR_KEYS = (
    "@type",
    "name",
    "description",
    "url",
    "image",
    "datePublished",
    "dateModified",
)

# Вложенные сущности, у которых часто интересует поле name
LDJSON_NESTED_WITH_NAME = ("publisher", "author", "creator", "organization")

# Безопасный лимит на объём анализируемого <head>, если он не нашёлся регэкспом
MAX_HEAD_BYTES = 262_144


# --- Публичный API ---


def scan_head_extras(html: str) -> List[Tuple[str, str]]:
    """
    Извлекает пары (key, value) из секции <head>

    Возврат:
        list[(key, value)], где key — строка «имя-поля», value — строка «значение»

    Примечания:
        Если <head> не найден, парсим первые MAX_HEAD_BYTES исходного HTML
        Значения приводятся к строкам и декодируются от HTML entities
        Дубликаты не фильтруем здесь намеренно (агрегатор выше по стеку делает дедуп)
    """
    if not html:
        return []

    # Выцепляем ровно <head>…</head>, чтобы парсеру было проще
    m = re.search(r"<head[^>]*>(.*?)</head>", html, flags=re.I | re.S)
    head = m.group(1) if m else html[:MAX_HEAD_BYTES]

    pairs: List[Tuple[str, str]] = []

    def on_kv(k: str, v: str) -> None:
        """Локальный эмиттер пары с минимальной нормализацией"""
        k = (k or "").strip()
        v = (v or "").strip()
        if not k or not v:
            return
        pairs.append((k, v))

    class _HeadScanner(HTMLParser):
        """Мини-парсер для <head>, вытаскивает meta/link/ld+json"""

        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self._in_ldjson = False
            self._ld_buf: List[str] = []

        # --- Разбор тегов ---

        def handle_starttag(self, tag: str, attrs) -> None:
            a = {str(k or "").lower(): (v or "") for k, v in attrs}
            t = tag.lower()

            if t == "meta":
                self._handle_meta(a, on_kv)
            elif t == "link":
                self._handle_link(a, on_kv)
            elif t == "script":
                if a.get("type", "").lower() == "application/ld+json":
                    self._in_ldjson = True
                    self._ld_buf = []

        def handle_data(self, data: str) -> None:
            if self._in_ldjson:
                self._ld_buf.append(data)

        def handle_endtag(self, tag: str) -> None:
            if tag.lower() == "script" and self._in_ldjson:
                self._in_ldjson = False
                raw = "".join(self._ld_buf).strip()
                self._ld_buf = []
                self._emit_ldjson(raw, on_kv)

        # --- Частные обработчики ---

        @staticmethod
        def _handle_meta(a: dict, emit) -> None:
            # <meta charset="utf-8">
            if a.get("charset"):
                emit("charset", a["charset"])

            # <meta name|property|http-equiv|itemprop="..." content="...">
            nm = (
                a.get("name")
                or a.get("property")
                or a.get("http-equiv")
                or a.get("itemprop")
            )
            val = a.get("content")
            if nm and val:
                emit(unescape(nm), unescape(val))

        @staticmethod
        def _handle_link(a: dict, emit) -> None:
            href = a.get("href", "").strip()
            rel_raw = a.get("rel", "").strip().lower()
            if not href or not rel_raw:
                return

            # "shortcut icon" -> rel=icon
            rels = (
                ["icon"]
                if rel_raw == "shortcut icon"
                else [r for r in rel_raw.split() if r]
            )

            for rel in rels:
                if rel not in ALLOWED_LINK_RELS:
                    continue
                if rel == "alternate":
                    hreflang = a.get("hreflang", "").strip()
                    key = f"alternate:{hreflang}" if hreflang else "alternate"
                else:
                    key = rel
                emit(key, unescape(href))

        # --- JSON-LD ---

        @staticmethod
        def _emit_ldjson(raw: str, emit) -> None:
            """Разобрать JSON-LD и вынести ключевые пары"""
            try:
                obj = json.loads(raw)
            except Exception:
                return

            def _emit_one(d: dict) -> None:
                if not isinstance(d, dict):
                    return

                # Плоские ключи (скаляры/списки)
                for k in LDJSON_SCALAR_KEYS:
                    if k not in d:
                        continue
                    v = d[k]
                    if isinstance(v, (list, tuple)):
                        for i, vi in enumerate(v):
                            emit(f"ldjson:{k}[{i}]", str(vi))
                    else:
                        emit(f"ldjson:{k}", str(v))

                # Вложенные сущности с name
                for rel in LDJSON_NESTED_WITH_NAME:
                    val = d.get(rel)
                    if isinstance(val, dict) and "name" in val:
                        emit(f"ldjson:{rel}", str(val["name"]))

            if isinstance(obj, list):
                for el in obj:
                    _emit_one(el)
            else:
                _emit_one(obj)

    parser = _HeadScanner()
    parser.feed(head)
    parser.close()
    return pairs
