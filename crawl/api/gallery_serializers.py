# crawl/api/gallery_serializers.py
from rest_framework import serializers


class ScreenshotItemSer(serializers.Serializer):
    id = serializers.CharField()
    url = serializers.CharField()  # допускаем относительный MEDIA URL
    alt = serializers.CharField()
    width = serializers.IntegerField()
    height = serializers.IntegerField()
    pageTitle = serializers.CharField(required=False, allow_blank=True)
    createdAt = serializers.DateTimeField(required=False, allow_null=True)


class ScreenshotDownloadSer(serializers.Serializer):
    id = serializers.CharField()
    url = serializers.CharField()      # ссылка, по которой фронт скачает файл
    fileName = serializers.CharField() # предлагаемое имя файла
