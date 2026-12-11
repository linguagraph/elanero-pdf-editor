"""How the SDK adapter reads the client's elicitation capability (design m1.md 2.4).

The in-memory Client always declares form and URL elicitation when given a callback, so the bare
`elicitation: {}` case is covered here by calling the adapter's rule with a fake session.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mcp import types

from pdfeditor.mcp.sdk import _client_info

pytestmark = pytest.mark.desktop_only


def _ctx(capabilities: types.ClientCapabilities | None) -> Any:
    session = SimpleNamespace(client_capabilities=capabilities, client_params=None)
    return SimpleNamespace(session=session, protocol_version="2026-07-28")


@pytest.mark.parametrize(
    ("elicitation", "form"),
    [
        (None, False),  # nothing declared
        (types.ElicitationCapability(), True),  # a bare `elicitation: {}` counts as form support
        (types.ElicitationCapability(form=types.FormElicitationCapability()), True),
        (types.ElicitationCapability(url=types.UrlElicitationCapability()), False),  # URL only
    ],
)
def test_form_elicitation_follows_the_sdk_rule(
    elicitation: types.ElicitationCapability | None, form: bool
) -> None:
    assert (
        _client_info(_ctx(types.ClientCapabilities(elicitation=elicitation))).elicitation_form
        is form
    )


def test_no_capabilities_object_means_no_form_elicitation() -> None:
    assert _client_info(_ctx(None)).elicitation_form is False
