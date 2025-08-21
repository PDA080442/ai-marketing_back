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


# ----------------------------- helpers ----------------------------------


def _norm_rel(rel_path: str) -> str:
    """
    Нормализуем относительный путь к файлу (убираем ведущий слэш/бэкслэш),
    чтобы при склейке с MEDIA_ROOT не терять корень.
    """
    return str(rel_path).lstrip("/\\")


def _norm_token(s: str) -> str:
    """Токен в каноничном виде (без дефисов)."""
    return (s or "").replace("-", "").strip()


def _with_dashes(t: str) -> str:
    """32-символьный hex → UUID с дефисами (для поиска Scan.token)."""
    t = (t or "").strip()
    if len(t) == 32:
        return f"{t[0:8]}-{t[8:12]}-{t[12:16]}-{t[16:20]}-{t[20:32]}"
    return t


# ------------------------------- views -----------------------------------


@extend_schema(
    tags=["Gallery"],
    summary="List page screenshots",
    description=(
        "Возвращает список доступных скриншотов с метаданными. "
        "Можно передать `token` батча, чтобы отфильтровать только свои скриншоты. "
        "`limit` по умолчанию 20."
    ),
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            required=False,
            description="Batch token (uuid с дефисами или 32-hex без дефисов)",
        ),
        OpenApiParameter(
            name="limit",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            required=False,
            description="Максимум элементов (по умолчанию 20)",
        ),
    ],
    responses={200: ScreenshotItemSer(many=True)},
)
class ScreenshotListView(APIView):
    """
    GET /gallery/screenshot/?token=...&limit=...
    → Array<ScreenshotItemSer>
    """

    DEFAULT_LIMIT = 20

    def get(self, request):
        from crawl.models import Scan  # импорт здесь, чтобы избежать циклов

        limit = int(request.query_params.get("limit", self.DEFAULT_LIMIT))
        raw = request.query_params.get("token") or ""
        token = _norm_token(raw)

        qs = PageSnapshot.objects.exclude(screenshot="")

        if token:
            # Ищем батч по токену (с/без дефисов) и берём все его снапшоты
            td = _with_dashes(token)
            scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()
            if scan:
                qs = qs.filter(job__scan=scan)
            else:
                # Если Scan не нашли — вернём пусто, чтобы не светить чужие скрины
                qs = qs.none()

        qs = qs.order_by("-id")[:limit]

        # Формируем DTO через утилиту сериализатора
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

        # Нет значения поля — считаем, что файла нет
        if not ps.screenshot:
            raise Http404

        # ВАЖНО: нормализуем путь перед проверкой существования
        rel = _norm_rel(ps.screenshot)
        full = Path(settings.MEDIA_ROOT) / rel
        if not full.exists():
            # Файла действительно нет в файловой системе → 404
            raise Http404

        data = ScreenshotDownloadSer.from_snapshot(ps, request)
        return Response(data)
