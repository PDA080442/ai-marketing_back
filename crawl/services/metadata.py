from __future__ import annotations

"""
Извлечение метаданных из HTML

Верхнеуровневая функция:
    extract_metadata(html: str) -> dict

Идея:
    Код намеренно разбит на небольшие чистые функции (проще тестировать)
    Каждая parse_* отвечает за свою семью метаданных
    На выходе - компактный словарь без пустых и None-значений на верхнем уровне

Возвращаемая структура (примерная):

{
  "title": "...",
  "description": "...",
  "keywords": "...",
  "robots": "...",
  "viewport": "...",
  "author": "...",
  "generator": "...",
  "og": { "title": "...", "image": "...", ... },
  "twitter": { "card": "...", "site": "...", ... },
  "ms": { "msapplication-TileColor": "...", ... },
  "apple": { "apple-mobile-web-app-capable": "...", ... },
  "links": {
    "canonical": "https://...",
    "alternate": { "en": "https://...", "fr": "https://..." },
    "icon": "https://...",
    "manifest": "https://...",
    "search": "https://..."
  }
}
"""

from typing import Any, Dict, Optional

from bs4 import BeautifulSoup, Tag


# --------------------------- Утилиты -----------------------------------------


def _norm(s: Optional[str]) -> Optional[str]:
    """
    Нормализует пробелы и обрезает строку
    Пустая строка -> None (чтобы не тащить пустые значения в результат)
    """
    if s is None:
        return None
    stripped = " ".join(s.split())
    return stripped if stripped else None


def _clean_empty(d: Dict[str, Any]) -> Dict[str, Any]:
    """
    Удаляет из словаря верхнего уровня:
        пары с None
        пустые словари {}
        пустые строки ""
    (Вложенные структуры не чистим - это задача вызывающего кода, если потребуется)
    """
    return {k: v for k, v in d.items() if v not in (None, "", {})}


def _lower(v: Optional[str]) -> Optional[str]:
    """Безопасно приводит строку к нижнему регистру (или возвращает как есть)"""
    return v.lower() if isinstance(v, str) else v


def _ensure_subdict(root: Dict[str, Any], key: str) -> Dict[str, Any]:
    """
    Гарантирует, что root[key] - словарь, и возвращает его
    Оставлено на случай расширений; в текущем модуле не используется напрямую
    """
    if key not in root or not isinstance(root[key], dict):
        root[key] = {}
    return root[key]


# ------------------------- Парсеры блоков ------------------------------------


def parse_title(soup: BeautifulSoup) -> Dict[str, Any]:
    """Возвращает {'title': '<текст title>'} или {} при отсутствии."""
    title = None
    # BeautifulSoup может вернуть NavigableString - _norm всё аккуратно приведёт
    if soup.title and soup.title.string:
        title = _norm(soup.title.string)
    return _clean_empty({"title": title})


def parse_meta_basic(soup: BeautifulSoup) -> Dict[str, Any]:
    """
    Базовые meta по name:
        description / keywords / robots / viewport / author / generator
    Также складывает http-equiv -> плоскими ключами на верхний уровень
    (например, 'refresh', 'content-type', ... если заданы)
    """
    out: Dict[str, Any] = {
        "description": None,
        "keywords": None,
        "robots": None,
        "viewport": None,
        "author": None,
        "generator": None,
    }

    for tag in soup.find_all("meta"):
        if not isinstance(tag, Tag):
            continue

        name = _lower(tag.get("name"))
        content = _norm(tag.get("content"))
        http_equiv = _lower(tag.get("http-equiv"))

        if content:
            # name-based базовые (перечень выше)
            if name in out:
                out[name] = content

            # http-equiv — кладём как плоский ключ (если хочется - можно фильтровать)
            if http_equiv:
                out[http_equiv] = content

    return _clean_empty(out)


