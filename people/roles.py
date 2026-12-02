"""Who is this person in the app? Roles drive what the dashboard shows and what the API reports.

Roles are never stored on their own. Each is derived from something that already grants real authority,
so a role label can never drift from what the person is actually allowed to do:

    manager   has direct reports
    delegate  holds an approval delegation that is in force today
    hr        holds the approve-any permissions (the "HR" group)
    auditor   may view the audit log (the "Auditor" group)
    admin     is staff, so may use the admin site
    employee  everyone with an employee record

Access itself is still enforced where the work happens (`people.permissions` and the services). This module
only describes it.
"""

from dataclasses import dataclass

from django.utils import timezone

from .models import ApprovalDelegation

HR_PERMS = ("leave.approve_any_leaverequest", "timesheets.approve_any_timesheet")
AUDIT_PERM = "audit.view_auditevent"


@dataclass(frozen=True)
class Role:
    key: str
    label: str


ADMIN = Role("admin", "Administrator")
HR = Role("hr", "HR")
AUDITOR = Role("auditor", "Auditor")
MANAGER = Role("manager", "Manager")
DELEGATE = Role("delegate", "Approval delegate")
EMPLOYEE = Role("employee", "Employee")


def has_hr_access(user) -> bool:
    return any(user.has_perm(p) for p in HR_PERMS)


def roles_for(employee, user, on=None) -> list[Role]:
    """The person's roles, most privileged first. `employee` is always at least an employee."""
    day = on or timezone.localdate()
    roles = []
    if user.is_staff:
        roles.append(ADMIN)
    if has_hr_access(user):
        roles.append(HR)
    if user.has_perm(AUDIT_PERM):
        roles.append(AUDITOR)
    if employee.is_manager:
        roles.append(MANAGER)
    if ApprovalDelegation.objects.active_on(day).filter(delegate=employee).exists():
        roles.append(DELEGATE)
    roles.append(EMPLOYEE)
    return roles


def can_approve_anything(employee, user, on=None) -> bool:
    """Is this person in the approval chain for anyone at all?"""
    roles = {r.key for r in roles_for(employee, user, on)}
    return bool(roles & {"manager", "delegate", "hr"})
