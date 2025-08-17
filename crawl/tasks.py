from __future__ import annotations

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .models import CrawlJob, PageSnapshot
from .services.render import render_page, RenderError


@shared_task(bind=True, ignore_result=False)
def process_crawl_job(self, job_id: int) -> dict:
    """
    queued -> running -> done | error
    Рендерит страницу через Playwright и сохраняет снапшот.
    """
    # Берёт задание под блокировку, сразу переводит в running
    try:
        with transaction.atomic():
            job = CrawlJob.objects.select_for_update().get(pk=job_id)

            # если задание уже не в очереди - выходит
            if job.status not in (CrawlJob.Status.QUEUED, CrawlJob.Status.RUNNING):
                return {"ok": False, "reason": "bad_state", "status": job.status}

            job.status = CrawlJob.Status.RUNNING
            job.started_at = timezone.now()
            job.save(update_fields=["status", "started_at"])
    except CrawlJob.DoesNotExist:
        return {"ok": False, "reason": "job_not_found"}

    try:
        # рендер
        r = render_page(
            job.url
        )  # возвращает final_url, http_status, html, text, user_agent

        # сохраняет/обновляет снапшот страницы
        PageSnapshot.objects.update_or_create(
            job=job,
            defaults={
                "url": job.url,
                "final_url": r.final_url,
                "http_status": r.http_status,
                "html": r.html,
                "text": r.text,
                # meta и screenshot добавим в задачах по извлечению метаданных/скриншотам
                "meta": {},
                "screenshot": "",
                "user_agent": getattr(r, "user_agent", ""),
                "updated_at": timezone.now(),
            },
        )

        with transaction.atomic():
            job.status = CrawlJob.Status.DONE
            job.finished_at = timezone.now()
            job.error = ""
            job.save(update_fields=["status", "finished_at", "error"])

        return {"ok": True, "job_id": job.id}

    except RenderError as e:
        with transaction.atomic():
            job.status = CrawlJob.Status.ERROR
            job.finished_at = timezone.now()
            job.error = f"{e.code}: {e.message}"
            job.save(update_fields=["status", "finished_at", "error"])
        return {"ok": False, "reason": e.code}

    except Exception as e:
        with transaction.atomic():
            job.status = CrawlJob.Status.ERROR
            job.finished_at = timezone.now()
            job.error = str(e)
            job.save(update_fields=["status", "finished_at", "error"])
        return {"ok": False, "reason": "exception", "detail": str(e)}
