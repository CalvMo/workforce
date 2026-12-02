"""Write side of the audit trail.

Call `record` from inside the same transaction as the action it describes, so the two commit or roll
back together: a failed approval leaves no event behind, and an event never exists without its action.
(`QuerySet.update()` and `QuerySet.delete()` bypass the model-level append-only guard, so don't use them
on AuditEvent.)
"""

from datetime import date, datetime
from decimal import Decimal

from people.permissions import BASIS_DELEGATE

from .models import AuditEvent

Action = AuditEvent.Action


def _name(employee) -> str:
    return str(employee) if employee else ""


def _jsonable(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def record(action, *, actor, subject=None, target=None, summary, basis="", on_behalf_of=None, **details):
    """Append an audit event. `details` (dates and decimals are converted) is stored as JSON."""
    return AuditEvent.objects.create(
        action=action,
        actor=actor, actor_name=_name(actor),
        subject=subject, subject_name=_name(subject),
        on_behalf_of=on_behalf_of, on_behalf_of_name=_name(on_behalf_of),
        basis=basis or "",
        target_type=target._meta.verbose_name if target is not None else "",
        target_id=target.pk if target is not None else None,
        summary=summary[:255],
        details=_jsonable({k: v for k, v in details.items() if v not in (None, "")}),
    )


def record_decision(action, *, actor, subject, target, basis, summary, comment="", **details):
    """Record an approval-style decision. For a delegate, also note which manager they stood in for."""
    on_behalf_of = subject.manager if basis == BASIS_DELEGATE else None
    return record(
        action, actor=actor, subject=subject, target=target, summary=summary,
        basis=basis, on_behalf_of=on_behalf_of, comment=comment, **details,
    )
