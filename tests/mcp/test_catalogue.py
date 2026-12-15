"""The tool catalogue (design m1.md 2.5, m0.md 2.2): the allowlist, its exclusions, the request
filter (D31, D39) and the restyle labels (D40)."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from pdfeditor.actions import REGISTRY, available_for, requirement_holds
from pdfeditor.actions.comments import RestyleAnnotations, StyleField, restyle_label
from pdfeditor.core.jobs import CancelToken
from pdfeditor.engine.base import Capabilities
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp.catalogue import (
    ACTION_HANDLER,
    ALLOWED,
    EXCLUDED,
    REDACTION_APPLY_HANDLER,
    TOOLS,
    ToolDef,
    visible,
)
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore
from pdfeditor.mcp.errors import INVALID_PARAMS, ProtocolFault
from pdfeditor.model import platform
from tests.mcp import fakes

pytestmark = pytest.mark.desktop_only


def test_every_allowed_tool_is_a_registry_action() -> None:
    for tool in ALLOWED:
        assert tool.action in REGISTRY, tool.name
        assert tool.name == tool.action.replace(".", "_")
        # redaction_apply adds the leak report to the generic action handler (M1.7).
        expected = REDACTION_APPLY_HANDLER if tool.name == "redaction_apply" else ACTION_HANDLER
        assert tool.handler == expected


def test_the_allowlist_has_43_tools_and_the_exclusions_have_9() -> None:
    assert len(ALLOWED) == 43
    assert len(EXCLUDED) == 9


def test_allowed_and_excluded_cover_the_registry_exactly() -> None:
    allowed = {tool.action for tool in ALLOWED}
    excluded = set(EXCLUDED)

    assert len(REGISTRY) == 52
    assert allowed.isdisjoint(excluded)
    assert allowed | excluded == set(REGISTRY)


def test_every_exclusion_has_a_reason() -> None:
    assert all(reason.strip() for reason in EXCLUDED.values())


def test_tool_names_are_unique_and_the_order_is_deterministic() -> None:
    names = [tool.name for tool in ALLOWED]
    assert len(names) == len(set(names))
    first = McpCore(ServerConfig(), ALLOWED).list_tools()
    second = McpCore(ServerConfig(), ALLOWED).list_tools()
    assert first == second
    assert [entry["name"] for entry in first] == sorted(names)


def test_the_production_table_holds_only_the_lifecycle_tools() -> None:
    # M1.2 (#903) fills TOOLS with the lifecycle tools; M1.5 adds undo, redo and saving; M1.8a adds
    # the long service tools, M1.8b the assembly tools and M1.8c the export tools. The action tools
    # live in ALLOWED.
    assert [tool.name for tool in TOOLS] == [
        "open_document",
        "close_document",
        "open_live_document",  # M4.3c: the window's shared document, with the lifecycle tools
        "list_documents",
        "get_page_info",
        "get_text",
        "search",
        "render_page",
        "get_metadata",
        "get_outline",
        "list_annotations",
        "list_redaction_marks",
        "list_page_objects",
        "list_attachments",
        "list_form_fields",
        "signature_status",
        "undo",
        "redo",
        "save_as",
        "save",
        "ocr_document",
        "optimize_to_file",
        "extract_pages",
        "split_document",
        "merge_files",
        "export_page_images",
        "export_document",
    ]


def test_no_password_or_security_action_is_reachable() -> None:
    assert not [t for t in ALLOWED if t.action and t.action.startswith("security.")]
    assert "security.set" in EXCLUDED
    assert "security.remove" in EXCLUDED
    for tool in ALLOWED:
        assert "password" not in tool.name
        spec = REGISTRY[tool.action or ""]
        fields = {f.name for f in dataclasses.fields(spec.args)}
        if "password" in fields:
            # The server fixes a password field, so a model can never supply one (D21).
            assert tool.fixed_fields.get("password") is None, tool.name


@pytest.mark.parametrize(
    ("field", "flag", "label"),
    [
        ("color", False, "Change Color"),
        ("fill", False, "Change Fill"),
        ("opacity", False, "Change Opacity"),
        ("border_width", False, "Change Line Width"),
        ("font_size", False, "Change Font Size"),
        ("author", False, "Change Author"),
        ("subject", False, "Change Subject"),
        ("contents", False, "Edit Comment Text"),
        ("locked", True, "Lock Comment"),
        ("locked", False, "Unlock Comment"),
    ],
)
def test_restyle_label_gives_the_desktop_strings(field: str, flag: bool, label: str) -> None:
    assert restyle_label(field, flag) == label


def test_restyle_label_rejects_an_unknown_field() -> None:
    with pytest.raises(ValueError):
        restyle_label("no_such_field", False)


def test_restyle_has_no_label_argument_in_the_catalogue() -> None:
    restyle = next(t for t in ALLOWED if t.action == "annotations.restyle")
    assert restyle.fixed_fields == {"label": "", "merge_key": ""}
    assert RestyleAnnotations((), StyleField.OPACITY).label == ""


def test_an_action_tool_is_visible_only_when_its_requirement_holds() -> None:
    tool = next(t for t in ALLOWED if t.action == "annotations.create")
    platform_caps = platform.current()
    on = SimpleNamespace(annotations_write=True)
    off = SimpleNamespace(annotations_write=False)

    assert visible(tool, on, platform_caps)
    assert not visible(tool, off, platform_caps)


def test_a_non_action_tool_is_visible_only_when_its_requires_hold() -> None:
    tool = ToolDef(
        name="ocr_probe",
        title="OCR probe",
        description="A tool that needs OCR.",
        annotations=fakes.PROBE.annotations,
        handler="tests.mcp.fakes:probe",
        requires=("ocr",),
    )
    engine = SimpleNamespace()
    assert visible(tool, engine, SimpleNamespace(ocr=True))
    assert not visible(tool, engine, SimpleNamespace(ocr=False))


def test_available_for_matches_the_flags_it_is_given() -> None:
    platform_caps = platform.current()
    everything = available_for(_engine_flags(True), platform_caps)
    nothing = available_for(_engine_flags(False), platform_caps)

    assert set(nothing) <= set(everything)
    assert "annotations.create" in everything
    assert "annotations.create" not in nothing


def test_requirement_holds_reads_a_platform_flag_from_the_platform() -> None:
    assert requirement_holds("ocr", SimpleNamespace(), SimpleNamespace(ocr=True))
    assert not requirement_holds("ocr", SimpleNamespace(ocr=True), SimpleNamespace(ocr=False))


def _engine_flags(value: bool) -> object:
    names = {f.name for f in dataclasses.fields(Capabilities)}
    return SimpleNamespace(**{name: value for name in names})


def test_a_hidden_tool_is_absent_from_the_list_and_unknown_on_call() -> None:
    core = McpCore(ServerConfig(), fakes.TOOLS, visible=lambda tool: tool.name != "probe")
    assert [entry["name"] for entry in core.list_tools()] == ["save_probe"]

    with pytest.raises(ProtocolFault) as caught:
        core.call_tool(
            "probe",
            {"mode": "ok"},
            ClientInfo(),
            NO_PROGRESS,
            CancelToken(),
        )
    assert caught.value.code == INVALID_PARAMS
    assert caught.value.message == "Unknown tool: probe"
    assert "probe" not in fakes.CALLS
