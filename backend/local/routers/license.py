"""Local Edition license status and activation endpoints (/api/v1/local/license)."""

from __future__ import annotations

import os
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from backend import models
from backend.core.permissions import Permission, require_permission
from backend.core.response import success_response
from backend.local.licensing.policy import LocalLicensePolicy, generate_request_code
from backend.local.licensing.verifier import LicenseFormatError
from backend.local.qr import make_qr_svg_data_uri

router = APIRouter(prefix="/local/license", tags=["Local Licensing"])


class ActivateCodeRequest(BaseModel):
    activation_code: str = Field(..., min_length=1, max_length=16384)


def _support_whatsapp_url(request_code: str) -> str:
    number = os.getenv("SUPPORT_WHATSAPP", "201010285288").strip().lstrip("+")
    text = f"مرحباً، أرغب في تفعيل نسخة DENTIX المحلية.\nكود الطلب:\n{request_code}"
    return f"https://wa.me/{number}?text={quote(text)}"


@router.get("/status")
async def get_local_license_status():
    """Return current local license posture and warning flags."""
    status = LocalLicensePolicy.evaluate_status()
    return success_response(data=status.to_dict())


@router.get("/request-code")
async def get_local_request_code():
    """Return deterministic clinic Request Code, WhatsApp link, and offline QR SVG."""
    code, installation_id, _hw = generate_request_code()
    wa_url = _support_whatsapp_url(code)
    return success_response(
        data={
            "request_code": code,
            "installation_id": installation_id,
            "whatsapp_url": wa_url,
            "qr_svg": make_qr_svg_data_uri(wa_url),
            "code_qr_svg": make_qr_svg_data_uri(code),
        }
    )


@router.post("/activate")
async def activate_local_license(
    file: UploadFile = File(...),
    current_user: models.User = Depends(require_permission(Permission.SYSTEM_CONFIG)),
):
    """Upload and install a `.dlic` license file (clinic admin only)."""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="التفعيل متاح لمدير العيادة فقط")

    raw = await file.read()
    if not raw or len(raw) > 256 * 1024:
        raise HTTPException(status_code=400, detail="حجم ملف الترخيص غير صالح")

    try:
        status = LocalLicensePolicy.install_license_bytes(raw)
    except LicenseFormatError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return success_response(data=status.to_dict(), message="تم تفعيل الترخيص بنجاح")


@router.post("/activate-code")
async def activate_local_license_by_code(
    payload: ActivateCodeRequest,
    current_user: models.User = Depends(require_permission(Permission.SYSTEM_CONFIG)),
):
    """Activate local license using a compact `DLIC1-...` text code (clinic admin only)."""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="التفعيل متاح لمدير العيادة فقط")

    try:
        status = LocalLicensePolicy.install_license_code(payload.activation_code)
    except LicenseFormatError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return success_response(data=status.to_dict(), message="تم تفعيل الترخيص بنجاح")
