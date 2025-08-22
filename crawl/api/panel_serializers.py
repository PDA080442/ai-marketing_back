from __future__ import annotations

from typing import Any, Dict, List, Tuple

from rest_framework import serializers

from crawl.models import PageSnapshot
from crawl.services.dom import html_to_dom_tree
from crawl.services.head_scan import scan_head_extras
from crawl.services.text import extract_readable_chunks


# ============================ Query / выбор снапшота ============================


class PanelQuerySer(serializers.Serializer):
    """
    Валидатор query-параметров панели

    Сейчас поддерживаем только `snapshot_id`
    Если его нет - используем последний доступный снимок (поведение по умолчанию для PoC)
    """

    snapshot_id = serializers.IntegerField(
        required=False,
        help_text="ID снимка страницы (если не передан — будет выбран последний).",
    )

    def choose_snapshot(self) -> PageSnapshot | None:
        """
        Возвращает выбранный снимок:
            если передан корректный `snapshot_id` - берём его
            иначе — последний по времени
        """
        sid = self.validated_data.get("snapshot_id")
        if sid:
            try:
                return PageSnapshot.objects.get(id=sid)
            except PageSnapshot.DoesNotExist:
                return None
        return PageSnapshot.objects.order_by("-id").first()


# ================================ DTO сериализаторы =============================


class MetaItemSer(serializers.Serializer):
    """Плоская пара метаданных для таблицы в UI"""

    id = serializers.CharField()
    name = serializers.CharField()
    value = serializers.CharField()

    # --- Построители данных (утилиты) ---

    @classmethod
    def _push(cls, bag: List[Dict[str, str]], seen: set, name: str, value: Any) -> None:
        """
        Унифицированная вставка + дедупликация по паре (name,value)
        """
        if value is None:
            return
        key = str(name).strip()
        val = str(value).strip()
        if not key or not val:
            return
        sig = f"{key}={val}"
        if sig in seen:
            return
        seen.add(sig)
        bag.append({"id": key, "name": key, "value": val})

    @classmethod
    def list_from_snapshot(cls, ps: PageSnapshot) -> List[Dict[str, str]]:
        """
        Собирает плоский список метаданных для UI:
        1) структурированное `ps.meta`
        2) добор из <head> (link/meta/ld+json)
        """
        items: List[Dict[str, str]] = []
        seen: set[str] = set()

        # 1) Уже распарсенное в модели
        meta = ps.meta or {}

        # Базовые плоские ключи
        for k in (
            "title",
            "description",
            "keywords",
            "robots",
            "viewport",
            "author",
            "generator",
        ):
            if k in meta:
                cls._push(items, seen, k, meta.get(k))

        # Ссылки (canonical, icon, alternate[*])
        links = meta.get("links", {}) or {}
        if "canonical" in links:
            cls._push(items, seen, "canonical", links["canonical"])
        if "icon" in links:
            cls._push(items, seen, "icon", links["icon"])
        alt = links.get("alternate", {}) or {}
        for lang, href in alt.items():
            cls._push(items, seen, f"alternate:{lang}", href)

        # Группы метаданных
        for group in ("og", "twitter", "ms", "apple"):
            g = meta.get(group, {}) or {}
            for k, v in g.items():
                cls._push(items, seen, f"{group}:{k}", v)

        # Прочее из meta, что не вошло в явные группы
        special = {"links", "og", "twitter", "ms", "apple"}
        base = {
            "title",
            "description",
            "keywords",
            "robots",
            "viewport",
            "author",
            "generator",
        }
        for k, v in meta.items():
            if k in special or k in base:
                continue
            cls._push(items, seen, k, v)

        # 2) Добор по «сырому» HTML из <head>
        for k, v in scan_head_extras(ps.html or ""):
            cls._push(items, seen, k, v)

        return items


class DomNodeSer(serializers.Serializer):
    """
    Упрощённый узел DOM для превью
    Поля соответствуют возвращаемому дереву из `html_to_dom_tree`
    """

    id = serializers.CharField()
    tag = serializers.CharField()
    attributes = serializers.DictField(child=serializers.CharField(), required=False)
    children = serializers.ListField(child=serializers.DictField(), required=False)

    # Построитель из снимка
    @classmethod
    def from_snapshot(cls, ps: PageSnapshot) -> Dict[str, Any]:
        """
        Возвращает лёгкое DOM-дерево для UI
        """
        return html_to_dom_tree(ps.html)


class PageTextSer(serializers.Serializer):
    """Идентификатор снапшота + массив читабельных текстовых фрагментов"""

    id = serializers.IntegerField()
    content = serializers.ListField(
        child=serializers.CharField(allow_blank=False, trim_whitespace=True),
        allow_empty=True,
    )

    # Построитель из снимка
    @classmethod
    def build_for_snapshot(cls, ps: PageSnapshot) -> Dict[str, Any]:
        """
        Извлекает и нормализует текст страницы: очищает его и режет на небольшие читабельные фрагменты (для панели)
        """
        chunks = extract_readable_chunks(ps.text or "")
        return {"id": ps.id, "content": chunks}
