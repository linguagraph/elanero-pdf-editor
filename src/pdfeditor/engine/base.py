"""Engine-neutral interfaces every PDF backend implements.

Everything above the engine layer depends only on these Protocols and on ``pdfeditor.model``.
Backends advertise optional features through :class:`Capabilities`; callers must check a flag
before using the matching optional method.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Protocol, runtime_checkable

from pdfeditor.model.annotations import AnnotationModel, AnnotationType
from pdfeditor.model.color import Color
from pdfeditor.model.forms import FormFieldInfo
from pdfeditor.model.geometry import Matrix, Quad, Rect
from pdfeditor.model.metadata import (
    DocumentInfo,
    EmbeddedFile,
    FontInfo,
    ImageInfo,
    LayerInfo,
    Metadata,
    SecuritySettings,
    SpaceUsage,
)
from pdfeditor.model.objects import FontChoice, PageObject, ShapeSpec, TextStyle
from pdfeditor.model.outline import Link, OutlineItem
from pdfeditor.model.pages import ImageStamp, MarkKind, PageLabelRule, PageMark, TextStamp
from pdfeditor.model.redaction import RedactOptions, SanitizeOptions
from pdfeditor.model.scan import ScanCleanup, ScanInfo, ScanTextPlan
from pdfeditor.model.structure import AccessibilitySettings, StructNode
from pdfeditor.model.text import TableData, TextPage


class EngineError(Exception):
    """Base class for engine failures."""


class OpenError(EngineError):
    """The file couldn't be opened (not a PDF, unrecoverable damage, missing file)."""


class PasswordRequired(OpenError):
    """The document is encrypted and no (or a wrong) password was supplied."""


# The most characters one page's text may hold (design issue-1026 2.1, decision D3). Building a
# page's text costs about 8 microseconds and 650 bytes a character, all under the engine lock, so
# a hostile page of millions of characters would hold the lock for seconds and exhaust memory. A
# dense A4 page holds 3,000 to 4,000; this is about 60 of those. One constant for desktop, MCP and
# web: a page that passes always fits one MCP handle's text cache.
MAX_PAGE_TEXT_CHARS = 250_000


class TextTooLarge(EngineError):
    """A page's text is longer than MAX_PAGE_TEXT_CHARS, so the engine refuses to build it.

    Refused rather than truncated: a cut prefix looks complete to a caller that does not check, and
    find-sensitive or redaction verification would silently miss text on that page.
    """

    def __init__(self, page_index: int, chars: int, limit: int) -> None:
        super().__init__(
            f"page {page_index + 1} has too much text ({chars} characters; the limit is {limit})"
        )
        self.page_index = page_index
        self.chars = chars
        self.limit = limit


# The deepest outline a file may have. MuPDF loads an outline recursively in C, and a deep enough
# one overflows the stack and ends the process, which takes every open document with it (design
# m6-followups 2.1). The crash starts near 10,500 levels on Windows; real outlines are a few deep.
# Services read it too: a merge that nests a source under its own item must stay within it.
OUTLINE_MAX_DEPTH = 1000


class OutlineTooDeep(OpenError):
    """The outline is nested deeper than the engine will open (design m6-followups 2.1).

    MuPDF loads an outline recursively, and a deep enough one ends the process with a stack
    overflow that no exception can catch, so the file is refused before it is loaded.
    """


class OutlineSetTooDeep(EngineError):
    """An outline to write is nested deeper than OutlineTooDeep lets a saved file keep.

    Raised before any change, so the document is unchanged. It is not an OpenError: nothing was
    opened, and the caller's outline is what is too deep.
    """


class SaveError(EngineError):
    """Saving failed; the original file is untouched."""


class UnsupportedFeature(EngineError):
    """The active engine doesn't implement this optional capability."""


