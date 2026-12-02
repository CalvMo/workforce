from django.core.exceptions import PermissionDenied
from django.db import models


class AuditEvent(models.Model):
    """
    One row per notable action: who did what to whose record, and on what basis.

    Rows are append-only. Names and a summary are snapshotted as text, and the employee links are
    SET_NULL, so the trail stays readable after a record or an employee is removed. Corrections are
    new events, never edits.
    """

    class Action(models.TextChoices):
        LEAVE_SUBMITTED = "leave.submitted", "Leave submitted"
        LEAVE_APPROVED = "leave.approved", "Leave approved"
        LEAVE_REJECTED = "leave.rejected", "Leave rejected"
        LEAVE_CANCELLED = "leave.cancelled", "Leave cancelled"
        TIMESHEET_SUBMITTED = "timesheet.submitted", "Timesheet submitted"
        TIMESHEET_APPROVED = "timesheet.approved", "Timesheet approved"
        TIMESHEET_REJECTED = "timesheet.rejected", "Timesheet rejected"
        DELEGATION_CREATED = "delegation.created", "Delegation created"
        DELEGATION_REVOKED = "delegation.revoked", "Delegation revoked"
        LEAVE_ADJUSTED = "leave.adjusted", "Leave balance adjusted"
        EMPLOYEE_MANAGER_CHANGED = "employee.manager_changed", "Reporting line changed"

    class Basis(models.TextChoices):
        MANAGER = "manager", "As manager"
        DELEGATE = "delegate", "As delegate"
        PERMISSION = "permission", "By permission (HR/admin)"

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    action = models.CharField(max_length=40, choices=Action.choices, db_index=True)
    actor = models.ForeignKey(
        "people.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="Who performed the action.",
    )
    actor_name = models.CharField(max_length=150, blank=True)
    subject = models.ForeignKey(
        "people.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="Whose record it concerns.",
    )
    subject_name = models.CharField(max_length=150, blank=True)
    on_behalf_of = models.ForeignKey(
        "people.Employee", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="For a delegated decision: the manager the actor stood in for.",
    )
    on_behalf_of_name = models.CharField(max_length=150, blank=True)
    basis = models.CharField(max_length=12, choices=Basis.choices, blank=True)
    target_type = models.CharField(max_length=40, blank=True)
    target_id = models.PositiveBigIntegerField(null=True, blank=True)
    summary = models.CharField(max_length=255)
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["subject", "-created_at"])]

    def __str__(self):
        return f"{self.get_action_display()}: {self.summary}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise PermissionDenied("Audit events are append-only and cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionDenied("Audit events are append-only and cannot be deleted.")
