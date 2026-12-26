"""Synthetic API response fixtures matching Dentix v1/v2 contracts (PR-02)."""

from __future__ import annotations

from typing import Any


def patient_detail_fixture(
    *,
    patient_id: int = 200,
    clinic_file_number: int | None = 198,
    version: int = 1,
) -> dict[str, Any]:
    return {
        "id": patient_id,
        "clinic_file_number": clinic_file_number,
        "file_number": clinic_file_number if clinic_file_number is not None else patient_id,
        "name": "Synthetic Patient Fixture",
        "phone": "010****0000",
        "version": version,
        "is_deleted": False,
    }


def payment_receipt_fixture(
    *,
    payment_id: int = 9001,
    receipt_number: int = 501,
    patient_id: int = 202,
    clinic_file_number: int = 200,
    amount: str = "50.00",
) -> dict[str, Any]:
    return {
        "id": payment_id,
        "receipt_number": receipt_number,
        "patient_id": patient_id,
        "patient_file_number": clinic_file_number,
        "amount": amount,
        "currency": "EGP",
        "payment_method": "cash",
        "is_voided": False,
    }


def appointment_fixture(
    *,
    appointment_id: int = 3001,
    patient_id: int = 202,
    doctor_id: int | None = 7,
    clinic_local_start: str = "2025-10-30T23:30:00",
    duration_minutes: int = 30,
    timezone_name: str = "Africa/Cairo",
    status: str = "Scheduled",
) -> dict[str, Any]:
    return {
        "id": appointment_id,
        "patient_id": patient_id,
        "doctor_id": doctor_id,
        "date_time": clinic_local_start,
        "duration_minutes": duration_minutes,
        "timezone": timezone_name,
        "status": status,
        "version_id": 1,
    }


def cursor_page_envelope_fixture(
    *,
    items: list[dict[str, Any]],
    has_more: bool,
    next_cursor: str | None,
    limit: int = 2,
) -> dict[str, Any]:
    return {
        "items": items,
        "pagination": {
            "limit": limit,
            "has_more": has_more,
            "next_cursor": next_cursor,
        },
        "has_more": has_more,
        "next_cursor": next_cursor,
    }


def conflict_409_envelope_fixture(
    *,
    code: str = "stale_version",
    current_version: int = 2,
    expected_version: int = 1,
) -> dict[str, Any]:
    return {
        "status_code": 409,
        "code": code,
        "detail": "Resource was modified by another request; reload and retry.",
        "current_version": current_version,
        "expected_version": expected_version,
    }


def upgrade_426_envelope_fixture(*, min_client_version: str = "2.0.0") -> dict[str, Any]:
    return {
        "status_code": 426,
        "code": "client_upgrade_required",
        "detail": "Client version is obsolete; upgrade required before financial writes.",
        "min_client_version": min_client_version,
    }
