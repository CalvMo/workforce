import tempfile
from datetime import date, timedelta

from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from audit.models import AuditEvent
from leave import services as leave_services
from leave.models import LeaveLedgerEntry, LeaveRequest
from people import services as people_services
from people.models import ApprovalDelegation
from people.roles import roles_for
from timesheets import services as ts_services
from timesheets.models import Project

from .factories import annual_leave, employee, sick_leave

PW = "pw12345!"
TODAY = date.today()


def put_in_group(emp, name):
    emp.user.groups.add(Group.objects.get(name=name))
    emp.user = type(emp.user).objects.get(pk=emp.user.pk)  # drop cached permissions


class RbacCase(TestCase):
    def setUp(self):
        self.boss = employee("boss")
        self.mgr = employee("mgr", manager=self.boss)
        self.emp = employee("emp", manager=self.mgr)
        self.peer = employee("peer", manager=self.mgr)
        self.other = employee("other", manager=self.boss)
        self.hr = employee("hr")
        self.auditor = employee("auditor")
        put_in_group(self.hr, "HR")
        put_in_group(self.auditor, "Auditor")
        self.ann = annual_leave()
        for e in (self.emp, self.peer, self.other):
            LeaveLedgerEntry.objects.create(employee=e, leave_type=self.ann, kind="adjust", days=20,
                                            effective_date=date(2025, 1, 1))

    def login(self, who):
        self.client.logout()
        self.client.login(username=who.user.username, password=PW)

    def leave(self, who, start=date(2026, 11, 9), end=date(2026, 11, 10), lt=None, **kw):
        return leave_services.submit_request(who, leave_type=lt or self.ann, start_date=start, end_date=end, **kw)


class RoleDefinitionTests(RbacCase):
    def keys(self, who):
        return [r.key for r in roles_for(who, who.user)]

    def test_roles_are_derived_from_real_authority(self):
        self.assertEqual(self.keys(self.emp), ["employee"])
        self.assertEqual(self.keys(self.mgr), ["manager", "employee"])
        self.assertEqual(self.keys(self.hr), ["hr", "employee"])
        self.assertEqual(self.keys(self.auditor), ["auditor", "employee"])

    def test_delegate_role_only_while_the_delegation_is_in_force(self):
        people_services.create_delegation(self.mgr, self.other, TODAY, TODAY + timedelta(days=2))
        self.assertIn("delegate", self.keys(self.other))
        ApprovalDelegation.objects.update(revoked_at=timezone.now())
        self.assertNotIn("delegate", self.keys(self.other))

    def test_staff_users_are_administrators(self):
        self.boss.user.is_staff = True
        self.boss.user.save()
        self.assertEqual(self.keys(self.boss)[0], "admin")

    def test_role_groups_exist_with_their_permissions(self):
        hr = set(Group.objects.get(name="HR").permissions.values_list("codename", flat=True))
        self.assertTrue({"approve_any_leaverequest", "approve_any_timesheet"} <= hr)
        self.assertEqual(
            set(Group.objects.get(name="Auditor").permissions.values_list("codename", flat=True)), {"view_auditevent"}
        )


class ApprovalAuthorityTests(RbacCase):
    def test_hr_group_can_decide_for_anyone_but_not_for_themselves(self):
        req = self.leave(self.emp)
        leave_services.approve_request(req, self.hr, user=self.hr.user)
        self.assertEqual(LeaveRequest.objects.get().status, "approved")
        mine = self.leave(self.hr_with_ledger(), start=date(2026, 12, 7), end=date(2026, 12, 7))
        with self.assertRaises(PermissionDenied):
            leave_services.approve_request(mine, self.hr, user=self.hr.user)

    def hr_with_ledger(self):
        LeaveLedgerEntry.objects.create(employee=self.hr, leave_type=self.ann, kind="adjust", days=5,
                                        effective_date=date(2025, 1, 1))
        return self.hr

    def test_admin_edit_permission_alone_no_longer_grants_approval(self):
        """Holding the admin-site 'change' permission must not double as approve-anything."""
        req = self.leave(self.emp)
        editor = employee("editor")
        editor.user.user_permissions.add(
            Permission.objects.get(codename="change_leaverequest"), Permission.objects.get(codename="change_timesheet"))
        editor.user = type(editor.user).objects.get(pk=editor.user.pk)
        with self.assertRaises(PermissionDenied):
            leave_services.approve_request(req, editor, user=editor.user)
        ts = ts_services.get_or_create_week(self.emp, date(2026, 11, 10))
        ts_services.save_entry(ts, project=Project.objects.create(code="P", name="P"),
                               entry_date=date(2026, 11, 10), hours=8)
        ts_services.submit_timesheet(ts, self.emp)
        with self.assertRaises(PermissionDenied):
            ts_services.decide_timesheet(ts, editor, True, user=editor.user)

    def test_auditor_can_read_but_not_decide(self):
        req = self.leave(self.emp)
        with self.assertRaises(PermissionDenied):
            leave_services.approve_request(req, self.auditor, user=self.auditor.user)
        self.login(self.auditor)
        self.assertEqual(self.client.get(reverse("audit:log")).status_code, 200)
        self.login(self.emp)
        self.assertEqual(self.client.get(reverse("audit:log")).status_code, 403)


