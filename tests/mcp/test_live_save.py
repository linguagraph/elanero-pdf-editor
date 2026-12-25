"""Live save and file replacement (design m4.md section 5, D81, D100; M4.4c). Headless: a fake
``LiveConfirm`` stands for the window, and no pipe or Qt is used.

A live ``save`` and a ``save_as`` over an existing file are asked in the window, once. The first
run is a probe that stops at the replace gate before anything is written; only a Yes runs the
write, and only once (the gate's nonce is spent by it)."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.core.commands.base import Command
from pdfeditor.core.jobs import CancelToken
from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.core import NO_PROGRESS, Answer, ClientInfo, ToolOutcome
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.live.host import LiveHost
from pdfeditor.mcp.tools import action_tools
from tests.hostcheck import record

pytestmark = pytest.mark.desktop_only

TABLE = (*catalogue_module.TOOLS, *action_tools())


class _Window:
    """The window's dialog. ``auto`` answers at once; None leaves the question open for the test
    to answer through ``answers``."""

    def __init__(self, auto: bool | None) -> None:
        self.auto = auto
        self.asks: list[str] = []
        self.answers: list[Callable[[bool], None]] = []

    def ask(self, tool: str, arguments: Any, answer: Callable[[bool], None]) -> Callable[[], None]:
        self.asks.append(tool)
        self.answers.append(answer)
        if self.auto is not None:
            answer(self.auto)
        return lambda: None


class _Mark(Command):
    """A command that changes nothing: it stands for an edit the leak check looks at."""

    label = "Mark"

    def do(self, doc: Any) -> None:
        pass

    def undo(self, doc: Any) -> None:
        pass


@dataclass
class _Live:
    host: LiveHost
    session: DocumentSession
    folder: Path
    path: Path
    window: _Window | None


@pytest.fixture
def make(tmp_path: Path, fixture_pdf: Callable[[str], Path]) -> Iterator[Callable[..., _Live]]:
    """A host over a copy of a fixture, in an allowed folder that is NOT an overwrite folder."""
    opened: list[_Live] = []

    def build(
        name: str = "text_multipage", window: _Window | None = None, overwrite: bool = False
    ) -> _Live:
        folder = tmp_path / "allowed"
        folder.mkdir(exist_ok=True)
        path = folder / f"{name}.pdf"
        shutil.copyfile(fixture_pdf(name), path)
        session = DocumentSession.open(path)
        config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,) if overwrite else ())
        host = LiveHost(
            session,
            config,
            tools=TABLE,
            confirm=window,
            hold=0.05,
        )
        live = _Live(host, session, folder, path, window)
        opened.append(live)
        return live

    yield build
    for live in opened:
        live.host.close()
        live.session.close()


def _call(host: LiveHost, name: str, arguments: dict[str, Any]) -> ToolOutcome:
    return host.call(name, arguments).result(timeout=60)


def _refused(host: LiveHost, name: str, arguments: dict[str, Any]) -> ToolError:
    with pytest.raises(ToolError) as refused:
        _call(host, name, arguments)
    return refused.value


def _on_worker(host: LiveHost, work: Callable[[], Any]) -> Any:
    """Run ``work`` on the engine worker, where every engine call of the host runs."""
    return host._core.submit_work(work).result(timeout=60)


def _rotate(host: LiveHost) -> None:
    _call(host, "pages_rotate", {"doc": host.handle, "pages": [0], "delta": 90})


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_without_a_live_confirm_save_is_not_supported(make: Callable[..., _Live]) -> None:
    live = make(window=None)
    _rotate(live.host)
    before = _digest(live.path)

    error = _refused(live.host, "save", {"doc": live.host.handle})

    assert (error.code, error.reason) == ("NOT_SUPPORTED", "needs_confirmation")
    assert _digest(live.path) == before


def test_the_question_writes_nothing_until_yes(make: Callable[..., _Live]) -> None:
    window = _Window(auto=None)
    live = make(window=window)
    host = live.host
    _rotate(host)
    before, mtime = live.path.read_bytes(), live.path.stat().st_mtime_ns

    error = _refused(host, "save", {"doc": host.handle})

    assert error.code == "NEEDS_CONFIRMATION"
    assert window.asks == ["save"]
    assert live.path.read_bytes() == before  # the probe stopped at the gate, before any write
    assert live.path.stat().st_mtime_ns == mtime

    window.answers[0](True)  # the user clicks Save in the window
    outcome = _call(host, "save", {"doc": host.handle})

    assert outcome.structured["file_name"] == live.path.name
    assert live.path.read_bytes() != before


def test_yes_saves_over_the_source_outside_any_overwrite_folder(
    make: Callable[..., _Live],
) -> None:
    window = _Window(auto=True)
    live = make(window=window)
    _rotate(live.host)

    outcome = _call(live.host, "save", {"doc": live.host.handle})

    assert outcome.structured["file_name"] == live.path.name
    assert window.asks == ["save"]
    saved = live.path.read_bytes()
    # The file round-trips: pikepdf reads the rotation, and pypdfium2 opens and renders it.
    record("rotation_pikepdf", saved, page=0, degrees=90)
    record("opens_pdfium", saved)
    record("render_pdfium", saved, page=0, scale=0.5)


def test_no_declines_and_the_file_is_unchanged(make: Callable[..., _Live]) -> None:
    window = _Window(auto=False)
    live = make(window=window)
    _rotate(live.host)
    before = _digest(live.path)

    error = _refused(live.host, "save", {"doc": live.host.handle})

    assert (error.code, error.reason) == ("DECLINED", "declined")
    assert window.asks == ["save"]
    assert _digest(live.path) == before


def test_an_edit_between_the_question_and_yes_is_stale(make: Callable[..., _Live]) -> None:
    window = _Window(auto=None)
    live = make(window=window)
    _rotate(live.host)
    assert _refused(live.host, "save", {"doc": live.host.handle}).code == "NEEDS_CONFIRMATION"
    before = _digest(live.path)
    _rotate(live.host)  # the agent changes the document again after the question

    window.answers[0](True)
    error = _refused(live.host, "save", {"doc": live.host.handle})

    assert error.code == "STALE_CURSOR"
    assert _digest(live.path) == before


def test_a_second_yes_for_the_same_token_writes_nothing(make: Callable[..., _Live]) -> None:
    live = make(window=_Window(auto=None))
    host = live.host
    _rotate(host)
    version = live.session.undo_stack.version
    client = ClientInfo(elicitation_form=True)
    probed = _on_worker(host, lambda: host._probe("save", {"doc": host.handle}, client))
    token = probed.token  # the gate's token, as the ticket keeps it

    first = _on_worker(
        host,
        lambda: host._run("save", {"doc": host.handle}, client, version, Answer(token, True)),
    )
    assert first.structured["file_name"] == live.path.name
    live.path.write_bytes(b"changed outside")  # a later write the replay must not undo

    with pytest.raises(ToolError) as replayed:  # the same Yes again: the nonce is spent
        _on_worker(
            host,
            lambda: host._run("save", {"doc": host.handle}, client, version, Answer(token, True)),
        )

    assert replayed.value.code == "DECLINED"
    assert live.path.read_bytes() == b"changed outside"


def test_a_signed_document_saves_incrementally_and_keeps_its_signature(
    make: Callable[..., _Live],
) -> None:
    live = make("annotations_signed", window=_Window(auto=True))
    _rotate(live.host)
    original = live.path.read_bytes()

    outcome = _call(live.host, "save", {"doc": live.host.handle})

    assert outcome.structured == {
        "file_name": live.path.name,
        "incremental": True,
        "signatures_kept": True,
    }
    saved = live.path.read_bytes()
    assert saved.startswith(original)  # an incremental update appends to the signed bytes
    record("opens_pikepdf", saved)
    record("opens_pdfium", saved)


def test_a_leak_is_refused_before_anyone_is_asked(make: Callable[..., _Live]) -> None:
    window = _Window(auto=True)
    live = make(window=window)
    host = live.host
    _rotate(host)
    mark = _Mark()
    live.session.execute(mark)
    entry = host._core.handles.get(host._table_handle)
    entry.leak_command = mark  # the last redaction left text behind (M1.7)
    before = _digest(live.path)

    error = _refused(host, "save", {"doc": host.handle})

    assert error.code == "LEAK_UNRESOLVED"
    assert window.asks == []  # refused by the probe: nobody is asked
    assert _digest(live.path) == before


def test_a_signature_that_needs_a_full_save_is_refused_before_anyone_is_asked(
    make: Callable[..., _Live],
) -> None:
    window = _Window(auto=True)
    live = make("annotations_signed", window=window)
    live.session.require_full_save = True  # a rewrite would drop the signature
    _rotate(live.host)
    before = _digest(live.path)

    error = _refused(live.host, "save", {"doc": live.host.handle})

    assert (error.code, error.reason) == ("SAVE_FAILED", "signature")
    assert window.asks == []
    assert _digest(live.path) == before


def test_a_save_as_over_an_existing_file_asks_and_replaces_only_after_yes(
    make: Callable[..., _Live],
) -> None:
    window = _Window(auto=None)
    live = make(window=window, overwrite=True)  # save_as replaces only in an overwrite folder
    host = live.host
    existing = live.folder / "existing.pdf"
    existing.write_bytes(b"old")
    _rotate(host)

    error = _refused(host, "save_as", {"doc": host.handle, "path": str(existing)})

    assert error.code == "NEEDS_CONFIRMATION"
    assert window.asks == ["save_as"]
    assert existing.read_bytes() == b"old"  # nothing is replaced before the answer

    window.answers[0](True)
    outcome = _call(host, "save_as", {"doc": host.handle, "path": str(existing)})

    assert outcome.structured["file_name"] == existing.name
    assert existing.read_bytes() != b"old"
    record("opens_pikepdf", existing.read_bytes())

    copy = live.folder / "copy.pdf"  # a new file needs no question at all
    _call(host, "save_as", {"doc": host.handle, "path": str(copy)})
    assert window.asks == ["save_as"]
    assert copy.exists()


def test_the_folder_check_still_refuses_a_save_of_any_other_handle(
    make: Callable[..., _Live], fixture_pdf: Callable[[str], Path]
) -> None:
    """D81: the skip is for the live handle only. Another handle in an allowed folder that is not
    an overwrite folder is still refused before its file is touched."""
    live = make(window=_Window(auto=True))
    host = live.host
    other = live.folder / "other.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), other)

    def open_and_save() -> None:
        entry = host._core.handles.open(str(other))  # an ordinary handle, not the live one
        host._core.call_tool(
            "save",
            {"doc": entry.handle},
            ClientInfo(elicitation_form=True),
            NO_PROGRESS,
            CancelToken(),
            None,
        )

    before = _digest(other)
    with pytest.raises(ToolError) as refused:
        _on_worker(host, open_and_save)

    assert refused.value.code == "OVERWRITE_NOT_ALLOWED"
    assert _digest(other) == before
