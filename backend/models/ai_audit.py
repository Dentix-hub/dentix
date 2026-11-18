from sqlalchemy import (
    Column,
    Integer,
    String,
    Text,
    DateTime,
    ForeignKey,
    Boolean,
    Float,
    Numeric,
    CheckConstraint,
    column,
)
from sqlalchemy.orm import relationship
from datetime import datetime, timezone
from .base import Base
from rls.schemas import Permissive, ConditionArg, Command


class AILog(Base):
    """
    Unified AI Log (v2) - Enforces Rule 10 & Phase 0 of AI Analytics Engine.
    Consolidates Audit + Usage + Performance metrics.

    Backward-compat aliases for legacy code that used AIUsageLog columns:
    - response_tool  → tool
    - success        → computed from status
    - response_time_ms → execution_time_ms
    - username       → resolved via user relationship
    - query          → input_text
    """

    __tablename__ = "ai_logs"
    __table_args__ = (
        CheckConstraint("cost >= 0", name="ck_ai_logs_cost_nonnegative"),
    )

    __rls_policies__ = [
        Permissive(
            condition_args=[ConditionArg(comparator_name="tenant_id", type=Integer)],
            cmd=[Command.select, Command.update, Command.delete, Command.insert],
            custom_expr=lambda x: column("tenant_id") == x,
        )
    ]

    # Core Identity
    id = Column(Integer, primary_key=True, index=True)
    trace_id = Column(
        String(50), index=True, nullable=False
    )  # UUID for request lifecycle
    tenant_id = Column(Integer, index=True)
    user_id = Column(Integer, ForeignKey("users.id"))

    # Request Context
    intent = Column(String(100), index=True)  # e.g. "appointment_booking", "general_qa"
    tool = Column(String(100))  # e.g. "create_appointment"
    model = Column(String(50))  # e.g. "llama-3-8b"

    # Data Payload (Sanitized)
    input_text = Column(Text)  # The user's prompt
    output_text = Column(Text)  # The AI's final response
    tool_params = Column(Text)  # JSON of extracted parameters
    tool_result = Column(Text)  # JSON of execution result

    # Performance & Cost (nullable: None distinguishes unavailable/unknown from 0)
    execution_time_ms = Column(Integer)  # Total latency
    tokens_in = Column(Integer, nullable=True)
    tokens_out = Column(Integer, nullable=True)
    cost = Column(Numeric(18, 6), nullable=True)  # Recorded cost if known
    confidence = Column(Float, nullable=True)  # 0.0 to 1.0 when genuinely measured

    # Status & Error Handling
    status = Column(
        String(20), index=True
    )  # SUCCESS, FAILURE, BLOCKED, UNCERTAIN, NEEDS_CONFIRMATION
    error_type = Column(String(50), nullable=True)  # Closed safe error code
    error_details = Column(Text, nullable=True)  # Legacy historical column (never populated for new logs)

    # Governance
    policy_check = Column(Boolean, nullable=True)
    scribe_mode = Column(Boolean, default=False)  # Was Medical Scribe Mode active?

    # Legacy compat columns stored for backward-compat queries (AIUsageLog fields)
    username = Column(String, nullable=True)        # cached username at log time
    created_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        index=True,
    )  # alias for timestamp

    timestamp = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        index=True,
    )

    # Relationships
    user = relationship("User")

    # --------------- Backward-compat properties ---------------
    @property
    def response_tool(self) -> str:
        """Compat alias for legacy AIUsageLog.response_tool → AILog.tool."""
        return self.tool

    @property
    def query(self) -> str:
        """Compat alias for legacy AIUsageLog.query → AILog.input_text."""
        return self.input_text

    @property
    def success(self) -> bool:
        """Compat alias: True when status == SUCCESS."""
        return self.status == "SUCCESS"

    @property
    def response_time_ms(self) -> float:
        """Compat alias for legacy AIUsageLog.response_time_ms → execution_time_ms."""
        return float(self.execution_time_ms or 0)
