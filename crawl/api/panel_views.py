from __future__ import annotations

from typing import List

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.utils import extend_schema

from crawl.models import PageSnapshot
from crawl.services.dom import html_to_dom_tree
from crawl.services.metadata import extract_metadata
from crawl.services.head_scan import scan_head_extras  # добор из <head>
from crawl.services.text import extract_readable_chunks  # нормализация текста
from .panel_serializers import MetaItemSer, DomNodeSer, PageTextSer


# helpers


def _latest_snapshot() -> PageSnapshot | None:
    """Берём последний снимок страницы (для PoC этого достаточно)."""
    return PageSnapshot.objects.order_by("-id").first()


def _meta_items_from_snapshot(ps: PageSnapshot) -> List[dict]:
    """
    Собирает метаданные:
    1) то, что уже лежит в ps.meta (структурированная часть)
    2) добавляет всё, что удалось выжать из <head> (link/meta/script ld+json)
    Возврат — плоский список элементов формата {"id": str, "name": str, "value": str}
    """
    items: list[dict] = []
    seen: set[str] = set()

    def push(name: str, value) -> None:
        """Унифицированная вставка + дедупликация по паре (name,value)"""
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
        items.append({"id": key, "name": key, "value": val})

    # 1) то, что уже структурировано в модели (ps.meta создаётся нашими пайплайнами)
    meta = ps.meta or {}

    # базовые плоские ключи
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
            push(k, meta.get(k))

    # группы
    links = meta.get("links", {}) or {}
    if "canonical" in links:
        push("canonical", links["canonical"])
    if "icon" in links:
        push("icon", links["icon"])
    alt = links.get("alternate", {}) or {}
    for lang, href in alt.items():
        push(f"alternate:{lang}", href)

    for group in ("og", "twitter", "ms", "apple"):
        g = meta.get(group, {}) or {}
        for k, v in g.items():
            push(f"{group}:{k}", v)

    # прочее - если в meta попали ключи, которых мы явно не перечислили
    special = {"links", "og", "twitter", "ms", "apple"}
    for k, v in meta.items():
        if k in special:
            continue
        if k in {
            "title",
            "description",
            "keywords",
            "robots",
            "viewport",
            "author",
            "generator",
        }:
            continue
        push(k, v)

    # 2) добор из сырого HTML
    extras = scan_head_extras(ps.html or "")
    for k, v in extras:
        push(k, v)

    return items


# VIEWS


@extend_schema(
    tags=["Panel"],
    summary="Get page metadata",
    description="Возвращает список метаданных из последнего снимка (ps.meta + добор из <head>).",
    responses={200: MetaItemSer(many=True)},
)
class MetadataView(APIView):
    """GET /panel/metadata/ → Array<MetaItem>"""

    def get(self, request):
        ps = _latest_snapshot()
        if not ps:
            return Response([], status=status.HTTP_200_OK)

        # на будущее: при необходимости можно перестроить meta из html:
        # rebuilt = extract_metadata(ps.html or "")
        # ... объединить rebuilt + ps.meta

        items = _meta_items_from_snapshot(ps)
        data = MetaItemSer(items, many=True).data
        return Response(data, status=status.HTTP_200_OK)


@extend_schema(
    tags=["Panel"],
    summary="Get DOM tree",
    description="Возвращает DOM-дерево из последнего снимка (облегчённая структура).",
    responses={200: DomNodeSer},
)
class DomView(APIView):
    """GET /panel/dom/ -> DomNode"""

    def get(self, request):
        ps = _latest_snapshot()
        if not ps:
            return Response(
                {"id": "empty", "tag": "document"}, status=status.HTTP_200_OK
            )
        tree = html_to_dom_tree(ps.html)
        data = DomNodeSer(tree).data
        return Response(data)


@extend_schema(
    tags=["Panel"],
    summary="Get extracted page text",
    description="Возвращает очищённый и разрезанный на читаемые фрагменты текст.",
    responses={200: PageTextSer},
)
class TextView(APIView):
    """GET /panel/text/ -> { id: number, content: string[] }"""

    def get(self, request):
        ps = _latest_snapshot()
        if not ps:
            return Response(PageTextSer({"id": 0, "content": []}).data)

        chunks = extract_readable_chunks(ps.text or "")
        payload = {"id": ps.id, "content": chunks}
        return Response(PageTextSer(payload).data)
