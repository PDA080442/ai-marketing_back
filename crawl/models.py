from django.db import models
from django.contrib.postgres.indexes import GinIndex
import uuid


class Scan(models.Model):
    """Группа запусков (пакет URL’ов)."""

    title = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    # Уникальный токен партии
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    def __str__(self) -> str:
        return self.title


class CrawlJob(models.Model):
    """Один запуск краулинга по конкретному URL."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        DONE = "done", "Done"
        ERROR = "error", "Error"

    scan = models.ForeignKey(
        Scan, on_delete=models.SET_NULL, null=True, blank=True, related_name="jobs"
    )
    url = models.TextField()
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.QUEUED
    )
    render_js = models.BooleanField(default=True)
    depth = models.SmallIntegerField(default=0)  # для PoC оставляем 0
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    celery_task_id = models.CharField(
        max_length=50, blank=True, null=True, db_index=True
    )

    def __str__(self) -> str:
        return f"{self.url} [{self.status}]"


class PageSnapshot(models.Model):
    """Результат рендера страницы (HTML/текст/мета/скриншот)"""

    job = models.ForeignKey(
        "crawl.CrawlJob", on_delete=models.CASCADE, related_name="snapshots"
    )
    url = models.TextField()
    final_url = models.TextField(blank=True, default="")  # после редиректов
    http_status = models.IntegerField(null=True, blank=True)

    html = models.TextField(blank=True, default="")
    text = models.TextField(blank=True, default="")
    meta = models.JSONField(default=dict, blank=True)  # title/description/h1..h3/og:*

    viewport = models.JSONField(default=dict, blank=True)  # width/height/etc
    performance = models.JSONField(default=dict, blank=True)
    dom_hash = models.CharField(max_length=64, blank=True, default="")  # sha256(html)
    screenshot = models.CharField(
        max_length=400, blank=True, default=""
    )  # путь к файлу

    # НОВОЕ: фактически использованный UA
    user_agent = models.TextField(blank=True, default="")

    # НОВОЕ: удобно сортировать по времени последнего апдейта
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)  # <-- новое поле

    class Meta:
        indexes = [
            models.Index(fields=["dom_hash"]),
            GinIndex(fields=["meta"]),  # быстрый поиск по jsonb
        ]
        # один снапшот на один job (под нашу текущую логику update_or_create)
        constraints = [
            models.UniqueConstraint(fields=["job"], name="unique_snapshot_per_job"),
        ]

    def __str__(self) -> str:
        return f"Snapshot of {self.final_url or self.url}"


class PageAsset(models.Model):
    """Важные ресурсы страницы (картинки/CSS/JS) — пригодятся для визуального анализа."""

    class Type(models.TextChoices):
        IMAGE = "image", "Image"
        CSS = "css", "CSS"
        JS = "js", "JS"
        OTHER = "other", "Other"

    snapshot = models.ForeignKey(
        PageSnapshot, on_delete=models.CASCADE, related_name="assets"
    )
    type = models.CharField(max_length=10, choices=Type.choices, default=Type.OTHER)
    url = models.TextField()
    mime = models.CharField(max_length=100, blank=True, default="")
    width = models.IntegerField(null=True, blank=True)
    height = models.IntegerField(null=True, blank=True)
    size_bytes = models.IntegerField(null=True, blank=True)


class KeyElement(models.Model):
    """Найденные ключевые элементы + геометрия для подсветки на фронте."""

    class Kind(models.TextChoices):
        H1 = "h1", "H1"
        H2 = "h2", "H2"
        CTA = "cta", "CTA"
        FORM = "form", "Form"
        HERO = "hero", "Hero"
        OTHER = "other", "Other"

    snapshot = models.ForeignKey(
        PageSnapshot, on_delete=models.CASCADE, related_name="key_elements"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OTHER)
    selector = models.TextField()  # CSS-селектор (или XPath, как решишь)
    bbox = models.JSONField(default=dict, blank=True)  # {x,y,width,height}
    text = models.TextField(blank=True, default="")
    confidence = models.DecimalField(
        max_digits=4, decimal_places=3, null=True, blank=True
    )
