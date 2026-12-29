"""Real PG15 HTTP tests for approved T-015 restore number START semantics.

The operator-entered number at restore preview is the requested START of the
first new patient-file / payment-receipt number (if that number is free),
while every existing high-water floor is preserved and legacy NULL remains
unassigned. These tests use the real privileged backup HTTP routes, real
confirmation, the real restore coordinator and real restricted-role issuance.
"""

from __future__ import annotations

from decimal import Decimal
import hashlib
import inspect
import json
from pathlib import Path
from typing import Any, Callable
import uuid

import pytest

from backend.ci_tests.test_phase1_r006_server_restore_race_pg import (
    SYNTH_PASSWORD,
    _enable_backup_env,
    _login_client,
    _restricted_read,
    _run_async,
    _run_restore_task,
    _seed_clinic,
    _seed_patient,
    _seed_payment,
    _system_exec,
    _v2_headers,
    _verify_pg15_and_roles,
)
from backend.services.tenant_backup_config import supported_archive_revisions


@pytest.fixture(scope="module")
def pg15_env():
    return _verify_pg15_and_roles()


def _current_revision(system_url: str) -> str:
    row = _system_exec(system_url, "SELECT version_num FROM alembic_version LIMIT 1", fetch=True)
    assert len(row) == 1
    return str(row[0][0])


def _clear_clinic_business_data(system_url: str, tenant_id: int) -> None:
    """Leave the tenant/user shell so the same clinic becomes a fresh restore target."""
    for sql in (
        "DELETE FROM payments WHERE tenant_id = %s",
        "DELETE FROM patients WHERE tenant_id = %s",
        "DELETE FROM tenant_number_counters WHERE tenant_id = %s",
    ):
        _system_exec(system_url, sql, (tenant_id,))


def _set_counter(system_url: str, tenant_id: int, kind: str, value: int) -> None:
    _system_exec(
        system_url,
        """
        INSERT INTO tenant_number_counters (tenant_id, kind, last_issued, updated_at)
        VALUES (%s, %s, %s, NOW())
        ON CONFLICT (tenant_id, kind)
        DO UPDATE SET last_issued = EXCLUDED.last_issued, updated_at = NOW()
        """,
        (tenant_id, kind, value),
    )


def _read_counter(system_url: str, tenant_id: int, kind: str) -> int | None:
    rows = _system_exec(
        system_url,
        "SELECT last_issued FROM tenant_number_counters WHERE tenant_id = %s AND kind = %s",
        (tenant_id, kind),
        fetch=True,
    )
    return int(rows[0][0]) if rows else None


def _read_live_maxes(system_url: str, tenant_id: int) -> tuple[int, int]:
    file_row = _system_exec(
        system_url,
        "SELECT COALESCE(MAX(clinic_file_number), 0) FROM patients WHERE tenant_id = %s",
        (tenant_id,),
        fetch=True,
    )
    receipt_row = _system_exec(
        system_url,
        "SELECT COALESCE(MAX(receipt_number), 0) FROM payments WHERE tenant_id = %s",
        (tenant_id,),
        fetch=True,
    )
    return int(file_row[0][0] or 0), int(receipt_row[0][0] or 0)


async def _export_archive(client, csrf: str) -> bytes:
    res = await client.get(
        "/api/v1/settings/backup/archive",
        headers={"X-CSRF-Token": csrf},
    )
    assert res.status_code == 200, res.text
    assert res.content
    return res.content


async def _preview(
    client,
    csrf: str,
    archive: bytes,
    query: dict[str, str] | list[tuple[str, str]] | None = None,
    *,
    expected: int = 200,
):
    res = await client.post(
        "/api/v1/settings/backup/preview",
        params=query or None,
        headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
        content=archive,
    )
    assert res.status_code == expected, res.text
    return res


def _connect_tenant_drive(
    system_url: str,
    *,
    tenant_id: int,
    refresh_token: str,
    folder_id: str,
    generation: int = 1,
) -> None:
    from backend.core.security import EncryptedString

    encrypted_token = EncryptedString().process_bind_param(refresh_token, None)
    _system_exec(
        system_url,
        """
        UPDATE tenants
        SET google_refresh_token = %s,
            google_connection_status = 'connected',
            google_backup_folder_id = %s,
            google_connection_generation = %s
        WHERE id = %s
        """,
        (encrypted_token, folder_id, generation, tenant_id),
    )


