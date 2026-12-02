"""What the dashboard shows each role.

Every figure is computed from the same visibility rules the rest of the app enforces: approval counts use
`approvable_by`, team figures use the reporting line plus active delegations, and org-wide and audit figures
need the matching permission. A section is only built for a person who holds the role, so nobody's dashboard
carries data they could not open elsewhere in the app.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from audit.feed import feed_for, tone
from audit.models import AuditEvent
from leave import services as leave_services
from leave.models import LeaveRequest
from timesheets import services as ts_services
from timesheets.models import Timesheet

from .models import ApprovalDelegation, Employee
from .permissions import approvable_by, reports_q
from .roles import roles_for
from .utils import week_start_for

UPCOMING_DAYS = 14
LIST_LIMIT = 6


def employed(qs, today):
    return qs.filter(Q(end_date__isnull=True) | Q(end_date__gte=today), start_date__lte=today)


def away_today(employees, today):
    return (LeaveRequest.objects.filter(
        employee__in=employees, status=LeaveRequest.Status.APPROVED, start_date__lte=today, end_date__gte=today,
    ).select_related("employee__user", "leave_type").order_by("end_date"))


def upcoming_leave(employees, today):
    return (LeaveRequest.objects.filter(
        employee__in=employees, status__in=[LeaveRequest.Status.APPROVED, LeaveRequest.Status.PENDING],
        start_date__gt=today, start_date__lte=today + timedelta(days=UPCOMING_DAYS),
    ).select_related("employee__user", "leave_type").order_by("start_date"))


def missing_last_week(employees, today):
    """Employees in scope with no submitted or approved timesheet for last week."""
    last = week_start_for(today) - timedelta(days=7)
    in_scope = employees.filter(start_date__lte=last + timedelta(days=6)).filter(
        Q(end_date__isnull=True) | Q(end_date__gte=last))
    done = Timesheet.objects.filter(
        week_start=last, status__in=[Timesheet.Status.SUBMITTED, Timesheet.Status.APPROVED]
    ).values("employee_id")
    return in_scope.exclude(pk__in=done).select_related("user")


def build(emp: Employee, user, today=None) -> dict:
    today = today or timezone.localdate()
    roles = roles_for(emp, user, today)
    keys = {r.key for r in roles}

    ts = ts_services.get_or_create_week(emp, today)
    ctx = {
        "roles": roles,
        "balances": leave_services.balance_summary(emp),
        "ts": ts,
        "expected": ts_services.expected_hours(ts),
        "upcoming": emp.leave_requests.filter(
            end_date__gte=today, status__in=["pending", "approved"]).select_related("leave_type")[:5],
        "recent": [(e, tone(e.action)) for e in feed_for(emp, user)[:5]],
    }

    delegations = ApprovalDelegation.objects.active_on(today).select_related("delegator__user", "delegate__user")
    ctx["covering"] = delegations.filter(delegate=emp)
    ctx["delegated_away"] = delegations.filter(delegator=emp)

    # Anyone in the approval chain: what is waiting for them.
    if keys & {"manager", "delegate", "hr"}:
        ctx["pending_leave"] = approvable_by(
            LeaveRequest.objects.filter(status=LeaveRequest.Status.PENDING), emp, user,
            perm=leave_services.APPROVE_PERM, on=today).count()
        ctx["pending_ts"] = approvable_by(
            Timesheet.objects.filter(status=Timesheet.Status.SUBMITTED), emp, user,
            perm=ts_services.APPROVE_PERM, on=today).count()

    # Managers and delegates: their own team, by the reporting line (not org-wide, even for HR).
    if keys & {"manager", "delegate"}:
        team = employed(Employee.objects.filter(reports_q(emp, today, prefix="")), today)
        ctx["team"] = {
            "size": team.count(),
            "away_today": list(away_today(team, today)[:LIST_LIMIT]),
            "upcoming": list(upcoming_leave(team, today)[:LIST_LIMIT]),
            "missing": list(missing_last_week(team, today)[:LIST_LIMIT]),
            "missing_count": missing_last_week(team, today).count(),
        }

    if "hr" in keys:
        everyone = employed(Employee.objects.all(), today)
        ctx["org"] = {
            "headcount": everyone.count(),
            "away_today": away_today(everyone, today).count(),
            "away_list": list(away_today(everyone, today)[:LIST_LIMIT]),
            "pending_leave": LeaveRequest.objects.filter(status=LeaveRequest.Status.PENDING).count(),
            "pending_ts": Timesheet.objects.filter(status=Timesheet.Status.SUBMITTED).count(),
            "missing_count": missing_last_week(everyone, today).count(),
            "no_manager": everyone.filter(manager__isnull=True).count(),
        }

    if "auditor" in keys:
        since = timezone.now() - timedelta(days=7)
        recent = AuditEvent.objects.filter(created_at__gte=since)
        ctx["governance"] = {
            "events": recent.count(),
            "rejections": recent.filter(action__endswith=".rejected").count(),
            "delegated": recent.filter(basis="delegate").count(),
            "by_permission": recent.filter(basis="permission").count(),
            "adjustments": recent.filter(action=AuditEvent.Action.LEAVE_ADJUSTED).count(),
            "reporting_changes": recent.filter(action=AuditEvent.Action.EMPLOYEE_MANAGER_CHANGED).count(),
        }

    if "admin" in keys:
        User = get_user_model()
        ctx["admin"] = {
            "users_without_employee": list(
                User.objects.filter(is_active=True, employee__isnull=True).values_list("username", flat=True)[:LIST_LIMIT]),
            "former_still_active": list(
                Employee.objects.filter(end_date__lt=today, user__is_active=True).select_related("user")[:LIST_LIMIT]),
        }
    return ctx
