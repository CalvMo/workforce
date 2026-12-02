from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST


from . import dashboard as dashboard_data
from . import services
from .decorators import employee_required
from .forms import DelegationForm
from .models import ApprovalDelegation


def _errors(exc):
    return "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)


@login_required
@employee_required
def dashboard(request):
    return render(request, "dashboard.html", dashboard_data.build(request.employee, request.user))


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
