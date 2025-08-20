from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.generics import ListAPIView
from rest_framework import serializers

from crawl.models import PageTextChunk, Problem, ProblemScore, Recommendation
from .serializers import (
    PageTextChunkSerializer,  # не используется во вьюхе, но оставляю импорт как было
    ProblemSerializer,
    ProblemScoreSerializer,
    RecommendationSerializer,
)
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiTypes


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
                description="Result token (without dashes)",
            )
        ],
        responses={200: PanelTextOut},
    )
    def get(self, request):
        token = request.query_params.get("token")
        if not token:
            return Response({"detail": "token required"}, status=400)
        chunks = PageTextChunk.objects.filter(token=token).order_by("index")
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
            description="Result token (without dashes)",
        )
    ],
    responses={200: ProblemSerializer(many=True)},
)
class ProblemListView(ListAPIView):
    serializer_class = ProblemSerializer

    def get_queryset(self):
        token = (self.request.query_params.get("token") or "").replace("-", "")
        if not token:
            return Problem.objects.none()
        return Problem.objects.filter(token=token)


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
                description="Result token (without dashes)",
            )
        ],
        responses={200: ProblemScoreSerializer},
    )
    def get(self, request):
        token = (request.query_params.get("token") or "").replace("-", "")
        if not token:
            return Response({"detail": "token required"}, status=400)
        score = ProblemScore.objects.filter(token=token).last()
        if not score:
            return Response({"score": 0})
        return Response(ProblemScoreSerializer(score).data)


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
            description="Result token (without dashes)",
        )
    ],
    responses={200: RecommendationSerializer(many=True)},
)
class RecommendationListView(ListAPIView):
    serializer_class = RecommendationSerializer

    def get_queryset(self):
        token = self.request.query_params.get("token")
        if not token:
            return Recommendation.objects.none()
        normalized = token.replace("-", "")
        return Recommendation.objects.filter(token=normalized)
