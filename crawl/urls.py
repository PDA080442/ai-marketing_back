from django.urls import path
from .views import InputUrlsCreateView

app_name = "crawl"

urlpatterns = [
    path("input/urls/", InputUrlsCreateView.as_view(), name="input-urls"),
]
