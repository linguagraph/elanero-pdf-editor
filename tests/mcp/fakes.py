"""Tool definitions that drive the M1.1 pipeline, with no document and no engine.

Handlers are named by dotted path (``tests.mcp.fakes:probe``), the way the catalogue names them, so
the lazy resolution is exercised too. ``CALLS`` records which handler ran: the gate tests check that
a refused request never reached its handler.
"""

from __future__ import annotations

from pdfeditor.actions.base import InvalidArgs, Refused
from pdfeditor.mcp.catalogue import Annotations, ClientNeed, ToolDef
from pdfeditor.mcp.core import CallContext, ToolOutcome

CALLS: list[str] = []

PROBE_SCHEMA = {
    "type": "object",
    "properties": {
        "mode": {"type": "string", "enum": ["ok", "action_error", "refused", "internal"]},
        "count": {"type": "integer", "minimum": 0},
    },
    "required": ["mode"],
    "additionalProperties": False,
}
NO_ARGUMENTS = {"type": "object", "properties": {}, "additionalProperties": False}


def probe(ctx: CallContext) -> ToolOutcome:
    CALLS.append("probe")
    mode = ctx.arguments["mode"]
    if mode == "action_error":
        raise InvalidArgs("bad page", reason="page")
    if mode == "refused":
        raise Refused("no")
    if mode == "internal":
        # The text names a path, as a real engine error can. It must never reach the client.
        raise RuntimeError("C:/secret/contract.pdf is corrupt")
    return ToolOutcome({"mode": mode, "count": ctx.arguments.get("count", 0)}, text="probed")


def save(ctx: CallContext) -> ToolOutcome:
    CALLS.append("save")
    return ToolOutcome({"saved": True}, text="saved")


PROBE = ToolDef(
    name="probe",
    title="Probe",
    description="A test tool with no client need.",
    annotations=Annotations(read_only=True),
    handler="tests.mcp.fakes:probe",
    input_schema=PROBE_SCHEMA,
)
SAVE = ToolDef(
    name="save_probe",
    title="Save probe",
    description="A test tool that needs form elicitation, as save does.",
    annotations=Annotations(read_only=False, destructive=True),
    handler="tests.mcp.fakes:save",
    client_needs=frozenset({ClientNeed.ELICITATION_FORM}),
    input_schema=NO_ARGUMENTS,
)
TOOLS = (SAVE, PROBE)
