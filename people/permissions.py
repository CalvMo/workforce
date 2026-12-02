"""Shared approval rules for leave requests and timesheets.

Approval follows the reporting line: an employee's manager may decide on their
items, nobody may decide on their own, and a user holding the app's "change"
permission (for example an HR group) may decide for everyone else.

A manager can also delegate approvals to a colleague for a date range (see
`people.models.ApprovalDelegation`). A delegate stands in for the delegator, so they
may decide on the delegator's direct reports while the delegation is active.
"""

from django.db.models import Q

from .models import ApprovalDelegation, Employee


def delegators_for(approver: Employee, on=None):
    """IDs of the managers who have an active delegation to `approver` on the given day."""
    return ApprovalDelegation.objects.active_on(on).filter(delegate=approver).values_list("delegator_id", flat=True)


def can_approve(approver: Employee | None, subject: Employee, user=None, *, perm: str, on=None) -> bool:
    """May `approver` (backed by `user`) decide on an item belonging to `subject`?"""
    if approver and approver.pk == subject.pk:
        return False  # nobody approves their own items
    if approver and approver.manages(subject):
        return True
    if approver and subject.manager_id and subject.manager_id in set(delegators_for(approver, on)):
        return True  # standing in for the subject's manager
    return bool(user and user.has_perm(perm))


def reports_q(approver: Employee, on=None, prefix: str = "employee") -> Q:
    """Q matching items whose employee reports to `approver`, directly or through an active delegation."""
    manager_ids = {approver.pk, *delegators_for(approver, on)}
    return Q(**{f"{prefix}__manager__in": manager_ids})


def approvable_by(qs, approver: Employee, user, *, perm: str, on=None):
    """Narrow a queryset of items (with an `employee` field) to those `approver` may decide on."""
    if not user.has_perm(perm):
        qs = qs.filter(reports_q(approver, on))
    return qs.exclude(employee=approver)
