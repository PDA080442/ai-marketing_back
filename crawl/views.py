from __future__ import annotations

from uuid import UUID
from django.shortcuts import get_object_or_404
from django.db import transaction
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from drf_spectacular.utils import (
    extend_schema,
    OpenApiParameter,
    OpenApiExample,
)
from drf_spectacular.types import OpenApiTypes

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


@extend_schema(
    tags=["Input"],
    summary="Submit URLs and enqueue crawl jobs",
    description=(
        "Accepts an array of URLs, validates & normalizes them, creates crawl jobs with status 'queued', "
        "enqueues background processing via Celery, and returns a batch token along with created/invalid lists."
    ),
    request=InputUrlsSerializer,
    responses={
        201: CreateJobsResponseSerializer,
        400: OpenApiTypes.OBJECT,
    },
    examples=[
        OpenApiExample(
            "Request example",
            value={
                "url": [
                    "example.com",
                    "https://тест.рф/path привет",
                    "http://",
                    "javascript:alert(1)",
                ]
            },
            request_only=True,
        ),
        OpenApiExample(
            "Response example (201)",
            value={
                "token": "a3c1c5a7-5f0c-4f5c-9d7e-7f1e1b1fd3a4",
                "created": [
                    {"id": 12, "url": "https://example.com/", "status": "queued"},
                    {
                        "id": 13,
                        "url": "https://xn--e1aybc.xn--p1ai/path%20привет",
                        "status": "queued",
                    },
                ],
                "invalid": [
                    {"original": "http://", "reason": "empty_host"},
                    {"original": "javascript:alert(1)", "reason": "disallowed_scheme"},
                ],
            },
            response_only=True,
        ),
    ],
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


@extend_schema(
    tags=["Queue"],
    summary="List queue items by batch token",
    description=(
        "Returns the list of queue items for the given batch token. "
        "Maps DB statuses (queued/running/done/error) to UI statuses (queued/processing/done). "
        "Supports both `/queue/link?token=<uuid>` and `/queue/link/?token=<uuid>`."
    ),
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.UUID,
            location=OpenApiParameter.QUERY,
            description="Batch token returned from POST /input/urls/",
            required=True,
        ),
    ],
    responses={200: QueueListResponseSerializer, 400: OpenApiTypes.OBJECT},
    examples=[
        OpenApiExample(
            "Queue list example",
            value={
                "items": [
                    {
                        "id": 12,
                        "url": "https://example.com/",
                        "progress": {"status": "queued"},
                    },
                    {
                        "id": 13,
                        "url": "https://leetcode.com/",
                        "progress": {"status": "processing"},
                    },
                    {
                        "id": 14,
                        "url": "https://apps.skillfactory.ru/",
                        "progress": {"status": "done"},
                    },
                ]
            },
            response_only=True,
        ),
    ],
)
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


@extend_schema(
    tags=["Queue"],
    summary="Delete a single queue item by ID",
    description=(
        "Deletes a single queue item within the batch identified by `token`. "
        "Best-effort Celery revoke is attempted when the job is still queued/processing."
    ),
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.UUID,
            location=OpenApiParameter.QUERY,
            description="Batch token returned from POST /input/urls/",
            required=True,
        ),
    ],
    responses={
        200: OpenApiTypes.OBJECT,
        400: OpenApiTypes.OBJECT,
        404: OpenApiTypes.OBJECT,
    },
    examples=[
        OpenApiExample(
            "Delete response example",
            value={"deleted": True, "id": 13},
            response_only=True,
        )
    ],
)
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
