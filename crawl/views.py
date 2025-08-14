from __future__ import annotations

from django.db import transaction
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from .models import CrawlJob, Scan
from .serializers import (
    InputUrlsSerializer,
    CreatedJobSerializer,
    CreateJobsResponseSerializer,
)


class InputUrlsCreateView(APIView):
    """
    POST /input/urls/
    Принимает массив URL'ов, валидирует/нормализует, создаёт CrawlJob со статусом 'queued',
    группируя их в Scan с уникальным token. Возвращает token + created + invalid.
    """

    def post(self, request, *args, **kwargs):
        # 1) Валидирует вход
        inp = InputUrlsSerializer(data=request.data)
        inp.is_valid(raise_exception=True)
        valid = inp.validated_data["valid"]
        invalid = inp.validated_data["invalid"]

        if not valid:
            return Response(
                {"detail": "no_valid_urls", "invalid": invalid},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 2) Создаёт партию (Scan) и джобы в транзакции
        with transaction.atomic():
            scan = Scan.objects.create(
                title="Input batch"
            )  # token генерится автоматически
            jobs_to_create = [
                CrawlJob(scan=scan, url=item["normalized"]) for item in valid
            ]
            created_jobs = CrawlJob.objects.bulk_create(jobs_to_create)

        # 3) Сериализует ответ c token
        payload = {
            "token": str(scan.token),
            "created": CreatedJobSerializer(created_jobs, many=True).data,
            "invalid": invalid,
        }
        out = CreateJobsResponseSerializer(data=payload)
        out.is_valid(raise_exception=True)  # страховка схемы

        return Response(out.validated_data, status=status.HTTP_201_CREATED)
