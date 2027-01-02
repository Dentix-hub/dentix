"""
Main application entrypoint for Smart Clinic Management System.

This module sets up the FastAPI application with all necessary middleware,
dependencies, and route inclusion following separation of concerns and
modular architecture principles.
"""

from contextlib import asynccontextmanager
import os
import logging
from fastapi import FastAPI, Request, Response, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from prometheus_fastapi_instrumentator import Instrumentator
import time
import uuid

from backend.core.config import (
    APP_VERSION,
    API_V1_STR,
    get_allow_origin_regex,
    get_cors_origins,
    get_metrics_exposure_mode,
)
from backend.core.limiter import limiter, record_rate_limit_observation
from backend import models, database
from backend.core import migrations, seeding
from backend.cache import get_cache_stats, invalidate_cache
from backend.middleware.security_headers import SecurityHeadersMiddleware
from backend.middleware.tenant import TenantMiddleware
from backend.middleware.error_logging import (
    ErrorLoggingMiddleware,
    persist_handled_response_error,
)
from backend.core.response import success_response

# sentry_sdk removed.

# Configure Sentry - DEPRECATED (Replaced by Internal Logging)
# sentry_sdk removed.

# Configure structured logging
from backend.core.logging import setup_logging, set_trace_id
setup_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle manager for startup and shutdown events."""
    logger.info("[STARTUP] Server Starting...")
    logger.info("[DEPLOY_VERIFY] DENTIX %s IS LIVE", APP_VERSION)

    _env = os.getenv("ENVIRONMENT", "development").lower()
    _is_production = _env == "production"

    # Tenant requests and system maintenance must never share a PostgreSQL
    # login. The application role is NOBYPASSRLS; only the isolated system
    # connection may carry BYPASSRLS.
    await database.verify_system_database_role()

    # T037 (A07): compute the *enforced* assistant restore-gate state.  The
    # durable, target-bound marker installed by guarded_restore before any
    # restore data becomes visible is authoritative; the signed gate record is
    # consulted only when that marker is VERIFIED.  The assistant routers carry
    # a real request dependency on this state, so it is not observability-only.
    # This never enables live persistence or an out-of-band restore; an absent,
    # CLOSED, unverifiable or wrong-target marker keeps the gate denied.
    try:
        from backend.services.assistant_restore_admission import (
            compute_assistant_admission_state,
        )
        app.state.assistant_restore_gate = compute_assistant_admission_state()
        logger.info(
            "[STARTUP] assistant restore gate: %s (enforced; live persistence unchanged)",
            app.state.assistant_restore_gate,
        )
    except Exception:
        # Fail closed on any gate-evaluation failure without blocking startup.
        app.state.assistant_restore_gate = "denied"
        logger.error("[STARTUP] assistant restore gate evaluation failed; gate denied")

    # Performance Diagnostics (PR4) - safe startup pool settings log & event setup
    from backend.core.perf_diagnostics import (
        is_perf_enabled,
        log_effective_pool_settings,
        setup_sqlalchemy_perf_events,
    )
    log_effective_pool_settings()
    if is_perf_enabled():
        setup_sqlalchemy_perf_events(database.async_engine, database.system_async_engine)

    # ================================================================
    # PRODUCTION SAFETY: Schema mutation and seeding are BLOCKED
    # in production. Use Alembic via the deployment entrypoint script.
    # ================================================================
    if not _is_production:
        # --- STAGING/DEV ONLY: AUTO-WIPE OPTION ---
        if os.getenv("RESET_DB_ON_STARTUP", "false").lower() == "true":
            logger.warning("[STARTUP] DEEP CLEAN DETECTED: Wiping Database...")
            try:
                models.Base.metadata.drop_all(bind=database.engine)
                models.Base.metadata.create_all(bind=database.engine)
                logger.info("[STARTUP] Database Wiped & Re-Created.")
            except Exception:
                logger.exception("[STARTUP] Wipe failed", exc_info=True)

        # 1. Create Database Tables (DEV/STAGING ONLY)
        try:
            models.Base.metadata.create_all(bind=database.engine)
            logger.info("[STARTUP] Database tables verified/created.")
        except Exception:
            logger.exception("[STARTUP] Failed to create database tables", exc_info=True)

        # 2. Run Legacy Ad-hoc Migrations (DEV/STAGING ONLY)
        # DEPRECATED: These should be converted to Alembic revisions.
        try:
            logger.info("[STARTUP] Running legacy schema migrations...")
            migrations.check_and_migrate_tables()
        except Exception:
            logger.warning("[STARTUP] Schema migration failed", exc_info=True)

        # 3. Run Startup Schema Patches (DEV/STAGING ONLY)
        try:
            from backend.core.startup import run_startup_patches
            run_startup_patches()
        except Exception:
            logger.warning("[STARTUP] Startup patches failed", exc_info=True)

        try:
            async with database.system_session_scope() as db:
                async with db.begin():
                    await seeding.seed_default_data(db)
            logger.info("Database seeding completed")
        except Exception as e:
            from sqlalchemy.exc import IntegrityError
            if isinstance(e, IntegrityError) or "unique constraint" in str(e).lower() or "uniqueviolation" in str(e).lower():
                logger.warning("Seeding skipped — data already exists")
            elif seeding.is_connection_error(e):
                logger.error("[STARTUP] Seeding connection error. Raising to restart container.")
                raise e
            else:
                logger.warning(f"Seeding failed, continuing startup: {e}")

        # 5. Seed Global Procedures + Propagate (DEV/STAGING ONLY)
        try:
            from backend.scripts.fix_procedures_tenant import fix_procedures_tenant
            from backend.scripts.seed_procedures import seed_procedures
            from backend.scripts.seed_material_categories import seed_material_categories
            from backend.scripts.seed_procedure_material_defaults import seed_procedure_material_defaults

            logger.info("[STARTUP] Converting tenant-1 procedures to global...")
            try:
                await fix_procedures_tenant()
            except Exception:
                logger.warning("[STARTUP] Failed to run fix_procedures_tenant", exc_info=True)

            logger.info("[STARTUP] Seeding Global Procedures...")
            await seed_procedures()

            logger.info("[STARTUP] Seeding Material Categories...")
            await seed_material_categories()

            logger.info("[STARTUP] Seeding Procedure-Material Defaults...")
            await seed_procedure_material_defaults()
            logger.info("[STARTUP] Global Procedures Seeded.")

            logger.info("[STARTUP] Running Global Procedure Propagation...")
            from backend.scripts.fix_global_procedures import fix_global_procedures
            await fix_global_procedures()
            logger.info("[STARTUP] Global Procedure Propagation Complete.")
        except Exception:
            logger.error("[STARTUP] Global Procedure Seeding/Propagation failed", exc_info=True)
    else:
        logger.info("[STARTUP] PRODUCTION MODE — schema mutation and seeding SKIPPED.")
        logger.info("[STARTUP] Migrations must be run via deployment entrypoint script.")

    # === ALWAYS RUN: Firebase initialization (safe, no schema changes) ===
    try:
        logger.info("[STARTUP] Initializing Firebase...")
        from backend.utils.firebase_manager import firebase_manager
        firebase_manager.initialize()
    except Exception:
        logger.error("[STARTUP] Firebase initialization failed", exc_info=True)

    logger.info("[STARTUP] System Ready.")
    logger.info("BACKEND V3 LOADED | CWD: %s | Routes: %d", os.getcwd(), len(app.routes))

    enable_workers = os.getenv("ENABLE_IN_PROCESS_WORKERS", "true").lower() == "true"
    worker_task = None
    subscription_task = None

    if enable_workers:
        import asyncio
        from backend.workers.event_processor import poll_outbox
        from backend.workers.subscription_checker import start_subscription_checker_loop
        # Start the event processor background task
        logger.info("[STARTUP] Starting Domain Event Processor...")
        worker_task = asyncio.create_task(poll_outbox(poll_interval=5))

        logger.info("[STARTUP] Starting Subscription Checker...")
        subscription_task = asyncio.create_task(start_subscription_checker_loop(interval_hours=12))

    yield  # Application runs here

    # Shutdown cleanup
    if enable_workers:
        logger.info("[SHUTDOWN] Stopping Background Workers...")
        if worker_task:
            worker_task.cancel()
        if subscription_task:
            subscription_task.cancel()
        try:
            await asyncio.gather(
                *[t for t in [worker_task, subscription_task] if t],
                return_exceptions=True
            )
        except asyncio.CancelledError:
            pass
        logger.info("[SHUTDOWN] Background Workers stopped successfully.")


# Initialize FastAPI app with lifespan
app = FastAPI(
    title="DENTIX Clinical & Practice Management API",
    version=APP_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# --- Middleware Setup ---
# 1. GZip Compression
app.add_middleware(GZipMiddleware, minimum_size=500)

# 2. Rate Limiting
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

import traceback
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from backend.core.logging_sanitizer import safe_exception_details, sanitize_text, sanitize_dict
from backend.core.logging import get_trace_id

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    detail = exc.detail
    request.state.error_detail = detail
    request.state.error_code = getattr(exc, "error_code", None)
    if exc.status_code >= 500:
        request.state.stack_trace = traceback.format_exc()
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": detail,
            "success": False,
            "message": detail if isinstance(detail, str) else "Request error",
            "trace_id": get_trace_id(),
        },
        headers=getattr(exc, "headers", None),
    )

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    sanitized_errors = [sanitize_dict(err) if isinstance(err, dict) else sanitize_text(str(err)) for err in exc.errors()]
    request.state.error_detail = "validation_error"
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder({
            "detail": sanitized_errors,
            "success": False,
            "message": "Validation error",
            "trace_id": get_trace_id(),
        }),
    )

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    message, formatted_trace = safe_exception_details(exc)
    logger.error("Unhandled server exception: %s", message, exc_info=True)
    request.state.error_detail = str(exc)
    request.state.stack_trace = formatted_trace
    return JSONResponse(
        status_code=500,
        content={
            "detail": "An internal server error occurred.",
            "success": False,
            "message": "An internal server error occurred.",
            "error_code": "INTERNAL_SERVER_ERROR",
            "trace_id": get_trace_id(),
        },
    )

# 3. Security Headers
app.add_middleware(SecurityHeadersMiddleware)

# 3. Tenant Middleware (CRITICAL for data isolation)
app.add_middleware(TenantMiddleware)

# 5. Inner Error & Performance Middleware (CORS is registered last below so it wraps outermost)
origins = get_cors_origins()
logger.debug("[CONFIG] Loaded CORS Origins: %s", origins)
# Add Middleware (Order matters: ErrorLogging should be high up to catch everything)
from backend.core.perf_diagnostics import PerfDiagnosticsMiddleware
app.add_middleware(PerfDiagnosticsMiddleware)
app.add_middleware(ErrorLoggingMiddleware)

# 6. CSRF Protection Middleware (for httpOnly cookie-based auth)
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from backend.core.config import get_rate_limit_mode
from backend.routers.auth.login import _validate_csrf, _CSRF_COOKIE_NAME

_CSRF_EXEMPT_PATHS = (
    "/api/v1/auth/token",         # Login
    "/api/v1/auth/refresh",       # Token refresh
    "/api/v1/auth/logout",        # Logout
    "/api/v1/auth/login/2fa",     # 2FA login
    "/api/v1/auth/register",      # Registration
    "/api/v1/auth/forgot-password",
    "/api/v1/auth/reset-password",
    "/api/v1/auth/verify-reset-token",
    "/health",                    # Health checks
    "/api/v1/global-settings",    # Public settings
    "/docs", "/redoc", "/openapi.json",  # Docs
    "/static", "/assets",         # Static files
)


class CSRFProtectionMiddleware:
    """
    Pure ASGI CSRF protection using double-submit cookie pattern.
    Validates CSRF token on state-changing requests (POST, PUT, DELETE, PATCH).
    Exempts: GET, HEAD, OPTIONS, auth endpoints, health checks, webhooks.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "")
        # Skip safe methods
        if method in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return

        # Skip Bearer auth requests (Authorization header contains Bearer)
        # CSRF only applies to cookie-based session auth
        headers = Headers(scope=scope)
        auth_header = headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            await self.app(scope, receive, send)
            return

        # Skip auth endpoints (they manage their own CSRF or are entry points)
        path = scope.get("path", "")
        if method == "POST" and path in {
            "/api/v1/system/logs",
            "/api/v1/admin/system/logs",
        }:
            # Public, rate-limited diagnostics used before a login session exists.
            await self.app(scope, receive, send)
            return

        if (
            method == "POST"
            and path.startswith("/api/v1/public/plan-share/")
            and path.endswith("/approve")
        ):
            # Public patient plan-approval endpoint authenticated by high-entropy
            # share token in path (not session cookies) and rate-limited at 10/minute.
            await self.app(scope, receive, send)
            return

        if any(path.startswith(p) for p in _CSRF_EXEMPT_PATHS):
            await self.app(scope, receive, send)
            return

        # Skip webhook endpoints (they have their own validation)
        lower_path = path.lower()
        if "webhook" in lower_path or "callback" in lower_path:
            await self.app(scope, receive, send)
            return

        # Validate CSRF token
        request = Request(scope)
        if not _validate_csrf(request):
            logger.warning(
                f"CSRF validation failed for {method} {path} from {request.client.host if request.client else 'unknown'}"
            )
            await persist_handled_response_error(request, 403)
            response = JSONResponse(
                status_code=403,
                content={"detail": "CSRF token validation failed. Please refresh the page and try again."},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


app.add_middleware(CSRFProtectionMiddleware)


# --- Custom Middleware ---
class ProcessTimeMiddleware:
    """Pure ASGI middleware to track request processing time and log slow requests."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start_time = time.time()
        method = scope.get("method", "")
        path = scope.get("path", "")

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                process_time = time.time() - start_time
                headers = MutableHeaders(scope=message)
                headers["X-Process-Time"] = f"{process_time:.3f}"

                # DIAGNOSTIC: Log 405 Method Not Allowed errors
                # SECURITY: Never log request headers here - they carry Cookie/Authorization
                # session credentials that must not reach production logs.
                if message["status"] == 405:
                    state = scope.get("state")
                    trace_id = state.get("trace_id", "") if isinstance(state, dict) else ""
                    logger.error(
                        f"[API_ROUTING_CONFLICT] 405 Method Not Allowed: {method} {path} "
                        f"| trace_id={trace_id}"
                    )

                if process_time > 1.0:
                    logger.warning(
                        f"SLOW REQUEST: {method} {path} took {process_time:.2f}s"
                    )

            await send(message)

        await self.app(scope, receive, send_wrapper)


app.add_middleware(ProcessTimeMiddleware)


class CorrelationIdMiddleware:
    """Pure ASGI middleware to add unique Trace ID to every request for debugging and log correlation."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        trace_id = Headers(scope=scope).get("x-trace-id") or uuid.uuid4().hex[:12]
        scope.setdefault("state", {})["trace_id"] = trace_id

        # Inject trace_id into structured logging context
        set_trace_id(trace_id)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Trace-ID"] = trace_id
            await send(message)

        await self.app(scope, receive, send_wrapper)


app.add_middleware(CorrelationIdMiddleware)


# --- Static Files ---
import pathlib
project_root = pathlib.Path(__file__).resolve().parent.parent
base_dir = project_root / "backend"
upload_dir = project_root / "uploads"
# Check both /app/static and /app/backend/static
static_dir = base_dir / "static" if (base_dir / "static").exists() else project_root / "static"

os.makedirs(upload_dir, exist_ok=True)
os.makedirs(static_dir / "logos", exist_ok=True)
os.makedirs(static_dir / "assets", exist_ok=True)

# SECURITY: /uploads is NOT mounted publicly. Files are served through
# authenticated endpoints in routers/upload.py (GET /upload/file/{path})
# This prevents unauthorized access to patient files (PHI).
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
app.mount("/assets", StaticFiles(directory=str(static_dir / "assets")), name="assets")


from backend.core.startup import init_drive_client
drive_client = init_drive_client()

# --- Include Routers ---
from backend.routers import (
    auth,
    patients,
    appointments,
    users,
    treatments,
    payments,
    expenses,
    laboratories,
    settings,
    procedures,
    procedure_chart_styles,
    dashboard,
    notifications,
    ai,
    ai_admin,
    ai_assist,
    assistant_actions,
    assistant_conversations,
    support,
    admin_tenants,
    admin_subscriptions,
    admin_system,  # New Modular Admin Routers
    system_admin,  # Compatibility Layer for Super Admin
    admin_audit,   # B3.1: Audit logs + system logs
    admin_stats,   # B3.1: Dashboard stats
    admin_security,
    admin_features,
    repair,
    accounting,
    password_reset,
    medications,
    prescriptions,
    analytics_ai_v2,
    health,
    admin_doctors,  # Health checks + Multi-Doctor Management
    price_lists,
    insurance,
    attachments,
    system_logs,  # Price Lists, Insurance, Attachments, System Logs
    inventory,  # Inventory System
    onboarding,
    inventory_smart,  # Smart Inventory Suggestions
    financials,  # Smart Costing & Financials
    metrics,  # Metrics & Profitability
    push,  # PWA Web Push subscriptions (plan §12)
    treatment_plans,  # Clinical Treatment Plans (Slice G9a)
    clinical_commands,  # Clinical Commands (Slice S04)
    care_sessions,  # Care Sessions (Slice S18)
    clinical_attachment_links,  # Clinical Attachment Links (Slice S23)
    next_visit_requests,  # Next-Visit Requests Queue & Booking (Slice S25)
    clinical_charges,  # Clinical Charges (Slice S33)
    admin_finance_parity,  # Admin Finance Parity (Slice S34)
    admin_clinical_rollout,  # Admin Clinical Rollout (Slice S36)
    workflow_templates,  # Workflow Templates & Custom Fields (VNext)
)

# --- Register Exception Handlers ---
from backend.core.exceptions import register_exception_handlers

from backend.routers.auth.dependencies import get_current_user

@app.get("/api/auth/session")
async def get_session_direct_root(
    response: Response,
    current_user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(database.get_async_db),
):
    """Direct root endpoint to get current authenticated user's session details."""
    from backend.core.response import success_response
    from backend.core.permissions import resolve_user_module_access, resolve_user_permissions
    from backend.routers.auth.login import resolve_authoritative_restore_epoch

    response.headers["Cache-Control"] = "no-store"
    restore_epoch = await resolve_authoritative_restore_epoch(db, current_user)
    return success_response(data={
        "id": current_user.id,
        "name": current_user.full_name or current_user.username,
        "role": current_user.role,
        "tenant_id": current_user.tenant_id,
        "restore_epoch": restore_epoch,
        "effective_permissions": sorted(
            permission.value for permission in resolve_user_permissions(current_user)
        ),
        "module_access": resolve_user_module_access(current_user),
    })


app.include_router(treatments.router, prefix=API_V1_STR)

app.include_router(patients.router, prefix=API_V1_STR)
app.include_router(treatment_plans.router, prefix=API_V1_STR)
app.include_router(treatment_plans.router)
app.include_router(clinical_commands.router, prefix=API_V1_STR)
app.include_router(clinical_commands.router)
app.include_router(care_sessions.router, prefix=API_V1_STR)
app.include_router(care_sessions.router)
app.include_router(clinical_attachment_links.router, prefix=API_V1_STR)
app.include_router(clinical_attachment_links.router)
app.include_router(next_visit_requests.router, prefix=API_V1_STR)
app.include_router(next_visit_requests.router)
app.include_router(clinical_charges.router, prefix=API_V1_STR)
app.include_router(clinical_charges.router)
app.include_router(workflow_templates.router, prefix=API_V1_STR)
app.include_router(workflow_templates.router)
app.include_router(auth.router, prefix=f"{API_V1_STR}/auth")

app.include_router(password_reset.router, prefix=f"{API_V1_STR}/auth")
app.include_router(appointments.router, prefix=API_V1_STR)
app.include_router(users.router, prefix=API_V1_STR)
app.include_router(payments.router, prefix=API_V1_STR)
from backend.routers import patient_adjustments
app.include_router(patient_adjustments.router, prefix=API_V1_STR)
app.include_router(expenses.router, prefix=API_V1_STR)
app.include_router(laboratories.router, prefix=API_V1_STR)
app.include_router(settings.router, prefix=API_V1_STR)
from backend.routers import tenant_backups
app.include_router(tenant_backups.router, prefix=API_V1_STR)
from backend.routers import clinic_google
app.include_router(clinic_google.router, prefix=API_V1_STR)
app.include_router(procedures.router, prefix=API_V1_STR)
app.include_router(procedure_chart_styles.router, prefix=API_V1_STR)
app.include_router(dashboard.router, prefix=API_V1_STR)
app.include_router(notifications.router, prefix=API_V1_STR)
app.include_router(push.router, prefix=API_V1_STR)
app.include_router(admin_tenants.router, prefix=API_V1_STR)
app.include_router(admin_subscriptions.router, prefix=API_V1_STR)
app.include_router(admin_system.router, prefix=API_V1_STR)
app.include_router(system_admin.router, prefix=API_V1_STR)
app.include_router(admin_audit.router, prefix=API_V1_STR)   # B3.1: Audit & system logs
app.include_router(admin_stats.router, prefix=API_V1_STR)   # B3.1: Dashboard stats
app.include_router(admin_security.router, prefix=API_V1_STR)
app.include_router(admin_features.router, prefix=API_V1_STR)
app.include_router(admin_finance_parity.router, prefix=API_V1_STR)
app.include_router(admin_clinical_rollout.router, prefix=API_V1_STR)
# app.include_router(admin_subscriptions.router, prefix=API_V1_STR) # Already included above
# app.include_router(admin.router, prefix=f"{API_V1_STR}/admin", tags=["admin"]) # Deprecated
app.include_router(
    system_logs.router, prefix=f"{API_V1_STR}/system/logs", tags=["system-logs"]
)
app.include_router(analytics_ai_v2.router, prefix=API_V1_STR)
app.include_router(ai.router, prefix=API_V1_STR)
app.include_router(ai_admin.router, prefix=API_V1_STR)
app.include_router(ai_assist.router, prefix=API_V1_STR)
app.include_router(assistant_actions.router, prefix=API_V1_STR)
app.include_router(assistant_conversations.router, prefix=API_V1_STR)
app.include_router(support.router, prefix=API_V1_STR)
if os.getenv("ENVIRONMENT", "development").lower() != "production":
    app.include_router(repair.router, prefix=API_V1_STR)
app.include_router(accounting.router, prefix=API_V1_STR)
app.include_router(medications.router, prefix=API_V1_STR)
app.include_router(prescriptions.router, prefix=API_V1_STR)
app.include_router(health.router, prefix=API_V1_STR)  # Health check endpoints
app.include_router(
    admin_doctors.router, prefix=API_V1_STR
)  # Multi-Doctor visibility management
app.include_router(price_lists.router, prefix=API_V1_STR)  # Multi Price List
app.include_router(insurance.router, prefix=API_V1_STR)  # Insurance Providers
app.include_router(attachments.router, prefix=API_V1_STR)  # Attachments (Delete)
from backend.routers import upload

app.include_router(upload.router, prefix=API_V1_STR)
app.include_router(inventory.router, prefix=API_V1_STR)
app.include_router(onboarding.router, prefix=API_V1_STR)
app.include_router(onboarding.router)
app.include_router(inventory_smart.router, prefix=API_V1_STR)
app.include_router(financials.router, prefix=API_V1_STR)
app.include_router(metrics.router, prefix=API_V1_STR)
from backend.routers import treatment_mining

app.include_router(treatment_mining.router, prefix=API_V1_STR)
from backend.routers import medical_alerts

app.include_router(medical_alerts.router, prefix=API_V1_STR)
from backend.routers import installments

app.include_router(installments.router, prefix=API_V1_STR)
from backend.routers import plan_share

app.include_router(plan_share.router, prefix=API_V1_STR)
app.include_router(plan_share.public_router, prefix=API_V1_STR)


# --- Global Settings (public, no auth) ---
@app.get(f"{API_V1_STR}/global-settings")
async def get_global_settings(db: AsyncSession = Depends(database.get_async_db)):
    """Return global application settings (banner, support info, etc.)."""
    from sqlalchemy import select

    # Helper to get setting from DB or fallback to ENV
    async def get_setting(key, env_name, default=""):
        try:
            stmt = select(models.SystemSetting).filter(models.SystemSetting.key == key)
            result = await db.execute(stmt)
            val = result.scalars().first()
            if val and val.value:
                return val.value
        except Exception as e:
            logger.error(f"Error fetching setting {key}: {e}")
        return os.getenv(env_name, default)

    return success_response({
        "banner": await get_setting("global_announcement", "GLOBAL_BANNER", None),
        "support_email": await get_setting("support_email", "SUPPORT_EMAIL", "support@dentixs.app"),
        "support_phone": await get_setting("support_phone", "SUPPORT_PHONE", "+201010285288"),
        "support_whatsapp": await get_setting("support_whatsapp", "SUPPORT_WHATSAPP", "201010285288"),
        "support_working_hours": await get_setting("support_working_hours", "SUPPORT_WORKING_HOURS", "9:00 AM - 10:00 PM"),
    })


# --- Observability & Metrics Protection ---
class MetricsProtectionMiddleware:
    """Pure ASGI middleware protecting /metrics and recording observe-mode rate metrics."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if get_rate_limit_mode() == "observe":
            record_rate_limit_observation(Request(scope))

        if scope.get("path", "") == "/metrics":
            import secrets

            if get_metrics_exposure_mode() == "off":
                response = JSONResponse(status_code=404, content={"detail": "Not Found"})
                await response(scope, receive, send)
                return
            metrics_token = os.getenv("METRICS_SCRAPER_TOKEN", "")
            auth_header = Headers(scope=scope).get("authorization", "")
            supplied = auth_header.removeprefix("Bearer ") if auth_header.startswith("Bearer ") else ""
            if not metrics_token:
                response = JSONResponse(
                    status_code=503,
                    content={"detail": "Metrics scraper is not configured"},
                )
                await response(scope, receive, send)
                return
            if not supplied or not secrets.compare_digest(supplied, metrics_token):
                response = JSONResponse(status_code=403, content={"detail": "Forbidden"})
                await response(scope, receive, send)
                return

        await self.app(scope, receive, send)


app.add_middleware(MetricsProtectionMiddleware)

# Workaround for compatibility issue between FastAPI >=0.110.0 and prometheus-fastapi-instrumentator.
for route in app.routes:
    if not hasattr(route, "path"):
        route.path = ""

Instrumentator().instrument(app).expose(app)

# Register CORSMiddleware LAST so it is outermost in Starlette's LIFO middleware stack,
# ensuring error responses from CSRF / HTTP middlewares still include CORS headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_cors_origins(),
    allow_origin_regex=get_allow_origin_regex(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Cache-Control",
        "X-Trace-ID",
        "Accept",
        "Idempotency-Key",
        "X-CSRF-Token",
        "X-Share-Phone-Last4",
        "X-Client-Contract-Version",
        "X-Tenant-Restore-Epoch",
    ],
    expose_headers=[
        "Server-Timing",
        "X-Trace-ID",
        "Content-Disposition",
        "X-Dentix-Transfer-Key",
        "X-Dentix-Migration-Summary",
    ],
)


# --- Static File Serving Protection ---
def get_safe_static_path(base_directory: pathlib.Path, requested_path_str: str) -> pathlib.Path | None:
    """
    Safely joins a base directory with a requested path string,
    preventing path traversal and other injection attacks.
    """
    if not requested_path_str:
        return None

    # 1. Disallow null bytes
    if "\0" in requested_path_str:
        logger.warning(f"SECURITY: Null byte detected in path: {requested_path_str}")
        return None

    # 2. Strip leading slashes/backslashes to prevent absolute path escapes on join
    clean_path = requested_path_str.lstrip("/\\")

    try:
        # 3. Join and resolve to canonical path
        base_resolved = base_directory.resolve()
        full_path = (base_resolved / clean_path).resolve()

        # 4. Verify the resulting path is still within the base directory
        if full_path.is_relative_to(base_resolved):
            return full_path

        logger.warning(f"SECURITY: Path traversal attempt blocked: {requested_path_str}")
    except Exception as e:
        logger.error(f"Error resolving path {requested_path_str}: {e}")

    return None


# --- System Routes ---
# Note: /health is now handled by health.router with more comprehensive checks


from fastapi.responses import FileResponse, RedirectResponse

# ...


_ROOT_SESSION_COOKIES = ("dentix_session_hint", "access_token", "csrf_token")


@app.get("/")
async def read_root(request: Request):
    """Redirect anonymous web visitors to /ar while preserving SPA/PWA entry."""
    has_session_cookie = any(name in request.cookies for name in _ROOT_SESSION_COOKIES)
    is_pwa_launch = request.query_params.get("source") == "pwa"

    if not has_session_cookie and not is_pwa_launch:
        ar_page = get_safe_static_path(static_dir, "ar/index.html")
        if ar_page and ar_page.is_file():
            destination = "/ar"
            if request.url.query:
                destination += f"?{request.url.query}"
            return RedirectResponse(
                url=destination,
                status_code=307,
                headers={
                    "Cache-Control": "private, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0",
                    "Vary": "Cookie",
                },
            )

    # Check static_dir first (used by runtime/tests), then container/dev fallbacks
    static_paths = [
        str(static_dir / "index.html"),
        os.path.join(base_dir, "static", "index.html"),  # Local dev /app/backend/static
        "/app/static/index.html",  # Docker /app/static
    ]

    for path in static_paths:
        if os.path.exists(path):
            response = FileResponse(path)
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
            response.headers["Vary"] = "Cookie"
            return response

    return {
        "message": "Welcome to Smart Clinic API (Frontend not found)",
        "version": APP_VERSION,
        "docs": "/docs",
    }


# SPA Catch-all route (must be last)
@app.get("/{full_path:path}")
async def catch_all(full_path: str, request: Request):
    """Serve React App for any unknown path (SPA support)."""
    # Exclude API/Static paths and auth endpoints
    if (
        full_path.startswith("api")
        or full_path.startswith("static")
        or full_path.startswith("assets")
        or full_path.startswith("uploads")
        or full_path.startswith("auth")
    ):
        if full_path.endswith("/"):
            return RedirectResponse(url=f"/{full_path.rstrip('/')}", status_code=307)

        raise HTTPException(status_code=404, detail="Not Found")

    # HF serves the built frontend directly; Vercel rewrites do not run here.
    # Keep public marketing documents separate from the application SPA fallback.
    language = full_path.split("/", 1)[0]
    if language in {"ar", "en"}:
        if full_path in {f"{language}/", f"{language}/index.html"}:
            destination = f"/{language}"
            if request.url.query:
                destination += f"?{request.url.query}"
            return RedirectResponse(url=destination, status_code=308)

        # Pricing/plans has no standalone marketing page; send visitors to the landing page
        # instead of a raw JSON 404.
        if full_path.rstrip("/") in {f"{language}/plans", f"{language}/pricing"}:
            return RedirectResponse(url=f"/{language}", status_code=307)

        if full_path == language:
            page_path = get_safe_static_path(static_dir, f"{language}/index.html")
            if page_path and page_path.is_file():
                return FileResponse(str(page_path))

        raise HTTPException(status_code=404, detail="Not Found")

    # Check if the file exists in the static directory (e.g. /logo.png)
    # Using path safety utility to prevent path traversal
    safe_file_path = get_safe_static_path(static_dir, full_path)

    if safe_file_path and safe_file_path.is_file():
        return FileResponse(str(safe_file_path))

    if full_path == "marketing" or full_path.startswith("marketing/") or full_path in {
        "robots.txt", "sitemap.xml"
    }:
        raise HTTPException(status_code=404, detail="Not Found")

    # Serve index.html for SPA routing
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        response = FileResponse(index_path)
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    return {"error": "Frontend not deployed"}
