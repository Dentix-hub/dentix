"""Ed25519 `.dlic` license file serialization and signature verification."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any

from cryptography.exceptions import InvalidSignature

from backend.local.licensing.keys import load_public_key

TIER_SEATS = {
    "clinic": 5,
    "center": 15,
}


class LicenseFormatError(ValueError):
    """Raised when a `.dlic` license file is malformed or fails signature verification."""


@dataclass(frozen=True)
class LicensePayload:
    license_id: str
    customer: str
    tier: str
    seats: int
    license_type: str
    installation_id: str
    issued_at: datetime
    updates_until: datetime | None
    expires_at: datetime | None
    hw: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "license_id": self.license_id,
            "customer": self.customer,
            "tier": self.tier,
            "seats": self.seats,
            "license_type": self.license_type,
            "installation_id": self.installation_id,
            "issued_at": self.issued_at.isoformat(),
            "updates_until": self.updates_until.isoformat() if self.updates_until else None,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "hw": list(self.hw),
        }


def canonical_payload_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize payload deterministically for Ed25519 signing/verification."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _parse_utc_dt(value: Any, field: str, *, required: bool) -> datetime | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise LicenseFormatError(f"Missing required timestamp field: {field}")
        return None
    if not isinstance(value, str):
        raise LicenseFormatError(f"Invalid timestamp field {field}")
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise LicenseFormatError(f"Malformed ISO timestamp in {field}") from exc
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_and_verify_dlic(
    raw_content: str | bytes,
    *,
    public_key_b64: str | None = None,
) -> LicensePayload:
    """Parse `.dlic` JSON, verify Ed25519 signature, and validate schema."""
    try:
        text = raw_content.decode("utf-8") if isinstance(raw_content, (bytes, bytearray)) else raw_content
        doc = json.loads(text)
    except Exception as exc:
        raise LicenseFormatError("ملف الترخيص تالف أو غير صالح") from exc

    if not isinstance(doc, dict) or doc.get("version") != 1:
        raise LicenseFormatError("إصدار ملف الترخيص غير مدعوم")

    payload = doc.get("payload")
    signature_b64 = doc.get("signature")
    if not isinstance(payload, dict) or not isinstance(signature_b64, str):
        raise LicenseFormatError("بنية ملف الترخيص غير مكتملة")

    try:
        sig_bytes = base64.b64decode(signature_b64.strip(), validate=True)
        pub_key = load_public_key(public_key_b64)
        pub_key.verify(sig_bytes, canonical_payload_bytes(payload))
    except (InvalidSignature, ValueError) as exc:
        raise LicenseFormatError("توقيع ملف الترخيص غير صالح أو تم التلاعب به") from exc

    tier = str(payload.get("tier") or "").strip().lower()
    if tier not in TIER_SEATS:
        raise LicenseFormatError(f"فئة الترخيص غير صالحة: {tier}")

    seats = payload.get("seats")
    if not isinstance(seats, int) or seats != TIER_SEATS[tier]:
        raise LicenseFormatError("عدد المقاعد في الترخيص لا يطابق الفئة المحددة")

    license_type = str(payload.get("license_type") or "").strip().lower()
    if license_type not in {"perpetual", "trial"}:
        raise LicenseFormatError(f"نوع الترخيص غير صالح: {license_type}")

    hw = payload.get("hw")
    if not isinstance(hw, list) or len(hw) != 3 or not all(isinstance(h, str) and len(h) == 12 for h in hw):
        raise LicenseFormatError("بيانات بصمة الجهاز في الترخيص غير صالحة")

    license_id = str(payload.get("license_id") or "").strip()
    customer = str(payload.get("customer") or "").strip()
    installation_id = str(payload.get("installation_id") or "").strip()
    if not license_id or not customer or not installation_id:
        raise LicenseFormatError("بيانات العيادة أو المعرّف مفقودة في الترخيص")

    issued_at = _parse_utc_dt(payload.get("issued_at"), "issued_at", required=True)
    updates_until = _parse_utc_dt(payload.get("updates_until"), "updates_until", required=False)
    expires_at = _parse_utc_dt(
        payload.get("expires_at"),
        "expires_at",
        required=(license_type == "trial"),
    )
    if license_type == "perpetual" and expires_at is not None:
        raise LicenseFormatError("الترخيص الدائم لا يجب أن يحتوي على تاريخ انتهاء")

    return LicensePayload(
        license_id=license_id,
        customer=customer,
        tier=tier,
        seats=seats,
        license_type=license_type,
        installation_id=installation_id,
        issued_at=issued_at,  # type: ignore[arg-type]
        updates_until=updates_until,
        expires_at=expires_at,
        hw=[h.lower() for h in hw],
    )
