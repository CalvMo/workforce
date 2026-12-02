from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

import audit.services as audit

from .models import ApprovalDelegation, Employee


@transaction.atomic
def create_delegation(delegator: Employee, delegate: Employee, start_date, end_date) -> ApprovalDelegation:
    """Hand `delegator`'s approvals to `delegate` for [start_date, end_date]."""
    if not delegator.is_manager:
        raise PermissionDenied("Only managers with direct reports can delegate approvals.")
    if delegate.pk == delegator.pk:
        raise ValidationError("You cannot delegate approvals to yourself.")
    if end_date < start_date:
        raise ValidationError("The end date cannot be before the start date.")
    if end_date < timezone.localdate():
        raise ValidationError("The delegation must end today or later.")
    if delegate.end_date and delegate.end_date < end_date:
        raise ValidationError(f"{delegate} leaves the company before this delegation ends.")

    overlap = ApprovalDelegation.objects.filter(
        delegator=delegator, delegate=delegate, revoked_at__isnull=True,
        start_date__lte=end_date, end_date__gte=start_date,
    ).exists()
    if overlap:
        raise ValidationError(f"You already delegate to {delegate} during part of this period.")

    delegation = ApprovalDelegation.objects.create(
        delegator=delegator, delegate=delegate, start_date=start_date, end_date=end_date
    )
    audit.record(
        audit.Action.DELEGATION_CREATED, actor=delegator, subject=delegator, target=delegation,
        summary=f"{delegator} delegated approvals to {delegate}, {start_date} to {end_date}",
        delegate=str(delegate), delegate_id=delegate.pk, start_date=start_date, end_date=end_date,
    )
    return delegation


@transaction.atomic
def revoke_delegation(delegation: ApprovalDelegation, by: Employee, user=None) -> ApprovalDelegation:
    """End a delegation early. The delegator (or an admin who can change delegations) may do this."""
    delegation = ApprovalDelegation.objects.select_for_update().get(pk=delegation.pk)
    if by.pk != delegation.delegator_id and not (user and user.has_perm("people.change_approvaldelegation")):
        raise PermissionDenied("Only the person who delegated can revoke this delegation.")
    if delegation.is_revoked:
        raise ValidationError("This delegation has already been revoked.")
    if delegation.end_date < timezone.localdate():
        raise ValidationError("This delegation has already ended.")
    delegation.revoked_at = timezone.now()
    delegation.save(update_fields=["revoked_at"])
    audit.record(
        audit.Action.DELEGATION_REVOKED, actor=by, subject=delegation.delegator, target=delegation,
        summary=f"{by} revoked the delegation from {delegation.delegator} to {delegation.delegate}",
        delegate=str(delegation.delegate), delegate_id=delegation.delegate_id,
        start_date=delegation.start_date, end_date=delegation.end_date,
    )
    return delegation
