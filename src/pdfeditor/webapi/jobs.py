"""The jobs calls of W3.7 (W1.2 section 13): ``jobs.prepare``, ``jobs.apply`` and ``jobs.abort``,
plus the job types both workers share.

A job runs on a copy of the document in the job worker (:mod:`pdfeditor.webapi.jobworker`).
The engine side here only checks the spec, makes the copy, and holds the job's single-use token:

- a **mutating** job (``action`` of a long-running W1.3 action) begins a task on the session, so
  edits are refused while it runs (W1.1 section 4); ``jobs.apply`` ends the task and applies the
  result as one :class:`SnapshotCommand` whose operation is ``load_state``;
- a **read-only** job (``reduce_size``) doesn't block edits; its result never touches the session.

The job types are the services' and the actions' own work, so the desktop and the web run the
same code. Nothing here imports PyMuPDF.
"""

from __future__ import annotations

import io
import logging
import math
import secrets
import tempfile
import zipfile
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pdfeditor import actions as layer
from pdfeditor.actions.marks import AddWatermark
from pdfeditor.core.commands.snapshot import SNAPSHOT_OPTIONS, SnapshotCommand
from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.jobs import JobContext, ProgressFn
from pdfeditor.core.session import DocumentSession
from pdfeditor.engine.base import (
    Document,
    Engine,
    EngineError,
    OptimizeOptions,
    OutlineSetTooDeep,
    PasswordRequired,
)
from pdfeditor.engine.registry import DEFAULT_ENGINE, get_engine
from pdfeditor.model.metadata import EncryptionMethod, SpaceUsage
from pdfeditor.services.assembly import (
    SUPPORTED_SUFFIXES,
    MergeSource,
    SourceKindError,
    SourceLockedError,
    SourcePagesError,
    SplitMode,
    SplitPlan,
    check_source_kind,
    is_image,
    merge,
    part_names,
    plan_split,
    safe_name,
    subset_size,
    write_split,
)
from pdfeditor.services.comments import comment_threads, page_labels, summary_csv, summary_pdf
from pdfeditor.services.compare import CompareOptions
from pdfeditor.services.compare import compare as compare_documents
from pdfeditor.services.custom_stamps import image_size
from pdfeditor.services.export import TextFormat, export_document
from pdfeditor.services.export.images import (
    ImageFormat,
    PageImageOptions,
    export_pages,
    extract_fonts,
    extract_images,
    oversized_images,
)
from pdfeditor.services.image_input import ImageTooManyPixels, probe_image
from pdfeditor.services.optimize import PRESETS, ReduceOptions, preset, reduce_size
from pdfeditor.services.optimize import audit as space_audit
from pdfeditor.services.pages import PageRangeError, parse_page_ranges
from pdfeditor.services.xfdf import export_xfdf
from pdfeditor.webapi import dto, limits
from pdfeditor.webapi.actions import _Events
from pdfeditor.webapi.dto import BufferTable, from_json
from pdfeditor.webapi.errors import (
    BUSY,
    FILE_TOO_LARGE,
    INVALID_ARGS,
    REFUSED,
    RENDER_TOO_LARGE,
    STALE_JOB,
    STALE_OBJECT,
    RpcFailure,
)
from pdfeditor.webapi.events import changed_of, state_of
from pdfeditor.webapi.fontrefs import check_no_file_refs
from pdfeditor.webapi.registry import REGISTRY

logger = logging.getLogger(__name__)

# How many ended tokens are remembered, so that a repeated jobs.abort is a no-op (idempotent)
# while an unknown token still gets STALE_JOB (W1.2 section 4).
_ENDED_TOKENS_KEPT = 64

# The reduce dialog's spin box ranges (ui/dialogs/optimize.py). The desktop file is not edited: the
# web checks its own spec against these, and make_web_types.py emits them for the dialog's seeds.
REDUCE_DPI_RANGE = (36, 1200)
REDUCE_QUALITY_RANGE = (10, 100)
CUSTOM_PRESET = "custom"

# The stable keys of the space audit's categories, for the front end's t(). The engine labels are
# English; a label not listed here maps to "other" (logged once), so an engine rename degrades.
CATEGORY_KEYS: dict[str, str] = {
    "Images": "images",
    "Fonts": "fonts",
    "Page content": "page_content",
    "Comments and forms": "comments_forms",
    "Structure (tags)": "tags",
    "Bookmarks and links": "bookmarks_links",
    "Embedded files": "embedded_files",
    "Metadata and thumbnails": "metadata_thumbnails",
    "Other objects": "other",
    "File overhead": "file_overhead",
}
SPACE_CATEGORY_KEYS = tuple(dict.fromkeys(CATEGORY_KEYS.values()))
_UNKNOWN_CATEGORIES: set[str] = set()
# The audit before and after the reduce, plus the reduce's own steps (see _run_reduce).
_AUDITED_STEPS = 5


@dataclass(frozen=True, slots=True)
class ActionJob:
    """The converted spec of an ``action`` job: a long action and its typed arguments."""

    name: str
    args: object


@dataclass(frozen=True, slots=True)
class JobOutput:
    """What a job type's work returns. The job worker turns it into the reply."""

    label: str = ""  # the undo label of a mutating job's step
    document: bytes | None = None  # a mutating job's result document
    require_full_save: bool = False
    value: object = None  # the job's own result, for the report
    files: tuple[dto.FileDto, ...] = ()
    kind: str = ""  # the result kind (W1.2 section 13); "" takes the default of the job type
    name: str = ""  # the file name of a new_document result


ConvertFn = Callable[[object, BufferTable], Any]
# The session is the job worker's copy of the document; None for a job type that takes none.
RunFn = Callable[[DocumentSession | None, Any, JobContext], JobOutput]


@dataclass(frozen=True, slots=True)
class JobType:
    name: str
    mutating: bool
    # Validates the JSON arguments and returns the typed ones; raises INVALID_ARGS with the path.
    convert: ConvertFn
    # Does the work on the job worker's copy of the document, under the copy's lock.
    run: RunFn
    # False for a job that takes no document (merge has no handle: its sources are in args).
    takes_document: bool = True


