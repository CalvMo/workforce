from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.feed import feed_for, tone
from leave.models import LeaveRequest
from leave.services import balance_summary
from timesheets.models import Timesheet
from timesheets.services import expected_hours, get_or_create_week

from . import services
from .decorators import employee_required
from .forms import DelegationForm
from .models import ApprovalDelegation
from .permissions import reports_q


def _errors(exc):
    return "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)


@login_required
@employee_required
def dashboard(request):
    emp = request.employee
    today = timezone.localdate()
    ts = get_or_create_week(emp, today)
    scope = reports_q(emp, today)
    pending_leave = LeaveRequest.objects.filter(scope, status="pending").exclude(employee=emp).count()
    pending_ts = Timesheet.objects.filter(scope, status="submitted").exclude(employee=emp).count()
    upcoming = emp.leave_requests.filter(end_date__gte=today, status__in=["pending", "approved"]).select_related("leave_type")[:5]
    delegations = ApprovalDelegation.objects.active_on(today).select_related("delegator__user", "delegate__user")
    return render(request, "dashboard.html", {
        "balances": balance_summary(emp),
        "ts": ts,
        "expected": expected_hours(ts),
        "pending_leave": pending_leave,
        "pending_ts": pending_ts,
        "upcoming": upcoming,
        "recent": [(e, tone(e.action)) for e in feed_for(emp, request.user)[:5]],
        "covering": delegations.filter(delegate=emp),
        "delegated_away": delegations.filter(delegator=emp),
    })


@login_required
@employee_required
def delegations(request):
    emp = request.employee
    form = None
    if emp.is_manager:
        form = DelegationForm(request.POST or None, delegator=emp)
        if request.method == "POST" and form.is_valid():
            try:
                d = services.create_delegation(
                    emp, form.cleaned_data["delegate"], form.cleaned_data["start_date"], form.cleaned_data["end_date"]
                )
            except (ValidationError, PermissionDenied) as exc:
                form.add_error(None, _errors(exc))
            else:
                messages.success(request, f"{d.delegate} can approve for your team from {d.start_date} to {d.end_date}.")
                return redirect("people:delegations")

    today = timezone.localdate()
    given = emp.delegations_given.select_related("delegate__user")
    received = emp.delegations_received.select_related("delegator__user")
    return render(request, "people/delegations.html", {
        "form": form,
        "given": [(d, d.status_on(today)) for d in given],
        "received": [(d, d.status_on(today)) for d in received],
    })


@login_required
@employee_required
@require_POST
def revoke_delegation(request, pk):
    delegation = get_object_or_404(ApprovalDelegation, pk=pk)
    try:
        services.revoke_delegation(delegation, request.employee, user=request.user)
        messages.success(request, "Delegation revoked.")
    except (ValidationError, PermissionDenied) as exc:
        messages.error(request, _errors(exc))
    return redirect("people:delegations")
