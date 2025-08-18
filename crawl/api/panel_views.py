# crawl/api/panel_views.py
from __future__ import annotations
from typing import List

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from drf_spectacular.utils import extend_schema, OpenApiResponse, OpenApiParameter




from crawl.models import PageSnapshot
from crawl.services.dom import html_to_dom_tree
from .panel_serializers import MetaTypeSer, DomNodeTypeSer, PageTextSer


def _latest_snapshot() -> PageSnapshot | None:
    return PageSnapshot.objects.order_by("-id").first()

@extend_schema(
    tags=["Panel"],
    summary="Get page metadata",
    description="Возвращает список метаданных из последнего снимка страницы",
    responses={200: MetaTypeSer(many=True)},
)
class MetadataView(APIView):
    """
    GET /panel/metadata/  -> Array<MetaType>
    Разворачиваем PageSnapshot.meta в плоский список name/value по требованиям фронта.
    """

    def get(self, request):
        ps = _latest_snapshot()
        if not ps:
            return Response([], status=status.HTTP_200_OK)

        items: List[dict] = []

        def push(k: str, v):
            if v is None:
                return
            items.append({"id": k, "name": k, "value": str(v)})

        # базовые поля
        for k in (
            "title",
            "description",
            "keywords",
            "robots",
            "viewport",
            "author",
            "generator",
        ):
            if k in (ps.meta or {}):
                push(k, ps.meta.get(k))

        # links
        links = (ps.meta or {}).get("links", {})
        if isinstance(links, dict):
            if "canonical" in links:
                push("canonical", links["canonical"])
            if "icon" in links:
                push("icon", links["icon"])
            alt = links.get("alternate", {})
            if isinstance(alt, dict):
                for lang, href in alt.items():
                    push(f"alternate:{lang}", href)

        # группы og / twitter / ms / apple → в виде group:key
        for group in ("og", "twitter", "ms", "apple"):
            g = (ps.meta or {}).get(group, {})
            if isinstance(g, dict):
                for k, v in g.items():
                    push(f"{group}:{k}", v)

        # всё остальное — как есть
        special = {"links", "og", "twitter", "ms", "apple"}
        for k, v in (ps.meta or {}).items():
            if k in special:
                continue
            if k not in {
                "title",
                "description",
                "keywords",
                "robots",
                "viewport",
                "author",
                "generator",
            }:
                push(k, v)

        data = MetaTypeSer(items, many=True).data
        return Response(data)

@extend_schema(
    tags=["Panel"],
    summary="Get DOM tree",
    description="Возвращает DOM-структуру (дерево) из последнего снимка страницы",
    responses={200: DomNodeTypeSer},
)
class DomView(APIView):
    """
    GET /panel/dom/  -> DomNodeType
    """

    def get(self, request):
        ps = _latest_snapshot()
        if not ps:
            return Response(
                {"id": "empty", "tag": "document"}, status=status.HTTP_200_OK
            )
        tree = html_to_dom_tree(ps.html)
        data = DomNodeTypeSer(tree).data
        return Response(data)

@extend_schema(
    tags=["Panel"],
    summary="Get extracted page text",
    description="Возвращает извлечённый из последнего снимка текст страницы",
    responses={200: PageTextSer},
)
class TextView(APIView):
    """
    GET /panel/text/ -> PageText
    content = PageSnapshot.text
    """

    def get(self, request):
        ps = _latest_snapshot()
        payload = (
            {"id": ps.id, "content": ps.text or ""} if ps else {"id": 0, "content": ""}
        )
        return Response(PageTextSer(payload).data)
