from django.utils import timezone
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
    throttle_classes,
)
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.throttling import SimpleRateThrottle

from authentication.models import Staff
from .device_auth import (
    DeviceAccessToken,
    DeviceAuthentication,
    IsDevice,
    make_device_token,
)
from .models import Device


class DeviceAuthThrottle(AnonRateThrottle):
    scope = "device_auth"


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([DeviceAuthThrottle])
def device_auth(request):
    client_ip = request.META.get("HTTP_X_FORWARDED_FOR") or request.META.get("REMOTE_ADDR")
    device_id = request.data.get("device_id")
    device_key = request.data.get("device_key")
    # company_id narrows the lookup to a single tenant when two companies
    # share the same device_id (supported after migration 0003).
    # Clients that omit company_id continue to work as before (first-match
    # fallback) until all kiosk apps are updated.
    company_id = request.data.get("company_id")

    print(f"========== DEVICE AUTH CALLED ==========")
    print(f"CLIENT IP: {client_ip}")
    print(f"CONTENT TYPE: {request.content_type}")
    print(f"DEVICE ID: {device_id}")
    print(f"DEVICE KEY RECEIVED: {bool(device_key)}")

    if not device_id or not device_key:
        print(f"AUTH FAILED: Missing device_id or device_key (client_ip={client_ip})")
        return Response({"message": "device_id and device_key are required"}, status=400)

    qs = Device.objects.select_related("company").filter(device_id=device_id)
    if company_id is not None:
        try:
            company_id = int(company_id)
        except (TypeError, ValueError):
            return Response({"message": "Invalid company_id"}, status=400)
        qs = qs.filter(company_id=company_id)

    device = qs.first()

    # Same response for "no such device" and "wrong key" so device IDs can't be enumerated
    if device is None or not device.check_key(device_key):
        print(f"AUTH FAILED: Invalid credentials for device_id={device_id} (client_ip={client_ip})")
        return Response({"message": "Invalid device credentials"}, status=401)

    if not device.is_active or not device.company.is_active:
        print(f"AUTH FAILED: Device or company inactive for device_id={device_id}")
        return Response({"message": "Device is inactive"}, status=403)

    device.last_auth_at = timezone.now()
    device.save(update_fields=["last_auth_at"])

    print(f"AUTH SUCCESS: Device authenticated: {device.device_id} (company={device.company.name})")

    return Response({
        "message": "Device authenticated successfully",
        "access_token": make_device_token(device),
        "expires_in": int(DeviceAccessToken.lifetime.total_seconds()),
        "device": {
            "id": device.id,
            "device_id": device.device_id,
            "company_id": device.company_id,
            "name": device.name,
        },
    })


@api_view(["GET"])
@authentication_classes([DeviceAuthentication])
@permission_classes([IsDevice])
def device_employees(request):
    company = request.user.company  # always taken from the authenticated device
    staff = Staff.objects.filter(company=company, is_active=True)

    print(f"DEVICE EMPLOYEES: Returning {staff.count()} active employees for device {request.user.device.device_id}")

    data = [
        {
            "id": s.id,
            "employee_code": s.employee_code,
            "full_name": s.full_name,
            "department": s.department,
            "designation": s.designation,
        }
        for s in staff
    ]
    return Response({"count": len(data), "employees": data})


class AdminPinThrottle(SimpleRateThrottle):
    scope = "admin_pin"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": request.user.device.pk,
        }


@api_view(["POST"])
@authentication_classes([DeviceAuthentication])
@permission_classes([IsDevice])
@throttle_classes([AdminPinThrottle])
def verify_admin_pin(request):
    device = request.user.device
    pin = request.data.get("pin")

    if not device.admin_pin_hash:
        return Response({
            "message": "Admin PIN is not configured."
        }, status=409)

    if (
        not isinstance(pin, str)
        or len(pin) != 6
        or not pin.isascii()
        or not pin.isdigit()
    ):
        return Response({
            "message": "Invalid PIN format."
        }, status=400)

    if not device.check_admin_pin(pin):
        return Response({
            "verified": False,
            "message": "Incorrect Admin PIN."
        }, status=403)

    return Response({
        "verified": True,
        "message": "Admin PIN verified successfully."
    })