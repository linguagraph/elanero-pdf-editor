"""The long service tools: OCR of an open document, an optimized copy, the assembly tools
(extract, split, merge) and the export tools (page images, text, HTML, Word) that write new files
(design m1.md 2.13, M1.8a to M1.8c).

Each runs as a :class:`~pdfeditor.mcp.jobs.JobRun`: progress is forwarded to the client, and a
cancel stops the work at its next step. A cancelled OCR leaves the document as it was (its result
is applied only at the end), and a cancelled optimize or assembly tool never reaches the write, so
no temp file is left behind and no output file is created.
"""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from collections.abc import Sequence
from pathlib import Path

from PIL import Image

from pdfeditor.core.commands import SnapshotCommand
from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.safe_output import replaced_atomically
from pdfeditor.core.session import DocumentSession
from pdfeditor.engine.base import Document
from pdfeditor.engine.registry import DEFAULT_ENGINE, get_engine
from pdfeditor.mcp.core import CallContext, ToolOutcome
from pdfeditor.mcp.decode import MAX_PATH_BYTES, check_image_file_pixels, check_image_pixels
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.handles import MAX_FILE_BYTES
from pdfeditor.mcp.jobs import JobRun
from pdfeditor.mcp.paths import FilePolicy
from pdfeditor.mcp.read_tools import UNTRUSTED
from pdfeditor.mcp.save import _guard_signed, _replace_gate
from pdfeditor.model.metadata import EncryptionMethod
from pdfeditor.services import assembly, ocr, optimize
from pdfeditor.services import export as exporting
from pdfeditor.services.assembly import SUPPORTED_SUFFIXES, MergeSource, SplitMode
from pdfeditor.services.export import images as page_images

OCR_LABEL = "Recognize Text"  # the same undo label the desktop uses
MAX_PARTS = 200  # split_document writes at most this many files in one call
# export_page_images refuses a page with more pixels before it renders (about 6300 x 6300 px). The
# read tools' render cap is lower and would refuse a letter page at 300 dpi.
MAX_EXPORT_PIXELS = 40_000_000
_JPEG_QUALITY = 90  # the desktop's page image export uses the same quality
PAGE_IMAGE_FORMATS = {"png": page_images.ImageFormat.PNG, "jpeg": page_images.ImageFormat.JPEG}
# Markdown is left out: its side folder of images would need its own file policy (design D19).
DOCUMENT_FORMATS = {
    "txt": exporting.TextFormat.TEXT,
    "html": exporting.TextFormat.HTML,
    "docx": exporting.TextFormat.WORD,
}


def ocr_document(ctx: CallContext) -> ToolOutcome:
    """Recognize text on pages that have none and add it as an undoable change (D18).

    Only languages whose data is already installed are used: nothing is downloaded. A signed
    document is refused, since the change would invalidate its signatures (as redaction does).
    """
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    session = entry.session
    _guard_signed(entry, rewrite=True)
    installed = ocr.installed_languages()
    languages = tuple(ctx.arguments["languages"])
    if not languages or any(code not in installed for code in languages):
        raise ToolError("INVALID_ARGS", "language_not_installed")
    with session.lock:
        count = session.document.info().page_count
    pages = (
        list(range(count)) if ctx.arguments.get("pages") is None else list(ctx.arguments["pages"])
    )
    if any(index >= count for index in pages):
        raise ToolError("INVALID_ARGS", "page_out_of_range")

    run = JobRun(ctx.token, ctx.sink, OCR_LABEL)
    job = run.job
    with run.task(session, OCR_LABEL):
        # The lock is taken per page inside recognize, so other engine work can run between them.
        result = ocr.recognize(
            session.document,
            pages,
            ocr.OcrOptions(languages=languages),
            job.token,
            job.progress,
            session.lock,
            status=job.status,
        )
    job.token.check()  # a cancel that arrived while the last page ran: leave the document alone
    if result.changed_pages and not session.execute(
        SnapshotCommand(OCR_LABEL, lambda doc: ocr.apply(doc, result), session.snapshots)
    ):
        raise ToolError("BUSY")
    recognized = len(result.layers)
    structured = {
        "label": OCR_LABEL,
        "executed": bool(result.changed_pages),
        "pages_recognized": recognized,
        "pages_skipped": len(set(result.skipped) - set(result.plans)),
        "pages_made_editable": len(set(result.plans) - set(result.layers)),
        "changed_pages": result.changed_pages,
    }
    return ToolOutcome(structured, text=f"Recognized text on {recognized} page(s).")