class EmploymentLifecycleTests(RbacCase):
    def end_employment(self, who):
        who.end_date = TODAY - timedelta(days=1)
        who.save()

    def test_former_employee_is_locked_out_of_the_web_app(self):
        self.end_employment(self.emp)
        self.login(self.emp)
        for name in ("dashboard", "activity", "leave:mine", "timesheets:week"):
            resp = self.client.get(reverse(name))
            self.assertEqual(resp.status_code, 403, name)
        self.assertContains(self.client.get(reverse("dashboard")), "Access has ended", status_code=403)

    def test_former_employee_is_locked_out_of_the_api(self):
        token = Token.objects.create(user=self.emp.user)
        headers = {"HTTP_AUTHORIZATION": f"Token {token.key}"}
        self.assertEqual(self.client.get(reverse("api:me"), **headers).status_code, 200)
        self.end_employment(self.emp)
        resp = self.client.get(reverse("api:me"), **headers)
        self.assertEqual(resp.status_code, 403)
        self.assertIn("ended", resp.json()["detail"])

    def test_former_employee_cannot_read_the_audit_log_even_with_the_permission(self):
        self.end_employment(self.auditor)
        self.login(self.auditor)
        self.assertEqual(self.client.get(reverse("audit:log")).status_code, 403)

    def test_last_day_still_counts_as_employed(self):
        self.emp.end_date = TODAY
        self.emp.save()
        self.login(self.emp)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)


class AttachmentTests(RbacCase):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.media, True)
        self.settings_ctx = override_settings(MEDIA_ROOT=self.media)
        self.settings_ctx.enable()
        self.addCleanup(self.settings_ctx.disable)
        self.sick = sick_leave()
        LeaveLedgerEntry.objects.create(employee=self.emp, leave_type=self.sick, kind="grant", days=30,
                                        effective_date=date(2025, 1, 1))
        self.req = self.leave(self.emp, end=date(2026, 11, 12), lt=self.sick,
                              attachment=SimpleUploadedFile("cert.pdf", b"%PDF-1.4 secret", content_type="application/pdf"))
        self.url = reverse("leave:attachment", args=[self.req.pk])

    def test_owner_manager_and_hr_can_download(self):
        for who in (self.emp, self.mgr, self.hr):
            self.login(who)
            resp = self.client.get(self.url)
            self.assertEqual(resp.status_code, 200, who)
            self.assertIn("attachment", resp["Content-Disposition"])
            self.assertEqual(b"".join(resp.streaming_content), b"%PDF-1.4 secret")

    def test_others_are_refused(self):
        for who in (self.peer, self.other, self.auditor, self.boss):
            self.login(who)
            self.assertEqual(self.client.get(self.url).status_code, 403, who)

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_uploads_are_not_served_directly(self):
        self.client.logout()
        self.assertEqual(self.client.get("/media/" + self.req.attachment.name).status_code, 404)
        self.login(self.emp)
        self.assertEqual(self.client.get("/media/" + self.req.attachment.name).status_code, 404)

    def test_request_without_a_document_is_404(self):
        plain = self.leave(self.emp, start=date(2026, 12, 7), end=date(2026, 12, 7))
        self.login(self.emp)
        self.assertEqual(self.client.get(reverse("leave:attachment", args=[plain.pk])).status_code, 404)

    def test_api_download_follows_the_same_rules(self):
        def get(who):
            token, _ = Token.objects.get_or_create(user=who.user)
            return self.client.get(reverse("api:leave-request-attachment", args=[self.req.pk]),
                                   HTTP_AUTHORIZATION=f"Token {token.key}")
        self.assertEqual(get(self.mgr).status_code, 200)
        self.assertEqual(get(self.peer).status_code, 404)  # cannot even see the request


