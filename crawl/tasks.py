# crawl/tasks.py
from __future__ import annotations

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .models import CrawlJob, PageSnapshot
from .services.user_agent import pick_user_agent
from .services.render import render_page, RenderError


@shared_task(bind=True, ignore_result=False)
def process_crawl_job(self, job_id: int) -> dict:
    """
    Обработка одного задания:
      queued -> running -> done | error

    Рендерит страницу (Playwright) и сохраняет снапшот.
    """
    # 1) забираем задание и переводим в RUNNING под блокировкой
    try:
        with transaction.atomic():
            job = CrawlJob.objects.select_for_update().get(pk=job_id)
            if job.status not in (CrawlJob.Status.QUEUED, CrawlJob.Status.RUNNING):
                print(f"[task] skip job_id={job_id} bad_state={job.status}")
                return {"ok": False, "reason": "bad_state", "status": job.status}

            job.status = CrawlJob.Status.RUNNING
            job.started_at = timezone.now()
            job.save(update_fields=["status", "started_at"])
            print(f"[task] job_id={job_id} -> RUNNING url={job.url}")

    except CrawlJob.DoesNotExist:
        print(f"[task] job_id={job_id} not found")
        return {"ok": False, "reason": "job_not_found"}

    try:
        # 2) выбираем UA согласно стратегии
        ua = pick_user_agent(getattr(job, "token", None), job.url)
        print(f"[task] UA[{job_id}] = {ua[:70]}...")

        # 3) рендер страницы + скриншот
        result = render_page(job.url, user_agent=ua)
        print(
            f"[task] rendered[{job_id}] status={result.http_status} final={result.final_url} shot={bool(result.screenshot)}"
        )

        # 4) сохраняем/обновляем снапшот
        obj, created = PageSnapshot.objects.update_or_create(
            job=job,
            defaults={
                "url": job.url,
                "final_url": result.final_url,
                "http_status": result.http_status,
                "html": result.html,
                "text": result.text,
                "meta": {},  # заполним отдельно (задача «Извлечение метаданных»)
                "screenshot": result.screenshot,  # <-- путь к PNG из render_page
                "user_agent": ua,
            },
        )
        print(
            f"[task] snapshot[{job_id}] {'CREATED' if created else 'UPDATED'} id={obj.id}"
        )

        # 5) DONE
        with transaction.atomic():
            job.status = CrawlJob.Status.DONE
            job.finished_at = timezone.now()
            job.error = ""
            job.save(update_fields=["status", "finished_at", "error"])
            print(f"[task] job_id={job_id} -> DONE")

        return {"ok": True, "job_id": job.id}

    except RenderError as e:
        with transaction.atomic():
            job.status = CrawlJob.Status.ERROR
            job.finished_at = timezone.now()
            job.error = f"{e.code}: {e.message}"
            job.save(update_fields=["status", "finished_at", "error"])
        print(f"[task] RenderError[{job_id}] {e.code}: {e.message}")
        return {"ok": False, "reason": e.code}

    except Exception as e:
        with transaction.atomic():
            job.status = CrawlJob.Status.ERROR
            job.finished_at = timezone.now()
            job.error = str(e)
            job.save(update_fields=["status", "finished_at", "error"])
        print(f"[task] Exception[{job_id}] {e!r}")
        return {"ok": False, "reason": "exception", "detail": str(e)}
