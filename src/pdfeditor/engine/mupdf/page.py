"""PyMuPDF implementation of :class:`pdfeditor.engine.base.Page`."""

from __future__ import annotations

import contextlib
import io
import logging
import weakref
from collections.abc import Collection, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pymupdf

from pdfeditor.engine.base import ColorMode, PageBoxes, RenderRequest, RenderResult
from pdfeditor.engine.mupdf import annots, content, forms, marks, ocr, pages, scan, space
from pdfeditor.engine.mupdf import convert as cv
from pdfeditor.engine.mupdf.textlimit import checked_textpage
from pdfeditor.model.annotations import (
    STANDARD_STAMPS,
    AnnotationModel,
    AnnotationType,
    ReviewState,
)
from pdfeditor.model.color import Color
from pdfeditor.model.forms import FormFieldInfo
from pdfeditor.model.geometry import Matrix, Point, Quad, Rect
from pdfeditor.model.objects import FontChoice, PageObject, ShapeSpec, TextStyle
from pdfeditor.model.outline import Destination, Link, LinkKind
from pdfeditor.model.pages import ImageStamp, MarkKind, PageMark, TextStamp
from pdfeditor.model.redaction import RedactOptions
from pdfeditor.model.scan import ScanCleanup, ScanInfo, ScanTextPlan
from pdfeditor.model.text import Block, Char, FontFlags, Line, Span, TableData, TextPage

if TYPE_CHECKING:
    from pdfeditor.engine.mupdf.document import MuDocument

_log = logging.getLogger(__name__)

_COLORSPACES = {
    ColorMode.RGB: (pymupdf.csRGB, False),
    ColorMode.RGBA: (pymupdf.csRGB, True),
    ColorMode.GRAY: (pymupdf.csGRAY, False),
}

_LINK_KINDS = {
    pymupdf.LINK_GOTO: LinkKind.GOTO,
    pymupdf.LINK_URI: LinkKind.URI,
    pymupdf.LINK_GOTOR: LinkKind.GOTO_REMOTE,
    pymupdf.LINK_LAUNCH: LinkKind.LAUNCH,
    pymupdf.LINK_NAMED: LinkKind.NAMED,
}

# A detected table in MuPDF's unrotated space: its box and its cell boxes, row by row.
_TableGrid = tuple[pymupdf.Rect, list[list[pymupdf.Rect | None]]]


