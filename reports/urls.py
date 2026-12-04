from django.urls import path

from . import views

app_name = "reports"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("export/<str:fmt>/", views.export, name="export"),
]
