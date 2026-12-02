from datetime import date, timedelta

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from rest_framework.authtoken.models import Token

import audit.services as audit
from audit.feed import feed_for
from audit.models import AuditEvent
from leave import services as leave_services
from leave.models import LeaveLedgerEntry
from people import services as people_services
from timesheets import services as ts_services
from timesheets.models import Project

from .factories import annual_leave, employee


class ActivityTests(TestCase):
    def setUp(self):
        self.boss = employee("boss")
        self.mgr = employee("mgr", manager=self.boss)
        self.emp = employee("emp", manager=self.mgr)
        self.peer = employee("peer", manager=self.mgr)
        self.stranger = employee("stranger")
        self.ann = annual_leave()
        for e in (self.emp, self.peer, self.stranger):
            LeaveLedgerEntry.objects.create(employee=e, leave_type=self.ann, kind="adjust", days=20,
                                            effective_date=date(2025, 1, 1))

    def leave(self, who, start=date(2026, 11, 9), end=date(2026, 11, 10)):
        return leave_services.submit_request(who, leave_type=self.ann, start_date=start, end_date=end)

    def actions(self, who, **kw):
        user = who.user
        return [e.action for e in feed_for(who, user, **kw)]

    # ---- visibility

    def test_a_person_sees_their_own_submission_and_the_decision_on_it(self):
        req = self.leave(self.emp)
        leave_services.approve_request(req, self.mgr, "Enjoy", user=self.mgr.user)
        self.assertEqual(self.actions(self.emp), ["leave.approved", "leave.submitted"])

    def test_a_manager_sees_their_teams_activity_but_not_other_teams(self):
        self.leave(self.emp)
        self.leave(self.stranger)
        subjects = {e.subject_id for e in feed_for(self.mgr, self.mgr.user)}
        self.assertEqual(subjects, {self.emp.pk})

    def test_peers_do_not_see_each_other(self):
        self.leave(self.emp)
        self.assertEqual(self.actions(self.peer), [])

    def test_a_skip_level_manager_only_sees_direct_reports(self):
        self.leave(self.emp)  # emp reports to mgr, not boss
        self.assertEqual(self.actions(self.boss), [])

    def test_people_acted_on_by_an_approver_see_it_even_after_leaving_the_team(self):
        req = self.leave(self.emp)
        leave_services.approve_request(req, self.mgr, user=self.mgr.user)
        self.emp.manager = None
        self.emp.save()
        self.assertIn("leave.approved", self.actions(self.emp))  # they are the subject

    def test_scope_filters(self):
        req = self.leave(self.emp)
        leave_services.approve_request(req, self.mgr, user=self.mgr.user)
        self.assertEqual(self.actions(self.mgr, scope="mine"), ["leave.approved"])  # their own action
        self.assertEqual(self.actions(self.mgr, scope="team"), ["leave.submitted"])  # excludes their own

    def test_everyone_scope_needs_the_audit_permission(self):
        self.leave(self.stranger)
        self.assertEqual(self.actions(self.emp, scope="everyone"), [])
        self.emp.user.user_permissions.add(Permission.objects.get(codename="view_auditevent"))
        user = type(self.emp.user).objects.get(pk=self.emp.user.pk)  # drop the permission cache
        self.assertEqual([e.action for e in feed_for(self.emp, user, scope="everyone")], ["leave.submitted"])

    def test_type_filter(self):
        self.leave(self.emp)
        project = Project.objects.create(code="P", name="P")
        ts = ts_services.get_or_create_week(self.emp, date(2026, 11, 10))
        ts_services.save_entry(ts, project=project, entry_date=date(2026, 11, 10), hours=8)
        ts_services.submit_timesheet(ts, self.emp)
        self.assertEqual(self.actions(self.emp, group="timesheet"), ["timesheet.submitted"])
        self.assertEqual(self.actions(self.emp, group="leave"), ["leave.submitted"])
        self.assertEqual(self.actions(self.emp, group="nonsense"), ["timesheet.submitted", "leave.submitted"])

    def test_delegate_sees_the_delegation_and_decisions_on_the_delegators_reports(self):
        today = date.today()
        people_services.create_delegation(self.mgr, self.stranger, today, today + timedelta(days=3))
        self.assertEqual(self.actions(self.stranger), ["delegation.created"])
        self.assertEqual(self.actions(self.peer), [])  # unrelated to them
        self.leave(self.emp)
        self.assertIn("leave.submitted", self.actions(self.stranger))  # now covering mgr's team

    def test_feed_is_newest_first(self):
        first = self.leave(self.emp)
        self.leave(self.emp, date(2026, 11, 16), date(2026, 11, 17))
        ids = [e.pk for e in feed_for(self.emp, self.emp.user)]
        self.assertEqual(ids, sorted(ids, reverse=True))
        self.assertEqual(AuditEvent.objects.count(), 2)
        self.assertTrue(first.pk)

    # ---- page

    def login(self, who):
        self.client.login(username=who.user.username, password="pw12345!")

    def test_page_groups_by_day_and_shows_the_decision_comment(self):
        req = self.leave(self.emp)
        leave_services.reject_request(req, self.mgr, "Team is short", user=self.mgr.user)
        self.login(self.emp)
        resp = self.client.get(reverse("activity"))
        self.assertContains(resp, "Today")
        self.assertContains(resp, "Team is short")
        self.assertContains(resp, "Leave rejected")
        self.assertContains(resp, 'aria-current="page"')

    def test_page_empty_state_and_requires_login(self):
        self.assertEqual(self.client.get(reverse("activity")).status_code, 302)
        self.login(self.emp)
        self.assertContains(self.client.get(reverse("activity")), "No activity yet")

    def test_bad_filters_are_ignored(self):
        self.leave(self.emp)
        self.login(self.emp)
        resp = self.client.get(reverse("activity"), {"scope": "everyone", "type": "zzz"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Leave submitted")
        self.assertNotContains(resp, '<option value="everyone"')

    def test_pagination(self):
        for i in range(35):
            audit.record(audit.Action.LEAVE_SUBMITTED, actor=self.emp, subject=self.emp, summary=f"event {i}")
        self.login(self.emp)
        first = self.client.get(reverse("activity")).content.decode()
        self.assertIn("Page 1 of 2", first)
        self.assertIn("event 34", first)
        self.assertNotIn("event 0<", first)
        self.assertIn("event 0", self.client.get(reverse("activity"), {"page": 2}).content.decode())

    def test_dashboard_shows_recent_activity_with_a_link(self):
        self.leave(self.emp)
        self.login(self.emp)
        resp = self.client.get(reverse("dashboard"))
        self.assertContains(resp, "Recent activity")
        self.assertContains(resp, reverse("activity"))
        self.assertContains(resp, "requested Annual leave")

    def test_filter_forms_apply_on_change_with_a_button_fallback(self):
        self.login(self.emp)
        page = self.client.get(reverse("activity")).content.decode()
        self.assertIn("data-autosubmit", page)
        self.assertIn("data-filter-button", page)  # still there for browsers without JavaScript
        self.emp.user.user_permissions.add(Permission.objects.get(codename="view_auditevent"))
        self.assertIn("data-autosubmit", self.client.get(reverse("audit:log")).content.decode())

    # ---- API

    def api(self, who, **params):
        token, _ = Token.objects.get_or_create(user=who.user)
        return self.client.get(reverse("api:activity-list"), params, HTTP_AUTHORIZATION=f"Token {token.key}")

    def test_api_feed(self):
        req = self.leave(self.emp)
        leave_services.approve_request(req, self.mgr, "Enjoy", user=self.mgr.user)
        rows = self.api(self.emp).json()["results"]
        self.assertEqual([r["action"] for r in rows], ["leave.approved", "leave.submitted"])
        self.assertEqual((rows[0]["group"], rows[0]["comment"], rows[0]["label"]), ("leave", "Enjoy", "Leave approved"))
        self.assertEqual(self.api(self.emp, type="timesheet").json()["count"], 0)
        self.assertEqual(self.api(self.peer).json()["count"], 0)
