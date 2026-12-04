from django.contrib.auth.models import Permission
from django.contrib.staticfiles import finders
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
        self.assertLess(top, sidebar)  # in the top bar, which comes before the sidebar
        self.assertNotIn("Emp", page[sidebar:page.index("</aside>")])
        self.assertIn("Emp", page[top:page.index("</header>", top)])

    def test_signed_in_pages_have_a_sidebar_with_grouped_links(self):
        self.login()
        resp = self.client.get(reverse("dashboard"))
        self.assertContains(resp, 'id="sidebar"')
        for label in ["Home", "Timesheet", "History", "My leave", "Availability", "Leave requests", "Timesheets", "Delegation"]:
            self.assertContains(resp, f"</svg>{label}</a>", msg_prefix=label)
        self.assertContains(resp, "Skip to content")

    def test_app_name_and_logo_lead_the_top_bar_and_the_hamburger_starts_the_sidebar(self):
        self.login()
        page = self.client.get(reverse("dashboard")).content.decode()
        sidebar_html = page[page.index('id="sidebar"'):page.index("</aside>")]
        header_html = page[page.index('<header class="topbar">'):page.index("</header>")]

        # The hamburger is the first control in the sidebar, ahead of the nav links.
        self.assertIn("data-menu-toggle", sidebar_html)
        self.assertLess(sidebar_html.index("data-menu-toggle"), sidebar_html.index("side-nav"))
        self.assertNotIn("topbar-brand", sidebar_html)

        # The app name with its logo is pinned in the full-width top bar, ahead of the sidebar.
        self.assertIn('class="topbar-brand"', header_html)
        self.assertIn("img/logo.png", header_html)
        self.assertIn("<span>Workforce</span>", header_html)
        self.assertLess(page.index('<header class="topbar">'), page.index('id="sidebar"'))
        self.assertNotIn("menu-btn", header_html)  # the menu button sits below the header, not in it
        self.assertIn('class="content-bar"', page)  # a second one reopens a hidden sidebar
        self.assertEqual(page.count('<button type="button" class="menu-btn"'), 2)  # one per place

    def test_logo_is_served_and_used_as_the_favicon(self):
        self.login()
        page = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('rel="icon"', page)
        self.assertIn("img/logo.png", page.split("</head>")[0])
        self.assertIsNotNone(finders.find("img/logo.png"))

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
        self.assertNotContains(resp, "<button type=\"button\" class=\"menu-btn\"")
        self.assertContains(resp, "img/logo.png")  # the logo still shows when signed out
        self.assertContains(resp, "Sign in")

    def test_theme_toggle_is_offered_and_css_honours_the_override(self):
        self.login()
        page = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('id="theme-toggle"', page)
        self.assertIn("workforce.theme", page)
        css = open(finders.find("css/app.css"), encoding="utf-8").read()
        self.assertIn(':root[data-theme="dark"]', css)
        self.assertIn(':root:not([data-theme="light"])', css)
        # signed-out pages can switch theme too
        self.client.logout()
        self.assertContains(self.client.get(reverse("login")), 'id="theme-toggle"')

    def test_stylesheet_is_served_and_linked(self):
        self.login()
        self.assertContains(self.client.get(reverse("dashboard")), "css/app.css")
