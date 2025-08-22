from __future__ import annotations

from typing import Any, Dict, Optional
import uuid

# bs4 - опциональная зависимость
# Если её нет - вернём пустое дерево
try:
    from bs4 import BeautifulSoup  # type: ignore
except Exception:  # noqa: BLE001
    BeautifulSoup = None  # type: ignore


def _node_id() -> str:
    """Генерирует компактный идентификатор узла (hex без дефисов)"""
    return uuid.uuid4().hex


def _attrs(el) -> Dict[str, str]:
    """
    Нормализует атрибуты тега в словарь строк
    bs4 может возвращать list/tuple (например, class=["a","b"]) - склеиваем через пробел
    """
    raw = getattr(el, "attrs", {}) or {}
    out: Dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(v, (list, tuple)):
            out[k] = " ".join(map(str, v))
        else:
            out[k] = str(v)
    return out


def html_to_dom_tree(html: str, max_nodes: int = 3000) -> Dict[str, Any]:
    """
    Преобразует HTML в лёгкое дерево для превью (id, tag, attributes?, children?)

    Поведение:
        Если bs4 недоступен → возвращается заглушка {"id": ..., "tag": "document"}
        Из дерева исключаются текстовые/комментарные узлы; берём только теги
        Счётчик ограничивает общее число узлов (защита от очень больших документов)
        При пустом/битом HTML возвращается корневой "document"

    Параметры:
        html - исходная строка HTML (может быть пустой)
        max_nodes - верхняя граница числа узлов, которые мы разрешаем обойти

    Возврат:
        Dict вида {"id": str, "tag": str, "attributes"?: dict, "children"?: list}
    """
    if not BeautifulSoup:
        return {"id": _node_id(), "tag": "document"}

    # Даже пустую строку парсим - BeautifulSoup устойчив к этому
    soup = BeautifulSoup(html or "", "html.parser")

    # Стараемся стартовать с <html>, но если его нет - берём весь документ
    root = soup.find("html") or soup

    count = 0  # общий счётчик посещённых тегов

    def walk(el) -> Optional[Dict[str, Any]]:
        nonlocal count

        # Нас интересуют только элементы-теги
        # Текст/комментарии пропускаем
        if getattr(el, "name", None) is None:
            return None

        count += 1
        if count > max_nodes:
            return None  # достигли лимита - дальше не углубляемся

        node: Dict[str, Any] = {"id": _node_id(), "tag": el.name}

        attrs = _attrs(el)
        if attrs:
            node["attributes"] = attrs

        # Рекурсивно обходим дочерние теги
        children_list = []
        for ch in el.children:
            # У bs4 текстовые узлы не имеют .name
            if getattr(ch, "name", None):
                child_node = walk(ch)
                if child_node:
                    children_list.append(child_node)

        if children_list:
            node["children"] = children_list

        return node

    # Если ничего не собрали (пустой документ/слишком жёсткий лимит) - вернём заглушку
    return walk(root) or {"id": _node_id(), "tag": "document"}
