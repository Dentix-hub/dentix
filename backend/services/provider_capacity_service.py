"""Centralized PostgreSQL-backed provider capacity reservation and reconciliation (T018).

Implements system-wide Groq capacity accounting across workers without
conflating commercial clinic quotas (`AIQuotaService` / `D08`) and global free
provider rate/concurrency limits (`SPEC §6` / `D25` / `D26`).

Invariants enforced:
- System-level `assistant_provider_windows` is accessed strictly via the isolated
  `BYPASSRLS` system database role (`SYSTEM_DATABASE_URL` / caller-supplied
  system bind), never by granting privileges to the application role or via any
  `rls.bypass_rls` GUC.
- Fixed lock order: clinic quota (`AIQuotaService`, already committed prior to
  capacity acquisition) -> per-tenant `assistant_request_runs` advisory lock ->
  `assistant_provider_windows` rows locked in canonical ascending
  `(window_kind, window_start_utc)` order (`'day'` before `'minute'`).
- Unverified cross-model limit groups collapse conservatively into a single
  shared pool (`"shared_pool"`) and never sum per-model limits.
- Counters are non-negative (clamped + DB `CheckConstraint >= 0`), double
  reservation / double reconciliation are prevented, and pre-dispatch capacity
  denials return `provider_capacity_unavailable` cleanly with safe retry timing
  and zero leakage of other clinics' usage.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import math
import re
import threading
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from backend.database import (
    sync_system_session_scope,
    system_engine,
    system_session_scope,
)
from backend.models.assistant import (
    AssistantProviderWindow,
    AssistantRequestRun,
    default_diagnostic_expires_at,
)

PROVIDER_CAPACITY_ERROR_CODE = "provider_capacity_unavailable"
DEFAULT_SHARED_LIMIT_GROUP = "shared_pool"
MAX_PROVIDER_WAIT_SECONDS = 30.0
DEFAULT_REQUEST_EST_OVERHEAD_TOKENS = 16
DEFAULT_MESSAGE_OVERHEAD_TOKENS = 4
DEFAULT_CHARS_PER_TOKEN = 2.5
DEFAULT_MAX_OUTPUT_TOKENS = 1024
DEFAULT_RPM_LIMIT = 30
DEFAULT_RPD_LIMIT = 1000
DEFAULT_TPM_LIMIT = 8000
DEFAULT_TPD_LIMIT = 200000
DEFAULT_MAX_CONCURRENCY = 4
_STALE_INFLIGHT_SECONDS = 90
_ADVISORY_LOCK_NAMESPACE = 720018

_DURATION_PART_PATTERN = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)", re.IGNORECASE)
_TERMINAL_RUN_STATES = frozenset({"succeeded", "failed", "uncertain", "cancelled"})
_ACTIVE_RUN_STATES = frozenset({"pending", "dispatched"})


def _as_utc(dt: Optional[datetime] = None) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _clamp_window_id(value: str, max_len: int = 64) -> str:
    clean = (value or "").strip()
    if len(clean) <= max_len:
        return clean
    return clean[:max_len]


def _coerce_positive_int(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"Profile limit field '{field_name}' must be a positive integer.")
    return int(value)


def _coerce_nonneg_int_header(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    text_val = str(value).strip()
    if not text_val or not text_val.isdigit():
        return None
    parsed = int(text_val)
    return parsed if parsed >= 0 else None


def parse_reset_duration_seconds(raw_value: Any) -> Optional[float]:
    """Parse provider reset durations like '1s', '250ms', '1m30s', or numeric seconds."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, (int, float)):
        val = float(raw_value)
        return max(0.0, min(val, 86400.0)) if math.isfinite(val) and val >= 0 else None

    raw = str(raw_value).strip()
    if not raw:
        return None
    try:
        numeric = float(raw)
        return max(0.0, min(numeric, 86400.0)) if math.isfinite(numeric) and numeric >= 0 else None
    except ValueError:
        pass

    matches = list(_DURATION_PART_PATTERN.finditer(raw))
    if not matches:
        return None
    covered = "".join(m.group(0) for m in matches)
    if covered.lower() != raw.lower():
        return None
    total = 0.0
    for match in matches:
        amount = float(match.group(1))
        unit = match.group(2).lower()
        if unit == "ms":
            total += amount / 1000.0
        elif unit == "s":
            total += amount
        elif unit == "m":
            total += amount * 60.0
        elif unit == "h":
            total += amount * 3600.0
    return max(0.0, min(total, 86400.0))