def parse_meta_og(soup: BeautifulSoup) -> Dict[str, Any]:
    """
    OpenGraph: <meta property="og:*" content="...">
    -> {"og": { "<key>": "<content>", ... }}
    """
    og: Dict[str, Any] = {}
    for tag in soup.find_all("meta"):
        if not isinstance(tag, Tag):
            continue
        prop = _lower(tag.get("property"))
        content = _norm(tag.get("content"))
        if not (prop and content):
            continue
        if prop.startswith("og:"):
            key = prop.replace("og:", "", 1)
            og[key] = content
    return {"og": og} if og else {}


def parse_meta_twitter(soup: BeautifulSoup) -> Dict[str, Any]:
    """
    Twitter Card: <meta name="twitter:*" content="...">
    -> {"twitter": { "<key>": "<content>", ... }}
    """
    tw: Dict[str, Any] = {}
    for tag in soup.find_all("meta"):
        if not isinstance(tag, Tag):
            continue
        name = _lower(tag.get("name"))
        content = _norm(tag.get("content"))
        if not (name and content):
            continue
        if name.startswith("twitter:"):
            key = name.replace("twitter:", "", 1)
            tw[key] = content
    return {"twitter": tw} if tw else {}


def parse_meta_ms_apple(soup: BeautifulSoup) -> Dict[str, Any]:
    """
    Microsoft и Apple-мета:
        msapplication-* / application-name -> в группу "ms"
        apple-* -> в группу "apple"
    """
    ms: Dict[str, Any] = {}
    apple: Dict[str, Any] = {}

    for tag in soup.find_all("meta"):
        if not isinstance(tag, Tag):
            continue
        name = _lower(tag.get("name"))
        content = _norm(tag.get("content"))
        if not (name and content):
            continue

        if name.startswith("msapplication-") or name == "application-name":
            ms[name] = content
        elif name.startswith("apple-"):
            apple[name] = content

    out: Dict[str, Any] = {}
    if ms:
        out["ms"] = ms
    if apple:
        out["apple"] = apple
    return out


def parse_links(soup: BeautifulSoup) -> Dict[str, Any]:
    """
    Разбор <link>:

      - rel=canonical
            links['canonical'] = href

      - rel=alternate + hreflang
            links['alternate'][<lang>] = href

      - rel=icon / (исторически) "shortcut icon"
            links['icon'] = href

      - rel=manifest
            links['manifest'] = href

      - rel=search + type=application/opensearchdescription+xml
            links['search'] = href
    """
    links: Dict[str, Any] = {}

    for link in soup.find_all("link", href=True):
        if not isinstance(link, Tag):
            continue

        # BeautifulSoup обычно даёт list токенов rel (['shortcut', 'icon'])
        rels = [_lower(r) for r in (link.get("rel") or [])]
        href = _norm(link.get("href"))
        if not href:
            continue

        if "canonical" in rels:
            links["canonical"] = href

        if "alternate" in rels:
            lang = _lower(link.get("hreflang"))
            if lang:
                links.setdefault("alternate", {})[lang] = href

        # 'shortcut icon' у BS4 будет как ['shortcut', 'icon'], этого достаточно
        if "icon" in rels:
            links["icon"] = href

        if "manifest" in rels:
            links["manifest"] = href

        if (
            "search" in rels
            and _lower(link.get("type")) == "application/opensearchdescription+xml"
        ):
            links["search"] = href

    return {"links": links} if links else {}


# ------------------------- Входная точка -------------------------------------


def extract_metadata(html: str) -> Dict[str, Any]:
    """
    Парсит HTML и возвращает структурированный словарь метаданных
    Делается несколько проходов по документу (по семействам мета) сознательно:
        это улучшает читаемость/тестируемость, а стоимость парсинга <head> невысока относительно остального пайплайна
    """
    soup = BeautifulSoup(html or "", "html.parser")

    result: Dict[str, Any] = {}
    # 1) Базовые заголовки/мета
    result.update(parse_title(soup))
    result.update(parse_meta_basic(soup))
    # 2) Семейства мета
    result.update(parse_meta_og(soup))
    result.update(parse_meta_twitter(soup))
    result.update(parse_meta_ms_apple(soup))
    # 3) Ссылки
    result.update(parse_links(soup))

    # Финальная зачистка мусора только на верхнем уровне
    return _clean_empty(result)
