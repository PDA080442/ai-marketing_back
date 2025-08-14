"""
Сериализаторы для эндпоинта POST /input/urls/
Вход:  { "url": ["example.com", "https://site.com?q=1", ...] }
Выход: { "valid": [...], "invalid": [...] }

Логика нормализации в crawl/utils/urls.py
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple
from rest_framework import serializers

from .models import CrawlJob
from .utils.urls import normalize_url


class InputUrlsSerializer(serializers.Serializer):
    """
    Принимает список строковых URL, валидирует и нормализует.
    В .validated_data добавляет два списка:
      - valid:   [{ "original": <исходная>, "normalized": <нормализованная> }, ...]
      - invalid: [{ "original": <исходная>, "reason": <код_причины> }, ...]
    """

    url = serializers.ListField(
        child=serializers.CharField(allow_blank=True, allow_null=True),
        allow_empty=False,
        help_text="Array of URLs as strings",
    )

    # Коды причин для фронта (чтобы были стабильные значения)
    REASONS = {
        "empty",
        "disallowed_scheme",
        "empty_host",
        "too_long",
        "invalid_format",  # зарезервировано, если расширишь правила
        "private_address",
        "duplicate_in_batch",
    }

    def validate(self, attrs: Dict[str, Any]) -> Dict[str, Any]:
        raw_urls: List[str] = attrs["url"]

        valid: List[Dict[str, str]] = []
        invalid: List[Dict[str, str]] = []
        seen_normalized: set[str] = set()

        for raw in raw_urls:
            ok, normalized, reason = normalize_url(raw)

            if not ok:
                invalid.append(
                    {"original": raw or "", "reason": reason or "invalid_format"}
                )
                continue

            # Дедупликация внутри одного запроса
            if normalized in seen_normalized:
                invalid.append({"original": raw or "", "reason": "duplicate_in_batch"})
                continue

            seen_normalized.add(normalized)
            valid.append({"original": raw or "", "normalized": normalized})

        attrs["valid"] = valid
        attrs["invalid"] = invalid
        return attrs


# Сериализаторы для ответа (делают схему стабильной и самодокументируемой)


class ValidUrlSerializer(serializers.Serializer):
    original = serializers.CharField()
    normalized = serializers.CharField()


class InvalidUrlSerializer(serializers.Serializer):
    original = serializers.CharField()
    reason = serializers.CharField()


class UrlsValidationResponseSerializer(serializers.Serializer):
    valid = ValidUrlSerializer(many=True)
    invalid = InvalidUrlSerializer(many=True)


class CreatedJobSerializer(serializers.ModelSerializer):
    class Meta:
        model = CrawlJob
        fields = ("id", "url", "status")


class CreateJobsResponseSerializer(serializers.Serializer):
    token = serializers.CharField()
    created = CreatedJobSerializer(many=True)
    from .serializers import InvalidUrlSerializer as _Invalid

    invalid = _Invalid(many=True)


class QueueProgressSerializer(serializers.Serializer):
    # Ровно те три статуса, которые ожидает фронт
    status = serializers.ChoiceField(choices=["queued", "processing", "done"])


class QueueItemSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    url = serializers.CharField()
    progress = QueueProgressSerializer()


class QueueListResponseSerializer(serializers.Serializer):
    # Возвращает объект с массивом items
    items = QueueItemSerializer(many=True)
