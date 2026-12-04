from django.urls import path

from . import calendar_views, views

app_name = "leave"

urlpatterns = [
    path("", views.my_leave, name="mine"),
    path("<int:pk>/cancel/", views.cancel, name="cancel"),
    path("<int:pk>/attachment/", views.attachment, name="attachment"),
    path("approvals/", views.approvals, name="approvals"),
    path("approvals/<int:pk>/", views.decide, name="decide"),
    path("team/", views.team_calendar, name="team"),
    path("calendar/", calendar_views.calendar, name="calendar"),
]
