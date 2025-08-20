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


class ProblemSeverity(models.TextChoices):
    CRITICAL = "critical", "Critical"
    HIGH = "high", "High"
    MEDIUM = "medium", "Medium"
    LOW = "low", "Low"
    INFO = "info", "Info"


class RecommendationPriority(models.TextChoices):
    CRITICAL = "critical", "Critical"
    HIGH = "high", "High"
    MEDIUM = "medium", "Medium"
    LOW = "low", "Low"
    INFO = "info", "Info"


# --- НОВОЕ: кусочки текста для панели ---
class PageTextChunk(models.Model):
    snapshot = models.ForeignKey(
        "crawl.PageSnapshot",
        on_delete=models.CASCADE,
        related_name="text_chunks",
        db_index=True,
    )
    token = models.CharField(max_length=64, db_index=True, blank=True, default="")
    index = models.PositiveIntegerField(db_index=True)  # порядок куска
    content = models.TextField()

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("snapshot", "index")]
        indexes = [
            models.Index(fields=["token", "snapshot"]),
            models.Index(fields=["snapshot", "index"]),
        ]

    def __str__(self):
        return f"TextChunk[{self.snapshot_id}#{self.index}]"


# --- НОВОЕ: проблемы страницы ---
class Problem(models.Model):
    snapshot = models.ForeignKey(
        "crawl.PageSnapshot",
        on_delete=models.CASCADE,
        related_name="problems",
        db_index=True,
    )
    token = models.CharField(
        max_length=64, db_index=True, null=True, blank=True, default=""
    )

    # фронт ждёт string id — используем uuid-подобную строку или slug
    ext_id = models.CharField(
        max_length=64, db_index=True, help_text="Внешний идентификатор для фронта"
    )

    title = models.CharField(max_length=512)
    details = models.TextField()
    severity = models.CharField(max_length=16, choices=ProblemSeverity.choices)
    category = models.CharField(
        max_length=64
    )  # SEO | Performance | Accessibility | ...
    selector = models.CharField(max_length=512, blank=True, default="")
    occurrences = models.PositiveIntegerField(default=1)

    excerpt = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["token", "snapshot"]),
            models.Index(fields=["snapshot"]),
            models.Index(fields=["severity"]),
            models.Index(fields=["category"]),
        ]

    def __str__(self):
        return f"Problem[{self.ext_id}] {self.title[:40]}"


# --- НОВОЕ: интегральная оценка проблем (score) ---
class ProblemScore(models.Model):
    snapshot = models.OneToOneField(
        "crawl.PageSnapshot",
        on_delete=models.CASCADE,
        related_name="problem_score",
        db_index=True,
    )
    token = models.CharField(
        max_length=64, db_index=True, null=True, blank=True, default=""
    )
    score = models.PositiveIntegerField(default=0)  # 0..100

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["token", "snapshot"]),
        ]

    def __str__(self):
        return f"ProblemScore[{self.snapshot_id}]={self.score}"


# --- НОВОЕ: рекомендации страницы ---
class Recommendation(models.Model):
    snapshot = models.ForeignKey(
        "crawl.PageSnapshot",
        on_delete=models.CASCADE,
        related_name="recommendations",
        db_index=True,
    )
    token = models.CharField(
        max_length=64, db_index=True, null=True, blank=True, default=""
    )

    ext_id = models.CharField(
        max_length=64, db_index=True, help_text="Внешний идентификатор для фронта"
    )

    title = models.CharField(max_length=512)
    details = models.TextField()
    category = models.CharField(max_length=64)  # SEO | Performance | ...
    priority = models.CharField(max_length=16, choices=RecommendationPriority.choices)

    impact = models.FloatField(null=True, blank=True)  # 0..1
    effort = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="low|medium|high (опционально)",
    )
    excerpt = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["token", "snapshot"]),
            models.Index(fields=["snapshot"]),
            models.Index(fields=["priority"]),
            models.Index(fields=["category"]),
        ]

    def __str__(self):
        return f"Recommendation[{self.ext_id}] {self.title[:40]}"
