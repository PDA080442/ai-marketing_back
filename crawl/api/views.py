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
    CrawlJob,
    Scan,
)
from .serializers import (
    PageTextChunkSerializer,
    ProblemSerializer,
    ProblemScoreSerializer,
    RecommendationSerializer,
)
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiTypes

# NEW: для ручного запуска анализа
from crawl.services.text.chunk_store import ensure_chunks_for_snapshot
from crawl.services.ai.analyzer import analyze_snapshot_full


# ===== Утилиты ==============================================================


def _norm_token(s: str) -> str:
    return (s or "").replace("-", "").strip()


def _with_dashes(t: str) -> str:
    t = (t or "").strip()
    if len(t) == 32:
        return f"{t[0:8]}-{t[8:12]}-{t[12:16]}-{t[16:20]}-{t[20:32]}"
    return t


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


def _score_from_problems_qs(qs) -> int:
    penalties = {"critical": 22, "high": 12, "medium": 6, "low": 2, "info": 0}
    score = 100.0
    for p in qs:
        sev = (p.severity or "medium").lower()
        occ = p.occurrences or 1
        occ = max(1, min(int(occ), 10))
        base_penalty = penalties.get(sev, 6)
        mult = 1.0 + 0.35 * (occ - 1) ** 0.6
        score -= base_penalty * mult
    return max(1, min(100, round(score)))


# ===== Swagger-схемы ========================================================


class PanelTextOut(serializers.Serializer):
    id = serializers.CharField()
    content = serializers.ListField(child=serializers.CharField())


# ===== PANEL ================================================================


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

        # 1) Режим одного снапшота (совместимость)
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
                {"id": token_norm, "content": [c.content for c in chunks]}, status=200
            )

        # 2) Агрегат по всему батчу
        td = _with_dashes(token_norm)
        scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()

        pages = []
        merged: list[str] = []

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


# ===== ПРОБЛЕМЫ =============================================================


@extend_schema(
    tags=["Problems"],
    summary="List problems for a token (and/or snapshot/job)",
    parameters=[
        OpenApiParameter(
            "token", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False
        ),
        OpenApiParameter(
            "id",
            OpenApiTypes.INT,
            OpenApiParameter.QUERY,
            required=False,
            description="Snapshot ID or Job ID (fallback logic)",
        ),
        OpenApiParameter(
            "snapshot_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False
        ),
        OpenApiParameter(
            "job_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False
        ),
    ],
    responses={200: ProblemSerializer(many=True)},
)
class ProblemListView(ListAPIView):
    serializer_class = ProblemSerializer

    def get_queryset(self):
        p = self.request.query_params
        raw = p.get("token") or ""
        token = _norm_token(raw)
        raw_id = p.get("snapshot_id") or p.get("job_id") or p.get("id")

        base = Problem.objects.all()

        # 1) По token
        if token:
            qs_tok = base.filter(token=token)
            if qs_tok.exists():
                return qs_tok.order_by("id")

            # 2) Фоллбек через scan → snapshots
            td = _with_dashes(token)
            scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()
            if scan:
                snap_ids = (
                    PageSnapshot.objects.filter(job__scan=scan)
                    .values_list("id", flat=True)
                    .distinct()
                )
                qs = base.filter(snapshot_id__in=snap_ids)
                if qs.exists():
                    return qs.order_by("id")

        # 3) Явный snapshot_id/job_id
        if raw_id:
            if base.filter(snapshot_id=raw_id).exists():
                return base.filter(snapshot_id=raw_id).order_by("id")
            else:
                snap_ids = PageSnapshot.objects.filter(job_id=raw_id).values_list(
                    "id", flat=True
                )
                return base.filter(snapshot_id__in=snap_ids).order_by("id")

        return Problem.objects.none()