def parse_retry_after_seconds(raw_value: Any, *, now_utc: Optional[datetime] = None) -> Optional[float]:
    """Parse Retry-After header values (numeric seconds, duration tokens, or HTTP dates)."""
    duration = parse_reset_duration_seconds(raw_value)
    if duration is not None:
        return duration
    if raw_value is None:
        return None
    raw = str(raw_value).strip()
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    now = _as_utc(now_utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = (dt.astimezone(timezone.utc) - now).total_seconds()
    return max(0.0, min(delta, 86400.0))


@dataclass(frozen=True)
class LimitGroupSpec:
    """Resolved conservative capacity specification for a profile limit group."""

    limit_group: str = DEFAULT_SHARED_LIMIT_GROUP
    rpm: int = DEFAULT_RPM_LIMIT
    rpd: int = DEFAULT_RPD_LIMIT
    tpm: int = DEFAULT_TPM_LIMIT
    tpd: int = DEFAULT_TPD_LIMIT
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    max_concurrency_per_clinic: int = 2
    max_concurrency_per_user: int = 2
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    limit_group_verified: bool = False


def resolve_limit_specs_from_profile_data(
    data: Mapping[str, Any],
    *,
    allowlist: Sequence[str],
) -> Tuple[LimitGroupSpec, Dict[str, LimitGroupSpec]]:
    """Extract conservative shared-or-verified limit specs from verified profile JSON."""
    raw_limits = (
        data.get("capacity_limits")
        if data.get("capacity_limits") is not None
        else data.get("limits")
        if data.get("limits") is not None
        else data.get("limits_per_displayed_model")
    )

    def _parse_limit_dict(src: Mapping[str, Any]) -> Dict[str, int]:
        rpm = _coerce_positive_int(
            src.get("requests_per_minute", src.get("rpm", DEFAULT_RPM_LIMIT)),
            field_name="requests_per_minute",
        )
        rpd = _coerce_positive_int(
            src.get("requests_per_day", src.get("rpd", DEFAULT_RPD_LIMIT)),
            field_name="requests_per_day",
        )
        tpm = _coerce_positive_int(
            src.get("tokens_per_minute", src.get("tpm", DEFAULT_TPM_LIMIT)),
            field_name="tokens_per_minute",
        )
        tpd = _coerce_positive_int(
            src.get("tokens_per_day", src.get("tpd", DEFAULT_TPD_LIMIT)),
            field_name="tokens_per_day",
        )
        max_conc = _coerce_positive_int(
            src.get("max_concurrency", DEFAULT_MAX_CONCURRENCY),
            field_name="max_concurrency",
        )
        default_per_clinic = max(1, max_conc // 2) if max_conc >= 2 else 1
        max_per_clinic = _coerce_positive_int(
            src.get("max_concurrency_per_clinic", default_per_clinic),
            field_name="max_concurrency_per_clinic",
        )
        max_per_clinic = min(max_conc, max_per_clinic)
        max_per_user = _coerce_positive_int(
            src.get("max_concurrency_per_user", max_per_clinic),
            field_name="max_concurrency_per_user",
        )
        max_per_user = min(max_per_clinic, max_per_user)
        max_out = _coerce_positive_int(
            src.get("max_output_tokens", DEFAULT_MAX_OUTPUT_TOKENS),
            field_name="max_output_tokens",
        )
        return {
            "rpm": rpm,
            "rpd": rpd,
            "tpm": tpm,
            "tpd": tpd,
            "max_concurrency": max_conc,
            "max_concurrency_per_clinic": max_per_clinic,
            "max_concurrency_per_user": max_per_user,
            "max_output_tokens": max_out,
        }

    base_vals: Dict[str, int]
    if raw_limits is None:
        base_vals = _parse_limit_dict({})
    elif isinstance(raw_limits, Mapping):
        nested_model_dicts = [
            v
            for k, v in raw_limits.items()
            if isinstance(v, Mapping) and k in set(allowlist)
        ]
        if nested_model_dicts:
            parsed_models = [_parse_limit_dict(d) for d in nested_model_dicts]
            # Conservative minimum across displayed models; never add limits together.
            base_vals = {
                key: min(item[key] for item in parsed_models)
                for key in parsed_models[0]
            }
        else:
            base_vals = _parse_limit_dict(raw_limits)
    else:
        raise ValueError("Profile limits configuration must be an object.")

    cross_note = str(data.get("cross_model_limit_groups") or "").strip().upper()
    limit_groups_verified = (
        data.get("limit_groups_verified") is True
        and not cross_note.startswith("UNKNOWN")
    )
    raw_groups = data.get("limit_groups")
    model_specs: Dict[str, LimitGroupSpec] = {}

    if (
        limit_groups_verified
        and isinstance(raw_groups, Mapping)
        and allowlist
        and all(
            isinstance(raw_groups.get(m), Mapping)
            and isinstance(raw_groups[m].get("limit_group"), str)
            and raw_groups[m]["limit_group"].strip()
            for m in allowlist
        )
    ):
        for model_name in allowlist:
            entry = raw_groups[model_name]
            merged = dict(base_vals)
            for k in (
                "requests_per_minute",
                "rpm",
                "requests_per_day",
                "rpd",
                "tokens_per_minute",
                "tpm",
                "tokens_per_day",
                "tpd",
                "max_concurrency",
                "max_concurrency_per_clinic",
                "max_concurrency_per_user",
                "max_output_tokens",
            ):
                if k in entry:
                    merged[k] = entry[k]
            parsed = _parse_limit_dict(merged)
            model_specs[model_name] = LimitGroupSpec(
                limit_group=_clamp_window_id(entry["limit_group"]),
                limit_group_verified=True,
                **parsed,
            )
        default_spec = model_specs[allowlist[0]]
        return default_spec, model_specs

    shared_spec = LimitGroupSpec(
        limit_group=DEFAULT_SHARED_LIMIT_GROUP,
        limit_group_verified=False,
        **base_vals,
    )
    return shared_spec, {m: shared_spec for m in allowlist}


@dataclass(frozen=True)
class ProviderTokenEstimate:
    """Pre-dispatch conservative input and reserved output token budget."""

    estimated_input_tokens: int
    estimated_output_tokens: int

    @property
    def estimated_total_tokens(self) -> int:
        return self.estimated_input_tokens + self.estimated_output_tokens


def estimate_request_tokens(
    messages: Sequence[Mapping[str, Any]],
    *,
    max_tokens: Optional[int] = None,
    profile_max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
) -> ProviderTokenEstimate:
    """Conservatively estimate prompt/tool/context tokens and reserve bounded completion output."""
    total_chars = 0
    for msg in messages:
        role = msg.get("role")
        if isinstance(role, str):
            total_chars += len(role)
        content = msg.get("content")
        if isinstance(content, str):
            total_chars += len(content)
        elif content is not None:
            total_chars += len(str(content))

    estimated_input = max(
        1,
        math.ceil(total_chars / DEFAULT_CHARS_PER_TOKEN)
        + DEFAULT_MESSAGE_OVERHEAD_TOKENS * max(1, len(messages))
        + DEFAULT_REQUEST_EST_OVERHEAD_TOKENS,
    )
    cap = max(1, int(profile_max_output_tokens))
    if max_tokens is not None and not isinstance(max_tokens, bool) and max_tokens > 0:
        reserved_output = min(int(max_tokens), cap)
    else:
        reserved_output = cap
    return ProviderTokenEstimate(
        estimated_input_tokens=estimated_input,
        estimated_output_tokens=max(1, reserved_output),
    )


class ProviderCapacityUnavailableError(Exception):
    """Fail-closed denial raised when shared provider capacity cannot be reserved."""

    error_code = PROVIDER_CAPACITY_ERROR_CODE

    def __init__(
        self,
        *,
        retry_after_seconds: int,
        reason: str,
        safe_message: Optional[str] = None,
        exact_wait_seconds: Optional[float] = None,
    ) -> None:
        self.retry_after_seconds = max(1, int(retry_after_seconds))
        self.exact_wait_seconds = (
            max(0.0, float(exact_wait_seconds))
            if exact_wait_seconds is not None
            else float(self.retry_after_seconds)
        )
        self.reason = reason
        # Safe user-facing message: never discloses clinic counts, token totals, or other tenants.
        self.safe_message = safe_message or (
            "سعة مزوّد الذكاء الاصطناعي مشغولة مؤقتاً. "
            f"يرجى إعادة المحاولة بعد {self.retry_after_seconds} ثانية."
        )
        super().__init__(self.safe_message)


@dataclass
class ProviderCapacityLease:
    """Active global provider window reservation bound to a single dispatch attempt."""

    lease_id: str
    provider_profile_id: str
    limit_group: str
    model_name: str
    minute_window_id: str
    day_window_id: str
    minute_start_utc: datetime
    day_start_utc: datetime
    minute_end_utc: datetime
    day_end_utc: datetime
    limit_spec: LimitGroupSpec
    reserved_requests: int
    reserved_input_tokens: int
    reserved_output_tokens: int
    reserved_concurrency: int
    tenant_id: Optional[int] = None
    user_id: Optional[int] = None
    client_request_id: Optional[str] = None
    request_run_id: Optional[str] = None
    reconciled: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)


def _window_bounds(now_utc: datetime) -> Tuple[Tuple[str, datetime, datetime], ...]:
    """Return canonical sorted window keys: ('day', ...) before ('minute', ...)."""
    now = _as_utc(now_utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    min_start = now.replace(second=0, microsecond=0)
    min_end = min_start + timedelta(minutes=1)
    return (
        ("day", day_start, day_end),
        ("minute", min_start, min_end),
    )


def _is_usable_sqlalchemy_bind(bind: Any) -> bool:
    return isinstance(bind, (Session, AsyncSession, Engine, AsyncEngine))


def _resolve_schema_scoped_test_system_bind(
    system_bind: Any,
    app_bind: Any,
) -> Any:
    """Use an isolated schema-translated test engine when no PG system bind is active."""
    if _is_usable_sqlalchemy_bind(system_bind):
        return system_bind
    if not _is_usable_sqlalchemy_bind(app_bind):
        return None
    target_engine: Any = app_bind
    if isinstance(app_bind, Session):
        target_engine = app_bind.get_bind()
    elif isinstance(app_bind, AsyncSession):
        target_engine = app_bind.bind
    get_opts = getattr(target_engine, "get_execution_options", None)
    schema_map = get_opts().get("schema_translate_map") if callable(get_opts) else None
    target_dialect = getattr(getattr(target_engine, "dialect", None), "name", "")
    default_sys_dialect = getattr(getattr(system_engine, "dialect", None), "name", "")
    if (
        schema_map
        and target_dialect == "postgresql"
        and default_sys_dialect != "postgresql"
    ):
        return target_engine
    return None


@contextmanager
def _resolve_sync_system_session(
    system_session: Optional[Session] = None,
    system_bind: Any = None,
    app_bind: Any = None,
):
    if system_session is not None:
        yield system_session, False
        return
    resolved_bind = _resolve_schema_scoped_test_system_bind(system_bind, app_bind)
    if _is_usable_sqlalchemy_bind(resolved_bind):
        if isinstance(resolved_bind, Session):
            yield resolved_bind, False
            return
        local_maker = sessionmaker(bind=resolved_bind, autoflush=False, autocommit=False)
        session = local_maker()
        try:
            yield session, True
        finally:
            session.close()
        return
    with sync_system_session_scope() as session:
        yield session, True


def _upsert_and_lock_windows_sync(
    session: Session,
    *,
    provider_profile_id: str,
    limit_group: str,
    window_specs: Sequence[Tuple[str, datetime, datetime]],
) -> Dict[Tuple[str, datetime], AssistantProviderWindow]:
    """Upsert and FOR-UPDATE lock window rows in canonical sorted order."""
    ordered = sorted(window_specs, key=lambda item: (item[0], item[1]))
    dialect_name = getattr(getattr(session.get_bind(), "dialect", None), "name", "")
    is_postgres = dialect_name == "postgresql"

    if is_postgres:
        for kind, w_start, w_end in ordered:
            stmt = (
                pg_insert(AssistantProviderWindow)
                .values(
                    id=str(uuid.uuid4()),
                    provider_profile_id=provider_profile_id,
                    limit_group=limit_group,
                    window_kind=kind,
                    window_start_utc=w_start,
                    window_end_utc=w_end,
                    estimated_requests=0,
                    actual_requests=0,
                    estimated_input_tokens=0,
                    estimated_output_tokens=0,
                    actual_input_tokens=0,
                    actual_output_tokens=0,
                    reserved_concurrency=0,
                    version=1,
                )
                .on_conflict_do_nothing(
                    constraint="uq_assistant_provider_windows_identity"
                )
            )
            session.execute(stmt)
    else:
        for kind, w_start, w_end in ordered:
            existing = session.execute(
                select(AssistantProviderWindow).where(
                    AssistantProviderWindow.provider_profile_id == provider_profile_id,
                    AssistantProviderWindow.limit_group == limit_group,
                    AssistantProviderWindow.window_kind == kind,
                    AssistantProviderWindow.window_start_utc == w_start,
                )
            ).scalar_one_or_none()
            if existing is None:
                try:
                    with session.begin_nested():
                        session.add(
                            AssistantProviderWindow(
                                id=str(uuid.uuid4()),
                                provider_profile_id=provider_profile_id,
                                limit_group=limit_group,
                                window_kind=kind,
                                window_start_utc=w_start,
                                window_end_utc=w_end,
                            )
                        )
                        session.flush()
                except IntegrityError:
                    pass

    rows_by_key: Dict[Tuple[str, datetime], AssistantProviderWindow] = {}
    for kind, w_start, _w_end in ordered:
        query = select(AssistantProviderWindow).where(
            AssistantProviderWindow.provider_profile_id == provider_profile_id,
            AssistantProviderWindow.limit_group == limit_group,
            AssistantProviderWindow.window_kind == kind,
            AssistantProviderWindow.window_start_utc == w_start,
        )
        if is_postgres:
            query = query.with_for_update()
        row = session.execute(query).scalar_one()
        rows_by_key[(kind, _as_utc(w_start))] = row
    return rows_by_key


def _bind_request_run_rls_sync(
    session: Session,
    *,
    tenant_id: int,
    user_id: int,
) -> None:
    dialect_name = getattr(getattr(session.get_bind(), "dialect", None), "name", "")
    if dialect_name == "postgresql":
        session.execute(
            text(
                "SELECT set_config('rls.tenant_id', :tid, true), "
                "set_config('rls.user_id', :uid, true)"
            ),
            {"tid": str(int(tenant_id)), "uid": str(int(user_id))},
        )
        session.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :tid)"),
            {"ns": _ADVISORY_LOCK_NAMESPACE, "tid": int(tenant_id)},
        )


