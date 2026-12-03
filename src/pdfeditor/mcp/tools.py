"""The action tools: their schemas from ``tools.json``, and the run of an action (design m1.md 2.5,
2.3 steps 4 and 7).

The frozen exe has no ``scripts/`` folder, so the schemas the generator wrote are read at run time
through ``bundle.data_path``. A test checks that ``tools/list`` still matches the file.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from enum import Enum
from functools import cache
from typing import Any

from pdfeditor import actions
from pdfeditor.bundle import data_path
from pdfeditor.mcp.catalogue import ALLOWED, ToolDef
from pdfeditor.mcp.core import CallContext, ToolOutcome
from pdfeditor.mcp.decode import decode_action_args


@cache
def _schemas() -> Mapping[str, Any]:
    """The ``inputSchema`` of every tool in ``tools.json``, by tool name."""
    text = data_path("mcp", "tools.json").read_text(encoding="utf-8")
    return {entry["name"]: entry["inputSchema"] for entry in json.loads(text)["tools"]}


def action_tools() -> tuple[ToolDef, ...]:
    """The action allowlist, each with the input schema the generator wrote for it."""
    schemas = _schemas()
    return tuple(dataclasses.replace(tool, input_schema=schemas[tool.name]) for tool in ALLOWED)


def run_action(ctx: CallContext) -> ToolOutcome:
    """The handler of every action tool (catalogue ``ACTION_HANDLER``)."""
    tool = ctx.tool
    assert tool.action is not None
    entry = ctx.core.handles.get(ctx.arguments["doc"])  # step 4: UNKNOWN_HANDLE
    args = decode_action_args(tool, ctx.arguments, ctx.core.policy)  # step 5
    with entry.session.lock:  # step 7: MuPDF is not thread-safe (AGENTS.md rule 6)
        result = actions.run(entry.session, tool.action, args)  # NotSupported, Refused, ...
    value = _plain(result.value)
    return ToolOutcome(
        {"label": result.label, "executed": result.executed, "value": value},
        text=result.label or "Done.",
    )


def _plain(value: object) -> Any:
    """An action's result as JSON. A value that has no JSON form is an internal error."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, list | tuple | frozenset):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {str(_plain(key)): _plain(item) for key, item in value.items()}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    raise TypeError(f"no JSON form for {type(value).__name__}")
