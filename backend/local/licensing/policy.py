"""LocalLicensePolicy: runtime evaluation of offline `.dlic` licenses."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import threading
import time
from typing import Any

from backend.local.licensing import keys as licensing_keys
from backend.local.licensing.activation_code import decode_activation_code_to_dlic_bytes
from backend.local.licensing.hardware import (
    HardwareFingerprintProvider,
    compute_hw_hashes,
    count_hardware_matches,
    get_default_fingerprint_provider,
)
from backend.local.licensing.request_code import encode_request_code
from backend.local.licensing.verifier import (
    LicenseFormatError,
    LicensePayload,
    parse_and_verify_dlic,
)
from backend.local.state import (
    delete_local_setting_sync,
    get_local_setting_sync,
    set_local_setting_sync,
)
from backend.services.commercial_decision import (
    CommercialDecision,
    CommercialReasonCode,
    OperationClass,
)
from backend.core.commercial_registry import (
    CAPABILITY_REGISTRY,
    canonicalize_capability_key,
)

HW_MISMATCH_GRACE_DAYS = 7
CLOCK_ROLLBACK_TOLERANCE_SECONDS = 300  # 5 minutes tolerance for NTP/jitter
CLOCK_HIGH_WATER_WRITE_INTERVAL_SECONDS = 60
STATUS_CACHE_TTL_SECONDS = 30.0


def get_local_data_dir() -> Path:
    configured = os.getenv("DENTIX_DATA_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return Path.cwd() / "local_data"


def get_license_file_path() -> Path:
    explicit = os.getenv("DENTIX_LICENSE_PATH", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    return get_local_data_dir() / "config" / "license.dlic"


def get_installation_id() -> str:
    env_id = os.getenv("DENTIX_INSTALLATION_ID", "").strip()
    if env_id:
        return env_id
    stored = get_local_setting_sync("local.installation_id")
    if stored:
        return stored
    import uuid

    generated = str(uuid.uuid4())
    try:
        set_local_setting_sync("local.installation_id", generated, "Generated local installation ID")
    except Exception:
        pass
    return generated


def generate_request_code(
    *,
    installation_id: str | None = None,
    provider: HardwareFingerprintProvider | None = None,
) -> tuple[str, str, list[str]]:
    inst_id = installation_id or get_installation_id()
    hw_provider = provider or get_default_fingerprint_provider()
    components = hw_provider.collect()
    hw_hashes = compute_hw_hashes(components, inst_id)
    code = encode_request_code(inst_id, hw_hashes)
    return code, inst_id, hw_hashes


@dataclass(frozen=True)
class LocalLicenseStatus:
    state: str  # active | hw_mismatch_grace | hw_mismatch_readonly | trial_expired_readonly | unlicensed | invalid
    can_write: bool
    can_read_clinical: bool
    seats: int | None
    tier: str | None
    license_type: str | None
    customer: str | None
    license_id: str | None
    issued_at: str | None
    updates_until: str | None
    expires_at: str | None
    single_component_changed: bool
    hw_matches: int
    grace_days_remaining: int | None
    clock_rollback_detected: bool
    message_ar: str
    message_en: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "can_write": self.can_write,
            "can_read_clinical": self.can_read_clinical,
            "seats": self.seats,
            "tier": self.tier,
            "license_type": self.license_type,
            "customer": self.customer,
            "license_id": self.license_id,
            "issued_at": self.issued_at,
            "updates_until": self.updates_until,
            "expires_at": self.expires_at,
            "single_component_changed": self.single_component_changed,
            "hw_matches": self.hw_matches,
            "grace_days_remaining": self.grace_days_remaining,
            "clock_rollback_detected": self.clock_rollback_detected,
            "message_ar": self.message_ar,
            "message_en": self.message_en,
        }


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except Exception:
        return None


def _advance_monotonic_clock(now: datetime) -> tuple[datetime, bool]:
    """Maintain `local.clock_high_water` in `system_settings` and detect rollback."""
    now_utc = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    stored_raw = get_local_setting_sync("local.clock_high_water")
    stored = _parse_iso_utc(stored_raw)
    if stored is None:
        try:
            set_local_setting_sync("local.clock_high_water", now_utc.isoformat(), "Monotonic clock high-water mark")
        except Exception:
            pass
        return now_utc, False

    if now_utc < stored - timedelta(seconds=CLOCK_ROLLBACK_TOLERANCE_SECONDS):
        return stored, True

    if now_utc >= stored + timedelta(seconds=CLOCK_HIGH_WATER_WRITE_INTERVAL_SECONDS):
        try:
            set_local_setting_sync("local.clock_high_water", now_utc.isoformat(), "Monotonic clock high-water mark")
        except Exception:
            pass
    return max(now_utc, stored), False


class LocalLicensePolicy:
    """Authoritative offline licensing evaluator for Local Edition."""

    _status_cache_lock = threading.Lock()
    _status_cache: tuple[tuple[Any, ...], float, datetime, LocalLicenseStatus] | None = None

    @classmethod
    def invalidate_cache(cls) -> None:
        """Clear the short-TTL cached license evaluation result."""
        with cls._status_cache_lock:
            cls._status_cache = None

    @classmethod
    def _runtime_cache_key(cls, target_path: Path) -> tuple[Any, ...]:
        try:
            st = target_path.stat()
            file_sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            file_sig = None
        return (
            str(target_path),
            file_sig,
            licensing_keys.EMBEDDED_PUBLIC_KEY_B64,
            os.getenv("DENTIX_INSTALLATION_ID", "").strip(),
        )

    @classmethod
    def _get_cached_status(
        cls,
        cache_key: tuple[Any, ...],
        wall_now: datetime,
    ) -> LocalLicenseStatus | None:
        mono_now = time.monotonic()
        with cls._status_cache_lock:
            cached = cls._status_cache
        if cached is None:
            return None
        cached_key, expires_mono, cached_wall, cached_status = cached
        if cached_key != cache_key or mono_now >= expires_mono:
            return None
        if wall_now < cached_wall - timedelta(seconds=CLOCK_ROLLBACK_TOLERANCE_SECONDS):
            return None
        if (
            cached_status.license_type == "trial"
            and cached_status.state != "trial_expired_readonly"
            and cached_status.expires_at
        ):
            exp_dt = _parse_iso_utc(cached_status.expires_at)
            if exp_dt is not None and wall_now >= exp_dt:
                return None
        return cached_status

    @classmethod
    def evaluate_status(
        cls,
        *,
        now: datetime | None = None,
        license_path: Path | None = None,
        public_key_b64: str | None = None,
        provider: HardwareFingerprintProvider | None = None,
        installation_id: str | None = None,
    ) -> LocalLicenseStatus:
        use_cache = (
            now is None
            and license_path is None
            and public_key_b64 is None
            and provider is None
            and installation_id is None
        )
        target_path = license_path or get_license_file_path()
        current_wall = now or datetime.now(timezone.utc)
        cache_key = cls._runtime_cache_key(target_path) if use_cache else None

        if use_cache and cache_key is not None:
            cached_status = cls._get_cached_status(cache_key, current_wall)
            if cached_status is not None:
                return cached_status

        result = cls._evaluate_status_uncached(
            current_wall=current_wall,
            target_path=target_path,
            public_key_b64=public_key_b64,
            provider=provider,
            installation_id=installation_id,
        )
        if use_cache and cache_key is not None:
            with cls._status_cache_lock:
                cls._status_cache = (
                    cache_key,
                    time.monotonic() + STATUS_CACHE_TTL_SECONDS,
                    current_wall,
                    result,
                )
        return result

    @classmethod
    def _evaluate_status_uncached(
        cls,
        *,
        current_wall: datetime,
        target_path: Path,
        public_key_b64: str | None = None,
        provider: HardwareFingerprintProvider | None = None,
        installation_id: str | None = None,
    ) -> LocalLicenseStatus:
        effective_now, clock_rollback = _advance_monotonic_clock(current_wall)

        if not target_path.is_file():
            return LocalLicenseStatus(
                state="unlicensed",
                can_write=False,
                can_read_clinical=True,
                seats=None,
                tier=None,
                license_type=None,
                customer=None,
                license_id=None,
                issued_at=None,
                updates_until=None,
                expires_at=None,
                single_component_changed=False,
                hw_matches=0,
                grace_days_remaining=None,
                clock_rollback_detected=clock_rollback,
                message_ar="النسخة غير مفعلة. يرجى تفعيل الترخيص للتمكن من إضافة أو تعديل البيانات.",
                message_en="Software is not activated. Activate a valid license to enable writes.",
            )

        try:
            parsed: LicensePayload = parse_and_verify_dlic(
                target_path.read_bytes(),
                public_key_b64=public_key_b64,
            )
        except LicenseFormatError as exc:
            return LocalLicenseStatus(
                state="invalid",
                can_write=False,
                can_read_clinical=True,
                seats=None,
                tier=None,
                license_type=None,
                customer=None,
                license_id=None,
                issued_at=None,
                updates_until=None,
                expires_at=None,
                single_component_changed=False,
                hw_matches=0,
                grace_days_remaining=None,
                clock_rollback_detected=clock_rollback,
                message_ar=f"ملف الترخيص غير صالح: {exc}",
                message_en="License file is invalid or tampered.",
            )

        hw_provider = provider or get_default_fingerprint_provider()
        components = hw_provider.collect()
        # Match against the license's installation_id if local env/setting differs or matches
        actual_hw = compute_hw_hashes(components, parsed.installation_id)
        matches = count_hardware_matches(parsed.hw, actual_hw)
        inst_id = installation_id or get_installation_id()
        inst_matches = (inst_id.strip().lower() == parsed.installation_id.strip().lower())

        # Hardware match check: requires >= 2-of-3 component matches and same installation_id
        hw_ok = (matches >= 2) and inst_matches
        if hw_ok:
            if get_local_setting_sync("local.hw_mismatch_since") is not None:
                try:
                    delete_local_setting_sync("local.hw_mismatch_since")
                except Exception:
                    pass
        else:
            since_raw = get_local_setting_sync("local.hw_mismatch_since")
            since_dt = _parse_iso_utc(since_raw)
            if since_dt is None:
                since_dt = effective_now
                try:
                    set_local_setting_sync(
                        "local.hw_mismatch_since",
                        since_dt.isoformat(),
                        "First detected hardware mismatch timestamp",
                    )
                except Exception:
                    pass
            elapsed = max(effective_now - since_dt, timedelta(0))
            grace_limit = timedelta(days=HW_MISMATCH_GRACE_DAYS)
            if elapsed < grace_limit:
                remaining_seconds = (grace_limit - elapsed).total_seconds()
                days_left = max(1, int(math.ceil(remaining_seconds / 86400.0)))
                return LocalLicenseStatus(
                    state="hw_mismatch_grace",
                    can_write=True,
                    can_read_clinical=True,
                    seats=parsed.seats,
                    tier=parsed.tier,
                    license_type=parsed.license_type,
                    customer=parsed.customer,
                    license_id=parsed.license_id,
                    issued_at=parsed.issued_at.isoformat(),
                    updates_until=parsed.updates_until.isoformat() if parsed.updates_until else None,
                    expires_at=parsed.expires_at.isoformat() if parsed.expires_at else None,
                    single_component_changed=False,
                    hw_matches=matches if inst_matches else 0,
                    grace_days_remaining=days_left,
                    clock_rollback_detected=clock_rollback,
                    message_ar=(
                        f"تنبيه: الترخيص لا يطابق هذا الجهاز، تواصل مع الدعم الفني خلال {days_left} يوم "
                        "قبل تحويل النظام إلى وضع القراءة فقط."
                    ),
                    message_en=f"Hardware mismatch: {days_left} day(s) of grace remaining before read-only mode.",
                )

            return LocalLicenseStatus(
                state="hw_mismatch_readonly",
                can_write=False,
                can_read_clinical=True,
                seats=parsed.seats,
                tier=parsed.tier,
                license_type=parsed.license_type,
                customer=parsed.customer,
                license_id=parsed.license_id,
                issued_at=parsed.issued_at.isoformat(),
                updates_until=parsed.updates_until.isoformat() if parsed.updates_until else None,
                expires_at=parsed.expires_at.isoformat() if parsed.expires_at else None,
                single_component_changed=False,
                hw_matches=matches if inst_matches else 0,
                grace_days_remaining=0,
                clock_rollback_detected=clock_rollback,
                message_ar="الترخيص لا يطابق هذا الجهاز وتم تجاوز مهلة الـ 7 أيام. يرجى تثبيت ترخيص جديد.",
                message_en="Hardware mismatch grace expired; system is read-only until a valid license is installed.",
            )

        # Trial expiry check (clock rollback cannot extend due to effective_now = max(now, high_water))
        if parsed.license_type == "trial" and parsed.expires_at is not None:
            if effective_now >= parsed.expires_at:
                return LocalLicenseStatus(
                    state="trial_expired_readonly",
                    can_write=False,
                    can_read_clinical=True,
                    seats=parsed.seats,
                    tier=parsed.tier,
                    license_type=parsed.license_type,
                    customer=parsed.customer,
                    license_id=parsed.license_id,
                    issued_at=parsed.issued_at.isoformat(),
                    updates_until=parsed.updates_until.isoformat() if parsed.updates_until else None,
                    expires_at=parsed.expires_at.isoformat(),
                    single_component_changed=(matches == 2),
                    hw_matches=matches,
                    grace_days_remaining=None,
                    clock_rollback_detected=clock_rollback,
                    message_ar="انتهت الفترة التجريبية. النظام الآن في وضع القراءة فقط — جميع السجلات الطبية متاحة للقراءة.",
                    message_en="Trial period expired. System is in read-only mode; clinical history remains readable.",
                )

        # Active (perpetual runs forever even if clock rollback or updates_until passed)
        return LocalLicenseStatus(
            state="active",
            can_write=True,
            can_read_clinical=True,
            seats=parsed.seats,
            tier=parsed.tier,
            license_type=parsed.license_type,
            customer=parsed.customer,
            license_id=parsed.license_id,
            issued_at=parsed.issued_at.isoformat(),
            updates_until=parsed.updates_until.isoformat() if parsed.updates_until else None,
            expires_at=parsed.expires_at.isoformat() if parsed.expires_at else None,
            single_component_changed=(matches == 2),
            hw_matches=matches,
            grace_days_remaining=None,
            clock_rollback_detected=clock_rollback,
            message_ar=(
                "تنبيه: تم رصد تغيير في ساعة النظام. يرجى ضبط التاريخ والوقت."
                if clock_rollback
                else "الترخيص مفعّل ويعمل بشكل طبيعي"
            ),
            message_en="License is active.",
        )

    @classmethod
    def install_license_bytes(
        cls,
        raw_content: bytes,
        *,
        license_path: Path | None = None,
        public_key_b64: str | None = None,
        provider: HardwareFingerprintProvider | None = None,
        installation_id: str | None = None,
    ) -> LocalLicenseStatus:
        """Verify Ed25519 signature + hardware match before atomically installing `.dlic`."""
        parsed = parse_and_verify_dlic(raw_content, public_key_b64=public_key_b64)

        inst_id = installation_id or get_installation_id()
        if parsed.installation_id.strip().lower() != inst_id.strip().lower():
            raise LicenseFormatError("الترخيص غير مرتبط بمعرّف التثبيت الحالي لهذا الجهاز")

        hw_provider = provider or get_default_fingerprint_provider()
        actual_hw = compute_hw_hashes(hw_provider.collect(), parsed.installation_id)
        if count_hardware_matches(parsed.hw, actual_hw) < 2:
            raise LicenseFormatError("الترخيص لا يطابق بصمة مكونات هذا الجهاز")

        target_path = license_path or get_license_file_path()
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_suffix(".dlic.tmp")
        tmp_path.write_bytes(raw_content)
        tmp_path.replace(target_path)

        try:
            delete_local_setting_sync("local.hw_mismatch_since")
        except Exception:
            pass

        cls.invalidate_cache()

        return cls.evaluate_status(
            license_path=target_path,
            public_key_b64=public_key_b64,
            provider=hw_provider,
            installation_id=inst_id,
        )

    @classmethod
    def install_license_code(
        cls,
        activation_code: str,
        *,
        license_path: Path | None = None,
        public_key_b64: str | None = None,
        provider: HardwareFingerprintProvider | None = None,
        installation_id: str | None = None,
    ) -> LocalLicenseStatus:
        """Decode a `DLIC1-...` text activation code (or raw `.dlic` JSON) and install it."""
        raw_bytes = decode_activation_code_to_dlic_bytes(activation_code)
        return cls.install_license_bytes(
            raw_bytes,
            license_path=license_path,
            public_key_b64=public_key_b64,
            provider=provider,
            installation_id=installation_id,
        )

    @classmethod
    def get_seat_limit(
        cls,
        *,
        license_path: Path | None = None,
        public_key_b64: str | None = None,
        provider: HardwareFingerprintProvider | None = None,
    ) -> int:
        status = cls.evaluate_status(
            license_path=license_path,
            public_key_b64=public_key_b64,
            provider=provider,
        )
        if status.seats is not None:
            return status.seats
        # Before license installation (e.g. step 1 of setup wizard), allow only the initial owner seat.
        return 1

    @classmethod
    def evaluate_capability(
        cls,
        tenant: Any,
        capability: str,
        operation: str = OperationClass.WRITE_BUSINESS.value,
        now: datetime | None = None,
        status: LocalLicenseStatus | None = None,
    ) -> CommercialDecision:
        canon_cap = canonicalize_capability_key(capability) or capability
        defn = CAPABILITY_REGISTRY.get(canon_cap)
        is_clinical_read = (
            canon_cap == "clinical" and operation == OperationClass.READ_HISTORY.value
        )
        tenant_id = getattr(tenant, "id", 0) or 0

        if is_clinical_read:
            return CommercialDecision(
                tenant_id=tenant_id,
                capability=canon_cap,
                operation=operation,
                allowed=True,
                proposed_allowed=True,
                is_shadow=False,
                mode="enforce",
                reason_code=CommercialReasonCode.CLINICAL_HISTORY_INVARIANT,
                explanation_en="Clinical history reads are always allowed in Local Edition.",
                explanation_ar="قراءة السجلات الطبية السابقة متاحة دائماً.",
                commercial_grant=True,
                subscription_state_allowed=True,
                rollout_allowed=True,
                emergency_denied=False,
                is_clinical_history_read=True,
                plan_name="local",
            )

        resolved_status = status if status is not None else cls.evaluate_status(now=now)
        allowed = resolved_status.can_write
        if defn is not None and not defn.is_sellable:
            allowed = False

        reason_code = (
            CommercialReasonCode.ALLOWED
            if allowed
            else CommercialReasonCode.SUBSCRIPTION_EXPIRED
        )
        return CommercialDecision(
            tenant_id=tenant_id,
            capability=canon_cap,
            operation=operation,
            allowed=allowed,
            proposed_allowed=allowed,
            is_shadow=False,
            mode="enforce",
            reason_code=reason_code,
            explanation_en=resolved_status.message_en,
            explanation_ar=resolved_status.message_ar,
            commercial_grant=allowed,
            subscription_state_allowed=allowed,
            rollout_allowed=True,
            emergency_denied=False,
            is_clinical_history_read=False,
            plan_name=resolved_status.tier or "local",
            diagnostics=resolved_status.to_dict(),
        )
