# crawl/api/gallery_views.py
from __future__ import annotations
from pathlib import Path

from django.conf import settings
from django.http import Http404
from rest_framework.response import Response
from rest_framework.views import APIView

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema

from crawl.models import PageSnapshot
from .gallery_serializers import ScreenshotDownloadSer, ScreenshotItemSer


@extend_schema(
    tags=["Gallery"],
    summary="List page screenshots",
    description="Возвращает список доступных скриншотов с метаданными",
    responses={200: ScreenshotItemSer(many=True)},
)
class ScreenshotListView(APIView):
    """
    GET /gallery/screenshot/ -> ScreenshotItem[]
    """

    DEFAULT_LIMIT = 20

    def get(self, request):
        limit = int(request.query_params.get("limit", self.DEFAULT_LIMIT))
        qs = PageSnapshot.objects.exclude(screenshot="").order_by("-id")[:limit]

        # Формируем данные через класс-утилиту сериализатора
        items = ScreenshotItemSer.from_queryset(qs, request)
        return Response(items)


@extend_schema(
    tags=["Gallery"],
    summary="Download screenshot by ID",
    description="Возвращает ссылку на файл скриншота и рекомендуемое имя",
    parameters=[
        OpenApiParameter(
            name="pk",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.PATH,
            description="ID PageSnapshot",
            required=True,
        )
    ],
    responses={200: ScreenshotDownloadSer},
)
class ScreenshotDownloadView(APIView):
    """
    GET /gallery/screenshot/{id}/download/ -> ScreenshotDownload
    (фронт получает JSON с url и fileName; скачивание делает по url)
    """

    def get(self, request, pk: str):
        try:
            ps = PageSnapshot.objects.get(pk=pk)
        except PageSnapshot.DoesNotExist:
            raise Http404

        if not ps.screenshot:
            raise Http404

        # Дополнительная страховка: файл действительно существует?
        full = Path(settings.MEDIA_ROOT) / ps.screenshot
        if not full.exists():
            raise Http404

        data = ScreenshotDownloadSer.from_snapshot(ps, request)
        return Response(data)
