from datetime import datetime, time, timedelta
import zoneinfo

from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_date

from attendance.models import Attendance
from authentication.models import Staff
from attendance.models import Attendance, CompanyAttendanceSettings


def get_attendance_timezone():
    tz_name = getattr(settings, "ATTENDANCE_TIME_ZONE", getattr(settings, "TIME_ZONE", "Asia/Kolkata"))
    try:
        return zoneinfo.ZoneInfo(tz_name)
    except Exception:
        return timezone.get_current_timezone()


def parse_day(value):
    if not value:
        tz = get_attendance_timezone()
        return timezone.localtime(timezone.now(), timezone=tz).date()
    d = parse_date(value)
    if not d:
        raise ValueError("Invalid date. Use YYYY-MM-DD.")
    return d


def parse_range(params, default_days=1):
    """(start, end) from ?date= or ?from=&to=; defaults to the last N days. End is capped at today."""
    tz = get_attendance_timezone()
    today = timezone.localtime(timezone.now(), timezone=tz).date()

    if params.get("date"):
        start = end = parse_day(params["date"])
    elif params.get("from") or params.get("to"):
        start, end = parse_date(params.get("from", "")), parse_date(params.get("to", ""))
        if not start or not end:
            raise ValueError("Both 'from' and 'to' are required (YYYY-MM-DD).")
        if start > end:
            raise ValueError("'from' must not be after 'to'.")
    else:
        start, end = today - timedelta(days=default_days - 1), today

    end = min(end, today)
    if start > end:
        raise ValueError("The selected period is in the future.")
    return start, end



def get_company_schedule(company):
    """
    Get attendance settings for the company.
    Use defaults if the company has no settings record.
    """
    if company is None:
        return None

    return CompanyAttendanceSettings.objects.filter(
        company=company
    ).first()


def is_weekly_holiday(day, company=None):
    schedule = get_company_schedule(company)

    weekly_holiday = (
        schedule.weekly_holiday if schedule
        else 6
    )

    return day.weekday() == weekly_holiday



def late_threshold(day, company=None):
    if company:
        schedule = getattr(
            company,
            "attendance_settings",
            None
        )
    else:
        schedule = None

    work_start = (
        schedule.work_start_time
        if schedule
        else getattr(settings, "WORK_START_TIME", time(9, 30))
    )

    grace_minutes = (
        schedule.late_grace_minutes
        if schedule
        else getattr(settings, "LATE_GRACE_MINUTES", 15)
    )

    naive = datetime.combine(day, work_start) + timedelta(
        minutes=grace_minutes
    )

    tz = get_attendance_timezone()

    return timezone.make_aware(naive, timezone=tz)




def active_staff(company, department=None):
    qs = Staff.objects.filter(company=company, is_active=True)
    if department:
        qs = qs.filter(department__iexact=department)
    return qs


def company_records(company, start, end, department=None, active_only=False):
    qs = Attendance.objects.filter(
        company=company, timestamp__date__range=(start, end)
    ).select_related("device")
    if active_only:
        qs = qs.filter(employee__is_active=True)
    if department:
        qs = qs.filter(employee__department__iexact=department)
    return qs


def device_info(device):
    if not device:
        return None
    return {"name": device.name, "device_id": device.device_id, "location": device.location}


def build_day_map(records):
    """{(employee_id, local_date): first/last check-in/out with their devices}"""
    result = {}
    tz = get_attendance_timezone()
    for r in records.order_by("timestamp"):
        key = (r.employee_id, timezone.localtime(r.timestamp, timezone=tz).date())
        e = result.setdefault(
            key, {"first_in": None, "last_out": None, "in_device": None, "out_device": None}
        )
        if r.attendance_type == "check_in" and e["first_in"] is None:
            e["first_in"], e["in_device"] = r.timestamp, r.device
        elif r.attendance_type == "check_out":
            e["last_out"], e["out_device"] = r.timestamp, r.device
    return result


EMPTY = {"first_in": None, "last_out": None, "in_device": None, "out_device": None}



