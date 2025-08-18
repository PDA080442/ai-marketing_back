# crawl/api/gallery_views.py
from __future__ import annotations
from pathlib import Path
from urllib.parse import urljoin

from django.conf import settings
from django.http import Http404
from django.utils.encoding import iri_to_uri
from rest_framework.views import APIView
from rest_framework.response import Response

from drf_spectacular.utils import extend_schema, OpenApiResponse, OpenApiParameter
from drf_spectacular.types import OpenApiTypes

from crawl.models import PageSnapshot
from .gallery_serializers import ScreenshotItemSer, ScreenshotDownloadSer

# Pillow опционален: размеры выставим в 0, если нет
try:
    from PIL import Image  # type: ignore
except Exception:
    Image = None  # type: ignore


def _abs_media_url(request, rel_path: str) -> str:
    """
    Делает абсолютный URL для отдачи фронту.
    Пример: /media/screenshots/.. -> http://localhost:8000/media/screenshots/..
    """
    base = settings.MEDIA_URL.rstrip("/") + "/"
    rel_url = iri_to_uri(urljoin(base, str(rel_path).lstrip("/")))
    return request.build_absolute_uri(rel_url)


def _get_image_size(full_path: Path) -> tuple[int, int]:
    if not Image:
        return (0, 0)
    try:
        with Image.open(full_path) as im:
            return im.width, im.height
    except Exception:
        return (0, 0)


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

        items = []
        for ps in qs:
            rel = ps.screenshot  # ожидаем путь внутри MEDIA_ROOT/MEDIA_URL
            full = Path(settings.MEDIA_ROOT) / rel
            width, height = _get_image_size(full)
            items.append(
                {
                    "id": str(ps.id),
                    "url": _abs_media_url(request, rel),
                    "alt": (ps.meta or {}).get("title") or ps.final_url or ps.url,
                    "width": width,
                    "height": height,
                    "pageTitle": (ps.meta or {}).get("title", ""),
                    "createdAt": (
                        getattr(ps.job, "finished_at", None)
                        if getattr(ps, "job", None)
                        else None
                    ),
                }
            )

        return Response(ScreenshotItemSer(items, many=True).data)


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

        rel = ps.screenshot
        full = Path(settings.MEDIA_ROOT) / rel
        if not full.exists():
            raise Http404

        data = {
            "id": str(ps.id),
            "url": _abs_media_url(request, rel),
            "fileName": full.name,
        }
        return Response(ScreenshotDownloadSer(data).data)
