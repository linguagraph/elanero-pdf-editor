"""Form-field listing for the MuPDF backend (read only).

Widgets are not annotations to ``Page.annotations()``, which excludes them, so they are read
here with ``Page.widgets()``. A widget's rect is in PyMuPDF's unrotated space; the page's
rotation matrix maps it to visible space, the same as ``MuPage._vrect`` does for annotations.
"""

from __future__ import annotations

import pymupdf

from pdfeditor.engine.mupdf import convert as cv
from pdfeditor.model.forms import FormFieldInfo, FormFieldType

# PDF Ff bit 1 (ReadOnly), PDF 32000 12.7.3.1.
_READ_ONLY_FLAG = 1

_TYPES: dict[int, FormFieldType] = {
    pymupdf.PDF_WIDGET_TYPE_TEXT: FormFieldType.TEXT,
    pymupdf.PDF_WIDGET_TYPE_CHECKBOX: FormFieldType.CHECKBOX,
    pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON: FormFieldType.RADIO,
    pymupdf.PDF_WIDGET_TYPE_COMBOBOX: FormFieldType.COMBO,
    pymupdf.PDF_WIDGET_TYPE_LISTBOX: FormFieldType.LIST,
    pymupdf.PDF_WIDGET_TYPE_BUTTON: FormFieldType.BUTTON,
    pymupdf.PDF_WIDGET_TYPE_SIGNATURE: FormFieldType.SIGNATURE,
}


def _field_type(code: int) -> FormFieldType:
    """Map a PyMuPDF widget type code; anything not listed is UNKNOWN, never an error."""
    return _TYPES.get(code, FormFieldType.UNKNOWN)


def _value_text(value: object) -> str:
    """A field value as display text. A multi-select value can come back as a sequence, which
    must read as ``a, b`` and not as the Python repr ``['a', 'b']``."""
    if value is None:
        return ""
    if isinstance(value, list | tuple):
        return ", ".join(str(item) for item in value if item not in (None, ""))
    return str(value)


def page_form_fields(page: pymupdf.Page) -> list[FormFieldInfo]:
    """The widgets of one page, in widget-list order. The caller holds the engine lock.

    Walks the widget list once with ``first_widget`` and ``next``. ``page.widgets()`` looks each
    widget up again from the head of the annotation list, which is quadratic on a page with many
    annotations (design 1025 1.5). ``Widget.next`` skips non-widget annotations, so the order is
    the one ``widgets()`` gives.
    """
    out: list[FormFieldInfo] = []
    matrix = page.rotation_matrix if page.rotation else None
    widget = page.first_widget
    while widget is not None:
        rect = pymupdf.Rect(widget.rect)
        if matrix is not None:
            rect = rect * matrix
        out.append(
            FormFieldInfo(
                name=str(widget.field_name or ""),
                type=_field_type(int(widget.field_type)),
                value=_value_text(widget.field_value),
                read_only=bool(int(widget.field_flags or 0) & _READ_ONLY_FLAG),
                page_index=page.number,
                rect=cv.rect(rect),
            )
        )
        widget = widget.next
    return out


def form_fields(fz: pymupdf.Document) -> list[FormFieldInfo]:
    """Every widget in document order (page by page). The caller holds the engine lock."""
    out: list[FormFieldInfo] = []
    for page in fz:
        out.extend(page_form_fields(page))
    return out