def _acquire_request_run_slot_sync(
    session: Session,
    *,
    tenant_id: int,
    user_id: int,
    client_request_id: str,
    ai_reservation_id: Optional[str],
    conversation_id: Optional[str],
    provider_profile_id: str,
    limit_group: str,
    model_name: str,
    estimate: ProviderTokenEstimate,
    limit_spec: LimitGroupSpec,
    now_utc: datetime,
) -> str:
    """Enforce per-clinic/per-user fairness and prevent duplicate active request runs."""
    now = _as_utc(now_utc)
    _bind_request_run_rls_sync(session, tenant_id=tenant_id, user_id=user_id)

    existing = session.execute(
        select(AssistantRequestRun).where(
            AssistantRequestRun.tenant_id == tenant_id,
            AssistantRequestRun.owner_user_id == user_id,
            AssistantRequestRun.client_request_id == client_request_id,
        )
    ).scalar_one_or_none()
    if existing is not None and existing.dispatch_state != "capacity_blocked":
        raise ProviderCapacityUnavailableError(
            retry_after_seconds=1,
            reason="duplicate_request_run",
        )

    stale_cutoff = now - timedelta(seconds=_STALE_INFLIGHT_SECONDS)
    active_clinic_runs = session.execute(
        select(func.count(AssistantRequestRun.id)).where(
            AssistantRequestRun.tenant_id == tenant_id,
            AssistantRequestRun.dispatch_state.in_(tuple(_ACTIVE_RUN_STATES)),
            AssistantRequestRun.updated_at >= stale_cutoff,
        )
    ).scalar_one()
    if int(active_clinic_runs or 0) >= limit_spec.max_concurrency_per_clinic:
        raise ProviderCapacityUnavailableError(
            retry_after_seconds=1,
            reason="clinic_concurrency_fair_share",
        )

    active_user_runs = session.execute(
        select(func.count(AssistantRequestRun.id)).where(
            AssistantRequestRun.tenant_id == tenant_id,
            AssistantRequestRun.owner_user_id == user_id,
            AssistantRequestRun.dispatch_state.in_(tuple(_ACTIVE_RUN_STATES)),
            AssistantRequestRun.updated_at >= stale_cutoff,
        )
    ).scalar_one()
    if int(active_user_runs or 0) >= limit_spec.max_concurrency_per_user:
        raise ProviderCapacityUnavailableError(
            retry_after_seconds=1,
            reason="user_concurrency_fair_share",
        )

    if existing is not None:
        existing.dispatch_state = "pending"
        existing.attempt_count = int(existing.attempt_count or 0) + 1
        existing.estimated_input_tokens = estimate.estimated_input_tokens
        existing.estimated_output_tokens = estimate.estimated_output_tokens
        existing.provider_profile_id = provider_profile_id
        existing.limit_group = limit_group
        existing.model_name = model_name[:64]
        existing.ai_reservation_id = ai_reservation_id
        existing.conversation_id = conversation_id
        existing.safe_error_code = None
        existing.completed_at = None
        existing.updated_at = now
        flag_modified(existing, "updated_at")
        session.flush()
        return existing.id

    run_id = str(uuid.uuid4())
    session.add(
        AssistantRequestRun(
            id=run_id,
            tenant_id=tenant_id,
            owner_user_id=user_id,
            client_request_id=client_request_id[:64],
            conversation_id=conversation_id,
            ai_reservation_id=ai_reservation_id,
            provider_profile_id=provider_profile_id,
            limit_group=limit_group,
            model_name=model_name[:64],
            dispatch_state="pending",
            attempt_count=1,
            retry_count=0,
            estimated_input_tokens=estimate.estimated_input_tokens,
            estimated_output_tokens=estimate.estimated_output_tokens,
            diagnostic_expires_at=default_diagnostic_expires_at(),
            created_at=now,
            updated_at=now,
        )
    )
    session.flush()
    return run_id


