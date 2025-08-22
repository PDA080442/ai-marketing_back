from __future__ import annotations

from django.shortcuts import get_object_or_404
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
    QueueDeleteSerializer,
    CreateJobsOrchestrator,
)


# ─────────────────────────────── Input ──────────────────────────────────────


@extend_schema(
    tags=["Ввод"],
    summary="Принять список URL и поставить задачи в очередь",
    description=(
        "Принимает массив URL'ов, валидирует и нормализует их, создаёт задания "
        "со статусом 'queued', ставит их в Celery и возвращает токен батча вместе "
        "со списком созданных и отклонённых адресов."
    ),
    request=InputUrlsSerializer,
    responses={
        201: CreateJobsResponseSerializer,
        400: OpenApiTypes.OBJECT,
    },
    examples=[
        OpenApiExample(
            "Пример запроса",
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
            "Пример ответа (201)",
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
    Тонкая вьюха: вся логика создания батча и постановки в Celery — в CreateJobsOrchestrator
    """

    def post(self, request, *args, **kwargs):
        # 1) Валидируем входные URL'ы
        inp = InputUrlsSerializer(data=request.data)
        inp.is_valid(raise_exception=True)
        valid = inp.validated_data["valid"]
        invalid = inp.validated_data["invalid"]

        if not valid:
            return Response(
                {"detail": "no_valid_urls", "invalid": invalid},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 2) Оркестратор создаёт Scan + CrawlJob и ставит задачи в Celery
        orchestrator = CreateJobsOrchestrator(data={"valid": valid, "invalid": invalid})
        orchestrator.is_valid(raise_exception=True)
        payload = orchestrator.save()

        # 3) Страхуем схему итогового ответа (на случай будущих изменений)
        out = CreateJobsResponseSerializer(data=payload)
        out.is_valid(raise_exception=True)

        return Response(out.validated_data, status=status.HTTP_201_CREATED)


# ─────────────────────────────── Queue: list ────────────────────────────────


@extend_schema(
    tags=["Очередь"],
    summary="Список заданий батча по токену",
    description=(
        "Возвращает список заданий для указанного токена батча. "
        "Маппит статусы БД (queued/running/done/error) в статусы UI "
        "(queued/processing/done). Поддерживает формы "
        "`/queue/link?token=<uuid>` и `/queue/link/?token=<uuid>`."
    ),
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.UUID,
            location=OpenApiParameter.QUERY,
            description="Токен батча, полученный из POST /input/urls/",
            required=True,
        ),
    ],
    responses={200: QueueListResponseSerializer, 400: OpenApiTypes.OBJECT},
    examples=[
        OpenApiExample(
            "Пример списка очереди",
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
    Получает батч по токену и отдаёт сериализованный список заданий
    """

    def get(self, request, *args, **kwargs):
        # 1) Валидируем токен через сериализатор
        token_str = request.query_params.get("token")
        # (совместимость с формой /queue/link?<uuid>)
        if not token_str:
            raw_qs = request.META.get("QUERY_STRING", "").strip()
            if raw_qs:
                token_str = raw_qs.split("&", 1)[0]

        qser = QueueTokenQuerySerializer(data={"token": token_str})
        qser.is_valid(raise_exception=True)
        token = qser.validated_data["token"]

        # 2) Берём батч и его задания
        scan = get_object_or_404(Scan, token=token)
        jobs = (
            CrawlJob.objects.filter(scan=scan)
            .order_by("id")
            .only("id", "url", "status")
        )

        # 3) Формируем ответ через сериализатор (маппинг статусов теперь внутри сериализатора)
        out = QueueListResponseSerializer.from_jobs(jobs)
        return Response(out.data, status=status.HTTP_200_OK)


# ─────────────────────────────── Queue: delete ──────────────────────────────


@extend_schema(
    tags=["Очередь"],
    summary="Удалить одно задание очереди по ID",
    description=(
        "Удаляет одно задание в рамках батча, идентифицированного `token`. "
        "При необходимости выполняется best-effort отмена Celery-задачи, если она ещё "
        "в очереди или выполняется."
    ),
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.UUID,
            location=OpenApiParameter.QUERY,
            description="Токен батча из POST /input/urls/",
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
            "Пример ответа на удаление",
            value={"deleted": True, "id": 13},
            response_only=True,
        )
    ],
)
class QueueLinkDeleteView(APIView):
    """
    DELETE /queue/link/<id>?token=<uuid>
    Удаляет задание из очереди (best-effort revoke, если задача ещё выполняется)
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
