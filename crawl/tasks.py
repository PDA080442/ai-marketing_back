from __future__ import annotations

import time
from celery import shared_task
from django.utils import timezone
from django.db import transaction

from .models import CrawlJob, PageSnapshot


@shared_task(bind=True, ignore_result=False)
def process_crawl_job(self, job_id: int) -> dict:
    """
    Воркер Celery: забирает CrawlJob, проставляет статусы:
      queued -> running -> done | error
    Здесь стоит заглушка crawl (time.sleep). Заменишь на реальный Playwright.
    """
    try:
        job = CrawlJob.objects.select_for_update().get(pk=job_id)
    except CrawlJob.DoesNotExist:
        return {"ok": False, "reason": "job_not_found"}

    with transaction.atomic():
        # старт обработки
        job.status = CrawlJob.Status.RUNNING  # или "running"
        job.started_at = timezone.now()
        job.save(update_fields=["status", "started_at"])

    try:
        # --- ТУТ твой реальный краулинг ---
        # например: data = crawl_and_capture(job.url)
        time.sleep(2)  # имитация работы
        data = {
            "html": "<html>...</html>",
            "text": "Example text",
            "meta": {"title": "Example"},
            "screenshot_path": "",
        }

        # сохраняем снимок
        PageSnapshot.objects.create(
            job=job,
            url=job.url,
            final_url=job.url,
            http_status=200,
            html=data["html"],
            text=data["text"],
            meta=data["meta"],
            screenshot=data.get("screenshot_path", ""),
        )

        with transaction.atomic():
            job.status = CrawlJob.Status.DONE
            job.finished_at = timezone.now()
            job.error = ""
            job.save(update_fields=["status", "finished_at", "error"])

        return {"ok": True}

    except Exception as exc:  # noqa: BLE001 — для PoC так ок
        with transaction.atomic():
            job.status = CrawlJob.Status.ERROR
            job.finished_at = timezone.now()
            job.error = str(exc)
            job.save(update_fields=["status", "finished_at", "error"])
        # пробрасываем текст ошибки в результат
        return {"ok": False, "reason": "exception", "detail": str(exc)}