def _update_request_run_state_sync(
    session: Session,
    *,
    tenant_id: int,
    user_id: int,
    run_id: str,
    dispatch_state: str,
    provider_window_id: Optional[str] = None,
    actual_input_tokens: Optional[int] = None,
    actual_output_tokens: Optional[int] = None,
    actual_total_tokens: Optional[int] = None,
    latency_ms: Optional[int] = None,
    provider_request_ref: Optional[str] = None,
    safe_error_code: Optional[str] = None,
    now_utc: Optional[datetime] = None,
) -> Optional[str]:
    """Update an existing tenant/owner request_run and return its prior dispatch_state."""
    now = _as_utc(now_utc)
    _bind_request_run_rls_sync(session, tenant_id=tenant_id, user_id=user_id)
    query = select(AssistantRequestRun).where(
        AssistantRequestRun.id == run_id,
        AssistantRequestRun.tenant_id == tenant_id,
        AssistantRequestRun.owner_user_id == user_id,
    )
    dialect_name = getattr(getattr(session.get_bind(), "dialect", None), "name", "")
    if dialect_name == "postgresql":
        query = query.with_for_update()
    run = session.execute(query).scalar_one_or_none()
    if run is None:
        return None
    prior_state = run.dispatch_state
    if prior_state in _TERMINAL_RUN_STATES:
        return prior_state

    run.dispatch_state = dispatch_state
    run.updated_at = now
    flag_modified(run, "updated_at")
    if provider_window_id is not None:
        run.provider_window_id = provider_window_id
    if dispatch_state == "dispatched" and run.dispatched_at is None:
        run.dispatched_at = now
    if dispatch_state in _TERMINAL_RUN_STATES or dispatch_state == "capacity_blocked":
        completed = now
        if run.dispatched_at is not None and _as_utc(run.dispatched_at) > completed:
            completed = _as_utc(run.dispatched_at)
        run.completed_at = completed
    if actual_input_tokens is not None:
        run.actual_input_tokens = max(0, int(actual_input_tokens))
    if actual_output_tokens is not None:
        run.actual_output_tokens = max(0, int(actual_output_tokens))
    if actual_total_tokens is not None:
        run.actual_total_tokens = max(0, int(actual_total_tokens))
    if latency_ms is not None:
        run.latency_ms = max(0, int(latency_ms))
    if provider_request_ref:
        run.provider_request_ref = str(provider_request_ref)[:128]
    if safe_error_code:
        run.safe_error_code = str(safe_error_code)[:64]
    session.flush()
    return prior_state