# -- the job types of the first slice --------------------------------------------------------


def _convert_action(data: object, buffers: BufferTable) -> ActionJob:
    spec = from_json(dto.ActionJobArgs, data, buffers, "args")
    action = layer.REGISTRY.get(spec.name)
    if action is None:
        raise RpcFailure(INVALID_ARGS, "args.name: no such action", {"path": "args.name"})
    if not action.long:
        # Only the long-running actions are jobs; the others are run directly (actions.run).
        raise RpcFailure(
            INVALID_ARGS,
            "args.name: this action is not a long-running job",
            {"path": "args.name"},
        )
    typed = from_json(action.args, spec.args, buffers, "args.args")
    # The job worker holds no uploaded fonts, so a job can't typeset with a FILE ref (W6.9 s2 §7).
    check_no_file_refs(typed, "args.args")
    _check_watermark_picture(typed)
    return ActionJob(action.name, typed)


def _check_watermark_picture(typed: object) -> None:
    # A picture watermark is PNG or JPEG within the web's byte and pixel caps (the custom-stamp
    # rule). Below 100 % opacity the job worker decodes it with PIL, so the pixel cap guards that
    # worker's memory as well as the picture's own size.
    if not isinstance(typed, AddWatermark) or typed.spec.image is None:
        return
    path = "args.args.spec.image"
    data = typed.spec.image
    if len(data) > limits.MAX_IMAGE_BYTES:
        mb = limits.MAX_IMAGE_BYTES // 1024**2
        raise RpcFailure(INVALID_ARGS, f"{path}: larger than {mb} MB", {"path": path})
    size = image_size(data)
    if size is None:
        raise RpcFailure(INVALID_ARGS, f"{path}: not a PNG or JPEG picture", {"path": path})
    if size[0] * size[1] > limits.MAX_IMAGE_PIXELS:
        megapixels = limits.MAX_IMAGE_PIXELS // 1_000_000
        raise RpcFailure(INVALID_ARGS, f"{path}: more than {megapixels} megapixels", {"path": path})


def _session(session: DocumentSession | None) -> DocumentSession:
    # run_job opens the document for every job type that takes one (JobType.takes_document).
    assert session is not None
    return session


def _run_action(session: DocumentSession | None, job: ActionJob, ctx: JobContext) -> JobOutput:
    owner = _session(session)
    ctx.token.check()  # a cancel that came before the step ends the job here
    with owner.lock:
        outcome = layer.run(owner, job.name, job.args)
        ctx.token.check()
        document = owner.document.to_bytes(SNAPSHOT_OPTIONS)
        flag = owner.require_full_save
    return JobOutput(
        label=outcome.label,
        document=document,
        require_full_save=flag,
        value=outcome.value,
    )


def _check_reduce_options(options: dto.ReduceOptionsDto) -> None:
    dpi_low, dpi_high = REDUCE_DPI_RANGE
    if options.image_dpi is not None and not dpi_low <= options.image_dpi <= dpi_high:
        raise RpcFailure(
            INVALID_ARGS,
            f"args.options.image_dpi: must be {dpi_low} to {dpi_high}",
            {"path": "args.options.image_dpi"},
        )
    quality_low, quality_high = REDUCE_QUALITY_RANGE
    if not quality_low <= options.jpeg_quality <= quality_high:
        raise RpcFailure(
            INVALID_ARGS,
            f"args.options.jpeg_quality: must be {quality_low} to {quality_high}",
            {"path": "args.options.jpeg_quality"},
        )


def _convert_reduce(data: object, buffers: BufferTable) -> dto.ReduceSizeArgs:
    args: dto.ReduceSizeArgs = from_json(dto.ReduceSizeArgs, data, buffers, "args")
    if args.preset == CUSTOM_PRESET:
        if args.options is None:
            raise RpcFailure(
                INVALID_ARGS,
                "args.options: a custom preset needs options",
                {"path": "args.options"},
            )
        _check_reduce_options(args.options)
    elif not any(item.key == args.preset for item in PRESETS):
        raise RpcFailure(INVALID_ARGS, "args.preset: no such preset", {"path": "args.preset"})
    elif args.options is not None:
        raise RpcFailure(
            INVALID_ARGS,
            "args.options: only a custom preset takes options",
            {"path": "args.options"},
        )
    if args.before is not None and args.before < 0:
        raise RpcFailure(
            INVALID_ARGS, "args.before: a size is not negative", {"path": "args.before"}
        )
    return args


def _reduce_options(options: dto.ReduceOptionsDto) -> ReduceOptions:
    """The desktop dialog's ``options()`` with linearize unchecked: the same options give the same
    bytes on both, so a custom spec equal to a preset writes that preset's file."""
    return ReduceOptions(
        optimize=OptimizeOptions(
            image_dpi=options.image_dpi,
            jpeg_quality=options.jpeg_quality,
            grayscale=options.grayscale,
            subset_fonts=options.subset_fonts,
            remove_thumbnails=options.remove_thumbnails,
            remove_metadata=options.remove_metadata,
        ),
        object_streams=options.object_streams,
    )


def _category_key(name: str) -> str:
    key = CATEGORY_KEYS.get(name)
    if key is None:
        if name not in _UNKNOWN_CATEGORIES:
            _UNKNOWN_CATEGORIES.add(name)
            logger.warning("space audit category %r has no key; reported as other", name)
        return "other"
    return key


def _audit_value(usage: SpaceUsage) -> dto.AuditValue:
    return dto.AuditValue(
        total=usage.total,
        categories=tuple(
            dto.SpaceCategoryDto(key=_category_key(name), name=name, size=size)
            for name, size in usage.categories.items()
        ),
    )


def _audit_or_none(document: Document) -> dto.AuditValue | None:
    """The space audit, or None when it fails: the audit is a display aid, and the reduced copy is
    what the user asked for, so a failed audit must not fail the job (the dialog shows no table)."""
    try:
        return _audit_value(space_audit(document))
    except EngineError:
        logger.warning(
            "space audit failed; the reduce result is returned without it", exc_info=True
        )
        return None


