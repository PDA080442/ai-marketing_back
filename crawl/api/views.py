# crawl/api/views.py
from __future__ import annotations

from typing import List

from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.generics import ListAPIView
from rest_framework import serializers

from crawl.models import (
    PageTextChunk,
    Problem,
    ProblemScore,
    Recommendation,
    PageSnapshot,
    CrawlJob,  # <— добавлено: берём все джобы батча
    Scan,  # <— добавлено: ищем сам батч по токену
)
from .serializers import (
    PageTextChunkSerializer,  # оставляем импорт как было
    ProblemSerializer,
    ProblemScoreSerializer,
    RecommendationSerializer,
)
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiTypes


# ===== Утилиты ==============================================================


def _norm_token(s: str) -> str:
    """Приводим токен к каноничному виду (без дефисов)."""
    return (s or "").replace("-", "").strip()


def _with_dashes(t: str) -> str:
    """Преобразуем 32-символьный hex в UUID-вид с дефисами (для поиска Scan.token)."""
    t = (t or "").strip()
    if len(t) == 32:
        return f"{t[0:8]}-{t[8:12]}-{t[12:16]}-{t[16:20]}-{t[20:32]}"
    return t


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


# ===== Swagger-схемы (только для описания) ==================================


class PanelTextOut(serializers.Serializer):
    id = serializers.CharField()
    content = serializers.ListField(child=serializers.CharField())
    # дополнительно в ответе будет "pages": [...], но схему не жёстко фиксируем


# ===== PANEL =================================================================


class PanelTextView(APIView):
    @extend_schema(
        tags=["Panel"],
        summary="Get extracted page text chunks",
        parameters=[
            OpenApiParameter(
                name="token",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Batch token (uuid с дефисами или 32-hex без дефисов).",
            ),
            OpenApiParameter(
                name="all",
                type=OpenApiTypes.BOOL,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Если 1/true — вернуть агрегат по ВСЕМ страницам батча.",
            ),
        ],
        responses={200: PanelTextOut},
    )
    def get(self, request):
        raw = request.query_params.get("token") or ""
        if not raw:
            return Response({"detail": "token required"}, status=400)

        want_all = _truthy(request.query_params.get("all"))
        token_norm = _norm_token(raw)

        # --- Режим одного снапшота (совместимость со старым фронтом) ----------
        if not want_all:
            chunks = PageTextChunk.objects.filter(token=token_norm).order_by("index")
            if not chunks.exists():
                td = _with_dashes(token_norm)
                snap = (
                    PageSnapshot.objects.filter(job__scan__token__in=[td, raw])
                    .order_by("-id")
                    .first()
                )
                if snap:
                    chunks = PageTextChunk.objects.filter(snapshot=snap).order_by(
                        "index"
                    )

            return Response(
                {"id": token_norm, "content": [c.content for c in chunks]},
                status=200,
            )

        # --- Режим агрегата по ВСЕМ страницам батча ---------------------------
        td = _with_dashes(token_norm)

        # 1) Ищем сам батч
        scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()

        pages = []
        merged: list[str] = []

        if scan:
            # 2) Берём ВСЕ джобы этого батча (это и есть твои переданные URL'ы)
            jobs = CrawlJob.objects.filter(scan=scan).order_by("id")

            for job in jobs:
                snap = PageSnapshot.objects.filter(job=job).order_by("-id").first()
                lines: List[str] = []

                if snap:
                    # обычный путь — читаем чанки снапшота
                    qs = PageTextChunk.objects.filter(snapshot=snap).order_by("index")
                    if qs.exists():
                        lines = [c.content for c in qs]
                    elif (snap.text or "").strip():
                        # защитный путь — если чанков ещё нет, но snapshot.text уже есть
                        lines = [snap.text.strip()]
                else:
                    # снапшот ещё не создан (джоб в очереди/упал) — контент пуст
                    lines = []

                pages.append(
                    {
                        "job_id": job.id,
                        "snapshot_id": getattr(snap, "id", None),
                        "url": job.url,
                        "status": job.status,  # queued / running / done / error
                        "content": lines,
                    }
                )

                # В агрегат добавляем только реальные строки (пусть даже пустые страницы видны в pages)
                merged.extend(lines)

        else:
            # Фоллбек: если вдруг Scan не нашёлся, попробуем собрать хотя бы то, что привязано к токену/снапам
            snap_ids = (
                PageTextChunk.objects.filter(token=token_norm)
                .values_list("snapshot_id", flat=True)
                .distinct()
            )
            snaps = PageSnapshot.objects.filter(id__in=snap_ids).order_by("id")

            for s in snaps:
                qs = PageTextChunk.objects.filter(snapshot=s).order_by("index")
                lines = [c.content for c in qs]
                merged.extend(lines)
                pages.append(
                    {
                        "job_id": s.job_id,
                        "snapshot_id": s.id,
                        "url": s.final_url or s.url,
                        "status": getattr(getattr(s, "job", None), "status", "done"),
                        "content": lines,
                    }
                )

        return Response(
            {
                "id": token_norm,
                "content": merged,
                "pages": pages,  # <— все URL батча здесь
                "pages_count": len(pages),
            },
            status=200,
        )


