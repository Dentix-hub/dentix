"""Tenant-local business-day helpers.

DENTIX currently stores most financial/clinical event timestamps as UTC by
convention in timezone-naive ``DateTime`` columns, while appointments are
stored as clinic-local wall-clock datetimes.  These helpers keep those two
semantics explicit and DST-safe.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TENANT_TIMEZONE = "Africa/Cairo"


def validate_timezone_name(timezone_name: str) -> str:
    """Validate and return an IANA timezone name.

    Write paths should use this strict validator. Runtime read paths may use
    :func:`resolve_timezone` to preserve legacy tenants if stored data is
    missing or invalid.
    """
    if not timezone_name or not timezone_name.strip():
        raise ValueError("Timezone is required")

    normalized = timezone_name.strip()
    try:
        ZoneInfo(normalized)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Invalid IANA timezone: {normalized}") from exc
    return normalized


def resolve_timezone(timezone_name: str | None) -> ZoneInfo:
    """Resolve a stored timezone, falling back safely for legacy data."""
    candidate = (timezone_name or DEFAULT_TENANT_TIMEZONE).strip()
    try:
        return ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TENANT_TIMEZONE)


def _normalize_now_utc(now_utc: datetime | None) -> datetime:
    """Return an aware UTC datetime for deterministic calculations."""
    value = now_utc or datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def tenant_local_date(
    timezone_name: str | None,
    *,
    now_utc: datetime | None = None,
) -> date:
    """Return the tenant's current calendar date."""
    tz = resolve_timezone(timezone_name)
    return _normalize_now_utc(now_utc).astimezone(tz).date()


