"""New Document: the page size, orientation and page count of a new blank PDF (issue #1122)."""

from __future__ import annotations

from PySide6.QtCore import QLocale
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QSpinBox,
    QWidget,
)

from pdfeditor.model.page_size import PRESETS, PageSize
from pdfeditor.services.blank import MAX_NEW_PAGES
from pdfeditor.ui.dialogs.base import FormDialog, add_row
from pdfeditor.ui.settings import AppSettings

CUSTOM = "Custom"
_CUSTOM_DEFAULT_MM = (210.0, 297.0)


def default_size_name(us_measurement: bool) -> str:
    """The size for a first-time user: Letter on the US measurement system, A4 elsewhere."""
    return "Letter" if us_measurement else "A4"


def _system_uses_us_units() -> bool:
    return QLocale.system().measurementSystem() == QLocale.MeasurementSystem.ImperialUSSystem


class NewDocumentDialog(FormDialog):
    """Asks for a blank document's size, orientation and page count, and remembers the choice.

    ``page_size()`` and ``page_count()`` read the answer; ``primary_clicked`` refuses a size
    outside the PDF limit and saves the choice in ``prefs`` when it accepts.
    """

    def __init__(self, prefs: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(
            "New Document",
            "Choose a page size, orientation and number of pages. You can add text, images "
            "and shapes afterwards.",
            parent,
            primary="Create",
        )
        self._prefs = prefs
        self.size_input = QComboBox()
        self.size_input.setAccessibleName(self.tr("Page size"))
        for preset in PRESETS:
            self.size_input.addItem(preset.name, preset.name)
        self.size_input.addItem(self.tr("Custom"), CUSTOM)

        self.orientation_input = QComboBox()
        self.orientation_input.addItem(self.tr("Portrait"), False)
        self.orientation_input.addItem(self.tr("Landscape"), True)

        self.count_input = QSpinBox()
        self.count_input.setAccessibleName(self.tr("Number of pages"))
        self.count_input.setRange(1, MAX_NEW_PAGES)
        self.count_input.setValue(1)

        self.custom_width = QDoubleSpinBox()
        self.custom_height = QDoubleSpinBox()
        for spin, value in zip(
            (self.custom_width, self.custom_height), _CUSTOM_DEFAULT_MM, strict=True
        ):
            spin.setRange(0.01, 100_000.0)
            spin.setDecimals(2)
            spin.setValue(value)
        self.custom_width.setAccessibleName(self.tr("Custom width"))
        self.custom_height.setAccessibleName(self.tr("Custom height"))
        self.unit_input = QComboBox()
        self.unit_input.setAccessibleName(self.tr("Custom size unit"))
        for unit in ("mm", "in", "pt"):
            self.unit_input.addItem(unit, unit)
        self.unit_input.setCurrentIndex(0)
        custom_row = QWidget()
        row = QHBoxLayout(custom_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.custom_width)
        row.addWidget(QLabel("x"))
        row.addWidget(self.custom_height)
        row.addWidget(self.unit_input)
        row.addStretch()
        self._custom_row = custom_row
        self._custom_label = QLabel(self.tr("Custom size:"))

        form = self.add_form()
        add_row(form, self.tr("Page size:"), self.size_input)
        form.addRow(self._custom_label, custom_row)
        add_row(form, self.tr("Orientation:"), self.orientation_input)
        add_row(
            form,
            self.tr("Pages:"),
            self.count_input,
            self.tr("Add more pages later from the Organize tab."),
        )

        self._select_remembered()
        self.size_input.currentIndexChanged.connect(lambda _i: self._sync_custom())
        self._sync_custom()

    def _select_remembered(self) -> None:
        """The last size used; a first-time user gets the default for their measurement system."""
        keys = {self.size_input.itemData(i) for i in range(self.size_input.count())}
        remembered = self._prefs.new_page_size
        name = remembered if remembered in keys else default_size_name(_system_uses_us_units())
        self.size_input.setCurrentIndex(self.size_input.findData(name))
        self.orientation_input.setCurrentIndex(1 if self._prefs.new_page_landscape else 0)
        self._restore_custom()

    def _restore_custom(self) -> None:
        """The custom width, height and unit used last; the defaults if none was saved."""
        width, height = self._prefs.new_page_custom_width, self._prefs.new_page_custom_height
        if width > 0 and height > 0:
            self.custom_width.setValue(width)
            self.custom_height.setValue(height)
        unit_index = self.unit_input.findData(self._prefs.new_page_custom_unit)
        if unit_index >= 0:
            self.unit_input.setCurrentIndex(unit_index)

    def _sync_custom(self) -> None:
        custom = self.size_input.currentData() == CUSTOM
        self._custom_label.setVisible(custom)
        self._custom_row.setVisible(custom)

    def page_size(self) -> PageSize:
        """The chosen size in points, turned to the chosen orientation. Raises ValueError for a
        custom size outside the PDF limit (see ``PageSize.check``)."""
        key = self.size_input.currentData()
        if key == CUSTOM:
            size = PageSize.from_units(
                self.custom_width.value(),
                self.custom_height.value(),
                self.unit_input.currentData(),
            )
        else:
            size = next(p for p in PRESETS if p.name == key)
        if size.is_landscape != bool(self.orientation_input.currentData()):
            size = size.landscape()
        return size

    def page_count(self) -> int:
        return self.count_input.value()

    def primary_clicked(self) -> None:
        try:
            self.page_size().check()
        except ValueError as exc:
            QMessageBox.warning(self, self.tr("New Document"), str(exc))
            return
        self._prefs.new_page_size = str(self.size_input.currentData())
        self._prefs.new_page_landscape = bool(self.orientation_input.currentData())
        if self.size_input.currentData() == CUSTOM:
            self._prefs.new_page_custom_width = self.custom_width.value()
            self._prefs.new_page_custom_height = self.custom_height.value()
            self._prefs.new_page_custom_unit = str(self.unit_input.currentData())
        self.accept()
