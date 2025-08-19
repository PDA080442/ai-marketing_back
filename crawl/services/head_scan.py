from __future__ import annotations

"""
Сканер только секции <head> (meta/link/script type="application/ld+json").
Нужен для быстрого «добора» полезных пар (key, value) без тяжёлого разбора всего DOM.

Возвращает: list[tuple[str, str]] — пары (ключ, значение).
Примеры ключей:
- "charset"
- "canonical"
- "alternate:en"
- "icon"
- "manifest"
- "ldjson:name", "ldjson:@type", "ldjson:publisher", ...
"""

import json
import re
from html import unescape
from html.parser import HTMLParser
from typing import Iterable


ALLOWED_LINK_RELS = {
    "icon",
    "canonical",
    "alternate",
    "apple-touch-icon",
    "mask-icon",
    "manifest",
    "image_src",
}


def scan_head_extras(html: str) -> list[tuple[str, str]]:
    """Извлекает пары (key, value) из <head>."""
    if not html:
        return []

    # выцепляет только head, чтобы парсеру было проще
    head_match = re.search(r"<head[^>]*>(.*?)</head>", html, flags=re.I | re.S)
    head = head_match.group(1) if head_match else html[:262_144]

    pairs: list[tuple[str, str]] = []

    def on_kv(k: str, v: str) -> None:
        k = k.strip()
        v = v.strip()
        if not k or not v:
            return
        pairs.append((k, v))

    class _HeadScanner(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self._in_ldjson = False
            self._ld_buf: list[str] = []

        def handle_starttag(self, tag, attrs):
            a = {k.lower(): v for k, v in attrs}
            t = tag.lower()

            if t == "meta":
                # <meta charset="utf-8">
                if "charset" in a and a["charset"]:
                    on_kv("charset", a["charset"])
                # meta name/property/http-equiv/itemprop
                nm = (
                    a.get("name")
                    or a.get("property")
                    or a.get("http-equiv")
                    or a.get("itemprop")
                )
                val = a.get("content")
                if nm and val:
                    on_kv(unescape(nm), unescape(val))

            elif t == "link":
                href = a.get("href")
                rel_raw = (a.get("rel") or "").strip().lower()
                if not href or not rel_raw:
                    return
                # "shortcut icon" → rel=icon
                rels = (
                    ["icon"]
                    if rel_raw == "shortcut icon"
                    else [r for r in rel_raw.split() if r]
                )

                for rel in rels:
                    if rel not in ALLOWED_LINK_RELS:
                        continue
                    if rel == "alternate":
                        hreflang = (a.get("hreflang") or "").strip()
                        key = f"alternate:{hreflang}" if hreflang else "alternate"
                    else:
                        key = rel
                    on_kv(key, unescape(href))

            elif t == "script":
                if (a.get("type") or "").lower() == "application/ld+json":
                    self._in_ldjson = True
                    self._ld_buf = []

        def handle_data(self, data):
            if self._in_ldjson:
                self._ld_buf.append(data)

        def handle_endtag(self, tag):
            if tag.lower() == "script" and self._in_ldjson:
                self._in_ldjson = False
                raw = "".join(self._ld_buf).strip()
                self._ld_buf = []
                try:
                    obj = json.loads(raw)
                    self._emit_ld(obj)
                except Exception:
                    pass

        # выносит самое полезное из ld+json
        def _emit_ld(self, obj):
            def _emit_one(d):
                if not isinstance(d, dict):
                    return
                for k in (
                    "@type",
                    "name",
                    "description",
                    "url",
                    "image",
                    "datePublished",
                    "dateModified",
                ):
                    if k in d:
                        v = d[k]
                        if isinstance(v, (list, tuple)):
                            for i, vi in enumerate(v):
                                on_kv(f"ldjson:{k}[{i}]", str(vi))
                        else:
                            on_kv(f"ldjson:{k}", str(v))
                for rel in ("publisher", "author", "creator", "organization"):
                    if rel in d and isinstance(d[rel], dict) and "name" in d[rel]:
                        on_kv(f"ldjson:{rel}", str(d[rel]["name"]))

            if isinstance(obj, list):
                for el in obj:
                    _emit_one(el)
            else:
                _emit_one(obj)

    parser = _HeadScanner()
    parser.feed(head)
    parser.close()
    return pairs
