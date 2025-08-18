# crawl/api/panel_urls.py
from django.urls import path
from .panel_views import MetadataView, DomView, TextView

urlpatterns = [
    path("metadata/", MetadataView.as_view(), name="panel-metadata"),
    path("dom/", DomView.as_view(), name="panel-dom"),
    path("text/", TextView.as_view(), name="panel-text"),
]
