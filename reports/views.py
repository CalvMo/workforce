from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils import timezone

from people.decorators import employee_required
from people.models import Department
from people.roles import has_hr_access

from . import services as svc


@login_required
@employee_required
def overview(request):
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
    return render(request, "reports/overview.html", {
        "start": start, "end": end, "today": today, "department": department, "departments": departments,
        "util": svc.utilisation(people, start, end),
        "leave": svc.leave_vs_entitlement(people, start, end),
        "hr": has_hr_access(user), "people_count": len(people),
    })
