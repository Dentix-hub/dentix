import os
from typing import Literal, Optional

API_V1_STR = "/api/v1"
APP_VERSION = "2026.8.0"


def get_cors_origins():
    env_origins = os.getenv("CORS_ORIGINS")
    if env_origins:
        return [origin.strip() for origin in env_origins.split(",")]

    return [
        "http://localhost:5173",
        "http://localhost:5174",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:5174",
    ]


def get_allow_origin_regex():
    if os.getenv("ENVIRONMENT") != "production":
        return r"http://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+):\d+"
    return None


def get_subscription_enforcement_mode() -> Literal["off", "observe", "enforce"]:
    """
    Control subscription enforcement.
    Modes:
      - 'off': Default. No entitlement calculation changes access.
      - 'observe': Log metrics/counters on would-be blocks, but do not block.
      - 'enforce': Block new billable writes when subscription is expired.
    """
    if is_local_edition():
        return "off"
    mode = os.getenv("SUBSCRIPTION_ENFORCEMENT_MODE", "off").lower().strip()
    if mode not in {"off", "observe", "enforce"}:
        raise ValueError(
            f"Invalid SUBSCRIPTION_ENFORCEMENT_MODE='{mode}'. Allowed: off, observe, enforce."
        )
    return mode  # type: ignore


def is_subscription_worker_enabled() -> bool:
    """
    Control whether background subscription expiry checks run.
    Defaults to False.
    """
    val = os.getenv("SUBSCRIPTION_WORKER_ENABLED", "false").lower().strip()
    return val in {"true", "1", "yes"}


def get_rate_limit_mode() -> Literal["off", "observe", "enforce"]:
    """Control rate limiting mode: off, observe, enforce. Default off."""
    mode = os.getenv("RATE_LIMIT_MODE", "off").lower().strip()
    if mode not in {"off", "observe", "enforce"}:
        raise ValueError(f"Invalid RATE_LIMIT_MODE='{mode}'. Allowed: off, observe, enforce.")
    return mode  # type: ignore


def get_metrics_exposure_mode() -> Literal["off", "protected"]:
    """Control /metrics exposure mode: off, protected. Default off."""
    mode = os.getenv("METRICS_EXPOSURE_MODE", "off").lower().strip()
    if mode not in {"off", "protected"}:
        raise ValueError(f"Invalid METRICS_EXPOSURE_MODE='{mode}'. Allowed: off, protected.")
    return mode  # type: ignore


def is_alert_dispatch_enabled() -> bool:
    """Control alert dispatch webhook triggers. Default False."""
    val = os.getenv("ALERT_DISPATCH_ENABLED", "false").lower().strip()
    return val in {"true", "1", "yes"}


def is_error_aggregation_enabled() -> bool:
    """Control external error reporting/aggregation. Default False."""
    val = os.getenv("ERROR_AGGREGATION_ENABLED", "false").lower().strip()
    return val in {"true", "1", "yes"}


def is_backup_scheduler_enabled() -> bool:
    """Control automated backup scheduling. Defaults to True in Local Edition, False in SaaS."""
    raw = os.getenv("BACKUP_SCHEDULER_ENABLED")
    if raw is not None and raw.strip():
        return raw.lower().strip() in {"true", "1", "yes"}
    return is_local_edition()


def _bounded_int_setting(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"Invalid {name}; expected an integer") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def get_backup_schedule_interval_seconds() -> int:
    """Interval for the disabled-by-default durable backup scheduler."""
    return _bounded_int_setting(
        "BACKUP_SCHEDULER_INTERVAL_SECONDS", 86_400, 60, 2_592_000
    )


def get_backup_missed_run_grace_seconds() -> int:
    """Delay beyond the normal interval that marks a run as missed."""
    return _bounded_int_setting(
        "BACKUP_MISSED_RUN_GRACE_SECONDS", 3_600, 0, 604_800
    )


def is_assistant_retention_scheduler_enabled() -> bool:
    """Control automated assistant retention scheduling. Default False (T036).

    The retention worker itself stays independently invocable; this flag only
    gates the automatic, disabled-by-default scheduler/outbox producer, mirroring
    the existing backup-scheduler contract. It never enables live conversation
    persistence or tombstone purging.
    """
    val = os.getenv("ASSISTANT_RETENTION_SCHEDULER_ENABLED", "false").lower().strip()
    return val in {"true", "1", "yes"}


def get_assistant_retention_batch_size() -> int:
    """Maximum rows removed/redacted per retention batch (bounded, T036)."""
    return _bounded_int_setting("ASSISTANT_RETENTION_BATCH_SIZE", 100, 1, 1000)