def get_approved_leaves_map(company, start, end):
    """
    Returns:
    {
        (employee_id, date): duration
    }
    Only approved leave requests are included.
    """
    try:
        from leave_management.models import LeaveRequest

        leaves = LeaveRequest.objects.filter(
            company=company,
            status="approved",
            start_date__lte=end,
            end_date__gte=start,
        ).values(
            "employee_id",
            "start_date",
            "end_date",
            "duration",
        )

        leave_map = {}

        for leave in leaves:
            current = max(leave["start_date"], start)
            last = min(leave["end_date"], end)

            while current <= last:
                leave_map[
                    (leave["employee_id"], current)
                ] = leave["duration"]

                current += timedelta(days=1)

        return leave_map

    except ImportError:
        return {}










def day_status(first_in, day, leave_info=None, company=None):

    # Actual attendance takes priority over leave.
    if first_in is not None:
        threshold = late_threshold(day, company)

        return (
            "late"
            if first_in > threshold
            else "present"
        )

    # Approved leave
    if leave_info == "first_half":
        return "half_day_leave"

    if leave_info == "second_half":
        return "half_day_leave"

    if leave_info == "full_day":
        return "on_leave"

    # Weekly holiday
    if is_weekly_holiday(day, company):
        return "holiday"

    return "absent"







def hours_worked(first_in, last_out, company=None):
    if not first_in or not last_out or last_out <= first_in:
        return None

    tz = get_attendance_timezone()

    schedule = get_company_schedule(company)

    break_start_time = (
        schedule.break_start_time if schedule
        else time(13, 0)
    )

    break_end_time = (
        schedule.break_end_time if schedule
        else time(14, 0)
    )

    local_date = timezone.localtime(
        first_in, timezone=tz
    ).date()

    break_start = timezone.make_aware(
        datetime.combine(local_date, break_start_time),
        timezone=tz
    )

    break_end = timezone.make_aware(
        datetime.combine(local_date, break_end_time),
        timezone=tz
    )

    # Calculate actual overlap with lunch break
    overlap_start = max(first_in, break_start)
    overlap_end = min(last_out, break_end)

    break_seconds = max(
        0,
        (overlap_end - overlap_start).total_seconds()
    )

    total_seconds = (
        last_out - first_in
    ).total_seconds()

    worked_seconds = max(
        0,
        total_seconds - break_seconds
    )

    return round(worked_seconds / 3600, 2)



def iso(dt):
    tz = get_attendance_timezone()
    return timezone.localtime(dt, timezone=tz).isoformat() if dt else None




def day_row(v, day, leave_info=None, company=None):
    metrics = attendance_time_metrics(
        v["first_in"],
        v["last_out"],
        day,
        company
    )

    return {
        "status": day_status(
            v["first_in"],
            day,
            leave_info=leave_info,
            company=company
        ),
        "first_check_in": iso(v["first_in"]),
        "check_in_device": device_info(v["in_device"]),
        "last_check_out": iso(v["last_out"]),
        "check_out_device": device_info(v["out_device"]),
        "hours_worked": hours_worked(
            v["first_in"],
            v["last_out"],
            company=company
        ),
        **metrics,
    }




def attendance_time_metrics(first_in, last_out, day, company=None):
    schedule = get_company_schedule(company)

    work_end = (
        schedule.work_end_time if schedule
        else time(18, 0)
    )

    if not first_in or not last_out:
        return {
            "early_departure": False,
            "early_departure_minutes": 0,
            "overtime": False,
            "overtime_minutes": 0,
        }

    tz = get_attendance_timezone()

    scheduled_end = timezone.make_aware(
        datetime.combine(day, work_end),
        timezone=tz
    )

    early_minutes = 0
    overtime_minutes = 0

    if last_out < scheduled_end:
        early_minutes = int(
            (scheduled_end - last_out).total_seconds() // 60
        )

    elif last_out > scheduled_end:
        overtime_minutes = int(
            (last_out - scheduled_end).total_seconds() // 60
        )

    return {
        "early_departure": early_minutes > 0,
        "early_departure_minutes": early_minutes,
        "overtime": overtime_minutes > 0,
        "overtime_minutes": overtime_minutes,
    }