# ===== PROBLEMS ==============================================================


@extend_schema(
    tags=["Problems"],
    summary="List problems for a token (and/or snapshot/job)",
    parameters=[
        OpenApiParameter(
            "token",
            OpenApiTypes.STR,
            OpenApiParameter.QUERY,
            required=False,
            description="Batch token (with or without dashes)",
        ),
        OpenApiParameter(
            "id",
            OpenApiTypes.INT,
            OpenApiParameter.QUERY,
            required=False,
            description="Snapshot ID or Job ID (fallback logic applies)",
        ),
        OpenApiParameter(
            "snapshot_id",
            OpenApiTypes.INT,
            OpenApiParameter.QUERY,
            required=False,
            description="Explicit snapshot_id",
        ),
        OpenApiParameter(
            "job_id",
            OpenApiTypes.INT,
            OpenApiParameter.QUERY,
            required=False,
            description="Job ID → include all snapshots of that job",
        ),
    ],
    responses={200: ProblemSerializer(many=True)},
)
class ProblemListView(ListAPIView):
    serializer_class = ProblemSerializer

    def get_queryset(self):
        p = self.request.query_params
        token = _norm_token(p.get("token") or "")
        raw_id = p.get("snapshot_id") or p.get("job_id") or p.get("id")

        qs = Problem.objects.all()
        if token:
            qs = qs.filter(token=token)

        if raw_id:
            if Problem.objects.filter(snapshot_id=raw_id).exists():
                qs = qs.filter(snapshot_id=raw_id)
            else:
                snap_ids = (
                    PageSnapshot.objects.filter(job_id=raw_id)
                    .order_by("id")
                    .values_list("id", flat=True)
                )
                qs = qs.filter(snapshot_id__in=snap_ids)

        if not token and not raw_id:
            return Problem.objects.none()

        return qs.order_by("id")


class ProblemScoreView(APIView):
    @extend_schema(
        tags=["Problems"],
        summary="Get overall Score for a token (and/or snapshot/job)",
        parameters=[
            OpenApiParameter(
                "token",
                OpenApiTypes.STR,
                OpenApiParameter.QUERY,
                required=False,
                description="Batch token (with or without dashes)",
            ),
            OpenApiParameter(
                "id",
                OpenApiTypes.INT,
                OpenApiParameter.QUERY,
                required=False,
                description="Snapshot ID or Job ID (fallback logic applies)",
            ),
            OpenApiParameter(
                "snapshot_id",
                OpenApiTypes.INT,
                OpenApiParameter.QUERY,
                required=False,
                description="Explicit snapshot_id",
            ),
            OpenApiParameter(
                "job_id",
                OpenApiTypes.INT,
                OpenApiParameter.QUERY,
                required=False,
                description="Job ID → include all snapshots of that job",
            ),
        ],
        responses={200: ProblemScoreSerializer},
    )
    def get(self, request, *args, **kwargs):
        p = request.query_params
        token = _norm_token(p.get("token") or "")
        raw_id = p.get("snapshot_id") or p.get("job_id") or p.get("id")

        qs = ProblemScore.objects.all()
        if token:
            qs = qs.filter(token=token)

        if raw_id:
            if ProblemScore.objects.filter(snapshot_id=raw_id).exists():
                qs = qs.filter(snapshot_id=raw_id)
            else:
                snap_ids = PageSnapshot.objects.filter(job_id=raw_id).values_list(
                    "id", flat=True
                )
                qs = qs.filter(snapshot_id__in=snap_ids)

        score_obj = qs.order_by("-id").first()
        return Response({"score": int(getattr(score_obj, "score", 60))})


# ===== RECOMMENDATIONS =======================================================


@extend_schema(
    tags=["Recommendations"],
    summary="List recommendations for a token",
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            required=True,
            description="Batch token (with or without dashes)",
        )
    ],
    responses={200: RecommendationSerializer(many=True)},
)
class RecommendationListView(ListAPIView):
    serializer_class = RecommendationSerializer

    def get_queryset(self):
        raw = self.request.query_params.get("token") or ""
        token = _norm_token(raw)
        if not token:
            return Recommendation.objects.none()

        qs = Recommendation.objects.filter(token=token)
        if qs.exists():
            return qs.order_by("id")

        # фоллбек через snapshot (если токен в таблице рекомендаций не проставили)
        td = _with_dashes(token)
        snap = (
            PageSnapshot.objects.filter(job__scan__token__in=[td, raw])
            .order_by("-id")
            .first()
        )
        if not snap:
            return Recommendation.objects.none()

        return Recommendation.objects.filter(snapshot=snap).order_by("id")
