from __future__ import annotations

from rest_framework.response import Response
from rest_framework.views import APIView

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema

from crawl.models import PageSnapshot
from .gallery_serializers import (
    GalleryListQuerySer,
    ScreenshotDownloadSer,
    ScreenshotItemSer,
)


# ================================ Views ====================================


@extend_schema(
    tags=["Gallery"],
    summary="Список скриншотов страниц",
    description=(
        "Возвращает список доступных скриншотов с метаданными.\n\n"
        "- Передайте `token`, чтобы получить только скриншоты своего батча "
        "(UUID с дефисами или 32-hex без дефисов).\n"
        "- Параметр `limit` ограничивает количество элементов (по умолчанию 20, максимум 200)."
    ),
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            required=False,
            description="Токен батча (UUID с дефисами или 32-hex без дефисов).",
        ),
        OpenApiParameter(
            name="limit",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            required=False,
            description="Ограничение количества элементов (1–200, по умолчанию 20).",
        ),
    ],
    responses={200: ScreenshotItemSer(many=True)},
)
class ScreenshotListView(APIView):
    """
    GET /gallery/screenshot/?token=...&limit=... -> Array<ScreenshotItem>

    Валидируем параметры и передаём их сериализатору для применения к QuerySet
    """

    def get(self, request):
        # Валидируем query-параметры и превращаем их в правила для QS
        qser = GalleryListQuerySer(data=request.query_params)
        qser.is_valid(raise_exception=True)

        base_qs = PageSnapshot.objects.exclude(screenshot="")
        qs = qser.apply(base_qs)

        items = ScreenshotItemSer.from_queryset(qs, request)
        return Response(items)


@extend_schema(
    tags=["Gallery"],
    summary="Скачать скриншот по ID",
    description=(
        "Возвращает JSON с полем `url` (абсолютная ссылка на файл в MEDIA) "
        "и полем `fileName` (рекомендованное имя файла)."
    ),
    responses={200: ScreenshotDownloadSer},
)
class ScreenshotDownloadView(APIView):
    """
    GET /gallery/screenshot/{id}/download/ -> ScreenshotDownload

    Вся проверка и сборка ответа вынесены в сериализатор `ScreenshotDownloadSer`
    """

    def get(self, request, pk: str):
        data = ScreenshotDownloadSer.build_for_pk(pk, request)
        return Response(data)