@dataclass(frozen=True, slots=True)
class Capabilities:
    render: bool = True
    text_extraction: bool = True
    search: bool = True
    incremental_save: bool = False
    annotations_read: bool = False
    annotations_write: bool = False
    annotations_flatten: bool = False
    outline_write: bool = False
    metadata_write: bool = False
    xmp: bool = False
    layers: bool = False
    attachments_write: bool = False  # add and remove embedded files (W7.9 A1)
    page_ops: bool = False  # insert/delete/reorder/rotate/crop/labels/stamps
    page_marks: bool = False  # find, update and remove headers/watermarks/... added as marks
    content_edit: bool = False
    redact: bool = False
    ocr: bool = False
    export: bool = False  # tables, image areas, image/font extraction
    encrypt: bool = False
    structure: bool = False  # read/edit tags and accessibility settings
    auto_tag: bool = False  # tag untagged documents from layout analysis (experimental)
    optimize: bool = False
    html_layout: bool = False  # html_to_pdf: lay out HTML/CSS into a finished PDF


@dataclass(frozen=True, slots=True)
class PageBoxes:
    media: Rect
    crop: Rect
    trim: Rect | None = None
    bleed: Rect | None = None
    art: Rect | None = None


class ColorMode(Enum):
    RGB = "rgb"
    RGBA = "rgba"
    GRAY = "gray"


@dataclass(frozen=True, slots=True)
class RenderRequest:
    """``matrix`` maps page space (incl. rotation) to pixels; ``clip`` is in page space."""

    matrix: Matrix = field(default_factory=Matrix.identity)
    clip: Rect | None = None
    color: ColorMode = ColorMode.RGBA
    annotations: bool = True


@dataclass(frozen=True, slots=True)
class RenderResult:
    width: int
    height: int
    stride: int
    color: ColorMode
    samples: bytes

    @property
    def channels(self) -> int:
        return {ColorMode.RGB: 3, ColorMode.RGBA: 4, ColorMode.GRAY: 1}[self.color]


@dataclass(frozen=True, slots=True)
class SaveOptions:
    incremental: bool = False
    garbage: int = 3  # 0 = keep unused objects ... 4 = also merge duplicate streams
    deflate: bool = True
    object_streams: bool = False
    clean_content: bool = False
    decrypt: bool = False  # write without encryption (export pipelines; never for snapshots)
    # False keeps the file's current encryption rather than the pending security change. Undo
    # snapshots and recovery files need it: they reopen with the password the document holds now.
    apply_security: bool = True
    # Subset fonts this app embedded while editing (never on an incremental save, which must
    # keep a signature's byte range intact). Doesn't affect fonts already in the document.
    subset_fonts: bool = True


@dataclass(frozen=True, slots=True)
class OptimizeOptions:
    """In-place size reductions (``capabilities.optimize``); unused objects, duplicates and
    compression are handled when saving (``SaveOptions(garbage=4, object_streams=True)``)."""

    image_dpi: int | None = 150  # None: keep image resolution
    downsample_above: float = 1.3  # only images shown above image_dpi * this are downsampled
    jpeg_quality: int = 75  # photos are recompressed as JPEG at this quality
    grayscale: bool = False
    subset_fonts: bool = True
    remove_thumbnails: bool = True
    remove_metadata: bool = False  # document info and XMP


