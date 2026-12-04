from datetime import date

from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import FileResponse, Http404
from django.db.models import Q
from django.utils import timezone
from rest_framework import mixins, status, viewsets
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from audit import feed
from leave import availability
from leave import services as leave_services
from leave.models import LeaveRequest, LeaveType
from people.permissions import approvable_by
from timesheets import services as ts_services
from timesheets.models import Project, Timesheet, TimesheetEntry

from . import serializers as s
from .permissions import IsEmployee


# ---------------------------------------------------------------- authentication

class TokenView(ObtainAuthToken):
    """POST username and password for a token. DELETE (with the token) revokes it."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def post(self, request, *args, **kwargs):
        serializer = self.serializer_class(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        token, _ = Token.objects.get_or_create(user=serializer.validated_data["user"])
        return Response({"token": token.key})

    def delete(self, request, *args, **kwargs):
        # Throttling and auth are per-view; revoking needs a valid token.
        from rest_framework.authentication import TokenAuthentication

        auth = TokenAuthentication().authenticate(request)
        if auth is None:
            return Response({"detail": "Authentication credentials were not provided."}, status=401)
        auth[1].delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    permission_classes = [IsEmployee]

    def get(self, request):
        return Response(s.MeSerializer(request.employee, context={"request": request}).data)


# ---------------------------------------------------------------- leave

class LeaveTypeViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated]
    serializer_class = s.LeaveTypeSerializer
    queryset = LeaveType.objects.filter(active=True)


class BalanceView(APIView):
    """Balance, days awaiting approval and what is still available, per leave type."""

    permission_classes = [IsEmployee]

    def get(self, request):
        rows = leave_services.balance_summary(request.employee)
        return Response(s.BalanceSerializer(rows, many=True).data)


class AvailabilityView(APIView):
    """
    Who is away between ?start= and ?end= (default: this month, at most 100 days).
    Filters: ?scope=me|team, ?employee=<id>, ?department=<id>, ?status=approved|taken|pending.
    The viewer sees only the people the web calendar shows them, and `leave_type` is null where the
    web calendar would show "Away".
    """

    permission_classes = [IsEmployee]

    def get(self, request):
        today = timezone.localdate()
        try:
            start = date.fromisoformat(request.query_params["start"]) if "start" in request.query_params else today.replace(day=1)
            end = date.fromisoformat(request.query_params["end"]) if "end" in request.query_params else availability.period("month", start)[1]
        except ValueError:
            raise ValidationError("start and end must look like 2026-12-01.")
        if end < start:
            raise ValidationError("end cannot be before start.")
        if (end - start).days >= availability.MAX_DAYS:
            raise ValidationError(f"Ask for at most {availability.MAX_DAYS} days at a time.")
        f = availability.clean_filters(request.employee, request.user, start, end, request.query_params)
        people, entries = availability.entries_for(request.employee, request.user, start, end, f, today)
        return Response({
            "start": start, "end": end,
            "people": s.EmployeeBriefSerializer(people, many=True).data,
            "entries": s.AvailabilityEntrySerializer(entries, many=True).data,
        })


class LeaveRequestViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
                          viewsets.GenericViewSet):
    """
    list:     your own requests (default) or, with ?scope=approvals, the requests you may decide on.
              Filter by ?status=pending|approved|rejected|cancelled.
    create:   submit a request (JSON or multipart when attaching a document).
    approve / reject / cancel: act on a request you can see; the same rules as the web app apply.
    """

    permission_classes = [IsEmployee]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    serializer_class = s.LeaveRequestSerializer

    def _base(self):
        return LeaveRequest.objects.select_related("employee__user", "employee__department", "leave_type", "decided_by__user")

    def _approvable(self):
        return approvable_by(self._base(), self.request.employee, self.request.user, perm=leave_services.APPROVE_PERM)

    def get_queryset(self):
        emp = self.request.employee
        if self.action == "list":
            qs = self._approvable() if self.request.query_params.get("scope") == "approvals" else self._base().filter(employee=emp)
            wanted = self.request.query_params.get("status")
            if wanted in LeaveRequest.Status.values:
                qs = qs.filter(status=wanted)
            return qs
        own, deciding = self._base().filter(employee=emp), self._approvable()
        return self._base().filter(Q(pk__in=own.values("pk")) | Q(pk__in=deciding.values("pk")))

    def create(self, request, *args, **kwargs):
        form = s.LeaveRequestCreateSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        req = leave_services.submit_request(request.employee, **form.validated_data)
        return Response(self.get_serializer(req).data, status=status.HTTP_201_CREATED)

    def _decide(self, request, fn):
        req = self.get_object()
        form = s.DecisionSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        req = fn(req, request.employee, comment=form.validated_data["comment"], user=request.user)
        return Response(self.get_serializer(req).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        return self._decide(request, leave_services.approve_request)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        return self._decide(request, leave_services.reject_request)

    @action(detail=True, methods=["get"])
    def attachment(self, request, pk=None):
        """Download the supporting document. Same audience as the web app: the employee and their approvers."""
        req = self.get_object()
        if not req.attachment:
            raise Http404("This request has no attachment.")
        return FileResponse(req.attachment.open("rb"), as_attachment=True, filename=req.attachment.name.rsplit("/", 1)[-1])

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        req = leave_services.cancel_request(self.get_object(), request.employee, user=request.user)
        return Response(self.get_serializer(req).data)


# ---------------------------------------------------------------- timesheets

class ProjectViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated]
    serializer_class = s.ProjectSerializer
    queryset = Project.objects.filter(active=True)


class TimesheetViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """
    list:     your timesheets, or with ?scope=approvals the submitted ones you may decide on.
    week:     GET ?date=YYYY-MM-DD returns (and creates if needed) your timesheet for that week.
    entries:  PUT {"entries": [{project, date, hours, notes}]} saves cells; hours 0 clears one.
    submit / approve / reject: workflow actions, with the web app's rules.
    """

    permission_classes = [IsEmployee]
    serializer_class = s.TimesheetSerializer

    def _base(self):
        return Timesheet.objects.select_related("employee__user", "employee__department", "decided_by__user").prefetch_related("entries__project")

    def _approvable(self):
        return approvable_by(self._base(), self.request.employee, self.request.user, perm=ts_services.APPROVE_PERM)

    def get_queryset(self):
        emp = self.request.employee
        if self.action == "list":
            if self.request.query_params.get("scope") == "approvals":
                return self._approvable().filter(status=Timesheet.Status.SUBMITTED)
            qs = self._base().filter(employee=emp)
            wanted = self.request.query_params.get("status")
            return qs.filter(status=wanted) if wanted in Timesheet.Status.values else qs
        own, deciding = self._base().filter(employee=emp), self._approvable()
        return self._base().filter(Q(pk__in=own.values("pk")) | Q(pk__in=deciding.values("pk")))

    @action(detail=False, methods=["get"])
    def week(self, request):
        raw = request.query_params.get("date")
        try:
            day = date.fromisoformat(raw) if raw else timezone.localdate()
        except ValueError:
            raise ValidationError("date must look like 2026-12-01.")
        ts = ts_services.get_or_create_week(request.employee, day)
        return Response(self.get_serializer(self._base().get(pk=ts.pk)).data)

    @action(detail=True, methods=["put"])
    def entries(self, request, pk=None):
        ts = self.get_object()
        if ts.employee_id != request.employee.pk:
            return Response({"detail": "You can only edit your own timesheet."}, status=403)
        if not ts.is_editable:
            raise ValidationError("This timesheet is locked.")
        payload = s.EntriesPayloadSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        with transaction.atomic():
            for cell in payload.validated_data["entries"]:
                if cell["hours"] == 0:
                    TimesheetEntry.objects.filter(timesheet=ts, project=cell["project"], date=cell["date"]).delete()
                else:
                    ts_services.save_entry(
                        ts, project=cell["project"], entry_date=cell["date"], hours=cell["hours"], notes=cell["notes"],
                    )
        return Response(self.get_serializer(self._base().get(pk=ts.pk)).data)

    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        ts = ts_services.submit_timesheet(self.get_object(), request.employee)
        return Response(self.get_serializer(self._base().get(pk=ts.pk)).data)

    def _decide(self, request, approve):
        form = s.DecisionSerializer(data=request.data)
        form.is_valid(raise_exception=True)
        ts = ts_services.decide_timesheet(
            self.get_object(), request.employee, approve, comment=form.validated_data["comment"], user=request.user,
        )
        return Response(self.get_serializer(self._base().get(pk=ts.pk)).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        return self._decide(request, True)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        return self._decide(request, False)


# ---------------------------------------------------------------- activity feed

class ActivityViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """
    Newest-first events that concern you or the people you approve for.
    Filter with ?type=leave|timesheet|delegation and ?scope=mine|team (everyone, for audit viewers).
    """

    permission_classes = [IsEmployee]
    serializer_class = s.ActivitySerializer

    def get_queryset(self):
        scope = self.request.query_params.get("scope", "")
        group = self.request.query_params.get("type", "")
        return feed.feed_for(self.request.employee, self.request.user, scope=scope, group=group)
