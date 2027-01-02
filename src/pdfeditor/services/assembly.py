"""Combine, split and extract documents (headless)."""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from pdfeditor.core.jobs import CancelToken, ProgressFn, no_progress
from pdfeditor.engine.base import (
    OUTLINE_MAX_DEPTH,
    Document,
    Engine,
    EngineError,
    OutlineSetTooDeep,
    PasswordCallback,
    PasswordRequired,
    RenderResult,
)
from pdfeditor.model.outline import Destination, OutlineItem
from pdfeditor.services.thumbnails import render_fitted

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".jxr"}
SUPPORTED_SUFFIXES = {".pdf", *IMAGE_SUFFIXES}  # what Combine accepts


def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_SUFFIXES


SNIFF_BYTES = 1024  # enough for a PDF header behind some leading junk, as common readers accept
_IMAGE_MAGIC = (
    b"\x89PNG\r\n\x1a\n",  # PNG
    b"\xff\xd8\xff",  # JPEG
    b"GIF87a",
    b"GIF89a",
    b"BM",  # BMP
    b"II*\x00",  # TIFF, little endian
    b"MM\x00*",  # TIFF, big endian
    b"II\xbc",  # JPEG XR
)


class SourceKind(Enum):
    PDF = "pdf"
    IMAGE = "image"


def sniff_kind(head: bytes) -> SourceKind | None:
    """The kind the leading bytes hold, or None for anything but a PDF or an image format Combine
    takes. The content decides: MuPDF sniffs the bytes too, so a file name only promises a kind."""
    head = head[:SNIFF_BYTES]
    # Image signatures sit at offset 0, so they are checked first: a PNG or JPEG can carry "%PDF-"
    # in a text chunk or comment, and that must not make it a PDF (issue #1096).
    if head.startswith(_IMAGE_MAGIC) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return SourceKind.IMAGE
    if b"%PDF-" in head:
        return SourceKind.PDF
    return None


def name_kind(path: Path) -> SourceKind:
    """The kind a file's name promises: an image suffix is an image, anything else a PDF, which is
    the branch merge has always taken for it."""
    return SourceKind.IMAGE if is_image(path) else SourceKind.PDF


def read_head(path: Path) -> bytes:
    with path.open("rb") as f:
        return f.read(SNIFF_BYTES)


class SourceKindError(ValueError):
    """A source's content is not the kind its name promises (issue #1054). ``index`` is its place
    in the merge; ``detail`` says what the file holds, e.g. "named .pdf but holds an image"."""

    def __init__(self, index: int, detail: str) -> None:
        super().__init__(f"source {index + 1} is {detail}")
        self.index = index
        self.detail = detail


def kind_mismatch(path: Path, head: bytes) -> str | None:
    """Why the file's content does not match its name, or None when it does."""
    expected = name_kind(path)
    found = sniff_kind(head)
    if found is expected:
        return None
    if found is None:
        holds = "neither a PDF nor an image"
    else:
        holds = "a PDF" if found is SourceKind.PDF else "an image"
    return f"named {path.suffix.lower()} but holds {holds}"


def check_source_kind(index: int, path: Path, head: bytes) -> None:
    """Refuse a source whose content is not what its name says, before any engine call opens it."""
    detail = kind_mismatch(path, head)
    if detail is not None:
        raise SourceKindError(index, detail)


@dataclass
class MergeSource:
    path: Path
    pages: list[int] | None = None  # None = all
    password: str | PasswordCallback | None = None


# (source, its document or None for an image, the image's bytes or None for a PDF)
SourceCheck = Callable[[MergeSource, Document | None, bytes | None], None]


class SourceLockedError(PasswordRequired):
    """A merge source is encrypted and no password was given. ``index`` is its place in the merge.
    It is a PasswordRequired, so callers that catch that still catch this."""

    def __init__(self, index: int) -> None:
        super().__init__(f"source {index + 1} is password protected")
        self.index = index


class SourcePagesError(ValueError):
    """A source's chosen pages are empty or not in its document. ``index`` is the source's place
    in the merge; ``page_count`` is the document's, so the caller can say what fits."""

    def __init__(self, index: int, page_count: int) -> None:
        super().__init__(
            f"source {index + 1} has no pages to take, or a page outside 1-{page_count}"
        )
        self.index = index
        self.page_count = page_count


@dataclass(frozen=True)
class SourceInfo:
    """What the Combine panel shows about one input file."""

    page_count: int = 0
    locked: bool = False  # needs a (different) password
    error: str = ""  # why it can't be combined; empty when it can
    preview: RenderResult | None = None


