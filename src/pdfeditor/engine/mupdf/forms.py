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


def form_fields(fz: pymupdf.Document) -> list[FormFieldInfo]:
    """Every widget in document order (page by page). The caller holds the engine lock."""
    out: list[FormFieldInfo] = []
    for page in fz:
        matrix = page.rotation_matrix if page.rotation else None
        for widget in page.widgets():
            rect = pymupdf.Rect(widget.rect)
            if matrix is not None:
                rect = rect * matrix
            out.append(
                FormFieldInfo(
                    name=str(widget.field_name or ""),
                    type=_TYPES.get(int(widget.field_type), FormFieldType.UNKNOWN),
                    value=str(widget.field_value or ""),
                    read_only=bool(int(widget.field_flags or 0) & _READ_ONLY_FLAG),
                    page_index=page.number,
                    rect=cv.rect(rect),
                )
            )
    return out
