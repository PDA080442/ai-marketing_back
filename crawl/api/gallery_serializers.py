from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from django.conf import settings
from rest_framework import serializers

# Pillow опционален: если его нет — просто не сможем прочитать размеры
try:
    from PIL import Image  # type: ignore
except Exception:  # noqa: BLE001
    Image = None  # type: ignore


# ----------------------------- helpers ----------------------------------


def _norm_rel(rel_path: str) -> str:
    """
    Нормализуем относительный путь: убираем ведущие слэши/бэкслэши.
    Это важно, т.к. Path(MEDIA_ROOT) / "/foo.png" => "/foo.png" (MEDIA_ROOT теряется).
    """
    return str(rel_path).lstrip("/\\")


def _image_size(full_path: Path) -> Tuple[int, int]:
    """
    Безопасно читаем размер изображения (или (0, 0) при ошибке/отсутствии PIL).
    """
    if not Image:
        return (0, 0)
    try:
        with Image.open(full_path) as im:
            return (int(im.width), int(im.height))
    except Exception:  # noqa: BLE001
        return (0, 0)


# --------------------------- serializers ---------------------------------


class ScreenshotItemSer(serializers.Serializer):
    """
    НЕ ModelSerializer. Мы сериализуем объект PageSnapshot,
    но всю логику получения URL, alt, размеров и т.п. держим здесь.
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
        Строит абсолютный URL к файлу в MEDIA.
        Всегда приводим путь к относительному (без ведущего слэша).
        """
        from django.utils.encoding import iri_to_uri
        from urllib.parse import urljoin

        base = (settings.MEDIA_URL or "/media/").rstrip("/") + "/"
        rel_url = iri_to_uri(urljoin(base, _norm_rel(rel_path)))
        return request.build_absolute_uri(rel_url)

    @classmethod
    def build_item(cls, ps, request) -> Dict[str, Any]:
        """
        Собирает словарь для одного PageSnapshot.
        Здесь же безопасно читаем размеры файла.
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
        """
        Удобный конструктор для списка — превращаем QuerySet в массив словарей.
        """
        return [cls.build_item(ps, request) for ps in qs]


class ScreenshotDownloadSer(serializers.Serializer):
    """
    Ответ на /gallery/screenshot/{id}/download/
    """

    id = serializers.CharField()
    url = serializers.CharField()  # ссылка, по которой фронт скачает файл
    fileName = serializers.CharField()  # рекомендованное имя файла

    @classmethod
    def from_snapshot(cls, ps, request) -> Dict[str, Any]:
        rel = _norm_rel(ps.screenshot)
        url = ScreenshotItemSer._abs_media_url(request, rel)
        file_name = Path(settings.MEDIA_ROOT, rel).name
        return {"id": str(ps.id), "url": url, "fileName": file_name}
