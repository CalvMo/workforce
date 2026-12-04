"""Larger demo company for `seed_demo --more`.

Everything goes through the same services the app uses, so ledgers, balances and the audit trail come out
consistent (a leave request is submitted and then approved by its manager, not inserted as a finished row).
Dates are relative to today, so the calendar always has past, current and upcoming leave.
"""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from leave import services as leave_services
from leave.models import LeaveType
from people import services as people_services
from people.models import Department, Employee
from people.utils import add_months, is_working_day, week_start_for
from timesheets import services as ts_services
from timesheets.models import Project

DEMO_PASSWORD = "demo12345"
MARKER = "E010"  # present once the extra data has been created

# username, first name, last name, number, department, manager username, months employed
PEOPLE = [
    ("eng_mgr", "Lerato", "Sithole", "E010", "Engineering", "admin", 11),
    ("dev1", "Kagiso", "Molefe", "E011", "Engineering", "eng_mgr", 11),
    ("dev2", "Ayesha", "Patel", "E012", "Engineering", "eng_mgr", 10),
    ("dev3", "Thabo", "Nkosi", "E013", "Engineering", "eng_mgr", 9),
    ("dev4", "Megan", "Jacobs", "E014", "Engineering", "eng_mgr", 5),
    ("fin_mgr", "Johan", "Pretorius", "E020", "Finance", "admin", 11),
    ("fin1", "Naledi", "Dube", "E021", "Finance", "fin_mgr", 10),
    ("fin2", "Riaan", "Visser", "E022", "Finance", "fin_mgr", 11),
    ("sales_mgr", "Zanele", "Ndlovu", "E030", "Sales", "admin", 11),
    ("sales1", "Pule", "Mahlangu", "E031", "Sales", "sales_mgr", 8),
    ("sales2", "Chantelle", "Adams", "E032", "Sales", "sales_mgr", 10),
    ("sales3", "Bongani", "Zulu", "E033", "Sales", "sales_mgr", 6),
]

# username, leave code, start offset (days from today), working days, outcome, options
LEAVE = [
    ("dev1", "ANN", -40, 5, "approved", {}),
    ("dev1", "ANN", 21, 5, "approved", {}),
    ("dev2", "ANN", -3, 4, "approved", {}),
    ("dev2", "SICK", -20, 2, "approved", {}),
    ("dev3", "ANN", 3, 5, "pending", {}),
    ("dev3", "FRL", -10, 1, "approved", {}),
    ("dev4", "STUDY", 10, 2, "pending", {}),
    ("dev4", "ANN", 30, 5, "rejected", {"comment": "Release freeze that week"}),
    ("eng_mgr", "ANN", 14, 5, "approved", {}),
    ("fin1", "ANN", 1, 3, "approved", {}),
    ("fin1", "ANN", 25, 2, "pending", {"start_half_day": True}),
    ("fin2", "SICK", 0, 1, "approved", {}),
    ("fin2", "ANN", -60, 8, "approved", {}),
    ("fin_mgr", "ANN", 40, 5, "pending", {}),
    ("sales1", "ANN", 7, 5, "approved", {}),
    ("sales1", "UNPAID", 50, 3, "pending", {}),
    ("sales2", "ANN", 2, 2, "cancelled", {}),
    ("sales2", "ANN", -30, 3, "approved", {}),
    ("sales3", "STUDY", -14, 2, "approved", {}),
    ("sales3", "ANN", 18, 4, "pending", {}),
    ("sales_mgr", "ANN", 9, 4, "approved", {}),
    ("staff1", "ANN", 20, 3, "pending", {}),
    ("staff2", "ANN", 12, 1, "approved", {"end_half_day": True}),
    ("manager", "ANN", 30, 4, "pending", {}),
]

# Timesheet history by weeks back (0 = this week). Anyone not listed for a week has no sheet that week.
SKIP_LAST_WEEK = {"fin2", "sales3"}  # nothing submitted: shows up as "no timesheet for last week"
REJECT_LAST_WEEK = {"dev3": "Hours were booked to the wrong project"}


def backfill(start: date) -> None:
    """Accruals and cycle grants from `start` to today, month by month (idempotent)."""
    today = timezone.localdate()
    d = start
    while d <= today:
        leave_services.run_cycle_rollover(d)
        nxt = add_months(d, 1)
        month_end = nxt - timedelta(days=1)
        if month_end < today:
            leave_services.run_monthly_accrual(month_end)
        d = nxt