class _LocalFileDriveStore:
    """Isolated on-disk backup store replacing only the external Google Drive SDK."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.init_calls = 0
        self.download_calls: list[dict[str, Any]] = []
        self.on_download: Callable[[str], None] | None = None

    def put_backup(
        self,
        *,
        file_id: str,
        folder_id: str,
        tenant_id: int,
        installation_id: str,
        archive: bytes,
    ) -> str:
        digest = hashlib.sha256(archive).hexdigest()
        (self.root / f"{file_id}.dentix").write_bytes(archive)
        meta = {
            "file_id": file_id,
            "folder_id": folder_id,
            "tenant_id": tenant_id,
            "installation_id": installation_id,
            "size": len(archive),
            "sha256Checksum": digest,
        }
        (self.root / f"{file_id}.meta.json").write_text(
            json.dumps(meta), encoding="utf-8"
        )
        return file_id

    def reset_counters(self) -> None:
        self.init_calls = 0
        self.download_calls.clear()


def _build_local_drive_provider(store: _LocalFileDriveStore):
    from backend.services.clinic_drive_provider import DriveFailure

    class _LocalFileDriveProvider:
        def __init__(self, refresh_token: str) -> None:
            store.init_calls += 1
            if not refresh_token:
                raise DriveFailure("reconnect")
            self.refresh_token = refresh_token

        def download_backup(
            self,
            *,
            file_id: str,
            folder_id: str,
            tenant_id: int,
            installation_id: str,
            max_bytes: int,
        ) -> bytes:
            store.download_calls.append(
                {
                    "file_id": file_id,
                    "folder_id": folder_id,
                    "tenant_id": tenant_id,
                    "installation_id": installation_id,
                    "max_bytes": max_bytes,
                }
            )
            if store.on_download is not None:
                store.on_download(file_id)
            meta_path = store.root / f"{file_id}.meta.json"
            blob_path = store.root / f"{file_id}.dentix"
            if not meta_path.is_file() or not blob_path.is_file():
                raise DriveFailure("not_found")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if (
                meta.get("file_id") != file_id
                or meta.get("folder_id") != folder_id
                or meta.get("tenant_id") != tenant_id
                or meta.get("installation_id") != installation_id
            ):
                raise DriveFailure("permission")
            raw = blob_path.read_bytes()
            if (
                len(raw) != int(meta["size"])
                or len(raw) > max_bytes
                or hashlib.sha256(raw).hexdigest() != meta.get("sha256Checksum")
            ):
                raise DriveFailure("permission")
            return raw

    return _LocalFileDriveProvider


async def _drive_preview(
    client,
    csrf: str,
    file_id: str,
    query: dict[str, str] | list[tuple[str, str]] | None = None,
    *,
    expected: int = 200,
):
    res = await client.post(
        f"/api/v1/settings/drive/backups/{file_id}/preview",
        params=query or None,
        headers={"X-CSRF-Token": csrf},
    )
    assert res.status_code == expected, res.text
    return res


async def _confirm(client, csrf: str, preview_data: dict, *, password: str = SYNTH_PASSWORD, expected: int = 200):
    res = await client.post(
        "/api/v1/settings/backup/confirm",
        headers={"X-CSRF-Token": csrf},
        json={
            "operation_id": preview_data["operation_id"],
            "confirmation": preview_data["confirmation"],
            "archive_digest": preview_data["archive_digest"],
            "password": password,
        },
    )
    assert res.status_code == expected, res.text
    return res


async def _restore_confirmed(
    *,
    tenant_id: int,
    operation_id: str,
    installation: str,
    keys: dict[str, bytes],
    supported_revs,
):
    return await _run_restore_task(
        tenant_id=tenant_id,
        op_id=operation_id,
        installation=installation,
        keys=keys,
        supported_revs=supported_revs,
    )


async def _issue_first_numbers_via_http(
    client, csrf: str, system_url: str, tenant_id: int, doctor_id: int
) -> tuple[int, int]:
    patient_res = await client.post(
        "/api/v1/patients",
        headers={"X-CSRF-Token": csrf},
        json={"name": f"T015 First {uuid.uuid4().hex[:8]}", "phone": "01095020700"},
    )
    assert patient_res.status_code in (200, 201), patient_res.text
    patient = patient_res.json()["data"]
    first_file = int(patient["clinic_file_number"])

    epoch = int(
        _system_exec(
            system_url,
            "SELECT restore_epoch FROM tenants WHERE id = %s",
            (tenant_id,),
            fetch=True,
        )[0][0]
    )
    payment_res = await client.post(
        "/api/v1/payments",
        headers=_v2_headers(
            f"t015-start-{uuid.uuid4().hex[:10]}",
            csrf_token=csrf,
            restore_epoch=epoch,
        ),
        json={
            "patient_id": patient["id"],
            "doctor_id": doctor_id,
            "expected_clinic_file_number": first_file,
            "amount": "200.00",
            "payment_method": "cash",
        },
    )
    assert payment_res.status_code in (200, 201), payment_res.text
    first_receipt = int(payment_res.json()["data"]["receipt_number"])
    return first_file, first_receipt


def test_t015_http_fresh_restore_start_700_preserves_legacy_null(
    pg15_env, monkeypatch
):
    keys, installation = _enable_backup_env(monkeypatch)
    system_url = pg15_env["system_url"]
    supported_revs = supported_archive_revisions(_current_revision(system_url))

    clinic = _seed_clinic(system_url, tag="start700", restore_epoch=0)
    tid, doctor_id = clinic["tenant_id"], clinic["doctor_id"]
    _system_exec(
        system_url,
        """
        INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
        VALUES (%s, 'Legacy Unassigned', '01095020001', NULL, FALSE, 1, NOW())
        """,
        (tid,),
    )
    _set_counter(system_url, tid, "patient_file", 650)
    _set_counter(system_url, tid, "payment_receipt", 650)

    async def _run():
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            archive = await _export_archive(client, csrf)
            # Fresh restore target: wipe the source rows/counters, keeping tenant users.
            _clear_clinic_business_data(system_url, tid)
            assert _read_live_maxes(system_url, tid) == (0, 0)
            assert _read_counter(system_url, tid, "patient_file") is None
            assert _read_counter(system_url, tid, "payment_receipt") is None

            preview = await _preview(
                client,
                csrf,
                archive,
                {"explicit_file_floor": "700", "explicit_receipt_floor": "700"},
            )
            preview_data = preview.json()["data"]
            assert preview_data["explicit_file_floor"] == 700
            assert preview_data["explicit_receipt_floor"] == 700
            await _confirm(client, csrf, preview_data)
            await _restore_confirmed(
                tenant_id=tid,
                operation_id=preview_data["operation_id"],
                installation=installation,
                keys=keys,
                supported_revs=supported_revs,
            )

            legacy_rows = _system_exec(
                system_url,
                "SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND name = 'Legacy Unassigned'",
                (tid,),
                fetch=True,
            )
            assert legacy_rows == [(None,)], "Fresh restore must preserve legacy NULL file number"

            first_file, first_receipt = await _issue_first_numbers_via_http(
                client, csrf, system_url, tid, doctor_id
            )
            assert first_file == 700
            assert first_receipt == 700
            assert _read_counter(system_url, tid, "patient_file") == 700
            assert _read_counter(system_url, tid, "payment_receipt") == 700
        finally:
            await client.aclose()

    _run_async(_run())


def test_t015_http_separate_starts_and_unchanged_defaults(pg15_env, monkeypatch):
    keys, installation = _enable_backup_env(monkeypatch)
    system_url = pg15_env["system_url"]
    supported_revs = supported_archive_revisions(_current_revision(system_url))

    async def _case(
        *,
        query: dict[str, str] | None,
        expected_preview_file: int | None,
        expected_preview_receipt: int | None,
        expected_file: int,
        expected_receipt: int,
        tag: str,
    ):
        clinic = _seed_clinic(system_url, tag=tag, restore_epoch=0)
        tid, doctor_id = clinic["tenant_id"], clinic["doctor_id"]
        _system_exec(
            system_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
            VALUES (%s, 'Legacy Unassigned', '01095020001', NULL, FALSE, 1, NOW())
            """,
            (tid,),
        )
        _set_counter(system_url, tid, "patient_file", 650)
        _set_counter(system_url, tid, "payment_receipt", 650)
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            archive = await _export_archive(client, csrf)
            _clear_clinic_business_data(system_url, tid)
            preview = await _preview(client, csrf, archive, query)
            preview_data = preview.json()["data"]
            assert preview_data["explicit_file_floor"] == expected_preview_file
            assert preview_data["explicit_receipt_floor"] == expected_preview_receipt
            await _confirm(client, csrf, preview_data)
            await _restore_confirmed(
                tenant_id=tid,
                operation_id=preview_data["operation_id"],
                installation=installation,
                keys=keys,
                supported_revs=supported_revs,
            )
            first_file, first_receipt = await _issue_first_numbers_via_http(
                client, csrf, system_url, tid, doctor_id
            )
            assert first_file == expected_file
            assert first_receipt == expected_receipt
        finally:
            await client.aclose()

    async def _run():
        # Unchanged defaults: archived metadata floor 650 -> first 651 both.
        await _case(
            query=None,
            expected_preview_file=None,
            expected_preview_receipt=None,
            expected_file=651,
            expected_receipt=651,
            tag="default",
        )
        # Separate starts: patient file 700, receipt keeps archived floor 650 -> 651.
        await _case(
            query={"explicit_file_floor": "700"},
            expected_preview_file=700,
            expected_preview_receipt=None,
            expected_file=700,
            expected_receipt=651,
            tag="filestart",
        )
        # Separate starts: receipt 800, patient file keeps archived floor 650 -> 651.
        await _case(
            query={"receipt_number_start": "800"},
            expected_preview_file=None,
            expected_preview_receipt=800,
            expected_file=651,
            expected_receipt=800,
            tag="receiptstart",
        )

    _run_async(_run())


