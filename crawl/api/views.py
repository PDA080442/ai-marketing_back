from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.generics import ListAPIView
from crawl.models import PageTextChunk, Problem, ProblemScore, Recommendation
from .serializers import (
    PageTextChunkSerializer,
    ProblemSerializer,
    ProblemScoreSerializer,
    RecommendationSerializer,
)


# --- PANEL ---
class PanelTextView(APIView):
    def get(self, request):
        token = request.query_params.get("token")
        if not token:
            return Response({"detail": "token required"}, status=400)
        chunks = PageTextChunk.objects.filter(token=token).order_by("index")
        return Response({"id": token, "content": [c.content for c in chunks]})


# --- PROBLEMS ---
class ProblemListView(ListAPIView):
    serializer_class = ProblemSerializer

    def get_queryset(self):
        token = self.request.query_params.get("token")
        if not token:
            return Problem.objects.none()
        return Problem.objects.filter(token=token)


class ProblemScoreView(APIView):
    def get(self, request):
        token = request.query_params.get("token")
        if not token:
            return Response({"detail": "token required"}, status=400)
        score = ProblemScore.objects.filter(token=token).last()
        if not score:
            return Response({"score": 0})
        return Response(ProblemScoreSerializer(score).data)


# --- RECOMMENDATIONS ---
class RecommendationListView(ListAPIView):
    serializer_class = RecommendationSerializer

    def get_queryset(self):
        token = self.request.query_params.get("token")
        if not token:
            return Recommendation.objects.none()
        return Recommendation.objects.filter(token=token)