def _shifted(progress: ProgressFn) -> ProgressFn:
    """The reduce's own steps (of 3, linearize off on the web), after the audit-before step."""

    def report(done: int, total: int) -> None:
        progress(done + 1, _AUDITED_STEPS)

    return report


def _run_reduce(
    session: DocumentSession | None, args: dto.ReduceSizeArgs, ctx: JobContext
) -> JobOutput:
    owner = _session(session)
    if args.preset == CUSTOM_PRESET:
        assert args.options is not None  # _convert_reduce checked it
        options = _reduce_options(args.options)
    else:
        options = preset(args.preset).options
    ctx.token.check()
    if not args.audit:
        with owner.lock:
            result = reduce_size(
                owner.document, options, args.before, token=ctx.token, progress=ctx.progress
            )
        audit_before = audit_after = None
    else:
        # One job, one progress bar: 0 audit before, 1 to 4 the reduce, 4 audit after, 5 done.
        ctx.progress(0, _AUDITED_STEPS)
        with owner.lock:
            audit_before = _audit_or_none(owner.document)
        ctx.token.check()
        with owner.lock:
            result = reduce_size(
                owner.document,
                options,
                args.before,
                token=ctx.token,
                progress=_shifted(ctx.progress),
            )
        ctx.progress(4, _AUDITED_STEPS)
        ctx.token.check()
        with owner.lock:
            # The reopen is part of the audit: if MuPDF cannot read the reduced bytes back, the
            # reduced file is still the result, and only the after-audit is dropped.
            try:
                audited = owner.engine.open(result.data, None)
            except EngineError:
                logger.warning(
                    "the reduced copy cannot be reopened; the reduce result is returned "
                    "without the audit after",
                    exc_info=True,
                )
                audit_after = None
            else:
                try:
                    audit_after = _audit_or_none(audited)
                finally:
                    audited.close()
        ctx.progress(_AUDITED_STEPS, _AUDITED_STEPS)
    return JobOutput(
        files=(dto.FileDto(name="reduced.pdf", mime="application/pdf", data=result.data),),
        value=dto.ReduceSizeValue(
            before=result.before,
            after=result.after,
            notes=tuple(result.notes),
            audit_before=audit_before,
            audit_after=audit_after,
        ),
    )


# -- the read-only job types of W3.7 --------------------------------------------------------------

_MIME = {
    ".pdf": "application/pdf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".html": "text/html",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xfdf": "application/vnd.adobe.xfdf",
    ".csv": "text/csv",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".pfa": "application/x-font-type1",  # Type 1 fonts; CFF (.cff) has no registered type
    ".pfb": "application/x-font-type1",
}
TEXT_FORMATS = {
    "txt": TextFormat.TEXT,
    "md": TextFormat.MARKDOWN,
    "html": TextFormat.HTML,
    "docx": TextFormat.WORD,  # written in pure Python (zipfile); no LibreOffice involved
}
IMAGE_FORMATS = {"png": ImageFormat.PNG, "jpeg": ImageFormat.JPEG, "tiff": ImageFormat.TIFF}
# W1.4 section 11: print renders at 150 dpi, with 300 dpi as the option. Export and print share it.
IMAGE_DPI = (150, 300)


def _mime_of(name: str) -> str:
    return _MIME.get(Path(name).suffix.lower(), "application/octet-stream")


def _collect(folder: Path) -> tuple[dto.FileDto, ...]:
    """Every file written under the folder, named by its path relative to it (the download name)."""
    return tuple(
        dto.FileDto(
            name=path.relative_to(folder).as_posix(),
            mime=_mime_of(path.name),
            data=path.read_bytes(),
        )
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    )


def _as_archive(
    files: tuple[dto.FileDto, ...],
    name: str = "export.zip",
    compression: int = zipfile.ZIP_DEFLATED,
) -> tuple[dto.FileDto, ...]:
    """Several files come back as one ZIP, since a reply carries one buffer to the page (the engine
    channel's limit). One file is returned as it is."""
    if len(files) < 2:
        return files
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for item in files:
            archive.writestr(item.name, item.data)
    return (dto.FileDto(name=name, mime="application/zip", data=buffer.getvalue()),)


def _stem(name: str) -> str:
    """The file-name stem of a document's display name, safe for any target system."""
    # A stem of "." or ".." (or "...") would make a hidden or relative-looking file name, so the
    # leading dots go first. safe_name never returns "" (it falls back to "part"), so an empty
    # stem is caught before it.
    raw_stem = Path(name).stem.strip().lstrip(".").strip()
    stem = safe_name(raw_stem).lstrip(".").strip() if raw_stem else ""
    return stem or "document"


def _check_pages(pages: Sequence[int], count: int, path: str) -> None:
    for index in pages:
        if not 0 <= index < count:
            raise RpcFailure(INVALID_ARGS, f"{path}: no such page", {"path": path})


def _pages_arg(pages: tuple[int, ...] | None, count: int, path: str) -> list[int]:
    """The 0-based pages a job works on. None means every page."""
    if pages is None:
        return list(range(count))
    if not pages:
        raise RpcFailure(INVALID_ARGS, f"{path}: no pages", {"path": path})
    _check_pages(pages, count, path)
    return list(pages)


def _check_render_size(document: Document, pages: Sequence[int], dpi: int) -> None:
    """Refuses a page that would render above the pixel ceiling, as render.page does."""
    for index in pages:
        rect = document.page(index).rect
        pixels = math.ceil(rect.width * dpi / 72) * math.ceil(rect.height * dpi / 72)
        if pixels > limits.MAX_RENDER_PIXELS:
            raise RpcFailure(
                RENDER_TOO_LARGE,
                "a page is too large to render at this resolution",
                {"max_pixels": limits.MAX_RENDER_PIXELS, "pixels": pixels},
            )


def _convert_audit(data: object, buffers: BufferTable) -> dto.AuditArgs:
    args: dto.AuditArgs = from_json(dto.AuditArgs, data, buffers, "args")
    return args


