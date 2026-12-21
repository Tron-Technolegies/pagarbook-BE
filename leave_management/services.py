
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from authentication.models import Company
from .models import LeaveBalance, LeavePolicy
from datetime import timedelta

ZERO = Decimal("0.00")
HALF = Decimal("0.50")



def requested_days(leave_request):
    """
    Calculate leave days excluding the company's weekly holiday.

    Full-day leave:
    - Excludes the configured weekly holiday.
    - Counts all other calendar days.

    Half-day leave:
    - Counts as 0.50 days.
    - Must be a single date.

    Cross-year leave:
    - Must be split into separate requests.
    """

    if leave_request.start_date.year != leave_request.end_date.year:
        raise ValidationError({
            "end_date": (
                "Split requests at the calendar-year boundary."
            )
        })

    if leave_request.duration in ("first_half", "second_half"):

        if leave_request.start_date != leave_request.end_date:
            raise ValidationError({
                "duration": (
                    "Half-day leave must be one date."
                )
            })

        return HALF

    company = leave_request.employee.company

    attendance_settings = getattr(
        company,
        "attendance_settings",
        None
    )

    # Default to Sunday (6) if company settings don't exist.
    weekly_holiday = (
        attendance_settings.weekly_holiday
        if attendance_settings
        else 6
    )

    total_days = ZERO
    current_date = leave_request.start_date

    while current_date <= leave_request.end_date:

        if current_date.weekday() != weekly_holiday:
            total_days += Decimal("1.00")

        current_date += timedelta(days=1)

    return total_days


def ensure_balance(employee, leave_type, year, start_date=None):
    """
    Get or initialize an employee's yearly leave balance.

    Must be called inside transaction.atomic().
    """

    # Serialize first-time allocations within the company.
    Company.objects.select_for_update().get(
        pk=employee.company_id
    )

    policy = LeavePolicy.objects.filter(
        company_id=employee.company_id,
        leave_type=leave_type,
        year=year,
        is_active=True
    ).first()

    if policy is None:
        raise ValidationError({
            "leave_type": "No active leave policy for this year."
        })

    if start_date is not None:
        if start_date < policy.effective_from:
            raise ValidationError({
                "start_date": (
                    "Leave policy was not effective on this date."
                )
            })

    balance = LeaveBalance.objects.select_for_update().filter(
        employee=employee,
        leave_type=leave_type,
        year=year
    ).first()

    if balance is not None:
        return balance

    carried = ZERO

    if policy.carry_forward_enabled:

        previous_balance = LeaveBalance.objects.filter(
            employee=employee,
            leave_type=leave_type,
            year=year - 1
        ).first()

        if previous_balance is not None:
            carried = min(
                max(previous_balance.available_days, ZERO),
                policy.carry_forward_limit_days
            )

    balance = LeaveBalance.objects.create(
        company=employee.company,
        employee=employee,
        leave_type=leave_type,
        year=year,
        allocated_days=policy.allocated_days,
        carried_forward_days=carried
    )

    return balance


def deduct_approved_leave(leave_request):
    """
    Deduct leave only when management approves the request.

    Must be called inside transaction.atomic(),
    after locking the pending LeaveRequest.
    """

    days = requested_days(leave_request)
    if days <= ZERO:
        raise ValidationError({
        "duration": (
            "The selected leave period contains only weekly holidays. "
            "No leave days can be requested."
        )
    })

    # Unpaid leave does not consume paid entitlement.
    if not leave_request.leave_type.is_paid:
        return days

    balance = ensure_balance(
        employee=leave_request.employee,
        leave_type=leave_request.leave_type,
        year=leave_request.start_date.year,
        start_date=leave_request.start_date
    )

    if balance.available_days < days:
        raise ValidationError({
            "balance": (
                f"Insufficient leave balance. "
                f"Available: {balance.available_days} days. "
                f"Requested: {days} days."
            )
        })

    balance.used_days += days

    balance.save(
        update_fields=["used_days", "updated_at"]
    )

    return days
