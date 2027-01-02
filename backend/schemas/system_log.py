from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.core.logging_sanitizer import safe_error_details


class SystemErrorBase(BaseModel):
    level: str = "ERROR"
    source: str = "BACKEND"
    message: str
    stack_trace: Optional[str] = None
    path: Optional[str] = None
    method: Optional[str] = None
    user_id: Optional[int] = None
    tenant_id: Optional[int] = None
    user_agent: Optional[str] = None


class SystemErrorCreate(BaseModel):
    level: Literal["INFO", "WARNING", "ERROR", "CRITICAL"] = "ERROR"
    message: str = Field(min_length=1, max_length=4000)
    stack_trace: Optional[str] = Field(default=None, max_length=12000)
    path: Optional[str] = Field(default=None, max_length=2048)
    method: Optional[str] = Field(default=None, max_length=16)

    # Public callers cannot assert source, identity, tenant, IP, or user agent.
    model_config = ConfigDict(extra="ignore")


class SystemError(SystemErrorBase):
    id: int
    created_at: datetime
    ip_address: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def protect_legacy_diagnostics(self):
        self.message, self.stack_trace = safe_error_details(self.message, self.stack_trace)
        return self
