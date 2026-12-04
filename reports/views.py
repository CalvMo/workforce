from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone

from people.decorators import employee_required
from people.models import Department
from people.roles import has_hr_access

from . import exports, services as svc


def build(request):
    """Check access and work out the report for the request, shared by the page and the exports."""
    emp, user, today = request.employee, request.user, timezone.localdate()
    if not svc.can_view(emp, user, today):
        raise PermissionDenied("Reports are for managers, approval delegates and HR.")
    start, end = svc.parse_period(request.GET, today)
    people = svc.people_in_scope(emp, user, start, end, today)

    department = request.GET.get("department", "")
    departments = Department.objects.filter(employees__in=people).distinct().order_by("name")
    if department.isdigit() and departments.filter(pk=department).exists():
        people = people.filter(department_id=department)
    else:
        department = ""

    people = list(people)
    return {
        "start": start, "end": end, "today": today, "department": department, "departments": departments,
        "util": svc.utilisation(people, start, end),
        "leave": svc.leave_vs_entitlement(people, start, end),
        "hr": has_hr_access(user), "people_count": len(people),
    }


@login_required
@employee_required
def overview(request):
    ctx = build(request)
    ctx["exports"] = [("csv", "CSV"), ("xlsx", "Excel"), ("pdf", "PDF")]
    ctx["export_query"] = urlencode({k: v for k, v in request.GET.items() if k in ("start", "end", "department")})
    return render(request, "reports/overview.html", ctx)


@login_required
@employee_required
def export(request, fmt):
    if fmt not in exports.FORMATS:
        raise Http404
    ctx = build(request)
    title = f"Workforce report, {ctx['start']:%d %b %Y} to {ctx['end']:%d %b %Y}"
    return exports.respond(fmt, exports.tables(ctx["util"], ctx["leave"]), title,
                           f"workforce-report-{ctx['start']}-to-{ctx['end']}")
