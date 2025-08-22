from __future__ import annotations

from typing import List

from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.generics import ListAPIView
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiTypes

from crawl.models import PageSnapshot
from crawl.services.text.chunk_store import ensure_chunks_for_snapshot
from crawl.services.ai.analyzer import analyze_snapshot_full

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
    ProblemSerializer,
    ProblemScoreSerializer,
    RecommendationSerializer,
    PanelTextQuerySer,
    PanelTextOut,
    ProblemsQuerySer,
    RecommendationQuerySer,
    AnalyzeNowQuerySer,
    build_problems_queryset,
    build_scores,
    build_recommendations_queryset,
)


# =============================== PANEL =====================================


class PanelTextView(APIView):
    @extend_schema(
        tags=["Panel"],
        summary="Текстовые фрагменты страницы (панель)",
        description=(
            "Возвращает очищённый текст, разбитый на читаемые фрагменты. "
            "Обязательный параметр `token` — идентификатор батча. "
            "Если передать `all=1`, вернётся агрегат по **всем** страницам батча "
            "(`content` — склеенный массив; также будут поля `pages` и `pages_count`)."
        ),
        parameters=[
            OpenApiParameter(
                name="token",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                required=True,
                description="Токен батча (uuid с/без дефисов).",
            ),
            OpenApiParameter(
                name="all",
                type=OpenApiTypes.BOOL,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Если 1/true — вернуть агрегат по всем страницам батча.",
            ),
        ],
        responses={200: PanelTextOut},
    )
    def get(self, request):
        q = PanelTextQuerySer(data=request.query_params)
        q.is_valid(raise_exception=True)
        token_norm, want_all, token_raw, token_dash = q.normalized()

        if want_all:
            payload = PanelTextOut.build_aggregate(token_norm, token_raw, token_dash)
        else:
            payload = PanelTextOut.build_single(token_norm, token_raw, token_dash)

        return Response(payload, status=200)


# =============================== ПРОБЛЕМЫ ==================================


@extend_schema(
    tags=["Problems"],
    summary="Список проблем",
    description=(
        "Возвращает проблемы, найденные анализом. Можно фильтровать:\n"
        "- по `token` (прямо или через батч);\n"
        "- по `snapshot_id` или `job_id`.\n"
        "Если параметры не заданы, вернётся пустой список."
    ),
    parameters=[
        OpenApiParameter(
            "token",
            OpenApiTypes.STR,
            OpenApiParameter.QUERY,
            required=False,
            description="Токен батча (uuid с/без дефисов).",
        ),
        OpenApiParameter(
            "snapshot_id",
            OpenApiTypes.INT,
            OpenApiParameter.QUERY,
            required=False,
            description="Явный ID снапшота.",
        ),
        OpenApiParameter(
            "job_id",
            OpenApiTypes.INT,
            OpenApiParameter.QUERY,
            required=False,
            description="ID задания (все снапшоты этого задания).",
        ),
        OpenApiParameter(
            "id",
            OpenApiTypes.INT,
            OpenApiParameter.QUERY,
            required=False,
            description="Совместимость: snapshot_id/job_id/id.",
        ),
    ],
    responses={200: ProblemSerializer(many=True)},
)
class ProblemListView(ListAPIView):
    serializer_class = ProblemSerializer

    def get_queryset(self):
        q = ProblemsQuerySer(data=self.request.query_params)
        q.is_valid(raise_exception=True)
        params = q.normalized()
        return build_problems_queryset(params)


