# crawl/api/panel_serializers.py
from rest_framework import serializers


class MetaTypeSer(serializers.Serializer):
    id = serializers.CharField()
    name = serializers.CharField()
    value = serializers.CharField()


class DomNodeTypeSer(serializers.Serializer):
    id = serializers.CharField()
    tag = serializers.CharField()
    attributes = serializers.DictField(child=serializers.CharField(), required=False)
    children = serializers.ListField(child=serializers.DictField(), required=False)


class PageTextSer(serializers.Serializer):
    id = serializers.IntegerField()
    content = serializers.ListField(
        child=serializers.CharField(),
        allow_empty=True,
    )
