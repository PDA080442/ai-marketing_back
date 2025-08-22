from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema

from .panel_serializers import (
    DomNodeSer,
    MetaItemSer,
    PageTextSer,
    PanelQuerySer,
)


# ================================ Views ====================================


@extend_schema(
    tags=["Панель"],
    summary="Метаданные страницы",
    description=(
        "Возвращает список метаданных (объединение распарсенного `ps.meta` и добора из `<head>`). "
        "Если параметр `snapshot_id` не указан — используется последний снимок."
    ),
    parameters=[
        OpenApiParameter(
            name="snapshot_id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            required=False,
            description="ID снимка страницы (опционально).",
        ),
    ],
    responses={200: MetaItemSer(many=True)},
)
class MetadataView(APIView):
    """GET /panel/metadata/ -> Array<MetaItem>"""

    def get(self, request):
        q = PanelQuerySer(data=request.query_params)
        q.is_valid(raise_exception=True)

        ps = q.choose_snapshot()
        if not ps:
            # Нечего показывать - вернём пустой массив
            return Response([], status=status.HTTP_200_OK)

        items = MetaItemSer.list_from_snapshot(ps)
        data = MetaItemSer(items, many=True).data
        return Response(data, status=status.HTTP_200_OK)


@extend_schema(
    tags=["Панель"],
    summary="DOM-дерево страницы",
    description=(
        "Возвращает облегчённое DOM-дерево для превью. "
        "Если `snapshot_id` не указан — используется последний снимок."
    ),
    parameters=[
        OpenApiParameter(
            name="snapshot_id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            required=False,
            description="ID снимка страницы (опционально).",
        ),
    ],
    responses={200: DomNodeSer},
)
class DomView(APIView):
    """GET /panel/dom/ -> DomNode"""

    def get(self, request):
        q = PanelQuerySer(data=request.query_params)
        q.is_valid(raise_exception=True)

        ps = q.choose_snapshot()
        if not ps:
            # Возвращаем валидный «пустой» корень документа
            return Response(
                {"id": "empty", "tag": "document"}, status=status.HTTP_200_OK
            )

        tree = DomNodeSer.from_snapshot(ps)
        data = DomNodeSer(tree).data
        return Response(data, status=status.HTTP_200_OK)


@extend_schema(
    tags=["Панель"],
    summary="Текстовые фрагменты страницы",
    description=(
        "Возвращает очищённый и разбитый на читаемые фрагменты текст страницы. "
        "Если `snapshot_id` не указан — используется последний снимок."
    ),
    parameters=[
        OpenApiParameter(
            name="snapshot_id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            required=False,
            description="ID снимка страницы (опционально).",
        ),
    ],
    responses={200: PageTextSer},
)
class TextView(APIView):
    """GET /panel/text/ -> { id: number, content: string[] }"""

    def get(self, request):
        q = PanelQuerySer(data=request.query_params)
        q.is_valid(raise_exception=True)

        ps = q.choose_snapshot()
        if not ps:
            # Структура ответа валидна для схемы, но данных нет
            return Response(
                PageTextSer({"id": 0, "content": []}).data, status=status.HTTP_200_OK
            )

        payload = PageTextSer.build_for_snapshot(ps)
        return Response(PageTextSer(payload).data, status=status.HTTP_200_OK)
