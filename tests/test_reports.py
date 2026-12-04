from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Group
from django.urls import reverse

from leave.models import LeaveLedgerEntry as L, LeaveRequest
from people.models import Department
from reports import services as svc
from timesheets.models import Project, Timesheet, TimesheetEntry

from .base import AppTestCase
from .factories import annual_leave, employee

START, END = date(2026, 3, 2), date(2026, 3, 13)  # two working weeks, Monday to Friday


class ReportsBase(AppTestCase):
    def setUp(self):
        self.ops, self.eng = Department.objects.create(name="Ops"), Department.objects.create(name="Eng")
        self.boss = employee("boss")
        self.mgr = employee("mgr", manager=self.boss)
        self.emp = employee("emp", manager=self.mgr)
        self.stranger = employee("stranger", manager=self.boss)
        self.hr = employee("hr")
        self.hr.user.groups.add(Group.objects.get(name="HR"))
        for e, d in ((self.emp, self.ops), (self.stranger, self.eng)):
            e.department = d
            e.save()
        self.billable = Project.objects.create(code="B1", name="Client work", billable=True)
        self.internal = Project.objects.create(code="I1", name="Internal", billable=False)
        self.ann = annual_leave()

    def hours(self, who, project, day, hours, status="approved"):
        sheet, _ = Timesheet.objects.get_or_create(employee=who, week_start=START, defaults={"status": status})
        return TimesheetEntry.objects.create(timesheet=sheet, project=project, date=day, hours=hours)


class UtilisationTests(ReportsBase):
    def test_hours_capacity_and_billable_share(self):
        self.hours(self.emp, self.billable, date(2026, 3, 2), 6)
        self.hours(self.emp, self.internal, date(2026, 3, 3), 2)
        util = svc.utilisation(svc.people_in_scope(self.mgr, self.mgr.user, START, END), START, END)
        ops = util["departments"][0]
        self.assertEqual((ops["name"], ops["people"]), ("Ops", 1))
        self.assertEqual(ops["capacity"], Decimal("80"))  # 10 working days x 8h
        self.assertEqual((ops["hours"], ops["billable"]), (Decimal("8"), Decimal("6")))
        self.assertEqual(ops["utilisation"], Decimal("10.0"))
        self.assertEqual(ops["billable_pct"], Decimal("75.0"))
        self.assertEqual([p["code"] for p in util["projects"]], ["B1", "I1"])

    def test_only_approved_timesheets_count(self):
        self.hours(self.emp, self.billable, date(2026, 3, 2), 8, status="submitted")
        util = svc.utilisation([self.emp], START, END)
        self.assertEqual(util["total"]["hours"], 0)

    def test_leave_reduces_capacity(self):
        LeaveRequest.objects.create(employee=self.emp, leave_type=self.ann, start_date=date(2026, 3, 9),
                                    end_date=date(2026, 3, 10), days=2, status="approved")
        util = svc.utilisation([self.emp], START, END)
        self.assertEqual(util["total"]["capacity"], Decimal("64"))
        self.assertEqual(util["total"]["leave"], Decimal("2"))

    def test_new_starter_only_counts_days_employed(self):
        self.emp.start_date = date(2026, 3, 9)
        self.emp.save()
        self.assertEqual(svc.utilisation([self.emp], START, END)["total"]["capacity"], Decimal("40"))

    def test_period_parsing(self):
        today = date(2026, 12, 9)
        self.assertEqual(svc.parse_period({}, today), (date(2026, 1, 1), today))
        self.assertEqual(svc.parse_period({"start": "2026-03-10", "end": "2026-03-01"}, today),
                         (date(2026, 3, 1), date(2026, 3, 10)))
        self.assertEqual(svc.parse_period({"start": "nonsense"}, today)[0], date(2026, 1, 1))
        start, end = svc.parse_period({"start": "2020-01-01", "end": "2026-01-01"}, today)
        self.assertEqual((end - start).days + 1, svc.MAX_SPAN_DAYS)


class LeaveEntitlementTests(ReportsBase):
    def test_earned_taken_and_balance(self):
        def row(kind, days, when):
            L.objects.create(employee=self.emp, leave_type=self.ann, kind=kind, days=days, effective_date=when)
        row(L.Kind.GRANT, 10, date(2026, 1, 1))  # before the period: counts only towards the balance
        row(L.Kind.ACCRUAL, 1.25, date(2026, 3, 3))
        row(L.Kind.TAKEN, -3, date(2026, 3, 5))
        row(L.Kind.REVERSAL, 1, date(2026, 3, 6))
        result = svc.leave_vs_entitlement([self.emp], START, END)
        r = result["rows"][0]
        self.assertEqual((r["earned"], r["taken"], r["balance"]), (Decimal("1.25"), Decimal("2"), Decimal("9.25")))
        self.assertEqual(result["types"][0]["used"], Decimal("160.0"))

    def test_leave_types_without_a_balance_are_left_out(self):
        annual_leave(code="UNP", name="Unpaid", accrual="none")
        L.objects.create(employee=self.emp, leave_type=self.ann, kind=L.Kind.GRANT, days=5, effective_date=START)
        self.assertEqual([t["type"].code for t in svc.leave_vs_entitlement([self.emp], START, END)["types"]], ["ANN"])


