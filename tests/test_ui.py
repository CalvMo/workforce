from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from .factories import annual_leave, employee


class SidebarTests(TestCase):
    def setUp(self):
        self.mgr = employee("mgr")
        self.emp = employee("emp", manager=self.mgr)
        annual_leave()

    def login(self, username="emp"):
        self.client.login(username=username, password="pw12345!")

    def test_user_is_shown_top_right_not_in_the_sidebar(self):
        self.login()
        page = self.client.get(reverse("dashboard")).content.decode()
        top, sidebar = page.index('class="topbar-user"'), page.index('id="sidebar"')
        self.assertGreater(top, page.index("</aside>"))  # after the sidebar, i.e. in the top bar
        self.assertNotIn("Emp", page[sidebar:page.index("</aside>")])
        self.assertIn("Emp", page[top:page.index("</header>", top)])

    def test_signed_in_pages_have_a_sidebar_with_grouped_links(self):
        self.login()
        resp = self.client.get(reverse("dashboard"))
        self.assertContains(resp, 'id="sidebar"')
        for label in ["Home", "Timesheet", "History", "My leave", "Team leave", "Leave requests", "Timesheets", "Delegation"]:
            self.assertContains(resp, f"</svg>{label}</a>", msg_prefix=label)
        self.assertContains(resp, 'id="menu-toggle"')
        self.assertContains(resp, "Skip to content")

    def test_current_page_is_marked_for_assistive_tech(self):
        self.login()
        leave = self.client.get(reverse("leave:mine")).content.decode()
        self.assertEqual(leave.count('aria-current="page"'), 1)
        self.assertIn(f'href="{reverse("leave:mine")}" aria-current="page"', leave)

        review_group = self.client.get(reverse("timesheets:approvals")).content.decode()
        self.assertIn(f'href="{reverse("timesheets:approvals")}" aria-current="page"', review_group)

    def test_admin_links_only_for_those_allowed_to_see_them(self):
        self.login()
        plain = self.client.get(reverse("dashboard")).content.decode()
        self.assertNotIn("Administration", plain)
        self.assertNotIn(reverse("audit:log"), plain)
        self.assertNotIn(reverse("admin:index"), plain)

        self.emp.user.user_permissions.add(Permission.objects.get(codename="view_auditevent"))
        audit_only = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn("Administration", audit_only)
        self.assertIn(reverse("audit:log"), audit_only)
        self.assertNotIn(reverse("admin:index"), audit_only)

        self.emp.user.is_staff = True
        self.emp.user.save()
        staff = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("admin:index"), staff)

    def test_sign_in_page_has_no_sidebar(self):
        resp = self.client.get(reverse("login"))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'id="sidebar"')
        self.assertNotContains(resp, 'id="menu-toggle"')
        self.assertContains(resp, "Sign in")

    def test_stylesheet_is_served_and_linked(self):
        self.login()
        self.assertContains(self.client.get(reverse("dashboard")), "css/app.css")
