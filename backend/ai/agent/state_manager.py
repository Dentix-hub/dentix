from typing import Dict, Optional, Any
from pydantic import BaseModel, Field
import time


class SessionState(BaseModel):
    """Holds the conversational context for a user session."""

    active_patient_id: Optional[int] = None
    active_patient_name: Optional[str] = None
    last_intent: Optional[str] = None
    last_ui_action: Optional[str] = None  # e.g., 'show_appointments'
    temp_data: Dict[str, Any] = Field(default_factory=dict)
    pending_confirmation: Optional[Dict[str, Any]] = None
    last_updated: float = Field(default_factory=time.time)


class StateManager:
    """
    Manages session states.
    For Phase 2, we use in-memory dictionary.
    Future: Redis.
    """

    def __init__(self):
        self._sessions: Dict[str, SessionState] = {}

    def get_session(self, tenant_id: int, user_id: int) -> SessionState:
        key = self._get_key(tenant_id, user_id)
        if key not in self._sessions:
            self._sessions[key] = SessionState()
        return self._sessions[key]

    def update_session(self, tenant_id: int, user_id: int, updates: Dict[str, Any]):
        session = self.get_session(tenant_id, user_id)
        session_data = session.model_dump()
        session_data.update(updates)
        session_data["last_updated"] = time.time()

        # Re-validate and save
        self._sessions[self._get_key(tenant_id, user_id)] = SessionState(**session_data)

    def pop_pending_confirmation(self, tenant_id: int, user_id: int) -> Optional[Dict[str, Any]]:
        """Atomically remove and return the pending legacy pointer for one tenant/user.

        Unlike ``get_session`` this never creates a session, and the key is the
        same tenant/user key used by every other state operation. Used by the
        T038 (A08, D28) cutover boundary to end a legacy pending command without
        touching durable assistant state, history or accounting.
        """
        key = self._get_key(tenant_id, user_id)
        session = self._sessions.get(key)
        if session is None or session.pending_confirmation is None:
            return None
        pending = session.pending_confirmation
        self.update_session(tenant_id, user_id, {"pending_confirmation": None})
        return dict(pending) if isinstance(pending, dict) else None

    def clear_pending_confirmation_if_unchanged(
        self, tenant_id: int, user_id: int, expected: Any
    ) -> bool:
        """Clear the pointer only while it is still the exact object inspected.

        Comparison and mutation are one synchronous step with no ``await`` between
        them, so a replacement installed by an overlapping request after the
        caller's read is never erased.  ``expected`` is the very object the caller
        observed; an equal-but-new dict is a replacement and is left untouched.
        """
        key = self._get_key(tenant_id, user_id)
        session = self._sessions.get(key)
        if session is None or session.pending_confirmation is None:
            return False
        if session.pending_confirmation is not expected:
            return False
        self.update_session(tenant_id, user_id, {"pending_confirmation": None})
        return True

    def _get_key(self, tenant_id: int, user_id: int) -> str:
        return f"{tenant_id}:{user_id}"


# Singleton
state_manager = StateManager()
