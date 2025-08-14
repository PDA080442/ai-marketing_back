from django.urls import path
from .views import InputUrlsCreateView, QueueLinkListView, QueueLinkDeleteView

app_name = "crawl"

urlpatterns = [
    # POST отправка url
    path("input/urls/", InputUrlsCreateView.as_view(), name="input-urls"),
    # GET список очереди по токену
    path("queue/link/", QueueLinkListView.as_view(), name="queue-link-list"),
    # DELETE одна ссылка по id (+ token в query)
    path(
        "queue/link/<int:job_id>/",
        QueueLinkDeleteView.as_view(),
        name="queue-link-delete",
    ),
]
