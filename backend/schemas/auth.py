"""Authentication and user schemas."""

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing import Any, Dict, List, Optional, TYPE_CHECKING
from datetime import datetime

if TYPE_CHECKING:
    from .tenant import Tenant


class Token(BaseModel):
    access_token: str
    token_type: str
    refresh_token: Optional[str] = None
    role: Optional[str] = None
    username: Optional[str] = None
    user_status: Optional[str] = None


class TokenData(BaseModel):
    username: Optional[str] = None
    tenant_id: Optional[int] = None


class TwoFactorVerifyRequest(BaseModel):
    """JSON body contract for confirming 2FA setup."""
    code: str
    secret: str


class TwoFactorDisableRequest(BaseModel):
    """JSON body contract for disabling 2FA with password or current TOTP."""
    password: Optional[str] = None
    code: Optional[str] = None


class User(BaseModel):
    id: Optional[int] = None
    username: str
    full_name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None
    permissions: Optional[str] = None
    tenant_id: Optional[int] = None
    tenant: Optional["Tenant"] = None
    last_failed_login: Optional[datetime] = None
    is_2fa_enabled: bool = False
    patient_visibility_mode: Optional[str] = "all_assigned"
    fcm_token: Optional[str] = None
    is_active: bool = True
    is_deleted: bool = False
    effective_permissions: List[str] = Field(default_factory=list)
    module_access: Dict[str, str] = Field(default_factory=dict)

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _populate_effective_rbac(self):
        from backend.core.permissions import (
            resolve_user_module_access,
            resolve_user_permissions,
        )

        self.effective_permissions = sorted(
            permission.value for permission in resolve_user_permissions(self)
        )
        self.module_access = resolve_user_module_access(self)
        return self


class UserUpdate(BaseModel):
    username: Optional[str] = None
    full_name: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
    role: Optional[str] = None
    permissions: Any = None
    patient_visibility_mode: Optional[str] = None
    is_active: Optional[bool] = None

    @field_validator("permissions", mode="before")
    @classmethod
    def _validate_permissions(cls, value: Any):
        from backend.core.permissions import normalize_permissions_payload

        return normalize_permissions_payload(value)


class UserProfileUpdate(UserUpdate):
    current_password: Optional[str] = None


class UserRegisterRequest(BaseModel):
    """JSON body contract for tenant admin user registration."""

    username: Optional[str] = None
    password: Optional[str] = None
    email: Optional[str] = None
    full_name: Optional[str] = None
    role: Optional[str] = None
    permissions: Any = None
    patient_visibility_mode: Optional[str] = None

    @field_validator("permissions", mode="before")
    @classmethod
    def _validate_permissions(cls, value: Any):
        from backend.core.permissions import normalize_permissions_payload

        return normalize_permissions_payload(value)


class UserAdminView(BaseModel):
    id: int
    username: str
    full_name: Optional[str] = None
    email: Optional[str] = None
    role: str
    is_active: bool = True
    is_deleted: bool = False
    tenant_id: Optional[int] = None
    tenant_name: Optional[str] = None
    last_login: Optional[datetime] = None
    fcm_token: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class LoginHistory(BaseModel):
    id: int
    user_id: int
    ip_address: str
    user_agent: Optional[str] = None
    status: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UserSessionView(BaseModel):
    id: int
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    device_info: Optional[str] = None
    last_active_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    is_active: bool = True
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class BlockedIP(BaseModel):
    id: int
    ip_address: str
    reason: Optional[str] = None
    blocked_by: Optional[str] = None
    created_at: datetime
    expires_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class FCMTokenUpdate(BaseModel):
    token: str
