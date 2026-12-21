from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date

from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from authentication.models import Staff
from authentication.utils import is_management_user

from .models import LeaveType, LeaveRequest, LeavePolicy, LeaveBalance
from .serializers import (
    LeaveTypeSerializer,
    LeaveRequestSerializer,
    LeaveReviewSerializer,
    LeavePolicySerializer,
    LeaveBalanceSerializer,
    LeaveBalanceAdjustmentSerializer,
)
from .services import (ensure_balance,deduct_approved_leave,requested_days)

VALID_STATUSES = {choice[0] for choice in LeaveRequest.STATUS_CHOICES}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_active_staff(user):
    """
    Return the active Staff profile and company for the authenticated user.
    Return None if the user has no active Staff profile.
    """
    try:
        staff = Staff.objects.select_related("company").get(user=user)
    except Staff.DoesNotExist:
        return None

    if not staff.is_active or not staff.company.is_active:
        return None

    return staff


def require_active_staff(request):
    """
    Return (staff, None) when the user has an active Staff profile.
    Otherwise return (None, error_response).
    """
    staff = get_active_staff(request.user)

    if staff is None:
        return None, Response(
            {"error": "Active staff profile required."},
            status=status.HTTP_403_FORBIDDEN,
        )

    return staff, None


def is_management(request):
    """
    Use the existing management permission utility.
    """
    try:
        return bool(is_management_user(request.user))
    except (AttributeError, Staff.DoesNotExist):
        return False


def bad_request(message):
    return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)



def require_management(request):
    """
    Check that the current user belongs to management
    and has an active Staff profile.
    """

    staff, error_response = require_active_staff(request)

    if error_response:
        return None, error_response

    if not is_management(request):
        return None, Response(
            {
                "error": "Management permission required."
            },
            status=403
        )

    return staff, None


def phase1_validation_response(exc):
    """
    Convert Django ValidationError into API response.
    """

    if hasattr(exc, "message_dict"):
        data = exc.message_dict
    else:
        data = exc.messages

    return Response(
        {"error": data},
        status=400
    )



def parse_date_param(request, name):
    """
    Return (date_or_None, error_response_or_None) for a YYYY-MM-DD query param.
    """
    value = request.query_params.get(name)

    if not value:
        return None, None

    try:
        parsed = parse_date(value)
    except ValueError:
        parsed = None

    if parsed is None:
        return None, bad_request(f"{name} must be a valid date (YYYY-MM-DD).")

    return parsed, None