def test_t015_http_preserves_all_existing_last_issued_floors(pg15_env, monkeypatch):
    keys, installation = _enable_backup_env(monkeypatch)
    system_url = pg15_env["system_url"]
    supported_revs = supported_archive_revisions(_current_revision(system_url))

    async def _prepare_archive_and_tenant(tag: str, *, high_archive: bool = False):
        clinic = _seed_clinic(system_url, tag=tag, restore_epoch=0)
        tid, doctor_id = clinic["tenant_id"], clinic["doctor_id"]
        _system_exec(
            system_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
            VALUES (%s, 'Legacy Unassigned', '01095020001', NULL, FALSE, 1, NOW())
            """,
            (tid,),
        )
        if high_archive:
            high_patient = _seed_patient(
                system_url, tenant_id=tid, name="Archived High", clinic_file_number=900
            )
            _seed_payment(
                system_url,
                tenant_id=tid,
                patient_id=high_patient,
                doctor_id=doctor_id,
                amount=Decimal("10.00"),
                receipt_number=910,
            )
        _set_counter(system_url, tid, "patient_file", 650)
        _set_counter(system_url, tid, "payment_receipt", 650)
        client, csrf = await _login_client(clinic["admin_username"])
        archive = await _export_archive(client, csrf)
        await client.aclose()
        return clinic, archive

    async def _restore_and_issue(clinic, archive, *, query: dict[str, str]):
        client, csrf = await _login_client(clinic["admin_username"])
        try:
            preview = await _preview(client, csrf, archive, query)
            preview_data = preview.json()["data"]
            await _confirm(client, csrf, preview_data)
            await _restore_confirmed(
                tenant_id=clinic["tenant_id"],
                operation_id=preview_data["operation_id"],
                installation=installation,
                keys=keys,
                supported_revs=supported_revs,
            )
            return await _issue_first_numbers_via_http(
                client, csrf, system_url, clinic["tenant_id"], clinic["doctor_id"]
            )
        finally:
            await client.aclose()

    async def _run():
        query = {"explicit_file_floor": "700", "explicit_receipt_floor": "700"}

        # Existing counter/historical removed high-water floor 950 wins over START 700.
        clinic, archive = await _prepare_archive_and_tenant("counterwins")
        tid = clinic["tenant_id"]
        _clear_clinic_business_data(system_url, tid)
        _set_counter(system_url, tid, "patient_file", 950)
        _set_counter(system_url, tid, "payment_receipt", 920)
        first_file, first_receipt = await _restore_and_issue(clinic, archive, query=query)
        assert first_file == 951
        assert first_receipt == 921

        # Pre-restore live rows without any counter row must also preserve their max.
        clinic, archive = await _prepare_archive_and_tenant("prelive")
        tid, doctor_id = clinic["tenant_id"], clinic["doctor_id"]
        _clear_clinic_business_data(system_url, tid)
        live_patient = _seed_patient(
            system_url, tenant_id=tid, name="Pre Restore Live", clinic_file_number=800
        )
        _seed_payment(
            system_url,
            tenant_id=tid,
            patient_id=live_patient,
            doctor_id=doctor_id,
            amount=Decimal("10.00"),
            receipt_number=810,
        )
        assert _read_counter(system_url, tid, "patient_file") is None
        assert _read_counter(system_url, tid, "payment_receipt") is None
        first_file, first_receipt = await _restore_and_issue(clinic, archive, query=query)
        assert first_file == 801
        assert first_receipt == 811

        # Actual restored live max 900/910 wins over START 700 and archived floor 650.
        clinic, archive = await _prepare_archive_and_tenant("archivemax", high_archive=True)
        _clear_clinic_business_data(system_url, clinic["tenant_id"])
        first_file, first_receipt = await _restore_and_issue(clinic, archive, query=query)
        assert first_file == 901
        assert first_receipt == 911

    _run_async(_run())


def test_t015_http_preview_validation_rbac_and_confirmation_binding(
    pg15_env, monkeypatch
):
    _enable_backup_env(monkeypatch)
    system_url = pg15_env["system_url"]

    clinic = _seed_clinic(system_url, tag="bindval", restore_epoch=0)
    tid = clinic["tenant_id"]
    _set_counter(system_url, tid, "patient_file", 650)
    _set_counter(system_url, tid, "payment_receipt", 650)

    async def _run():
        admin_client, admin_csrf = await _login_client(clinic["admin_username"])
        nurse_client, nurse_csrf = await _login_client(clinic["nurse_username"])
        try:
            archive = await _export_archive(admin_client, admin_csrf)

            # RBAC: privileged backup management remains admin-only.
            nurse_preview = await nurse_client.post(
                "/api/v1/settings/backup/preview",
                params={"explicit_file_floor": "700"},
                headers={"Content-Type": "application/octet-stream", "X-CSRF-Token": nurse_csrf},
                content=archive,
            )
            assert nurse_preview.status_code == 403, nurse_preview.text

            before_ops = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT COUNT(*) FROM tenant_data_operations WHERE tenant_id = %s",
                (tid,),
            )
            for params in (
                {"explicit_file_floor": "0"},
                {"explicit_file_floor": "-1"},
                {"explicit_receipt_floor": "abc"},
                {"receipt_number_start": "0"},
                {"explicit_file_floor": "2147483648"},
            ):
                invalid = await admin_client.post(
                    "/api/v1/settings/backup/preview",
                    params=params,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "X-CSRF-Token": admin_csrf,
                    },
                    content=archive,
                )
                assert invalid.status_code in (400, 422), (
                    f"Expected positive integer validation rejection for {params}, got "
                    f"{invalid.status_code}: {invalid.text}"
                )
            for params in (
                [("explicit_file_floor", "700"), ("explicit_file_floor", "700")],
                {"explicit_file_floor": "700", "patient_file_start": "701"},
                {"explicit_file_floor": "9" * 5000},
                {"receipt_number_start": "1" + "0" * 5000},
                {"explicit_file_floor": "0" * 5000 + "7"},
            ):
                invalid_422 = await admin_client.post(
                    "/api/v1/settings/backup/preview",
                    params=params,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "X-CSRF-Token": admin_csrf,
                    },
                    content=archive,
                )
                assert invalid_422.status_code == 422, (
                    f"Expected HTTP 422 for {type(params).__name__}, got "
                    f"{invalid_422.status_code}: {invalid_422.text}"
                )
            after_ops = _restricted_read(
                pg15_env["app_url"],
                tid,
                "SELECT COUNT(*) FROM tenant_data_operations WHERE tenant_id = %s",
                (tid,),
            )
            assert after_ops == before_ops, "Rejected preview inputs must not create operations"

            preview = await _preview(
                admin_client,
                admin_csrf,
                archive,
                {"explicit_file_floor": "700", "explicit_receipt_floor": "700"},
            )
            preview_data = preview.json()["data"]
            op_id = preview_data["operation_id"]

            # Confirmation is bound to the previewed start values: tampering with
            # the persisted preview metadata invalidates the confirmation token.
            stored_key = _system_exec(
                system_url,
                "SELECT request_key FROM tenant_data_operations WHERE tenant_id = %s AND id = %s",
                (tid, op_id),
                fetch=True,
            )[0][0]
            assert isinstance(stored_key, str) and "700" in stored_key
            tampered = stored_key.replace("700", "701", 1)
            assert tampered != stored_key
            _system_exec(
                system_url,
                "UPDATE tenant_data_operations SET request_key = %s WHERE tenant_id = %s AND id = %s",
                (tampered, tid, op_id),
            )
            await _confirm(admin_client, admin_csrf, preview_data, expected=400)

            _system_exec(
                system_url,
                "UPDATE tenant_data_operations SET request_key = %s WHERE tenant_id = %s AND id = %s",
                (stored_key, tid, op_id),
            )
            await _confirm(admin_client, admin_csrf, preview_data)
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid,
                    "SELECT status FROM tenant_data_operations WHERE tenant_id = %s AND id = %s",
                    (tid, op_id),
                )[0][0]
                == "confirmed"
            )
        finally:
            await admin_client.aclose()
            await nurse_client.aclose()

    _run_async(_run())


def test_t015_http_drive_preview_fresh_restore_start_700_parity_and_defaults(
    pg15_env, monkeypatch, tmp_path
):
    from backend.routers import clinic_google

    keys, installation = _enable_backup_env(monkeypatch)
    system_url = pg15_env["system_url"]
    supported_revs = supported_archive_revisions(_current_revision(system_url))
    store = _LocalFileDriveStore(tmp_path / "drive_parity_store")
    monkeypatch.setattr(
        clinic_google, "ClinicDriveProvider", _build_local_drive_provider(store)
    )

    async def _prepare_clinic_and_drive_backup(tag: str):
        clinic = _seed_clinic(system_url, tag=tag, restore_epoch=0)
        tid = clinic["tenant_id"]
        _system_exec(
            system_url,
            """
            INSERT INTO patients (tenant_id, name, phone, clinic_file_number, is_deleted, version, created_at)
            VALUES (%s, 'Legacy Unassigned', '01095020001', NULL, FALSE, 1, NOW())
            """,
            (tid,),
        )
        _set_counter(system_url, tid, "patient_file", 650)
        _set_counter(system_url, tid, "payment_receipt", 650)
        folder_id = f"folder-{tag}-{uuid.uuid4().hex[:8]}"
        _connect_tenant_drive(
            system_url,
            tenant_id=tid,
            refresh_token=f"synth-refresh-{tag}",
            folder_id=folder_id,
            generation=1,
        )
        client, csrf = await _login_client(clinic["admin_username"])
        archive = await _export_archive(client, csrf)
        file_id = store.put_backup(
            file_id=f"drv-{tag}-{uuid.uuid4().hex[:10]}",
            folder_id=folder_id,
            tenant_id=tid,
            installation_id=installation,
            archive=archive,
        )
        return clinic, client, csrf, file_id

    async def _run():
        # 1. Fresh restore with START 700/700 via patient_file_start & receipt_number_start.
        clinic, client, csrf, file_id = await _prepare_clinic_and_drive_backup("drv700")
        tid, doctor_id = clinic["tenant_id"], clinic["doctor_id"]
        try:
            _clear_clinic_business_data(system_url, tid)
            assert _read_live_maxes(system_url, tid) == (0, 0)
            assert _read_counter(system_url, tid, "patient_file") is None
            assert _read_counter(system_url, tid, "payment_receipt") is None

            preview = await _drive_preview(
                client,
                csrf,
                file_id,
                {"patient_file_start": "700", "receipt_number_start": "700"},
            )
            preview_data = preview.json()["data"]
            assert preview_data["explicit_file_floor"] == 700
            assert preview_data["explicit_receipt_floor"] == 700
            await _confirm(client, csrf, preview_data)
            await _restore_confirmed(
                tenant_id=tid,
                operation_id=preview_data["operation_id"],
                installation=installation,
                keys=keys,
                supported_revs=supported_revs,
            )
            legacy_rows = _system_exec(
                system_url,
                "SELECT clinic_file_number FROM patients WHERE tenant_id = %s AND name = 'Legacy Unassigned'",
                (tid,),
                fetch=True,
            )
            assert legacy_rows == [(None,)]
            first_file, first_receipt = await _issue_first_numbers_via_http(
                client, csrf, system_url, tid, doctor_id
            )
            assert first_file == 700
            assert first_receipt == 700
            assert _read_counter(system_url, tid, "patient_file") == 700
            assert _read_counter(system_url, tid, "payment_receipt") == 700
        finally:
            await client.aclose()

        # 2. Separate start: explicit_file_floor=720 only; receipt keeps archive floor 650 -> 651.
        clinic, client, csrf, file_id = await _prepare_clinic_and_drive_backup("drv720")
        tid, doctor_id = clinic["tenant_id"], clinic["doctor_id"]
        try:
            _clear_clinic_business_data(system_url, tid)
            preview = await _drive_preview(
                client,
                csrf,
                file_id,
                {"explicit_file_floor": "720"},
            )
            preview_data = preview.json()["data"]
            assert preview_data["explicit_file_floor"] == 720
            assert preview_data["explicit_receipt_floor"] is None
            await _confirm(client, csrf, preview_data)
            await _restore_confirmed(
                tenant_id=tid,
                operation_id=preview_data["operation_id"],
                installation=installation,
                keys=keys,
                supported_revs=supported_revs,
            )
            first_file, first_receipt = await _issue_first_numbers_via_http(
                client, csrf, system_url, tid, doctor_id
            )
            assert first_file == 720
            assert first_receipt == 651
        finally:
            await client.aclose()

        # 3. Default (no start params): response fields are None, request_key is None, first is 651/651.
        clinic, client, csrf, file_id = await _prepare_clinic_and_drive_backup("drvdef")
        tid, doctor_id = clinic["tenant_id"], clinic["doctor_id"]
        try:
            _clear_clinic_business_data(system_url, tid)
            preview = await _drive_preview(client, csrf, file_id, None)
            preview_data = preview.json()["data"]
            assert preview_data["explicit_file_floor"] is None
            assert preview_data["explicit_receipt_floor"] is None
            req_key = _system_exec(
                system_url,
                "SELECT request_key FROM tenant_data_operations WHERE tenant_id = %s AND id = %s",
                (tid, preview_data["operation_id"]),
                fetch=True,
            )[0][0]
            assert req_key is None
            await _confirm(client, csrf, preview_data)
            await _restore_confirmed(
                tenant_id=tid,
                operation_id=preview_data["operation_id"],
                installation=installation,
                keys=keys,
                supported_revs=supported_revs,
            )
            first_file, first_receipt = await _issue_first_numbers_via_http(
                client, csrf, system_url, tid, doctor_id
            )
            assert first_file == 651
            assert first_receipt == 651
        finally:
            await client.aclose()

        # 4. Higher existing counter floor (950/920) preserved over requested start 700/700.
        clinic, client, csrf, file_id = await _prepare_clinic_and_drive_backup("drvhigh")
        tid, doctor_id = clinic["tenant_id"], clinic["doctor_id"]
        try:
            _clear_clinic_business_data(system_url, tid)
            _set_counter(system_url, tid, "patient_file", 950)
            _set_counter(system_url, tid, "payment_receipt", 920)
            preview = await _drive_preview(
                client,
                csrf,
                file_id,
                {"explicit_file_floor": "700", "explicit_receipt_floor": "700"},
            )
            preview_data = preview.json()["data"]
            assert preview_data["explicit_file_floor"] == 700
            assert preview_data["explicit_receipt_floor"] == 700
            await _confirm(client, csrf, preview_data)
            await _restore_confirmed(
                tenant_id=tid,
                operation_id=preview_data["operation_id"],
                installation=installation,
                keys=keys,
                supported_revs=supported_revs,
            )
            first_file, first_receipt = await _issue_first_numbers_via_http(
                client, csrf, system_url, tid, doctor_id
            )
            assert first_file == 951
            assert first_receipt == 921
        finally:
            await client.aclose()

    _run_async(_run())


def test_t015_http_drive_preview_validation_before_provider_binding_rbac_tenant_and_generation(
    pg15_env, monkeypatch, tmp_path
):
    from backend.routers import clinic_google

    # Signature compatibility: positional (file_id, db, user) preserved, request optional.
    sig = inspect.signature(clinic_google.preview_drive_backup)
    param_names = list(sig.parameters.keys())
    assert param_names[:3] == ["file_id", "db", "user"], param_names
    assert "request" in sig.parameters
    assert sig.parameters["request"].default is None

    _, installation = _enable_backup_env(monkeypatch)
    system_url = pg15_env["system_url"]
    store = _LocalFileDriveStore(tmp_path / "drive_guard_store")
    monkeypatch.setattr(
        clinic_google, "ClinicDriveProvider", _build_local_drive_provider(store)
    )

    clinic_a = _seed_clinic(system_url, tag="drvga", restore_epoch=0)
    clinic_b = _seed_clinic(system_url, tag="drvgb", restore_epoch=0)
    tid_a = clinic_a["tenant_id"]
    tid_b = clinic_b["tenant_id"]
    folder_a = f"folder-a-{uuid.uuid4().hex[:8]}"
    folder_b = f"folder-b-{uuid.uuid4().hex[:8]}"
    _set_counter(system_url, tid_a, "patient_file", 650)
    _set_counter(system_url, tid_a, "payment_receipt", 650)
    _connect_tenant_drive(
        system_url,
        tenant_id=tid_a,
        refresh_token="synth-refresh-a",
        folder_id=folder_a,
        generation=3,
    )
    _connect_tenant_drive(
        system_url,
        tenant_id=tid_b,
        refresh_token="synth-refresh-b",
        folder_id=folder_b,
        generation=1,
    )

    async def _run():
        admin_a, csrf_a = await _login_client(clinic_a["admin_username"])
        nurse_a, nurse_csrf_a = await _login_client(clinic_a["nurse_username"])
        admin_b, csrf_b = await _login_client(clinic_b["admin_username"])
        try:
            archive_a = await _export_archive(admin_a, csrf_a)
            file_id_a = store.put_backup(
                file_id=f"drv-guard-{uuid.uuid4().hex[:10]}",
                folder_id=folder_a,
                tenant_id=tid_a,
                installation_id=installation,
                archive=archive_a,
            )

            before_ops_a = _restricted_read(
                pg15_env["app_url"],
                tid_a,
                "SELECT COUNT(*) FROM tenant_data_operations WHERE tenant_id = %s",
                (tid_a,),
            )

            # 1. Pre-provider query validation: every invalid/duplicate/conflicting/huge input -> 422, 0 provider calls.
            store.reset_counters()
            invalid_queries = (
                {"explicit_file_floor": "0"},
                {"explicit_file_floor": "-1"},
                {"explicit_receipt_floor": "abc"},
                {"explicit_file_floor": ""},
                {"explicit_file_floor": "2147483648"},
                {"explicit_file_floor": "٧٠٠"},
                [("explicit_file_floor", "700"), ("explicit_file_floor", "700")],
                [("receipt_start", "700"), ("receipt_start", "701")],
                {"explicit_file_floor": "700", "patient_file_start": "701"},
                {"explicit_receipt_floor": "800", "receipt_start": "801"},
                {"explicit_file_floor": "9" * 5000},
                {"receipt_number_start": "1" + "0" * 5000},
                {"explicit_file_floor": "0" * 5000 + "7"},
            )
            for params in invalid_queries:
                res = await _drive_preview(
                    admin_a, csrf_a, file_id_a, params, expected=422
                )
                assert res.status_code == 422
            assert store.init_calls == 0
            assert store.download_calls == []

            # 2. RBAC: nurse rejected with 403 before provider on both valid and invalid params.
            await _drive_preview(
                nurse_a, nurse_csrf_a, file_id_a, {"explicit_file_floor": "700"}, expected=403
            )
            await _drive_preview(
                nurse_a, nurse_csrf_a, file_id_a, {"explicit_file_floor": "0"}, expected=403
            )
            assert store.init_calls == 0
            assert store.download_calls == []

            after_ops_a = _restricted_read(
                pg15_env["app_url"],
                tid_a,
                "SELECT COUNT(*) FROM tenant_data_operations WHERE tenant_id = %s",
                (tid_a,),
            )
            assert after_ops_a == before_ops_a

            # 3. Tenant isolation: Clinic B admin cannot preview Clinic A's Drive file.
            before_ops_b = _restricted_read(
                pg15_env["app_url"],
                tid_b,
                "SELECT COUNT(*) FROM tenant_data_operations WHERE tenant_id = %s",
                (tid_b,),
            )
            await _drive_preview(
                admin_b, csrf_b, file_id_a, {"explicit_file_floor": "700"}, expected=400
            )
            after_ops_b = _restricted_read(
                pg15_env["app_url"],
                tid_b,
                "SELECT COUNT(*) FROM tenant_data_operations WHERE tenant_id = %s",
                (tid_b,),
            )
            assert after_ops_b == before_ops_b

            # 4. Connection generation check: bump generation mid-download -> rejected 400, 0 new ops.
            def _bump_generation(_fid: str) -> None:
                _system_exec(
                    system_url,
                    "UPDATE tenants SET google_connection_generation = google_connection_generation + 1 WHERE id = %s",
                    (tid_a,),
                )

            store.on_download = _bump_generation
            try:
                await _drive_preview(
                    admin_a,
                    csrf_a,
                    file_id_a,
                    {"explicit_file_floor": "700"},
                    expected=400,
                )
            finally:
                store.on_download = None
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid_a,
                    "SELECT COUNT(*) FROM tenant_data_operations WHERE tenant_id = %s",
                    (tid_a,),
                )
                == before_ops_a
            )

            # 5. Confirmation binding + cross-tenant confirm denial.
            preview = await _drive_preview(
                admin_a,
                csrf_a,
                file_id_a,
                {"explicit_file_floor": "700", "explicit_receipt_floor": "750"},
            )
            preview_data = preview.json()["data"]
            assert preview_data["explicit_file_floor"] == 700
            assert preview_data["explicit_receipt_floor"] == 750
            op_id = preview_data["operation_id"]

            # Clinic B admin cannot confirm Clinic A's Drive-previewed operation.
            await _confirm(admin_b, csrf_b, preview_data, expected=400)

            stored_key = _system_exec(
                system_url,
                "SELECT request_key FROM tenant_data_operations WHERE tenant_id = %s AND id = %s",
                (tid_a, op_id),
                fetch=True,
            )[0][0]
            assert isinstance(stored_key, str) and "700:750" in stored_key
            tampered = stored_key.replace("700:750", "701:750", 1)
            assert tampered != stored_key
            _system_exec(
                system_url,
                "UPDATE tenant_data_operations SET request_key = %s WHERE tenant_id = %s AND id = %s",
                (tampered, tid_a, op_id),
            )
            await _confirm(admin_a, csrf_a, preview_data, expected=400)

            _system_exec(
                system_url,
                "UPDATE tenant_data_operations SET request_key = %s WHERE tenant_id = %s AND id = %s",
                (stored_key, tid_a, op_id),
            )
            await _confirm(admin_a, csrf_a, preview_data)
            assert (
                _restricted_read(
                    pg15_env["app_url"],
                    tid_a,
                    "SELECT status FROM tenant_data_operations WHERE tenant_id = %s AND id = %s",
                    (tid_a, op_id),
                )[0][0]
                == "confirmed"
            )
        finally:
            await admin_a.aclose()
            await nurse_a.aclose()
            await admin_b.aclose()

    _run_async(_run())
