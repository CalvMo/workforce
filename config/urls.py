from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from audit.feed_views import activity
from people.views import dashboard

urlpatterns = [
    path("", dashboard, name="dashboard"),
    path("activity/", activity, name="activity"),
    path("leave/", include("leave.urls")),
    path("timesheets/", include("timesheets.urls")),
    path("people/", include("people.urls")),
    path("audit/", include("audit.urls")),
    path("api/v1/", include("api.urls")),
    path("login/", auth_views.LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("admin/", admin.site.urls),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
