from collections import defaultdict
from datetime import timedelta

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from .models import Attendance, CompanyAttendanceSettings
from django.utils.dateparse import parse_date
from .serializers import (
    AttendanceCreateSerializer,
    AttendanceSerializer,
    AttendanceUpdateSerializer,
    CompanyAttendanceSettingsSerializer,
)


from attendance.utils import (
    EMPTY,
    active_staff,
    build_day_map,
    company_records,
    day_row,
    day_status,
    is_weekly_holiday,
    get_attendance_timezone,
    parse_day,
    parse_range,
    get_approved_leaves_map,
)

from authentication.models import Staff
from authentication.utils import company_or_error, is_management_user

from .models import Attendance
from .serializers import (
    AttendanceCreateSerializer,
    AttendanceSerializer,
    AttendanceUpdateSerializer,
)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def add_attendance(request):
    company, err = company_or_error(request)
    if err:
        return err

    serializer = AttendanceCreateSerializer(
        data=request.data, context={"request": request}
    )
    serializer.is_valid(raise_exception=True)

    if not is_management_user(request.user):
        employee = serializer.validated_data.get("employee")
        if employee is None or employee.pk != request.user.staff.pk:
            return Response(
                {"message": "Permission denied. You can only record attendance for yourself."},
                status=status.HTTP_403_FORBIDDEN,
            )

    # Cooldown guard: reject same attendance_type within the cooldown window
    employee = serializer.validated_data["employee"]
    att_type = serializer.validated_data["attendance_type"]
    timestamp = serializer.validated_data.get("timestamp") or timezone.now()
    cooldown_seconds = getattr(settings, "ATTENDANCE_COOLDOWN_SECONDS", 300)
    cooldown_delta = timedelta(seconds=cooldown_seconds)
    recent = Attendance.objects.filter(
        company=company,
        employee=employee,
        attendance_type=att_type,
        timestamp__range=(timestamp - cooldown_delta, timestamp + cooldown_delta),
    ).exists()
    if recent:
        return Response(
            {"message": f"Duplicate {att_type}: an identical record already exists within the cooldown window."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    attendance = serializer.save(company=company)
    return Response(AttendanceSerializer(attendance).data, status=status.HTTP_201_CREATED)




@api_view(["GET"])
@permission_classes([IsAuthenticated])
def view_attendance(request):
    company, err = company_or_error(request)
    if err:
        return err

    params = request.query_params

    qs = (
        Attendance.objects.filter(company=company)
        .select_related("employee", "device")
    )

    # Employee access restriction
    if not is_management_user(request.user):
        staff = getattr(request.user, "staff", None)

        if not staff:
            return Response(
                {"message": "Staff record not found."},
                status=status.HTTP_403_FORBIDDEN
            )

        requested_emp_id = params.get("employee_id")

        if requested_emp_id:
            try:
                if int(requested_emp_id) != staff.id:
                    return _bad("You can only view your own attendance.")
            except ValueError:
                return _bad("Invalid employee_id.")

        qs = qs.filter(employee=staff)

    else:
        employee_id = params.get("employee_id")

        if employee_id:
            if not employee_id.isdigit():
                return _bad("Invalid employee_id.")

            qs = qs.filter(employee_id=int(employee_id))

        department = params.get("department")

        if department:
            qs = qs.filter(
                employee__department__iexact=department
            )

    # Device filter
    device_id = params.get("device_id")

    if device_id:
        if not device_id.isdigit():
            return _bad("Invalid device_id.")

        qs = qs.filter(device_id=int(device_id))

    # Attendance type filter
    attendance_type = params.get("attendance_type")

    if attendance_type:
        if attendance_type not in ["check_in", "check_out"]:
            return _bad("Invalid attendance_type.")

        qs = qs.filter(attendance_type=attendance_type)

    # Date filters
    date_value = params.get("date")
    from_value = params.get("from")
    to_value = params.get("to")

    if date_value and (from_value or to_value):
        return _bad("Use either date or from/to, not both.")

    if date_value:
        selected_date = parse_date(date_value)

        if not selected_date:
            return _bad("Invalid date. Use YYYY-MM-DD.")

        qs = qs.filter(timestamp__date=selected_date)

    elif from_value or to_value:
        if not from_value or not to_value:
            return _bad("Both from and to dates are required.")

        start = parse_date(from_value)
        end = parse_date(to_value)

        if not start or not end:
            return _bad("Invalid date format. Use YYYY-MM-DD.")

        if start > end:
            return _bad("'from' date cannot be after 'to' date.")

        qs = qs.filter(
            timestamp__date__range=(start, end)
        )

    return Response(
        AttendanceSerializer(qs.order_by("-timestamp"), many=True).data
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def single_view_attendance(request, id):
    company, err = company_or_error(request)
    if err:
        return err

    attendance = get_object_or_404(Attendance, id=id, company=company)

    if not is_management_user(request.user):
        staff = getattr(request.user, "staff", None)
        if attendance.employee_id != staff.id:
            return Response(
                {"message": "Permission denied. You can only view your own attendance records."},
                status=status.HTTP_403_FORBIDDEN,
            )

    return Response(AttendanceSerializer(attendance).data)



@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
def update_attendance(request, id):

    company, err = company_or_error(request)

    if err:
        return err

    if not is_management_user(request.user):
        return Response(
            {"message": "Permission denied. Management access required."},
            status=status.HTTP_403_FORBIDDEN
        )

    attendance = get_object_or_404(
        Attendance,
        id=id,
        company=company
    )

    serializer = AttendanceUpdateSerializer(
        attendance,
        data=request.data,
        partial=True
    )

    serializer.is_valid(raise_exception=True)

    serializer.save(source="manual")

    return Response({
        "message": "Attendance corrected successfully.",
        "attendance": AttendanceSerializer(
            attendance
        ).data
    }, status=status.HTTP_200_OK)




@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def delete_attendance(request, id):
    company, err = company_or_error(request)
    if err:
        return err

    if not is_management_user(request.user):
        return Response({"message": "Permission denied. Management access required."}, status=403)

    attendance = get_object_or_404(Attendance, id=id, company=company)
    attendance.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


def _bad(msg):
    return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)


# 1. Attendance Summary

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def attendance_summary(request):
    company, err = company_or_error(request)
    if err:
        return err

    if not is_management_user(request.user):
        return Response(
            {"message": "Permission denied. Management access required."},
            status=status.HTTP_403_FORBIDDEN,
        )

    department = request.query_params.get("department")

    try:
        start, end = parse_range(request.query_params)
    except ValueError as e:
        return _bad(str(e))

    days = (end - start).days + 1

    staff = list(
        active_staff(company, department).values("id", "department")
    )

    dept_of = {
        s["id"]: s["department"] or "Unassigned"
        for s in staff
    }

    staff_ids = set(dept_of.keys())

    records = company_records(
        company, start, end, department, active_only=True
    )

    day_map = build_day_map(records)
    
    leave_map = get_approved_leaves_map(company, start, end)

    counts = {
        "present": 0,
        "late": 0,
        "absent": 0,
        "holiday": 0,
        "on_leave": 0,
        "half_day_leave": 0,
    }

    by_dept = defaultdict(lambda: {
        "present": 0,
        "late": 0,
        "absent": 0,
        "holiday": 0,
        "on_leave": 0,
        "half_day_leave": 0,
    })

    working_days = 0
    weekly_holidays = 0

    
    total_working_hours = 0
    total_overtime_minutes = 0
    total_early_departure_minutes = 0

    overtime_days = 0
    early_departure_days = 0

    current = start

    while current <= end:

        if is_weekly_holiday(current, company):
            weekly_holidays += 1
        else:
            working_days += 1

        for emp_id in staff_ids:

            attendance = day_map.get((emp_id, current), EMPTY)

            row = day_row(
                attendance,
                current,
                leave_info=leave_map.get((emp_id, current)),
                company=company
            )

            status_value = row["status"]
            department_name = dept_of.get(
                emp_id, "Unassigned"
            )

            counts[status_value] += 1
            by_dept[department_name][status_value] += 1

            if row["hours_worked"] is not None:
                total_working_hours += row["hours_worked"]

            total_overtime_minutes += row["overtime_minutes"]
            total_early_departure_minutes += row["early_departure_minutes"]

            if row["overtime"]:
                overtime_days += 1

            if row["early_departure"]:
                early_departure_days += 1

        current += timedelta(days=1)


    dept_staff_count = defaultdict(int)

    for dept in dept_of.values():
        dept_staff_count[dept] += 1

    departments = []

    for name, employee_count in dept_staff_count.items():

        dept_counts = by_dept[name]

        departments.append({
            "department": name,
            "employees": employee_count,
            "present": (
                dept_counts["present"] + dept_counts["late"]
            ),
            "on_time": dept_counts["present"],
            "late": dept_counts["late"],
            "absent": dept_counts["absent"],
            "holiday": dept_counts["holiday"],
            "on_leave": dept_counts["on_leave"],
            "half_day_leave": dept_counts["half_day_leave"],
        })

    return Response({
        "from": start,
        "to": end,
        "days": days,
        "working_days": working_days,
        "weekly_holidays": weekly_holidays,
        "total_employees": len(staff),

        "present": counts["present"] + counts["late"],
        "on_time": counts["present"],
        "late": counts["late"],
        "absent": counts["absent"],
        "holiday": counts["holiday"],

        "total_check_ins": records.filter(
            attendance_type="check_in"
        ).count(),

        "total_check_outs": records.filter(
            attendance_type="check_out"
        ).count(),
        "total_working_hours": round(total_working_hours, 2),

        "overtime_days": overtime_days,
        "total_overtime_minutes": total_overtime_minutes,

        "early_departure_days": early_departure_days,
        "total_early_departure_minutes": total_early_departure_minutes,
        "on_leave": counts["on_leave"],
        "half_day_leave": counts["half_day_leave"],

        "by_department": sorted(
            departments,
            key=lambda d: d["department"]
        ),
    })


# 2. Employee Attendance Report

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def employee_attendance_report(request, id):
    company, err = company_or_error(request)

    if err:
        return err

    employee = get_object_or_404(
        Staff,
        id=id,
        company=company
    )

    if not is_management_user(request.user):
        staff = getattr(request.user, "staff", None)

        if not staff or employee.id != staff.id:
            return Response(
                {
                    "message": "Permission denied. You can only view your own attendance report."
                },
                status=status.HTTP_403_FORBIDDEN,
            )

    try:
        start, end = parse_range(
            request.query_params,
            default_days=30
        )
    except ValueError as e:
        return _bad(str(e))

    day_map = build_day_map(
        company_records(company, start, end).filter(
            employee=employee
        )
    )
    leave_map = get_approved_leaves_map(company, start, end)

    rows = []

    counts = {
        "present": 0,
        "late": 0,
        "absent": 0,
        "holiday": 0,
        "on_leave": 0,
        "half_day_leave": 0,
    }

    day = start

    while day <= end:


        row = day_row(
            day_map.get((employee.id, day), EMPTY),
            day,
            leave_info=leave_map.get((employee.id, day)),
            company=company
        )
        counts[row["status"]] += 1

        rows.append({
            "date": day,
            **row
        })

        day += timedelta(days=1)

    worked = [
        r["hours_worked"]
        for r in rows
        if r["hours_worked"] is not None
    ]

    total_overtime_minutes = sum(
        row["overtime_minutes"] for row in rows
    )

    total_early_departure_minutes = sum(
        row["early_departure_minutes"] for row in rows
    )

    overtime_days = sum(
        1 for row in rows if row["overtime"]
    )

    early_departure_days = sum(
        1 for row in rows if row["early_departure"]
    )


    return Response({
        "employee": {
            "id": employee.id,
            "employee_code": employee.employee_code,
            "name": employee.full_name,
            "department": employee.department,
            "designation": employee.designation,
            "is_active": employee.is_active,
        },

        "from": start,
        "to": end,

                
        "totals": {
            **counts,
            "total_hours": round(sum(worked), 2),
            "overtime_days": overtime_days,
            "overtime_minutes": total_overtime_minutes,
            "early_departure_days": early_departure_days,
            "early_departure_minutes": total_early_departure_minutes,
        },


        "total_hours": round(sum(worked), 2),

        "records": rows,
    })



# 3. Daily Attendance Report

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def daily_attendance_report(request):
    company, err = company_or_error(request)

    if err:
        return err

    if not is_management_user(request.user):
        return Response(
            {"message": "Permission denied. Management access required."},
            status=status.HTTP_403_FORBIDDEN,
        )

    params = request.query_params

    department = params.get("department")
    status_filter = params.get("status")

    try:
        day = parse_day(params.get("date"))

        today = timezone.localtime(
            timezone.now(),
            timezone=get_attendance_timezone()
        ).date()

        if day > today:
            return _bad("The selected date is in the future.")

    except ValueError as e:
        return _bad(str(e))

    day_map = build_day_map(
        company_records(
            company,
            day,
            day,
            department,
            active_only=True
        )
    )
    
    leave_map = get_approved_leaves_map(company, day, day)

    rows = []

    counts = {
        "present": 0,
        "late": 0,
        "absent": 0,
        "holiday": 0,
        "on_leave": 0,
        "half_day_leave": 0,
    }

    for emp in active_staff(
        company,
        department
    ).order_by("full_name"):

        row = day_row(
            day_map.get((emp.id, day), EMPTY),
            day,
            leave_info=leave_map.get((emp.id, day)),
            company=company
        )
        counts[row["status"]] += 1

        if status_filter and row["status"] != status_filter:
            continue

        rows.append({
            "employee_id": emp.id,
            "employee_code": emp.employee_code,
            "employee_name": emp.full_name,
            "department": emp.department,
            "designation": emp.designation,
            **row,
        })

    return Response({
        "date": day,
        "totals": counts,
        "records": rows,
    })




@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def company_attendance_settings(request):

    company, err = company_or_error(request)

    if err:
        return err

    if not is_management_user(request.user):
        return Response(
            {"message": "Management access required."},
            status=status.HTTP_403_FORBIDDEN,
        )

    settings_obj, created = (
        CompanyAttendanceSettings.objects.get_or_create(
            company=company
        )
    )

    if request.method == "GET":
        serializer = CompanyAttendanceSettingsSerializer(
            settings_obj
        )
        return Response(serializer.data)

    serializer = CompanyAttendanceSettingsSerializer(
        settings_obj,
        data=request.data,
        partial=True
    )

    serializer.is_valid(raise_exception=True)
    serializer.save()

    return Response({
        "message": "Attendance settings updated successfully.",
        "settings": serializer.data
    })