def _run_audit(session: DocumentSession | None, args: dto.AuditArgs, ctx: JobContext) -> JobOutput:
    owner = _session(session)
    ctx.token.check()
    with owner.lock:
        usage = space_audit(owner.document)
    ctx.token.check()
    return JobOutput(kind="report", value=_audit_value(usage))


def _convert_export(data: object, buffers: BufferTable) -> dto.ExportArgs:
    args: dto.ExportArgs = from_json(dto.ExportArgs, data, buffers, "args")
    if args.format not in TEXT_FORMATS and args.format not in IMAGE_FORMATS:
        raise RpcFailure(INVALID_ARGS, "args.format: no such format", {"path": "args.format"})
    if args.format in IMAGE_FORMATS and args.dpi not in IMAGE_DPI:
        raise RpcFailure(INVALID_ARGS, "args.dpi: must be 150 or 300", {"path": "args.dpi"})
    return args


def _run_export(
    session: DocumentSession | None, args: dto.ExportArgs, ctx: JobContext
) -> JobOutput:
    owner = _session(session)
    with owner.lock, tempfile.TemporaryDirectory() as folder:
        doc = owner.document
        pages = _pages_arg(args.pages, doc.page_count, "args.pages")
        target = Path(folder, "export")
        if args.format in TEXT_FORMATS:
            export_document(
                doc,
                pages,
                target,
                TEXT_FORMATS[args.format],
                token=ctx.token,
                progress=ctx.progress,
            )
        else:
            _check_render_size(doc, pages, args.dpi)
            options = PageImageOptions(
                format=IMAGE_FORMATS[args.format], dpi=args.dpi, annotations=args.annotations
            )
            export_pages(doc, pages, target, options, token=ctx.token, progress=ctx.progress)
        files = _as_archive(_collect(Path(folder)))
    return JobOutput(files=files)


def _check_split_args(
    mode: SplitMode, pages_per_file: int, max_bytes: int, path: str = "args"
) -> None:
    if pages_per_file < 1:
        field = f"{path}.pages_per_file"
        raise RpcFailure(INVALID_ARGS, f"{field}: must be 1 or more", {"path": field})
    if mode is SplitMode.MAX_SIZE and max_bytes <= 0:
        field = f"{path}.max_bytes"
        raise RpcFailure(INVALID_ARGS, f"{field}: must be more than 0", {"path": field})


def _plan_for(engine: Engine, doc: Document, args: dto.SplitArgs) -> SplitPlan:
    """The parts of a split. The job and the preview (split.plan) share it, so they cannot drift."""
    _check_split_args(args.mode, args.pages_per_file, args.max_bytes)
    if args.mode is SplitMode.RANGES:
        for part in args.ranges:
            _check_pages(part, doc.page_count, "args.ranges")

    def size_of(pages: list[int]) -> int:
        return subset_size(engine, doc, pages)

    return plan_split(doc, args.mode, args.pages_per_file, args.ranges, args.max_bytes, size_of)


def _convert_split(data: object, buffers: BufferTable) -> dto.SplitArgs:
    args: dto.SplitArgs = from_json(dto.SplitArgs, data, buffers, "args")
    _check_split_args(args.mode, args.pages_per_file, args.max_bytes)
    return args


def _run_split(session: DocumentSession | None, args: dto.SplitArgs, ctx: JobContext) -> JobOutput:
    owner = _session(session)
    stem = _stem(args.name)
    with owner.lock, tempfile.TemporaryDirectory() as folder:
        doc = owner.document
        plan = _plan_for(owner.engine, doc, args)
        names = part_names(plan, stem)
        written = 0

        def progress(done: int, total: int) -> None:
            # Checked after each part, so a split over the cap stops before the next part and
            # before any ZIP is built (W6.2 section 4).
            nonlocal written
            written += (Path(folder) / names[done - 1]).stat().st_size
            if written > limits.MAX_SPLIT_BYTES:
                raise RpcFailure(
                    FILE_TOO_LARGE,
                    "the split files are too large",
                    {"max_bytes": limits.MAX_SPLIT_BYTES, "size": written},
                )
            ctx.progress(done, total)

        # The parts are written into the folder and read back: write_split is the desktop's code.
        write_split(owner.engine, doc, plan, Path(folder), stem, ctx.token, progress)
        files = _split_output(Path(folder), names, stem, args.zip)
    return JobOutput(files=files)


# A bound on the typed text, not a real limit: a page list never needs more.
MERGE_RANGES_MAX_CHARS = 2000


def _range_pages(engine: Engine, path: Path, text: str, index: int) -> list[int]:
    """The 0-based pages a typed range picks from the PDF at path (page-range rule, W6.3a)."""
    try:
        source = engine.open(path, None)
    except PasswordRequired as exc:
        locked: dict[str, object] = {"reason": "encrypted_source", "path": f"args.sources[{index}]"}
        raise RpcFailure(REFUSED, "a source is encrypted", locked) from exc
    try:
        count = source.page_count
    finally:
        source.close()
    field = f"args.sources[{index}].ranges"
    try:
        return parse_page_ranges(text, count)
    except PageRangeError as exc:
        details: dict[str, object] = {
            "path": field,
            "reason": "page_range",
            "kind": exc.kind,
            "item": exc.item,
        }
        if exc.kind == "out_of_range":
            details["page_count"] = count
        raise RpcFailure(INVALID_ARGS, f"{field}: {exc}", details) from exc


def _split_output(
    folder: Path, names: list[str], stem: str, as_zip: bool
) -> tuple[dto.FileDto, ...]:
    """The parts in document order, each read back and deleted at once so the peak stays near one
    copy of the output. With ``as_zip`` and two or more parts they are stored (not deflated: the
    parts' streams are already compressed) into one ZIP, as the parts are added."""
    if as_zip and len(names) > 1:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
            for name in names:
                path = folder / name
                archive.write(path, arcname=name)
                path.unlink()
        return (
            dto.FileDto(name=f"{stem}-split.zip", mime="application/zip", data=buffer.getvalue()),
        )
    files: list[dto.FileDto] = []
    for name in names:
        path = folder / name
        files.append(dto.FileDto(name=name, mime=_mime_of(name), data=path.read_bytes()))
        path.unlink()
    return tuple(files)


