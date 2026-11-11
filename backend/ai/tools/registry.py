"""
Unified AI Tool Registry (T007 / D16, D17).

Manages the single verified ToolCatalog, resolves canonical names and aliases,
and strictly blocks untyped tools, phantom policy names, and unapproved
extensions (such as `sample_echo.py` / `echo_test`) from becoming executable.
"""

import logging
from typing import Dict, List, Optional

from backend.core.permissions import Permission

from .base import Tool, ToolContractError, ToolDefinition, UnavailableToolRecord
from .definitions import (
    APPROVED_CATALOG_TOOL_NAMES,
    APPROVED_EXTENSION_NAMES,
    UNAVAILABLE_PHANTOM_TOOLS,
    register_default_tools,
)

logger = logging.getLogger(__name__)


class ToolRegistry:
    """
    Verified registry for AI tools backed by the single ToolCatalog.
    Automatic extension discovery is disabled to prevent unapproved/untyped
    extensions from becoming executable.
    """

    def __init__(self) -> None:
        self._tools: Dict[str, Tool] = {}
        self._unavailable: Dict[str, UnavailableToolRecord] = dict(
            UNAVAILABLE_PHANTOM_TOOLS
        )
        register_default_tools(self)

    def discover_extensions(self) -> List[str]:
        """
        Extension auto-discovery guard.
        Only extensions explicitly listed in `APPROVED_EXTENSION_NAMES` and carrying
        a complete `ToolDefinition` contract may be loaded. Unapproved extensions
        (e.g. `sample_echo.py` / `echo_test`) are rejected and never registered.
        """
        if not APPROVED_EXTENSION_NAMES:
            logger.info(
                "[EXTENSION GUARD] Automatic extension loading blocked: APPROVED_EXTENSION_NAMES is empty."
            )
            return []

        import importlib.util
        import os

        loaded: List[str] = []
        ext_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "extensions"
        )
        if not os.path.exists(ext_dir):
            return loaded

        for filename in sorted(os.listdir(ext_dir)):
            if filename.endswith(".py") and not filename.startswith("__"):
                ext_stem = filename[:-3]
                if ext_stem not in APPROVED_EXTENSION_NAMES:
                    logger.warning(
                        "[EXTENSION GUARD] Skipping unapproved extension module: %s",
                        filename,
                    )
                    continue
                try:
                    module_name = f"backend.ai.extensions.{ext_stem}"
                    spec = importlib.util.spec_from_file_location(
                        module_name, os.path.join(ext_dir, filename)
                    )
                    if spec is None or spec.loader is None:
                        continue
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)

                    if hasattr(module, "TOOLS"):
                        for tool in module.TOOLS:
                            if (
                                isinstance(tool, Tool)
                                and tool.name in APPROVED_EXTENSION_NAMES
                            ):
                                self.register(tool, allow_custom_contract=True)
                                loaded.append(tool.name)
                except Exception as exc:
                    logger.warning(
                        "[EXTENSION GUARD] Rejected extension %s: %s", filename, exc
                    )
        return loaded

    def register(
        self, tool: Tool, *, allow_custom_contract: bool = False
    ) -> None:
        """
        Register a validated `Tool` instance.
        Raises `ToolContractError` if the tool lacks a complete `ToolDefinition`,
        is marked unavailable, or is an unapproved extension.
        """
        if not isinstance(tool, Tool):
            raise ToolContractError(
                f"Cannot register non-Tool object of type {type(tool).__name__}."
            )
        definition = getattr(tool, "definition", None)
        if not isinstance(definition, ToolDefinition):
            raise ToolContractError(
                f"Tool '{getattr(tool, 'name', '<unknown>')}' is missing a validated ToolDefinition contract."
            )
        # Re-validate contract integrity in case an instance was mutated or constructed via __new__
        definition._validate_complete_contract()

        if tool.name in self._unavailable:
            raise ToolContractError(
                f"Tool '{tool.name}' is explicitly marked unavailable ({self._unavailable[tool.name].availability_status}) and cannot be registered as executable."
            )

        if (
            not allow_custom_contract
            and tool.name not in APPROVED_CATALOG_TOOL_NAMES
        ):
            raise ToolContractError(
                f"Tool '{tool.name}' is not in APPROVED_CATALOG_TOOL_NAMES; unapproved tools/extensions cannot be registered."
            )

        self._tools[tool.name] = tool

    def get(self, name: str) -> Optional[Tool]:
        """Get a registered executable tool or alias by name."""
        if not name or name in self._unavailable:
            return None
        return self._tools.get(name)

    def get_definition(self, name: str) -> Optional[ToolDefinition]:
        """Get the validated `ToolDefinition` for a tool or alias name."""
        tool = self.get(name)
        return tool.definition if tool is not None else None

    def resolve_canonical_name(self, name: str) -> Optional[str]:
        """Resolve a tool or alias name to its canonical tool name, or None if unknown."""
        defn = self.get_definition(name)
        return defn.canonical_name if defn is not None else None

    def is_unavailable_tool(self, name: str) -> bool:
        """Return True if `name` is an explicitly registered unavailable/phantom tool."""
        return name in self._unavailable

    def get_unavailable_record(
        self, name: str
    ) -> Optional[UnavailableToolRecord]:
        """Return the `UnavailableToolRecord` for a phantom/unavailable tool name."""
        return self._unavailable.get(name)

    def unavailable_tools(self) -> Dict[str, UnavailableToolRecord]:
        """Return all explicitly unavailable/phantom tool records."""
        return dict(self._unavailable)

    def all(self) -> List[Tool]:
        """
        Return the 32 canonical default tools exposed to the LLM prompt and `/ai/tools`.
        Aliases, internal extra tools, and conversational pseudo-tools are excluded here
        but remain registered and verifiable via `all_executable()` and `get()`.
        """
        return [
            t
            for t in self._tools.values()
            if t.definition.include_in_default_prompt
        ]

    def all_executable(self) -> List[Tool]:
        """Return all 39 executable tools (canonical + aliases + extra + conversational)."""
        return list(self._tools.values())

    def all_definitions(self) -> List[ToolDefinition]:
        """Return all 39 validated `ToolDefinition` contracts."""
        return [t.definition for t in self._tools.values()]

    def aliases_map(self) -> Dict[str, str]:
        """Return `{alias_name: canonical_name}` for all registered aliases."""
        return {
            t.name: t.canonical_name
            for t in self._tools.values()
            if t.is_alias
        }

    def permission_map(self) -> Dict[str, Permission]:
        """Return `{tool_or_alias_name: Permission}` derived from the unified catalog."""
        return {
            t.name: t.required_permission
            for t in self._tools.values()
            if t.required_permission is not None
        }

    def capability_map(self) -> Dict[str, str]:
        """Return `{tool_or_alias_name: capability_key}` derived from the unified catalog."""
        return {
            t.name: t.capability
            for t in self._tools.values()
            if t.capability is not None
        }

    def input_schema_map(self) -> Dict[str, type]:
        """Return `{tool_or_alias_name: input_schema}` derived from the unified catalog."""
        return {t.name: t.input_schema for t in self._tools.values()}

    def output_schema_map(self) -> Dict[str, type]:
        """Return `{tool_or_alias_name: output_schema}` derived from the unified catalog."""
        return {t.name: t.output_schema for t in self._tools.values()}


# Global unified registry instance
tool_registry = ToolRegistry()
