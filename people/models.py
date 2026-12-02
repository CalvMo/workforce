from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Department(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Employee(models.Model):
    """Employment details linked one-to-one with a Django user account."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="employee"
    )
    employee_number = models.CharField(max_length=20, unique=True)
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, null=True, blank=True, related_name="employees"
    )
    manager = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="direct_reports"
    )
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    standard_hours_per_day = models.DecimalField(max_digits=4, decimal_places=2, default=8)

    class Meta:
        ordering = ["user__last_name", "user__first_name"]

    def __str__(self):
        return self.user.get_full_name() or self.user.username

    @property
    def is_manager(self):
        return self.direct_reports.exists()

    def clean(self):
        """A reporting line must be a tree: nobody manages themselves or anyone above them."""
        seen, boss = {self.pk}, self.manager
        while boss is not None:
            if boss.pk in seen:
                raise ValidationError({"manager": "This would create a loop in the reporting line."})
            seen.add(boss.pk)
            boss = boss.manager

    def is_employed(self, on=None) -> bool:
        """False once the employee's last day has passed; they then lose access to the app."""
        return self.end_date is None or self.end_date >= (on or timezone.localdate())

    def manages(self, other: "Employee") -> bool:
        return other.manager_id == self.pk


class ApprovalDelegationQuerySet(models.QuerySet):
    def active_on(self, day=None):
        """Delegations that are in force on `day` (default today): not revoked and within the window."""
        day = day or timezone.localdate()
        return self.filter(revoked_at__isnull=True, start_date__lte=day, end_date__gte=day)


class ApprovalDelegation(models.Model):
    """
    A manager hands their approval authority to a colleague for a date range (for example while on leave).

    The delegate may decide on the delegator's direct reports. It is not transitive (a delegate cannot
    re-delegate), and the usual rule that nobody decides on their own items still applies to the delegate.
    """

    delegator = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="delegations_given")
    delegate = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="delegations_received")
    start_date = models.DateField()
    end_date = models.DateField(help_text="Inclusive.")
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = ApprovalDelegationQuerySet.as_manager()

    class Meta:
        ordering = ["-start_date", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F("start_date")), name="delegation_end_after_start"
            ),
            models.CheckConstraint(
                condition=~models.Q(delegator=models.F("delegate")), name="delegation_not_to_self"
            ),
        ]

    def __str__(self):
        return f"{self.delegator} → {self.delegate} ({self.start_date} to {self.end_date})"

    @property
    def is_revoked(self):
        return self.revoked_at is not None

    def status_on(self, day=None) -> str:
        day = day or timezone.localdate()
        if self.is_revoked:
            return "revoked"
        if day < self.start_date:
            return "upcoming"
        if day > self.end_date:
            return "ended"
        return "active"
