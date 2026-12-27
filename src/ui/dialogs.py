"""Modal dialogs for library management (Root Folders, Rename Video)."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.config import get_app_icon_path
from src.database.db import LibraryDatabase
from src.win32_utils import apply_dark_titlebar

_INVALID_WIN_CHARS = set('<>:"/\\|?*')


class RootFoldersDialog(QDialog):
    """Manage watched library root folders."""

    def __init__(
        self,
        db: LibraryDatabase,
        on_rescan_all,
        on_root_added,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Manage Root Folders")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(560, 360)
        self._db = db
        self._on_rescan_all = on_rescan_all
        self._on_root_added = on_root_added

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        desc = QLabel(
            "VeloPlay watches these folders and automatically discovers new videos and subfolders."
        )
        desc.setObjectName("mutedLabel")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        self.list_widget = QListWidget()
        self.list_widget.currentRowChanged.connect(self._update_buttons)
        layout.addWidget(self.list_widget, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        add_btn = QPushButton("+ Add Folder…")
        add_btn.setObjectName("primaryBtn")
        add_btn.clicked.connect(self._add_folder)

        self.remove_btn = QPushButton("Remove")
        self.remove_btn.setObjectName("dangerBtn")
        self.remove_btn.clicked.connect(self._remove_selected)

        rescan_btn = QPushButton("Rescan All")
        rescan_btn.clicked.connect(self._on_rescan_all)

        close_btn = QPushButton("Done")
        close_btn.clicked.connect(self.accept)

        btn_row.addWidget(add_btn)
        btn_row.addWidget(self.remove_btn)
        btn_row.addWidget(rescan_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        self._reload()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))

    def _reload(self) -> None:
        self.list_widget.clear()
        for root in self._db.get_root_folders():
            exists = os.path.isdir(root.path)
            label = root.path if exists else f"{root.path}  (Offline / Missing)"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, root.id)
            if not exists:
                item.setForeground(Qt.GlobalColor.darkYellow)
            self.list_widget.addItem(item)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.remove_btn.setEnabled(self.list_widget.currentItem() is not None)

    def _add_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Video Root Folder")
        if not chosen:
            return
        root_id = self._db.add_root_folder(chosen)
        if root_id is not None:
            self._on_root_added(chosen)
            self._reload()

    def _remove_selected(self) -> None:
        item = self.list_widget.currentItem()
        if item is None:
            return
        root_id = int(item.data(Qt.ItemDataRole.UserRole))
        ans = QMessageBox.question(
            self,
            "Remove Root Folder",
            "Remove this folder from your library?\n\n"
            "Your video files on disk will NOT be deleted.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._db.remove_root_folder(root_id)
            self._reload()


class RenameVideoDialog(QDialog):
    """Prompt for a safe new filename for a video on disk."""

    def __init__(self, current_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Rename Video")
        icon_path = get_app_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumWidth(460)
        self._original_path = Path(current_path)
        self._new_filename: str | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)

        label = QLabel("New filename:")
        label.setObjectName("cardTitle")
        layout.addWidget(label)

        self.input = QLineEdit(self._original_path.name)
        self.input.selectAll()
        # Select just the stem so users can keep the extension effortlessly
        stem_len = len(self._original_path.stem)
        if stem_len > 0:
            self.input.setSelection(0, stem_len)
        self.input.returnPressed.connect(self._validate_and_accept)
        layout.addWidget(self.input)

        hint = QLabel(f"Directory: {self._original_path.parent}")
        hint.setObjectName("tinyMuted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.error_lbl = QLabel("")
        self.error_lbl.setStyleSheet("color: #FF8A8D; font-size: 12px; background: transparent;")
        self.error_lbl.setVisible(False)
        layout.addWidget(self.error_lbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Rename")
        ok_btn.setObjectName("primaryBtn")
        ok_btn.clicked.connect(self._validate_and_accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(ok_btn)
        layout.addLayout(btn_row)

    @property
    def new_filename(self) -> str | None:
        return self._new_filename

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        apply_dark_titlebar(int(self.winId()))

    def _show_error(self, msg: str) -> None:
        self.error_lbl.setText(msg)
        self.error_lbl.setVisible(True)

    def _validate_and_accept(self) -> None:
        name = self.input.text().strip()
        if not name:
            self._show_error("Filename cannot be empty.")
            return
        if any(ch in _INVALID_WIN_CHARS for ch in name):
            self._show_error('Filename cannot contain <>:"/\\|?* characters.')
            return
        if name.endswith((".", " ")):
            self._show_error("Filename cannot end with a dot or space.")
            return
        # If the user omitted the extension, preserve the original extension
        if not Path(name).suffix and self._original_path.suffix:
            name = f"{name}{self._original_path.suffix}"
        if name == self._original_path.name:
            self.reject()
            return
        target = self._original_path.with_name(name)
        if target.exists() and os.path.normcase(str(target)) != os.path.normcase(str(self._original_path)):
            self._show_error("A file with that name already exists in this folder.")
            return
        self._new_filename = name
        self.accept()
