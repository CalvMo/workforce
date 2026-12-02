from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from rest_framework.authtoken.models import Token

from leave.models import LeaveLedgerEntry, LeaveRequest
from people.models import ApprovalDelegation
from timesheets.models import Project, Timesheet

from .factories import annual_leave, employee, sick_leave

PW = "pw12345!"
MONDAY = date(2026, 11, 9)


def url(name, *args):
    return reverse(f"api:{name}", args=args)


class ApiCase(TestCase):
    def setUp(self):
        cache.clear()
        self.mgr = employee("mgr")
        self.emp = employee("emp", manager=self.mgr)
        self.peer = employee("peer", manager=self.mgr)
        self.stranger = employee("stranger")
        self.ann = annual_leave()
        for e in (self.emp, self.peer):
            LeaveLedgerEntry.objects.create(employee=e, leave_type=self.ann, kind="adjust",
                                            days=10, effective_date=date(2025, 1, 1))
        self.project = Project.objects.create(code="P1", name="Build")

    def auth(self, emp):
        token, _ = Token.objects.get_or_create(user=emp.user)
        return {"HTTP_AUTHORIZATION": f"Token {token.key}"}

    def get(self, name, emp, *args, **params):
        return self.client.get(url(name, *args), params, **self.auth(emp))

    def post(self, name, emp, data=None, *args):
        return self.client.post(url(name, *args), data or {}, content_type="application/json", **self.auth(emp))

    def leave_payload(self, **kw):
        body = {"leave_type": self.ann.pk, "start_date": "2026-11-09", "end_date": "2026-11-13"}
        body.update(kw)
        return body

    def submit_leave(self, emp=None, **kw):
        return self.post("leave-request-list", emp or self.emp, self.leave_payload(**kw))


class AuthTests(ApiCase):
    def test_token_is_issued_for_valid_credentials(self):
        resp = self.client.post(url("token"), {"username": "emp", "password": PW}, content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["token"], Token.objects.get(user=self.emp.user).key)

    def test_wrong_password_is_rejected_and_issues_no_token(self):
        resp = self.client.post(url("token"), {"username": "emp", "password": "nope"}, content_type="application/json")
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Token.objects.exists())

    def test_login_is_rate_limited(self):
        for _ in range(10):
            self.client.post(url("token"), {"username": "emp", "password": "bad"}, content_type="application/json")
        resp = self.client.post(url("token"), {"username": "emp", "password": PW}, content_type="application/json")
        self.assertEqual(resp.status_code, 429)

    def test_requests_without_a_token_get_401(self):
        for name in ("me", "balances", "leave-request-list", "timesheet-list", "leave-type-list", "project-list", "activity-list"):
            self.assertEqual(self.client.get(url(name)).status_code, 401, name)

    def test_a_bad_token_is_rejected(self):
        resp = self.client.get(url("me"), HTTP_AUTHORIZATION="Token nonsense")
        self.assertEqual(resp.status_code, 401)

    def test_session_login_alone_does_not_authenticate_the_api(self):
        self.client.login(username="emp", password=PW)
        self.assertEqual(self.client.get(url("me")).status_code, 401)

    def test_token_can_be_revoked(self):
        headers = self.auth(self.emp)
        self.assertEqual(self.client.delete(url("token"), **headers).status_code, 204)
        self.assertEqual(self.client.get(url("me"), **headers).status_code, 401)

    def test_user_without_employee_record_is_forbidden(self):
        user = get_user_model().objects.create_user("ghost", password=PW)
        token = Token.objects.create(user=user)
        resp = self.client.get(url("me"), HTTP_AUTHORIZATION=f"Token {token.key}")
        self.assertEqual(resp.status_code, 403)

    def test_me(self):
        data = self.get("me", self.emp).json()
        self.assertEqual(data["username"], "emp")
        self.assertEqual(data["manager"]["id"], self.mgr.pk)
        self.assertFalse(data["is_manager"])
        self.assertTrue(self.get("me", self.mgr).json()["is_manager"])


