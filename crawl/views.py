from __future__ import annotations

from uuid import UUID
from django.shortcuts import get_object_or_404
from django.db import transaction
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from .models import CrawlJob, Scan
from .serializers import (
    InputUrlsSerializer,
    CreatedJobSerializer,
    CreateJobsResponseSerializer,
    QueueListResponseSerializer,
)


class InputUrlsCreateView(APIView):
    """
    POST /input/urls/
    Принимает массив URL'ов, валидирует/нормализует, создаёт CrawlJob со статусом 'queued',
    группируя их в Scan с уникальным token. Возвращает token + created + invalid.
    """

    def post(self, request, *args, **kwargs):
        from .tasks import process_crawl_job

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

            # Сразу ставит каждую задачу в очередь Celery
            for job in created_jobs:
                async_res = process_crawl_job.delay(
                    job.id
                )  # отправляет в Redis брокеру
                job.celery_task_id = async_res.id  # сохраняет ID задачи
                job.save(update_fields=["celery_task_id"])

        # 3) Сериализует ответ c token
        payload = {
            "token": str(scan.token),
            "created": CreatedJobSerializer(created_jobs, many=True).data,
            "invalid": invalid,
        }
        out = CreateJobsResponseSerializer(data=payload)
        out.is_valid(raise_exception=True)  # страховка схемы

        return Response(out.validated_data, status=status.HTTP_201_CREATED)


class QueueListView(APIView):
    """
    GET /queue?token=<uuid>
    (дополнительно поддерживает форму: /queue?<uuid> — как на фронте)
    Отдаёт список {id, url, progress:{status}} для всех заданий
    """

    def get(self, request, *args, **kwargs):
        # 1) Достаёт токен из query-параметров
        token_str = request.query_params.get("token")
        if not token_str:
            # Поддержка нестандартного варианта `?{uuid}` без ключа:
            raw_qs = request.META.get("QUERY_STRING", "").strip()
            if raw_qs:
                token_str = raw_qs.split("&", 1)[0]  # берёт первую часть как токен

        # Валидирует UUID
        try:
            token = UUID(token_str)
        except Exception:
            return Response(
                {"detail": "invalid_token"}, status=status.HTTP_400_BAD_REQUEST
            )

        # 2) Находит батч и его задания
        scan = get_object_or_404(Scan, token=token)
        jobs = (
            CrawlJob.objects.filter(scan=scan)
            .order_by("id")
            .only("id", "url", "status")
        )

        # 3) Маппинг статусов БД на фронт
        # queued -> queued
        # running -> processing
        # done -> done
        # error -> done
        def to_front_status(db_status: str) -> str:
            if db_status == "running":
                return "processing"
            if db_status in ("done", "error"):
                return "done"
            return "queued"

        items = [
            {
                "id": job.id,
                "url": job.url,
                "progress": {"status": to_front_status(job.status)},
            }
            for job in jobs
        ]

        out = QueueListResponseSerializer({"items": items})
        return Response(out.data, status=status.HTTP_200_OK)
