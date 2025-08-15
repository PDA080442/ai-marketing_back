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
    QueueTokenQuerySerializer,
    QueueListResponseSerializer,
    QueueDeleteSerializer,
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


class QueueLinkListView(APIView):
    """
    GET /queue/link?token=<uuid>
    Отдаёт список {id, url, progress:{status}} для батча по token
    """

    def get(self, request, *args, **kwargs):
        # 1) валидирует токен через сериализатор
        token_str = request.query_params.get("token")
        # (совместимость с формой /queue/link?<uuid>)
        if not token_str:
            raw_qs = request.META.get("QUERY_STRING", "").strip()
            if raw_qs:
                token_str = raw_qs.split("&", 1)[0]

        qser = QueueTokenQuerySerializer(data={"token": token_str})
        qser.is_valid(raise_exception=True)
        token = qser.validated_data["token"]

        # 2) берёт батч и его задания
        scan = get_object_or_404(Scan, token=token)
        jobs = (
            CrawlJob.objects.filter(scan=scan)
            .order_by("id")
            .only("id", "url", "status")
        )

        # 3) маппит статусы БД -> статусы фронта
        def to_front_status(db_status: str) -> str:
            if db_status == "running":
                return "processing"
            if db_status in ("done", "error"):
                return "done"
            return "queued"

        items = [
            {
                "id": j.id,
                "url": j.url,
                "progress": {"status": to_front_status(j.status)},
            }
            for j in jobs
        ]

        out = QueueListResponseSerializer({"items": items})
        return Response(out.data, status=status.HTTP_200_OK)


class QueueLinkDeleteView(APIView):
    """
    DELETE /queue/link/<id>?token=<uuid>
    Удаляет задание из очереди (best-effort revoke если задача ещё выполняется).
    Ответ: {deleted: true, id: <id>}
    """

    def delete(self, request, job_id: int, *args, **kwargs):
        token_str = request.query_params.get("token")
        # поддержка формы /queue/link/<id>?<uuid>
        if not token_str:
            raw_qs = request.META.get("QUERY_STRING", "").strip()
            if raw_qs:
                token_str = raw_qs.split("&", 1)[0]

        ser = QueueDeleteSerializer(data={"token": token_str, "id": job_id})
        ser.is_valid(raise_exception=True)
        result = ser.save()
        return Response(result, status=status.HTTP_200_OK)
