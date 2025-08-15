from django.urls import path
from .views import InputUrlsCreateView, QueueLinkListView, QueueLinkDeleteView

app_name = "crawl"

urlpatterns = [
    path("input/urls/", InputUrlsCreateView.as_view(), name="input-urls"),

    # GET список
    path("queue/link",  QueueLinkListView.as_view(), name="queue-link-list-noslash"),
    path("queue/link/", QueueLinkListView.as_view(), name="queue-link-list"),

    # DELETE элемент
    path("queue/link/<int:job_id>",  QueueLinkDeleteView.as_view(), name="queue-link-delete-noslash"),
    path("queue/link/<int:job_id>/", QueueLinkDeleteView.as_view(), name="queue-link-delete"),
]
