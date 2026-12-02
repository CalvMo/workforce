"""The activity feed: a per-person, readable view of the audit trail.

The audit log (`audit.views.log`) is the complete record for auditors. The feed answers a different
question, "what has been happening that concerns me?", so each person only sees events they were part
of or that concern the people they approve for.
"""

from django.db.models import Q

from people.permissions import reports_q

from .models import AuditEvent

Action = AuditEvent.Action

# What a feed entry looks like: which filter group it belongs to and which colour tone it takes.
PRESENTATION = {
    Action.LEAVE_SUBMITTED: ("leave", "submitted"),
    Action.LEAVE_APPROVED: ("leave", "approved"),
    Action.LEAVE_REJECTED: ("leave", "rejected"),
    Action.LEAVE_CANCELLED: ("leave", "cancelled"),
    Action.TIMESHEET_SUBMITTED: ("timesheet", "submitted"),
    Action.TIMESHEET_APPROVED: ("timesheet", "approved"),
    Action.TIMESHEET_REJECTED: ("timesheet", "rejected"),
    Action.DELEGATION_CREATED: ("delegation", "upcoming"),
    Action.DELEGATION_REVOKED: ("delegation", "cancelled"),
    Action.LEAVE_ADJUSTED: ("leave", "upcoming"),
    Action.EMPLOYEE_MANAGER_CHANGED: ("employee", "upcoming"),
}
GROUPS = [("leave", "Leave"), ("timesheet", "Timesheets"), ("delegation", "Delegation"), ("employee", "Employment")]
SCOPES = [("", "Everything for me"), ("mine", "My own"), ("team", "My team")]
EVERYONE = ("everyone", "Everyone")
VIEW_ALL_PERM = "audit.view_auditevent"


def tone(action) -> str:
    return PRESENTATION.get(action, ("", "draft"))[1]


def scopes_for(user):
    return SCOPES + ([EVERYONE] if user.has_perm(VIEW_ALL_PERM) else [])


def involves(employee) -> Q:
    """Events the person did, that happened to them, or that they were handed or stood in for."""
    return (
        Q(actor=employee) | Q(subject=employee) | Q(on_behalf_of=employee)
        | Q(action__startswith="delegation.", details__delegate_id=employee.pk)
    )


def feed_for(employee, user, *, scope="", group=""):
    """Events `employee` (signed in as `user`) may see, newest first, optionally narrowed."""
    mine = involves(employee)
    team = reports_q(employee, prefix="subject")
    if scope == "everyone" and user.has_perm(VIEW_ALL_PERM):
        events = AuditEvent.objects.all()
    elif scope == "mine":
        events = AuditEvent.objects.filter(mine)
    elif scope == "team":
        events = AuditEvent.objects.filter(team).exclude(mine)
    else:
        events = AuditEvent.objects.filter(mine | team)

    if group in dict(GROUPS):
        events = events.filter(action__startswith=f"{group}.")
    return events.select_related("actor__user", "subject__user", "on_behalf_of__user")
