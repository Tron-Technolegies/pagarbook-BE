from django.contrib import admin

from .models import Attendance
from .models import Attendance, CompanyAttendanceSettings


@admin.register(Attendance)
class AttendanceAdmin(admin.ModelAdmin):
    list_display = (
        "employee", "company", "attendance_type", "source",
        "timestamp", "is_synced", "device",
    )
    list_filter = ("attendance_type", "source", "is_synced", "company")
    search_fields = ("employee__full_name", "employee__employee_code")
    ordering = ("-timestamp",)
    date_hierarchy = "timestamp"
    raw_id_fields = ("employee", "company", "device")
    readonly_fields = ("created_at", "client_id")


@admin.register(CompanyAttendanceSettings)
class CompanyAttendanceSettingsAdmin(admin.ModelAdmin):

    list_display = (
        "company",
        "work_start_time",
        "work_end_time",
        "break_start_time",
        "break_end_time",
        "late_grace_minutes",
        "weekly_holiday",
    )

    search_fields = ("company__name",)

    list_filter = ("weekly_holiday",)