def optimize_to_file(ctx: CallContext) -> ToolOutcome:
    """Write an optimized copy of the document (the open document is not changed).

    The bytes are reopened and checked for the same page count before the atomic swap (M1.2's
    policy for the target; a replace is confirmed through the host, D1). A signed input comes out
    without its signatures, and the result says so.
    """
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    session = entry.session
    target = ctx.core.policy.resolve_write(ctx.arguments["out_path"], suffixes=(".pdf",))
    if target.exists:
        _replace_gate(ctx, entry, target.path)  # asks the user before any work (D1)
    preset = optimize.preset(ctx.arguments["preset"])
    run = JobRun(ctx.token, ctx.sink, "Optimize")
    job = run.job
    with session.lock:
        info = session.document.info()
        signed, pages = info.has_signatures, info.page_count
        result = optimize.reduce_size(
            session.document, preset.options, token=job.token, progress=job.progress
        )
        job.token.check()  # nothing is written once a cancel has arrived
        with replaced_atomically(target.path) as temp:
            temp.write_bytes(result.data)
            _verify_pages(temp, pages)
    structured = {
        "file_name": target.path.name,
        "preset": preset.key,
        "before": result.before,
        "after": result.after,
        "saved": result.saved,
        "signatures_kept": not signed,
        "notes": result.notes,
    }
    return ToolOutcome(structured, text=f"Wrote {target.path.name}.")


def extract_pages(ctx: CallContext) -> ToolOutcome:
    """Write the chosen pages, in the order given, to a new PDF (the open document is not changed).

    The copy is written to a temp file next to the target, reopened and checked for its page count,
    then swapped in. Replacing an existing file is asked of the user first (D1).
    """
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    session = entry.session
    target = ctx.core.policy.resolve_write(ctx.arguments["out_path"], suffixes=(".pdf",))
    if target.exists:
        _replace_gate(ctx, entry, target.path)  # asks before any work (D1)
    pages = list(ctx.arguments["pages"])
    run = JobRun(ctx.token, ctx.sink, "Extract Pages")
    job = run.job
    with session.lock:
        count = session.document.info().page_count
        if any(index >= count for index in pages):
            raise ToolError("INVALID_ARGS", "page_out_of_range")
        job.token.check()
        part = assembly.extract(session.engine, session.document, pages)
        try:
            data = part.to_bytes()
        finally:
            part.close()
    job.token.check()  # nothing is written once a cancel has arrived
    _write_verified(target.path, data, len(pages))
    structured = {"file_name": target.path.name, "pages": len(pages)}
    return ToolOutcome(structured, text=f"Wrote {target.path.name}.")


