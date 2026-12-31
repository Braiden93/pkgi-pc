"""Dialogs for item inspection and PKGi config.txt / database URL management."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from ..models import CatalogItem, PkgiConfig, format_bytes
from ..pkgi_catalog import PKGI_DB_FILES


class ItemDetailsDialog(QDialog):
    """PKGi Square-button style detail popup for a catalog item."""

    def __init__(self, item: CatalogItem, parent=None, on_queue=None, on_check_updates=None) -> None:
        super().__init__(parent)
        self.item = item
        self.setWindowTitle(f"Details — {item.name}")
        self.resize(620, 420)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        def _ro(val: str) -> QLineEdit:
            le = QLineEdit(val)
            le.setReadOnly(True)
            return le

        form.addRow("Name:", _ro(item.name))
        form.addRow("Content ID:", _ro(item.content_id))
        form.addRow("Title ID:", _ro(item.title_id or "-"))
        form.addRow("Console / Type:", _ro(f"{item.console} / {item.content_type.label}"))
        form.addRow("Region:", _ro(item.region.value))
        form.addRow("Size:", _ro(f"{format_bytes(item.size)} ({item.size:,} bytes)" if item.size else "Unknown"))
        form.addRow("RAP (16-byte hex):", _ro(item.rap if item.has_rap else "Not required / None"))
        form.addRow("Checksum:", _ro(f"[{item.hash_algorithm.value}] {item.checksum}" if item.checksum else "None"))
        if item.split_pieces:
            form.addRow("Split Pieces:", _ro(f"{len(item.split_pieces)} piece(s) — auto-merges into {item.suggested_filename()}"))
        form.addRow("Download URL:", _ro(item.url))
        layout.addLayout(form)

        desc = QTextEdit(item.description or "(No description)")
        desc.setReadOnly(True)
        desc.setMaximumHeight(90)
        layout.addWidget(QLabel("Description:"))
        layout.addWidget(desc)

        btn_row = QHBoxLayout()
        if on_queue:
            q_btn = QPushButton("Queue Download")
            q_btn.setObjectName("primaryButton")
            q_btn.clicked.connect(lambda: (on_queue(item), self.accept()))
            btn_row.addWidget(q_btn)
        if on_check_updates and item.title_id:
            u_btn = QPushButton(f"Check Official Updates ({item.title_id})")
            u_btn.clicked.connect(lambda: (on_check_updates(item.title_id, item.console), self.accept()))
            btn_row.addWidget(u_btn)
        copy_btn = QPushButton("Copy URL")
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(item.url))
        btn_row.addWidget(copy_btn)
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.reject)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)


class PkgiConfigDialog(QDialog):
    """Editor for PKGi config.txt database URLs & directory."""

    def __init__(self, db_dir: Path, config: PkgiConfig, parent=None) -> None:
        super().__init__(parent)
        self.db_dir = db_dir
        self.config = config
        self.setWindowTitle("PKGi Database Sources (config.txt)")
        self.resize(680, 480)

        layout = QVBoxLayout(self)
        info = QLabel(
            f"Configure online database URLs saved to <b>{db_dir / 'config.txt'}</b>.<br>"
            "Supports standard PKGi CSV, custom <code>dbformat.txt</code>, and NoPayStation <code>.tsv</code> URLs."
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        form = QFormLayout()
        self._url_inputs: dict[str, QLineEdit] = {}
        for url_key, fname, ctype in PKGI_DB_FILES:
            le = QLineEdit(config.urls.get(url_key, ""))
            le.setPlaceholderText(f"https://example.com/{fname} (optional)")
            label = f"{url_key} ({ctype.label})"
            form.addRow(label, le)
            self._url_inputs[url_key] = le
        layout.addLayout(form)

        imp_row = QHBoxLayout()
        imp_btn = QPushButton("Copy Existing config.txt / dbformat.txt From Folder...")
        imp_btn.clicked.connect(self._import_from_folder)
        imp_row.addWidget(imp_btn)
        imp_row.addStretch()
        layout.addLayout(imp_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _import_from_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select PKGi USRDIR / Config Folder")
        if not folder:
            return
        src = Path(folder)
        cfg_file = src / "config.txt"
        if cfg_file.exists():
            from ..pkgi_catalog import load_pkgi_config

            loaded = load_pkgi_config(src)
            for k, le in self._url_inputs.items():
                if loaded.urls.get(k):
                    le.setText(loaded.urls[k])

    def updated_config(self) -> PkgiConfig:
        new_urls = {}
        for k, le in self._url_inputs.items():
            val = le.text().strip()
            if val:
                new_urls[k] = val
        self.config.urls = new_urls
        return self.config