def split_plan(params: dto.SplitPlanParams) -> dto.SplitPlanResult:
    """The files a split would make, with their pages: read-only, for the dialog's preview.

    Runs on the engine worker under the session lock and writes nothing. Mode "size" is refused:
    its parts are sized only by writing them, which is the split itself.
    """
    if params.mode is SplitMode.MAX_SIZE:
        raise RpcFailure(
            INVALID_ARGS, "params.mode: a size split is not previewed", {"path": "mode"}
        )
    session = REGISTRY.get(params.handle)
    args = dto.SplitArgs(
        mode=params.mode,
        pages_per_file=params.pages_per_file,
        ranges=params.ranges,
        name=params.name,
    )
    with session.lock:
        plan = _plan_for(session.engine, session.document, args)
        names = part_names(plan, _stem(params.name))
    parts = tuple(
        dto.SplitPartDto(name=name, first_page=group[0], page_count=len(group))
        for name, group in zip(names, plan.groups, strict=True)
    )
    return dto.SplitPlanResult(parts=parts)


def _check_merge_image(data: bytes, path: str) -> None:
    # The merge job worker decodes an image source, so its header is read here, before the job
    # starts: the web's byte and pixel caps, and an unreadable header is refused (the watermark
    # rule, _check_watermark_picture).
    if len(data) > limits.MAX_IMAGE_BYTES:
        mb = limits.MAX_IMAGE_BYTES // 1024**2
        raise RpcFailure(INVALID_ARGS, f"{path}: larger than {mb} MB", {"path": path})
    try:
        probe = probe_image(data)
    except ImageTooManyPixels:
        probe = None
        too_many = True
    else:
        too_many = probe is not None and probe.width * probe.height > limits.MAX_IMAGE_PIXELS
    if too_many:
        megapixels = limits.MAX_IMAGE_PIXELS // 1_000_000
        raise RpcFailure(INVALID_ARGS, f"{path}: more than {megapixels} megapixels", {"path": path})
    if probe is None:
        raise RpcFailure(INVALID_ARGS, f"{path}: not an image the editor can read", {"path": path})


def _convert_merge(data: object, buffers: BufferTable) -> dto.MergeArgs:
    args: dto.MergeArgs = from_json(dto.MergeArgs, data, buffers, "args")
    if not args.sources:
        raise RpcFailure(INVALID_ARGS, "args.sources: no sources", {"path": "args.sources"})
    total = 0
    for index, source in enumerate(args.sources):
        if Path(source.name).suffix.lower() not in SUPPORTED_SUFFIXES:
            path = f"args.sources[{index}].name"
            raise RpcFailure(INVALID_ARGS, f"{path}: not a PDF or image file", {"path": path})
        if source.ranges is not None:
            # The text is read against the page count in _run_merge; here only its shape is seen.
            path = f"args.sources[{index}].ranges"
            if source.pages is not None:
                raise RpcFailure(
                    INVALID_ARGS, f"{path}: give pages or ranges, not both", {"path": path}
                )
            if is_image(Path(source.name)):
                raise RpcFailure(
                    INVALID_ARGS, f"{path}: page ranges are for PDF sources", {"path": path}
                )
            if len(source.ranges) > MERGE_RANGES_MAX_CHARS:
                raise RpcFailure(INVALID_ARGS, f"{path}: too long", {"path": path})
        if is_image(Path(source.name)):
            _check_merge_image(source.data, f"args.sources[{index}].data")
        try:  # the content must match the name (#1054), so the row is marked before the job starts
            check_source_kind(index, Path(source.name), source.data)
        except SourceKindError as exc:
            path = f"args.sources[{index}].data"
            raise RpcFailure(INVALID_ARGS, f"{path}: {exc.detail}", {"path": path}) from exc
        total += len(source.data)
    if total > limits.MAX_JOB_BYTES:
        raise RpcFailure(
            FILE_TOO_LARGE,
            "the sources are too large for a job",
            {"max_bytes": limits.MAX_JOB_BYTES, "size": total},
        )
    return args


def _run_merge(session: DocumentSession | None, args: dto.MergeArgs, ctx: JobContext) -> JobOutput:
    # No document: the sources are written to a folder and merged by the desktop's merge service.
    # The result is a new document (W1.2 section 13), never a change to an open one.
    ctx.token.check()
    engine = get_engine(DEFAULT_ENGINE)
    # One step per source, then one for writing the result (W6.3b): the bar is determinate from 0,
    # and the last notice (done == total) is sent only once the merged bytes exist.
    steps = len(args.sources) + 1
    ctx.progress(0, steps)

    def report(done: int, _total: int) -> None:
        ctx.progress(done, steps)

    with ENGINE_LOCK, tempfile.TemporaryDirectory() as folder:
        sources: list[MergeSource] = []
        for index, item in enumerate(args.sources):
            suffix = Path(item.name).suffix.lower()
            path = Path(folder, str(index), safe_name(Path(item.name).stem) + suffix)
            path.parent.mkdir(parents=True)
            path.write_bytes(item.data)
            pages = None if item.pages is None else list(item.pages)
            sources.append(MergeSource(path, pages))
        # A first pass over the typed ranges: each one is read against its file's page count, so a
        # bad range on the last source fails before the others are merged.
        for index, item in enumerate(args.sources):
            if item.ranges is not None and not is_image(sources[index].path):
                sources[index].pages = _range_pages(engine, sources[index].path, item.ranges, index)
        try:
            merged = merge(engine, sources, args.bookmarks, ctx.token, report)
        except SourceLockedError as exc:  # the source's place tells the page which row to mark
            raise RpcFailure(
                REFUSED,
                "a source is encrypted",
                {"reason": "encrypted_source", "path": f"args.sources[{exc.index}]"},
            ) from exc
        except PasswordRequired as exc:
            raise RpcFailure(
                REFUSED, "a source is encrypted", {"reason": "encrypted_source"}
            ) from exc
        except SourceKindError as exc:
            field = f"args.sources[{exc.index}].data"
            raise RpcFailure(INVALID_ARGS, f"{field}: {exc.detail}", {"path": field}) from exc
        except SourcePagesError as exc:
            field = f"args.sources[{exc.index}].pages"
            raise RpcFailure(
                INVALID_ARGS,
                f"{field}: no such page",
                {"path": field, "page_count": exc.page_count},
            ) from exc
        except OutlineSetTooDeep as exc:
            raise RpcFailure(
                INVALID_ARGS,
                "a source's bookmarks are nested too deep",
                {"reason": "outline_too_deep"},
            ) from exc
        try:
            data = merged.to_bytes()
        finally:
            merged.close()
    ctx.progress(steps, steps)
    return JobOutput(kind="new_document", document=data, name="merged.pdf")


