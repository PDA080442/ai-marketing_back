from django.urls import path
from .views import InputUrlsCreateView, QueueListView

app_name = "crawl"

urlpatterns = [
    path("input/urls/", InputUrlsCreateView.as_view(), name="input-urls"),
    path(
        "api/queue", QueueListView.as_view(), name="queue"
    ),  # даёт /queue и /queue?{token}
]