def describe_source(
    engine: Engine,
    path: Path,
    max_width: int,
    max_height: int,
    password: str | None = None,
) -> SourceInfo:
    """Page count and a first-page preview of a combine input, never raising for bad files.

    The caller holds the engine lock. Documents are opened and closed inside the call.
    """
    if not path.is_file():
        return SourceInfo(error="file not found")
    try:
        head = read_head(path)
    except OSError:
        return SourceInfo(error="this file can't be read")
    # The same check merge runs (check_source_kind), so the preview refuses what merge refuses,
    # including content of no known kind (issue #1096).
    mismatch = kind_mismatch(path, head)
    if mismatch is not None:
        return SourceInfo(error=f"this file is {mismatch}")
    if is_image(path):
        doc = engine.new_document()
        try:
            doc.insert_image_page(0, path.read_bytes())
            preview = render_fitted(doc.page(0), max_width, max_height)
        except (EngineError, OSError, ValueError):
            return SourceInfo(error="this image can't be read")
        finally:
            doc.close()
        return SourceInfo(page_count=1, preview=preview)
    try:
        pdf = engine.open(path, password)
    except PasswordRequired:
        return SourceInfo(locked=True)
    except (EngineError, OSError) as exc:
        return SourceInfo(error=str(exc))
    try:
        count = pdf.page_count
        if count == 0:
            return SourceInfo(error="the document has no pages")
        try:
            preview = render_fitted(pdf.page(0), max_width, max_height)
        except EngineError:
            preview = None
        return SourceInfo(page_count=count, preview=preview)
    finally:
        pdf.close()


def _shift(items: list[OutlineItem], offset: int, keep: dict[int, int]) -> list[OutlineItem]:
    """Outline copy with destinations remapped (``keep``: old page -> new page); items whose
    page was left out are dropped, their children kept.

    Iterative: a source can nest OUTLINE_MAX_DEPTH levels, which one recursive call per level
    would not survive on top of the caller's stack.
    """
    out: list[OutlineItem] = []
    # Each frame copies one list of siblings into its target list, in order.
    stack: list[tuple[Iterator[OutlineItem], list[OutlineItem]]] = [(iter(items), out)]
    while stack:
        siblings, target = stack[-1]
        item = next(siblings, None)
        if item is None:
            stack.pop()
            continue
        if item.dest is not None and item.dest.page_index not in keep:
            # Dropped: its children take its place in the target list.
            stack.append((iter(item.children), target))
            continue
        new = copy.copy(item)
        if item.dest is not None:
            new.dest = Destination(
                keep[item.dest.page_index] + offset, item.dest.point, item.dest.zoom
            )
        new.children = []
        target.append(new)
        stack.append((iter(item.children), new.children))
    return out


def merge(
    engine: Engine,
    sources: Sequence[MergeSource],
    bookmarks: bool = True,
    token: CancelToken | None = None,
    progress: ProgressFn = no_progress,
    *,
    check: SourceCheck | None = None,
) -> Document:
    """A new document with the chosen pages of every source, in order.

    PDFs keep their annotations, links and (remapped) bookmarks; images become one page each.
    With ``bookmarks``, each source gets a top-level bookmark holding its own outline.

    ``check`` runs once per source before any of its pages are copied: with the source's document
    for a PDF, with ``None`` for an image, which also gets the bytes that will be inserted. A
    caller with a file policy checks that document, not an earlier open of the same path. The
    document is valid only during the call; merge closes it.
    """
    out = engine.new_document()
    outline: list[OutlineItem] = []
    try:
        for n, source in enumerate(sources):
            if token is not None:
                token.check()
            start = out.page_count
            if is_image(source.path):
                picture = source.path.read_bytes()
                check_source_kind(n, source.path, picture)
                if check is not None:
                    check(source, None, picture)
                out.insert_image_page(start, picture)
                if bookmarks:
                    outline.append(OutlineItem(source.path.stem, dest=Destination(start)))
            else:
                check_source_kind(n, source.path, read_head(source.path))
                try:
                    doc = engine.open(source.path, source.password)
                except PasswordRequired as exc:
                    raise SourceLockedError(n) from exc
                try:
                    if check is not None:
                        check(source, doc, None)
                    pages = (
                        list(range(doc.page_count)) if source.pages is None else list(source.pages)
                    )
                    # Checked before any copy: an empty choice would leave a bookmark pointing at
                    # the next source, and an index past the end would fail deep in the engine.
                    if source.pages is not None and (
                        not pages or any(not 0 <= p < doc.page_count for p in pages)
                    ):
                        raise SourcePagesError(n, doc.page_count)
                    # The bookmarks are built before any page is copied: the stem item adds a level
                    # above the source's own, so a source at the limit cannot be nested under it.
                    # The refusal comes before insert_pages, and the merge closes out on it.
                    if bookmarks:
                        keep = {p: i for i, p in reversed(list(enumerate(pages)))}
                        stem = OutlineItem(
                            source.path.stem,
                            dest=Destination(start),
                            children=_shift(doc.outline(), start, keep),
                        )
                        if max(level for level, _ in stem.walk()) > OUTLINE_MAX_DEPTH:
                            raise OutlineSetTooDeep(
                                f"source {n + 1} has bookmarks nested too deep to merge with them"
                            )
                        outline.append(stem)
                    out.insert_pages(doc, pages, start)
                finally:
                    doc.close()
            progress(n + 1, len(sources))
        if bookmarks and outline:
            out.set_outline(outline)
    except Exception:
        out.close()
        raise
    return out


