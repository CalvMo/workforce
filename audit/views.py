from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render

from people.models import Employee

from .models import AuditEvent


@login_required
@permission_required("audit.view_auditevent", raise_exception=True)
def log(request):
    employee = getattr(request.user, "employee", None)
    if employee is not None and not employee.is_employed():
        raise PermissionDenied("Your employment has ended.")
    events = AuditEvent.objects.all()

    action = request.GET.get("action", "")
    if action in AuditEvent.Action.values:
        events = events.filter(action=action)
    else:
        action = ""

    employee = request.GET.get("employee", "")
    if employee.isdigit():
        # Events where the person acted, was acted on, or was stood in for.
        events = events.filter(
            Q(subject_id=employee) | Q(actor_id=employee) | Q(on_behalf_of_id=employee)
        )
    else:
        employee = ""

    page = Paginator(events.select_related("actor__user", "subject__user", "on_behalf_of__user"), 50)
    return render(request, "audit/log.html", {
        "page": page.get_page(request.GET.get("page")),
        "actions": AuditEvent.Action.choices,
        "employees": Employee.objects.select_related("user"),
        "action": action,
        "employee": employee,
    })
