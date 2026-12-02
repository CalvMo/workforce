from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from leave import services as leave_services
from leave.models import LeaveLedgerEntry
from people import services as people_services
from people.models import ApprovalDelegation
from timesheets import services as ts_services
from timesheets.models import Project

from .factories import annual_leave, employee

A = AuditEvent.Action


def days(n):
    return timezone.localdate() + timedelta(days=n)


class AuditBase(TestCase):
    def setUp(self):
        self.boss = employee("boss")
        self.mgr = employee("mgr", manager=self.boss)
        self.emp = employee("emp", manager=self.mgr)
        self.cover = employee("cover", manager=self.boss)
        self.hr = employee("hr")
        self.hr.user.user_permissions.add(
            Permission.objects.get(codename="approve_any_leaverequest"),
            Permission.objects.get(codename="approve_any_timesheet"),
        )
        self.ann = annual_leave()
        LeaveLedgerEntry.objects.create(employee=self.emp, leave_type=self.ann, kind="adjust",
                                        days=10, effective_date=date(2025, 1, 1))

    def request(self):
        return leave_services.submit_request(
            self.emp, leave_type=self.ann, start_date=date(2026, 11, 9), end_date=date(2026, 11, 10)
        )

    def only(self, action):
        return AuditEvent.objects.get(action=action)


