# crawl/tasks.py
from __future__ import annotations

import time
from celery import shared_task
from .services.ai.analyzer import analyze_snapshot_full

from django.db import transaction
from django.utils import timezone

from .models import CrawlJob, PageSnapshot
from .services.user_agent import pick_user_agent
from .services.render import render_page, RenderError
from .services.metadata import extract_metadata  # <-- импорт


@shared_task(bind=True, ignore_result=False)
def process_crawl_job(self, job_id: int) -> dict:
    """
    Обработка одного задания:
      queued -> running -> done | error

    Рендерит страницу (Playwright), извлекает метаданные и сохраняет снапшот.
    """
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
        ua = pick_user_agent(getattr(job, "token", None), job.url)
        print(f"[task] UA[{job_id}] = {ua[:70]}...")

        # === retry loop ===
        max_retries = 3
        retry_delay = 5
        result = None

        for attempt in range(1, max_retries + 1):
            try:
                result = render_page(job.url, user_agent=ua)
                print(
                    f"[task] rendered[{job_id}] status={result.http_status} final={result.final_url} shot={bool(result.screenshot)}"
                )
                break  # успех → выходим из цикла
            except RenderError as e:
                print(
                    f"[task] RenderError attempt {attempt}/{max_retries} for job {job_id}: {e}"
                )
                if attempt < max_retries:
                    time.sleep(retry_delay)
                else:
                    raise  # пробросим дальше → упадём в RenderError-блок ниже

        # === извлечение метаданных ===
        meta = {}
        try:
            meta = extract_metadata(result.html)
            print(f"[task] extracted metadata keys: {list(meta.keys())}")
        except Exception as e:
            print(f"[task] metadata extraction failed: {e}")

        # === сохраняем снапшот ===
        obj, created = PageSnapshot.objects.update_or_create(
            job=job,
            defaults={
                "url": job.url,
                "final_url": result.final_url,
                "http_status": result.http_status,
                "html": result.html,
                "text": result.text,
                "meta": meta,
                "screenshot": result.screenshot,
                "user_agent": ua,
            },
        )
        print(
            f"[task] snapshot[{job_id}] {'CREATED' if created else 'UPDATED'} id={obj.id}"
        )

        # === Запускаем AI-анализ в фоне ===
        try:
            from .tasks import task_analyze_snapshot

            task_analyze_snapshot.delay(obj.id)
            print(f"[task] launched AI-analysis for snapshot {obj.id}")
        except Exception as e:
            print(f"[task] failed to launch AI-analysis: {e}")

        # === DONE ===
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


@shared_task(bind=True, max_retries=1, default_retry_delay=10)
def task_analyze_snapshot(self, snapshot_id: int):
    """
    AI-анализ снапшота → сохранение проблем, рекомендаций, score.
    """
    return analyze_snapshot_full(snapshot_id)