class ProblemScoreView(APIView):
    @extend_schema(
        tags=["Problems"],
        summary="Get overall Score for a token (and/or snapshot/job)",
        parameters=[
            OpenApiParameter(
                "token", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False
            ),
            OpenApiParameter(
                "id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False
            ),
            OpenApiParameter(
                "snapshot_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False
            ),
            OpenApiParameter(
                "job_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False
            ),
        ],
        responses={200: ProblemScoreSerializer},
    )
    def get(self, request, *args, **kwargs):
        p = request.query_params
        raw = p.get("token") or ""
        token = _norm_token(raw)
        raw_id = p.get("snapshot_id") or p.get("job_id") or p.get("id")

        base = ProblemScore.objects.all()

        # --- 1) По токену есть явные записи ProblemScore?
        if token:
            qs_tok = base.filter(token=token).order_by("-id")
            if qs_tok.exists():
                # Если много снапшотов — усредним
                vals = list(qs_tok.values_list("score", flat=True))
                if vals:
                    return Response({"score": int(round(sum(vals) / len(vals)))})
            # Фоллбек через scan → snapshots
            td = _with_dashes(token)
            scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()
            if scan:
                snap_ids = (
                    PageSnapshot.objects.filter(job__scan=scan)
                    .values_list("id", flat=True)
                    .distinct()
                )
                vals = list(
                    base.filter(snapshot_id__in=snap_ids).values_list(
                        "score", flat=True
                    )
                )
                if vals:
                    return Response({"score": int(round(sum(vals) / len(vals)))})

        # --- 2) Явный snapshot/job
        if raw_id:
            if base.filter(snapshot_id=raw_id).exists():
                vals = list(
                    base.filter(snapshot_id=raw_id).values_list("score", flat=True)
                )
                if vals:
                    return Response({"score": int(round(sum(vals) / len(vals)))})
            else:
                snap_ids = PageSnapshot.objects.filter(job_id=raw_id).values_list(
                    "id", flat=True
                )
                vals = list(
                    base.filter(snapshot_id__in=snap_ids).values_list(
                        "score", flat=True
                    )
                )
                if vals:
                    return Response({"score": int(round(sum(vals) / len(vals)))})

        # --- 3) В БД нет ProblemScore → посчитаем по проблемам (чтобы не было «вечных 60»)
        problems_qs = None
        if token:
            problems_qs = Problem.objects.filter(token=token)
            if not problems_qs.exists():
                td = _with_dashes(token)
                scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()
                if scan:
                    snap_ids = (
                        PageSnapshot.objects.filter(job__scan=scan)
                        .values_list("id", flat=True)
                        .distinct()
                    )
                    problems_qs = Problem.objects.filter(snapshot_id__in=snap_ids)

        elif raw_id:
            if Problem.objects.filter(snapshot_id=raw_id).exists():
                problems_qs = Problem.objects.filter(snapshot_id=raw_id)
            else:
                snap_ids = PageSnapshot.objects.filter(job_id=raw_id).values_list(
                    "id", flat=True
                )
                problems_qs = Problem.objects.filter(snapshot_id__in=snap_ids)

        if problems_qs and problems_qs.exists():
            return Response({"score": _score_from_problems_qs(problems_qs)})

        # Ничего не нашли — вернём нейтральный
        return Response({"score": 60})


# ===== РЕКОМЕНДАЦИИ =========================================================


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

        # Фоллбек, если token не записан в рекомендациях — искать по снапшотам батча
        td = _with_dashes(token)
        scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()
        if not scan:
            return Recommendation.objects.none()

        snap_ids = (
            PageSnapshot.objects.filter(job__scan=scan)
            .values_list("id", flat=True)
            .distinct()
        )
        return Recommendation.objects.filter(snapshot_id__in=snap_ids).order_by("id")


# ===== DEBUG: ручной запуск анализа =========================================


@extend_schema(
    tags=["Problems", "Recommendations"],
    summary="Analyze NOW (debug) — запускает анализ по token/snapshot/job и пишет в БД",
    parameters=[
        OpenApiParameter(
            "token", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False
        ),
        OpenApiParameter(
            "snapshot_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False
        ),
        OpenApiParameter(
            "job_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False
        ),
    ],
    responses={200: OpenApiTypes.OBJECT},
)
class AnalyzeNowView(APIView):
    def get(self, request):
        p = request.query_params
        raw = p.get("token") or ""
        token = _norm_token(raw)
        snapshot_id = p.get("snapshot_id")
        job_id = p.get("job_id")

        snaps: List[PageSnapshot] = []

        if snapshot_id:
            s = PageSnapshot.objects.filter(id=snapshot_id).first()
            if s:
                snaps = [s]
        elif job_id:
            snaps = list(PageSnapshot.objects.filter(job_id=job_id).order_by("id"))
        elif token:
            td = _with_dashes(token)
            scan = Scan.objects.filter(token__in=[td, raw]).order_by("-id").first()
            if scan:
                snaps = list(PageSnapshot.objects.filter(job__scan=scan).order_by("id"))

        if not snaps:
            return Response({"analyzed": [], "count": 0})

        analyzed_ids: List[int] = []
        for s in snaps:
            ensure_chunks_for_snapshot(
                s, max_tokens=1200, min_tokens=300, overlap_sentences=1
            )
            analyze_snapshot_full(s.id)
            analyzed_ids.append(s.id)

        return Response({"analyzed": analyzed_ids, "count": len(analyzed_ids)})
