from rest_framework import serializers
from crawl.models import PageTextChunk, Problem, ProblemScore, Recommendation


class PageTextChunkSerializer(serializers.ModelSerializer):
    class Meta:
        model = PageTextChunk
        fields = ["id", "content", "index"]


class ProblemSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="ext_id", read_only=True)

    class Meta:
        model = Problem
        fields = [
            "id",
            "title",
            "details",
            "severity",
            "category",
            "selector",
            "occurrences",
            "excerpt",
        ]


class ProblemScoreSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProblemScore
        fields = ["score"]


class RecommendationSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="ext_id")

    class Meta:
        model = Recommendation
        fields = [
            "id",
            "title",
            "details",
            "category",
            "priority",
            "impact",
            "effort",
            "excerpt",
        ]
