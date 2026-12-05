"""Tool definitions live in ONE neutral format (ToolSpec = name + description + JSON Schema).

MCP servers already publish JSON Schema; we convert MCP tools -> ToolSpec here, and each
provider adapter converts ToolSpec -> its own wire format.
"""
from __future__ import annotations

from typing import Any

from .types import ToolSpec

SEP = "__"  # provider tool names allow [a-zA-Z0-9_-] only, so no dots
_DROP_KEYS = {"title", "$schema", "examples"}


def clean_schema(schema: Any, *, _in_properties: bool = False) -> Any:
    """Strip keywords some providers reject. Property *names* (e.g. a field called 'title') are kept."""
    if isinstance(schema, dict):
        out = {}
        for k, v in schema.items():
            if not _in_properties and k in _DROP_KEYS:
                continue
            out[k] = clean_schema(v, _in_properties=(k == "properties" and not _in_properties))
        return out
    if isinstance(schema, list):
        return [clean_schema(v) for v in schema]
    return schema


def namespaced(prefix: str, name: str) -> str:
    return f"{prefix}{SEP}{name}"


def split_tool_name(full: str) -> tuple[str, str]:
    prefix, _, name = full.partition(SEP)
    return prefix, name


def mcp_tool_to_spec(prefix: str, name: str, description: str | None, input_schema: dict | None) -> ToolSpec:
    params = clean_schema(input_schema or {"type": "object", "properties": {}})
    params.setdefault("type", "object")
    params.setdefault("properties", {})
    return ToolSpec(name=namespaced(prefix, name), description=(description or "").strip(), parameters=params)
