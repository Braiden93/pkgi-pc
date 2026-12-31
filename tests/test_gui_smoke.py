"""Headless PySide6 GUI smoke test (runs with QT_QPA_PLATFORM=offscreen)."""

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from pkgi_pc.gui.main_window import MainWindow
from pkgi_pc.models import AppSettings, ContentType


def test_gui_launches_and_filters(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    settings = AppSettings(
        pkgi_dir=str(tmp_path / "db"),
        staging_dir=str(tmp_path / "staging"),
    )
    win = MainWindow(settings=settings)
    assert win.pages.count() == 6
    assert len(win.nav_buttons) == 6
    win.navigate_to(3)
    assert win.pages.currentIndex() == 3
    assert win.nav_library.isChecked()
    win.navigate_to(0)

    # Sample data should auto-seed when db dir is empty
    assert win.catalog_model.total_count() >= 3

    # Test search filtering
    win.search_input.setText("Apollo")
    assert win.catalog_proxy.rowCount() == 1

    # Clear search & filter by category
    win.search_input.setText("")
    idx = win.cat_combo.findData(ContentType.GAME)
    win.cat_combo.setCurrentIndex(idx)
    assert win.catalog_proxy.rowCount() == 1

    win.close()
    app.processEvents()