@runtime_checkable
class Page(Protocol):
    """One page. Every coordinate a Page returns (text, search hits, links, annotations) is in
    the *visible* page space: the rotated, CropBox-relative space that ``rect`` describes and
    ``render`` draws, with the origin at the top-left.

    Changing a page never changes another page, even when the file has the two share content
    streams, resources or annotations (backends copy what is shared before writing).
    """

    @property
    def index(self) -> int: ...

    @property
    def rect(self) -> Rect:
        """Visible page rectangle (CropBox with /Rotate applied), origin at (0, 0)."""
        ...

    @property
    def rotation(self) -> int: ...

    @property
    def boxes(self) -> PageBoxes: ...

    @property
    def revision(self) -> int:
        """Changes on every mutation of this page; used to invalidate render caches.

        Must be pure bookkeeping (no engine calls): the GUI thread reads it without the session
        lock while a worker may be rendering.
        """
        ...

    def to_svg(self) -> str:
        """The page (with annotations) as SVG in visible space, text as outlines: a vector
        form for printing."""
        ...

    def render(self, request: RenderRequest) -> RenderResult: ...

    def text_page(self, with_chars: bool = True) -> TextPage:
        """The page's text. Raises :class:`TextTooLarge` when its plain text is longer than
        :data:`MAX_PAGE_TEXT_CHARS`, before the text is built."""
        ...

    def search(self, needle: str, case_sensitive: bool = False) -> list[Quad]:
        """Plain-text search on this page; regex/whole-word are done by the search service."""
        ...

    def links(self) -> list[Link]: ...

    def form_fields(self) -> list[FormFieldInfo]:
        """The form widgets of this page only, read only, in the order
        ``Document.form_fields()`` gives them. A caller that lists a whole document reads one
        page per engine lock window through this, not the whole document in one window."""
        ...

    def annotations(
        self,
        *,
        start: int = 0,
        limit: int | None = None,
        types: frozenset[AnnotationType] | None = None,
    ) -> list[AnnotationModel]:
        """Every annotation on the page, each with a non-empty ``name``.

        Names are distinct within the page and stable while the document stays open: reading the
        page twice gives the same names, and a name addresses one annotation for every later
        call (update, delete, ...). An annotation without a /NM gets an engine-made name, so
        comments from other applications are addressable too. Names may change after a save and
        reopen, when the engine renumbers objects.

        ``types`` keeps only annotations of those types. ``start`` (at least 0) and ``limit`` (at
        least 0, or ``None`` for no limit) count into the kept list, so the call equals
        ``[a for a in annotations() if types is None or a.type in types][start:][:limit]``.
        A ranged call converts only its own slice, so a list can be read in windows.
        """
        ...

    @property
    def pdf_matrix(self) -> Matrix:
        """Maps visible page space to PDF user space (points, origin bottom-left, unrotated).

        Needed for exchange formats such as XFDF that use raw PDF coordinates.
        """
        ...

    # Optional (``capabilities.annotations_write``). Annotations are identified by ``id``
    # (engine object id) with ``name`` (/NM) as a stable fallback that survives delete + re-add.
    def add_annotation(self, model: AnnotationModel) -> AnnotationModel:
        """Create an annotation; returns it as stored (with ``id`` and ``name`` filled in)."""
        ...

    def update_annotation(self, model: AnnotationModel) -> AnnotationModel:
        """Overwrite geometry and properties of the annotation ``model`` identifies."""
        ...

    def delete_annotation(self, annot_id: int | None, name: str = "") -> None: ...

    def current_annotation_name(self, name: str) -> str:
        """The name an annotation known by ``name`` has now.

        Usually ``name`` itself. When ``add`` replaced a synthetic name with a real /NM (the
        annotation was re-created, e.g. by an undo), this maps the old name to the new one for
        as long as the document stays open, so a command that kept the old name still finds it.
        """
        ...

    def annotation_order(self) -> list[int]:
        """Annotation ids in drawing order (last = on top)."""
        ...

    def set_annotation_order(self, ids: Sequence[int]) -> None: ...

    def flatten_annotations(self, ids: Sequence[int] | None = None) -> int:
        """Burn annotations (all, or ``ids``) into the page content; returns how many."""
        ...

    # Optional (``capabilities.page_ops``); visible-space geometry as everywhere else.
    def set_rotation(self, degrees: int) -> None:
        """Set the page's own /Rotate (persistent, unlike view rotation)."""
        ...

    def set_crop(self, rect: Rect) -> None:
        """Crop the page to ``rect`` (current visible space)."""
        ...

    def stamp_text(self, stamp: TextStamp) -> None: ...

    def stamp_image(self, stamp: ImageStamp) -> None: ...

    def fill_background(
        self, color: Color, opacity: float = 1.0, mark: MarkKind | None = None
    ) -> None: ...

    # Optional (``capabilities.page_marks``). Stamps with a ``mark`` are tagged as that kind of
    # page artifact (backends without the capability draw them untagged).
    def page_marks(self) -> list[PageMark]:
        """The kinds of marks on this page: the app's own, with the settings stored by
        :meth:`set_mark_settings`, and other tools' (Acrobat's) as ``foreign``."""
        ...

    def remove_marks(self, kinds: Collection[MarkKind]) -> int:
        """Delete every mark of ``kinds`` (and its stored settings), leaving the rest of the
        content alone. Returns the number of marked sections removed."""
        ...

    def set_mark_settings(self, kind: MarkKind, settings: str) -> None:
        """Store ``settings`` (opaque text; "" clears it) with the page's ``kind`` marks."""
        ...

    # Optional (``capabilities.content_edit``). Object keys are valid for one page revision.
    def content_objects(self) -> list[PageObject]:
        """Editable content: text blocks, images, form XObjects and vector paths."""
        ...

    def delete_objects(self, keys: Sequence[str]) -> None: ...

    def transform_objects(self, keys: Sequence[str], matrix: Matrix) -> None:
        """Move/resize objects by ``matrix`` (visible page space). Text blocks are re-typeset
        at their new place with their own style."""
        ...

    def replace_text(
        self, key: str, text: str, style: TextStyle | None = None
    ) -> FontChoice | None:
        """Replace a text block's content (empty text deletes it). Returns the font used."""
        ...

    def add_text(self, rect: Rect, text: str, style: TextStyle) -> FontChoice: ...

    def add_shape(self, spec: ShapeSpec) -> None: ...

    def image_data(self, key: str) -> tuple[bytes, str]:
        """Encoded image bytes and file extension ("png", "jpeg", ...)."""
        ...

    def is_inline_image(self, key: str) -> bool:
        """True for a picture stored in the content stream (BI ... EI), which has no XObject."""
        ...

    def replace_image(self, key: str, data: bytes) -> None: ...

    def font_program(self, name: str) -> bytes | None:
        """The embedded font program behind a text style's font name (for an editing preview
        that looks like the page); None if the font isn't embedded."""
        ...

    # Optional (``capabilities.ocr``). Two steps so recognition can run in a background job.
    def ocr_text_layer(
        self,
        language: str,
        dpi: int,
        tessdata: Path,
        preprocess: bool = False,
        deskew: bool = False,
    ) -> bytes:
        """Recognize the page and return an invisible-text layer (read-only; slow).
        ``deskew`` straightens the image for recognition only; the layer still lines up with
        the page as scanned."""
        ...

    def add_text_layer(self, layer: bytes) -> None:
        """Overlay a layer from :meth:`ocr_text_layer` so the page becomes searchable."""
        ...

    def scan_info(self) -> ScanInfo:
        """How much of the page is one image, and how much visible and invisible text it has
        (to find scans that still need OCR, or whose OCR text is only searchable)."""
        ...

    def scan_text_plan(self, layer: bytes | None, cleanup: ScanCleanup) -> ScanTextPlan | None:
        """Work out how to make recognized text on a scanned page visible and editable
        (read-only; slow). ``layer`` is a fresh :meth:`ocr_text_layer` result, to be added with
        :meth:`add_text_layer` before the plan is applied; None uses the page's own invisible
        text. None when the page isn't a scan or has no recognized text to place."""
        ...

    def apply_scan_text_plan(self, plan: ScanTextPlan) -> None:
        """Replace the invisible text under the plan's lines with real text, and clean up
        the scan images it lists."""
        ...

    # Optional (``capabilities.export``).
    def find_tables(self) -> list[TableData]:
        """Tables detected from ruling lines and text alignment (visible page space)."""
        ...

    def image_areas(self) -> list[Rect]:
        """Where images are shown on the page, in drawing order (visible page space)."""
        ...

    # Optional (``capabilities.redact``). Marks are REDACT annotations (add_annotation).
    def apply_redactions(self, ids: Sequence[int] | None, options: RedactOptions) -> int:
        """Permanently remove content under redaction marks (all, or ``ids``). Returns the
        number of marks applied; the marks themselves are replaced by their fill boxes."""
        ...


