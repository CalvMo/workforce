from rest_framework.permissions import BasePermission

from people.models import Employee


class IsEmployee(BasePermission):
    """The signed-in user must have an employee record, which is attached as request.employee."""

    message = "Your account has no employee record."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        try:
            request.employee = user.employee
        except Employee.DoesNotExist:
            return False
        if not request.employee.is_employed():
            self.message = "Your employment has ended, so API access is closed."
            return False
        return True
