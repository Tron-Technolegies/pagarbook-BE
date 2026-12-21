from rest_framework import serializers

from authentication.models import Staff
from devices.models import Device
from .models import Attendance
from .models import CompanyAttendanceSettings
from datetime import datetime, time, timedelta

from django.utils import timezone
from rest_framework import serializers

from attendance.utils import get_attendance_timezone

class AttendanceCreateSerializer(serializers.ModelSerializer):
    employee_id = serializers.PrimaryKeyRelatedField(
        queryset=Staff.objects.all(), source="employee"
    )
    device_id = serializers.PrimaryKeyRelatedField(
        queryset=Device.objects.all(), source="device",
        required=False, allow_null=True,
    )

    class Meta:
        model = Attendance
        fields = [
            "id", "employee_id", "device_id", "attendance_type",
            "source", "timestamp", "is_synced",
        ]

    def validate(self, data):
        user = self.context["request"].user
        staff = getattr(user, "staff", None)
        if staff is None:
            raise serializers.ValidationError({"non_field_errors": ["Staff record not found."]})
        company = staff.company
        employee = data["employee"]
        device = data.get("device")

        if employee.company_id != company.id:
            raise serializers.ValidationError(
                {"employee_id": "Employee does not belong to your company."}
            )
        if device and device.company_id != company.id:
            raise serializers.ValidationError(
                {"device_id": "Device does not belong to your company."}
            )
        return data


class AttendanceSerializer(serializers.ModelSerializer):
    employee_name = serializers.CharField(source="employee.full_name", read_only=True)
    device_name = serializers.CharField(source="device.name", read_only=True, default=None)

    class Meta:
        model = Attendance
        fields = [
            "id", "employee", "employee_name", "device", "device_name",
            "attendance_type", "source", "timestamp", "is_synced", "created_at",
        ]



class AttendanceUpdateSerializer(serializers.ModelSerializer):

    class Meta:
        model = Attendance
        fields = ["attendance_type", "timestamp"]

    def validate(self, attrs):
        instance = self.instance

        attendance_type = attrs.get(
            "attendance_type",
            instance.attendance_type
        )
        timestamp = attrs.get(
            "timestamp",
            instance.timestamp
        )

        # Reject future timestamps
        if timestamp > timezone.now() + timedelta(minutes=5):
            raise serializers.ValidationError({
                "timestamp": "Attendance time cannot be in the future."
            })

        # Determine the employee's local attendance date
        tz = get_attendance_timezone()
        local_day = timezone.localtime(
            timestamp, timezone=tz
        ).date()

        day_start = timezone.make_aware(
            datetime.combine(local_day, time.min),
            timezone=tz
        )

        next_day = local_day + timedelta(days=1)

        day_end = timezone.make_aware(
            datetime.combine(next_day, time.min),
            timezone=tz
        )

        # Fetch the employee's other attendance records
        records = list(
            Attendance.objects.filter(
                company=instance.company,
                employee=instance.employee,
                timestamp__gte=day_start,
                timestamp__lt=day_end,
            ).exclude(
                pk=instance.pk
            ).values_list(
                "attendance_type", "timestamp"
            )
        )

        # Include the proposed correction
        records.append((attendance_type, timestamp))

        records.sort(key=lambda item: item[1])

        # Validate the sequence: check_in -> check_out
        expected_type = "check_in"

        for record_type, record_time in records:

            if record_type != expected_type:
                raise serializers.ValidationError({
                    "attendance_type": (
                        "Invalid attendance sequence. "
                        "Check-in must come before check-out, "
                        "and each check-out must follow a check-in."
                    )
                })

            expected_type = (
                "check_out"
                if expected_type == "check_in"
                else "check_in"
            )

        return attrs




class CompanyAttendanceSettingsSerializer(serializers.ModelSerializer):

    company_name = serializers.CharField(
        source="company.name",
        read_only=True
    )

    class Meta:
        model = CompanyAttendanceSettings
        fields = [
            "id",
            "company",
            "company_name",
            "work_start_time",
            "work_end_time",
            "break_start_time",
            "break_end_time",
            "late_grace_minutes",
            "weekly_holiday",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "company",
            "company_name",
            "updated_at",
        ]

    def validate(self, data):
        instance = self.instance

        start = data.get(
            "work_start_time",
            instance.work_start_time if instance else None
        )
        end = data.get(
            "work_end_time",
            instance.work_end_time if instance else None
        )
        break_start = data.get(
            "break_start_time",
            instance.break_start_time if instance else None
        )
        break_end = data.get(
            "break_end_time",
            instance.break_end_time if instance else None
        )

        if start and end and start >= end:
            raise serializers.ValidationError(
                "Work end time must be after work start time."
            )

        if break_start and break_end:
            if not start <= break_start < break_end <= end:
                raise serializers.ValidationError(
                    "Break time must be within working hours."
                )

        return data