def split_document(ctx: CallContext) -> ToolOutcome:
    """Write the document as several PDFs in an existing folder, one per part of the plan.

    Every name is checked before anything is written, and a name that exists is refused: split
    never replaces a file, even in an overwrite folder (D20). The parts are built first, so a
    cancel stops before the first file is written; the writes themselves are not interrupted.
    A size split also checks for a cancel before each measurement, so the plan stops early too.
    """
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    session = entry.session
    folder = ctx.core.policy.resolve_dir(ctx.arguments["out_dir"])
    mode = SplitMode(ctx.arguments["mode"])
    max_bytes = int(ctx.arguments.get("max_bytes") or 0)
    ranges = [list(group) for group in ctx.arguments.get("ranges", [])]
    if (mode is SplitMode.RANGES and not ranges) or (mode is SplitMode.MAX_SIZE and not max_bytes):
        raise ToolError("INVALID_ARGS", "split_option")
    run = JobRun(ctx.token, ctx.sink, "Split Document")
    job = run.job
    with session.lock:
        count = session.document.info().page_count
        if any(index >= count for group in ranges for index in group):
            raise ToolError("INVALID_ARGS", "page_out_of_range")

        def measured(pages: list[int]) -> int:
            job.token.check()  # a cancel stops the size plan at its next measurement (#931)
            return assembly.subset_size(session.engine, session.document, pages)

        plan = assembly.plan_split(
            session.document,
            mode,
            pages_per_file=int(ctx.arguments.get("pages_per_file", 1)),
            ranges=ranges,
            max_bytes=max_bytes,
            size_of=measured,
        )
        if not plan.groups or len(plan.groups) > MAX_PARTS:
            raise ToolError("INVALID_ARGS", "part_count")
        names = assembly.part_names(plan, assembly.safe_name(entry.source.stem))
        targets: list[Path] = []
        for name in names:
            target = ctx.core.policy.resolve_write(str(folder / name), suffixes=(".pdf",))
            if target.exists:  # split never replaces a file (D20)
                raise ToolError("TARGET_EXISTS")
            targets.append(target.path)
        parts: list[bytes] = []
        for n, group in enumerate(plan.groups):
            job.token.check()
            part = assembly.extract(session.engine, session.document, group)
            try:
                parts.append(part.to_bytes())
            finally:
                part.close()
            job.progress(n + 1, len(plan.groups))
    job.token.check()  # a cancel before the first write leaves the folder as it was
    written: list[Path] = []
    try:
        for dest, group, data in zip(targets, plan.groups, parts, strict=True):
            _write_verified(dest, data, len(group))
            written.append(dest)
    except BaseException:
        for path in written:  # only files this call created; a failed split leaves none
            path.unlink(missing_ok=True)
        raise
    names = [path.name for path in written]
    structured = {"files": names, "parts": len(written)}
    # The names come from the outline titles in bookmarks mode: document text (design 2.9).
    text = "\n".join([UNTRUSTED, f"Wrote {len(written)} file(s).", *names])
    return ToolOutcome(structured, text=text)


def merge_files(ctx: CallContext) -> ToolOutcome:
    """Combine PDF and image files, in the order given, into one new PDF.

    Every source goes through the file policy and must not be encrypted, owner password only
    included (D21). The output is verified and swapped in like extract_pages; replacing an existing
    file is asked of the user first (D1).
    """
    policy = ctx.core.policy
    target = policy.resolve_write(ctx.arguments["out_path"], suffixes=(".pdf",))
    budget = ctx.core.config.max_total_bytes
    sources: list[MergeSource] = []
    total = 0  # the sources' sizes together: 100 sources of 512 MiB would be 50 GiB (D8, #1006)
    for raw in ctx.arguments["paths"]:
        path = policy.resolve_read(raw, suffixes=tuple(sorted(SUPPORTED_SUFFIXES)))
        # The content must match the name before anything is opened (#1054).
        assembly.check_source_kind(len(sources), path, assembly.read_head(path))
        size = path.stat().st_size
        if assembly.is_image(path):
            # An image source is read whole, so it gets the path cap, not the file cap (#1005, D6).
            if size > MAX_PATH_BYTES:
                raise ToolError("FILE_TOO_LARGE")
            check_image_file_pixels(path)
        elif size > MAX_FILE_BYTES:
            raise ToolError("FILE_TOO_LARGE")
        total += size
        if total > budget:
            raise ToolError("FILE_TOO_LARGE", "merge_total")
        sources.append(MergeSource(path))
    if target.exists:
        _replace_gate(ctx, None, target.path)  # no open document: the gate binds tool and target
    run = JobRun(ctx.token, ctx.sink, "Merge Files")
    job = run.job
    engine = get_engine(DEFAULT_ENGINE)
    with ENGINE_LOCK:
        out = assembly.merge(
            engine,
            sources,
            bookmarks=bool(ctx.arguments.get("bookmarks", True)),
            token=job.token,
            progress=job.progress,
            check=_source_check(policy, budget),
        )
        try:
            count = out.page_count
            data = out.to_bytes()
        finally:
            out.close()
    job.token.check()  # nothing is written once a cancel has arrived
    _write_verified(target.path, data, count)
    structured = {"file_name": target.path.name, "pages": count, "sources": len(sources)}
    return ToolOutcome(structured, text=f"Wrote {target.path.name}.")


