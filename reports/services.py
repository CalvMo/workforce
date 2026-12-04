"""Utilisation and leave reports.

Who sees what follows the same line as approvals: HR (the approve-any permissions) sees every employee,
managers and approval delegates see the people who report to them (directly or by delegation), and
everyone else sees no reports at all.

Definitions, so the numbers are easy to defend:

* Logged hours are hours on *approved* timesheets with an entry date inside the period.
* Capacity is the person's standard daily hours times the working days (no weekends or public holidays)
  they were employed in the period, less approved leave days.
* Utilisation is logged hours divided by capacity. Billable share is billable-project hours divided by logged hours.
* Leave "earned" is accruals and cycle grants in the period, "taken" is leave taken net of cancellations, and
  the balance is the ledger total at the end of the period. Only leave types that track a balance are included.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q, Sum
from django.utils import timezone

from leave.models import LeaveLedgerEntry, LeaveRequest, LeaveType
from people.models import Employee
from people.permissions import reports_q
from people.roles import can_approve_anything, has_hr_access
from people.utils import is_working_day, working_days_between
from timesheets.models import Timesheet, TimesheetEntry

MAX_SPAN_DAYS = 366
ZERO = Decimal("0")
Kind = LeaveLedgerEntry.Kind


def can_view(emp: Employee, user, on=None) -> bool:
    return can_approve_anything(emp, user, on)


def default_period(today: date) -> tuple[date, date]:
    return date(today.year, 1, 1), today


def parse_period(params, today: date) -> tuple[date, date]:
    """Read `start` and `end`; anything unusable falls back to the default, and a span is capped at a year."""
    start, end = default_period(today)

    def read(key, fallback):
        try:
            return date.fromisoformat(params.get(key, ""))
        except ValueError:
            return fallback

    start, end = read("start", start), read("end", end)
    if end < start:
        start, end = end, start
    return start, min(end, start + timedelta(days=MAX_SPAN_DAYS - 1))


def people_in_scope(emp: Employee, user, start: date, end: date, on=None):
    on = on or timezone.localdate()
    qs = Employee.objects.select_related("user", "department").filter(start_date__lte=end).filter(
        Q(end_date__isnull=True) | Q(end_date__gte=start))
    if not has_hr_access(user):
        qs = qs.filter(reports_q(emp, on, prefix="")).exclude(pk=emp.pk)
    return qs


def pct(part, whole):
    return (Decimal(part) / Decimal(whole) * 100).quantize(Decimal("0.1")) if whole else None


def _leave_days(people, start, end):
    """Approved leave days per employee that fall inside the period."""
    days = defaultdict(lambda: ZERO)
    reqs = LeaveRequest.objects.filter(
        employee__in=people, status=LeaveRequest.Status.APPROVED, start_date__lte=end, end_date__gte=start)
    for r in reqs:
        inside = r.start_date >= start and r.end_date <= end
        days[r.employee_id] += r.days if inside else working_days_between(max(r.start_date, start), min(r.end_date, end))
    return days


def utilisation(people, start, end):
    """Hours, capacity and leave per employee, then rolled up by department and project."""
    people = list(people)
    ids = [p.pk for p in people]
    workdays, d = [], start
    while d <= end:
        if is_working_day(d):
            workdays.append(d)
        d += timedelta(days=1)
    leave = _leave_days(ids, start, end)

    rows = (TimesheetEntry.objects
            .filter(timesheet__employee_id__in=ids, timesheet__status=Timesheet.Status.APPROVED,
                    date__range=(start, end))
            .values("timesheet__employee_id", "project_id", "project__code", "project__name", "project__billable")
            .annotate(h=Sum("hours")))
    hours, billable = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO)
    projects = {}
    for r in rows:
        emp_id, h = r["timesheet__employee_id"], r["h"]
        hours[emp_id] += h
        if r["project__billable"]:
            billable[emp_id] += h
        p = projects.setdefault(r["project_id"], {
            "code": r["project__code"], "name": r["project__name"], "billable": r["project__billable"],
            "hours": ZERO, "people": set()})
        p["hours"] += h
        p["people"].add(emp_id)

    depts = {}
    for p in people:
        lo, hi = max(start, p.start_date), min(end, p.end_date or end)
        daily = p.standard_hours_per_day
        capacity = daily * sum(1 for w in workdays if lo <= w <= hi) - daily * leave[p.pk]
        name = p.department.name if p.department_id else "No department"
        dep = depts.setdefault(name, {"name": name, "people": 0, "capacity": ZERO, "hours": ZERO,
                                      "billable": ZERO, "leave": ZERO})
        dep["people"] += 1
        dep["capacity"] += max(capacity, ZERO)
        dep["hours"] += hours[p.pk]
        dep["billable"] += billable[p.pk]
        dep["leave"] += leave[p.pk]

    dept_rows = sorted(depts.values(), key=lambda x: x["name"])
    total = {k: sum((x[k] for x in dept_rows), ZERO) for k in ("people", "capacity", "hours", "billable", "leave")}
    for row in dept_rows + [total]:
        row["utilisation"], row["billable_pct"] = pct(row["hours"], row["capacity"]), pct(row["billable"], row["hours"])

    project_rows = sorted(projects.values(), key=lambda x: -x["hours"])
    for p in project_rows:
        p["share"], p["people"] = pct(p["hours"], total["hours"]), len(p["people"])
    return {"departments": dept_rows, "projects": project_rows, "total": total}


def leave_vs_entitlement(people, start, end):
    """Earned, taken and remaining leave per person and leave type, plus totals per type."""
    people = {p.pk: p for p in people}
    types = {t.pk: t for t in LeaveType.objects.exclude(accrual=LeaveType.Accrual.NONE)}
    in_period = (LeaveLedgerEntry.objects.filter(employee_id__in=people, leave_type_id__in=types,
                                                 effective_date__range=(start, end))
                 .values("employee_id", "leave_type_id", "kind").annotate(d=Sum("days")))
    balances = (LeaveLedgerEntry.objects.filter(employee_id__in=people, leave_type_id__in=types, effective_date__lte=end)
                .values("employee_id", "leave_type_id").annotate(d=Sum("days")))

    cells = defaultdict(lambda: {"earned": ZERO, "taken": ZERO, "balance": ZERO})
    for r in in_period:
        c = cells[(r["employee_id"], r["leave_type_id"])]
        if r["kind"] in (Kind.ACCRUAL, Kind.GRANT):
            c["earned"] += r["d"]
        elif r["kind"] in (Kind.TAKEN, Kind.REVERSAL):
            c["taken"] -= r["d"]
    for r in balances:
        cells[(r["employee_id"], r["leave_type_id"])]["balance"] = r["d"]

    rows, by_type = [], {}
    for (emp_id, type_id), c in cells.items():
        t = types[type_id]
        rows.append({"employee": people[emp_id], "type": t, **c, "used": pct(c["taken"], c["earned"])})
        agg = by_type.setdefault(type_id, {"type": t, "earned": ZERO, "taken": ZERO, "balance": ZERO})
        for k in ("earned", "taken", "balance"):
            agg[k] += c[k]
    for agg in by_type.values():
        agg["used"] = pct(agg["taken"], agg["earned"])
    rows.sort(key=lambda r: (str(r["employee"]), r["type"].name))
    return {"rows": rows, "types": sorted(by_type.values(), key=lambda a: a["type"].name)}
