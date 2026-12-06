"""Signed paging cursors (design m1.md 2.9, D23).

A cursor says where the next page of a result starts. Clients echo it back, so it is signed with a
per-process random key: a forged or edited cursor is ``INVALID_ARGS``, and a cursor from before the
document changed is ``STALE_CURSOR``. The key lives only in memory, so cursors do not outlive the
server process.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
from collections.abc import Mapping
from typing import Any

from pdfeditor.mcp.errors import ToolError

_KEY = secrets.token_bytes(32)  # per process (D23)
_SEP = b"."  # the MAC is hex, so it holds no dot and the last dot splits the cursor


def encode(tool: str, handle: str, version: int, *, scope: str = "", **position: int) -> str:
    """A cursor for ``tool`` on ``handle`` at undo version ``version``, at ``position``. ``scope``
    digests the other arguments of the call (design 908 2.3), so a replay with others is refused."""
    body = json.dumps(
        {"t": tool, "h": handle, "v": version, "s": scope, "p": position},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    mac = hmac.new(_KEY, body, hashlib.sha256).hexdigest().encode()
    return base64.urlsafe_b64encode(body + _SEP + mac).decode().rstrip("=")


def decode(token: str, tool: str, handle: str, version: int, *, scope: str = "") -> dict[str, int]:
    """The position a cursor holds. Raises ``INVALID_ARGS`` (reason ``cursor``) when it is forged,
    malformed, or for another tool, handle or set of arguments, and ``STALE_CURSOR`` when the
    document changed."""
    body, _, mac = _unwrap(token).rpartition(_SEP)
    expected = hmac.new(_KEY, body, hashlib.sha256).hexdigest().encode()
    if not body or not hmac.compare_digest(mac, expected):
        raise ToolError("INVALID_ARGS", "cursor")
    name, doc, stamp, bound, position = _fields(body)
    if name != tool or doc != handle or bound != scope:
        raise ToolError("INVALID_ARGS", "cursor")
    if stamp != version:
        raise ToolError("STALE_CURSOR")
    return position


def _unwrap(token: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except (binascii.Error, ValueError):
        raise ToolError("INVALID_ARGS", "cursor") from None


def _fields(body: bytes) -> tuple[object, object, object, object, dict[str, int]]:
    """The signed fields. The signature already holds, so a bad shape means a client built the
    cursor itself; it is ``INVALID_ARGS`` like any other malformed cursor."""
    try:
        payload: Any = json.loads(body)
        position = payload["p"]
        valid = type(payload["v"]) is int and all(
            type(v) is int and v >= 0 for v in position.values()
        )
        if not valid or not isinstance(payload["t"], str) or not isinstance(payload["h"], str):
            raise ValueError
        if not isinstance(payload["s"], str):
            raise ValueError
        return payload["t"], payload["h"], payload["v"], payload["s"], dict(position)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ToolError("INVALID_ARGS", "cursor") from None


def sign(payload: Mapping[str, object]) -> str:
    """An opaque token that carries ``payload`` and its MAC, for a confirmation state (D23)."""
    body = json.dumps(dict(payload), sort_keys=True, separators=(",", ":")).encode()
    mac = hmac.new(_KEY, body, hashlib.sha256).hexdigest().encode()
    return base64.urlsafe_b64encode(body + _SEP + mac).decode().rstrip("=")


def verify(token: str) -> dict[str, Any] | None:
    """The payload :func:`sign` made, or None when the token is forged, edited or malformed."""
    try:
        body, _, mac = _unwrap(token).rpartition(_SEP)
    except ToolError:
        return None
    expected = hmac.new(_KEY, body, hashlib.sha256).hexdigest().encode()
    if not body or not hmac.compare_digest(mac, expected):
        return None
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None
