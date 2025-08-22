"""
Сериализаторы для очереди краулинга.

Важные роли:
    InputUrlsSerializer — принимает "сырые" URL'ы и нормализует/валидаирует их
    CreateJobsOrchestrator — по результату валидации создаёт Scan + CrawlJob, ставит задачи в Celery и возвращает готовый payload для ответа
    Набор "ответных" сериализаторов формирует стабильную схему для OpenAPI
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from django.db import transaction
from rest_framework import serializers

from .models import CrawlJob, Scan
from .utils.urls import normalize_url


# ─────────────────────────── ВХОД: валидация URL ────────────────────────────


class InputUrlsSerializer(serializers.Serializer):
    """
    Принимает список строковых URL, валидирует и нормализует
    В .validated_data добавляет два списка:
        valid:   [{ "original": <исходная>, "normalized": <нормализованная> }, ...]
        invalid: [{ "original": <исходная>, "reason": <код_причины> }, ...]
    """

    url = serializers.ListField(
        child=serializers.CharField(allow_blank=True, allow_null=True),
        allow_empty=False,
        help_text="Массив URL-строк",
    )

    # Коды причин для фронта (чтобы были стабильные значения)
    REASONS = {
        "empty",
        "disallowed_scheme",
        "empty_host",
        "too_long",
        "invalid_format",  # зарезервировано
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


# ────────────────────────── СХЕМЫ ДЛЯ ОТВЕТА ────────────────────────────────
# (делают схему стабильной и самодокументируемой для Swagger)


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
    # чтобы избежать цикличных импортов имён - берём подалиасенный класс
    from .serializers import InvalidUrlSerializer as _Invalid

    invalid = _Invalid(many=True)


# ───────────────────── Очередь: статус/листинг/удаление ─────────────────────


class QueueProgressSerializer(serializers.Serializer):
    # Ровно те три статуса, которые ожидает фронт
    status = serializers.ChoiceField(choices=["queued", "processing", "done"])


class QueueItemSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    url = serializers.CharField()
    progress = QueueProgressSerializer()


class QueueListResponseSerializer(serializers.Serializer):
    """
    Ответ со списком задач в батче
    Содержит утилиты для построения ответа прямо из QuerySet - чтобы вьюха была тонкой
    """

    items = QueueItemSerializer(many=True)

    @staticmethod
    def db_to_ui_status(db_status: str) -> str:
        """
        Маппим статус БД -> статус фронта
        queued -> queued
        running -> processing
        done/error -> done
        """
        if db_status == "running":
            return "processing"
        if db_status in ("done", "error"):
            return "done"
        return "queued"

    @classmethod
    def from_jobs(cls, jobs_qs) -> "QueueListResponseSerializer":
        """
        Превращает QuerySet<CrawlJob> в сериализованный объект ответа
        """
        items = [
            {
                "id": j.id,
                "url": j.url,
                "progress": {"status": cls.db_to_ui_status(j.status)},
            }
            for j in jobs_qs
        ]
        return cls({"items": items})


class QueueTokenQuerySerializer(serializers.Serializer):
    # Валидатор токена для запросов, где токен приходит в query (?token=<uuid>)
    token = serializers.UUIDField()


class QueueDeleteSerializer(serializers.Serializer):
    """
    Валидация и выполнение удаления одного задания по id и token'у батча
    Также делает best-effort revoke активной Celery-задачи
    """

    token = serializers.UUIDField()
    id = serializers.IntegerField(min_value=1)

    # В save() понадобится доступ к найденным объектам
    _scan: Scan | None = None
    _job: CrawlJob | None = None

    def validate(self, attrs):
        token = attrs["token"]
        job_id = attrs["id"]

        # 1) найти батч (Scan)
        try:
            scan = Scan.objects.get(token=token)
        except Scan.DoesNotExist:
            raise serializers.ValidationError({"token": "not_found"})

        # 2) найти задание в этом батче
        try:
            job = CrawlJob.objects.get(pk=job_id, scan=scan)
        except CrawlJob.DoesNotExist:
            raise serializers.ValidationError({"id": "not_found"})

        self._scan = scan
        self._job = job
        return attrs

    def save(self, **kwargs):
        """
        Пытается отменить фоновую задачу (если она ещё в очереди или в работе), затем удаляет запись
        Возвращает минимальный payload для фронта
        """
        job = self._job
        assert job is not None

        if job.celery_task_id and job.status in ("queued", "running"):
            try:
                # локальный импорт, чтобы избежать циклов
                from config.celery import app

                app.control.revoke(job.celery_task_id, terminate=True, signal="SIGTERM")
            except Exception:
                # даже если revoke не сработал, строку всё равно удалим
                pass

        jid = job.id
        job.delete()  # каскадно удалит связанные PageSnapshot благодаря FK(CASCADE)
        return {"deleted": True, "id": jid}


# ─────────────────── Оркестратор создания батча и задач ─────────────────────


class CreateJobsOrchestrator(serializers.Serializer):
    """
    Принимает результат валидации URL'ов (valid/invalid) и выполняет:
        создание Scan (батча)
        создание CrawlJob
        постановку задач в Celery
        формирование полного payload ответа

    Использование:
        orchestrator = CreateJobsOrchestrator(data={"valid": valid, "invalid": invalid})
        orchestrator.is_valid(raise_exception=True)
        payload = orchestrator.save()  # dict совместимый с CreateJobsResponseSerializer
    """

    valid = ValidUrlSerializer(many=True)
    invalid = InvalidUrlSerializer(many=True)

    def save(self, **kwargs) -> Dict[str, Any]:
        # локальный импорт, чтобы избежать проблем с импортными циклами
        from .tasks import process_crawl_job

        valid = self.validated_data["valid"]
        invalid = self.validated_data["invalid"]

        if not valid:
            # Консистентно с поведением вьюхи - пусть вьюха решит отдать 400
            return {"detail": "no_valid_urls", "invalid": invalid}

        with transaction.atomic():
            scan = Scan.objects.create(
                title="Input batch"
            )  # token генерится автоматически
            jobs_to_create = [
                CrawlJob(scan=scan, url=item["normalized"]) for item in valid
            ]
            created_jobs = CrawlJob.objects.bulk_create(jobs_to_create)

            # Сразу ставим каждую задачу в очередь Celery и сохраняем task_id
            for job in created_jobs:
                async_res = process_crawl_job.delay(job.id)
                job.celery_task_id = async_res.id
                job.save(update_fields=["celery_task_id"])

        # Полный payload ответа
        payload = {
            "token": str(scan.token),
            "created": CreatedJobSerializer(created_jobs, many=True).data,
            "invalid": invalid,
        }
        # Возвращаем как есть - вьюха при желании может дополнительно провалидировать схемой
        return payload