def _convert_compare(data: object, buffers: BufferTable) -> dto.CompareArgs:
    args: dto.CompareArgs = from_json(dto.CompareArgs, data, buffers, "args")
    return args


def _run_compare(
    session: DocumentSession | None, args: dto.CompareArgs, ctx: JobContext
) -> JobOutput:
    owner = _session(session)
    ctx.token.check()
    with owner.lock:
        try:
            newer = owner.engine.open(args.other, None)
        except PasswordRequired as exc:
            raise RpcFailure(
                REFUSED, "the newer document is encrypted", {"reason": "encrypted_source"}
            ) from exc
        try:
            result = compare_documents(
                owner.document,
                newer,
                CompareOptions(text=args.text, visual=args.visual),
                token=ctx.token,
                progress=ctx.progress,
            )
        finally:
            newer.close()
    value = dto.CompareValue(
        identical=result.identical,
        pairs=tuple((a, b) for a, b in result.pairs),
        changes=tuple(
            dto.CompareChangeDto(
                kind=change.kind.value,
                page_a=change.page_a,
                page_b=change.page_b,
                summary=change.summary,
            )
            for change in result.changes
        ),
    )
    return JobOutput(kind="report", value=value)


COMMENTS_EXPORT_FORMATS = ("xfdf", "csv", "pdf")


def _convert_comments_export(data: object, buffers: BufferTable) -> dto.CommentsExportArgs:
    args: dto.CommentsExportArgs = from_json(dto.CommentsExportArgs, data, buffers, "args")
    if args.format not in COMMENTS_EXPORT_FORMATS:
        raise RpcFailure(INVALID_ARGS, "args.format: no such format", {"path": "args.format"})
    return args


def _run_comments_export(
    session: DocumentSession | None, args: dto.CommentsExportArgs, ctx: JobContext
) -> JobOutput:
    # The desktop Comments panel's three exports, written from the job's copy: nothing here
    # changes the document, so there is no undo step.
    owner = _session(session)
    stem = _stem(args.name)
    ctx.token.check()
    with owner.lock:
        doc = owner.document
        if args.format == "xfdf":
            file_name = f"{stem}.xfdf"
            data = export_xfdf(doc, args.name).encode("utf-8")
        else:
            threads = comment_threads(doc)
            labels = page_labels(doc)
            if args.format == "csv":
                file_name = f"{stem}-comments.csv"
                # The BOM is what the desktop writes, so Excel opens the file as UTF-8.
                data = summary_csv(threads, labels).encode("utf-8-sig")
            else:
                file_name = f"{stem}-comments.pdf"
                data = summary_pdf(owner.engine, threads, args.name, labels)
        ctx.token.check()
    return JobOutput(files=(dto.FileDto(name=file_name, mime=_mime_of(file_name), data=data),))


def _convert_print(data: object, buffers: BufferTable) -> dto.PrintArgs:
    args: dto.PrintArgs = from_json(dto.PrintArgs, data, buffers, "args")
    if args.dpi not in IMAGE_DPI:
        raise RpcFailure(INVALID_ARGS, "args.dpi: must be 150 or 300", {"path": "args.dpi"})
    return args


def _run_print(session: DocumentSession | None, args: dto.PrintArgs, ctx: JobContext) -> JobOutput:
    owner = _session(session)
    # Each page goes out as a partial notice as soon as it is rendered (W6.5 section 3.1), so the
    # engine holds one page at a time and the reply carries none. The byte cap that the final
    # reply used to get is kept here, over the pages as they go.
    sent = 0
    with owner.lock, tempfile.TemporaryDirectory() as folder:
        doc = owner.document
        pages = _pages_arg(args.pages, doc.page_count, "args.pages")
        _check_render_size(doc, pages, args.dpi)
        width = len(str(max(pages) + 1)) if pages else 1
        target = Path(folder, "page.png")
        options = PageImageOptions(
            format=ImageFormat.PNG, dpi=args.dpi, annotations=args.annotations
        )
        for n, index in enumerate(pages):
            ctx.token.check()
            export_pages(doc, [index], target, options, token=ctx.token)
            data = target.read_bytes()
            sent += len(data)
            if sent > limits.MAX_JOB_BYTES:
                raise RpcFailure(
                    FILE_TOO_LARGE,
                    "the pages are too large for a job",
                    {"max_bytes": limits.MAX_JOB_BYTES, "size": sent},
                )
            ctx.report(
                dto.FileDto(name=f"page-{index + 1:0{width}d}.png", mime="image/png", data=data)
            )
            ctx.progress(n + 1, len(pages))
    return JobOutput(value=dto.PrintValue(pages=len(pages)))


def _convert_extract_images(data: object, buffers: BufferTable) -> dto.ExtractImagesArgs:
    args: dto.ExtractImagesArgs = from_json(dto.ExtractImagesArgs, data, buffers, "args")
    return args


