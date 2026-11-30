"""Form fields (AcroForm widgets) as read-only facts, for listings and forms-safety checks."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from pdfeditor.model.geometry import Rect


class FormFieldType(Enum):
    TEXT = "text"
    CHECKBOX = "checkbox"
    RADIO = "radio"
    COMBO = "combo"
    LIST = "list"
    BUTTON = "button"
    SIGNATURE = "signature"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class FormFieldInfo:
    """One form widget. A field with several widgets (a radio group, a field shown twice) gives
    one entry per widget, so ``page_index`` and ``rect`` locate that widget. ``rect`` is in page
    visible space (points, origin top-left, /Rotate applied)."""

    name: str
    type: FormFieldType
    value: str
    read_only: bool
    page_index: int
    rect: Rect
