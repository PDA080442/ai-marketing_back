# crawl/services/dom.py
from __future__ import annotations
from typing import Dict, Any
import uuid

try:
    from bs4 import BeautifulSoup  # type: ignore
except Exception:  # защитимся, если bs4 не установлен
    BeautifulSoup = None  # type: ignore


def _node_id() -> str:
    return uuid.uuid4().hex


def _attrs(el) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for k, v in (getattr(el, "attrs", {}) or {}).items():
        if isinstance(v, (list, tuple)):
            out[k] = " ".join(map(str, v))
        else:
            out[k] = str(v)
    return out


def html_to_dom_tree(html: str, max_nodes: int = 3000) -> Dict[str, Any]:
    """
    Превращает HTML в дерево DomNodeType. Если bs4 недоступен — вернём заглушку.
    """
    if not BeautifulSoup:
        return {"id": _node_id(), "tag": "document"}

    soup = BeautifulSoup(html or "", "html.parser")
    root = soup.find("html") or soup

    count = 0

    def walk(el):
        nonlocal count
        if getattr(el, "name", None) is None:
            return None
        count += 1
        if count > max_nodes:
            return None

        node: Dict[str, Any] = {"id": _node_id(), "tag": el.name}
        attrs = _attrs(el)
        if attrs:
            node["attributes"] = attrs

        children = []
        for ch in el.children:
            if getattr(ch, "name", None):
                nn = walk(ch)
                if nn:
                    children.append(nn)
        if children:
            node["children"] = children
        return node

    return walk(root) or {"id": _node_id(), "tag": "document"}
