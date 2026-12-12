"""The window's end of the live pipe, for the relay tests (design m4.md 4.2, 4.3).

:func:`answer` turns one frame from the relay into the frame the window sends back, running the
call on a :class:`LiveHost` in this process. The Windows round trip serves it over a real pipe;
the headless tests hand it to a scripted connection. The production loop is M4.3d's.
"""

from __future__ import annotations

import base64
from typing import Any

from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp.core import ClientInfo
from pdfeditor.mcp.errors import ProtocolFault, ToolError
from pdfeditor.mcp.live.host import LiveHost


def session_info(session: DocumentSession) -> dict[str, Any]:
    """The fields of the hello answer, as open_document reports them (the window's side)."""
    assert session.path is not None
    with session.lock:
        info = session.document.info()
        title = session.document.metadata().title
    return {
        "v": 1,
        "file_name": session.path.name,
        "pages": info.page_count,
        "title": title,
        "has_forms": info.has_forms,
        "has_signatures": info.has_signatures,
    }


def answer(host: LiveHost, info: dict[str, Any], frame: dict[str, Any]) -> dict[str, Any]:
    """The window's answer to one frame: the hello answer, or the result of one call."""
    if frame["op"] == "hello":
        return {**info, "doc": host.handle}
    try:
        outcome = host.call(frame["tool"], frame["args"], ClientInfo()).result(timeout=60)
    except ProtocolFault as fault:
        return {
            "id": frame["id"],
            "fault": {"code": fault.code, "message": fault.message, "data": fault.data},
        }
    except ToolError as error:  # LiveEnded is a ToolError too
        return {
            "id": frame["id"],
            "error": {"code": error.code, "reason": error.reason, "data": error.data},
        }
    ok: dict[str, Any] = {"structured": dict(outcome.structured), "text": outcome.text}
    if outcome.image is not None:
        data, media_type = outcome.image
        ok["image"] = {"data": base64.b64encode(data).decode("ascii"), "media_type": media_type}
    return {"id": frame["id"], "ok": ok}
