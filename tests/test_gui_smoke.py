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

    # Verify PS3 PKGi-style category icons render via DecorationRole
    from PySide6.QtCore import Qt

    icon = win.catalog_model.data(win.catalog_model.index(0, 0), Qt.ItemDataRole.DecorationRole)
    assert icon is not None and not icon.isNull()

    # Verify SMB Archive nav is enabled in Local mode and disabled in Remote mode
    assert win.nav_smb.isEnabled()
    win.settings.backend_mode = "remote"
    win.settings.remote_server_url = "http://127.0.0.1:9999"
    win._apply_backend_mode_ui()
    assert not win.nav_smb.isEnabled()
    win.settings.backend_mode = "local"
    win._apply_backend_mode_ui()
    assert win.nav_smb.isEnabled()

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
