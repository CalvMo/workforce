from rest_framework import serializers

from audit.feed import PRESENTATION
from audit.models import AuditEvent
from leave.models import LeaveRequest, LeaveType
from people.models import Employee
from people.roles import roles_for
from timesheets import services as ts_services
from timesheets.models import Project, Timesheet, TimesheetEntry


class EmployeeBriefSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="__str__", read_only=True)
    department = serializers.CharField(source="department.name", default=None, read_only=True)

    class Meta:
        model = Employee
        fields = ["id", "employee_number", "name", "department"]


class MeSerializer(EmployeeBriefSerializer):
    username = serializers.CharField(source="user.username", read_only=True)
    manager = EmployeeBriefSerializer(read_only=True)
    is_manager = serializers.BooleanField(read_only=True)
    roles = serializers.SerializerMethodField()

    class Meta(EmployeeBriefSerializer.Meta):
        fields = EmployeeBriefSerializer.Meta.fields + [
            "username", "manager", "is_manager", "roles", "start_date", "standard_hours_per_day",
        ]

    def get_roles(self, obj):
        return [r.key for r in roles_for(obj, self.context["request"].user)]


# ---------------------------------------------------------------- leave

class LeaveTypeSerializer(serializers.ModelSerializer):
    tracks_balance = serializers.BooleanField(read_only=True)

    class Meta:
        model = LeaveType
        fields = ["id", "code", "name", "accrual", "tracks_balance", "allow_negative", "requires_attachment"]


class BalanceSerializer(serializers.Serializer):
    leave_type = LeaveTypeSerializer()
    balance = serializers.DecimalField(max_digits=7, decimal_places=2)
    pending = serializers.DecimalField(max_digits=7, decimal_places=2)
    available = serializers.DecimalField(max_digits=7, decimal_places=2)


class LeaveRequestSerializer(serializers.ModelSerializer):
    employee = EmployeeBriefSerializer(read_only=True)
    leave_type = LeaveTypeSerializer(read_only=True)
    decided_by = serializers.CharField(source="decided_by.__str__", default=None, read_only=True)
    has_attachment = serializers.SerializerMethodField()

    class Meta:
        model = LeaveRequest
        fields = [
            "id", "employee", "leave_type", "start_date", "end_date", "start_half_day", "end_half_day",
            "days", "reason", "has_attachment", "status", "decided_by", "decided_at", "decision_comment",
            "created_at",
        ]
        read_only_fields = fields

    def get_has_attachment(self, obj):
        return bool(obj.attachment)


class LeaveRequestCreateSerializer(serializers.Serializer):
    leave_type = serializers.PrimaryKeyRelatedField(queryset=LeaveType.objects.all())
    start_date = serializers.DateField()
    end_date = serializers.DateField()
    start_half_day = serializers.BooleanField(default=False)
    end_half_day = serializers.BooleanField(default=False)
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    attachment = serializers.FileField(required=False)


class DecisionSerializer(serializers.Serializer):
    comment = serializers.CharField(required=False, allow_blank=True, default="")


class AvailabilityEntrySerializer(serializers.Serializer):
    request_id = serializers.IntegerField()
    employee = EmployeeBriefSerializer()
    leave_type = serializers.CharField(allow_null=True)
    status = serializers.CharField()
    start_date = serializers.DateField()
    end_date = serializers.DateField()
    days = serializers.DecimalField(max_digits=6, decimal_places=2)
    start_half_day = serializers.BooleanField()
    end_half_day = serializers.BooleanField()


# ---------------------------------------------------------------- timesheets

class ProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ["id", "code", "name", "client", "billable"]


class EntrySerializer(serializers.ModelSerializer):
    project_code = serializers.CharField(source="project.code", read_only=True)

    class Meta:
        model = TimesheetEntry
        fields = ["id", "project", "project_code", "date", "hours", "notes"]
        read_only_fields = fields


class TimesheetSerializer(serializers.ModelSerializer):
    employee = EmployeeBriefSerializer(read_only=True)
    week_end = serializers.DateField(read_only=True)
    total_hours = serializers.DecimalField(max_digits=7, decimal_places=2, read_only=True)
    expected_hours = serializers.SerializerMethodField()
    is_editable = serializers.BooleanField(read_only=True)
    decided_by = serializers.CharField(source="decided_by.__str__", default=None, read_only=True)
    entries = EntrySerializer(many=True, read_only=True)

    class Meta:
        model = Timesheet
        fields = [
            "id", "employee", "week_start", "week_end", "status", "is_editable", "total_hours",
            "expected_hours", "submitted_at", "decided_by", "decided_at", "decision_comment", "entries",
        ]
        read_only_fields = fields

    def get_expected_hours(self, obj):
        return str(ts_services.expected_hours(obj))


class EntryInputSerializer(serializers.Serializer):
    """One cell of the timesheet grid. Zero hours clears the cell."""

    project = serializers.PrimaryKeyRelatedField(queryset=Project.objects.filter(active=True))
    date = serializers.DateField()
    hours = serializers.DecimalField(max_digits=4, decimal_places=2, min_value=0)
    notes = serializers.CharField(required=False, allow_blank=True, default="", max_length=255)


class EntriesPayloadSerializer(serializers.Serializer):
    entries = EntryInputSerializer(many=True, allow_empty=False)


# ---------------------------------------------------------------- activity feed

class ActivitySerializer(serializers.ModelSerializer):
    label = serializers.CharField(source="get_action_display", read_only=True)
    group = serializers.SerializerMethodField()
    comment = serializers.CharField(source="details.comment", default="", read_only=True)

    class Meta:
        model = AuditEvent
        fields = [
            "id", "created_at", "action", "label", "group", "summary", "actor_name", "subject_name",
            "on_behalf_of_name", "basis", "comment",
        ]
        read_only_fields = fields

    def get_group(self, obj):
        return PRESENTATION.get(obj.action, ("", ""))[0]
