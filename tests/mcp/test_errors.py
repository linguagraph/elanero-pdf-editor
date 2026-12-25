"""The exception-to-code mapping and the code table (design m1.md 2.3)."""

from __future__ import annotations

import pytest

from pdfeditor.actions.base import (
    ActionError,
    Busy,
    InvalidArgs,
    NotSupported,
    Refused,
    StaleObject,
)
from pdfeditor.core.jobs import Cancelled
from pdfeditor.engine.base import (
    OpenError,
    OutlineSetTooDeep,
    PasswordRequired,
    SaveError,
    TextTooLarge,
    UnsupportedFeature,
)
from pdfeditor.mcp.errors import ALL_CODES, RESERVED, ToolError, map_exception

pytestmark = pytest.mark.desktop_only

# The codes M1.1 can produce: map_exception's table, the protocol path and the INTERNAL fallback.
PRODUCED_IN_M1_1 = frozenset(
    {
        "ACTION_ERROR",
        "REFUSED",
        "BUSY",
        "NOT_SUPPORTED",
        "STALE_OBJECT",
        "INVALID_ARGS",
        "ENCRYPTED_NOT_SUPPORTED",
        "OPEN_FAILED",
        "SAVE_FAILED",
        "CANCELLED",
        "OUT_OF_MEMORY",
        "NEEDS_CONFIRMATION",  # M4.4a: the host asks in the window (section 5)
        "INTERNAL",
        # M1.2: the lifecycle and file policy raise these.
        "UNKNOWN_HANDLE",
        "PATH_NOT_ALLOWED",
        "TARGET_EXISTS",
        "FILE_TOO_LARGE",
        "TOO_MANY_PAGES",
        "TOO_MANY_DOCUMENTS",
        "UNSAVED_CHANGES",
    }
)


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (ActionError("x"), "ACTION_ERROR"),
        (Refused("x"), "REFUSED"),
        (Busy("x"), "BUSY"),
        (NotSupported("x"), "NOT_SUPPORTED"),
        (StaleObject("x"), "STALE_OBJECT"),
        (InvalidArgs("x"), "INVALID_ARGS"),
        (UnsupportedFeature("x"), "NOT_SUPPORTED"),
        (PasswordRequired("x"), "ENCRYPTED_NOT_SUPPORTED"),
        (OpenError("x"), "OPEN_FAILED"),
        (SaveError("x"), "SAVE_FAILED"),
        (ValueError("bad query"), "INVALID_ARGS"),
        (OutlineSetTooDeep("x"), "INVALID_ARGS"),
        (Cancelled(), "CANCELLED"),
        (MemoryError(), "OUT_OF_MEMORY"),
        (RuntimeError("C:/private/file.pdf"), "INTERNAL"),
    ],
)
def test_each_exception_maps_to_its_code(exc: BaseException, code: str) -> None:
    error = map_exception(exc)

    assert error.code == code
    assert error.message  # a fixed message, never the exception's own text
    assert "private" not in error.message


def test_a_page_over_the_text_limit_is_file_too_large_and_not_retryable() -> None:
    error = map_exception(TextTooLarge(3, 300_000, 250_000))

    assert error.code == "FILE_TOO_LARGE"
    assert error.reason == "page_text_too_large"
    assert error.retryable is False
    assert "300000" not in error.message  # the count stays out of the client message


def test_a_too_deep_outline_to_write_is_invalid_args_with_a_fixed_reason() -> None:
    error = map_exception(OutlineSetTooDeep("the file's bookmarks are at C:/private"))

    assert error.code == "INVALID_ARGS"
    assert error.reason == "outline_too_deep"
    assert error.retryable is False


def test_action_error_keeps_its_reason_and_retry_flag() -> None:
    error = map_exception(Busy("running", reason="task"))

    assert error.reason == "task"
    assert error.retryable is True
    assert map_exception(InvalidArgs("x")).retryable is False


def test_tool_error_rejects_an_unknown_code() -> None:
    with pytest.raises(ValueError):
        ToolError("NOT_A_CODE")


def test_structured_shape_is_code_reason_retryable() -> None:
    assert ToolError("STALE_OBJECT", "page").structured() == {
        "code": "STALE_OBJECT",
        "reason": "page",
        "retryable": True,
    }


def test_every_code_is_produced_in_m1_1_or_reserved_for_later() -> None:
    assert RESERVED.isdisjoint(PRODUCED_IN_M1_1)
    assert ALL_CODES == RESERVED | PRODUCED_IN_M1_1
