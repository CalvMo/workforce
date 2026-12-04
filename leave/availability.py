"""Availability: who is away when, as far as the viewer is allowed to know.

The same rules as the rest of the app decide what a viewer sees:

* Who appears: HR (the approve-any permission) sees every current employee. Everyone else sees themselves,
  the people who report to them (directly or through an active delegation) and their peers.
* What is revealed: the *type* of leave (sick leave especially) is shown only to the employee, the people
  who approve for them and HR. Everyone else just sees that the person is away.
* Reasons and attachments never appear here.
"""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Q
from django.utils import timezone

from people.models import Employee
from people.permissions import reports_q
from people.utils import holiday_name

from .models import LeaveRequest
from .services import APPROVE_PERM

SHOWN_STATUSES = [LeaveRequest.Status.PENDING, LeaveRequest.Status.APPROVED]
MAX_DAYS = 100  # widest window the API will return

# What a calendar cell can be. "taken" is approved leave on a day that has already passed.
STATUS_CHOICES = [("", "All statuses"), ("approved", "Approved"), ("taken", "Taken"), ("pending", "Pending")]


@dataclass(frozen=True)
class Entry:
    request_id: int
    employee: Employee
    leave_type: str | None  # None when the viewer may not see it
    status: str  # pending or approved
    start_date: date
    end_date: date
    days: object
    start_half_day: bool
    end_half_day: bool
    detailed: bool

    def cell_status(self, day: date, today: date) -> str:
        if self.status == LeaveRequest.Status.PENDING:
            return "pending"
        return "taken" if day < today else "approved"


def is_hr(user) -> bool:
    return user.has_perm(APPROVE_PERM)


def scope_choices(user):
    if is_hr(user):
        return [("", "Everyone"), ("team", "My team"), ("me", "Only me")]
    return [("", "My team"), ("me", "Only me")]


def team_q(emp: Employee, on) -> Q:
    """Me, my manager, the people who report to me (including by delegation) and my peers."""
    q = Q(pk=emp.pk) | reports_q(emp, on, prefix="")
    if emp.manager_id:
        q |= Q(manager_id=emp.manager_id) | Q(pk=emp.manager_id)
    return q


def visible_employees(emp: Employee, user, start: date, end: date, on=None):
    """Employees the viewer may see, who were employed at some point in [start, end]."""
    on = on or timezone.localdate()
    qs = Employee.objects.select_related("user", "department").filter(start_date__lte=end).filter(
        Q(end_date__isnull=True) | Q(end_date__gte=start))
    if not is_hr(user):
        qs = qs.filter(team_q(emp, on))
    return qs


def detail_ids(emp: Employee, user, on=None):
    """Employees whose leave type the viewer may see, or None meaning everyone's."""
    if is_hr(user):
        return None
    on = on or timezone.localdate()
    ids = set(Employee.objects.filter(reports_q(emp, on, prefix="")).values_list("pk", flat=True))
    ids.add(emp.pk)
    return ids


def clean_filters(emp, user, start, end, params):
    """Validate raw query parameters against what the viewer may see. Anything else is dropped."""
    on = timezone.localdate()
    base = visible_employees(emp, user, start, end, on)
    scope = params.get("scope", "")
    scope = scope if scope in dict(scope_choices(user)) else ""
    status = params.get("status", "")
    status = status if status in dict(STATUS_CHOICES) else ""
    department = params.get("department", "")
    department = department if department.isdigit() and base.filter(department_id=department).exists() else ""
    person = params.get("employee", "")
    person = person if person.isdigit() and base.filter(pk=person).exists() else ""
    return {"scope": scope, "status": status, "department": department, "employee": person,
            "away_only": params.get("away_only") in ("1", "on", "true")}


def people_in_scope(emp, user, start, end, f, on=None):
    on = on or timezone.localdate()
    qs = visible_employees(emp, user, start, end, on)
    if f["scope"] == "me":
        qs = qs.filter(pk=emp.pk)
    elif f["scope"] == "team" or (f["scope"] == "" and not is_hr(user)):
        qs = qs.filter(team_q(emp, on))
    if f["department"]:
        qs = qs.filter(department_id=f["department"])
    if f["employee"]:
        qs = qs.filter(pk=f["employee"])
    return qs


def entries_for(emp, user, start: date, end: date, f, on=None) -> tuple[list, list]:
    """(people in scope, leave entries overlapping [start, end] for them), masked for this viewer."""
    on = on or timezone.localdate()
    people = list(people_in_scope(emp, user, start, end, f, on))
    allowed = detail_ids(emp, user, on)
    requests = (LeaveRequest.objects.filter(
        employee__in=[p.pk for p in people], status__in=SHOWN_STATUSES, start_date__lte=end, end_date__gte=start,
    ).select_related("employee__user", "leave_type").order_by("start_date", "employee__user__last_name"))
    out = []
    for r in requests:
        entry = Entry(
            request_id=r.pk, employee=r.employee, status=r.status,
            leave_type=r.leave_type.name if allowed is None or r.employee_id in allowed else None,
            start_date=r.start_date, end_date=r.end_date, days=r.days,
            start_half_day=r.start_half_day, end_half_day=r.end_half_day,
            detailed=allowed is None or r.employee_id in allowed,
        )
        if f["status"] and not _matches(entry, f["status"], start, end, on):
            continue
        out.append(entry)
    return people, out


def _matches(entry: Entry, wanted: str, start: date, end: date, today: date) -> bool:
    d = max(start, entry.start_date)
    last = min(end, entry.end_date)
    while d <= last:
        if entry.cell_status(d, today) == wanted:
            return True
        d += timedelta(days=1)
    return False


# ---------------------------------------------------------------- periods and grid

def period(view: str, anchor: date) -> tuple[date, date]:
    if view == "week":
        start = anchor - timedelta(days=anchor.weekday())
        return start, start + timedelta(days=6)
    return anchor.replace(day=1), anchor.replace(day=calendar.monthrange(anchor.year, anchor.month)[1])


def neighbours(start: date, end: date):
    """Anchor dates for the previous and next period."""
    return start - timedelta(days=1), end + timedelta(days=1)


def build_grid(people, entries, start: date, end: date, today: date, *, away_only=False, status=""):
    days = []
    d = start
    while d <= end:
        days.append({
            "date": d, "weekend": d.weekday() >= 5, "holiday": holiday_name(d), "today": d == today,
        })
        d += timedelta(days=1)

    by_person = {}
    for e in entries:
        by_person.setdefault(e.employee.pk, []).append(e)

    away_per_day = [0] * len(days)
    rows = []
    for person in people:
        cells = [{"day": day, "status": None, "entry": None, "half": False} for day in days]
        for e in by_person.get(person.pk, []):
            for i, day in enumerate(days):
                dt = day["date"]
                if e.start_date <= dt <= e.end_date:
                    cell_status = e.cell_status(dt, today)
                    if status and cell_status != status:
                        continue
                    half = (dt == e.start_date and e.start_half_day) or (dt == e.end_date and e.end_half_day)
                    cells[i].update(status=cell_status, entry=e, half=half)
                    if not day["weekend"] and not day["holiday"]:
                        away_per_day[i] += 1
        away_days = sum(1 for c in cells if c["status"])
        if away_only and not away_days:
            continue
        rows.append({"employee": person, "cells": cells, "away_days": away_days})
    return {"days": days, "rows": rows, "away_per_day": away_per_day}