def get_assistant_legacy_cutover_version() -> Literal["legacy", "durable-v1"]:
    """Transitional cutover version for the legacy ``/ai/query`` compatibility path (T038).

    ``legacy`` (the default) keeps the existing supported envelope and preview-only
    behaviour unchanged. ``durable-v1`` ends any pending command staged by the
    legacy in-memory state manager with an explicit expiry status so a fresh
    preparation and a fresh, server-bound confirmation are required. This is a
    local cutover *preparation* switch only: no live transition, activation,
    history rewrite, backfill or quota reset is performed by setting it.
    """
    value = os.getenv("ASSISTANT_LEGACY_CUTOVER_VERSION", "legacy").strip().lower()
    if value not in {"legacy", "durable-v1"}:
        return "legacy"
    return value  # type: ignore[return-value]


def get_external_ai_phi_mode() -> Literal["deny", "deidentified", "contracted"]:
    """Control external AI transmission policy: deny, deidentified, contracted. Default deny."""
    mode = os.getenv("EXTERNAL_AI_PHI_MODE", "deny").lower().strip()
    if mode not in {"deny", "deidentified", "contracted"}:
        raise ValueError(
            f"Invalid EXTERNAL_AI_PHI_MODE='{mode}'. Allowed: deny, deidentified, contracted."
        )
    return mode  # type: ignore


def get_geoip_mode() -> Literal["off", "coarse", "full"]:
    """Control GeoIP lookup precision: off, coarse, full. Default off."""
    mode = os.getenv("GEOIP_MODE", "off").lower().strip()
    if mode not in {"off", "coarse", "full"}:
        raise ValueError(f"Invalid GEOIP_MODE='{mode}'. Allowed: off, coarse, full.")
    return mode  # type: ignore


def get_rag_mode() -> Literal["off", "isolated"]:
    """Control RAG index activation: off, isolated. Default off."""
    mode = os.getenv("RAG_MODE", "off").lower().strip()
    if mode not in {"off", "isolated"}:
        raise ValueError(f"Invalid RAG_MODE='{mode}'. Allowed: off, isolated.")
    return mode  # type: ignore


def is_ai_read_only() -> bool:
    """Check if AI is in Read-Only mode. Defaults to False."""
    return os.getenv("AI_READ_ONLY", "false").strip().lower() in {"true", "1", "yes"}


def is_ai_disabled() -> bool:
    """Kill Switch: Globally disable AI features."""
    return os.getenv("AI_GLOBAL_DISABLE", "false").strip().lower() in {"true", "1", "yes"}


def is_assistant_rollout_require_flag() -> bool:
    """When True, missing assistant rollout FeatureFlag rows fail closed (T039)."""
    return os.getenv("ASSISTANT_ROLLOUT_REQUIRE_FLAG", "false").strip().lower() in {
        "true",
        "1",
        "yes",
    }


def is_clinical_treatment_plans_enabled() -> bool:
    """Control clinical treatment plans feature globally via env var. Default False."""
    val = os.getenv("CLINICAL_TREATMENT_PLANS_ENABLED", "false").lower().strip()
    return val in {"true", "1", "yes"}


def get_ai_provider_profile_path() -> Optional[str]:
    """Return configured external AI provider verification profile JSON path."""
    val = os.getenv("AI_PROVIDER_PROFILE_PATH", "").strip()
    return val or None


def get_ai_provider_profile_sha256() -> Optional[str]:
    """Return expected SHA-256 digest for AI_PROVIDER_PROFILE_PATH."""
    val = os.getenv("AI_PROVIDER_PROFILE_SHA256", "").strip().lower()
    return val or None


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in {"true", "1", "yes", "on"}:
        return True
    if val in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean value for {name}={raw!r}")


def is_cookie_secure() -> bool:
    """Evaluate per call so COOKIE_SECURE=false allows HTTP over clinic LAN."""
    default = os.getenv("ENVIRONMENT", "development").lower() == "production"
    return _parse_bool_env("COOKIE_SECURE", default)


def is_hsts_enabled() -> bool:
    """Evaluate per call so HSTS_ENABLED=false suppresses HSTS over plain HTTP."""
    return _parse_bool_env("HSTS_ENABLED", True)


def is_geoip_enabled() -> bool:
    """Evaluate per call so GEOIP_ENABLED=false disables external GeoIP lookups."""
    return _parse_bool_env("GEOIP_ENABLED", True)


def get_edition() -> Literal["saas", "local"]:
    """Return active runtime edition: 'saas' (default) or 'local'."""
    edition = os.getenv("DENTIX_EDITION", "saas").lower().strip()
    if edition not in {"saas", "local"}:
        raise ValueError(f"Invalid DENTIX_EDITION='{edition}'. Allowed: saas, local.")
    return edition  # type: ignore[return-value]


def is_local_edition() -> bool:
    """Return True when running as DENTIX Local Edition."""
    return get_edition() == "local"


_CLOUD_ONLY_CAPABILITIES = (
    "super_admin",
    "billing_subscriptions",
    "ai_assistant",
    "ocr",
    "google_drive",
    "web_push",
    "whatsapp_api",
    "forgot_password_email",
    "self_registration",
)


def get_edition_capabilities() -> dict[str, bool]:
    """Expose feature capabilities for the active edition (all True in SaaS)."""
    enabled = not is_local_edition()
    return {cap: enabled for cap in _CLOUD_ONLY_CAPABILITIES}