def export_page_images(ctx: CallContext) -> ToolOutcome:
    """Write the chosen pages as PNG or JPEG files, one per page, into an existing folder.

    Every name is checked, and every page size is checked, before anything is rendered. A name that
    exists is refused and nothing is replaced (as split, D20). Each page is rendered, encoded,
    reopened and swapped in on its own, so a cancel or a failure removes the files this call wrote.
    """
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    session = entry.session
    folder = ctx.core.policy.resolve_dir(ctx.arguments["out_dir"])
    fmt = PAGE_IMAGE_FORMATS[ctx.arguments["format"]]
    dpi = int(ctx.arguments.get("dpi", 150))
    with session.lock:
        pages = _export_pages(session, ctx.arguments.get("pages"))
        scale = dpi / 72
        for index in pages:
            size = session.document.page(index).rect
            if round(size.width * scale) * round(size.height * scale) > MAX_EXPORT_PIXELS:
                raise ToolError("RENDER_TOO_LARGE")
    stem = assembly.safe_name(entry.source.stem)
    targets: list[tuple[int, Path]] = []
    for index, name in zip(pages, _page_names(stem, pages, fmt.suffix), strict=True):
        target = ctx.core.policy.resolve_write(str(folder / name), suffixes=(fmt.suffix,))
        if target.exists:  # nothing is replaced (D20)
            raise ToolError("TARGET_EXISTS")
        targets.append((index, target.path))
    run = JobRun(ctx.token, ctx.sink, "Export Page Images")
    job = run.job
    written: list[Path] = []
    try:
        for n, (index, path) in enumerate(targets):
            with session.lock:
                job.token.check()
                picture = page_images.render_page(
                    session.document, index, page_images.PageImageOptions(format=fmt, dpi=dpi)
                )
                # A name taken since the check above (while the earlier pages were written) is
                # refused here too, and _write_image never replaces it (exclusive swap).
                if path.exists():
                    raise ToolError("TARGET_EXISTS")
                _write_image(path, picture, fmt, dpi)
            written.append(path)
            job.progress(n + 1, len(targets))
    except BaseException:
        for path in written:  # a cancel or a failure leaves none of this call's files behind
            path.unlink(missing_ok=True)
        raise
    names = [path.name for _, path in targets]
    structured = {"files": names, "pages": len(names), "format": fmt.suffix.lstrip("."), "dpi": dpi}
    return ToolOutcome(structured, text=f"Wrote {len(names)} image file(s).")


def export_document(ctx: CallContext) -> ToolOutcome:
    """Write pages as plain text, HTML or Word (the open document is not changed).

    The file is written in a private temp folder by the export service, reopened to check it reads
    back, then swapped in. Replacing an existing file is asked of the user first (D1).
    """
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    session = entry.session
    fmt = DOCUMENT_FORMATS[ctx.arguments["format"]]
    target = ctx.core.policy.resolve_write(ctx.arguments["out_path"], suffixes=(f".{fmt.value}",))
    pages = _export_pages(session, ctx.arguments.get("pages"))  # refused before any question
    if target.exists:
        # Asks before any work (D1). An export writes no edited document, so the question says so.
        question = f'Replace "{target.path.name}" with the exported file?'
        _replace_gate(ctx, entry, target.path, question)
    run = JobRun(ctx.token, ctx.sink, "Export Document")
    job = run.job
    with session.lock, tempfile.TemporaryDirectory() as folder:
        pages = _export_pages(session, pages)  # the page list is checked again under the lock
        written = exporting.export_document(
            session.document,
            pages,
            Path(folder, "export"),
            fmt,
            None,
            job.token,
            job.progress,
            session.engine.text_width,
        )
        job.token.check()  # nothing is written once a cancel has arrived
        try:
            with replaced_atomically(target.path) as temp:
                shutil.copyfile(written, temp)
                _verify_document(temp, fmt)
        except OSError as exc:
            raise ToolError("SAVE_FAILED") from exc
    structured = {"file_name": target.path.name, "format": fmt.value, "pages": len(pages)}
    return ToolOutcome(structured, text=f"Wrote {target.path.name}.")


def _export_pages(session: DocumentSession, requested: Sequence[int] | None) -> list[int]:
    """The pages to export: every page when none are asked for. An encrypted document, or a page
    list with an out-of-range or repeated page, is refused with no side effect. The engine lock is
    re-entrant, so a caller that holds it may call this again."""
    with session.lock:
        _refuse_encrypted_document(session)
        count = session.document.info().page_count
        pages = list(range(count)) if requested is None else list(requested)
        if any(index >= count for index in pages) or len(set(pages)) != len(pages):
            raise ToolError("INVALID_ARGS", "page_list")
        return pages


