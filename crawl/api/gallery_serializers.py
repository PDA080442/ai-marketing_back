from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from django.conf import settings
from rest_framework import serializers

# Pillow опционален: если его нет - просто не сможем прочитать размеры
try:
    from PIL import Image  # type: ignore
except Exception:  # noqa: BLE001
    Image = None  # type: ignore


# ============================ helpers =====================================


def _norm_rel(rel_path: str) -> str:
    """
    Нормализуем относительный путь: убираем ведущие слэши/бэкслэши

    Это важно!, потому что операторы вида: Path(MEDIA_ROOT) / "/foo.png" -> "/foo.png"
    съедают MEDIA_ROOT, и путь становится абсолютным от корня
    """
    return str(rel_path).lstrip("/\\")


def _image_size(full_path: Path) -> Tuple[int, int]:
    """Безопасно читаем размер изображения (или (0, 0) при ошибке/отсутствии PIL)"""
    if not Image:
        return (0, 0)
    try:
        with Image.open(full_path) as im:
            return (int(im.width), int(im.height))
    except Exception:  # noqa: BLE001
        return (0, 0)


def _norm_token(s: str) -> str:
    """Токен в каноничном виде (без дефисов)"""
    return (s or "").replace("-", "").strip()


def _with_dashes(t: str) -> str:
    """32-символьный hex -> UUID с дефисами (для поиска Scan.token)"""
    t = (t or "").strip()
    if len(t) == 32:
        return f"{t[0:8]}-{t[8:12]}-{t[12:16]}-{t[16:20]}-{t[20:32]}"
    return t


# ========================== query serializers =============================


class GalleryListQuerySer(serializers.Serializer):
    """
    Валидатор/интерпретатор query-параметров списка скриншотов

    Задача — принять параметры запроса, проверить/нормализовать их и применить к базовому QuerySet
    """

    token = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text="Токен батча (UUID с дефисами или 32-hex без дефисов). "
        "Если передан — вернутся скриншоты только этого батча.",
    )
    limit = serializers.IntegerField(
        required=False,
        min_value=1,
        max_value=200,
        help_text="Максимум элементов (1–200). По умолчанию 20.",
    )

    DEFAULT_LIMIT = 20

    # --- внутренние поля после валидации ---
    _token_norm: str | None = None
    _token_dash: str | None = None

    def validate_token(self, value: str) -> str:
        norm = _norm_token(value)
        self._token_norm = norm or None
        self._token_dash = _with_dashes(norm) if norm else None
        return value

    def validate_limit(self, value: int | None) -> int:
        return value or self.DEFAULT_LIMIT

    # Основная бизнес-логика фильтрации/ограничения списка:
    def apply(self, base_qs):
        """
        Применяет фильтры к переданному QuerySet(PageSnapshot)
        Возвращает уже ограниченный и отсортированный QS
        """
        qs = base_qs

        # Фильтр по токену: находим Scan по токену и берём его снапшоты
        if self._token_norm:
            from crawl.models import Scan  # локальный импорт во избежание циклов

            scan = (
                Scan.objects.filter(
                    token__in=[self._token_dash, self.initial_data.get("token")]
                )
                .order_by("-id")
                .first()
            )
            if scan:
                qs = qs.filter(job__scan=scan)
            else:
                # Если батч по токену не найден — ничего не возвращаем
                qs = qs.none()

        limit = self.validated_data.get("limit", self.DEFAULT_LIMIT)
        return qs.order_by("-id")[:limit]


# ============================ DTO serializers ==============================


class ScreenshotItemSer(serializers.Serializer):
    """
    НЕ ModelSerializer
    Мы сериализуем объект PageSnapshot, но всю логику получения URL, alt, размеров и т.п. держим здесь
    """

    id = serializers.CharField()
    url = serializers.CharField()  # абсолютный MEDIA URL
    alt = serializers.CharField()
    width = serializers.IntegerField()
    height = serializers.IntegerField()
    pageTitle = serializers.CharField(required=False, allow_blank=True)
    createdAt = serializers.DateTimeField(required=False, allow_null=True)

    @staticmethod
    def _abs_media_url(request, rel_path: str) -> str:
        """
        Строит абсолютный URL к файлу в MEDIA
        Всегда приводим путь к относительному (без ведущего слэша)
        """
        from django.utils.encoding import iri_to_uri
        from urllib.parse import urljoin

        base = (settings.MEDIA_URL or "/media/").rstrip("/") + "/"
        rel_url = iri_to_uri(urljoin(base, _norm_rel(rel_path)))
        return request.build_absolute_uri(rel_url)

    @classmethod
    def build_item(cls, ps, request) -> Dict[str, Any]:
        """
        Собирает словарь для одного PageSnapshot
        Здесь же безопасно читаем размеры файла
        """
        rel = _norm_rel(ps.screenshot)  # путь относительно MEDIA_ROOT
        full = Path(settings.MEDIA_ROOT) / rel
        width, height = _image_size(full)

        return {
            "id": str(ps.id),
            "url": cls._abs_media_url(request, rel),
            "alt": (ps.meta or {}).get("title") or ps.final_url or ps.url,
            "width": width,
            "height": height,
            "pageTitle": (ps.meta or {}).get("title", ""),
            "createdAt": getattr(getattr(ps, "job", None), "finished_at", None),
        }

    @classmethod
    def from_queryset(cls, qs: Iterable, request) -> List[Dict[str, Any]]:
        """Удобный конструктор для списка — превращаем QuerySet в массив словарей"""
        return [cls.build_item(ps, request) for ps in qs]


class ScreenshotDownloadSer(serializers.Serializer):
    """
    Ответ на /gallery/screenshot/{id}/download/
    """

    id = serializers.CharField()
    url = serializers.CharField()  # ссылка, по которой фронт скачает файл
    fileName = serializers.CharField()  # рекомендованное имя файла

    # Вынесли всю логику проверки существования в сериализатор — чтобы облегчить вьюху
    @classmethod
    def build_for_pk(cls, pk: str, request) -> Dict[str, Any]:
        """
        Находит PageSnapshot по pk, проверяет наличие скриншота и файла на диске и возвращает готовый DTO
        Бросает Http404 при любой проблеме
        """
        from django.http import Http404
        from crawl.models import PageSnapshot

        try:
            ps = PageSnapshot.objects.get(pk=pk)
        except PageSnapshot.DoesNotExist:
            raise Http404

        if not ps.screenshot:
            raise Http404

        rel = _norm_rel(ps.screenshot)
        full = Path(settings.MEDIA_ROOT) / rel
        if not full.exists():
            raise Http404

        url = ScreenshotItemSer._abs_media_url(request, rel)
        file_name = full.name
        return {"id": str(ps.id), "url": url, "fileName": file_name}