class LeaveAuditTests(AuditBase):
    def test_submit_is_recorded(self):
        req = self.request()
        e = self.only(A.LEAVE_SUBMITTED)
        self.assertEqual((e.actor, e.subject), (self.emp, self.emp))
        self.assertEqual((e.target_type, e.target_id), ("leave request", req.pk))
        self.assertEqual(e.details["days"], "2")
        self.assertEqual(e.details["start_date"], "2026-11-09")
        self.assertIn("Emp", e.summary)

    def test_manager_approval_records_comment_and_basis(self):
        leave_services.approve_request(self.request(), self.mgr, "Enjoy")
        e = self.only(A.LEAVE_APPROVED)
        self.assertEqual((e.actor, e.subject, e.basis), (self.mgr, self.emp, "manager"))
        self.assertIsNone(e.on_behalf_of)
        self.assertEqual(e.details["comment"], "Enjoy")

    def test_delegated_approval_records_who_was_stood_in_for(self):
        ApprovalDelegation.objects.create(delegator=self.mgr, delegate=self.cover,
                                          start_date=days(-1), end_date=days(3))
        leave_services.approve_request(self.request(), self.cover)
        e = self.only(A.LEAVE_APPROVED)
        self.assertEqual((e.actor, e.basis, e.on_behalf_of), (self.cover, "delegate", self.mgr))
        self.assertEqual(e.on_behalf_of_name, str(self.mgr))

    def test_hr_permission_approval_is_labelled(self):
        leave_services.approve_request(self.request(), self.hr, user=self.hr.user)
        self.assertEqual(self.only(A.LEAVE_APPROVED).basis, "permission")

    def test_rejection_is_recorded(self):
        leave_services.reject_request(self.request(), self.mgr, "Year-end freeze")
        e = self.only(A.LEAVE_REJECTED)
        self.assertEqual(e.details["comment"], "Year-end freeze")

    def test_cancellation_by_owner_and_by_manager(self):
        leave_services.cancel_request(self.request(), self.emp)
        owner = self.only(A.LEAVE_CANCELLED)
        self.assertEqual((owner.actor, owner.basis), (self.emp, ""))

        second = self.request()  # the first one is cancelled, so the same dates are free again
        leave_services.cancel_request(second, self.mgr)
        by_manager = AuditEvent.objects.filter(action=A.LEAVE_CANCELLED).first()
        self.assertEqual((by_manager.actor, by_manager.basis), (self.mgr, "manager"))

    def test_failed_actions_leave_no_event(self):
        req = self.request()
        before = AuditEvent.objects.count()
        with self.assertRaises(PermissionDenied):
            leave_services.approve_request(req, self.cover)  # not their report
        with self.assertRaises(ValidationError):
            leave_services.reject_request(req, self.mgr, "")  # reason required
        self.assertEqual(AuditEvent.objects.count(), before)

    def test_event_rolls_back_with_its_action_if_recording_fails(self):
        req = self.request()
        with mock.patch("audit.services.AuditEvent.objects.create", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                leave_services.approve_request(req, self.mgr)
        req.refresh_from_db()
        self.assertEqual(req.status, "pending")  # the approval did not stick without its audit row


class TimesheetAndDelegationAuditTests(AuditBase):
    def submitted_sheet(self):
        project = Project.objects.create(code="P1", name="One")
        ts = ts_services.get_or_create_week(self.emp, date(2026, 11, 2))
        ts_services.save_entry(ts, project=project, entry_date=date(2026, 11, 2), hours=8)
        return ts_services.submit_timesheet(ts, self.emp)

    def test_timesheet_submit_and_decisions(self):
        ts = self.submitted_sheet()
        submitted = self.only(A.TIMESHEET_SUBMITTED)
        self.assertEqual((submitted.actor, submitted.subject), (self.emp, self.emp))
        self.assertEqual(submitted.details["total_hours"], "8")

        ts_services.decide_timesheet(ts, self.mgr, True, "Looks right")
        approved = self.only(A.TIMESHEET_APPROVED)
        self.assertEqual((approved.actor, approved.basis), (self.mgr, "manager"))

    def test_timesheet_rejection_via_delegate(self):
        ts = self.submitted_sheet()
        ApprovalDelegation.objects.create(delegator=self.mgr, delegate=self.cover,
                                          start_date=days(-1), end_date=days(3))
        ts_services.decide_timesheet(ts, self.cover, False, "Missing Friday")
        e = self.only(A.TIMESHEET_REJECTED)
        self.assertEqual((e.basis, e.on_behalf_of), ("delegate", self.mgr))

    def test_delegation_created_and_revoked(self):
        d = people_services.create_delegation(self.mgr, self.cover, days(0), days(4))
        created = self.only(A.DELEGATION_CREATED)
        self.assertEqual((created.actor, created.target_id), (self.mgr, d.pk))
        self.assertEqual(created.details["delegate"], str(self.cover))

        people_services.revoke_delegation(d, self.mgr)
        self.assertEqual(self.only(A.DELEGATION_REVOKED).actor, self.mgr)


class AppendOnlyTests(AuditBase):
    def test_events_cannot_be_changed_or_deleted(self):
        self.request()
        e = AuditEvent.objects.get()
        e.summary = "tampered"
        with self.assertRaises(PermissionDenied):
            e.save()
        with self.assertRaises(PermissionDenied):
            e.delete()
        self.assertNotEqual(AuditEvent.objects.get().summary, "tampered")

    def test_event_survives_with_snapshotted_names_when_the_link_is_cleared(self):
        self.request()
        AuditEvent.objects.update(actor=None, subject=None)  # what SET_NULL does on employee removal
        e = AuditEvent.objects.get()
        self.assertIsNone(e.actor)
        self.assertEqual(e.actor_name, str(self.emp))


class AuditLogViewTests(AuditBase):
    def setUp(self):
        super().setUp()
        req = self.request()
        leave_services.approve_request(req, self.mgr, "Enjoy")

    def login(self, username):
        self.client.login(username=username, password="pw12345!")

    def test_requires_login_and_permission(self):
        self.assertEqual(self.client.get(reverse("audit:log")).status_code, 302)
        self.login("emp")
        self.assertEqual(self.client.get(reverse("audit:log")).status_code, 403)
        self.client.logout()
        self.login("mgr")
        self.assertEqual(self.client.get(reverse("audit:log")).status_code, 403)

    def test_permitted_user_sees_events(self):
        self.hr.user.user_permissions.add(Permission.objects.get(codename="view_auditevent"))
        self.login("hr")
        resp = self.client.get(reverse("audit:log"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Leave approved")
        self.assertContains(resp, "Enjoy")
        self.assertContains(resp, "Audit log")  # nav link shown to permitted users

    def test_nav_link_hidden_without_permission(self):
        self.login("emp")
        self.assertNotContains(self.client.get(reverse("dashboard")), reverse("audit:log"))

    def test_filters(self):
        self.hr.user.user_permissions.add(Permission.objects.get(codename="view_auditevent"))
        self.login("hr")
        only_submitted = self.client.get(reverse("audit:log"), {"action": A.LEAVE_SUBMITTED})
        self.assertEqual(len(only_submitted.context["page"]), 1)

        for_boss = self.client.get(reverse("audit:log"), {"employee": self.boss.pk})
        self.assertEqual(len(for_boss.context["page"]), 0)
        for_mgr = self.client.get(reverse("audit:log"), {"employee": self.mgr.pk})
        self.assertEqual(len(for_mgr.context["page"]), 1)  # the approval they made

        junk = self.client.get(reverse("audit:log"), {"action": "nope", "employee": "abc"})
        self.assertEqual(len(junk.context["page"]), 2)  # invalid filters are ignored
