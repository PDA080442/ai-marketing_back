import uuid
from django.db import models
from analysis.models import AnalysisResult


class ShareLink(models.Model):
    """Публичная ссылка на результат анализа (по токену)."""

    result = models.ForeignKey(
        AnalysisResult, on_delete=models.CASCADE, related_name="share_links"
    )
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