def tenant_day_utc_bounds_naive(
    timezone_name: str | None,
    *,
    local_date: date | None = None,
    now_utc: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Return ``[start, end)`` UTC bounds for one tenant-local day.

    The project currently persists the affected instant-like timestamps in
    timezone-naive ``DateTime`` columns. Therefore UTC boundaries are returned
    as naive UTC datetimes to match the existing database contract.

    The end boundary is built from *next local midnight* independently instead
    of ``start + timedelta(days=1)`` so DST 23/25-hour days remain correct.
    """
    tz = resolve_timezone(timezone_name)
    business_date = local_date or tenant_local_date(timezone_name, now_utc=now_utc)
    next_date = business_date + timedelta(days=1)

    local_start = datetime.combine(business_date, time.min, tzinfo=tz)
    local_end = datetime.combine(next_date, time.min, tzinfo=tz)

    utc_start = local_start.astimezone(timezone.utc).replace(tzinfo=None)
    utc_end = local_end.astimezone(timezone.utc).replace(tzinfo=None)
    return utc_start, utc_end


def tenant_day_local_naive_bounds(
    timezone_name: str | None,
    *,
    local_date: date | None = None,
    now_utc: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Return local-naive ``[start, end)`` bounds for appointment wall time."""
    business_date = local_date or tenant_local_date(timezone_name, now_utc=now_utc)
    next_date = business_date + timedelta(days=1)
    return (
        datetime.combine(business_date, time.min),
        datetime.combine(next_date, time.min),
    )


def serialize_utc_datetime(value: datetime | None) -> str | None:
    """Serialize a UTC-by-convention datetime with an explicit UTC marker."""
    if value is None:
        return None
    aware = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return aware.isoformat().replace("+00:00", "Z")


def utc_now_naive() -> datetime:
    """Return the canonical UTC-naive timestamp used by legacy DateTime fields."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


_RELATIVE_DATE_OFFSETS: dict[str, int] = {
    "today": 0,
    "اليوم": 0,
    "النهارده": 0,
    "النهاردة": 0,
    "tomorrow": 1,
    "بكرة": 1,
    "بكره": 1,
    "غدا": 1,
    "غداً": 1,
    "day after tomorrow": 2,
    "after tomorrow": 2,
    "بعد بكرة": 2,
    "بعد بكره": 2,
    "بعد غد": 2,
    "next week": 7,
    "الأسبوع القادم": 7,
    "الاسبوع القادم": 7,
    "الاسبوع الجاي": 7,
    "الأسبوع الجاي": 7,
}

_VAGUE_TIME_WORDS: frozenset[str] = frozenset(
    {
        "morning",
        "afternoon",
        "evening",
        "night",
        "noon",
        "midnight",
        "صباحا",
        "صباحاً",
        "الصبح",
        "صباح",
        "مساء",
        "مساءً",
        "بليل",
        "بالليل",
        "الظهر",
        "بعد الظهر",
        "العصر",
        "المغرب",
        "العشاء",
    }
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_WITH_OFFSET_RE = re.compile(
    r"^(?P<hh>\d{1,2}):(?P<mm>\d{2})(?::(?P<ss>\d{2})(?:\.\d+)?)?(?P<tz>[Zz]|[+-]\d{2}:?\d{2})?$"
)
_AMPM_TIME_RE = re.compile(
    r"^(?P<hh>\d{1,2})(?::(?P<mm>\d{2}))?\s*(?P<ampm>am|pm|a\.m\.|p\.m\.|ص|صباحا|صباحاً|م|مساء|مساءً|بليل|بالليل)$",
    re.IGNORECASE,
)
_BARE_HOUR_RE = re.compile(r"^\d{1,2}$")


@dataclass(frozen=True)
class ParsedClinicDateTime:
    """Canonicalized appointment date/time result in a clinic timezone."""

    timezone_name: str
    local_date: date | None
    local_time: time | None
    local_naive_dt: datetime | None
    canonical_date: str | None
    canonical_time: str | None
    scheduled_at_local: str | None
    warnings: tuple[str, ...]
    is_dst_fold: bool = False
    is_dst_gap: bool = False
    has_explicit_offset: bool = False


def resolve_canonical_timezone_name(timezone_name: str | None) -> str:
    """Return canonical IANA timezone key after safe legacy fallback."""
    return resolve_timezone(timezone_name).key


def tenant_local_now(
    timezone_name: str | None,
    *,
    now_utc: datetime | None = None,
) -> datetime:
    """Return current clinic-local aware datetime."""
    tz = resolve_timezone(timezone_name)
    return _normalize_now_utc(now_utc).astimezone(tz)


class InvalidClinicLocalTimeError(ValueError):
    """Raised when a naive clinic-local datetime falls in a DST gap."""

    code = "dst_gap_nonexistent_time"


def to_clinic_local_naive(value: datetime | None, timezone_name: str | None) -> datetime | None:
    """Normalize an incoming datetime to clinic-local wall clock (naive).

    Aware datetimes (e.g. ISO strings ending in ``Z`` or ``+02:00``) are
    converted into the clinic timezone *first*.  Naive values are already
    clinic-local wall clock by contract and are returned unchanged.
    """
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(resolve_timezone(timezone_name)).replace(tzinfo=None)
    return value


def validate_and_normalize_clinic_datetime(
    value: datetime | None,
    timezone_name: str | None,
) -> tuple[datetime | None, dict]:
    """Validate DST rules and normalize a datetime to clinic-local naive wall clock.

    - Non-existent DST gap times (e.g., Cairo ``2025-04-25 00:30``) raise
      :class:`InvalidClinicLocalTimeError`.
    - Ambiguous DST fold times (e.g., Cairo ``2025-10-30 23:30``) resolve
      deterministically to ``fold=0`` (first occurrence) with disclosure metadata.
    """
    if value is None:
        return None, {"is_dst_fold": False, "is_dst_gap": False}

    tz = resolve_timezone(timezone_name)
    if value.tzinfo is not None:
        local_aware = value.astimezone(tz)
        local_naive = local_aware.replace(tzinfo=None)
        u0 = local_naive.replace(tzinfo=tz, fold=0).astimezone(timezone.utc)
        u1 = local_naive.replace(tzinfo=tz, fold=1).astimezone(timezone.utc)
        is_fold = u0 != u1
        meta: dict = {
            "is_dst_fold": is_fold,
            "is_dst_gap": False,
            "timezone": tz.key,
        }
        if is_fold:
            meta["resolved_fold"] = int(local_aware.fold)
            meta["warning"] = "dst_ambiguous_fold_resolved_explicit_offset"
        return local_naive, meta

    # Naive clinic-local wall clock: check DST gap and fold.
    cand0 = value.replace(tzinfo=tz, fold=0)
    cand1 = value.replace(tzinfo=tz, fold=1)
    rt0 = cand0.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None)
    rt1 = cand1.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None)
    if rt0 != value and rt1 != value:
        raise InvalidClinicLocalTimeError(
            f"Local time {value.isoformat()} does not exist in timezone {tz.key} due to DST transition."
        )

    u0 = cand0.astimezone(timezone.utc)
    u1 = cand1.astimezone(timezone.utc)
    if u0 != u1:
        return value, {
            "is_dst_fold": True,
            "is_dst_gap": False,
            "resolved_fold": 0,
            "timezone": tz.key,
            "warning": "dst_ambiguous_fold_resolved_first_occurrence",
        }
    return value, {"is_dst_fold": False, "is_dst_gap": False, "timezone": tz.key}


def clinic_local_now_naive(
    timezone_name: str | None,
    *,
    now_utc: datetime | None = None,
) -> datetime:
    """Return the current clinic-local wall-clock time as a naive datetime."""
    return _normalize_now_utc(now_utc).astimezone(resolve_timezone(timezone_name)).replace(tzinfo=None)


def _format_utc_offset(delta: timedelta | None) -> str:
    if delta is None:
        return "+00:00"
    total_seconds = int(delta.total_seconds())
    sign = "+" if total_seconds >= 0 else "-"
    total_seconds = abs(total_seconds)
    hours, rem = divmod(total_seconds, 3600)
    minutes = rem // 60
    return f"{sign}{hours:02d}:{minutes:02d}"


def _parse_iso_datetime_maybe_aware(raw_value: str) -> tuple[datetime | None, bool]:
    text = raw_value.strip()
    if "T" not in text and " " not in text:
        return None, False
    normalized = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None, False
    return parsed, parsed.tzinfo is not None


def _parse_offset_str(offset_raw: str) -> timezone | None:
    token = offset_raw.strip()
    if token.upper() == "Z":
        return timezone.utc
    if len(token) == 5 and token[0] in ("+", "-"):
        token = f"{token[:3]}:{token[3:]}"
    try:
        dt = datetime.fromisoformat(f"2000-01-01T00:00:00{token}")
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return timezone(dt.utcoffset() or timedelta(0))


def _parse_time_token(raw_time: str) -> tuple[time | None, timezone | None, str | None]:
    """Parse canonical or natural-language time into (local_time, explicit_tz, warning)."""
    cleaned = " ".join(raw_time.strip().split())
    if not cleaned:
        return None, None, None
    lowered = cleaned.lower()
    if lowered in _VAGUE_TIME_WORDS:
        return None, None, "ambiguous_time"
    if _BARE_HOUR_RE.match(lowered):
        return None, None, "ambiguous_time"

    ampm_match = _AMPM_TIME_RE.match(cleaned)
    if ampm_match:
        hour = int(ampm_match.group("hh"))
        minute = int(ampm_match.group("mm") or "0")
        marker = ampm_match.group("ampm").lower()
        if hour < 1 or hour > 12 or minute > 59:
            return None, None, "invalid_time"
        is_pm = marker in {"pm", "p.m.", "م", "مساء", "مساءً", "بليل", "بالليل"}
        if is_pm and hour < 12:
            hour += 12
        elif not is_pm and hour == 12:
            hour = 0
        return time(hour, minute), None, None

    iso_match = _TIME_WITH_OFFSET_RE.match(cleaned)
    if iso_match:
        hour = int(iso_match.group("hh"))
        minute = int(iso_match.group("mm"))
        second = int(iso_match.group("ss") or "0")
        if hour > 23 or minute > 59 or second > 59:
            return None, None, "invalid_time"
        tz_token = iso_match.group("tz")
        explicit_tz = _parse_offset_str(tz_token) if tz_token else None
        if tz_token and explicit_tz is None:
            return None, None, "invalid_time"
        return time(hour, minute, second), explicit_tz, None

    return None, None, "invalid_time"


def _inspect_dst_wall_clock(
    tz: ZoneInfo,
    wall_naive: datetime,
) -> tuple[bool, bool]:
    """Return (is_dst_gap, is_dst_fold) for a naive local wall-clock datetime."""
    dt0 = wall_naive.replace(tzinfo=tz, fold=0)
    dt1 = wall_naive.replace(tzinfo=tz, fold=1)
    utc0 = dt0.astimezone(timezone.utc)
    utc1 = dt1.astimezone(timezone.utc)
    round0 = utc0.astimezone(tz).replace(tzinfo=None)
    round1 = utc1.astimezone(tz).replace(tzinfo=None)
    is_gap = (round0 != wall_naive) and (round1 != wall_naive)
    is_fold = (not is_gap) and (utc0 != utc1)
    return is_gap, is_fold


def parse_clinic_appointment_datetime(
    raw_date: str | None,
    raw_time: str | None,
    timezone_name: str | None,
    *,
    now_utc: datetime | None = None,
) -> ParsedClinicDateTime:
    """Canonicalize appointment date/time inputs using the clinic's timezone.

    Preserves explicit timezone offsets cleanly, resolves relative Arabic/English
    day words against clinic-local calendar dates, rejects vague times, and flags
    DST gaps (``nonexistent_local_time``) and un-disambiguated DST fold hours
    (``ambiguous_dst_time``).
    """
    tz = resolve_timezone(timezone_name)
    tz_key = tz.key
    warnings: list[str] = []

    date_text = (raw_date or "").strip() if isinstance(raw_date, str) else ""
    time_text = (raw_time or "").strip() if isinstance(raw_time, str) else ""

    parsed_date_dt, date_dt_aware = (
        _parse_iso_datetime_maybe_aware(date_text) if date_text else (None, False)
    )
    parsed_time_dt, time_dt_aware = (
        _parse_iso_datetime_maybe_aware(time_text) if time_text else (None, False)
    )

    resolved_aware: datetime | None = None
    parsed_date_only: date | None = None
    parsed_time_only: time | None = None
    explicit_time_tz: timezone | None = None
    has_explicit_offset = False

    if parsed_date_dt is not None:
        if date_dt_aware:
            resolved_aware = parsed_date_dt.astimezone(tz)
            has_explicit_offset = True
        else:
            parsed_date_only = parsed_date_dt.date()
            parsed_time_only = parsed_date_dt.time()
    elif date_text:
        lowered_date = " ".join(date_text.lower().split())
        if lowered_date in _RELATIVE_DATE_OFFSETS:
            base_day = tenant_local_date(tz_key, now_utc=now_utc)
            parsed_date_only = base_day + timedelta(days=_RELATIVE_DATE_OFFSETS[lowered_date])
        elif _ISO_DATE_RE.match(date_text):
            try:
                parsed_date_only = date.fromisoformat(date_text)
            except ValueError:
                warnings.append("invalid_date")
        else:
            warnings.append("invalid_date")

    if parsed_time_dt is not None:
        if time_dt_aware:
            time_clinic = parsed_time_dt.astimezone(tz)
            if resolved_aware is not None:
                delta_s = abs(
                    (
                        resolved_aware.astimezone(timezone.utc)
                        - time_clinic.astimezone(timezone.utc)
                    ).total_seconds()
                )
                if delta_s > 60:
                    warnings.append("conflicting_date_and_time")
            elif parsed_date_only is not None:
                if time_clinic.date() != parsed_date_only:
                    warnings.append("conflicting_date_and_time")
                else:
                    resolved_aware = time_clinic
                    has_explicit_offset = True
            else:
                resolved_aware = time_clinic
                has_explicit_offset = True
        else:
            if parsed_date_only is not None and parsed_time_dt.date() != parsed_date_only:
                warnings.append("conflicting_date_and_time")
            elif resolved_aware is not None:
                if (
                    parsed_time_dt.date() != resolved_aware.date()
                    or (parsed_time_dt.hour, parsed_time_dt.minute)
                    != (resolved_aware.hour, resolved_aware.minute)
                ):
                    warnings.append("conflicting_date_and_time")
            else:
                parsed_date_only = parsed_time_dt.date()
                parsed_time_only = parsed_time_dt.time()
    elif time_text:
        tok_time, tok_tz, tok_warn = _parse_time_token(time_text)
        if tok_warn:
            warnings.append(tok_warn)
        elif tok_time is not None:
            if resolved_aware is not None:
                if tok_tz is not None:
                    candidate_aware = datetime.combine(
                        resolved_aware.date(), tok_time, tzinfo=tok_tz
                    ).astimezone(tz)
                    delta_s = abs(
                        (
                            candidate_aware.astimezone(timezone.utc)
                            - resolved_aware.astimezone(timezone.utc)
                        ).total_seconds()
                    )
                    if delta_s > 60:
                        warnings.append("conflicting_date_and_time")
                elif (tok_time.hour, tok_time.minute) != (
                    resolved_aware.hour,
                    resolved_aware.minute,
                ):
                    warnings.append("conflicting_date_and_time")
            else:
                if (
                    parsed_time_only is not None
                    and (parsed_time_only.hour, parsed_time_only.minute)
                    != (tok_time.hour, tok_time.minute)
                ):
                    warnings.append("conflicting_date_and_time")
                else:
                    parsed_time_only = tok_time
                    explicit_time_tz = tok_tz

    # Combine explicit local date + time with explicit offset if present.
    if (
        not warnings
        and resolved_aware is None
        and parsed_date_only is not None
        and parsed_time_only is not None
        and explicit_time_tz is not None
    ):
        resolved_aware = datetime.combine(
            parsed_date_only, parsed_time_only, tzinfo=explicit_time_tz
        ).astimezone(tz)
        has_explicit_offset = True

    if warnings:
        return ParsedClinicDateTime(
            timezone_name=tz_key,
            local_date=parsed_date_only or (resolved_aware.date() if resolved_aware else None),
            local_time=parsed_time_only or (resolved_aware.time() if resolved_aware else None),
            local_naive_dt=None,
            canonical_date=parsed_date_only.isoformat() if parsed_date_only else None,
            canonical_time=None,
            scheduled_at_local=None,
            warnings=tuple(dict.fromkeys(warnings)),
            has_explicit_offset=has_explicit_offset,
        )

    if resolved_aware is not None:
        local_naive = resolved_aware.replace(tzinfo=None, second=0, microsecond=0)
        is_gap, is_fold = _inspect_dst_wall_clock(tz, local_naive)
        canonical_date = local_naive.date().isoformat()
        hhmm = local_naive.strftime("%H:%M")
        if is_fold:
            offset_str = _format_utc_offset(resolved_aware.utcoffset())
            canonical_time = f"{hhmm}{offset_str}"
        else:
            canonical_time = hhmm
        return ParsedClinicDateTime(
            timezone_name=tz_key,
            local_date=local_naive.date(),
            local_time=local_naive.time(),
            local_naive_dt=local_naive,
            canonical_date=canonical_date,
            canonical_time=canonical_time,
            scheduled_at_local=f"{canonical_date}T{canonical_time}",
            warnings=(),
            is_dst_fold=is_fold,
            is_dst_gap=is_gap,
            has_explicit_offset=True,
        )

    if parsed_date_only is not None and parsed_time_only is not None:
        local_naive = datetime.combine(
            parsed_date_only,
            time(parsed_time_only.hour, parsed_time_only.minute),
        )
        is_gap, is_fold = _inspect_dst_wall_clock(tz, local_naive)
        canonical_date = local_naive.date().isoformat()
        canonical_time = local_naive.strftime("%H:%M")
        if is_gap:
            return ParsedClinicDateTime(
                timezone_name=tz_key,
                local_date=local_naive.date(),
                local_time=local_naive.time(),
                local_naive_dt=None,
                canonical_date=canonical_date,
                canonical_time=None,
                scheduled_at_local=None,
                warnings=("nonexistent_local_time",),
                is_dst_gap=True,
            )
        if is_fold:
            return ParsedClinicDateTime(
                timezone_name=tz_key,
                local_date=local_naive.date(),
                local_time=local_naive.time(),
                local_naive_dt=None,
                canonical_date=canonical_date,
                canonical_time=None,
                scheduled_at_local=None,
                warnings=("ambiguous_dst_time",),
                is_dst_fold=True,
            )
        return ParsedClinicDateTime(
            timezone_name=tz_key,
            local_date=local_naive.date(),
            local_time=local_naive.time(),
            local_naive_dt=local_naive,
            canonical_date=canonical_date,
            canonical_time=canonical_time,
            scheduled_at_local=f"{canonical_date}T{canonical_time}",
            warnings=(),
        )

    return ParsedClinicDateTime(
        timezone_name=tz_key,
        local_date=parsed_date_only,
        local_time=parsed_time_only,
        local_naive_dt=None,
        canonical_date=parsed_date_only.isoformat() if parsed_date_only else None,
        canonical_time=parsed_time_only.strftime("%H:%M") if parsed_time_only else None,
        scheduled_at_local=None,
        warnings=(),
    )


def appointments_overlap(
    start_a: datetime,
    duration_a: int | None,
    start_b: datetime,
    duration_b: int | None,
) -> bool:
    """Return True if two wall-clock appointment intervals intersect."""
    norm_a = start_a.replace(tzinfo=None)
    norm_b = start_b.replace(tzinfo=None)
    dur_a = duration_a if (duration_a is not None and duration_a > 0) else 30
    dur_b = duration_b if (duration_b is not None and duration_b > 0) else 30
    end_a = norm_a + timedelta(minutes=dur_a)
    end_b = norm_b + timedelta(minutes=dur_b)
    return end_a > norm_b and norm_a < end_b
