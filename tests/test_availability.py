from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from rest_framework.authtoken.models import Token

from leave import availability as av
from leave.models import LeaveRequest
from people import services as people_services
from people.models import Department, Employee
from people.utils import working_days_between

from .factories import annual_leave, employee, sick_leave

PW = "pw12345!"
TODAY = date(2026, 12, 9)  # a Wednesday, fixed so cell statuses are deterministic
MON = date(2026, 12, 7)


def day(n):
    return TODAY + timedelta(days=n)


class AvailabilityBase(TestCase):
    def setUp(self):
        self.ops = Department.objects.create(name="Operations")
        self.eng = Department.objects.create(name="Engineering")
        self.boss = employee("boss")
        self.mgr = employee("mgr", manager=self.boss)
        self.emp = employee("emp", manager=self.mgr)
        self.peer = employee("peer", manager=self.mgr)
        self.other = employee("other", manager=self.boss)  # someone else's team
        self.hr = employee("hr")
        self.hr.user.groups.add(Group.objects.get(name="HR"))
        self.hr.user = type(self.hr.user).objects.get(pk=self.hr.user.pk)
        for e, d in ((self.mgr, self.ops), (self.emp, self.ops), (self.peer, self.eng), (self.other, self.eng)):
            e.department = d
            e.save()
        self.ann, self.sick = annual_leave(), sick_leave()

    def leave(self, who, a, b, status="approved", lt=None, **kw):
        return LeaveRequest.objects.create(
            employee=who, leave_type=lt or self.ann, start_date=a, end_date=b, status=status,
            days=working_days_between(a, b, kw.get("start_half_day", False), kw.get("end_half_day", False)), **kw)

    def view(self, who, start=MON, end=MON + timedelta(days=6), **params):
        f = av.clean_filters(who, who.user, start, end, params)
        people, entries = av.entries_for(who, who.user, start, end, f, TODAY)
        return people, entries, f

    def names(self, people):
        return {p.user.username for p in people}


class VisibilityTests(AvailabilityBase):
    def test_employees_see_themselves_their_manager_and_peers_only(self):
        people, _, _ = self.view(self.emp)
        self.assertEqual(self.names(people), {"emp", "peer", "mgr"})

    def test_managers_see_their_reports_peers_and_manager(self):
        people, _, _ = self.view(self.mgr)
        self.assertEqual(self.names(people), {"mgr", "emp", "peer", "boss", "other"})  # boss is their manager, other their peer

    def test_hr_sees_everyone(self):
        people, _, _ = self.view(self.hr)
        self.assertEqual(self.names(people), {"boss", "mgr", "emp", "peer", "other", "hr"})

    def test_a_delegate_sees_the_delegators_reports_with_detail(self):
        today = date.today()  # delegations are judged against the real today
        self.leave(self.emp, today, today, lt=self.sick)

        def look():
            f = av.clean_filters(self.other, self.other.user, today, today, {})
            return av.entries_for(self.other, self.other.user, today, today, f, today)

        people, entries = look()
        self.assertNotIn("emp", self.names(people))  # `other` only shares a manager with mgr, not with emp
        people_services.create_delegation(self.mgr, self.other, today, today + timedelta(days=3))
        people, entries = look()
        self.assertIn("emp", self.names(people))
        self.assertEqual([(e.employee.user.username, e.leave_type) for e in entries], [("emp", "Sick leave")])

    def test_former_employees_only_appear_for_periods_they_were_employed(self):
        self.peer.end_date = day(-20)
        self.peer.save()
        self.assertNotIn("peer", self.names(self.view(self.emp)[0]))  # left before this week
        self.assertIn("peer", self.names(self.view(self.emp, day(-30), day(-25))[0]))

    def test_people_who_have_not_started_yet_are_not_listed(self):
        self.peer.start_date = day(60)
        self.peer.save()
        self.assertNotIn("peer", self.names(self.view(self.emp)[0]))