class MuPage:
    def __init__(self, doc: MuDocument, index: int) -> None:
        self._doc = doc
        self._index = index
        self._fz_page: pymupdf.Page | None = None
        # (annotations flag) -> (revision, display list)
        self._display_lists: dict[bool, tuple[int, pymupdf.DisplayList]] = {}

    # -- internal ---------------------------------------------------------------------------
    @property
    def fz(self) -> pymupdf.Page:
        if self._fz_page is None:
            self._fz_page = self._doc.fz.load_page(self._index)
        self._doc.touch_page(self)
        return self._fz_page

    def invalidate(self) -> None:
        """Drop cached MuPDF objects after the page (or the whole document) changed.

        The MuPage and its revision stay, so a caller holding it reloads on its next access.
        """
        self._fz_page = None
        self._display_lists.clear()
        self._doc._loaded.pop(self, None)

    # MuPDF reports text, search hits, links and annotations in *unrotated* page space, while
    # rendering and ``rect`` use the visible (rotated) space. The Page contract says everything is
    # in visible space, so outputs pass through these helpers. Writes convert visible space in
    # engine/mupdf/space.py, which takes the page transform from MuPDF (PyMuPDF's
    # transformation_matrix drops the crop origin on rotated pages).
    def _vis_matrix(self) -> pymupdf.Matrix | None:
        page = self.fz
        return page.rotation_matrix if page.rotation else None

    def _vrect(self, r: Any, m: pymupdf.Matrix | None) -> Rect:
        return cv.rect(pymupdf.Rect(r) * m) if m is not None else cv.rect(r)

    def _vpoint(self, p: Any, m: pymupdf.Matrix | None) -> Point:
        return cv.point(pymupdf.Point(p) * m) if m is not None else cv.point(p)

    def _vquad(self, q: pymupdf.Quad, m: pymupdf.Matrix | None) -> Quad:
        return cv.quad(q * m) if m is not None else cv.quad(q)

    def _display_list(self, annots: bool) -> pymupdf.DisplayList:
        rev = self.revision
        self._doc.touch_page(self)
        cached = self._display_lists.get(annots)
        if cached is None or cached[0] != rev:
            cached = (rev, self.fz.get_displaylist(annots=annots))
            self._display_lists[annots] = cached
        return cached[1]

    # -- Page protocol ----------------------------------------------------------------------
    @property
    def index(self) -> int:
        return self._index

    @property
    def rect(self) -> Rect:
        return cv.rect(self.fz.rect)

    @property
    def rotation(self) -> int:
        return int(self.fz.rotation)

    @property
    def revision(self) -> int:
        return self._doc.page_revision(self._index)

    @property
    def boxes(self) -> PageBoxes:
        page = self.fz

        def optional(key: str, value: Any) -> Rect | None:
            return (
                cv.rect(value) if self._doc.fz.xref_get_key(page.xref, key)[0] != "null" else None
            )

        return PageBoxes(
            media=cv.rect(page.mediabox),
            crop=cv.rect(page.cropbox),
            trim=optional("TrimBox", page.trimbox),
            bleed=optional("BleedBox", page.bleedbox),
            art=optional("ArtBox", page.artbox),
        )

    def render(self, request: RenderRequest) -> RenderResult:
        cs, alpha = _COLORSPACES[request.color]
        clip = cv.to_fz_rect(request.clip) if request.clip is not None else None
        pix = self._display_list(request.annotations).get_pixmap(
            matrix=cv.to_fz_matrix(request.matrix), colorspace=cs, alpha=alpha, clip=clip
        )
        return RenderResult(
            width=pix.width,
            height=pix.height,
            stride=pix.stride,
            color=request.color,
            samples=bytes(pix.samples_mv),
        )

    def text_page(self, with_chars: bool = True) -> TextPage:
        mode = "rawdict" if with_chars else "dict"
        flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
        tp = checked_textpage(self.fz, flags)  # refuses an over-limit page before the expansion
        data = self.fz.get_text(mode, flags=flags, textpage=tp)
        m = self._vis_matrix()
        blocks: list[Block] = []
        for b in data["blocks"]:
            if b.get("type", 0) == 1:
                blocks.append(Block(bbox=self._vrect(b["bbox"], m), is_image=True))
                continue
            lines: list[Line] = []
            for ln in b.get("lines", []):
                spans: list[Span] = []
                for s in ln.get("spans", []):
                    chars = tuple(
                        Char(
                            ch["c"],
                            self._vrect(ch["bbox"], m),
                            self._vpoint(ch["origin"], m),
                            bool(ch.get("synthetic", False)),
                        )
                        for ch in s.get("chars", ())
                    )
                    text = s["text"] if "text" in s else "".join(ch.c for ch in chars)
                    spans.append(
                        Span(
                            text=text,
                            bbox=self._vrect(s["bbox"], m),
                            font=s["font"],
                            size=float(s["size"]),
                            color=Color.from_int(int(s["color"])),
                            flags=FontFlags(int(s["flags"]) & 0x1F),
                            origin=self._vpoint(s["origin"], m),
                            chars=chars,
                        )
                    )
                dx, dy = ln["dir"]
                if m is not None:
                    dx, dy = m.a * dx + m.c * dy, m.b * dx + m.d * dy
                lines.append(
                    Line(spans=tuple(spans), bbox=self._vrect(ln["bbox"], m), direction=(dx, dy))
                )
            blocks.append(Block(bbox=self._vrect(b["bbox"], m), lines=tuple(lines)))
        visible = self.fz.rect
        return TextPage(
            page_index=self._index,
            width=float(visible.width),
            height=float(visible.height),
            blocks=tuple(blocks),
        )

    def search(self, needle: str, case_sensitive: bool = False) -> list[Quad]:
        if not needle:
            return []
        quads = self.fz.search_for(needle, quads=True)
        if case_sensitive:
            # MuPDF matches case-insensitively; keep single-line hits whose text matches exactly.
            # Full regex / multi-line case-sensitive search lives in the search service.
            quads = [q for q in quads if needle in self.fz.get_textbox(q.rect)]
        m = self._vis_matrix()
        return [self._vquad(q, m) for q in quads]

    def links(self) -> list[Link]:
        out: list[Link] = []
        for ln in self.fz.get_links():
            kind = _LINK_KINDS.get(ln.get("kind", 0), LinkKind.OTHER)
            dest = None
            if kind is LinkKind.GOTO and ln.get("page", -1) >= 0:
                to = ln.get("to")
                target = int(ln["page"])
                dest = Destination(
                    page_index=target,
                    # MuPDF already reports link targets in the target page's visible space.
                    point=cv.point(to) if to is not None else None,
                    zoom=float(ln["zoom"]) if ln.get("zoom") else None,
                )
            out.append(
                Link(
                    # The "from" rect is already in visible space (the same as the text layer's
                    # boxes); converting it again turned a rect on a rotated page into garbage.
                    rect=cv.rect(ln["from"]),
                    kind=kind,
                    dest=dest,
                    uri=ln.get("uri", "") or "",
                    file=ln.get("file", "") or "",
                    named=str(ln.get("name", "") or ln.get("nameddest", "") or ""),
                )
            )
        return out

    @property
    def pdf_matrix(self) -> Matrix:
        fz = self.fz
        m = space.visible_to_pdf(fz)
        return Matrix(m.a, m.b, m.c, m.d, m.e, m.f)

    def add_annotation(self, model: AnnotationModel) -> AnnotationModel:
        self._doc.unshare_page(self._index)
        return annots.add(self, model)

    def update_annotation(self, model: AnnotationModel) -> AnnotationModel:
        self._doc.unshare_page(self._index)
        return annots.update(self, model)

    def delete_annotation(self, annot_id: int | None, name: str = "") -> None:
        self._doc.unshare_page(self._index)
        annots.delete(self, annot_id, name)

    def current_annotation_name(self, name: str) -> str:
        return annots.resolve_name(self, name)

    def annotation_order(self) -> list[int]:
        return annots.order(self)

    def set_annotation_order(self, ids: Sequence[int]) -> None:
        self._doc.unshare_page(self._index)
        annots.set_order(self, ids)

    def flatten_annotations(self, ids: Sequence[int] | None = None) -> int:
        self._doc.unshare_page(self._index)
        return annots.flatten(self, ids)

    def set_rotation(self, degrees: int) -> None:
        self._doc.unshare_page(self._index)
        pages.set_rotation(self, degrees)

    def set_crop(self, rect: Rect) -> None:
        self._doc.unshare_page(self._index)
        pages.set_crop(self, rect)

    def stamp_text(self, stamp: TextStamp) -> None:
        self._doc.unshare_page(self._index)
        pages.stamp_text(self, stamp)

    def stamp_image(self, stamp: ImageStamp) -> None:
        self._doc.unshare_page(self._index)
        pages.stamp_image(self, stamp)

    def fill_background(
        self, color: Color, opacity: float = 1.0, mark: MarkKind | None = None
    ) -> None:
        self._doc.unshare_page(self._index)
        pages.fill_background(self, color.rgb(), opacity, mark)

    def page_marks(self) -> list[PageMark]:
        return marks.page_marks(self)

    def remove_marks(self, kinds: Collection[MarkKind]) -> int:
        self._doc.unshare_page(self._index)
        return marks.remove_marks(self, kinds)

    def set_mark_settings(self, kind: MarkKind, settings: str) -> None:
        self._doc.unshare_page(self._index)
        marks.set_settings(self, kind, settings)

    def content_objects(self) -> list[PageObject]:
        return content.list_objects(self)

    def delete_objects(self, keys: Sequence[str]) -> None:
        self._doc.unshare_page(self._index)
        content.delete_objects(self, keys)

    def transform_objects(self, keys: Sequence[str], matrix: Matrix) -> None:
        self._doc.unshare_page(self._index)
        content.transform_objects(self, keys, matrix)

    def replace_text(
        self, key: str, text: str, style: TextStyle | None = None
    ) -> FontChoice | None:
        self._doc.unshare_page(self._index)
        return content.replace_text(self, key, text, style)

    def add_text(self, rect: Rect, text: str, style: TextStyle) -> FontChoice:
        self._doc.unshare_page(self._index)
        return content.insert_text(self, rect, text, style)

    def add_shape(self, spec: ShapeSpec) -> None:
        self._doc.unshare_page(self._index)
        content.add_shape(self, spec)

    def image_data(self, key: str) -> tuple[bytes, str]:
        return content.image_data(self, key)

    def is_inline_image(self, key: str) -> bool:
        return content.is_inline_image(self, key)

    def replace_image(self, key: str, data: bytes) -> None:
        # No unshare_page: the swap is global by design, and content.replace_image already
        # calls structure_changed(), which bumps the edit counter and drops the page caches.
        content.replace_image(self, key, data)

    def font_program(self, name: str) -> bytes | None:
        return content.font_program(self, name)

    def ocr_text_layer(
        self,
        language: str,
        dpi: int,
        tessdata: Path,
        preprocess: bool = False,
        deskew: bool = False,
    ) -> bytes:
        return ocr.text_layer(self, language, dpi, tessdata, preprocess, deskew)

    def add_text_layer(self, layer: bytes) -> None:
        self._doc.unshare_page(self._index)
        ocr.add_text_layer(self, layer)

    def scan_info(self) -> ScanInfo:
        return scan.info(self)

    def scan_text_plan(self, layer: bytes | None, cleanup: ScanCleanup) -> ScanTextPlan | None:
        return scan.text_plan(self, layer, cleanup)

    def apply_scan_text_plan(self, plan: ScanTextPlan) -> None:
        self._doc.unshare_page(self._index)
        scan.apply_plan(self, plan)

    def to_svg(self) -> str:
        return str(self.fz.get_svg_image(text_as_path=True))

    def find_tables(self) -> list[TableData]:
        # MuPDF prints a hint about an optional layout package; keep the console clean.
        m = self._vis_matrix()
        with contextlib.redirect_stdout(io.StringIO()):
            tables = self._find_tables_unrotated()
        # the finder and the cell text work in MuPDF's unrotated space; only the boxes shown to
        # the caller are converted to the visible (rotated) space
        return [
            TableData(
                self.index,
                self._vrect(bbox, m),
                tuple(
                    tuple(self._cell_text(c) if c is not None else None for c in row)
                    for row in rows
                ),
                tuple(
                    tuple(self._vrect(c, m) if c is not None else None for c in row) for row in rows
                ),
            )
            for bbox, rows in tables
        ]

    def _find_tables_unrotated(self) -> list[_TableGrid]:
        """Each table as (bbox, cell rows) in unrotated page space.

        MuPDF's table finder is reliable only on an upright page: on /Rotate 90 and 270 it finds
        nothing or a wrong grid, and on 180 it lists the rows and columns in reverse. So the page
        is copied and the copy is turned upright (its coordinates are the unrotated ones), and
        the finder runs on that copy.
        """
        page = self.fz
        if not page.rotation:
            found = page.find_tables()
            return [(t.bbox, [list(row.cells) for row in t.rows]) for t in found.tables]
        copy = pymupdf.open()
        try:
            copy.insert_pdf(page.parent, from_page=self.index, to_page=self.index)
            copy[0].set_rotation(0)
            found = copy[0].find_tables()
            return [
                (pymupdf.Rect(t.bbox), [list(row.cells) for row in t.rows]) for t in found.tables
            ]
        finally:
            copy.close()

    def _cell_text(self, cell: pymupdf.Rect) -> str:
        # Table.extract() splits numbers with separators ("1,440.00" came out as "1 440 00\n, .")
        # on PyMuPDF 2.1; the text inside the cell's own unrotated rectangle reads correctly.
        return str(self.fz.get_text("text", clip=cell)).strip()

    def image_areas(self) -> list[Rect]:
        m = self._vis_matrix()
        return [
            self._vrect(info["bbox"], m)
            for info in self.fz.get_image_info()
            if pymupdf.Rect(info["bbox"]).is_valid and not pymupdf.Rect(info["bbox"]).is_empty
        ]

    def apply_redactions(self, ids: Sequence[int] | None, options: RedactOptions) -> int:
        self._doc.unshare_page(self._index)
        return annots.apply_redactions(self, ids, options)

    def form_fields(self) -> list[FormFieldInfo]:
        return forms.page_form_fields(self.fz)

    def annotations(
        self,
        *,
        start: int = 0,
        limit: int | None = None,
        types: frozenset[AnnotationType] | None = None,
    ) -> list[AnnotationModel]:
        """One pass over the page's annotation list, as ``Page.annots()`` lists it but without its
        per-annotation lookup from the head (design 1025 1.5, quadratic). Links, popups and widgets
        are skipped, as ``annots()`` skips them. Only the kept annotations in
        ``[start, start + limit)`` are converted; the walk stops after the last one, and nothing
        is kept after the call."""
        if start < 0 or (limit is not None and limit < 0):
            raise ValueError("start and limit must be 0 or more")
        out: list[AnnotationModel] = []
        skipped = 0
        walk = self._annot_walk()
        while True:
            # Only the walk's own steps are guarded: an error in the caller's ``types`` filter
            # must reach the caller, not start a second read.
            try:
                annot = next(walk, None)
            except Exception:
                _log.debug("annotation walk failed; reading with annots()", exc_info=True)
                return self._annots_fallback(start=start, limit=limit, types=types)
            if annot is None:
                return out
            kind = annot.type
            if kind[0] in _ANNOT_LIST_SKIP:
                continue
            if types is not None and AnnotationType.from_pdf_name(kind[1]) not in types:
                continue
            if skipped < start:
                skipped += 1
                continue
            if limit is not None and len(out) >= limit:
                return out
            out.append(self._annot_model(annot))

    def _annots_fallback(
        self, *, start: int, limit: int | None, types: frozenset[AnnotationType] | None
    ) -> list[AnnotationModel]:
        """The same selection as ``annotations()``, read with ``Page.annots()``: one lookup from
        the head per annotation (quadratic), which the walk replaced. Used only when the walk
        raises."""
        out: list[AnnotationModel] = []
        skipped = 0
        for annot in self.fz.annots():
            kind = annot.type
            if kind[0] in _ANNOT_LIST_SKIP:
                continue
            if types is not None and AnnotationType.from_pdf_name(kind[1]) not in types:
                continue
            if skipped < start:
                skipped += 1
                continue
            if limit is not None and len(out) >= limit:
                break
            out.append(self._annot_model(annot))
        return out

    def _annot_walk(self) -> Iterator[pymupdf.Annot]:
        """Each annotation of the page in list order, one step at a time with the low-level
        ``pdf_next_annot``. ``Annot.next`` is not used: it does not set the parent as a weak
        reference, so the page and its annotations form a cycle that keeps the document open
        until a collection, and a later save cannot replace the file on Windows. Widgets and
        popups are not in this list on PyMuPDF 2.3 (the walk test compares it with ``annots()``)."""
        annot: pymupdf.Annot | None = self.fz.first_annot
        while annot is not None:
            yield annot
            raw = pymupdf.mupdf.pdf_next_annot(annot.this)
            if not raw.m_internal:
                return
            nxt = pymupdf.Annot(raw)
            nxt.thisown = True
            nxt.parent = weakref.proxy(self.fz)
            annot = nxt

    def _annot_model(self, annot: pymupdf.Annot) -> AnnotationModel:
        atype = AnnotationType.from_pdf_name(annot.type[1])
        info = annot.info
        colors = annot.colors or {}
        border = annot.border or {}
        m = self._vis_matrix()
        raw = annot.vertices or []
        vertices: list[Point] = []
        quads: tuple[Quad, ...] = ()
        ink: tuple[tuple[Point, ...], ...] = ()
        if atype is AnnotationType.INK:
            ink = tuple(tuple(self._vpoint(p, m) for p in stroke) for stroke in raw)
        elif atype.is_markup or atype is AnnotationType.REDACT:
            # A REDACT mark's corners are its /QuadPoints (one quad per line of a text mark).
            pts = [self._vpoint(v, m) for v in raw]
            quads = tuple(Quad(*pts[i : i + 4]) for i in range(0, len(pts) - 3, 4))
        else:
            vertices = [self._vpoint(v, m) for v in raw]
        state_key = self._doc.fz.xref_get_key(annot.xref, "State")
        state = ReviewState.NONE
        if state_key[0] in ("name", "string"):  # spec says text string; some writers use names
            try:
                state = ReviewState(state_key[1].lstrip("/"))
            except ValueError:
                state = ReviewState.NONE
        ends = annot.line_ends or (0, 0)
        line_endings = (_line_end_name(ends[0]), _line_end_name(ends[1]))
        # annot.rect is read only as a fallback: on PyMuPDF 2.3 it warns for vertex types.
        stored = None
        if atype in _STORED_RECT_TYPES:
            stored = annots.stored_rect(self._doc.fz, self.fz, annot.xref)
        rect = stored if stored is not None else annot.rect
        text_color = None
        if atype in (AnnotationType.FREE_TEXT, AnnotationType.REDACT):
            # A redaction mark's overlay text colour is the fill colour of its /DA string.
            text_color = _freetext_color(self._doc.fz.xref_get_key(annot.xref, "DA")[1])
        if atype is AnnotationType.FREE_TEXT:
            box = annots.callout_box(self._doc.fz, self.fz, annot)
            if box is not None and len(vertices) >= 2:
                rect = box
                line_endings = (annots.callout_ending(self._doc.fz, annot.xref), "None")
            else:
                vertices = []
        image = None
        if atype is AnnotationType.STAMP and info.get("name", "") not in STANDARD_STAMPS:
            image = annots.stamp_image(self._doc.fz, annot.xref)
        file_name, file_data = "", None
        if atype is AnnotationType.FILE_ATTACHMENT:
            try:
                file_name = str(annot.file_info.get("filename") or "")
                file_data = bytes(annot.get_file())
            except Exception:  # damaged attachment: keep the annotation readable
                file_name, file_data = "", None
        return AnnotationModel(
            type=atype,
            page_index=self._index,
            rect=self._vrect(rect, m),
            id=annot.xref,
            name=info.get("id") or annots.synthetic_name(annot.xref),
            contents=info.get("content", ""),
            author=info.get("title", ""),
            subject=info.get("subject", ""),
            created=cv.parse_pdf_date(info.get("creationDate")),
            modified=cv.parse_pdf_date(info.get("modDate")),
            color=cv.color(colors.get("stroke")),
            fill=cv.color(colors.get("fill")),
            opacity=float(annot.opacity)
            if annot.opacity is not None and annot.opacity >= 0
            else 1.0,
            border_width=_border_width(border.get("width")),
            dashes=tuple(float(d) for d in border.get("dashes", ()) or ()),
            quads=quads,
            ink=ink,
            vertices=tuple(vertices),
            line_endings=line_endings,
            text_color=text_color,
            icon=info.get("name", ""),
            in_reply_to=annot.irt_xref or None,
            state=state,
            flags=int(annot.flags),
            locked=bool(annot.flags & pymupdf.PDF_ANNOT_IS_LOCKED),
            file_name=file_name,
            file_data=file_data,
            overlay_text=_overlay_text(self._doc.fz, annot.xref)
            if atype is AnnotationType.REDACT
            else "",
            image=image,
        )


