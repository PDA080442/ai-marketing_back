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
)
from .serializers import (
    PageTextChunkSerializer,  # не используется во вьюхе, но оставляю импорт как было
    ProblemSerializer,
    ProblemScoreSerializer,
    RecommendationSerializer,
)
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiTypes


# ----- утилиты -----
def _norm_token(s: str) -> str:
    """Убрать дефисы из токена (каноничный вид в БД)."""
    return (s or "").replace("-", "")


def _with_dashes(t: str) -> str:
    """32-символьную hex-строку привести к uuid-виду с дефисами (для поиска Scan.token)."""
    if len(t) == 32:
        return f"{t[0:8]}-{t[8:12]}-{t[12:16]}-{t[16:20]}-{t[20:32]}"
    return t


# ----- Схемы только для Swagger -----
class PanelTextOut(serializers.Serializer):
    id = serializers.CharField()
    content = serializers.ListField(child=serializers.CharField())


# --- PANEL ---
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
                description="Result token (with or without dashes)",
            )
        ],
        responses={200: PanelTextOut},
    )
    def get(self, request):
        raw = request.query_params.get("token") or ""
        if not raw:
            return Response({"detail": "token required"}, status=400)

        token = _norm_token(raw)
        chunks = PageTextChunk.objects.filter(token=token).order_by("index")

        # Фоллбек через snapshot (на случай старых записей с иным форматом токена)
        if not chunks.exists():
            td = _with_dashes(token)
            snap = (
                PageSnapshot.objects.filter(job__scan__token__in=[td, raw])
                .order_by("-id")
                .first()
            )
            if snap:
                chunks = PageTextChunk.objects.filter(snapshot=snap).order_by("index")

        return Response({"id": token, "content": [c.content for c in chunks]})


# --- PROBLEMS ---
@extend_schema(
    tags=["Problems"],
    summary="List problems for a token",
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            required=True,
            description="Result token (with or without dashes)",
        )
    ],
    responses={200: ProblemSerializer(many=True)},
)
# crawl/api/views.py
class ProblemListView(ListAPIView):
    serializer_class = ProblemSerializer

    def get_queryset(self):
        params = self.request.query_params
        raw_token = params.get("token") or ""
        token = _norm_token(raw_token)

        snapshot_id = params.get("id") or params.get("snapshot_id")

        qs = Problem.objects.all()

        # опционально по token
        if token:
            qs = qs.filter(token=token)

        # опционально по snapshot_id
        if snapshot_id:
            qs = qs.filter(snapshot_id=snapshot_id)

        # если ничего не передали — пусто (как и было по факту)
        if not token and not snapshot_id:
            return Problem.objects.none()

        return qs.order_by("id")


class ProblemScoreView(APIView):
    @extend_schema(
        tags=["Problems"],
        summary="Get overall Score for a token",
        parameters=[
            OpenApiParameter(
                name="token",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Result token (with or without dashes)",
            )
        ],
        responses={200: ProblemScoreSerializer},
    )
    def get(self, request, *args, **kwargs):
        params = request.query_params
        raw_token = params.get("token") or ""
        token = _norm_token(raw_token)

        snapshot_id = params.get("id") or params.get("snapshot_id")

        qs = ProblemScore.objects.all()

        if token:
            qs = qs.filter(token=token)
        if snapshot_id:
            qs = qs.filter(snapshot_id=snapshot_id)

        score_obj = qs.order_by("-id").first()
        if not score_obj:
            # сохраняем прежнее поведение по умолчанию
            return Response({"score": 60})

        return Response({"score": score_obj.score})


# --- RECOMMENDATIONS ---
@extend_schema(
    tags=["Recommendations"],
    summary="List recommendations for a token",
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            required=True,
            description="Result token (with or without dashes)",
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

        # фоллбек через snapshot
        td = _with_dashes(token)
        snap = (
            PageSnapshot.objects.filter(job__scan__token__in=[td, raw])
            .order_by("-id")
            .first()
        )
        if not snap:
            return Recommendation.objects.none()

        return Recommendation.objects.filter(snapshot=snap).order_by("id")