class SplitMode(Enum):
    EVERY_N_PAGES = "pages"
    RANGES = "ranges"
    TOP_BOOKMARKS = "bookmarks"
    MAX_SIZE = "size"


@dataclass
class SplitPlan:
    groups: list[list[int]] = field(default_factory=list)
    names: list[str] = field(default_factory=list)  # suggested file-name suffixes


def plan_split(
    doc: Document,
    mode: SplitMode,
    pages_per_file: int = 1,
    ranges: Sequence[Sequence[int]] = (),
    max_bytes: int = 0,
    size_of: Callable[[list[int]], int] | None = None,
) -> SplitPlan:
    count = doc.page_count
    plan = SplitPlan()
    if mode is SplitMode.EVERY_N_PAGES:
        n = max(1, pages_per_file)
        for start in range(0, count, n):
            plan.groups.append(list(range(start, min(count, start + n))))
    elif mode is SplitMode.RANGES:
        plan.groups = [list(r) for r in ranges if r]
    elif mode is SplitMode.TOP_BOOKMARKS:
        starts = sorted({i.dest.page_index for i in doc.outline() if i.dest is not None})
        titles = {i.dest.page_index: i.title for i in reversed(doc.outline()) if i.dest is not None}
        if not starts or starts[0] != 0:
            starts = [0, *starts]
        for a, b in zip(starts, [*starts[1:], count], strict=True):
            if b > a:
                plan.groups.append(list(range(a, b)))
                plan.names.append(titles.get(a, ""))
    elif mode is SplitMode.MAX_SIZE:
        if max_bytes <= 0 or size_of is None:
            raise ValueError("splitting by size needs a size limit")
        plan.groups = _groups_by_size(count, max_bytes, size_of)
    if not plan.names:
        width = max(1, int(math.log10(max(1, len(plan.groups)))) + 1)
        plan.names = [f"part{i + 1:0{width}d}" for i in range(len(plan.groups))]
    return plan


def _groups_by_size(
    count: int, max_bytes: int, size_of: Callable[[list[int]], int]
) -> list[list[int]]:
    """Greedy groups of consecutive pages under ``max_bytes`` each.

    Each group's end is found by doubling then binary search, so measuring (which writes a
    temporary document) happens O(log n) times per group instead of once per page. A single
    page larger than the limit still gets a group of its own.
    """
    groups: list[list[int]] = []
    start = 0
    while start < count:

        def fits(end: int, start: int = start) -> bool:
            return size_of(list(range(start, end))) <= max_bytes

        good, step = start + 1, 1  # [start, good) is known to be acceptable
        while good + step <= count and fits(good + step):
            good += step
            step *= 2
        bad = min(count + 1, good + step)  # first end known (or assumed) to be too big
        while bad - good > 1:
            mid = (good + bad) // 2
            if mid <= count and fits(mid):
                good = mid
            else:
                bad = mid
        groups.append(list(range(start, good)))
        start = good
    return groups


def extract(engine: Engine, doc: Document, pages: Sequence[int]) -> Document:
    """A new document with copies of ``pages`` (annotations and links included)."""
    out = engine.new_document()
    out.insert_pages(doc, list(pages), 0)
    return out


def subset_size(engine: Engine, doc: Document, pages: list[int]) -> int:
    part = extract(engine, doc, pages)
    try:
        return len(part.to_bytes())
    finally:
        part.close()


def safe_name(text: str) -> str:
    keep = "".join(c if c.isalnum() or c in " -_." else "_" for c in text).strip()
    return keep[:80] or "part"


def part_names(plan: SplitPlan, stem: str) -> list[str]:
    """File names of the parts, in plan order: "<stem>_<name>.pdf", unique (case-insensitive).

    One rule for the desktop, the web job's ZIP and the web preview, so the preview shows the
    names the user gets. A part with no name is "<stem>_<n>.pdf"; a name used before gets " (2)",
    " (3)"... because two parts with one name would overwrite each other on disk (and twice in a
    ZIP). The comparison ignores case, as Windows and macOS file systems do.
    """
    names: list[str] = []
    taken: set[str] = set()
    for n in range(len(plan.groups)):
        name = plan.names[n] if n < len(plan.names) else ""
        base = f"{stem}_{safe_name(name) if name else n + 1}"
        candidate, k = base, 1
        while candidate.casefold() in taken:
            k += 1
            candidate = f"{base} ({k})"
        taken.add(candidate.casefold())
        names.append(f"{candidate}.pdf")
    return names


def write_split(
    engine: Engine,
    doc: Document,
    plan: SplitPlan,
    folder: Path,
    stem: str,
    token: CancelToken | None = None,
    progress: ProgressFn = no_progress,
) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    names = part_names(plan, stem)
    for n, (group, file_name) in enumerate(zip(plan.groups, names, strict=True)):
        if token is not None:
            token.check()
        target = folder / file_name
        part = extract(engine, doc, group)
        try:
            written.append(part.save(target))
        finally:
            part.close()
        progress(n + 1, len(plan.groups))
    return written