class AccessTests(ReportsBase):
    url = reverse("reports:overview")
    query = {"start": START.isoformat(), "end": END.isoformat()}

    def test_plain_employee_is_refused_and_sees_no_link(self):
        self.login(self.emp)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertNotContains(self.client.get(reverse("dashboard")), self.url)

    def test_anonymous_goes_to_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_manager_sees_only_their_own_reports(self):
        self.hours(self.emp, self.billable, date(2026, 3, 2), 8)
        self.hours(self.stranger, self.billable, date(2026, 3, 2), 8)
        self.login(self.mgr)
        resp = self.client.get(self.url, self.query)
        self.assertContains(resp, "Ops")
        self.assertNotContains(resp, "Eng")
        self.assertEqual(resp.context["util"]["total"]["hours"], 8)
        self.assertContains(self.client.get(reverse("dashboard")), self.url)

    def test_hr_sees_everyone_and_can_filter_by_department(self):
        self.hours(self.emp, self.billable, date(2026, 3, 2), 8)
        self.hours(self.stranger, self.billable, date(2026, 3, 2), 4)
        self.login(self.hr)
        self.assertEqual(self.client.get(self.url, self.query).context["util"]["total"]["hours"], 12)
        filtered = self.client.get(self.url, {**self.query, "department": self.eng.pk})
        self.assertEqual(filtered.context["util"]["total"]["hours"], 4)

    def test_department_outside_scope_is_ignored(self):
        self.login(self.mgr)
        resp = self.client.get(self.url, {**self.query, "department": self.eng.pk})
        self.assertEqual(resp.context["department"], "")

    def test_delegate_sees_the_delegators_reports(self):
        from datetime import timedelta
        from django.utils import timezone
        from people.models import ApprovalDelegation
        today = timezone.localdate()
        ApprovalDelegation.objects.create(delegator=self.mgr, delegate=self.hr_free(), start_date=today,
                                          end_date=today + timedelta(days=3))
        self.login("deputy")
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def hr_free(self):
        return employee("deputy", manager=self.boss)

    def test_empty_period_message(self):
        self.login(self.boss)  # manages mgr and stranger, who have no approved hours
        self.assertContains(self.client.get(self.url, self.query), "No approved timesheet hours")


class ExportTests(ReportsBase):
    def get(self, fmt, who=None, **params):
        self.login(who or self.hr)
        return self.client.get(reverse("reports:export", args=[fmt]), {**AccessTests.query, **params})

    def seed(self):
        self.hours(self.emp, self.billable, date(2026, 3, 2), 8)
        L.objects.create(employee=self.emp, leave_type=self.ann, kind=L.Kind.GRANT, days=5, effective_date=START)

    def test_csv_has_every_section_and_the_data(self):
        self.seed()
        resp = self.get("csv")
        self.assertEqual(resp["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("workforce-report-2026-03-02-to-2026-03-13.csv", resp["Content-Disposition"])
        text = resp.content.decode("utf-8-sig")
        for heading in ("Utilisation by department", "Hours by project", "Leave by type", "Leave by person"):
            self.assertIn(heading, text)
        self.assertIn("B1,Client work,Billable,1,8,100.0", text)

    def test_xlsx_opens_and_has_a_sheet_per_section(self):
        import io
        from openpyxl import load_workbook
        self.seed()
        wb = load_workbook(io.BytesIO(self.get("xlsx").content))
        self.assertEqual(wb.sheetnames, ["Utilisation by department", "Hours by project", "Leave by type", "Leave by person"])
        self.assertEqual(wb["Hours by project"]["E2"].value, 8)

    def test_pdf_is_a_pdf(self):
        self.seed()
        resp = self.get("pdf")
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF"))

    def test_unknown_format_is_404_and_plain_employee_403(self):
        self.assertEqual(self.get("docx").status_code, 404)
        self.assertEqual(self.get("csv", who=self.emp).status_code, 403)

    def test_manager_export_only_contains_their_reports(self):
        self.hours(self.stranger, self.billable, date(2026, 3, 2), 8)
        text = self.get("csv", who=self.mgr).content.decode("utf-8-sig")
        self.assertNotIn("Eng", text)
        self.assertNotIn("Stranger", text)

    def test_formula_text_is_neutralised(self):
        from reports import exports
        self.assertEqual(exports.safe("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(exports.safe("Thandi"), "Thandi")
        self.assertEqual(exports.safe(5), 5)

    def test_page_offers_downloads_that_keep_the_filters(self):
        self.login(self.hr)
        resp = self.client.get(reverse("reports:overview"), {**AccessTests.query, "department": self.ops.pk})
        self.assertContains(resp, "/reports/export/pdf/?start=2026-03-02")
        self.assertContains(resp, "department=")
