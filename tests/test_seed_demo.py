from datetime import date, timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from audit.models import AuditEvent
from leave.models import LeaveRequest, LeaveType
from leave.services import available_balance, ledger_balance
from people.models import ApprovalDelegation, Employee
from timesheets.models import Timesheet


class SeedMoreTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.out = StringIO()
        call_command("seed_demo", "--more", stdout=cls.out)

    def test_adds_a_larger_company_across_departments(self):
        self.assertEqual(Employee.objects.count(), 18)
        departments = set(Employee.objects.values_list("department__name", flat=True))
        self.assertEqual(departments, {"Operations", "Engineering", "Finance", "Sales"})
        self.assertTrue(Employee.objects.get(user__username="dev1").manager.user.username == "eng_mgr")

    def test_leave_covers_every_status_and_nothing_was_skipped(self):
        self.assertEqual(
            set(LeaveRequest.objects.values_list("status", flat=True)), {"approved", "pending", "rejected", "cancelled"})
        self.assertNotIn("Skipped", self.out.getvalue())

    def test_balances_stay_consistent(self):
        ann = LeaveType.objects.get(code="ANN")
        for e in Employee.objects.all():
            self.assertGreaterEqual(available_balance(e, ann), 0, e)
            self.assertGreaterEqual(ledger_balance(e, ann), 0, e)

    def test_timesheets_include_each_state_and_some_missing_weeks(self):
        self.assertTrue({"draft", "submitted", "approved", "rejected"} <= set(Timesheet.objects.values_list("status", flat=True)))
        fin2 = Employee.objects.get(user__username="fin2")
        self.assertFalse(Timesheet.objects.filter(employee=fin2, status__in=["submitted", "approved"],
                                                  week_start=date.today() - timedelta(days=date.today().weekday() + 7)).exists())

    def test_goes_through_the_services_so_the_audit_trail_is_filled(self):
        actions = set(AuditEvent.objects.values_list("action", flat=True))
        self.assertTrue({"leave.submitted", "leave.approved", "leave.rejected", "leave.cancelled",
                         "timesheet.submitted", "timesheet.approved", "timesheet.rejected",
                         "delegation.created"} <= actions)
        self.assertEqual(ApprovalDelegation.objects.count(), 1)

    def test_running_it_again_adds_nothing(self):
        before = (Employee.objects.count(), LeaveRequest.objects.count(), AuditEvent.objects.count())
        out = StringIO()
        call_command("seed_demo", "--more", stdout=out)
        self.assertIn("already there", out.getvalue())
        self.assertEqual(before, (Employee.objects.count(), LeaveRequest.objects.count(), AuditEvent.objects.count()))