class ProviderCapacityService:
    """Atomic shared-provider reserve/reconcile engine backed by PostgreSQL."""

    @classmethod
    def _reserve_windows_core_sync(
        cls,
        sys_session: Session,
        *,
        provider_profile_id: str,
        limit_spec: LimitGroupSpec,
        model_name: str,
        estimate: ProviderTokenEstimate,
        now_utc: datetime,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
        client_request_id: Optional[str] = None,
        request_run_id: Optional[str] = None,
    ) -> ProviderCapacityLease:
        now = _as_utc(now_utc)
        windows_meta = _window_bounds(now)
        day_start = windows_meta[0][1]
        day_end = windows_meta[0][2]
        min_start = windows_meta[1][1]
        min_end = windows_meta[1][2]

        total_est = estimate.estimated_total_tokens
        if total_est > limit_spec.tpm or total_est > limit_spec.tpd:
            raise ProviderCapacityUnavailableError(
                retry_after_seconds=60,
                reason="request_exceeds_window_limit",
            )

        rows = _upsert_and_lock_windows_sync(
            sys_session,
            provider_profile_id=provider_profile_id,
            limit_group=limit_spec.limit_group,
            window_specs=windows_meta,
        )
        day_row = rows[("day", day_start)]
        min_row = rows[("minute", min_start)]

        # 1. Explicit cooldown checks from prior 429 or remaining==0 resets
        for label, row in (("day", day_row), ("minute", min_row)):
            if row.reset_at_utc is not None:
                reset_utc = _as_utc(row.reset_at_utc)
                if reset_utc > now:
                    exact_sec = (reset_utc - now).total_seconds()
                    wait_sec = max(1, math.ceil(exact_sec))
                    raise ProviderCapacityUnavailableError(
                        retry_after_seconds=wait_sec,
                        exact_wait_seconds=exact_sec,
                        reason=f"provider_reset_cooldown_{label}",
                    )

        # 2. Check day window requests & tokens
        day_used_req = int(day_row.estimated_requests) + int(day_row.actual_requests)
        day_used_tok = (
            int(day_row.estimated_input_tokens)
            + int(day_row.estimated_output_tokens)
            + int(day_row.actual_input_tokens)
            + int(day_row.actual_output_tokens)
        )
        day_retry = max(1, math.ceil((day_end - now).total_seconds()))
        if day_used_req + 1 > limit_spec.rpd:
            raise ProviderCapacityUnavailableError(
                retry_after_seconds=day_retry,
                reason="rpd_exhausted",
            )
        if day_used_tok + total_est > limit_spec.tpd:
            raise ProviderCapacityUnavailableError(
                retry_after_seconds=day_retry,
                reason="tpd_exhausted",
            )

        # 3. Check minute concurrency, requests, and tokens
        min_conc = int(min_row.reserved_concurrency)
        min_used_req = int(min_row.estimated_requests) + int(min_row.actual_requests)
        min_used_tok = (
            int(min_row.estimated_input_tokens)
            + int(min_row.estimated_output_tokens)
            + int(min_row.actual_input_tokens)
            + int(min_row.actual_output_tokens)
        )
        min_retry = max(1, math.ceil((min_end - now).total_seconds()))
        if min_row.reset_at_utc is not None and _as_utc(min_row.reset_at_utc) > now:
            min_retry = max(1, math.ceil((_as_utc(min_row.reset_at_utc) - now).total_seconds()))

        if min_conc + 1 > limit_spec.max_concurrency:
            raise ProviderCapacityUnavailableError(
                retry_after_seconds=1,
                reason="concurrency_exhausted",
            )
        if tenant_id is not None and request_run_id is not None:
            stale_cutoff = now - timedelta(seconds=_STALE_INFLIGHT_SECONDS)
            clinic_active: Optional[int] = None
            try:
                with sys_session.begin_nested():
                    clinic_active = sys_session.execute(
                        select(func.count(AssistantRequestRun.id)).where(
                            AssistantRequestRun.tenant_id == tenant_id,
                            AssistantRequestRun.id != request_run_id,
                            AssistantRequestRun.dispatch_state.in_(tuple(_ACTIVE_RUN_STATES)),
                            AssistantRequestRun.updated_at >= stale_cutoff,
                        )
                    ).scalar_one()
            except (ProgrammingError, OperationalError):
                clinic_active = None
            if (
                clinic_active is not None
                and int(clinic_active) >= limit_spec.max_concurrency_per_clinic
            ):
                raise ProviderCapacityUnavailableError(
                    retry_after_seconds=1,
                    reason="clinic_concurrency_fair_share",
                )
        if min_used_req + 1 > limit_spec.rpm:
            raise ProviderCapacityUnavailableError(
                retry_after_seconds=min_retry,
                reason="rpm_exhausted",
            )
        if min_used_tok + total_est > limit_spec.tpm:
            raise ProviderCapacityUnavailableError(
                retry_after_seconds=min_retry,
                reason="tpm_exhausted",
            )

        # 4. Atomic reservation across day & minute rows
        for row in (day_row, min_row):
            row.estimated_requests = max(0, int(row.estimated_requests) + 1)
            row.estimated_input_tokens = max(
                0, int(row.estimated_input_tokens) + estimate.estimated_input_tokens
            )
            row.estimated_output_tokens = max(
                0, int(row.estimated_output_tokens) + estimate.estimated_output_tokens
            )
            row.version = max(1, int(row.version) + 1)
            row.updated_at = now
            flag_modified(row, "updated_at")
        min_row.reserved_concurrency = max(0, int(min_row.reserved_concurrency) + 1)
        sys_session.flush()

        return ProviderCapacityLease(
            lease_id=str(uuid.uuid4()),
            provider_profile_id=provider_profile_id,
            limit_group=limit_spec.limit_group,
            model_name=model_name,
            minute_window_id=min_row.id,
            day_window_id=day_row.id,
            minute_start_utc=min_start,
            day_start_utc=day_start,
            minute_end_utc=min_end,
            day_end_utc=day_end,
            limit_spec=limit_spec,
            reserved_requests=1,
            reserved_input_tokens=estimate.estimated_input_tokens,
            reserved_output_tokens=estimate.estimated_output_tokens,
            reserved_concurrency=1,
            tenant_id=tenant_id,
            user_id=user_id,
            client_request_id=client_request_id,
            request_run_id=request_run_id,
        )

    @classmethod
    def _reconcile_windows_core_sync(
        cls,
        sys_session: Session,
        *,
        lease: ProviderCapacityLease,
        dispatched: bool,
        succeeded: bool,
        uncertain: bool,
        status_code: Optional[int],
        usage: Optional[Any],
        headers: Optional[Mapping[str, Any]],
        now_utc: datetime,
    ) -> None:
        now = _as_utc(now_utc)
        windows_meta = (
            ("day", lease.day_start_utc, lease.day_end_utc),
            ("minute", lease.minute_start_utc, lease.minute_end_utc),
        )
        rows = _upsert_and_lock_windows_sync(
            sys_session,
            provider_profile_id=lease.provider_profile_id,
            limit_group=lease.limit_group,
            window_specs=windows_meta,
        )
        day_row = rows[("day", _as_utc(lease.day_start_utc))]
        min_row = rows[("minute", _as_utc(lease.minute_start_utc))]

        # Always release reserved estimates and concurrency clamped >= 0
        for row in (day_row, min_row):
            row.estimated_requests = max(
                0, int(row.estimated_requests) - int(lease.reserved_requests)
            )
            row.estimated_input_tokens = max(
                0, int(row.estimated_input_tokens) - int(lease.reserved_input_tokens)
            )
            row.estimated_output_tokens = max(
                0, int(row.estimated_output_tokens) - int(lease.reserved_output_tokens)
            )
            row.version = max(1, int(row.version) + 1)
            row.updated_at = now
            flag_modified(row, "updated_at")

        min_row.reserved_concurrency = max(
            0, int(min_row.reserved_concurrency) - int(lease.reserved_concurrency)
        )

        # Actual consumption accounting:
        # - Not dispatched before wire send: 0 actual consumption (fully released).
        # - Uncertain (timeout/crash after possible send): preserve conservative estimate
        #   in actuals (SPEC §6: do not release unverified estimates on timeout alone).
        # - Dispatched & 429 rate-limited: do not invent completion tokens; rely on header/reset.
        # - Dispatched with usage / confirmed non-429 failure: record usage or conservative input.
        prompt_tok = getattr(usage, "prompt_tokens", None) if usage is not None else None
        comp_tok = getattr(usage, "completion_tokens", None) if usage is not None else None
        total_tok = getattr(usage, "total_tokens", None) if usage is not None else None

        add_req = 0
        add_in = 0
        add_out = 0
        if not dispatched:
            add_req = 0
            add_in = 0
            add_out = 0
        elif uncertain:
            add_req = 1
            add_in = max(0, int(lease.reserved_input_tokens))
            add_out = max(0, int(lease.reserved_output_tokens))
        elif status_code == 429:
            add_req = 0
            add_in = 0
            add_out = 0
        else:
            add_req = 1
            if prompt_tok is not None or comp_tok is not None or total_tok is not None:
                add_in = max(0, int(prompt_tok)) if prompt_tok is not None else 0
                if comp_tok is not None:
                    add_out = max(0, int(comp_tok))
                elif total_tok is not None:
                    add_out = max(0, int(total_tok) - add_in)
            elif succeeded:
                add_in = max(0, int(lease.reserved_input_tokens))
                add_out = 0
            else:
                add_in = max(0, int(lease.reserved_input_tokens))
                add_out = 0

        for row in (day_row, min_row):
            row.actual_requests = max(0, int(row.actual_requests) + add_req)
            row.actual_input_tokens = max(0, int(row.actual_input_tokens) + add_in)
            row.actual_output_tokens = max(0, int(row.actual_output_tokens) + add_out)

        # Synchronize header-reported limits/remaining/resets conservatively
        cls._apply_header_reconciliation(
            min_row=min_row,
            day_row=day_row,
            limit_spec=lease.limit_spec,
            status_code=status_code,
            headers=headers or {},
            now_utc=now,
        )
        sys_session.flush()

    @classmethod
    def _apply_header_reconciliation(
        cls,
        *,
        min_row: AssistantProviderWindow,
        day_row: AssistantProviderWindow,
        limit_spec: LimitGroupSpec,
        status_code: Optional[int],
        headers: Mapping[str, Any],
        now_utc: datetime,
    ) -> None:
        normalized = {str(k).lower(): v for k, v in headers.items()}

        rem_req = _coerce_nonneg_int_header(normalized.get("x-ratelimit-remaining-requests"))
        lim_req = _coerce_nonneg_int_header(normalized.get("x-ratelimit-limit-requests"))
        rem_tok = _coerce_nonneg_int_header(normalized.get("x-ratelimit-remaining-tokens"))
        lim_tok = _coerce_nonneg_int_header(normalized.get("x-ratelimit-limit-tokens"))

        reset_req_s = parse_reset_duration_seconds(normalized.get("x-ratelimit-reset-requests"))
        reset_tok_s = parse_reset_duration_seconds(normalized.get("x-ratelimit-reset-tokens"))
        retry_after_s = parse_retry_after_seconds(
            normalized.get("retry-after"),
            now_utc=now_utc,
        )

        # Synchronize floor from header usage (without ever lowering counters below local actuals).
        if lim_req is not None and rem_req is not None and lim_req >= rem_req:
            ext_used_req = lim_req - rem_req
            min_needed = max(0, ext_used_req - int(min_row.estimated_requests))
            if min_needed > int(min_row.actual_requests):
                min_row.actual_requests = min_needed

        if lim_tok is not None and rem_tok is not None and lim_tok >= rem_tok:
            ext_used_tok = lim_tok - rem_tok
            current_min_tok = (
                int(min_row.estimated_input_tokens)
                + int(min_row.estimated_output_tokens)
                + int(min_row.actual_input_tokens)
                + int(min_row.actual_output_tokens)
            )
            if ext_used_tok > current_min_tok:
                delta_tok = ext_used_tok - current_min_tok
                min_row.actual_input_tokens = max(
                    0, int(min_row.actual_input_tokens) + delta_tok
                )

        # Only enforce reset_at_utc cooldown when explicitly rate-limited (429) or exhausted (rem==0)
        cooldown_candidates: List[float] = []
        if status_code == 429:
            if retry_after_s is not None and retry_after_s > 0:
                cooldown_candidates.append(retry_after_s)
            if reset_req_s is not None and reset_req_s > 0:
                cooldown_candidates.append(reset_req_s)
            if reset_tok_s is not None and reset_tok_s > 0:
                cooldown_candidates.append(reset_tok_s)
            if not cooldown_candidates:
                cooldown_candidates.append(1.0)
        else:
            if rem_req == 0 and reset_req_s is not None and reset_req_s > 0:
                cooldown_candidates.append(reset_req_s)
            if rem_tok == 0 and reset_tok_s is not None and reset_tok_s > 0:
                cooldown_candidates.append(reset_tok_s)

        if cooldown_candidates:
            backoff_sec = max(cooldown_candidates)
            candidate_reset = now_utc + timedelta(seconds=backoff_sec)
            target_row = min_row
            if backoff_sec > 3600.0 or (lim_req is not None and lim_req >= limit_spec.rpd):
                target_row = day_row
            existing_reset = _as_utc(target_row.reset_at_utc) if target_row.reset_at_utc else None
            if existing_reset is None or candidate_reset > existing_reset:
                target_row.reset_at_utc = candidate_reset

    @classmethod
    def reserve_capacity(
        cls,
        *,
        account_ref: str,
        limit_spec: LimitGroupSpec,
        model_name: str,
        messages: Sequence[Mapping[str, Any]],
        max_tokens: Optional[int] = None,
        now_utc: Optional[datetime] = None,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
        client_request_id: Optional[str] = None,
        ai_reservation_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        system_session: Optional[Session] = None,
        system_bind: Any = None,
        app_session: Optional[Session] = None,
        app_bind: Any = None,
    ) -> ProviderCapacityLease:
        """Atomically reserve global provider capacity (and optional clinic run fairness) synchronously."""
        now = _as_utc(now_utc)
        profile_id = _clamp_window_id(account_ref)
        estimate = estimate_request_tokens(
            messages,
            max_tokens=max_tokens,
            profile_max_output_tokens=limit_spec.max_output_tokens,
        )

        effective_req_id = (
            client_request_id
            or (f"res:{ai_reservation_id}" if ai_reservation_id else None)
            or str(uuid.uuid4())
        )
        run_id: Optional[str] = None
        owns_app_session = False
        app_sess: Optional[Session] = None

        if tenant_id is not None and user_id is not None and (
            app_session is not None or _is_usable_sqlalchemy_bind(app_bind)
        ):
            if app_session is not None:
                app_sess = app_session
            elif isinstance(app_bind, Session):
                app_sess = app_bind
            elif isinstance(app_bind, Engine):
                app_sess = sessionmaker(bind=app_bind, autoflush=False, autocommit=False)()
                owns_app_session = True

        if app_sess is not None:
            try:
                run_id = _acquire_request_run_slot_sync(
                    app_sess,
                    tenant_id=int(tenant_id),
                    user_id=int(user_id),
                    client_request_id=effective_req_id,
                    ai_reservation_id=ai_reservation_id,
                    conversation_id=conversation_id,
                    provider_profile_id=profile_id,
                    limit_group=limit_spec.limit_group,
                    model_name=model_name,
                    estimate=estimate,
                    limit_spec=limit_spec,
                    now_utc=now,
                )
                if app_session is None:
                    app_sess.commit()
            except ProviderCapacityUnavailableError:
                if app_session is None:
                    app_sess.rollback()
                raise
            except (OperationalError, SQLAlchemyError, RuntimeError) as exc:
                if app_session is None:
                    app_sess.rollback()
                raise ProviderCapacityUnavailableError(
                    retry_after_seconds=1,
                    reason="capacity_store_unavailable",
                ) from exc
            finally:
                if owns_app_session and app_sess is not None:
                    app_sess.close()

        try:
            with _resolve_sync_system_session(
                system_session=system_session,
                system_bind=system_bind,
                app_bind=app_bind or app_session,
            ) as (sys_sess, sys_owned):
                try:
                    lease = cls._reserve_windows_core_sync(
                        sys_sess,
                        provider_profile_id=profile_id,
                        limit_spec=limit_spec,
                        model_name=model_name,
                        estimate=estimate,
                        now_utc=now,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        client_request_id=effective_req_id,
                        request_run_id=run_id,
                    )
                    if sys_owned:
                        sys_sess.commit()
                except ProviderCapacityUnavailableError:
                    if sys_owned:
                        sys_sess.rollback()
                    raise
                except (OperationalError, SQLAlchemyError, RuntimeError) as exc:
                    if sys_owned:
                        sys_sess.rollback()
                    raise ProviderCapacityUnavailableError(
                        retry_after_seconds=1,
                        reason="capacity_store_unavailable",
                    ) from exc
        except ProviderCapacityUnavailableError as exc:
            if run_id is not None and tenant_id is not None and user_id is not None:
                cls._finalize_request_run_sync(
                    tenant_id=int(tenant_id),
                    user_id=int(user_id),
                    run_id=run_id,
                    dispatch_state="capacity_blocked",
                    safe_error_code=exc.error_code,
                    now_utc=now,
                    app_session=app_session,
                    app_bind=app_bind,
                )
            raise

        if run_id is not None and tenant_id is not None and user_id is not None:
            cls._finalize_request_run_sync(
                tenant_id=int(tenant_id),
                user_id=int(user_id),
                run_id=run_id,
                dispatch_state="dispatched",
                provider_window_id=lease.minute_window_id,
                now_utc=now,
                app_session=app_session,
                app_bind=app_bind,
            )

        return lease

    @classmethod
    def _finalize_request_run_sync(
        cls,
        *,
        tenant_id: int,
        user_id: int,
        run_id: str,
        dispatch_state: str,
        provider_window_id: Optional[str] = None,
        actual_input_tokens: Optional[int] = None,
        actual_output_tokens: Optional[int] = None,
        actual_total_tokens: Optional[int] = None,
        latency_ms: Optional[int] = None,
        provider_request_ref: Optional[str] = None,
        safe_error_code: Optional[str] = None,
        now_utc: Optional[datetime] = None,
        app_session: Optional[Session] = None,
        app_bind: Any = None,
    ) -> Optional[str]:
        owns_sess = False
        sess: Optional[Session] = None
        if app_session is not None:
            sess = app_session
        elif isinstance(app_bind, Session):
            sess = app_bind
        elif isinstance(app_bind, Engine):
            sess = sessionmaker(bind=app_bind, autoflush=False, autocommit=False)()
            owns_sess = True
        if sess is None:
            return None
        try:
            prior = _update_request_run_state_sync(
                sess,
                tenant_id=tenant_id,
                user_id=user_id,
                run_id=run_id,
                dispatch_state=dispatch_state,
                provider_window_id=provider_window_id,
                actual_input_tokens=actual_input_tokens,
                actual_output_tokens=actual_output_tokens,
                actual_total_tokens=actual_total_tokens,
                latency_ms=latency_ms,
                provider_request_ref=provider_request_ref,
                safe_error_code=safe_error_code,
                now_utc=now_utc,
            )
            if app_session is None:
                sess.commit()
            return prior
        except Exception:
            if app_session is None:
                sess.rollback()
            raise
        finally:
            if owns_sess:
                sess.close()

    @classmethod
    def reconcile_capacity(
        cls,
        lease: ProviderCapacityLease,
        *,
        dispatched: bool,
        succeeded: bool,
        uncertain: bool,
        status_code: Optional[int] = None,
        usage: Optional[Any] = None,
        headers: Optional[Mapping[str, Any]] = None,
        latency_ms: Optional[int] = None,
        safe_error_code: Optional[str] = None,
        now_utc: Optional[datetime] = None,
        system_session: Optional[Session] = None,
        system_bind: Any = None,
        app_session: Optional[Session] = None,
        app_bind: Any = None,
    ) -> bool:
        """Idempotently reconcile an active capacity lease with actual usage/headers."""
        with lease._lock:
            if lease.reconciled:
                return False
            lease.reconciled = True

        now = _as_utc(now_utc)

        if (
            lease.request_run_id is not None
            and lease.tenant_id is not None
            and lease.user_id is not None
            and (app_session is not None or _is_usable_sqlalchemy_bind(app_bind))
        ):
            target_state = (
                "cancelled"
                if not dispatched
                else "succeeded"
                if succeeded
                else "uncertain"
                if uncertain
                else "failed"
            )
            prompt_tok = getattr(usage, "prompt_tokens", None) if usage is not None else None
            comp_tok = getattr(usage, "completion_tokens", None) if usage is not None else None
            tot_tok = getattr(usage, "total_tokens", None) if usage is not None else None
            req_ref = (headers or {}).get("x-request-id")
            prior = cls._finalize_request_run_sync(
                tenant_id=int(lease.tenant_id),
                user_id=int(lease.user_id),
                run_id=lease.request_run_id,
                dispatch_state=target_state,
                actual_input_tokens=prompt_tok,
                actual_output_tokens=comp_tok,
                actual_total_tokens=tot_tok,
                latency_ms=latency_ms,
                provider_request_ref=str(req_ref) if req_ref else None,
                safe_error_code=safe_error_code,
                now_utc=now,
                app_session=app_session,
                app_bind=app_bind,
            )
            if prior in _TERMINAL_RUN_STATES:
                return False

        with _resolve_sync_system_session(
            system_session=system_session,
            system_bind=system_bind,
            app_bind=app_bind or app_session,
        ) as (sys_sess, sys_owned):
            try:
                cls._reconcile_windows_core_sync(
                    sys_sess,
                    lease=lease,
                    dispatched=dispatched,
                    succeeded=succeeded,
                    uncertain=uncertain,
                    status_code=status_code,
                    usage=usage,
                    headers=headers,
                    now_utc=now,
                )
                if sys_owned:
                    sys_sess.commit()
            except Exception:
                if sys_owned:
                    sys_sess.rollback()
                raise
        return True

    @classmethod
    async def async_reserve_capacity(
        cls,
        *,
        account_ref: str,
        limit_spec: LimitGroupSpec,
        model_name: str,
        messages: Sequence[Mapping[str, Any]],
        max_tokens: Optional[int] = None,
        now_utc: Optional[datetime] = None,
        tenant_id: Optional[int] = None,
        user_id: Optional[int] = None,
        client_request_id: Optional[str] = None,
        ai_reservation_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        system_bind: Any = None,
        app_bind: Any = None,
    ) -> ProviderCapacityLease:
        """Async wrapper reserving shared provider capacity cleanly without open locks."""
        now = _as_utc(now_utc)
        profile_id = _clamp_window_id(account_ref)
        estimate = estimate_request_tokens(
            messages,
            max_tokens=max_tokens,
            profile_max_output_tokens=limit_spec.max_output_tokens,
        )
        effective_req_id = (
            client_request_id
            or (f"res:{ai_reservation_id}" if ai_reservation_id else None)
            or str(uuid.uuid4())
        )
        run_id: Optional[str] = None

        target_app_engine = None
        if isinstance(app_bind, AsyncSession):
            target_app_engine = app_bind.bind
        elif isinstance(app_bind, AsyncEngine):
            target_app_engine = app_bind

        if tenant_id is not None and user_id is not None and target_app_engine is not None:
            async with AsyncSession(bind=target_app_engine, expire_on_commit=False) as app_sess:
                try:
                    run_id = await app_sess.run_sync(
                        lambda s: _acquire_request_run_slot_sync(
                            s,
                            tenant_id=int(tenant_id),
                            user_id=int(user_id),
                            client_request_id=effective_req_id,
                            ai_reservation_id=ai_reservation_id,
                            conversation_id=conversation_id,
                            provider_profile_id=profile_id,
                            limit_group=limit_spec.limit_group,
                            model_name=model_name,
                            estimate=estimate,
                            limit_spec=limit_spec,
                            now_utc=now,
                        )
                    )
                    await app_sess.commit()
                except ProviderCapacityUnavailableError:
                    await app_sess.rollback()
                    raise
                except (OperationalError, SQLAlchemyError, RuntimeError) as exc:
                    await app_sess.rollback()
                    raise ProviderCapacityUnavailableError(
                        retry_after_seconds=1,
                        reason="capacity_store_unavailable",
                    ) from exc

        async def _reserve_via_sys_session(sys_sess: AsyncSession) -> ProviderCapacityLease:
            try:
                lease_obj = await sys_sess.run_sync(
                    lambda s: cls._reserve_windows_core_sync(
                        s,
                        provider_profile_id=profile_id,
                        limit_spec=limit_spec,
                        model_name=model_name,
                        estimate=estimate,
                        now_utc=now,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        client_request_id=effective_req_id,
                        request_run_id=run_id,
                    )
                )
                await sys_sess.commit()
                return lease_obj
            except ProviderCapacityUnavailableError:
                await sys_sess.rollback()
                raise
            except (OperationalError, SQLAlchemyError, RuntimeError) as exc:
                await sys_sess.rollback()
                raise ProviderCapacityUnavailableError(
                    retry_after_seconds=1,
                    reason="capacity_store_unavailable",
                ) from exc

        effective_sys_bind = _resolve_schema_scoped_test_system_bind(
            system_bind, app_bind
        )
        try:
            if isinstance(effective_sys_bind, AsyncEngine):
                async with AsyncSession(bind=effective_sys_bind, expire_on_commit=False) as sys_sess:
                    lease = await _reserve_via_sys_session(sys_sess)
            elif isinstance(effective_sys_bind, AsyncSession):
                lease = await _reserve_via_sys_session(effective_sys_bind)
            elif isinstance(effective_sys_bind, Engine):
                with _resolve_sync_system_session(system_bind=effective_sys_bind) as (sys_sess, sys_owned):
                    try:
                        lease = cls._reserve_windows_core_sync(
                            sys_sess,
                            provider_profile_id=profile_id,
                            limit_spec=limit_spec,
                            model_name=model_name,
                            estimate=estimate,
                            now_utc=now,
                            tenant_id=tenant_id,
                            user_id=user_id,
                            client_request_id=effective_req_id,
                            request_run_id=run_id,
                        )
                        if sys_owned:
                            sys_sess.commit()
                    except ProviderCapacityUnavailableError:
                        if sys_owned:
                            sys_sess.rollback()
                        raise
            else:
                try:
                    async with system_session_scope() as sys_sess:
                        lease = await _reserve_via_sys_session(sys_sess)
                except RuntimeError as exc:
                    raise ProviderCapacityUnavailableError(
                        retry_after_seconds=1,
                        reason="capacity_store_unavailable",
                    ) from exc
        except ProviderCapacityUnavailableError as exc:
            err_code = exc.error_code
            if run_id is not None and tenant_id is not None and user_id is not None and target_app_engine is not None:
                async with AsyncSession(bind=target_app_engine, expire_on_commit=False) as app_sess:
                    await app_sess.run_sync(
                        lambda s: _update_request_run_state_sync(
                            s,
                            tenant_id=int(tenant_id),
                            user_id=int(user_id),
                            run_id=run_id,
                            dispatch_state="capacity_blocked",
                            safe_error_code=err_code,
                            now_utc=now,
                        )
                    )
                    await app_sess.commit()
            raise

        if run_id is not None and tenant_id is not None and user_id is not None and target_app_engine is not None:
            async with AsyncSession(bind=target_app_engine, expire_on_commit=False) as app_sess:
                await app_sess.run_sync(
                    lambda s: _update_request_run_state_sync(
                        s,
                        tenant_id=int(tenant_id),
                        user_id=int(user_id),
                        run_id=run_id,
                        dispatch_state="dispatched",
                        provider_window_id=lease.minute_window_id,
                        now_utc=now,
                    )
                )
                await app_sess.commit()

        return lease

    @classmethod
    async def async_reconcile_capacity(
        cls,
        lease: ProviderCapacityLease,
        *,
        dispatched: bool,
        succeeded: bool,
        uncertain: bool,
        status_code: Optional[int] = None,
        usage: Optional[Any] = None,
        headers: Optional[Mapping[str, Any]] = None,
        latency_ms: Optional[int] = None,
        safe_error_code: Optional[str] = None,
        now_utc: Optional[datetime] = None,
        system_bind: Any = None,
        app_bind: Any = None,
    ) -> bool:
        """Async idempotent reconciliation for an active capacity lease."""
        with lease._lock:
            if lease.reconciled:
                return False
            lease.reconciled = True

        now = _as_utc(now_utc)
        target_app_engine = None
        if isinstance(app_bind, AsyncSession):
            target_app_engine = app_bind.bind
        elif isinstance(app_bind, AsyncEngine):
            target_app_engine = app_bind

        if (
            lease.request_run_id is not None
            and lease.tenant_id is not None
            and lease.user_id is not None
            and target_app_engine is not None
        ):
            target_state = (
                "cancelled"
                if not dispatched
                else "succeeded"
                if succeeded
                else "uncertain"
                if uncertain
                else "failed"
            )
            prompt_tok = getattr(usage, "prompt_tokens", None) if usage is not None else None
            comp_tok = getattr(usage, "completion_tokens", None) if usage is not None else None
            tot_tok = getattr(usage, "total_tokens", None) if usage is not None else None
            req_ref = (headers or {}).get("x-request-id")
            async with AsyncSession(bind=target_app_engine, expire_on_commit=False) as app_sess:
                prior = await app_sess.run_sync(
                    lambda s: _update_request_run_state_sync(
                        s,
                        tenant_id=int(lease.tenant_id),
                        user_id=int(lease.user_id),
                        run_id=lease.request_run_id,
                        dispatch_state=target_state,
                        actual_input_tokens=prompt_tok,
                        actual_output_tokens=comp_tok,
                        actual_total_tokens=tot_tok,
                        latency_ms=latency_ms,
                        provider_request_ref=str(req_ref) if req_ref else None,
                        safe_error_code=safe_error_code,
                        now_utc=now,
                    )
                )
                await app_sess.commit()
            if prior in _TERMINAL_RUN_STATES:
                return False

        async def _reconcile_via_sys_session(sys_sess: AsyncSession) -> None:
            try:
                await sys_sess.run_sync(
                    lambda s: cls._reconcile_windows_core_sync(
                        s,
                        lease=lease,
                        dispatched=dispatched,
                        succeeded=succeeded,
                        uncertain=uncertain,
                        status_code=status_code,
                        usage=usage,
                        headers=headers,
                        now_utc=now,
                    )
                )
                await sys_sess.commit()
            except Exception:
                await sys_sess.rollback()
                raise

        effective_sys_bind = _resolve_schema_scoped_test_system_bind(
            system_bind, app_bind
        )
        if isinstance(effective_sys_bind, AsyncEngine):
            async with AsyncSession(bind=effective_sys_bind, expire_on_commit=False) as sys_sess:
                await _reconcile_via_sys_session(sys_sess)
        elif isinstance(effective_sys_bind, AsyncSession):
            await _reconcile_via_sys_session(effective_sys_bind)
        elif isinstance(effective_sys_bind, Engine):
            with _resolve_sync_system_session(system_bind=effective_sys_bind) as (sys_sess, sys_owned):
                try:
                    cls._reconcile_windows_core_sync(
                        sys_sess,
                        lease=lease,
                        dispatched=dispatched,
                        succeeded=succeeded,
                        uncertain=uncertain,
                        status_code=status_code,
                        usage=usage,
                        headers=headers,
                        now_utc=now,
                    )
                    if sys_owned:
                        sys_sess.commit()
                except Exception:
                    if sys_owned:
                        sys_sess.rollback()
                    raise
        else:
            async with system_session_scope() as sys_sess:
                await _reconcile_via_sys_session(sys_sess)
        return True