def _run_extract_images(
    session: DocumentSession | None, args: dto.ExtractImagesArgs, ctx: JobContext
) -> JobOutput:
    # The images of the document, or of the chosen pages, saved as they are stored (the desktop's
    # Extract Images). Read-only, so the copy is never changed and there is no undo step. The web
    # build skips images above the pixel ceiling: they are counted, not saved.
    owner = _session(session)
    stem = _stem(args.name)
    ctx.token.check()
    with owner.lock, tempfile.TemporaryDirectory() as folder:
        doc = owner.document
        # None is every page, which keeps the images no page shows (as the desktop does).
        pages = None if args.pages is None else _pages_arg(args.pages, doc.page_count, "args.pages")
        ceiling = limits.MAX_RENDER_PIXELS
        too_large = oversized_images(doc, pages, ceiling)
        written = extract_images(
            doc,
            Path(folder),
            pages,
            token=ctx.token,
            progress=ctx.progress,
            max_pixels=ceiling,
        )
        files = _as_archive(
            _collect(Path(folder)),
            name=f"{stem}-images.zip",
            compression=zipfile.ZIP_STORED,  # the formats are compressed already
        )
    return JobOutput(
        files=files,
        value=dto.ExtractImagesValue(count=len(written), too_large=too_large),
    )


def _convert_extract_fonts(data: object, buffers: BufferTable) -> dto.ExtractFontsArgs:
    args: dto.ExtractFontsArgs = from_json(dto.ExtractFontsArgs, data, buffers, "args")
    return args


def _run_extract_fonts(
    session: DocumentSession | None, args: dto.ExtractFontsArgs, ctx: JobContext
) -> JobOutput:
    # The embedded font programs, as stored (the desktop's Extract Fonts). A font whose licence
    # forbids saving it is reported by name and not written, as the desktop reports it.
    owner = _session(session)
    stem = _stem(args.name)
    ctx.token.check()
    with owner.lock, tempfile.TemporaryDirectory() as folder:
        extraction = extract_fonts(
            owner.document, Path(folder), token=ctx.token, progress=ctx.progress
        )
        files = _as_archive(_collect(Path(folder)), name=f"{stem}-fonts.zip")
    value = dto.ExtractFontsValue(
        saved=tuple(sorted(path.name for path in extraction.written)),
        not_embedded=tuple(sorted(set(extraction.not_embedded))),
        refused=tuple(
            dto.RefusedFontDto(name=name, reason=reason)
            for name, reason in sorted(extraction.refused)
        ),
    )
    return JobOutput(files=files, value=value)


JOB_TYPES: dict[str, JobType] = {
    "action": JobType("action", True, _convert_action, _run_action),
    "reduce_size": JobType("reduce_size", False, _convert_reduce, _run_reduce),
    "audit": JobType("audit", False, _convert_audit, _run_audit),
    "export": JobType("export", False, _convert_export, _run_export),
    "split": JobType("split", False, _convert_split, _run_split),
    "merge": JobType("merge", False, _convert_merge, _run_merge, takes_document=False),
    "compare": JobType("compare", False, _convert_compare, _run_compare),
    "print_pages": JobType("print_pages", False, _convert_print, _run_print),
    "extract_images": JobType(
        "extract_images", False, _convert_extract_images, _run_extract_images
    ),
    "extract_fonts": JobType("extract_fonts", False, _convert_extract_fonts, _run_extract_fonts),
    "comments_export": JobType(
        "comments_export", False, _convert_comments_export, _run_comments_export
    ),
}


def job_type(name: str) -> JobType:
    found = JOB_TYPES.get(name)
    if found is None:
        raise RpcFailure(INVALID_ARGS, "params.job: no such job type", {"path": "params.job"})
    return found


# -- the engine's prepared jobs ----------------------------------------------------------------


# A job's copy: the snapshot options, but written without encryption. The source stays encrypted
# and untouched; the job worker never sees a password (W1.2 section 16, question 1).
DECRYPTED_COPY_OPTIONS = replace(SNAPSHOT_OPTIONS, decrypt=True)


@dataclass(slots=True)
class _Prepared:
    handle: str
    label: str  # the task label begun for a mutating job
    mutating: bool
    fingerprint: tuple[object, ...]  # the document's state at prepare (see document_fingerprint)


class PreparedJobs:
    """The engine worker's prepared jobs, by token. A token is single-use: once it is ended
    (applied, aborted or forgotten) it is only remembered, so a repeated abort is a no-op."""

    def __init__(self) -> None:
        self._jobs: dict[str, _Prepared] = {}
        self._ended: deque[str] = deque(maxlen=_ENDED_TOKENS_KEPT)

    def __len__(self) -> int:
        return len(self._jobs)

    def new_token(self) -> str:
        token = secrets.token_hex(16)
        while token in self._jobs or token in self._ended:
            token = secrets.token_hex(16)
        return token

    def add(self, token: str, entry: _Prepared) -> None:
        self._jobs[token] = entry

    def lookup(self, token: str, handle: str) -> _Prepared:
        """The pending job of ``token`` on ``handle``; STALE_JOB when there is none."""
        entry = self._jobs.get(token)
        if entry is None or entry.handle != handle:
            raise RpcFailure(STALE_JOB, "no prepared job has this token")
        return entry

    def find(self, token: str, handle: str) -> _Prepared | None:
        entry = self._jobs.get(token)
        return entry if entry is not None and entry.handle == handle else None

    def was_ended(self, token: str) -> bool:
        return token in self._ended

    def end(self, token: str) -> None:
        self._jobs.pop(token, None)
        self._ended.append(token)

    def pending(self) -> Iterator[tuple[str, _Prepared]]:
        yield from list(self._jobs.items())

    def clear(self) -> None:
        self._jobs.clear()


PREPARED = PreparedJobs()


def document_fingerprint(session: DocumentSession) -> tuple[object, ...]:
    """What a job's copy was made from: the structure version and each page's revision. Any
    edit, undo or redo changes it. The caller holds the session lock."""
    document = session.document
    revisions = tuple(document.page(i).revision for i in range(document.page_count))
    return (session.structure_version, revisions)


def _forget_unusable() -> None:
    """Forget the prepared jobs whose document is closed, and the read-only ones: a later
    prepare forgets them (W1.2 section 13)."""
    for token, entry in list(PREPARED.pending()):
        if entry.handle not in REGISTRY or not entry.mutating:
            PREPARED.end(token)


