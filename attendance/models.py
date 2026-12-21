from django.db import models

from authentication.models import Company, Staff
from devices.models import Device


class Attendance(models.Model):

    ATTENDANCE_TYPE_CHOICES = [
        ("check_in", "Check In"),
        ("check_out", "Check Out"),
    ]

    SOURCE_CHOICES = [
        ("face", "Face Recognition"),
        ("manual", "Manual"),
    ]

    company = models.ForeignKey(Company,on_delete=models.CASCADE,related_name="attendances",)
    employee = models.ForeignKey(Staff,on_delete=models.PROTECT,related_name="attendances",)
    device = models.ForeignKey(Device,on_delete=models.SET_NULL,null=True,blank=True,related_name="attendances",)

    attendance_type = models.CharField(max_length=20,choices=ATTENDANCE_TYPE_CHOICES,)
    source = models.CharField(max_length=20,choices=SOURCE_CHOICES,default="face",)
    timestamp = models.DateTimeField()
    is_synced = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    client_id = models.UUIDField(null=True, blank=True)

    class Meta:
        ordering = ["-timestamp"]
        constraints = [
            models.UniqueConstraint(
                fields=["device", "client_id"],
                condition=models.Q(client_id__isnull=False),
                name="unique_client_id_per_device",
            )
        ]

    def __str__(self):
        return f"{self.employee.full_name} - {self.attendance_type}"




from datetime import time
from django.core.exceptions import ValidationError


class CompanyAttendanceSettings(models.Model):

    WEEKDAY_CHOICES = [
        (0, "Monday"),
        (1, "Tuesday"),
        (2, "Wednesday"),
        (3, "Thursday"),
        (4, "Friday"),
        (5, "Saturday"),
        (6, "Sunday"),
    ]

    company = models.OneToOneField(
        Company,
        on_delete=models.CASCADE,
        related_name="attendance_settings"
    )

    work_start_time = models.TimeField(default=time(9, 30))
    work_end_time = models.TimeField(default=time(18, 0))

    break_start_time = models.TimeField(default=time(13, 0))
    break_end_time = models.TimeField(default=time(14, 0))

    late_grace_minutes = models.PositiveIntegerField(default=15)

    weekly_holiday = models.PositiveSmallIntegerField(
        choices=WEEKDAY_CHOICES,
        default=6
    )

    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        if self.work_start_time >= self.work_end_time:
            raise ValidationError(
                "Work end time must be after work start time."
            )

        if not (
            self.work_start_time <= self.break_start_time
            < self.break_end_time <= self.work_end_time
        ):
            raise ValidationError(
                "Break time must be within working hours."
            )

    @property
    def break_duration_minutes(self):
        start = self.break_start_time
        end = self.break_end_time

        return (
            end.hour * 60 + end.minute
            - start.hour * 60 - start.minute
        )

    @property
    def required_working_minutes(self):
        start = self.work_start_time
        end = self.work_end_time

        total = (
            end.hour * 60 + end.minute
            - start.hour * 60 - start.minute
        )

        return total - self.break_duration_minutes

    def __str__(self):
        return f"{self.company.name} - Attendance Settings"
