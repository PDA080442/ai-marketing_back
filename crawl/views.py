from __future__ import annotations

from django.db import transaction
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from .models import CrawlJob
from .serializers import (
    InputUrlsSerializer,
    CreatedJobSerializer,
    CreateJobsResponseSerializer,
)


class InputUrlsCreateView(APIView):
    """
    POST /input/urls/
    Принимает массив URL'ов, валидирует/нормализует, создаёт CrawlJob со статусом 'queued'.
    Возвращает списки созданных и отклонённых.
    """

    def post(self, request, *args, **kwargs):
        # 1) Валидация входа (нормализация, дедупликация в батче)
        inp = InputUrlsSerializer(data=request.data)
        inp.is_valid(raise_exception=True)
        valid = inp.validated_data["valid"]
        invalid = inp.validated_data["invalid"]

        if not valid:
            # Ни один URL не прошёл валидацию — отдаём 400 с причинами
            return Response(
                {"detail": "no_valid_urls", "invalid": invalid},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 2) Создание заданий
        # В PoC просто создаёт по каждому валидному URL новую запись.
        jobs_to_create = [CrawlJob(url=item["normalized"]) for item in valid]

        with transaction.atomic():
            created_jobs = CrawlJob.objects.bulk_create(jobs_to_create)
            # Postgres вернёт PK сразу

        # 3) Ответ
        created_payload = CreatedJobSerializer(created_jobs, many=True).data
        resp = {"created": created_payload, "invalid": invalid}

        # Сериалайзер ответа зафиксирует схему (поймает ошибки, если формат не совпадает)
        out = CreateJobsResponseSerializer(data=resp)
        out.is_valid(raise_exception=True)

        return Response(out.validated_data, status=status.HTTP_201_CREATED)