def _page_names(stem: str, pages: Sequence[int], suffix: str) -> list[str]:
    """One name per page, "<stem>-<page number><suffix>", padded to the widest page number."""
    width = len(str(max(pages) + 1))
    return [f"{stem}-{index + 1:0{width}d}{suffix}" for index in pages]


def _write_image(path: Path, picture: Image.Image, fmt: page_images.ImageFormat, dpi: int) -> None:
    """Encode one page into a temp file next to ``path``, reopen it, and swap it in. The reopened
    size must match the rendered one, or the file is refused (design 2.8)."""
    kwargs: dict[str, object] = {"dpi": (dpi, dpi)}
    if fmt is page_images.ImageFormat.JPEG:
        kwargs.update(quality=_JPEG_QUALITY, optimize=True)
    try:
        with replaced_atomically(path, exclusive=True) as temp:
            picture.save(temp, format=fmt.value.upper(), **kwargs)
            with Image.open(temp) as reopened:
                reopened.load()
                if reopened.size != picture.size:
                    raise ToolError("SAVE_FAILED")
    except FileExistsError as exc:  # the name appeared after the check: nothing is replaced
        raise ToolError("TARGET_EXISTS") from exc
    except OSError as exc:
        raise ToolError("SAVE_FAILED") from exc


def _verify_document(path: Path, fmt: exporting.TextFormat) -> None:
    """A text export must decode as UTF-8; a Word file must be a zip with a document part."""
    try:
        if fmt is exporting.TextFormat.WORD:
            with zipfile.ZipFile(path) as archive:
                if "word/document.xml" not in archive.namelist():
                    raise ToolError("SAVE_FAILED")
        else:
            path.read_bytes().decode("utf-8")
    except (zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise ToolError("SAVE_FAILED") from exc


def _refuse_encrypted_document(session: DocumentSession) -> None:
    """The handle already refuses encrypted files (D21); this checks the open document as well.
    The caller holds the session lock."""
    if session.document.info().encryption is not EncryptionMethod.NONE:
        raise ToolError("ENCRYPTED_NOT_SUPPORTED")


def _source_check(policy: FilePolicy, budget: int) -> assembly.SourceCheck:
    """The merge's per-source check (design 930 2.3). Each source is rechecked on the open that
    merge uses (images on their read), and a PDF with any encryption is refused (D21). The size
    is stat-ed again here, so a source that grew after the first sum counts at its open (#1006).
    The caller holds the engine lock."""
    total = 0

    def check(source: MergeSource, document: Document | None, picture: bytes | None) -> None:
        nonlocal total
        policy.recheck_opened(source.path)
        total += source.path.stat().st_size
        if total > budget:
            raise ToolError("FILE_TOO_LARGE", "merge_total")
        if picture is not None:  # an image: its inserted bytes, so a file swapped in is caught
            if len(picture) > MAX_PATH_BYTES:
                raise ToolError("FILE_TOO_LARGE")
            check_image_pixels(picture)
        if document is not None and document.info().encryption is not EncryptionMethod.NONE:
            raise ToolError("ENCRYPTED_NOT_SUPPORTED")

    return check


def _write_verified(path: Path, data: bytes, pages: int) -> None:
    """Write ``data`` next to ``path``, reopen the temp file for its page count, then swap it in.
    A write that fails leaves ``path`` as it was (design 2.8, safe output)."""
    try:
        with replaced_atomically(path) as temp:
            temp.write_bytes(data)
            _verify_pages(temp, pages)
    except OSError as exc:
        raise ToolError("SAVE_FAILED") from exc


def _verify_pages(path: Path, pages: int) -> None:
    """Reopen the written bytes with the engine: a file that does not open, or has other pages,
    is never swapped in. The caller holds the engine lock."""
    with ENGINE_LOCK:
        document = get_engine(DEFAULT_ENGINE).open(path, None)
        try:
            written = document.info().page_count
        finally:
            document.close()
    if written != pages:
        raise ToolError("SAVE_FAILED")
