from itertools import groupby

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.utils import timezone

from django.shortcuts import render

from people.decorators import employee_required

from . import feed


def day_label(day, today):
    delta = (today - day).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Yesterday"
    return day.strftime("%A, %d %B %Y")


def clean_filters(request, user):
    scope = request.GET.get("scope", "")
    group = request.GET.get("type", "")
    return (scope if scope in dict(feed.scopes_for(user)) else ""), (group if group in dict(feed.GROUPS) else "")


@login_required
@employee_required
def activity(request):
    scope, group = clean_filters(request, request.user)
    page = Paginator(feed.feed_for(request.employee, request.user, scope=scope, group=group), 30).get_page(
        request.GET.get("page")
    )
    today = timezone.localdate()
    days = [
        (day_label(day, today), [(e, feed.tone(e.action)) for e in items])
        for day, items in groupby(page, key=lambda e: timezone.localtime(e.created_at).date())
    ]
    return render(request, "audit/activity.html", {
        "days": days, "page": page, "scope": scope, "group": group,
        "scopes": feed.scopes_for(request.user), "groups": feed.GROUPS,
    })
