"""Resources: a page as a PNG, and a page's text (design m1.md 2.12, M1.6).

``elanero://doc/<handle>/page/<index>.png`` is a page rendered at 96 dpi with the ``render_page``
limits, and ``elanero://doc/<handle>/page/<index>/text`` is its text with the untrusted label that
``get_text`` puts first. Both reuse the read tools' handlers, so the checks and the engine calls
are the same as the tools'. Resources are not tools: nothing here touches the catalogue.

Every function here runs on the engine worker (``McpCore.submit_work``), and the SDK adapter turns
the plain results into protocol types. A failure is JSON-RPC ``-32602`` with the tool's own
``{code, reason, retryable}`` as ``data``, so a model sees the same code for the same mistake.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pdfeditor.core.jobs import CancelToken
from pdfeditor.mcp import cursor, read_tools
from pdfeditor.mcp.catalogue import TOOLS
from pdfeditor.mcp.core import NO_PROGRESS, CallContext, ClientInfo, McpCore
from pdfeditor.mcp.errors import INVALID_PARAMS, ProtocolFault, ToolError, map_exception

INTERNAL_ERROR = -32603  # JSON-RPC: a failure in the server, not in the request
PAGE_DPI = 96  # the render_page default: the same caps, at the default resolution (design 2.12)
LIST_LIMIT = 100  # pages per resources/list result (design 2.12)
MIME_PNG = "image/png"
MIME_TEXT = "text/plain"
_TOOL = "resources/list"  # the name a list cursor is signed for (cursor.py)

_HANDLE = r"doc_[A-Za-z0-9_-]+"
# A page index is capped at 8 digits: far above any real page count, and far below the int()
# digit limit, so a long number is refused as invalid params instead of failing in int().
_PAGE = r"(0|[1-9][0-9]{0,7})"
_IMAGE = re.compile(rf"elanero://doc/({_HANDLE})/page/{_PAGE}\.png")
_TEXT = re.compile(rf"elanero://doc/({_HANDLE})/page/{_PAGE}/text")


@dataclass(frozen=True, slots=True)
class ResourceItem:
    uri: str
    name: str


@dataclass(frozen=True, slots=True)
class ResourcePage:
    items: list[ResourceItem]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ResourceContent:
    uri: str
    mime_type: str
    data: bytes | str  # PNG bytes, or the text


@dataclass(frozen=True, slots=True)
class ResourceTemplateInfo:
    uri_template: str
    name: str
    mime_type: str


TEMPLATES: tuple[ResourceTemplateInfo, ...] = (
    ResourceTemplateInfo("elanero://doc/{doc}/page/{index}.png", "Page image", MIME_PNG),
    ResourceTemplateInfo("elanero://doc/{doc}/page/{index}/text", "Page text", MIME_TEXT),
)


def _guard[T](work: Callable[[], T]) -> T:
    """Turn a failure into the protocol error of design 2.12; a ToolError keeps code and reason."""
    try:
        return work()
    except ToolError as error:
        raise ProtocolFault(INVALID_PARAMS, error.message, error.structured()) from None
    except Exception as exc:
        mapped = map_exception(exc)  # logs unexpected failures without their text
        raise ProtocolFault(INTERNAL_ERROR, mapped.message, mapped.structured()) from exc


def _context(core: McpCore, tool: str, arguments: dict[str, Any]) -> CallContext:
    definition = next(entry for entry in TOOLS if entry.name == tool)
    return CallContext(definition, arguments, ClientInfo(), NO_PROGRESS, CancelToken(), core)


def list_resources(core: McpCore, cursor_token: str | None) -> ResourcePage:
    """One page of page-image resources across the open documents, by handle then index (D25)."""

    def work() -> ResourcePage:
        core.handles.sweep()
        entries = sorted(core.handles.entries(), key=lambda entry: entry.handle)
        total = sum(entry.session.page_count for entry in entries)
        start = 0
        if cursor_token is not None:
            start = cursor.decode(cursor_token, _TOOL, "", 0).get("i", 0)
            if start > total:
                raise ToolError("INVALID_ARGS", "cursor")
        chosen: list[ResourceItem] = []
        skip = start
        for entry in entries:
            count = entry.session.page_count
            if skip >= count:  # this document's pages all come before the cursor
                skip -= count
                continue
            for index in range(skip, min(count, skip + LIST_LIMIT - len(chosen))):
                uri = f"elanero://doc/{entry.handle}/page/{index}.png"
                chosen.append(ResourceItem(uri, f"{entry.source.name}, page {index + 1}"))
            skip = 0
            if len(chosen) == LIST_LIMIT:
                break
        end = start + len(chosen)
        token = cursor.encode(_TOOL, "", 0, i=end) if end < total else None
        return ResourcePage(chosen, token)

    return _guard(work)


def read_resource(core: McpCore, uri: str) -> ResourceContent:
    """The PNG or the text a URI names. Nothing here changes the document (no undo step)."""

    def work() -> ResourceContent:
        core.handles.sweep()
        image = _IMAGE.fullmatch(uri)
        if image is not None:
            index = int(image.group(2))
            outcome = read_tools.render_page(
                _context(
                    core, "render_page", {"doc": image.group(1), "page": index, "dpi": PAGE_DPI}
                )
            )
            if outcome.image is None:
                raise RuntimeError("render_page returned no image")
            return ResourceContent(uri, MIME_PNG, outcome.image[0])
        text = _TEXT.fullmatch(uri)
        if text is None:
            raise ToolError("INVALID_ARGS", "uri")
        pages = [int(text.group(2))]
        outcome = read_tools.get_text(
            _context(core, "get_text", {"doc": text.group(1), "pages": pages})
        )
        return ResourceContent(uri, MIME_TEXT, outcome.text)

    if _IMAGE.fullmatch(uri) is None and _TEXT.fullmatch(uri) is None:
        raise ProtocolFault(INVALID_PARAMS, "Unknown resource URI.")
    return _guard(work)