class LeakTests(RbacCase):
    def test_cancel_does_not_redirect_off_site(self):
        req = self.leave(self.emp)
        self.login(self.emp)
        url = reverse("leave:cancel", args=[req.pk])
        resp = self.client.post(url, {"next": "https://evil.example/phish"})
        self.assertRedirects(resp, reverse("leave:mine"), fetch_redirect_response=False)
        req2 = self.leave(self.emp, start=date(2026, 12, 7), end=date(2026, 12, 7))
        resp = self.client.post(reverse("leave:cancel", args=[req2.pk]), {"next": reverse("dashboard")})
        self.assertRedirects(resp, reverse("dashboard"), fetch_redirect_response=False)

    def test_team_calendar_hides_leave_type_from_peers(self):
        sick = sick_leave()
        LeaveLedgerEntry.objects.create(employee=self.emp, leave_type=sick, kind="grant", days=30,
                                        effective_date=date(2025, 1, 1))
        self.leave(self.emp, lt=sick, end=date(2026, 11, 9))
        self.login(self.peer)
        page = self.client.get(reverse("leave:team")).content.decode()
        self.assertIn("Emp", page)
        self.assertNotIn("Sick leave", page)
        self.assertIn("Away", page)
        for who in (self.emp, self.mgr):
            self.login(who)
            self.assertIn("Sick leave", self.client.get(reverse("leave:team")).content.decode())

    def test_delegate_sees_the_delegators_team_detail(self):
        people_services.create_delegation(self.mgr, self.other, TODAY, TODAY + timedelta(days=2))
        self.leave(self.emp)
        self.login(self.other)
        page = self.client.get(reverse("leave:team")).content.decode()
        self.assertIn("Emp", page)
        self.assertIn("Annual leave", page)


class ReportingLineTests(RbacCase):
    def test_loops_are_rejected(self):
        from django.core.exceptions import ValidationError
        self.boss.manager = self.emp  # boss > mgr > emp > boss
        with self.assertRaises(ValidationError):
            self.boss.full_clean(exclude=["user", "employee_number", "start_date"])
        self.mgr.manager = self.mgr
        with self.assertRaises(ValidationError):
            self.mgr.full_clean(exclude=["user", "employee_number", "start_date"])

    def test_a_normal_move_is_fine(self):
        self.emp.manager = self.other
        self.emp.full_clean(exclude=["user", "employee_number", "start_date"])


class AdminSiteTests(RbacCase):
    def setUp(self):
        super().setUp()
        self.root = employee("root")
        self.root.user.is_staff = self.root.user.is_superuser = True
        self.root.user.save()
        self.login(self.root)

    def test_workflow_records_are_view_only_even_for_a_superuser(self):
        req = self.leave(self.emp)
        ts = ts_services.get_or_create_week(self.emp, date(2026, 11, 10))
        delegation = people_services.create_delegation(self.mgr, self.other, TODAY, TODAY + timedelta(days=2))
        for app, model, pk in (("leave", "leaverequest", req.pk), ("timesheets", "timesheet", ts.pk),
                               ("people", "approvaldelegation", delegation.pk)):
            self.assertEqual(self.client.get(reverse(f"admin:{app}_{model}_add")).status_code, 403, model)
            change = reverse(f"admin:{app}_{model}_change", args=[pk])
            self.assertEqual(self.client.get(change).status_code, 200, model)  # viewable
            self.assertNotContains(self.client.get(change), "_save", msg_prefix=model)  # but no save button
            self.assertEqual(self.client.post(change, {}).status_code, 403, model)
            self.assertEqual(self.client.post(reverse(f"admin:{app}_{model}_delete", args=[pk]), {"post": "yes"}).status_code, 403, model)

    def test_manual_balance_adjustments_are_audited(self):
        resp = self.client.post(reverse("admin:leave_leaveledgerentry_add"), {
            "employee": self.emp.pk, "leave_type": self.ann.pk, "kind": "adjust", "days": "2.50",
            "effective_date": "2026-11-01", "note": "Goodwill",
        })
        self.assertEqual(resp.status_code, 302)
        event = AuditEvent.objects.get(action="leave.adjusted")
        self.assertEqual((event.subject, event.details["days"], event.details["by_user"]), (self.emp, "2.50", "root"))

    def test_changing_the_reporting_line_is_audited(self):
        url = reverse("admin:people_employee_change", args=[self.emp.pk])
        data = {
            "user": self.emp.user.pk, "employee_number": self.emp.employee_number, "department": "",
            "manager": self.other.pk, "start_date": "2025-01-01", "end_date": "",
            "standard_hours_per_day": "8",
        }
        self.assertEqual(self.client.post(url, data).status_code, 302)
        event = AuditEvent.objects.get(action="employee.manager_changed")
        self.assertEqual((event.details["previous_manager"], event.details["new_manager"]), ("Mgr", "Other"))
        self.client.post(url, {**data, "standard_hours_per_day": "7"})  # an unrelated edit
        self.assertEqual(AuditEvent.objects.filter(action="employee.manager_changed").count(), 1)


