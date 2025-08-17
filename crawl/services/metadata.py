"""
Извлечение метаданных из HTML.
Возвращает структурированный словарь с базовыми полями, OpenGraph, Twitter,
Microsoft, Apple и ссылками.
"""

from bs4 import BeautifulSoup
from typing import Dict, Any


def extract_metadata(html: str) -> Dict[str, Any]:
    """
    Парсит HTML и возвращает словарь с метаданными.
    Структура:
    {
        "title": str,
        "description": str,
        "keywords": str,
        "robots": str,
        "viewport": str,
        "author": str,
        "generator": str,

        "og": { ... },
        "twitter": { ... },
        "ms": { ... },
        "apple": { ... },
        "links": { ... }
    }
    """
    soup = BeautifulSoup(html, "html.parser")

    data: Dict[str, Any] = {
        "title": None,
        "description": None,
        "keywords": None,
        "robots": None,
        "viewport": None,
        "author": None,
        "generator": None,
        "og": {},
        "twitter": {},
        "ms": {},
        "apple": {},
        "links": {},
    }

    # ---- Title ----
    if soup.title and soup.title.string:
        data["title"] = soup.title.string.strip()

    # ---- <meta> ----
    for tag in soup.find_all("meta"):
        name = tag.get("name")
        prop = tag.get("property")
        content = tag.get("content")
        http_equiv = tag.get("http-equiv")

        if not content:
            continue

        # name-based
        if name:
            key = name.strip().lower()
            if key in (
                "description",
                "keywords",
                "robots",
                "viewport",
                "author",
                "generator",
            ):
                data[key] = content.strip()
            elif key.startswith("twitter:"):
                data["twitter"][key.replace("twitter:", "")] = content.strip()
            elif key.startswith("msapplication-") or key == "application-name":
                data["ms"][key] = content.strip()
            elif key.startswith("apple-"):
                data["apple"][key] = content.strip()

        # property-based (OpenGraph)
        if prop:
            key = prop.strip().lower()
            if key.startswith("og:"):
                data["og"][key.replace("og:", "")] = content.strip()

        # http-equiv (например, charset, refresh)
        if http_equiv:
            data[http_equiv.lower()] = content.strip()

    # ---- <link> ----
    for link in soup.find_all("link", href=True):
        rels = [r.lower() for r in link.get("rel", [])]
        href = link["href"].strip()

        if "canonical" in rels:
            data["links"]["canonical"] = href

        if "alternate" in rels and link.get("hreflang"):
            lang = link["hreflang"].lower()
            data["links"].setdefault("alternate", {})[lang] = href

        if "icon" in rels or "shortcut icon" in rels:
            data["links"]["icon"] = href

        if "manifest" in rels:
            data["links"]["manifest"] = href

        if (
            "search" in rels
            and link.get("type") == "application/opensearchdescription+xml"
        ):
            data["links"]["search"] = href

    # ---- Очистим пустые блоки ----
    for block in ["og", "twitter", "ms", "apple", "links"]:
        if not data[block]:
            data.pop(block)

    # ---- Очистим None ----
    return {k: v for k, v in data.items() if v not in (None, {}, "")}