class LeaveApiTests(ApiCase):
    def test_leave_types_list_only_active_types(self):
        sick_leave(active=False)
        codes = [t["code"] for t in self.get("leave-type-list", self.emp).json()["results"]]
        self.assertEqual(codes, ["ANN"])

    def test_balances(self):
        self.submit_leave()  # 5 days pending
        row = self.get("balances", self.emp).json()[0]
        self.assertEqual(row["leave_type"]["code"], "ANN")
        self.assertEqual((row["balance"], row["pending"], row["available"]), ("10.00", "5.00", "5.00"))

    def test_submit_creates_a_pending_request(self):
        resp = self.submit_leave(reason="Rest")
        self.assertEqual(resp.status_code, 201)
        body = resp.json()
        self.assertEqual((body["status"], body["days"], body["employee"]["id"]), ("pending", "5.00", self.emp.pk))
        self.assertEqual(LeaveRequest.objects.get().employee, self.emp)

    def test_business_rule_errors_are_400_with_the_service_message(self):
        resp = self.submit_leave(end_date="2026-11-27")  # 15 days against 10
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Insufficient", resp.json()["detail"])
        self.assertFalse(LeaveRequest.objects.exists())

    def test_field_errors_are_400(self):
        resp = self.post("leave-request-list", self.emp, {"leave_type": self.ann.pk})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("start_date", resp.json())

    def test_cannot_submit_on_behalf_of_someone_else(self):
        resp = self.submit_leave(employee=self.peer.pk)
        self.assertEqual(resp.json()["employee"]["id"], self.emp.pk)

    def test_list_shows_only_my_requests_by_default(self):
        self.submit_leave()
        self.submit_leave(emp=self.peer)
        rows = self.get("leave-request-list", self.emp).json()["results"]
        self.assertEqual([r["employee"]["id"] for r in rows], [self.emp.pk])

    def test_status_filter(self):
        self.submit_leave()
        self.assertEqual(self.get("leave-request-list", self.emp, status="approved").json()["count"], 0)
        self.assertEqual(self.get("leave-request-list", self.emp, status="pending").json()["count"], 1)

    def test_approvals_scope_lists_my_reports_only(self):
        mine = self.submit_leave().json()["id"]
        self.submit_leave(emp=self.peer, start_date="2026-11-16", end_date="2026-11-17")
        stranger_req = LeaveRequest.objects.create(employee=self.stranger, leave_type=self.ann,
                                                   start_date=MONDAY, end_date=MONDAY, days=1)
        ids = [r["id"] for r in self.get("leave-request-list", self.mgr, scope="approvals").json()["results"]]
        self.assertIn(mine, ids)
        self.assertEqual(len(ids), 2)
        self.assertNotIn(stranger_req.pk, ids)
        self.assertEqual(self.get("leave-request-list", self.emp, scope="approvals").json()["count"], 0)

    def test_manager_approves_and_balance_is_deducted(self):
        rid = self.submit_leave().json()["id"]
        resp = self.post("leave-request-approve", self.mgr, {"comment": "Enjoy"}, rid)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual((resp.json()["status"], resp.json()["decided_by"]), ("approved", "Mgr"))
        self.assertEqual(self.get("balances", self.emp).json()[0]["balance"], "5.00")

    def test_rejecting_requires_a_reason(self):
        rid = self.submit_leave().json()["id"]
        self.assertEqual(self.post("leave-request-reject", self.mgr, {}, rid).status_code, 400)
        resp = self.post("leave-request-reject", self.mgr, {"comment": "Busy period"}, rid)
        self.assertEqual(resp.json()["status"], "rejected")

    def test_employee_cannot_approve_their_own_request(self):
        rid = self.submit_leave().json()["id"]
        self.assertEqual(self.post("leave-request-approve", self.emp, {}, rid).status_code, 403)
        self.assertEqual(LeaveRequest.objects.get().status, "pending")

    def test_peer_cannot_see_or_decide_someone_elses_request(self):
        rid = self.submit_leave().json()["id"]
        self.assertEqual(self.get("leave-request-detail", self.peer, rid).status_code, 404)
        self.assertEqual(self.post("leave-request-approve", self.peer, {}, rid).status_code, 404)

    def test_manager_outside_the_reporting_line_cannot_decide(self):
        rid = self.submit_leave().json()["id"]
        self.assertEqual(self.post("leave-request-approve", self.stranger, {}, rid).status_code, 404)

    def test_hr_permission_holder_can_decide_for_anyone(self):
        rid = self.submit_leave().json()["id"]
        self.stranger.user.user_permissions.add(Permission.objects.get(codename="approve_any_leaverequest"))
        self.assertEqual(self.post("leave-request-approve", self.stranger, {}, rid).status_code, 200)

    def test_delegate_can_decide_while_the_delegation_is_active(self):
        rid = self.submit_leave().json()["id"]
        today = date.today()
        ApprovalDelegation.objects.create(delegator=self.mgr, delegate=self.stranger,
                                          start_date=today - timedelta(days=1), end_date=today + timedelta(days=1))
        resp = self.post("leave-request-approve", self.stranger, {}, rid)
        self.assertEqual(resp.status_code, 200)

    def test_owner_cancels_a_pending_request(self):
        rid = self.submit_leave().json()["id"]
        resp = self.post("leave-request-cancel", self.emp, {}, rid)
        self.assertEqual(resp.json()["status"], "cancelled")
        self.assertEqual(self.post("leave-request-cancel", self.emp, {}, rid).status_code, 400)

    def test_decisions_are_audited_like_the_web_app(self):
        from audit.models import AuditEvent

        rid = self.submit_leave().json()["id"]
        self.post("leave-request-approve", self.mgr, {}, rid)
        self.assertEqual(
            set(AuditEvent.objects.values_list("action", flat=True)), {"leave.submitted", "leave.approved"}
        )

    def test_attachment_via_multipart(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        sick = sick_leave()
        LeaveLedgerEntry.objects.create(employee=self.emp, leave_type=sick, kind="grant", days=30,
                                        effective_date=date(2025, 1, 1))
        body = {"leave_type": sick.pk, "start_date": "2026-11-09", "end_date": "2026-11-11"}
        no_doc = self.client.post(url("leave-request-list"), body, **self.auth(self.emp))
        self.assertEqual(no_doc.status_code, 400)
        body["attachment"] = SimpleUploadedFile("note.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        with self.settings(MEDIA_ROOT=self._tmp()):
            ok = self.client.post(url("leave-request-list"), body, **self.auth(self.emp))
        self.assertEqual(ok.status_code, 201)
        self.assertTrue(ok.json()["has_attachment"])

    def _tmp(self):
        import tempfile

        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        return d


class TimesheetApiTests(ApiCase):
    def week(self, emp=None):
        return self.get("timesheet-week", emp or self.emp, date="2026-11-11").json()

    def fill(self, emp=None, hours="8", day="2026-11-10", **kw):
        ts = self.week(emp)
        resp = self.client.put(
            url("timesheet-entries", ts["id"]),
            {"entries": [{"project": self.project.pk, "date": day, "hours": hours, **kw}]},
            content_type="application/json", **self.auth(emp or self.emp),
        )
        return ts["id"], resp

    def test_week_creates_the_timesheet_for_the_monday(self):
        ts = self.week()
        self.assertEqual((ts["week_start"], ts["week_end"], ts["status"]), ("2026-11-09", "2026-11-15", "draft"))
        self.assertEqual(Timesheet.objects.count(), 1)
        self.assertEqual(self.week()["id"], ts["id"])
        self.assertEqual(Timesheet.objects.count(), 1)

    def test_bad_date_is_400(self):
        resp = self.get("timesheet-week", self.emp, date="soon")
        self.assertEqual(resp.status_code, 400)

    def test_entries_are_saved_updated_and_cleared(self):
        tid, resp = self.fill(hours="7.5", notes="Design")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual((body["total_hours"], body["entries"][0]["project_code"]), ("7.50", "P1"))
        self.assertEqual(self.fill(hours="4")[1].json()["total_hours"], "4.00")
        self.assertEqual(self.fill(hours="0")[1].json()["entries"], [])

    def test_entry_validation(self):
        self.assertEqual(self.fill(hours="17")[1].status_code, 400)  # more than 16h in a day
        self.assertEqual(self.fill(day="2026-11-20")[1].status_code, 400)  # outside the week
        self.assertEqual(self.fill(hours="-1")[1].status_code, 400)
        self.assertEqual(Timesheet.objects.get().entries.count(), 0)

    def test_entries_are_all_or_nothing(self):
        ts = self.week()
        resp = self.client.put(
            url("timesheet-entries", ts["id"]),
            {"entries": [{"project": self.project.pk, "date": "2026-11-10", "hours": "8"},
                         {"project": self.project.pk, "date": "2026-11-11", "hours": "20"}]},
            content_type="application/json", **self.auth(self.emp),
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Timesheet.objects.get().entries.count(), 0)

    def test_submit_needs_entries_then_locks_the_sheet(self):
        ts = self.week()
        self.assertEqual(self.post("timesheet-submit", self.emp, {}, ts["id"]).status_code, 400)
        tid, _ = self.fill()
        self.assertEqual(self.post("timesheet-submit", self.emp, {}, tid).json()["status"], "submitted")
        resp = self.client.put(url("timesheet-entries", tid), {"entries": [
            {"project": self.project.pk, "date": "2026-11-10", "hours": "1"}]},
            content_type="application/json", **self.auth(self.emp))
        self.assertEqual(resp.status_code, 400)

    def test_manager_approves_and_it_shows_in_the_approval_queue(self):
        tid, _ = self.fill()
        self.post("timesheet-submit", self.emp, {}, tid)
        queue = self.get("timesheet-list", self.mgr, scope="approvals").json()
        self.assertEqual([t["id"] for t in queue["results"]], [tid])
        resp = self.post("timesheet-approve", self.mgr, {}, tid)
        self.assertEqual(resp.json()["status"], "approved")
        self.assertEqual(self.get("timesheet-list", self.mgr, scope="approvals").json()["count"], 0)

    def test_reject_needs_a_comment_and_reopens_for_editing(self):
        tid, _ = self.fill()
        self.post("timesheet-submit", self.emp, {}, tid)
        self.assertEqual(self.post("timesheet-reject", self.mgr, {}, tid).status_code, 400)
        body = self.post("timesheet-reject", self.mgr, {"comment": "Wrong project"}, tid).json()
        self.assertEqual((body["status"], body["is_editable"]), ("rejected", True))

    def test_only_the_owner_edits_and_only_approvers_decide(self):
        tid, _ = self.fill()
        self.post("timesheet-submit", self.emp, {}, tid)
        self.assertEqual(self.post("timesheet-approve", self.emp, {}, tid).status_code, 403)
        self.assertEqual(self.post("timesheet-approve", self.stranger, {}, tid).status_code, 404)
        self.assertEqual(self.get("timesheet-detail", self.peer, tid).status_code, 404)
        resp = self.client.put(url("timesheet-entries", tid), {"entries": [
            {"project": self.project.pk, "date": "2026-11-10", "hours": "1"}]},
            content_type="application/json", **self.auth(self.mgr))
        self.assertEqual(resp.status_code, 403)

    def test_list_is_mine_only(self):
        self.week()
        self.week(self.peer)
        rows = self.get("timesheet-list", self.emp).json()["results"]
        self.assertEqual([r["employee"]["id"] for r in rows], [self.emp.pk])

    def test_projects_list_hides_inactive(self):
        Project.objects.create(code="OLD", name="Old", active=False)
        codes = [p["code"] for p in self.get("project-list", self.emp).json()["results"]]
        self.assertEqual(codes, ["P1"])
