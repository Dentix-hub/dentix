"""
Unified Typed Tool Contract & Base Definitions (T007 / D16, D17).

Replaces the legacy empty `ToolDefinition` scaffold with a strict, validated
contract unifying:
- Canonical tool identity & aliases
- Input & Output Pydantic schemas (`input_schema`, `output_schema`)
- Read/Write operation mode (`is_write`, `operation_class`, `risk_level`, `requires_confirmation`)
- Policy & RBAC/Capability references (`policy_intent`, `required_permission`, `capability`, `allowed_roles`)
- Explicit handler dispatch reference (`handler_key`) and availability status (`availability_status`)
"""

from typing import (
    Any,
    Callable,
    Dict,
    List,
    Literal,
    Optional,
    Tuple,
    Type,
    Union,
    get_args,
    get_origin,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.ai.tools.security import RiskLevel
from backend.core.commercial_registry import CapabilityKey, OperationClass
from backend.core.permissions import Permission, ROLE_PERMISSIONS, Role, has_permission


class ToolContractError(ValueError):
    """Raised when a tool or alias violates the unified ToolDefinition contract."""


VALID_ROLES = frozenset(
    r.value for r in Role if r not in (Role.GUEST, Role.PATIENT)
)
VALID_CAPABILITIES = frozenset(c.value for c in CapabilityKey)


def roles_for_permission(permission: Permission) -> List[str]:
    """Return sorted list of role values that hold `permission` in ROLE_PERMISSIONS."""
    return sorted(
        role.value
        for role, perms in ROLE_PERMISSIONS.items()
        if permission in perms
    )

AvailabilityStatus = Literal[
    "available",
    "unavailable_external_integration",
    "unavailable_unimplemented",
]

ToolSourceType = Literal[
    "catalog_core",
    "catalog_alias",
    "catalog_extra",
    "catalog_conversational",
]

PolicyIntentType = Literal[
    "read",
    "create",
    "update",
    "delete",
    "send",
    "conversational",
]


class UnavailableToolRecord(BaseModel):
    """
    Explicit record for phantom or unimplemented tool names referenced in legacy
    policy/validation layers so they are auditable and strictly non-executable.
    """

    model_config = ConfigDict(frozen=True)

    tool_name: str = Field(..., min_length=1)
    availability_status: Literal[
        "unavailable_unimplemented", "unavailable_external_integration"
    ] = "unavailable_unimplemented"
    is_executable: Literal[False] = False
    handler_key: None = None
    reason: str = Field(..., min_length=1)


def _pydantic_field_json_type(annotation: Any) -> str:
    """Resolve Python/Pydantic field annotation into JSON Schema primitive type."""
    origin = get_origin(annotation)
    if origin is not None:
        args = [a for a in get_args(annotation) if a is not type(None)]
        if args:
            return _pydantic_field_json_type(args[0])
    if annotation is int:
        return "integer"
    if annotation is float:
        return "number"
    if annotation is bool:
        return "boolean"
    if annotation is list or origin is list:
        return "array"
    if annotation is dict or origin is dict:
        return "object"
    return "string"


class ToolDefinition(BaseModel):
    """
    Single typed contract for every executable AI tool and alias in Dentix.
    Cannot be instantiated without complete schema, mode, RBAC, capability, and handler metadata.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    name: str = Field(..., min_length=1, description="Registered tool or alias name")
    canonical_name: str = Field(
        ..., min_length=1, description="Canonical tool name in ToolCatalog"
    )
    is_alias: bool = Field(
        False, description="True when this entry is an alias to canonical_name"
    )
    aliases: Tuple[str, ...] = Field(
        default_factory=tuple,
        description="Registered aliases pointing to this canonical tool",
    )
    description: str = Field(..., min_length=1, description="Tool description")
    parameters: Dict[str, str] = Field(
        default_factory=dict, description="Parameter name -> description map"
    )
    input_schema: Type[BaseModel] = Field(
        ..., description="Validated Pydantic Input model class"
    )
    output_schema: Type[BaseModel] = Field(
        ..., description="Validated Pydantic Output model class"
    )
    complexity: Literal["simple", "complex"] = Field(
        "simple", description="LLM routing complexity hint"
    )
    is_write: bool = Field(
        False, description="True if the tool mutates business/clinical state"
    )
    operation_class: str = Field(
        OperationClass.READ_HISTORY.value,
        description="OperationClass value (READ_HISTORY or WRITE_BUSINESS)",
    )
    risk_level: RiskLevel = Field(
        RiskLevel.SAFE, description="Execution security risk level"
    )
    requires_confirmation: bool = Field(
        False, description="True if write confirmation (D07/D09) is required"
    )
    policy_intent: PolicyIntentType = Field(
        "read", description="ExecutionPolicyEngine intent classification"
    )
    required_permission: Optional[Permission] = Field(
        None,
        description="Mandatory RBAC Permission for all non-conversational tools",
    )
    capability: Optional[str] = Field(
        None,
        description="Mandatory commercial CapabilityKey value for all non-conversational tools",
    )
    allowed_roles: List[str] = Field(
        ..., min_length=1, description="Explicit list of roles allowed (no default-allow)"
    )
    handler_key: str = Field(
        ...,
        min_length=3,
        description="Explicit executor dispatch reference (e.g. 'patient.get_patient_file')",
    )
    availability_status: Literal[
        "available", "unavailable_external_integration"
    ] = Field(
        "available",
        description="Runtime availability status of underlying integration",
    )
    include_in_default_prompt: bool = Field(
        True,
        description="Whether this tool is included in the 32 default prompt schemas",
    )
    source: ToolSourceType = Field(
        "catalog_core",
        description="Catalog entry classification",
    )

    @model_validator(mode="after")
    def _validate_complete_contract(self) -> "ToolDefinition":
        if not isinstance(self.input_schema, type) or not issubclass(
            self.input_schema, BaseModel
        ):
            raise ToolContractError(
                f"Tool '{self.name}' must provide a concrete BaseModel subclass for input_schema."
            )
        if self.input_schema is BaseModel:
            raise ToolContractError(
                f"Tool '{self.name}' cannot use bare BaseModel as input_schema."
            )

        if not isinstance(self.output_schema, type) or not issubclass(
            self.output_schema, BaseModel
        ):
            raise ToolContractError(
                f"Tool '{self.name}' must provide a concrete BaseModel subclass for output_schema."
            )
        if self.output_schema is BaseModel:
            raise ToolContractError(
                f"Tool '{self.name}' cannot use bare BaseModel as output_schema."
            )

        param_keys = set(self.parameters.keys())
        schema_keys = set(self.input_schema.model_fields.keys())
        if param_keys != schema_keys:
            raise ToolContractError(
                f"Tool '{self.name}' parameter keys {sorted(param_keys)} do not match "
                f"input_schema '{self.input_schema.__name__}' fields {sorted(schema_keys)}."
            )

        if self.is_alias:
            if self.name == self.canonical_name:
                raise ToolContractError(
                    f"Alias tool '{self.name}' must have a distinct canonical_name."
                )
            if self.aliases:
                raise ToolContractError(
                    f"Alias tool '{self.name}' cannot declare nested aliases."
                )
        else:
            if self.name != self.canonical_name:
                raise ToolContractError(
                    f"Canonical tool '{self.name}' must have canonical_name == name."
                )

        if not self.allowed_roles:
            raise ToolContractError(
                f"Tool '{self.name}' must declare explicit allowed_roles (no default-allow)."
            )
        invalid_roles = set(self.allowed_roles) - VALID_ROLES
        if invalid_roles:
            raise ToolContractError(
                f"Tool '{self.name}' contains invalid allowed_roles: {sorted(invalid_roles)}."
            )

        expected_op_class = (
            OperationClass.WRITE_BUSINESS.value
            if self.is_write
            else OperationClass.READ_HISTORY.value
        )
        if self.operation_class != expected_op_class:
            raise ToolContractError(
                f"Tool '{self.name}' operation_class '{self.operation_class}' mismatches "
                f"is_write={self.is_write} (expected '{expected_op_class}')."
            )

        if self.is_write:
            if not self.requires_confirmation:
                raise ToolContractError(
                    f"Write tool '{self.name}' must set requires_confirmation=True."
                )
            if self.risk_level not in (RiskLevel.WRITE, RiskLevel.CRITICAL):
                raise ToolContractError(
                    f"Write tool '{self.name}' must have WRITE or CRITICAL risk_level."
                )
        else:
            if self.requires_confirmation:
                raise ToolContractError(
                    f"Read/non-mutating tool '{self.name}' cannot set requires_confirmation=True."
                )
            if self.risk_level != RiskLevel.SAFE:
                raise ToolContractError(
                    f"Read/non-mutating tool '{self.name}' must have SAFE risk_level."
                )

        if self.source != "catalog_conversational":
            if not isinstance(self.required_permission, Permission):
                raise ToolContractError(
                    f"Domain tool '{self.name}' must specify a valid Permission enum (no default-allow)."
                )
            if not self.capability or self.capability not in VALID_CAPABILITIES:
                raise ToolContractError(
                    f"Domain tool '{self.name}' must specify a valid CapabilityKey value (got '{self.capability}')."
                )
            unauthorized_roles = [
                r
                for r in self.allowed_roles
                if not has_permission(r, self.required_permission)
            ]
            if unauthorized_roles:
                raise ToolContractError(
                    f"Tool '{self.name}' allowed_roles {unauthorized_roles} do not hold "
                    f"required_permission '{self.required_permission.value}' in ROLE_PERMISSIONS."
                )
        else:
            if self.required_permission is not None or self.capability is not None:
                raise ToolContractError(
                    f"Conversational pseudo-tool '{self.name}' must have required_permission=None and capability=None."
                )

        if "." not in self.handler_key:
            raise ToolContractError(
                f"Tool '{self.name}' handler_key '{self.handler_key}' must be in 'owner.method' format."
            )

        return self

    def required_parameter_names(self) -> List[str]:
        """Return only the parameters that are required in `input_schema`."""
        return [
            field_name
            for field_name, field_info in self.input_schema.model_fields.items()
            if field_info.is_required()
        ]

    def optional_parameter_names(self) -> List[str]:
        """Return the parameters that are optional / have defaults in `input_schema`."""
        return [
            field_name
            for field_name, field_info in self.input_schema.model_fields.items()
            if not field_info.is_required()
        ]

    def to_schema(self) -> Dict[str, Any]:
        """Convert to OpenAI/Groq function schema format derived from `input_schema`."""
        properties: Dict[str, Dict[str, Any]] = {}
        for field_name, field_info in self.input_schema.model_fields.items():
            desc = (
                self.parameters.get(field_name)
                or field_info.description
                or field_name
            )
            prop_entry: Dict[str, Any] = {
                "type": _pydantic_field_json_type(field_info.annotation),
                "description": desc,
            }
            if not field_info.is_required() and field_info.default is not None:
                prop_entry["default"] = field_info.default
            properties[field_name] = prop_entry

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": self.required_parameter_names(),
                },
            },
        }


class Tool:
    """
    Represents a registered tool in the unified ToolCatalog.
    Wraps a validated `ToolDefinition` and forbids untyped or incomplete registration.
    """

    def __init__(
        self,
        name: Optional[str] = None,
        description: Optional[str] = None,
        parameters: Optional[Dict[str, str]] = None,
        complexity: Literal["simple", "complex"] = "simple",
        allowed_roles: Optional[List[str]] = None,
        handler: Optional[Callable] = None,
        *,
        definition: Optional[ToolDefinition] = None,
        canonical_name: Optional[str] = None,
        is_alias: bool = False,
        aliases: Tuple[str, ...] = (),
        input_schema: Optional[Type[BaseModel]] = None,
        output_schema: Optional[Type[BaseModel]] = None,
        is_write: bool = False,
        operation_class: Optional[str] = None,
        risk_level: Optional[RiskLevel] = None,
        requires_confirmation: Optional[bool] = None,
        policy_intent: PolicyIntentType = "read",
        required_permission: Optional[Permission] = None,
        capability: Optional[str] = None,
        handler_key: Optional[str] = None,
        availability_status: Literal[
            "available", "unavailable_external_integration"
        ] = "available",
        include_in_default_prompt: bool = True,
        source: ToolSourceType = "catalog_core",
    ):
        if definition is not None:
            if not isinstance(definition, ToolDefinition):
                raise ToolContractError(
                    "Tool(definition=...) requires a valid ToolDefinition instance."
                )
            self.definition = definition
        else:
            if not name or not description or parameters is None:
                raise ToolContractError(
                    "Tool requires name, description, parameters, and full contract metadata."
                )
            if allowed_roles is None:
                raise ToolContractError(
                    f"Tool '{name}' must explicitly specify allowed_roles (default-allow is forbidden)."
                )
            if input_schema is None or output_schema is None:
                raise ToolContractError(
                    f"Tool '{name}' must explicitly specify input_schema and output_schema."
                )
            if not handler_key:
                raise ToolContractError(
                    f"Tool '{name}' must explicitly specify handler_key."
                )
            resolved_op_class = operation_class or (
                OperationClass.WRITE_BUSINESS.value
                if is_write
                else OperationClass.READ_HISTORY.value
            )
            resolved_risk = risk_level or (
                RiskLevel.WRITE if is_write else RiskLevel.SAFE
            )
            resolved_confirm = (
                requires_confirmation
                if requires_confirmation is not None
                else bool(is_write)
            )
            try:
                self.definition = ToolDefinition(
                    name=name,
                    canonical_name=canonical_name or name,
                    is_alias=is_alias,
                    aliases=aliases,
                    description=description,
                    parameters=parameters,
                    input_schema=input_schema,
                    output_schema=output_schema,
                    complexity=complexity,
                    is_write=is_write,
                    operation_class=resolved_op_class,
                    risk_level=resolved_risk,
                    requires_confirmation=resolved_confirm,
                    policy_intent=policy_intent,
                    required_permission=required_permission,
                    capability=capability,
                    allowed_roles=allowed_roles,
                    handler_key=handler_key,
                    availability_status=availability_status,
                    include_in_default_prompt=include_in_default_prompt,
                    source=source,
                )
            except Exception as exc:
                if isinstance(exc, ToolContractError):
                    raise
                raise ToolContractError(str(exc)) from exc

        self.name = self.definition.name
        self.canonical_name = self.definition.canonical_name
        self.is_alias = self.definition.is_alias
        self.aliases = self.definition.aliases
        self.description = self.definition.description
        self.parameters = dict(self.definition.parameters)
        self.input_schema = self.definition.input_schema
        self.output_schema = self.definition.output_schema
        self.complexity = self.definition.complexity
        self.is_write = self.definition.is_write
        self.operation_class = self.definition.operation_class
        self.risk_level = self.definition.risk_level
        self.requires_confirmation = self.definition.requires_confirmation
        self.policy_intent = self.definition.policy_intent
        self.required_permission = self.definition.required_permission
        self.capability = self.definition.capability
        self.allowed_roles = list(self.definition.allowed_roles)
        self.handler_key = self.definition.handler_key
        self.availability_status = self.definition.availability_status
        self.include_in_default_prompt = self.definition.include_in_default_prompt
        self.source = self.definition.source
        self.handler = handler

    def to_schema(self) -> Dict[str, Any]:
        """Convert to OpenAI/Groq function schema format."""
        return self.definition.to_schema()

    def __repr__(self) -> str:
        return (
            f"<Tool {self.name} (canonical={self.canonical_name}, "
            f"mode={'WRITE' if self.is_write else 'READ'}, "
            f"perm={self.required_permission.value if self.required_permission else 'NONE'})>"
        )