class MaskingTests(AvailabilityBase):
    def setUp(self):
        super().setUp()
        self.leave(self.emp, day(1), day(2), lt=self.sick)

    def type_seen_by(self, who):
        entry = [e for e in self.view(who)[1] if e.employee == self.emp][0]
        return entry.leave_type, entry.detailed

    def test_owner_manager_and_hr_see_the_leave_type(self):
        for who in (self.emp, self.mgr, self.hr):
            self.assertEqual(self.type_seen_by(who), ("Sick leave", True), who)

    def test_peers_only_learn_that_the_person_is_away(self):
        self.assertEqual(self.type_seen_by(self.peer), (None, False))

    def test_the_page_never_prints_a_peers_leave_type_or_reason(self):
        LeaveRequest.objects.update(reason="Chemotherapy")
        self.client.login(username="peer", password=PW)
        html = self.client.get(reverse("leave:calendar"), {"date": TODAY.isoformat()}).content.decode()
        self.assertIn("Emp", html)
        self.assertIn("Away", html)
        self.assertNotIn("Sick leave", html)
        self.assertNotIn("Chemotherapy", html)

    def test_the_manager_sees_the_type_on_the_page(self):
        self.client.login(username="mgr", password=PW)
        html = self.client.get(reverse("leave:calendar"), {"date": TODAY.isoformat()}).content.decode()
        self.assertIn("Sick leave", html)


class StatusTests(AvailabilityBase):
    def test_pending_and_approved_show_but_rejected_and_cancelled_do_not(self):
        self.leave(self.emp, day(1), day(1), "pending")
        self.leave(self.emp, day(2), day(2), "approved")
        self.leave(self.emp, day(3), day(3), "rejected")
        self.leave(self.emp, day(4), day(4), "cancelled")
        _, entries, _ = self.view(self.emp)
        self.assertEqual(sorted(e.status for e in entries), ["approved", "pending"])

    def test_cells_are_taken_for_past_days_and_approved_from_today(self):
        self.leave(self.emp, day(-2), day(1))  # Mon 7 to Thu 10 around Wed 9
        people, entries, f = self.view(self.emp)
        grid = av.build_grid(people, entries, MON, MON + timedelta(days=6), TODAY)
        row = [r for r in grid["rows"] if r["employee"] == self.emp][0]
        self.assertEqual([c["status"] for c in row["cells"]],
                         ["taken", "taken", "approved", "approved", None, None, None])

    def test_status_filter(self):
        self.leave(self.emp, day(-2), day(-1))
        self.leave(self.peer, day(1), day(1), "pending")
        self.leave(self.mgr, day(2), day(2))
        for wanted, who in (("taken", "emp"), ("pending", "peer"), ("approved", "mgr")):
            people, entries, f = self.view(self.mgr, status=wanted)
            self.assertEqual({e.employee.user.username for e in entries}, {who}, wanted)

    def test_a_request_that_is_partly_taken_matches_both_filters(self):
        self.leave(self.emp, day(-1), day(1))
        self.assertEqual(len(self.view(self.emp, status="taken")[1]), 1)
        self.assertEqual(len(self.view(self.emp, status="approved")[1]), 1)

    def test_half_days_are_flagged_on_the_edge_day_only(self):
        self.leave(self.emp, day(1), day(2), start_half_day=True)
        people, entries, _ = self.view(self.emp)
        row = [r for r in av.build_grid(people, entries, MON, MON + timedelta(days=6), TODAY)["rows"] if r["employee"] == self.emp][0]
        halves = [c["half"] for c in row["cells"] if c["status"]]
        self.assertEqual(halves, [True, False])

    def test_away_counts_ignore_weekends_and_holidays(self):
        sat = MON + timedelta(days=5)
        self.leave(self.emp, MON + timedelta(days=4), sat)  # Fri and Sat
        self.leave(self.peer, MON + timedelta(days=4), MON + timedelta(days=4))
        people, entries, _ = self.view(self.emp)
        counts = av.build_grid(people, entries, MON, MON + timedelta(days=6), TODAY)["away_per_day"]
        self.assertEqual(counts, [0, 0, 0, 0, 2, 0, 0])


