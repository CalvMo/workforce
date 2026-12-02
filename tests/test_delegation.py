from datetime import date, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from leave import services as leave_services
from leave.models import LeaveLedgerEntry, LeaveRequest
from people import services
from people.models import ApprovalDelegation
from people.permissions import approvable_by, can_approve
from timesheets import services as ts_services
from timesheets.models import Project, Timesheet, TimesheetEntry

from .factories import annual_leave, employee


def today():
    return timezone.localdate()


def days(n):
    return today() + timedelta(days=n)


class DelegationBase(TestCase):
    def setUp(self):
        self.boss = employee("boss")
        self.mgr = employee("mgr", manager=self.boss)
        self.emp = employee("emp", manager=self.mgr)
        self.cover = employee("cover", manager=self.boss)  # the colleague standing in
        self.stranger = employee("stranger")
        self.ann = annual_leave()
        LeaveLedgerEntry.objects.create(employee=self.emp, leave_type=self.ann, kind="adjust",
                                        days=10, effective_date=date(2025, 1, 1))

    def delegate(self, start=None, end=None, **kw):
        return ApprovalDelegation.objects.create(
            delegator=kw.get("delegator", self.mgr), delegate=kw.get("delegate", self.cover),
            start_date=start or days(-1), end_date=end or days(5),
        )

    def leave_request(self):
        return leave_services.submit_request(
            self.emp, leave_type=self.ann, start_date=date(2026, 11, 9), end_date=date(2026, 11, 9)
        )


class DelegatedPermissionTests(DelegationBase):
    def test_delegate_can_approve_reports_during_window(self):
        self.delegate()
        req = leave_services.approve_request(self.leave_request(), self.cover)
        self.assertEqual(req.status, LeaveRequest.Status.APPROVED)
        self.assertEqual(req.decided_by, self.cover)

    def test_delegate_can_reject(self):
        self.delegate()
        req = leave_services.reject_request(self.leave_request(), self.cover, "Not this week")
        self.assertEqual(req.status, LeaveRequest.Status.REJECTED)

    def test_no_authority_without_delegation(self):
        with self.assertRaises(PermissionDenied):
            leave_services.approve_request(self.leave_request(), self.cover)

    def test_no_authority_before_start_after_end_or_once_revoked(self):
        req = self.leave_request()
        future = self.delegate(start=days(3), end=days(6))
        with self.assertRaises(PermissionDenied):
            leave_services.approve_request(req, self.cover)  # not started yet
        future.delete()

        self.delegate(start=days(-6), end=days(-2))
        with self.assertRaises(PermissionDenied):
            leave_services.approve_request(req, self.cover)  # already ended

        current = self.delegate()
        services.revoke_delegation(current, self.mgr)
        with self.assertRaises(PermissionDenied):
            leave_services.approve_request(req, self.cover)  # revoked

    def test_window_is_inclusive_of_both_ends(self):
        self.delegate(start=today(), end=today())
        self.assertTrue(can_approve(self.cover, self.emp, perm="leave.approve_any_leaverequest"))

    def test_only_covers_the_delegators_own_reports(self):
        self.delegate()
        other_report = employee("other_report", manager=self.boss)
        self.assertFalse(can_approve(self.cover, other_report, perm="leave.approve_any_leaverequest"))
        self.assertFalse(can_approve(self.cover, self.mgr, perm="leave.approve_any_leaverequest"))  # the delegator's own item

    def test_delegate_still_cannot_approve_their_own_items(self):
        # The delegate reports to the delegator, so their own request must not be self-approvable.
        report_cover = employee("report_cover", manager=self.mgr)
        ApprovalDelegation.objects.create(delegator=self.mgr, delegate=report_cover,
                                          start_date=days(-1), end_date=days(5))
        self.assertFalse(can_approve(report_cover, report_cover, perm="leave.approve_any_leaverequest"))
        self.assertTrue(can_approve(report_cover, self.emp, perm="leave.approve_any_leaverequest"))

    def test_delegation_is_not_transitive(self):
        self.delegate()
        self.delegate(delegator=self.cover, delegate=self.stranger)  # cover re-delegates
        self.assertFalse(can_approve(self.stranger, self.emp, perm="leave.approve_any_leaverequest"))

    def test_delegator_keeps_their_own_authority(self):
        self.delegate()
        self.assertTrue(can_approve(self.mgr, self.emp, perm="leave.approve_any_leaverequest"))

    def test_timesheet_decisions_use_the_same_rule(self):
        project = Project.objects.create(code="P1", name="One")
        ts = ts_services.get_or_create_week(self.emp, date(2026, 11, 2))
        ts_services.save_entry(ts, project=project, entry_date=date(2026, 11, 2), hours=8)
        ts_services.submit_timesheet(ts, self.emp)
        with self.assertRaises(PermissionDenied):
            ts_services.decide_timesheet(ts, self.cover, True)
        self.delegate()
        decided = ts_services.decide_timesheet(ts, self.cover, True)
        self.assertEqual(decided.status, Timesheet.Status.APPROVED)

    def test_approvable_by_includes_delegated_items_only_while_active(self):
        req = self.leave_request()
        qs = LeaveRequest.objects.all()

        class NoPerm:
            @staticmethod
            def has_perm(_):
                return False

        perm = "leave.approve_any_leaverequest"
        self.assertNotIn(req, approvable_by(qs, self.cover, NoPerm, perm=perm))
        d = self.delegate()
        self.assertIn(req, approvable_by(qs, self.cover, NoPerm, perm=perm))
        services.revoke_delegation(d, self.mgr)
        self.assertNotIn(req, approvable_by(qs, self.cover, NoPerm, perm=perm))


