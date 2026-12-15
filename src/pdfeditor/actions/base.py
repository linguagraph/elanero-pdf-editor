"""Shared pieces of the actions layer: results, errors and the undo helpers.

Actions return data and raise typed errors; each front end words its own messages. The errors
carry a stable ``code`` that the web maps to a message (W1.3 §2).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from pdfeditor.core.commands import Command, MacroCommand, SnapshotCommand
from pdfeditor.core.session import DocumentSession
from pdfeditor.engine.base import Document

T = TypeVar("T")
R = TypeVar("R")

# The longest document string (a title, a name, a comment's text) that a tool result carries. A
# longer one is cut to this many characters and flagged; a name sent back in that cut form still
# finds the full value (``resolve_cut``). The MCP server imports it from here (design m1.md 2.9).
FIELD_LIMIT = 1024


@dataclass(frozen=True, slots=True)
class ActionResult[T]:
    label: str  # the undo label, as the desktop has always shown it
    value: T  # the action's own result (new indices, a count, ...) or None
    executed: bool = True  # False when there was nothing to do


@dataclass(frozen=True, slots=True)
class ActionSpec:
    name: str
    args: type
    fn: Callable[[DocumentSession, Any], ActionResult[Any]]
    requires: tuple[str, ...] = ()
    long: bool = False


class ActionError(Exception):
    code = "ACTION_ERROR"

    def __init__(self, message: str = "", *, reason: str | None = None) -> None:
        super().__init__(message)
        # A stable code for the reason, when the web needs to word it (W7.5); the message stays
        # English and is what the desktop shows.
        self.reason = reason


class Refused(ActionError):
    code = "REFUSED"


class Busy(ActionError):
    code = "BUSY"


class NotSupported(ActionError):
    code = "NOT_SUPPORTED"


class StaleObject(ActionError):
    code = "STALE_OBJECT"


class InvalidArgs(ActionError):
    """The arguments name something that does not exist, or are out of range (W5.2)."""

    code = "INVALID_ARGS"


def ensure_idle(session: DocumentSession) -> None:
    """Raise :class:`Busy` while a background task makes the document read-only.

    ``DocumentSession.execute`` would refuse silently; an action must not report success then.
    ``refuse_while_busy`` still emits the BLOCKED event, so the desktop views show the notice.
    """
    if session.refuse_while_busy():
        raise Busy(session.busy)


def execute_command(session: DocumentSession, command: Command) -> None:
    """Execute ``command``; raise :class:`Busy` if it didn't land.

    ``DocumentSession.execute`` drops the command silently when a task started after the
    :func:`ensure_idle` check, and reports that by its return value.
    """
    if not session.execute(command):
        raise Busy(session.busy)


def execute_all(session: DocumentSession, commands: Sequence[Command], label: str) -> bool:
    """Run ``commands`` as one undo step: the command itself, a MacroCommand, or nothing."""
    if not commands:
        return False
    command = commands[0] if len(commands) == 1 else MacroCommand(label, list(commands))
    execute_command(session, command)
    return True


def snapshot[R](session: DocumentSession, label: str, op: Callable[[Document], R]) -> R:
    """Run ``op`` as one disk-backed snapshot step and return what it returned."""
    # Checked here as well as in each action: a refused execute would leave ``results`` empty.
    ensure_idle(session)
    results: list[R] = []

    def wrapped(doc: Document) -> None:
        results.append(op(doc))

    session.execute(SnapshotCommand(label, wrapped, session.snapshots))
    if not results:  # a task started between the check and the execute: nothing ran
        raise Busy(session.busy)
    return results[-1]


def resolve_cut(given: str, names: Iterable[str]) -> str:
    """The full value of ``given`` when it is the cut form of one of ``names``, else ``given``.

    A result cuts a document string to ``FIELD_LIMIT`` characters and flags it, so a host that
    reads a name and sends it back sends the cut form. A value of exactly that length is taken
    as the full value when a name equals it, or when exactly one longer name starts with it. Two
    or more such names are ``InvalidArgs``: the caller cannot say which one it meant.
    """
    if len(given) != FIELD_LIMIT:
        return given
    matches: set[str] = set()
    for name in names:
        if name == given:
            return given
        if len(name) > FIELD_LIMIT and name.startswith(given):
            matches.add(name)
    if len(matches) > 1:
        raise InvalidArgs("ambiguous name", reason="ambiguous_name")
    return matches.pop() if matches else given


def current_name(doc: Document, page: int, name: str) -> str:
    """The name a comment known by ``name`` has now on ``page``.

    A full save gives every unnamed comment a real /NM (issue #168), so a ref made before the
    save still names the comment through the engine's rename map. A name sent back in the cut
    form that a list result carries is resolved against the page's names first. Call with the
    session lock held; a page index that is out of range is left for the caller's own check.
    """
    if not name or not 0 <= page < doc.page_count:
        return name
    engine_page = doc.page(page)
    if len(name) == FIELD_LIMIT:  # only a cut-length name can be a cut form
        name = resolve_cut(name, [a.name for a in engine_page.annotations()])
    return engine_page.current_annotation_name(name)


def plural(n: int, word: str = "Page") -> str:
    """The count and noun for an undo label: "3 Pages", or "Page" alone for one."""
    return f"{n} {word}s" if n != 1 else f"{word}"
