"""Application bootstrap: logging, crash handling, QApplication startup."""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING

from pdfeditor import __version__
from pdfeditor.core.crash_report import write_crash_report
from pdfeditor.core.paths import APP_NAME, data_dir, visible_path

if TYPE_CHECKING:
    from collections.abc import Mapping
    from concurrent.futures import Future
    from typing import Any

    from pdfeditor.core.session import DocumentSession
    from pdfeditor.mcp import ServerConfig
    from pdfeditor.mcp.core import ClientInfo, ToolOutcome
    from pdfeditor.ui.live_share import LiveFactory, LiveHooks, LiveLink

log = logging.getLogger(APP_NAME)


def setup_logging(level: int = logging.INFO, log_dir: Path | None = None) -> Path:
    """Log to stderr and a rotating file; returns the log file path."""
    log_dir = log_dir or data_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"{APP_NAME}.log"
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    root.addHandler(file_handler)
    root.addHandler(stream_handler)
    return log_file


def _excepthook(
    exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None
) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    log.critical("Unhandled exception", exc_info=(exc_type, exc, tb))
    report = write_crash_report(exc_type, exc, tb)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        if QApplication.instance() is not None:
            QMessageBox.critical(
                None,
                "Unexpected error",
                f"{exc_type.__name__}: {exc}\n\nA crash report was saved to:\n"
                f"{visible_path(report)}",
            )
    except Exception:  # never let the hook itself raise
        log.exception("Failed to show crash dialog")


def install_excepthook() -> None:
    sys.excepthook = _excepthook


def _option_value(argv: list[str], name: str) -> str | None:
    """Value of ``--name=value`` or ``--name value``."""
    for i, arg in enumerate(argv):
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1]
        if arg == name and i + 1 < len(argv):
            return argv[i + 1]
    return None


def _live_config() -> ServerConfig:
    """The folders Preferences shares, as the --mcp process reads them (D68): the same rules."""
    from pdfeditor.mcp import ServerConfig
    from pdfeditor.mcp.stdio import _preference_folders

    allowed, overwrite, _switched_on = _preference_folders()
    return ServerConfig(
        allowed_dirs=tuple(dict.fromkeys([*allowed, *overwrite])), overwrite_dirs=tuple(overwrite)
    )


def live_factory(pipe_name: str | None = None) -> LiveFactory | None:
    """How the window shares a document (design m4.md 4.2, D72): a LiveHost and its LiveServe on
    this user's pipe, or None when the MCP code is not in this build (the mcp extra). ``pipe_name``
    is for tests; the app uses the pipe of this user and session. The imports stay inside the
    function: the window's import graph and the --mcp path must not pay for them."""
    try:
        from pdfeditor.mcp.live.host import LiveHost
        from pdfeditor.mcp.live.pipe import local_pipe_name
        from pdfeditor.mcp.live.serve import LiveServe
    except ImportError:
        log.info("Live document sharing is off: the MCP code is not installed")
        return None

    class _WindowHost(LiveHost):
        """The host, with the window told when a relayed call starts and ends (the chip)."""

        def __init__(
            self, session: DocumentSession, config: ServerConfig, hooks: LiveHooks
        ) -> None:
            super().__init__(session, config, confirm=hooks)  # the window answers (M4.4b)
            self._hooks = hooks

        def call(
            self,
            name: str,
            arguments: Mapping[str, Any] | None,
            client: ClientInfo | None = None,
            call_id: Any = None,
        ) -> Future[ToolOutcome]:
            self._hooks.call_started()
            future = super().call(name, arguments, client, call_id)
            future.add_done_callback(lambda _done: self._hooks.call_finished())
            return future

    def make(session: DocumentSession, hooks: LiveHooks) -> LiveLink:
        host = _WindowHost(session, _live_config(), hooks)
        return LiveServe(
            host, session, pipe_name=pipe_name or local_pipe_name(), on_end=hooks.ended
        )

    return make


def run(argv: list[str]) -> int:
    # Before logging, the excepthook and any Qt import: stdout must carry only protocol frames.
    if "--mcp-config" in argv:  # the host config snippet (design m3.md 5.1)
        from pdfeditor.mcp_config import main as mcp_config_main

        return mcp_config_main(argv[1:])
    if "--mcp" in argv:  # the stdio MCP server (design m3.md 2.2)
        from pdfeditor.mcp.stdio import main as mcp_main

        return mcp_main(argv[1:])
    if "--self-test" in argv:
        from pdfeditor.selftest import run_self_test

        setup_logging(logging.WARNING)
        report = _option_value(argv, "--self-test-report")
        return run_self_test(Path(report) if report else None)

    setup_logging()
    install_excepthook()
    from pdfeditor.core.engine_lock import install_manual_gc

    install_manual_gc()
    log.info("Starting %s %s", APP_NAME, __version__)

    from PySide6.QtWidgets import QApplication

    from pdfeditor.ui.single_instance import (
        NEW_INSTANCE_FLAG,
        InstanceServer,
        InstanceSlot,
        send_to_running_instance,
    )

    files = [str(Path(a).resolve()) for a in argv[1:] if not a.startswith("--")]

    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    app.setApplicationVersion(__version__)
    from pdfeditor.ui.branding import app_icon, startup_splash

    app.setWindowIcon(app_icon())
    from pdfeditor.ui.i18n import install_translators
    from pdfeditor.ui.settings import AppSettings

    settings = AppSettings()
    translators = install_translators(app, settings.language)  # noqa: F841 - keep alive

    # Every launch gets its own window, unless the user prefers files to go to the running
    # one (File > New Window always starts a separate copy).
    forward = settings.single_window and NEW_INSTANCE_FLAG not in argv
    if forward and send_to_running_instance(files):
        log.info("handed %d file(s) to the running instance", len(files))
        return 0
    slot = InstanceSlot()

    # The splash covers the real startup work (loading the engine, importing the UI, building
    # the main window), its bar advancing after each stage, and no longer: the window takes
    # over as soon as it's ready.
    splash = startup_splash(settings.theme, settings.show_splash)
    try:
        import pdfeditor.core.session  # noqa: F401 - preloaded, so the bar tracks it
        from pdfeditor.engine.registry import get_engine

        get_engine()  # imports the backend (PyMuPDF), the slowest single step
        splash.set_progress(0.2)
        from pdfeditor.ui.main_window import MainWindow

        splash.set_progress(0.6)
        window = MainWindow(live_factory=live_factory())
        window.cascade(slot.index)
        window.instance_slot = slot  # counts the other open windows (Store update prompt)
        server = InstanceServer(parent=window)
        # Files handed over while the splash is still up wait for the window: opening them
        # now would put password prompts and errors behind the splash.
        held: list[str] = []

        def hold(paths: list[str]) -> None:
            held.extend(paths)

        server.files_received.connect(hold)
        if forward:
            server.listen()
        splash.set_progress(1.0)
        window.show()
    except BaseException:
        splash.close()  # never leave the splash up over the crash dialog
        raise
    splash.finish(window)
    server.files_received.disconnect(hold)
    server.files_received.connect(window.open_forwarded)
    window.offer_recovery()
    for path in files:
        window.open_path(Path(path))
    if held:
        window.open_forwarded(held)
    code = app.exec()
    slot.release()
    return code