class DelegationServiceTests(DelegationBase):
    def create(self, **kw):
        args = dict(delegator=self.mgr, delegate=self.cover, start_date=days(0), end_date=days(5))
        args.update(kw)
        return services.create_delegation(**args)

    def test_create(self):
        d = self.create()
        self.assertEqual(d.status_on(), "active")

    def test_only_managers_can_delegate(self):
        with self.assertRaises(PermissionDenied):
            self.create(delegator=self.emp)  # emp has no direct reports

    def test_cannot_delegate_to_self(self):
        with self.assertRaises(ValidationError):
            self.create(delegate=self.mgr)

    def test_end_before_start_rejected(self):
        with self.assertRaises(ValidationError):
            self.create(start_date=days(5), end_date=days(2))

    def test_past_delegation_rejected(self):
        with self.assertRaises(ValidationError):
            self.create(start_date=days(-5), end_date=days(-1))

    def test_delegate_who_has_left_rejected(self):
        self.cover.end_date = days(2)
        self.cover.save()
        with self.assertRaises(ValidationError):
            self.create(end_date=days(5))

    def test_overlap_with_same_delegate_rejected_but_revoked_is_fine(self):
        first = self.create()
        with self.assertRaises(ValidationError):
            self.create(start_date=days(3), end_date=days(8))
        services.revoke_delegation(first, self.mgr)
        self.create(start_date=days(3), end_date=days(8))

    def test_future_delegation_status(self):
        self.assertEqual(self.create(start_date=days(2), end_date=days(4)).status_on(), "upcoming")

    def test_revoke_permissions_and_repeat(self):
        d = self.create()
        with self.assertRaises(PermissionDenied):
            services.revoke_delegation(d, self.cover)  # the delegate cannot revoke
        services.revoke_delegation(d, self.mgr)
        with self.assertRaises(ValidationError):
            services.revoke_delegation(d, self.mgr)  # already revoked

    def test_cannot_revoke_an_ended_delegation(self):
        d = self.delegate(start=days(-6), end=days(-2))
        with self.assertRaises(ValidationError):
            services.revoke_delegation(d, self.mgr)


class DelegationViewTests(DelegationBase):
    def login(self, username):
        self.client.login(username=username, password="pw12345!")

    def test_manager_creates_delegation_through_the_page(self):
        self.login("mgr")
        resp = self.client.post(reverse("people:delegations"), {
            "delegate": self.cover.pk, "start_date": days(0).isoformat(), "end_date": days(4).isoformat(),
        })
        self.assertEqual(resp.status_code, 302)
        d = ApprovalDelegation.objects.get()
        self.assertEqual((d.delegator, d.delegate), (self.mgr, self.cover))

    def test_form_errors_are_shown(self):
        self.login("mgr")
        resp = self.client.post(reverse("people:delegations"), {
            "delegate": self.cover.pk, "start_date": days(4).isoformat(), "end_date": days(1).isoformat(),
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "cannot be before the start date")
        self.assertFalse(ApprovalDelegation.objects.exists())

    def test_non_manager_sees_no_form_and_cannot_create(self):
        self.login("emp")
        resp = self.client.get(reverse("people:delegations"))
        self.assertContains(resp, "Only managers with direct reports")
        self.client.post(reverse("people:delegations"), {
            "delegate": self.cover.pk, "start_date": days(0).isoformat(), "end_date": days(4).isoformat(),
        })
        self.assertFalse(ApprovalDelegation.objects.exists())

    def test_delegate_sees_team_requests_on_approvals_page_and_dashboard(self):
        req = self.leave_request()
        self.login("cover")
        self.assertContains(self.client.get(reverse("leave:approvals")), "Nothing waiting for approval")
        self.delegate()
        self.assertNotContains(self.client.get(reverse("leave:approvals")), "Nothing waiting for approval")
        dash = self.client.get(reverse("dashboard"))
        self.assertContains(dash, "Covering for")
        self.assertEqual(dash.context["pending_leave"], 1)

        resp = self.client.post(reverse("leave:decide", args=[req.pk]), {"action": "approve"})
        self.assertEqual(resp.status_code, 302)
        req.refresh_from_db()
        self.assertEqual(req.status, LeaveRequest.Status.APPROVED)

    def test_only_the_delegator_can_revoke_through_the_page(self):
        d = self.delegate()
        self.login("cover")
        self.client.post(reverse("people:revoke_delegation", args=[d.pk]))
        d.refresh_from_db()
        self.assertIsNone(d.revoked_at)

        self.client.logout()
        self.login("mgr")
        self.client.post(reverse("people:revoke_delegation", args=[d.pk]))
        d.refresh_from_db()
        self.assertIsNotNone(d.revoked_at)

    def test_delegation_page_requires_login(self):
        self.assertEqual(self.client.get(reverse("people:delegations")).status_code, 302)
