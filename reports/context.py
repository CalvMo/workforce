from people.models import Employee

from .services import can_view


def reports_access(request):
    """Lets the navigation show the Reports link only to people who can open it."""
    user = request.user
    if not user.is_authenticated:
        return {}
    try:
        return {"can_view_reports": can_view(user.employee, user)}
    except Employee.DoesNotExist:
        return {"can_view_reports": False}