# -- the calls ----------------------------------------------------------------------------------


def prepare(params: dto.JobPrepareParams, buffers: BufferTable) -> dto.JobPrepareResult:
    session = REGISTRY.get(params.handle)
    kind = job_type(params.job)
    if not kind.takes_document:
        raise RpcFailure(
            INVALID_ARGS,
            "params.job: this job takes no document; run it with job.run",
            {"path": "params.job"},
        )
    typed = kind.convert(params.args, buffers)
    label = typed.name if isinstance(typed, ActionJob) else kind.name
    _forget_unusable()
    pending = list(PREPARED.pending())
    if len(pending) >= limits.MAX_PREPARED_JOBS:
        # One job at a time per engine worker (W1.1 section 1): the pending one names the task.
        raise RpcFailure(BUSY, "a job is already prepared", {"task": pending[0][1].label})
    state: dto.DocStateDto | None = None
    with session.lock:
        if kind.mutating and session.busy:
            raise RpcFailure(BUSY, "a task is working on the document", {"task": session.busy})
        encrypted = session.document.info().encryption is not EncryptionMethod.NONE
        if kind.mutating and encrypted:
            # A result can't be written back encrypted: the web session never holds the source's
            # owner password, so a re-encrypted file would get a weaker one. Refused until the
            # owner-password question is decided (PLAN.md, W3.7).
            raise RpcFailure(
                REFUSED,
                "a job that changes an encrypted document is not available in the browser",
                {"reason": "encrypted_mutating_job"},
            )
        if encrypted and kind.name == "reduce_size":
            # The job's copy is decrypted, so the reduced file would have no password, unlike
            # the desktop's (which keeps the encryption). Refused rather than written unprotected.
            raise RpcFailure(
                REFUSED,
                "a password-protected file can't be reduced in the browser",
                {"reason": "encrypted_reduce"},
            )
        if encrypted:
            # Written from a scratch copy: writing without encryption changes the open document's
            # encryption state, which would then leak into the source's own saves.
            scratch = session.document.copy()
            try:
                data = scratch.to_bytes(DECRYPTED_COPY_OPTIONS)
            finally:
                scratch.close()
        else:
            data = session.document.to_bytes(SNAPSHOT_OPTIONS)
        if len(data) > limits.MAX_JOB_BYTES:
            raise RpcFailure(
                FILE_TOO_LARGE,
                "the document is too large for a job",
                {"max_bytes": limits.MAX_JOB_BYTES, "size": len(data)},
            )
        fingerprint = document_fingerprint(session)
        # A reduce compares with the file the user holds while the document is unchanged, as the
        # desktop does with the file on disk. Without it the job compares with a re-save of the
        # copy, which can be larger than the file (issue #610).
        baseline: int | None = None
        if kind.name == "reduce_size" and not session.is_dirty:
            baseline = REGISTRY.held_size(params.handle)
        if kind.mutating:
            session.begin_task(label)
            state = state_of(session)  # the busy flag changed: the front end must hear of it
    token = PREPARED.new_token()
    PREPARED.add(
        token,
        _Prepared(
            params.handle,
            label,
            kind.mutating,
            fingerprint,
        ),
    )
    return dto.JobPrepareResult(
        token=token,
        label=label,
        mutating=kind.mutating,
        document=data,
        state=state,
        baseline=baseline,
    )


def apply(params: dto.JobApplyParams) -> dto.JobApplyResult:
    entry = PREPARED.lookup(params.token, params.handle)
    if entry.mutating and params.document is None:
        raise RpcFailure(
            INVALID_ARGS,
            "params.document is required for a mutating job",
            {"path": "params.document"},
        )
    if params.document is not None and len(params.document) > limits.MAX_JOB_BYTES:
        # Refused before the token is spent or the task ends: the job stays prepared, and the
        # caller ends it with jobs.abort (which also ends the task), as for any failed apply.
        raise RpcFailure(
            FILE_TOO_LARGE,
            "the job's result is too large for the browser",
            {"max_bytes": limits.MAX_JOB_BYTES, "size": len(params.document)},
        )
    session = REGISTRY.get(params.handle)
    PREPARED.end(params.token)  # single-use: the token is spent whatever happens next
    events = _Events()
    unsubscribe = session.subscribe(events)
    try:
        with session.lock:
            if entry.mutating:
                # Ended first: execute refuses while a task runs, and the task must end even
                # when the document turns out to have changed.
                session.end_task(entry.label)
            if document_fingerprint(session) != entry.fingerprint:
                raise RpcFailure(
                    STALE_OBJECT,
                    "the document changed since the job was prepared",
                    {"reason": "document changed"},
                )
            applied = False
            if entry.mutating:
                document = params.document
                assert document is not None  # checked above
                data = document
                command = SnapshotCommand(
                    params.label, lambda doc: doc.load_state(data), session.snapshots
                )
                if not session.execute(command):
                    raise RpcFailure(
                        BUSY, "a task is working on the document", {"task": session.busy}
                    )
                if params.require_full_save:
                    session.require_full_save = True  # ORed in, never cleared (W1.3 section 2)
                applied = True
            changed = changed_of(session, events.changes)
            state = state_of(session)
    finally:
        unsubscribe()
    return dto.JobApplyResult(applied=applied, changed=changed, state=state)


def abort(params: dto.JobAbortParams) -> dto.JobAbortResult:
    entry = PREPARED.find(params.token, params.handle)
    if entry is None:
        if PREPARED.was_ended(params.token):
            return dto.JobAbortResult(state=None)  # already ended: a repeated abort does nothing
        raise RpcFailure(STALE_JOB, "no prepared job has this token")
    PREPARED.end(params.token)
    state: dto.DocStateDto | None = None
    if entry.mutating and params.handle in REGISTRY:
        session = REGISTRY.get(params.handle)
        with session.lock:
            session.end_task(entry.label)
            state = state_of(session)
    return dto.JobAbortResult(state=state)
