from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from crawl.models import PageSnapshot


class AnalysisResult(models.Model):
    """Итог анализа по одному снимку."""

    snapshot = models.OneToOneField(
        PageSnapshot, on_delete=models.CASCADE, related_name="analysis"
    )
    score = models.SmallIntegerField(
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    breakdown = models.JSONField(
        default=dict, blank=True
    )  # подоценки: headings/cta/structure/visual/copy
    model_version = models.CharField(max_length=40, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)


class Recommendation(models.Model):
    """Конкретные советы/исправления."""

    class Category(models.TextChoices):
        CTA = "cta", "CTA"
        COPY = "copy", "Copy"
        STRUCTURE = "structure", "Structure"
        VISUAL = "visual", "Visual"
        SEO = "seo", "SEO"
        OTHER = "other", "Other"

    class Severity(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"

    result = models.ForeignKey(
        AnalysisResult, on_delete=models.CASCADE, related_name="recommendations"
    )
    category = models.CharField(
        max_length=20, choices=Category.choices, default=Category.OTHER
    )
    severity = models.CharField(
        max_length=10, choices=Severity.choices, default=Severity.MEDIUM
    )
    title = models.CharField(max_length=200)
    message = models.TextField()  # что не так
    suggestion = models.TextField()  # как исправить
    selector = models.TextField(blank=True, default="")
    bbox = models.JSONField(default=dict, blank=True)
    confidence = models.DecimalField(
        max_digits=4, decimal_places=3, null=True, blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
