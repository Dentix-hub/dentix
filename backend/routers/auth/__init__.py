import os
from fastapi import APIRouter
from .dependencies import get_current_user, oauth2_scheme, validate_password
from backend.core.config import is_local_edition
from backend.database import get_async_db
from . import login, security, settings

# Create Main Router
router = APIRouter(tags=["Authentication"])

# Include Sub-Routers
router.include_router(login.router)
if not is_local_edition():
    from . import register
    router.include_router(register.router)
router.include_router(security.router)
router.include_router(settings.router)

# Debug endpoints only in non-production
if os.getenv("ENVIRONMENT", "development").lower() != "production":
    from . import debug
    router.include_router(debug.router)

# Export for external usage
__all__ = ["router", "get_current_user", "get_async_db", "oauth2_scheme", "validate_password"]