# ---------------------------------------------------------------------------
# Leave types
# ---------------------------------------------------------------------------

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def add_leave_type(request):
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    if not is_management(request):
        return Response(
            {"error": "Only authorized management users can create leave types."},
            status=status.HTTP_403_FORBIDDEN,
        )

    serializer = LeaveTypeSerializer(
        data=request.data,
        context={"company": staff.company},
    )

    if not serializer.is_valid():
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    try:
        with transaction.atomic():
            leave_type = serializer.save(company=staff.company)
    except IntegrityError:
        return bad_request("A leave type with this name already exists.")

    return Response(
        LeaveTypeSerializer(leave_type).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def view_leave_types(request):
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    leave_types = LeaveType.objects.filter(
        company=staff.company
    ).order_by("name")

    active = request.query_params.get("active")

    if active == "true":
        leave_types = leave_types.filter(is_active=True)
    elif active == "false":
        leave_types = leave_types.filter(is_active=False)
    elif active is not None:
        return bad_request("The active parameter must be true or false.")

    serializer = LeaveTypeSerializer(leave_types, many=True)

    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def view_single_leave_type(request, pk):
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    leave_type = get_object_or_404(
        LeaveType,
        pk=pk,
        company=staff.company,
    )

    return Response(
        LeaveTypeSerializer(leave_type).data,
        status=status.HTTP_200_OK,
    )


@api_view(["PUT", "PATCH"])
@permission_classes([IsAuthenticated])
def update_leave_type(request, pk):
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    if not is_management(request):
        return Response(
            {"error": "Only authorized management users can update leave types."},
            status=status.HTTP_403_FORBIDDEN,
        )

    leave_type = get_object_or_404(
        LeaveType,
        pk=pk,
        company=staff.company,
    )

    serializer = LeaveTypeSerializer(
        leave_type,
        data=request.data,
        partial=(request.method == "PATCH"),
        context={"company": staff.company},
    )

    if not serializer.is_valid():
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    try:
        with transaction.atomic():
            leave_type = serializer.save()
    except IntegrityError:
        return bad_request("A leave type with this name already exists.")

    return Response(
        LeaveTypeSerializer(leave_type).data,
        status=status.HTTP_200_OK,
    )


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def delete_leave_type(request, pk):
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    if not is_management(request):
        return Response(
            {"error": "Only authorized management users can delete leave types."},
            status=status.HTTP_403_FORBIDDEN,
        )

    leave_type = get_object_or_404(
        LeaveType,
        pk=pk,
        company=staff.company,
    )

    try:
        leave_type.delete()
    except ProtectedError:
        return bad_request(
            "This leave type is associated with existing leave requests. "
            "Deactivate it instead of deleting it."
        )

    return Response(
        {"message": "Leave type deleted successfully."},
        status=status.HTTP_200_OK,
    )


# ---------------------------------------------------------------------------
# Employee leave requests
# ---------------------------------------------------------------------------

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def apply_for_leave(request):
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    # The company in the context limits leave_type to this company's
    # active leave types.
    serializer = LeaveRequestSerializer(
        data=request.data,
        context={"company": staff.company},
    )

    if not serializer.is_valid():
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    leave_request = LeaveRequest(
        company=staff.company,
        employee=staff,
        **serializer.validated_data,
    )

    try:
        leave_request.full_clean()
        leave_request.save()
    except ValidationError as exc:
        errors = (
            exc.message_dict
            if hasattr(exc, "message_dict")
            else exc.messages
        )

        return Response(
            {"error": errors},
            status=status.HTTP_400_BAD_REQUEST,
        )

    return Response(
        LeaveRequestSerializer(leave_request).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def view_leave_requests(request):
    """
    The logged-in employee's own leave requests.
    Optional filter: ?status=pending|approved|rejected|cancelled
    """
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    leave_requests = LeaveRequest.objects.filter(
        company=staff.company,
        employee=staff,
    ).select_related("employee", "leave_type", "reviewed_by")

    status_param = request.query_params.get("status")

    if status_param:
        if status_param not in VALID_STATUSES:
            return bad_request(
                "status must be one of: pending, approved, rejected, cancelled."
            )
        leave_requests = leave_requests.filter(status=status_param)

    serializer = LeaveRequestSerializer(leave_requests, many=True)

    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def view_single_leave_request(request, pk):
    """
    Employees can open their own requests. Management can open any request
    in their company.
    """
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    leave_request = get_object_or_404(
        LeaveRequest.objects.select_related(
            "employee", "leave_type", "reviewed_by"
        ),
        pk=pk,
        company=staff.company,
    )

    if not is_management(request) and leave_request.employee_id != staff.id:
        return Response(
            {"detail": "Not found."},
            status=status.HTTP_404_NOT_FOUND,
        )

    return Response(
        LeaveRequestSerializer(leave_request).data,
        status=status.HTTP_200_OK,
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def cancel_leave_request(request, pk):
    """
    An employee cancels their own request while it is still pending.
    """
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    with transaction.atomic():
        leave_request = get_object_or_404(
            LeaveRequest.objects.select_for_update(),
            pk=pk,
            company=staff.company,
            employee=staff,
        )

        if leave_request.status != "pending":
            return bad_request(
                "Only pending leave requests can be cancelled. "
                f"Current status: {leave_request.status}."
            )

        leave_request.status = "cancelled"
        leave_request.save(update_fields=["status", "updated_at"])

    return Response(
        LeaveRequestSerializer(leave_request).data,
        status=status.HTTP_200_OK,
    )


# ---------------------------------------------------------------------------
# Management: list, approve, reject
# ---------------------------------------------------------------------------

@api_view(["GET"])
@permission_classes([IsAuthenticated])
def manage_leave_requests(request):
    """
    All leave requests in the manager's company.
    Optional filters: status, employee (id), leave_type (id),
    from_date and to_date (YYYY-MM-DD, matches requests overlapping the range).
    """
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    if not is_management(request):
        return Response(
            {"error": "Only authorized management users can view all leave requests."},
            status=status.HTTP_403_FORBIDDEN,
        )

    leave_requests = LeaveRequest.objects.filter(
        company=staff.company
    ).select_related("employee", "leave_type", "reviewed_by")

    status_param = request.query_params.get("status")

    if status_param:
        if status_param not in VALID_STATUSES:
            return bad_request(
                "status must be one of: pending, approved, rejected, cancelled."
            )
        leave_requests = leave_requests.filter(status=status_param)

    employee_id = request.query_params.get("employee")

    if employee_id:
        if not employee_id.isdigit():
            return bad_request("employee must be a numeric id.")
        leave_requests = leave_requests.filter(employee_id=int(employee_id))

    leave_type_id = request.query_params.get("leave_type")

    if leave_type_id:
        if not leave_type_id.isdigit():
            return bad_request("leave_type must be a numeric id.")
        leave_requests = leave_requests.filter(leave_type_id=int(leave_type_id))

    from_date, error_response = parse_date_param(request, "from_date")

    if error_response:
        return error_response

    to_date, error_response = parse_date_param(request, "to_date")

    if error_response:
        return error_response

    if from_date:
        leave_requests = leave_requests.filter(end_date__gte=from_date)

    if to_date:
        leave_requests = leave_requests.filter(start_date__lte=to_date)

    serializer = LeaveRequestSerializer(leave_requests, many=True)

    return Response(serializer.data, status=status.HTTP_200_OK)


def review_leave_request(request, pk, new_status):
    """
    Shared logic for approve and reject. Only pending requests can be reviewed.
    """
    staff, error_response = require_active_staff(request)

    if error_response:
        return error_response

    if not is_management(request):
        return Response(
            {"error": "Only authorized management users can review leave requests."},
            status=status.HTTP_403_FORBIDDEN,
        )

    serializer = LeaveReviewSerializer(data=request.data)

    if not serializer.is_valid():
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    review_comment = serializer.validated_data.get("review_comment", "").strip()

    if new_status == "rejected" and not review_comment:
        return Response(
            {"review_comment": ["A comment is required when rejecting a request."]},
            status=status.HTTP_400_BAD_REQUEST,
        )

    with transaction.atomic():
        # Lock the row so two reviewers cannot act on the same request.
        leave_request = get_object_or_404(
            LeaveRequest.objects.select_for_update(),
            pk=pk,
            company=staff.company,
        )

        if leave_request.status != "pending":
            return bad_request(
                "Only pending leave requests can be reviewed. "
                f"Current status: {leave_request.status}."
            )


        
        # PHASE 1 - DEDUCT BALANCE ON APPROVAL

        if new_status == "approved":

            try:
                leave_request = (
                    LeaveRequest.objects.select_related(
                        "employee",
                        "leave_type"
                    ).get(pk=leave_request.pk)
                )

                deduct_approved_leave(leave_request)

            except ValidationError as exc:
                return phase1_validation_response(exc)


        leave_request.status = new_status
        leave_request.reviewed_by = staff
        leave_request.review_comment = review_comment
        leave_request.reviewed_at = timezone.now()
        leave_request.save(
            update_fields=[
                "status",
                "reviewed_by",
                "review_comment",
                "reviewed_at",
                "updated_at",
            ]
        )

    return Response(
        LeaveRequestSerializer(leave_request).data,
        status=status.HTTP_200_OK,
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def approve_leave_request(request, pk):
    return review_leave_request(request, pk, "approved")


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def reject_leave_request(request, pk):
    return review_leave_request(request, pk, "rejected")



# =====================================================
# PHASE 1 - LEAVE POLICY CRUD
# =====================================================


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def leave_policies(request):

    staff, err = require_management(request)

    if err:
        return err

    # GET ALL POLICIES
    if request.method == "GET":

        policies = LeavePolicy.objects.filter(
            company=staff.company
        ).select_related("leave_type")

        year = request.query_params.get("year")

        if year:
            try:
                policies = policies.filter(year=int(year))
            except ValueError:
                return bad_request(
                    "year must be an integer."
                )

        serializer = LeavePolicySerializer(
            policies,
            many=True
        )

        return Response(serializer.data)

    # CREATE NEW POLICY
    serializer = LeavePolicySerializer(
        data=request.data,
        context={"company": staff.company}
    )

    serializer.is_valid(raise_exception=True)

    try:
        with transaction.atomic():

            policy = serializer.save(
                company=staff.company
            )

            policy.full_clean()

    except ValidationError as exc:
        return phase1_validation_response(exc)

    except IntegrityError:
        return bad_request(
            "Policy already exists."
        )

    return Response(
        LeavePolicySerializer(policy).data,
        status=201
    )


@api_view(["GET", "PATCH", "PUT", "DELETE"])
@permission_classes([IsAuthenticated])
def leave_policy_detail(request, pk):

    staff, err = require_management(request)

    if err:
        return err

    with transaction.atomic():

        policy = get_object_or_404(
            LeavePolicy.objects.select_for_update(),
            pk=pk,
            company=staff.company
        )

        # VIEW SINGLE POLICY
        if request.method == "GET":

            serializer = LeavePolicySerializer(policy)

            return Response(serializer.data)

        # PREVENT MODIFICATION AFTER ALLOCATION
        balances_exist = LeaveBalance.objects.filter(
            company=staff.company,
            leave_type=policy.leave_type,
            year=policy.year
        ).exists()

        if balances_exist:
            return bad_request(
                "Balances already exist for this policy year. "
                "Reconcile balances before editing or deleting."
            )

        # DELETE POLICY
        if request.method == "DELETE":

            policy.delete()

            return Response(status=204)

        # UPDATE POLICY
        serializer = LeavePolicySerializer(
            policy,
            data=request.data,
            partial=(request.method == "PATCH"),
            context={"company": staff.company}
        )

        serializer.is_valid(raise_exception=True)

        try:

            updated = serializer.save()

            updated.full_clean()

        except ValidationError as exc:
            return phase1_validation_response(exc)

        except IntegrityError:
            return bad_request(
                "Policy already exists."
            )

    return Response(
        LeavePolicySerializer(updated).data
    )



# =====================================================
# PHASE 1 - EMPLOYEE LEAVE BALANCE APIS
# =====================================================


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def my_leave_balances(request):
    """
    Employee views their own leave balances.
    """

    staff, err = require_active_staff(request)

    if err:
        return err

    year = request.query_params.get(
        "year",
        str(timezone.localdate().year)
    )

    try:
        year = int(year)
    except ValueError:
        return bad_request(
            "year must be an integer."
        )

    balances = LeaveBalance.objects.filter(
        company=staff.company,
        employee=staff,
        year=year
    ).select_related(
        "employee",
        "leave_type"
    )

    serializer = LeaveBalanceSerializer(
        balances,
        many=True
    )

    return Response(serializer.data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def manage_leave_balances(request):
    """
    Management views all company leave balances.
    Supports employee, leave type and year filters.
    """

    staff, err = require_management(request)

    if err:
        return err

    balances = LeaveBalance.objects.filter(
        company=staff.company
    ).select_related(
        "employee",
        "leave_type"
    )

    for field in ("year", "employee", "leave_type"):

        value = request.query_params.get(field)

        if value:

            try:
                filter_field = (
                    field if field == "year"
                    else field + "_id"
                )

                balances = balances.filter(
                    **{filter_field: int(value)}
                )

            except ValueError:
                return bad_request(
                    f"{field} must be an integer."
                )

    serializer = LeaveBalanceSerializer(
        balances,
        many=True
    )

    return Response(serializer.data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def initialize_leave_balance(request):
    """
    Initialize balance using the active LeavePolicy.
    """

    staff, err = require_management(request)

    if err:
        return err

    try:

        employee_id = int(request.data["employee"])

        leave_type_id = int(request.data["leave_type"])

        year = int(request.data["year"])

    except (KeyError, ValueError, TypeError):

        return bad_request(
            "employee, leave_type and year "
            "are required integers."
        )

    # VERIFY EMPLOYEE BELONGS TO COMPANY
    employee = get_object_or_404(
        Staff,
        pk=employee_id,
        company=staff.company,
        is_active=True
    )

    # VERIFY LEAVE TYPE BELONGS TO COMPANY
    leave_type = get_object_or_404(
        LeaveType,
        pk=leave_type_id,
        company=staff.company,
        is_active=True
    )

    try:

        with transaction.atomic():

            balance = ensure_balance(
                employee=employee,
                leave_type=leave_type,
                year=year
            )

    except ValidationError as exc:

        return phase1_validation_response(exc)

    serializer = LeaveBalanceSerializer(balance)

    return Response(
        serializer.data,
        status=200
    )


@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
def customize_leave_balance(request, pk):
    """
    Management adjusts individual employee allocation.
    """

    staff, err = require_management(request)

    if err:
        return err

    serializer = LeaveBalanceAdjustmentSerializer(
        data=request.data
    )

    serializer.is_valid(raise_exception=True)

    with transaction.atomic():

        balance = get_object_or_404(
            LeaveBalance.objects.select_for_update(),
            pk=pk,
            company=staff.company
        )

        allocation = serializer.validated_data[
            "allocated_days"
        ]

        # Prevent negative available balance.
        if (
            allocation + balance.carried_forward_days
            < balance.used_days
        ):
            return bad_request(
                "Allocation cannot be lower than "
                "used days after carry-forward."
            )

        balance.allocated_days = allocation

        balance.is_customized = True

        balance.save(
            update_fields=[
                "allocated_days",
                "is_customized",
                "updated_at"
            ]
        )

    return Response(
        LeaveBalanceSerializer(balance).data
    )



@api_view(["POST"])
@permission_classes([IsAuthenticated])
def management_cancel_leave_request(request, pk):
    """
    Management cancels an approved leave request.
    Restore the deducted paid leave balance.
    """

    staff, error_response = require_management(request)

    if error_response:
        return error_response

    with transaction.atomic():

        leave_request = get_object_or_404(
            LeaveRequest.objects.select_for_update().select_related(
                "employee",
                "leave_type"
            ),
            pk=pk,
            company=staff.company
        )

        if leave_request.status != "approved":
            return bad_request(
                "Only approved leave requests can be cancelled. "
                f"Current status: {leave_request.status}."
            )

        # Restore balance only for paid leave.
        if leave_request.leave_type.is_paid:

            days = requested_days(leave_request)

            balance = get_object_or_404(
                LeaveBalance.objects.select_for_update(),
                company=staff.company,
                employee=leave_request.employee,
                leave_type=leave_request.leave_type,
                year=leave_request.start_date.year
            )

            if balance.used_days < days:
                return bad_request(
                    "Cannot restore leave balance. "
                    "The recorded used balance is insufficient."
                )

            balance.used_days -= days

            balance.save(
                update_fields=["used_days", "updated_at"]
            )

        leave_request.status = "cancelled"
        leave_request.reviewed_by = staff
        leave_request.reviewed_at = timezone.now()

        leave_request.save(
            update_fields=[
                "status",
                "reviewed_by",
                "reviewed_at",
                "updated_at"
            ]
        )

    return Response(
        {
            "message": "Approved leave cancelled successfully. "
                       "Leave balance restored where applicable.",
            "leave_request": LeaveRequestSerializer(leave_request).data
        },
        status=status.HTTP_200_OK
    )
