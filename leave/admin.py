from django.contrib import admin

import audit.services as audit

from .models import LeaveLedgerEntry, LeaveRequest, LeaveType


class ReadOnlyAdmin(admin.ModelAdmin):
    """
    Records that carry an approval workflow are view-only in the admin site. Changing them here would skip
    the approval rules, the balance ledger and the audit trail, so the application does it instead.
    """

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LeaveType)
class LeaveTypeAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "annual_entitlement", "accrual", "cycle_months", "max_carry_over", "active"]


@admin.register(LeaveRequest)
class LeaveRequestAdmin(ReadOnlyAdmin):
    list_display = ["employee", "leave_type", "start_date", "end_date", "days", "status", "decided_by"]
    list_filter = ["status", "leave_type"]
    search_fields = ["employee__user__first_name", "employee__user__last_name"]
    date_hierarchy = "start_date"


@admin.register(LeaveLedgerEntry)
class LeaveLedgerEntryAdmin(admin.ModelAdmin):
    """Ledger rows are append-only. Corrections are made with new ADJUSTMENT rows, and each one is audited."""

    list_display = ["employee", "leave_type", "kind", "days", "effective_date", "note", "created_by"]
    list_filter = ["kind", "leave_type"]
    search_fields = ["employee__user__first_name", "employee__user__last_name", "note"]
    date_hierarchy = "effective_date"

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        obj.created_by = request.user
        super().save_model(request, obj, form, change)
        actor = getattr(request.user, "employee", None)
        audit.record(
            audit.Action.LEAVE_ADJUSTED, actor=actor, subject=obj.employee, target=obj,
            summary=f"{actor or request.user} adjusted {obj.employee}'s {obj.leave_type.name} by {obj.days:+} days",
            leave_type=obj.leave_type.name, days=obj.days, kind=obj.kind, effective_date=obj.effective_date,
            note=obj.note, by_user=request.user.get_username(),
        )
