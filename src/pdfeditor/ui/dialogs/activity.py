"""The MCP activity log viewer (M4.2b, design m4.md 3.3): a read-only table of the newest calls.

Only the time, tool, file name, result and host are shown. The log never holds a document's text
or an argument (D71), and :func:`pdfeditor.mcp_settings.read_activity` keeps only those fields, so
none of it can reach this table.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from pdfeditor import mcp_settings
from pdfeditor.core.paths import visible_path
from pdfeditor.ui.dialogs.base import FormDialog, caption
from pdfeditor.ui.dialogs.confirm import confirm_destructive

COLUMNS = ("Time", "Tool", "File", "Result", "Host")


class ActivityDialog(FormDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            "Activity log",
            "The newest tool calls from AI agents. Only names and codes are shown, never "
            "document text.",
            parent=parent,
            primary=None,
            cancel="Close",
        )
        self.setMinimumWidth(640)
        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setHorizontalHeaderLabels([self.tr(name) for name in COLUMNS])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAccessibleName(self.tr("Activity log"))
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)  # the file name
        self.empty_message = caption(self.tr("No agent has used Elanero yet."), self)
        self.message = caption("", self)

        self.folder_button = QPushButton(self.tr("Show folder"), self)
        self.folder_button.clicked.connect(self.show_folder)
        self.clear_button = QPushButton(self.tr("Clear log…"), self)
        self.clear_button.clicked.connect(self.clear_log)
        buttons = QHBoxLayout()
        buttons.addWidget(self.folder_button)
        buttons.addWidget(self.clear_button)
        buttons.addStretch()

        self.content.addWidget(self.table, 1)
        self.content.addWidget(self.empty_message)
        self.content.addLayout(buttons)
        self.content.addWidget(self.message)
        self.reload()

    def reload(self) -> None:
        """Fill the table from the log files, newest first."""
        records = mcp_settings.read_activity()
        self.table.setRowCount(len(records))
        for row, record in enumerate(records):
            local = record.time.astimezone().strftime("%Y-%m-%d %H:%M:%S")
            cells = (local, record.tool, record.file or "", record.result, record.client or "")
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.table.setItem(row, column, item)
        self.table.setVisible(bool(records))
        self.empty_message.setVisible(not records)
        self.clear_button.setEnabled(bool(records))

    def show_folder(self) -> None:
        folder = mcp_settings.activity_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:  # the message never names the folder: it can be a private path
            self.message.setText(self.tr("The activity log folder can't be opened."))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(visible_path(folder))))

    def clear_log(self) -> None:
        if not confirm_destructive(
            self,
            self.tr("Clear the activity log?"),
            self.tr(
                "This deletes every recorded tool call. Agents keep working, and new calls "
                "are recorded again."
            ),
            self.tr("Clear"),
        ):
            return
        failed = mcp_settings.clear_activity()
        self.message.setText(
            self.tr("{count} log file(s) are in use and were not deleted.").format(count=failed)
            if failed
            else ""
        )
        self.reload()