@runtime_checkable
class Document(Protocol):
    @property
    def path(self) -> Path | None: ...

    @property
    def page_count(self) -> int: ...

    @property
    def is_dirty(self) -> bool: ...

    @property
    def is_repaired(self) -> bool:
        """True when the file needed repair when it was opened (a saved copy must not)."""
        ...

    def prepare_full_save(self, options: SaveOptions) -> None:
        """Do what :meth:`save` does before a full write, to the open document too: name the
        unnamed annotations and subset the fonts the app embedded. For a caller that writes the
        bytes itself (:meth:`to_bytes`), so the bytes match a saved file."""
        ...

    def page(self, index: int) -> Page:
        """Page handle. Like ``page_count`` and ``Page.revision``, this must not call into the
        engine, so it's safe without the session lock; every other method needs the lock."""
        ...

    def info(self) -> DocumentInfo: ...

    def metadata(self) -> Metadata: ...

    def set_metadata(self, meta: Metadata) -> None: ...

    def xmp(self) -> str: ...

    def set_xmp(self, xml: str) -> None: ...

    # Optional (``capabilities.encrypt``). Security changes take effect on the next full save.
    def pending_security(self) -> SecuritySettings | None:
        """Security to apply on the next save (None: keep the document's current security)."""
        ...

    def set_pending_security(self, settings: SecuritySettings | None) -> None: ...

    def has_owner_access(self) -> bool:
        """True when the document isn't encrypted or was unlocked with its owner password."""
        ...

    def form_fields(self) -> list[FormFieldInfo]:
        """Every form widget (name, type, value, read-only flag, page and rect), read only.

        The concatenation of ``Page.form_fields()`` over every page, in page order.
        Widgets are not in ``Page.annotations()``, so this is the only reader. It exists for
        agents and forms-safety checks: form values are document content, and listing them must
        never change the document (no Command, no edit counter)."""
        ...

    # Optional (``capabilities.structure``).
    def structure_tree(self) -> list[StructNode]:
        """The tag tree (children of the structure tree root); empty if untagged."""
        ...

    def set_struct_element(self, ref: int, type: str | None = None, alt: str | None = None) -> None:
        """Change a tag's type and/or alternate text ("" removes the alt text)."""
        ...

    def reorder_struct_children(self, parent: int | None, order: Sequence[int]) -> None:
        """Put the element children of ``parent`` (None: the root) in the given order."""
        ...

    # Optional (``capabilities.auto_tag``). Experimental.
    def auto_tag(self) -> dict[str, int]:
        """Tag an untagged document: wrap each paragraph and image in marked content and build
        a structure tree (Document -> H1..H3 / P / Figure, in reading order) with a ParentTree.
        Returns the number of elements created per type. Raises :class:`EngineError` if the
        document is already tagged or has nothing to tag."""
        ...

    def accessibility_settings(self) -> AccessibilitySettings: ...

    def set_accessibility_settings(self, settings: AccessibilitySettings) -> None: ...

    def unlock_owner(self, password: str) -> bool:
        """Check an owner password (without disturbing the open document if it's wrong) and,
        if it's right, gain owner access."""
        ...

    def outline(self) -> list[OutlineItem]: ...

    def set_outline(self, items: Sequence[OutlineItem]) -> None: ...

    def page_label(self, index: int) -> str: ...

    def page_labels(self) -> list[str]:
        """Every page's label in one read: ``[]`` when the document has no page labels, else
        exactly ``page_count`` strings, with ``""`` for a page whose rule yields nothing (style
        NONE and an empty prefix). Bulk, so a large document is not loaded page by page."""
        ...

    def embedded_files(self) -> list[EmbeddedFile]: ...

    def extract_embedded_file(self, name: str) -> bytes: ...

    # Optional (``capabilities.attachments_write``).
    def add_embedded_file(
        self, name: str, data: bytes, filename: str, description: str = ""
    ) -> None:
        """Embed ``data`` under the key ``name``. Raises EngineError when ``name`` is taken."""
        ...

    def remove_embedded_file(self, name: str) -> None:
        """Drop the embedded file ``name`` and its name-tree entry. Raises EngineError when it
        is not there. The bytes leave the saved file only through a full (garbage-collecting)
        save."""
        ...

    def layers(self) -> list[LayerInfo]:
        """Optional-content groups in UI order (empty if the document has none)."""
        ...

    def set_layer_visible(self, layer_id: int, visible: bool) -> None:
        """Change view visibility of a layer (does not make the document dirty)."""
        ...

    def fonts(self) -> list[FontInfo]: ...

    # Optional (``capabilities.export``).
    def extract_font(self, ref: int) -> tuple[str, bytes]:
        """An embedded font program as (file name with extension, bytes)."""
        ...

    def images(self) -> list[ImageInfo]: ...

    def extract_image(self, ref: int) -> tuple[bytes, str]:
        """Encoded image bytes and file extension ("png", "jpeg", ...)."""
        ...

    def save(self, path: Path | None = None, options: SaveOptions | None = None) -> Path:
        """Save safely (temp file + verify + atomic replace). ``path=None`` saves in place.

        After a successful save the document is bound to the saved path.

        A full save gives annotations without /NM a unique name, so every comment in the file is
        addressable by its name (issue #168). The names are set in the open document too, and
        earlier names still resolve to them. An incremental save adds no names, and ``to_bytes``
        (used for undo snapshots) never names anything.
        """
        ...

    def to_bytes(self, options: SaveOptions | None = None) -> bytes: ...

    def copy(self) -> Document:
        """An independent in-memory copy of the current state (same password, no path)."""
        ...

    # Optional (``capabilities.optimize``).
    def space_usage(self) -> SpaceUsage:
        """Where the bytes go, by category (for the current in-memory objects)."""
        ...

    def optimize(self, options: OptimizeOptions) -> None:
        """Downsample/recompress images, subset fonts, drop thumbnails/metadata (in place)."""
        ...

    # Optional (``capabilities.page_ops``). Bookmarks and links follow moved pages; bookmarks,
    # links, named destinations, the open action and form fields pointing at removed pages are
    # dropped; page-label rules are kept by page index.
    def select_pages(self, order: Sequence[int]) -> None:
        """Keep exactly ``order`` (reorder, delete, or duplicate by repeating an index).

        A repeated index yields an independent copy: editing one never changes the other.
        """
        ...

    def insert_blank_page(self, at: int, width: float, height: float) -> None: ...

    def insert_pages(self, source: Document, pages: Sequence[int], at: int) -> None:
        """Copy pages (with annotations and links) from another open document."""
        ...

    def insert_image_page(self, at: int, image: bytes) -> None: ...

    def page_label_rules(self) -> list[PageLabelRule]: ...

    def set_page_label_rules(self, rules: Sequence[PageLabelRule]) -> None: ...

    def sanitize(self, options: SanitizeOptions) -> list[str]:
        """Remove hidden or sensitive information; returns what was removed, for the report.
        Save with ``SaveOptions(garbage=4)`` afterwards so nothing stays in unused objects."""
        ...

    def can_save_incrementally(self) -> bool:
        """True if ``save(options=SaveOptions(incremental=True))`` to ``path`` can work."""
        ...

    def incremental_bytes(self, options: SaveOptions) -> bytes | None:
        """The file as one incremental update would leave it, as bytes: the original file's
        bytes followed by only the changes, so a signature's byte range stays valid.

        Returns None when there is no original to append to (unsigned documents). The same
        unchanged state returns the same bytes. After the one update has been written, a change
        makes a further in-place update impossible: SaveError (save as a new file instead).
        The file on disk and the document are not changed. The caller holds the engine lock.
        """
        ...

    def load_state(self, data: bytes) -> None:
        """Replace the whole document with a snapshot made by :meth:`to_bytes` (used by undo).

        Keeps ``path`` and the password. Afterwards the document may no longer be backed by its
        file, so incremental save may become unavailable.
        """
        ...

    def close(self) -> None: ...


PasswordCallback = Callable[[int], str | None]
"""Called with the attempt number (1, 2, ...); returns a password or ``None`` to give up."""


@runtime_checkable
class Engine(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def capabilities(self) -> Capabilities: ...

    def open(
        self, source: Path | bytes, password: str | PasswordCallback | None = None
    ) -> Document: ...

    def new_document(self) -> Document: ...

    def standard_font_program(self, base_font: str) -> bytes | None:
        """An embeddable program for a standard (base-14) font or a metric-compatible stand-in
        (Arial -> Helvetica, Times New Roman -> Times, Courier New -> Courier); None if there
        is none. Used to embed fonts a PDF only names (PDF/A)."""
        ...

    def html_to_pdf(self, html: str, css: str, page: Rect, margin: float) -> bytes:
        """Lay out ``html`` (styled by ``css``) on pages of size ``page``, inset by ``margin``
        points, and return the finished PDF. Text flows onto as many pages as it needs.

        Only needed when ``capabilities.html_layout`` is set. No engine object escapes: the
        result is plain bytes, and the caller holds the engine lock while this runs.
        """
        ...

    def text_width(self, text: str, font: str, size: float) -> float:
        """Width in points of ``text`` in a base-14 ``font`` (for aligning stamps)."""
        ...
