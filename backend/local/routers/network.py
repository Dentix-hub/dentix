"""Local Edition Connect Other Devices endpoints (/api/v1/local/network/*)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend import models
from backend.core.permissions import Permission, require_permission
from backend.core.response import success_response
from backend.local.network import acknowledge_lan_ip_change, get_connect_devices_info
from backend.routers.auth.dependencies import get_current_user

router = APIRouter(prefix="/local/network", tags=["Local Network"])


class AcknowledgeIpRequest(BaseModel):
    ip: str | None = None


@router.get("/devices")
async def get_local_network_devices(
    current_user: models.User = Depends(get_current_user),
):
    """Return clinic LAN URLs, offline SVG QR codes, and IP-change status."""
    del current_user
    return success_response(data=get_connect_devices_info())


@router.post("/acknowledge-ip")
async def acknowledge_local_ip_change(
    payload: AcknowledgeIpRequest | None = None,
    current_user: models.User = Depends(require_permission(Permission.SYSTEM_CONFIG)),
):
    """Confirm the new LAN IP address and clear the IP-change alert (clinic admin only)."""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="تأكيد عنوان الشبكة متاح لمدير العيادة فقط")
    updated = acknowledge_lan_ip_change(new_ip=payload.ip if payload else None)
    return success_response(data=updated, message="تم تحديث عنوان الشبكة المحلية المحفوظ")