class ProblemScoreView(APIView):
    @extend_schema(
        tags=["Problems"],
        summary="Сводный Score",
        description=(
            "Возвращает средний Score по выборке:\n"
            "- по `token` (прямо или через все снапшоты батча);\n"
            "- либо по `snapshot_id` / `job_id`.\n"
            "Если данных нет — по умолчанию `60`."
        ),
        parameters=[
            OpenApiParameter(
                "token",
                OpenApiTypes.STR,
                OpenApiParameter.QUERY,
                required=False,
                description="Токен батча (uuid с/без дефисов).",
            ),
            OpenApiParameter(
                "snapshot_id",
                OpenApiTypes.INT,
                OpenApiParameter.QUERY,
                required=False,
                description="Явный ID снапшота.",
            ),
            OpenApiParameter(
                "job_id",
                OpenApiTypes.INT,
                OpenApiParameter.QUERY,
                required=False,
                description="ID задания (все снапшоты этого задания).",
            ),
            OpenApiParameter(
                "id",
                OpenApiTypes.INT,
                OpenApiParameter.QUERY,
                required=False,
                description="Совместимость: snapshot_id/job_id/id.",
            ),
        ],
        responses={200: ProblemScoreSerializer},
    )
    def get(self, request, *args, **kwargs):
        q = ProblemsQuerySer(data=request.query_params)
        q.is_valid(raise_exception=True)
        params = q.normalized()

        scores = build_scores(params)
        if not scores:
            return Response({"score": 60})

        avg = int(round(sum(scores) / max(1, len(scores))))
        return Response({"score": avg})


# ============================= РЕКОМЕНДАЦИИ ================================


@extend_schema(
    tags=["Recomendations"],
    summary="Список рекомендаций",
    description=(
        "Возвращает рекомендации, сформированные анализом. "
        "Обязательный параметр `token`. Сначала ищем по `token`, "
        "если пусто — ищем батч и берём все его снапшоты."
    ),
    parameters=[
        OpenApiParameter(
            name="token",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            required=True,
            description="Токен батча (uuid с/без дефисов).",
        )
    ],
    responses={200: RecommendationSerializer(many=True)},
)
class RecommendationListView(ListAPIView):
    serializer_class = RecommendationSerializer

    def get_queryset(self):
        q = RecommendationQuerySer(data=self.request.query_params)
        q.is_valid(raise_exception=True)
        token_raw = q.normalized()["token_raw"]
        return build_recommendations_queryset(token_raw)


# ==================== DEBUG: ручной запуск анализа =========================


@extend_schema(
    tags=["Problems", "Recomendations"],
    summary="Analyze NOW (debug)",
    description=(
        "Ручной запуск анализа для отладки. Источник выбирается по приоритету:\n"
        "1) snapshot_id; 2) job_id; 3) token (все снапшоты батча). "
        "Результаты пишутся в БД (Problems, Recommendations, ProblemScore)."
    ),
    parameters=[
        OpenApiParameter(
            "token",
            OpenApiTypes.STR,
            OpenApiParameter.QUERY,
            required=False,
            description="Токен батча (uuid с/без дефисов).",
        ),
        OpenApiParameter(
            "snapshot_id",
            OpenApiTypes.INT,
            OpenApiParameter.QUERY,
            required=False,
            description="Явный ID снапшота.",
        ),
        OpenApiParameter(
            "job_id",
            OpenApiTypes.INT,
            OpenApiParameter.QUERY,
            required=False,
            description="ID задания (все снапшоты этого задания).",
        ),
    ],
    responses={200: OpenApiTypes.OBJECT},
)
class AnalyzeNowView(APIView):
    def get(self, request):
        q = AnalyzeNowQuerySer(data=request.query_params)
        q.is_valid(raise_exception=True)
        params = q.normalized()

        snaps: List[PageSnapshot] = []
        if params["snapshot_id"]:
            s = PageSnapshot.objects.filter(id=params["snapshot_id"]).first()
            if s:
                snaps = [s]
        elif params["job_id"]:
            snaps = list(
                PageSnapshot.objects.filter(job_id=params["job_id"]).order_by("id")
            )
        elif params["token_norm"]:
            scan = (
                Scan.objects.filter(
                    token__in=[params["token_dash"], params["token_raw"]]
                )
                .order_by("-id")
                .first()
            )
            if scan:
                snaps = list(PageSnapshot.objects.filter(job__scan=scan).order_by("id"))

        if not snaps:
            return Response({"analyzed": [], "count": 0})

        analyzed_ids: List[int] = []
        for s in snaps:
            # гарантируем наличие чанков, чтобы ИИ было что анализировать
            ensure_chunks_for_snapshot(
                s, max_tokens=1200, min_tokens=300, overlap_sentences=1
            )
            analyze_snapshot_full(s.id)
            analyzed_ids.append(s.id)

        return Response({"analyzed": analyzed_ids, "count": len(analyzed_ids)})
