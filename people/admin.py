from django.contrib import admin

import audit.services as audit
from leave.admin import ReadOnlyAdmin

from .models import ApprovalDelegation, Department, Employee


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    search_fields = ["name"]


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ["__str__", "employee_number", "department", "manager", "start_date", "end_date"]
    list_filter = ["department"]
    search_fields = ["employee_number", "user__first_name", "user__last_name", "user__email"]
    autocomplete_fields = ["manager", "department", "user"]

    def save_model(self, request, obj, form, change):
        """The reporting line decides who may approve for whom, so every change to it is audited."""
        old_manager = Employee.objects.select_related("manager__user").get(pk=obj.pk).manager if change else None
        super().save_model(request, obj, form, change)
        if (change and "manager" in form.changed_data) or (not change and obj.manager_id):
            actor = getattr(request.user, "employee", None)
            audit.record(
                audit.Action.EMPLOYEE_MANAGER_CHANGED, actor=actor, subject=obj, target=obj,
                summary=f"{actor or request.user} moved {obj} from {old_manager or 'no manager'} to {obj.manager or 'no manager'}",
                previous_manager=str(old_manager) if old_manager else "", new_manager=str(obj.manager) if obj.manager else "",
                by_user=request.user.get_username(),
            )


@admin.register(ApprovalDelegation)
class ApprovalDelegationAdmin(ReadOnlyAdmin):
    list_display = ["delegator", "delegate", "start_date", "end_date", "revoked_at"]
    list_filter = ["start_date", "end_date"]
    search_fields = ["delegator__user__last_name", "delegate__user__last_name"]
