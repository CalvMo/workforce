from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

app_name = "api"

router = DefaultRouter(trailing_slash=True)
router.register("leave/types", views.LeaveTypeViewSet, basename="leave-type")
router.register("leave/requests", views.LeaveRequestViewSet, basename="leave-request")
router.register("timesheets", views.TimesheetViewSet, basename="timesheet")
router.register("activity", views.ActivityViewSet, basename="activity")
router.register("projects", views.ProjectViewSet, basename="project")

urlpatterns = [
    path("auth/token/", views.TokenView.as_view(), name="token"),
    path("me/", views.MeView.as_view(), name="me"),
    path("leave/calendar/", views.AvailabilityView.as_view(), name="availability"),
    path("leave/balances/", views.BalanceView.as_view(), name="balances"),
    path("", include(router.urls)),
]
