from rest_framework import serializers


class ProblemOut(serializers.Serializer):
    id = serializers.CharField()
    title = serializers.CharField()
    details = serializers.CharField()
    severity = serializers.CharField()
    category = serializers.CharField()
    selector = serializers.CharField(allow_blank=True)
    occurrences = serializers.IntegerField()
    excerpt = serializers.CharField(allow_blank=True)


class ProblemScoreOut(serializers.Serializer):
    score = serializers.IntegerField()
