# crawl/api/views.py
from __future__ import annotations

from typing import List, Tuple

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
    CrawlJob,
    Scan,
)
from .serializers import (
    PageTextChunkSerializer,  # оставляем импорт как было
    ProblemSerializer,
    ProblemScoreSerializer,
    RecommendationSerializer,
)
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiTypes


# ========================= Утилиты =========================


def _norm_token(s: str | None) -> str:
    """Приводим токен к каноничному виду (без дефисов)."""
    return (s or "").replace("-", "").strip()


def _with_dashes(t: str | None) -> str:
    """Преобразуем 32-символьный hex в UUID-вид с дефисами (для поиска Scan.token)."""
    t = (t or "").strip()
    if len(t) == 32:
        return f"{t[0:8]}-{t[8:12]}-{t[12:16]}-{t[16:20]}-{t[20:32]}"
    return t


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


def _scan_and_snapshot_ids(token_raw: str) -> Tuple[Scan | None, List[int]]:
    """
    По сырому токену (с дефисами или без) находим Scan и ВСЕ его snapshot_id.
    Если Scan не найден — пытаемся достать snapshot'ы через PageTextChunk.token.
    """
    token_norm = _norm_token(token_raw)
    token_dash = _with_dashes(token_norm)

    scan = (
        Scan.objects.filter(token__in=[token_dash, token_raw]).order_by("-id").first()
    )
    if scan:
        job_ids = list(CrawlJob.objects.filter(scan=scan).values_list("id", flat=True))
        if job_ids:
            snap_ids = list(
                PageSnapshot.objects.filter(job_id__in=job_ids)
                .order_by("id")
                .values_list("id", flat=True)
            )
            return scan, snap_ids

    # Фоллбек: через чанки, привязанные к token (исторические данные)
    snap_ids = list(
        PageTextChunk.objects.filter(token=token_norm)
        .values_list("snapshot_id", flat=True)
        .distinct()
    )
    return None, snap_ids


# =================== Swagger-схемы только для описания ===================


class PanelTextOut(serializers.Serializer):
    id = serializers.CharField()
    content = serializers.ListField(child=serializers.CharField())


# ========================= PANEL =========================


class PanelTextView(APIView):
    @extend_schema(
        tags=["Panel"],
        summary="Get extracted page text chunks (merged across the whole batch)",
        parameters=[
            OpenApiParameter(
                name="token",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Batch token (uuid с дефисами или 32-hex без дефисов).",
            ),
        ],
        responses={200: PanelTextOut},
    )
    def get(self, request):
        raw = request.query_params.get("token") or ""
        if not raw:
            return Response({"detail": "token required"}, status=400)

        token_norm = _norm_token(raw)  # без дефисов
        td = _with_dashes(token_norm)  # с дефисами (как в Scan.token)

        merged: list[str] = []
        pages: list[dict] = []

        # 1) Находим сам батч (Scan) по токену (с/без дефисов)
        scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()

        if scan:
            # 2) Берём ВСЕ джобы батча (это все переданные URL)
            jobs = CrawlJob.objects.filter(scan=scan).order_by("id")

            for job in jobs:
                snap = PageSnapshot.objects.filter(job=job).order_by("-id").first()
                lines: list[str] = []

                if snap:
                    # а) обычный путь — читаем чанки
                    qs = PageTextChunk.objects.filter(snapshot=snap).order_by("index")
                    if qs.exists():
                        lines = [c.content for c in qs]
                    # б) защитный путь — если чанков ещё нет, но есть snapshot.text
                    elif (snap.text or "").strip():
                        lines = [snap.text.strip()]
                # если снапшота нет — оставляем пустой список

                pages.append(
                    {
                        "job_id": job.id,
                        "snapshot_id": getattr(snap, "id", None),
                        "url": job.url,
                        "status": job.status,  # queued / running / done / error
                        "content": lines,
                    }
                )
                merged.extend(lines)

        else:
            # Фоллбек: собираем всё, что привязано по токенизированным чанкам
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
                "content": merged,  # <- агрегат по всем URL батча
                "pages": pages,  # <- для проверки/дебага
                "pages_count": len(pages),
            },
            status=200,
        )

        # ---- АГРЕГАТ ПО ВСЕМ СТРАНИЦАМ ----
        pages = []
        merged: list[str] = []

        scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()
        if scan:
            jobs = CrawlJob.objects.filter(scan=scan).order_by("id")
            for job in jobs:
                snap = PageSnapshot.objects.filter(job=job).order_by("-id").first()
                lines: List[str] = []
                if snap:
                    qs = PageTextChunk.objects.filter(snapshot=snap).order_by("index")
                    if qs.exists():
                        lines = [c.content for c in qs]
                    elif (snap.text or "").strip():
                        lines = [snap.text.strip()]
                pages.append(
                    {
                        "job_id": job.id,
                        "snapshot_id": getattr(snap, "id", None),
                        "url": job.url,
                        "status": job.status,
                        "content": lines,
                    }
                )
                merged.extend(lines)
        else:
            # Фоллбек: собираем по токенизированным чанкам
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
                "pages": pages,
                "pages_count": len(pages),
            },
            status=200,
        )