class DashboardRoleTests(RbacCase):
    def page(self, who):
        self.login(who)
        return self.client.get(reverse("dashboard")).content.decode()

    def test_plain_employee_gets_only_personal_sections(self):
        html = self.page(self.emp)
        self.assertIn("Your work", html)
        self.assertIn("Recent activity", html)
        for hidden in ("Waiting for you", "Your team", "People operations", "Governance", "Administration"):
            self.assertNotIn(hidden, html, hidden)
        self.assertIn('role-employee', html)
        self.assertNotIn('role-manager', html)

    def test_manager_sees_team_and_waiting_counts(self):
        self.leave(self.emp)  # pending for mgr
        self.leave(self.other)  # not mgr's team
        html = self.page(self.mgr)
        self.assertIn("Your team", html)
        self.assertIn("Waiting for you", html)
        self.assertIn("role-manager", html)
        for hidden in ("People operations", "Governance", "Administration"):
            self.assertNotIn(hidden, html, hidden)
        from people.dashboard import build
        ctx = build(self.mgr, self.mgr.user)
        self.assertEqual((ctx["pending_leave"], ctx["team"]["size"]), (1, 2))

    def test_team_panel_lists_who_is_away_and_who_has_not_submitted(self):
        req = self.leave(self.emp, start=TODAY if TODAY.weekday() < 5 else TODAY + timedelta(days=7 - TODAY.weekday()),
                         end=TODAY + timedelta(days=14))
        leave_services.approve_request(req, self.mgr, user=self.mgr.user)
        from people.dashboard import build
        ctx = build(self.mgr, self.mgr.user, today=req.start_date)
        self.assertEqual([r.employee for r in ctx["team"]["away_today"]], [self.emp])
        self.assertEqual(ctx["team"]["missing_count"], 2)  # emp and peer both have no timesheet for last week

    def test_delegate_gets_the_team_panel_while_covering(self):
        self.assertNotIn("Your team", self.page(self.other))
        people_services.create_delegation(self.mgr, self.other, TODAY, TODAY + timedelta(days=2))
        html = self.page(self.other)
        self.assertIn("Your team", html)
        self.assertIn("Approval delegate", html)
        self.assertIn("Covering for", html)

    def test_hr_sees_company_wide_figures_and_counts_match_the_approvals_pages(self):
        self.leave(self.emp)
        self.leave(self.other)
        html = self.page(self.hr)
        self.assertIn("People operations", html)
        self.assertNotIn("Governance", html)
        from people.dashboard import build
        ctx = build(self.hr, self.hr.user)
        self.assertEqual(ctx["pending_leave"], 2)  # the same two the approvals page lists
        self.login(self.hr)
        self.assertContains(self.client.get(reverse("leave:approvals")), "Employee", count=None)
        self.assertEqual(len(self.client.get(reverse("leave:approvals")).context["rows"]), 2)
        self.assertNotIn("team", ctx)  # not a manager, so no team panel from the org chart

    def test_auditor_sees_governance_without_hr_powers(self):
        req = self.leave(self.emp)
        leave_services.reject_request(req, self.mgr, "No", user=self.mgr.user)
        html = self.page(self.auditor)
        self.assertIn("Governance", html)
        self.assertNotIn("People operations", html)
        self.assertNotIn("Waiting for you", html)
        from people.dashboard import build
        gov = build(self.auditor, self.auditor.user)["governance"]
        self.assertEqual((gov["events"], gov["rejections"]), (2, 1))

    def test_admin_panel_flags_orphans_and_stale_accounts(self):
        from django.contrib.auth import get_user_model
        get_user_model().objects.create_user("nobody", password=PW)
        self.other.end_date = TODAY - timedelta(days=3)
        self.other.save()
        self.boss.user.is_staff = True
        self.boss.user.save()
        html = self.page(self.boss)
        self.assertIn("Administration", html)
        self.assertIn("nobody", html)
        self.assertIn("left", html)

    def test_api_me_lists_roles(self):
        token = Token.objects.create(user=self.mgr.user)
        data = self.client.get(reverse("api:me"), HTTP_AUTHORIZATION=f"Token {token.key}").json()
        self.assertEqual(data["roles"], ["manager", "employee"])
