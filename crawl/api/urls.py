from django.urls import path
from .views import (
    PanelTextView,
    ProblemListView,
    ProblemScoreView,
    RecommendationListView,
    AnalyzeNowView,
)

urlpatterns = [
    # PANEL
    path("panel/text/", PanelTextView.as_view()),
    # PROBLEMS
    path("problems/list/", ProblemListView.as_view()),
    path("problems/score/", ProblemScoreView.as_view()),
    # RECOMMENDATIONS
    path("recommendations/list/", RecommendationListView.as_view()),
    # DEBUG
    path("problems/analyze/", AnalyzeNowView.as_view()),
]
