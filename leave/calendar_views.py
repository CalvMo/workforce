from datetime import date
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.utils import timezone

from django.shortcuts import render

from people.decorators import employee_required
from people.models import Department

from . import availability as av

PAGE_SIZE = 40


def parse_day(raw, default):
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        return default


@login_required
@employee_required
def calendar(request):
    emp, user, today = request.employee, request.user, timezone.localdate()
    view = request.GET.get("view") if request.GET.get("view") in ("week", "month") else "month"
    anchor = parse_day(request.GET.get("date"), today)
    start, end = av.period(view, anchor)
    f = av.clean_filters(emp, user, start, end, request.GET)

    people, entries = av.entries_for(emp, user, start, end, f, today)
    grid = av.build_grid(people, entries, start, end, today, away_only=f["away_only"], status=f["status"])
    page = Paginator(grid["rows"], PAGE_SIZE).get_page(request.GET.get("page"))

    def link(**over):
        params = {"view": view, "scope": f["scope"], "status": f["status"], "department": f["department"],
                  "employee": f["employee"], "away_only": "1" if f["away_only"] else ""}
        params.update({"date": anchor.isoformat(), **over})
        return "?" + urlencode({k: v for k, v in params.items() if v != ""})

    before, after = av.neighbours(start, end)
    base = av.visible_employees(emp, user, start, end, today)
    return render(request, "leave/calendar.html", {
        "view": view, "start": start, "end": end, "today": today, "anchor": anchor, "f": f,
        "days": grid["days"], "away_per_day": grid["away_per_day"], "page": page, "entries": entries,
        "total_people": len(grid["rows"]),
        "prev_link": link(date=before.isoformat(), page=""), "next_link": link(date=after.isoformat(), page=""),
        "today_link": link(date=today.isoformat(), page=""),
        "week_link": link(view="week", page=""), "month_link": link(view="month", page=""),
        "base_query": link(page=""),
        "scopes": av.scope_choices(user), "statuses": av.STATUS_CHOICES,
        "departments": Department.objects.filter(employees__in=base).distinct().order_by("name"),
        "people_options": base.order_by("user__last_name", "user__first_name"),
        "hr": av.is_hr(user),
    })
