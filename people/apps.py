from django.apps import AppConfig


class PeopleConfig(AppConfig):
    name = "people"

    def ready(self):
        from django.db.models.signals import post_migrate

        post_migrate.connect(ensure_role_groups, sender=self)


# Permission-backed roles. Managers and delegates are derived from the org chart, not from groups.
ROLE_GROUPS = {
    "HR": [
        "leave.approve_any_leaverequest", "timesheets.approve_any_timesheet", "people.change_approvaldelegation",
    ],
    "Auditor": ["audit.view_auditevent"],
}


def ensure_role_groups(sender, **kwargs):
    """Create the HR and Auditor groups and make sure they carry their permissions (adds, never removes)."""
    from django.apps import apps as global_apps
    from django.contrib.auth.management import create_permissions
    from django.contrib.auth.models import Group, Permission

    # Permissions are created per app as post_migrate fires, so make sure they all exist first.
    for config in global_apps.get_app_configs():
        create_permissions(config, verbosity=0, using=kwargs.get("using", "default"))

    for name, perms in ROLE_GROUPS.items():
        group, _ = Group.objects.get_or_create(name=name)
        for dotted in perms:
            app_label, codename = dotted.split(".")
            perm = Permission.objects.filter(content_type__app_label=app_label, codename=codename).first()
            if perm:
                group.permissions.add(perm)
