"""Action arguments: JSON to an action's arg dataclass (design m1.md 2.3 step 5, 2.6).

The schema (``tools.json``) has already rejected unknown and fixed keys when this runs. Here each
path argument is read through the file policy and its bytes take the place of the ``bytes`` field,
fixed fields are set by the server, and the dataclass decodes what is left. A ``bytes`` field is
never set from the client: its ``<name>_path`` argument is the only way in.
"""

from __future__ import annotations

import dataclasses
import re
import types
import typing
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pdfeditor.actions import REGISTRY
from pdfeditor.mcp.catalogue import ToolDef
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.paths import FilePolicy
from pdfeditor.model import typeshape
from pdfeditor.services.image_input import (
    ImageProbe,
    ImageTooManyPixels,
    probe_image,
    probe_image_file,
)

# Files read through a ``*_path`` argument are at most 64 MiB (design 2.5).
MAX_PATH_BYTES = 64 << 20

# An image read from a path is refused above this many pixels, judged from its header (#1005). It
# is the MCP's export cap, so any page image the server writes can be added back; about 160 MB
# decoded. The check is here, not in the desktop platform flags, which would also refuse images
# that a user adds by hand (design m1 security-fixes, D5).
MAX_PATH_IMAGE_PIXELS = 40_000_000

# The image path fields (action name, bytes field) that get the pixel check.
IMAGE_PATH_FIELDS = frozenset(
    {
        ("annotations.create", "image"),
        ("marks.watermark", "spec.image"),
        ("pages.insert_image", "data"),
        ("pages.insert_file", "data"),
    }
)


@dataclass(frozen=True, slots=True)
class _Blob:
    """Stands for the bytes of a file already read. No schema lets a client send one."""

    index: int


def decode_action_args(tool: ToolDef, arguments: Mapping[str, Any], policy: FilePolicy) -> object:
    """The arg dataclass of ``tool``'s action for the JSON ``arguments``. The ``doc`` handle is
    not an argument of the action: the caller resolves it first."""
    assert tool.action is not None, "decode_action_args takes an action tool"
    args_type = REGISTRY[tool.action].args
    data: dict[str, Any] = {key: value for key, value in arguments.items() if key != "doc"}
    blobs: list[bytes] = []
    file_name = ""
    for field, argument in tool.path_fields.items():
        parent_key = field.rpartition(".")[0]
        container = _container(data, parent_key)
        arg_leaf = argument.rpartition(".")[2]
        if container is None or arg_leaf not in container:
            continue  # absent: the field keeps its default (None for a watermark)
        path, blob = policy.read_file(container.pop(arg_leaf), max_bytes=MAX_PATH_BYTES)
        leaf = field.rpartition(".")[2]
        hints = _field_hints(args_type, parent_key)
        if hints.get(leaf) is str:  # an XFDF file is text, not a bytes field (ImportXfdf.text)
            container[leaf] = _text(blob, arg_leaf)
        else:
            if (tool.action, field) in IMAGE_PATH_FIELDS:
                check_image_pixels(blob)
            blobs.append(blob)
            container[leaf] = _Blob(len(blobs) - 1)
        if arg_leaf in hints:
            # A path that names a field of its own dataclass (Watermark.image_path, D38) keeps
            # the file's base name only: a full local path would be saved into the document.
            container[arg_leaf] = path.name
        file_name = path.name
    for key, value in tool.fixed_fields.items():
        # A fixed ``name`` is the file's own name (pages_insert_file, design 2.6). Fixed values
        # overwrite what the client sent, so a password can never be set (D21).
        data[key] = file_name if key == "name" and file_name else value
    try:
        return typeshape.decode(
            args_type,
            data,
            path="",
            on_bytes=lambda value, path: _take(blobs, value, path),
        )
    except typeshape.DecodeError as error:
        raise ToolError("INVALID_ARGS", _pointer(error.path)) from None


def check_image_pixels(data: bytes) -> None:
    """Refuse an image whose header declares more than MAX_PATH_IMAGE_PIXELS pixels (#1005).

    Only the header is read, so a small file that declares a huge picture is refused before the
    engine decodes it. An unreadable header is left to the action, which refuses it itself.
    Pillow's own bomb check also counts as too many pixels.
    """
    _refuse_too_many_pixels(lambda: probe_image(data))


def check_image_file_pixels(path: Path) -> None:
    """:func:`check_image_pixels` for an image file a merge reads by path; the header only."""
    _refuse_too_many_pixels(lambda: probe_image_file(path))


def _refuse_too_many_pixels(probe: Callable[[], ImageProbe | None]) -> None:
    try:
        found = probe()
    except ImageTooManyPixels:
        raise ToolError("FILE_TOO_LARGE", "image_pixels") from None
    if found is not None and found.width * found.height > MAX_PATH_IMAGE_PIXELS:
        raise ToolError("FILE_TOO_LARGE", "image_pixels")


def _take(blobs: list[bytes], value: object, path: str) -> bytes:
    if isinstance(value, _Blob):
        return blobs[value.index]
    raise typeshape.DecodeError(path, "expected a binary value")


def _container(data: dict[str, Any], dotted: str) -> dict[str, Any] | None:
    """The object that a dotted key such as ``spec`` names inside ``data``, or None."""
    node: Any = data
    for part in dotted.split(".") if dotted else []:
        node = node.get(part) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else None


def _field_hints(root: type, dotted: str) -> dict[str, Any]:
    """The type hints of the dataclass that a dotted key reaches from the arg dataclass."""
    tp: Any = root
    for part in dotted.split(".") if dotted else []:
        hint = typing.get_type_hints(tp)[part]
        if typing.get_origin(hint) in (typing.Union, types.UnionType):
            hint = next(arg for arg in typing.get_args(hint) if arg is not type(None))
        tp = hint
    return typing.get_type_hints(tp) if dataclasses.is_dataclass(tp) else {}


def _text(blob: bytes, argument: str) -> str:
    try:
        return blob.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError("INVALID_ARGS", f"/{argument}") from None


def _pointer(path: str) -> str:
    """The JSON pointer for a decode path such as ``.pages[3]``: ``/pages/3``. Field names come
    from the schema, never from the client's values."""
    return re.sub(r"\[(\d+)\]", r"/\1", path).replace(".", "/")