# The types ``Page.annots()`` leaves out: links, popups and widgets (forms have their own reader).
_ANNOT_LIST_SKIP = frozenset(
    {pymupdf.PDF_ANNOT_LINK, pymupdf.PDF_ANNOT_POPUP, pymupdf.PDF_ANNOT_WIDGET}
)

# Types whose read-back is the stored /Rect (``annots.stored_rect``), not ``annot.rect``. Squares
# and circles are written with /Rect exactly; the vertex types have /Rect derived by MuPDF, and
# reading it directly keeps 2.3 from warning on every read. A Text note reads its stored box
# (on 2.2 it read the 16 pt icon, so existing Text boxes change size on the next edit). Other box
# types are written with set_rect(), which matches ``annot.rect`` on both versions, so they stay
# on ``annot.rect``.
_STORED_RECT_TYPES = frozenset(
    {
        AnnotationType.TEXT,
        AnnotationType.SQUARE,
        AnnotationType.CIRCLE,
        AnnotationType.LINE,
        AnnotationType.POLYGON,
        AnnotationType.POLYLINE,
        AnnotationType.INK,
        AnnotationType.HIGHLIGHT,
        AnnotationType.UNDERLINE,
        AnnotationType.SQUIGGLY,
        AnnotationType.STRIKEOUT,
        AnnotationType.REDACT,
    }
)
_LINE_END_NAMES = {
    pymupdf.PDF_ANNOT_LE_NONE: "None",
    pymupdf.PDF_ANNOT_LE_SQUARE: "Square",
    pymupdf.PDF_ANNOT_LE_CIRCLE: "Circle",
    pymupdf.PDF_ANNOT_LE_DIAMOND: "Diamond",
    pymupdf.PDF_ANNOT_LE_OPEN_ARROW: "OpenArrow",
    pymupdf.PDF_ANNOT_LE_CLOSED_ARROW: "ClosedArrow",
    pymupdf.PDF_ANNOT_LE_BUTT: "Butt",
    pymupdf.PDF_ANNOT_LE_R_OPEN_ARROW: "ROpenArrow",
    pymupdf.PDF_ANNOT_LE_R_CLOSED_ARROW: "RClosedArrow",
    pymupdf.PDF_ANNOT_LE_SLASH: "Slash",
}


def _overlay_text(doc: pymupdf.Document, xref: int) -> str:
    kind, value = doc.xref_get_key(xref, "OverlayText")
    return value if kind == "string" else ""


def _border_width(value: float | None) -> float:
    """MuPDF reports -1 when the annotation has no border entry; PDF's default is 1."""
    return float(value) if value is not None and value >= 0 else 1.0


def _line_end_name(code: int) -> str:
    return _LINE_END_NAMES.get(code, "None")


def _freetext_color(da: str) -> Color | None:
    """Pick the fill color from a default-appearance string like ``0 0 1 rg /Helv 12 Tf``."""
    tokens = da.replace("(", " ").replace(")", " ").split()
    for i, tok in enumerate(tokens):
        try:
            if tok == "rg" and i >= 3:
                return Color(*(float(t) for t in tokens[i - 3 : i]))
            if tok == "g" and i >= 1:
                v = float(tokens[i - 1])
                return Color(v, v, v)
        except ValueError:
            return None
    return None
