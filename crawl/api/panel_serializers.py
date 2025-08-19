from __future__ import annotations

from rest_framework import serializers


class MetaItemSer(serializers.Serializer):
    """Плоская пара метаданных для таблицы в UI"""

    id = serializers.CharField()
    name = serializers.CharField()
    value = serializers.CharField()


class DomNodeSer(serializers.Serializer):
    """
    Упрощённый узел DOM для превью
    """

    id = serializers.CharField()
    tag = serializers.CharField()
    attributes = serializers.DictField(child=serializers.CharField(), required=False)
    children = serializers.ListField(child=serializers.DictField(), required=False)


class PageTextSer(serializers.Serializer):
    """Идентификатор снапшота + массив текстовых фрагментов"""

    id = serializers.IntegerField()
    content = serializers.ListField(
        child=serializers.CharField(allow_blank=False, trim_whitespace=True),
        allow_empty=True,
    )