# ========================= PROBLEMS =========================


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
        token_raw = p.get("token") or ""
        token_norm = _norm_token(token_raw)

        # 1) Прямой путь: по token в таблице Problem
        qs = Problem.objects.all()
        if token_norm:
            direct = qs.filter(token=token_norm)
            if direct.exists():
                return direct.order_by("id")

            # 2) Фоллбек: собираем все snapshot'ы батча и возвращаем их проблемы
            _, snap_ids = _scan_and_snapshot_ids(token_raw)
            if snap_ids:
                return qs.filter(snapshot_id__in=snap_ids).order_by("id")

        # 3) Поддержка явных параметров (удобно в отладке/Postman)
        raw_id = p.get("snapshot_id") or p.get("job_id") or p.get("id")
        if raw_id:
            if Problem.objects.filter(snapshot_id=raw_id).exists():
                return qs.filter(snapshot_id=raw_id).order_by("id")
            snap_ids = list(
                PageSnapshot.objects.filter(job_id=raw_id).values_list("id", flat=True)
            )
            if snap_ids:
                return qs.filter(snapshot_id__in=snap_ids).order_by("id")

        return Problem.objects.none()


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
        token_raw = p.get("token") or ""
        token_norm = _norm_token(token_raw)

        # 1) Сначала пробуем по token в ProblemScore
        if token_norm:
            qs = ProblemScore.objects.filter(token=token_norm).order_by("-id")
            if qs.exists():
                obj = qs.first()
                return Response({"score": int(getattr(obj, "score", 60))})

            # 2) Фоллбек: по всем снапшотам батча берём последний score
            _, snap_ids = _scan_and_snapshot_ids(token_raw)
            if snap_ids:
                obj = (
                    ProblemScore.objects.filter(snapshot_id__in=snap_ids)
                    .order_by("-id")
                    .first()
                )
                if obj:
                    return Response({"score": int(getattr(obj, "score", 60))})

        # 3) Явные параметры (удобно в Postman/отладке)
        raw_id = p.get("snapshot_id") or p.get("job_id") or p.get("id")
        if raw_id:
            qs = ProblemScore.objects.all()
            if ProblemScore.objects.filter(snapshot_id=raw_id).exists():
                obj = qs.filter(snapshot_id=raw_id).order_by("-id").first()
                return Response({"score": int(getattr(obj, "score", 60))})
            else:
                snap_ids = list(
                    PageSnapshot.objects.filter(job_id=raw_id).values_list(
                        "id", flat=True
                    )
                )
                if snap_ids:
                    obj = qs.filter(snapshot_id__in=snap_ids).order_by("-id").first()
                    if obj:
                        return Response({"score": int(getattr(obj, "score", 60))})

        return Response({"score": 60})


# ========================= RECOMMENDATIONS =========================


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
        token_raw = self.request.query_params.get("token") or ""
        token_norm = _norm_token(token_raw)
        if not token_norm:
            return Recommendation.objects.none()

        # Прямой путь
        qs = Recommendation.objects.filter(token=token_norm)
        if qs.exists():
            return qs.order_by("id")

        # Фоллбек через scan -> все snapshots
        _, snap_ids = _scan_and_snapshot_ids(token_raw)
        if snap_ids:
            return Recommendation.objects.filter(snapshot_id__in=snap_ids).order_by(
                "id"
            )

        # Фоллбек через последний снапшот (исторические записи)
        td = _with_dashes(token_norm)
        snap = (
            PageSnapshot.objects.filter(job__scan__token__in=[td, token_raw])
            .order_by("-id")
            .first()
        )
        if not snap:
            return Recommendation.objects.none()

        return Recommendation.objects.filter(snapshot=snap).order_by("id")