def next_working_day(d: date) -> date:
    while not is_working_day(d):
        d += timedelta(days=1)
    return d


def end_after(start: date, working_days: int) -> date:
    end, counted = start, 1
    while counted < working_days:
        end += timedelta(days=1)
        if is_working_day(end):
            counted += 1
    return end


def seed_more(out, style) -> dict:
    User = get_user_model()
    today = timezone.localdate()
    if Employee.objects.filter(employee_number=MARKER).exists():
        out.write(style.WARNING("Extra demo data is already there, nothing added."))
        return {}

    depts = {name: Department.objects.get_or_create(name=name)[0] for name in ("Operations", "Engineering", "Finance", "Sales")}
    emp = {e.user.username: e for e in Employee.objects.select_related("user")}

    first_start = add_months(today.replace(day=1), -max(p[6] for p in PEOPLE))
    for username, first, last, number, dept, manager, months in PEOPLE:
        user, created = User.objects.get_or_create(username=username, defaults={
            "first_name": first, "last_name": last, "email": f"{username}@example.com"})
        if created:
            user.set_password(DEMO_PASSWORD)
            user.save()
        emp[username], _ = Employee.objects.get_or_create(user=user, defaults={
            "employee_number": number, "department": depts[dept], "manager": emp[manager],
            "start_date": add_months(today.replace(day=1), -months)})
    backfill(first_start)

    stats = {"people": len(PEOPLE), "leave": 0, "skipped": 0, "timesheets": 0}
    types = {lt.code: lt for lt in LeaveType.objects.all()}

    for username, code, offset, n, outcome, opts in LEAVE:
        person = emp[username]
        approver = person.manager
        start = next_working_day(today + timedelta(days=offset))
        end = end_after(start, n)
        try:
            req = leave_services.submit_request(
                person, leave_type=types[code], start_date=start, end_date=end,
                start_half_day=opts.get("start_half_day", False), end_half_day=opts.get("end_half_day", False),
                reason="Demo data")
            if outcome in ("approved", "cancelled"):
                leave_services.approve_request(req, approver, "Approved", user=approver.user)
            if outcome == "rejected":
                leave_services.reject_request(req, approver, opts["comment"], user=approver.user)
            if outcome == "cancelled":
                leave_services.cancel_request(req, person, user=person.user)
            stats["leave"] += 1
        except (ValidationError, PermissionDenied) as exc:
            stats["skipped"] += 1
            out.write(style.WARNING(f"Skipped {username} {code} {start}: {'; '.join(getattr(exc, 'messages', [str(exc)]))}"))

    projects = list(Project.objects.filter(active=True).order_by("code"))
    for i, (username, person) in enumerate((u, e) for u, e in emp.items() if e.employee_number >= MARKER):
        for weeks_back in (3, 2, 1, 0):
            if weeks_back == 1 and username in SKIP_LAST_WEEK:
                continue
            monday = week_start_for(today) - timedelta(weeks=weeks_back)
            ts = ts_services.get_or_create_week(person, monday)
            days = [monday + timedelta(days=k) for k in range(5) if is_working_day(monday + timedelta(days=k))]
            if weeks_back == 0:
                days = [d for d in days if d <= today][:2]  # this week: a draft in progress
            for k, d in enumerate(days):
                ts_services.save_entry(ts, project=projects[(i + k) % len(projects)], entry_date=d, hours=Decimal("8"))
            if not days or weeks_back == 0:
                continue
            ts_services.submit_timesheet(ts, person)
            manager = person.manager
            if weeks_back == 1 and username in REJECT_LAST_WEEK:
                ts_services.decide_timesheet(ts, manager, False, REJECT_LAST_WEEK[username], user=manager.user)
            elif weeks_back >= 2 or i % 2 == 0:
                ts_services.decide_timesheet(ts, manager, True, "", user=manager.user)  # others stay submitted
            stats["timesheets"] += 1

    # A manager covered by a report for the next week, so the delegate role and dashboard have something to show.
    try:
        people_services.create_delegation(emp["eng_mgr"], emp["dev1"], today, today + timedelta(days=6))
        stats["delegations"] = 1
    except (ValidationError, PermissionDenied):
        pass
    return stats
