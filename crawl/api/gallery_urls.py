from django.urls import path

from .gallery_views import ScreenshotDownloadView, ScreenshotListView

urlpatterns = [
    path("screenshot/", ScreenshotListView.as_view(), name="gallery-screenshot-list"),
    path(
        "screenshot/<pk>/download/",
        ScreenshotDownloadView.as_view(),
        name="gallery-screenshot-download",
    ),
]
