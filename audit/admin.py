from django.contrib import admin

from .models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Read-only: the audit trail is append-only and written by the application, never by hand."""

    list_display = ["created_at", "action", "actor_name", "subject_name", "basis", "summary"]
    list_filter = ["action", "basis"]
    search_fields = ["actor_name", "subject_name", "summary"]
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