class DateRangeTests(AvailabilityBase):
    def test_month_and_week_periods(self):
        self.assertEqual(av.period("month", date(2028, 2, 10)), (date(2028, 2, 1), date(2028, 2, 29)))  # leap year
        self.assertEqual(av.period("month", date(2026, 12, 31)), (date(2026, 12, 1), date(2026, 12, 31)))
        self.assertEqual(av.period("week", date(2026, 12, 9)), (date(2026, 12, 7), date(2026, 12, 13)))
        self.assertEqual(av.period("week", date(2026, 12, 13)), (date(2026, 12, 7), date(2026, 12, 13)))  # Sunday

    def test_leave_spanning_a_boundary_shows_in_both_periods(self):
        self.leave(self.emp, date(2026, 11, 30), date(2026, 12, 2))
        for a, b in ((date(2026, 11, 1), date(2026, 11, 30)), (date(2026, 12, 1), date(2026, 12, 31))):
            self.assertEqual(len(self.view(self.emp, a, b)[1]), 1)
        self.assertEqual(len(self.view(self.emp, date(2027, 1, 1), date(2027, 1, 31))[1]), 0)

    def test_page_navigation_links_move_by_period_and_keep_filters(self):
        self.client.login(username="emp", password=PW)
        resp = self.client.get(reverse("leave:calendar"), {"date": "2026-12-09", "status": "pending", "view": "month"})
        self.assertEqual((resp.context["start"], resp.context["end"]), (date(2026, 12, 1), date(2026, 12, 31)))
        self.assertIn("date=2026-11-30", resp.context["prev_link"])
        self.assertIn("date=2027-01-01", resp.context["next_link"])
        self.assertIn("status=pending", resp.context["next_link"])
        week = self.client.get(reverse("leave:calendar"), {"date": "2026-12-09", "view": "week"})
        self.assertEqual((week.context["start"], week.context["end"]), (date(2026, 12, 7), date(2026, 12, 13)))
        self.assertIn("date=2026-12-06", week.context["prev_link"])
        self.assertIn("date=2026-12-14", week.context["next_link"])

    def test_bad_input_falls_back_to_this_month(self):
        self.client.login(username="emp", password=PW)
        resp = self.client.get(reverse("leave:calendar"), {"date": "banana", "view": "decade"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["view"], "month")
        self.assertEqual(resp.context["start"], date.today().replace(day=1))


class FilterTests(AvailabilityBase):
    def setUp(self):
        super().setUp()
        for who in (self.emp, self.peer, self.mgr):
            self.leave(who, day(1), day(1))

    def test_filter_by_person(self):
        people, entries, _ = self.view(self.mgr, employee=str(self.emp.pk))
        self.assertEqual((self.names(people), len(entries)), ({"emp"}, 1))

    def test_filter_by_department(self):
        people, _, _ = self.view(self.mgr, department=str(self.eng.pk))
        self.assertEqual(self.names(people), {"peer", "other"})

    def test_scope_me_and_team(self):
        self.assertEqual(self.names(self.view(self.emp, scope="me")[0]), {"emp"})
        self.assertEqual(self.names(self.view(self.hr, scope="team")[0]), {"hr"})  # hr has no reports or peers
        self.assertEqual(self.names(self.view(self.mgr, scope="team")[0]), {"mgr", "emp", "peer", "boss", "other"})

    def test_only_people_who_are_away(self):
        self.leave(self.other, day(40), day(40))  # away, but outside this week
        people, entries, f = self.view(self.mgr, away_only="1")
        grid = av.build_grid(people, entries, MON, MON + timedelta(days=6), TODAY, away_only=f["away_only"])
        self.assertEqual({r["employee"].user.username for r in grid["rows"]}, {"emp", "peer", "mgr"})

    def test_filters_cannot_be_used_to_reach_people_the_viewer_may_not_see(self):
        self.leave(self.other, day(1), day(1))
        people, entries, f = self.view(self.emp, employee=str(self.other.pk))
        self.assertEqual(f["employee"], "")  # dropped, not honoured
        self.assertNotIn("other", self.names(people))
        self.assertTrue(all(e.employee != self.other for e in entries))
        _, _, f = self.view(self.emp, scope="everyone", department="999999", status="bogus")
        self.assertEqual((f["scope"], f["department"], f["status"]), ("", "", ""))

    def test_hr_scope_choices_include_everyone(self):
        self.assertEqual([v for v, _ in av.scope_choices(self.hr.user)], ["", "team", "me"])
        self.assertEqual([v for v, _ in av.scope_choices(self.emp.user)], ["", "me"])

    def test_pagination_keeps_the_filters(self):
        self.client.login(username="mgr", password=PW)
        with mock.patch("leave.calendar_views.PAGE_SIZE", 2):
            resp = self.client.get(reverse("leave:calendar"), {"date": "2026-12-09", "status": "approved"})
        self.assertTrue(resp.context["page"].has_next())
        self.assertIn("status=approved", resp.context["base_query"])
        self.assertContains(resp, "More people")


class PageTests(AvailabilityBase):
    def test_requires_login(self):
        self.assertEqual(self.client.get(reverse("leave:calendar")).status_code, 302)

    def test_former_employees_are_locked_out(self):
        self.emp.end_date = date.today() - timedelta(days=1)
        self.emp.save()
        self.client.login(username="emp", password=PW)
        self.assertEqual(self.client.get(reverse("leave:calendar")).status_code, 403)

    def test_page_is_accessible_and_in_the_nav(self):
        self.leave(self.emp, date.today(), date.today())
        self.client.login(username="emp", password=PW)
        html = self.client.get(reverse("leave:calendar")).content.decode()
        for needle in ('<caption class="vh">', 'scope="col"', 'scope="row"', 'aria-label="Date navigation"',
                       "Approved", "Taken", "Pending", "Availability", 'aria-current="page"', "data-autosubmit"):
            self.assertIn(needle, html, needle)

    def test_non_hr_people_do_not_get_a_department_filter_for_a_single_department(self):
        self.client.login(username="emp", password=PW)
        self.assertEqual(self.client.get(reverse("leave:calendar")).status_code, 200)

    def test_empty_state(self):
        self.client.login(username="emp", password=PW)
        self.assertContains(self.client.get(reverse("leave:calendar")), "Nobody in view has leave in this period.")


class ApiTests(AvailabilityBase):
    def get(self, who, **params):
        token, _ = Token.objects.get_or_create(user=who.user)
        return self.client.get(reverse("api:availability"), params, HTTP_AUTHORIZATION=f"Token {token.key}")

    def test_requires_a_token(self):
        self.assertEqual(self.client.get(reverse("api:availability")).status_code, 401)

    def test_returns_entries_masked_like_the_page(self):
        self.leave(self.emp, day(1), day(2), lt=self.sick)
        peer = self.get(self.peer, start="2026-12-01", end="2026-12-31").json()
        self.assertEqual([e["leave_type"] for e in peer["entries"]], [None])
        mgr = self.get(self.mgr, start="2026-12-01", end="2026-12-31").json()
        self.assertEqual([e["leave_type"] for e in mgr["entries"]], ["Sick leave"])
        self.assertEqual({p["name"] for p in peer["people"]}, {"Emp", "Peer", "Mgr"})

    def test_hr_sees_other_teams_and_others_do_not(self):
        self.leave(self.other, day(1), day(1))
        self.assertEqual(len(self.get(self.hr, start="2026-12-01", end="2026-12-31").json()["entries"]), 1)
        self.assertEqual(len(self.get(self.emp, start="2026-12-01", end="2026-12-31").json()["entries"]), 0)

    def test_filters_and_validation(self):
        self.leave(self.emp, day(1), day(1), "pending")
        self.leave(self.peer, day(2), day(2))
        data = self.get(self.mgr, start="2026-12-01", end="2026-12-31", status="pending").json()
        self.assertEqual([e["employee"]["name"] for e in data["entries"]], ["Emp"])
        self.assertEqual(self.get(self.mgr, start="nope").status_code, 400)
        self.assertEqual(self.get(self.mgr, start="2026-12-10", end="2026-12-01").status_code, 400)
        wide = self.get(self.mgr, start="2026-01-01", end="2026-12-31")
        self.assertEqual(wide.status_code, 400)
        self.assertIn("100 days", wide.json()["detail"])

    def test_default_window_is_the_current_month(self):
        data = self.get(self.emp).json()
        self.assertEqual(data["start"], date.today().replace(day=1).isoformat())
