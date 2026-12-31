"""Main PySide6 desktop window for PKGi-PC."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QAction
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import __app_name__, __version__
from ..archive import (
    BundleRecord,
    rebuild_index,
    scan_bundle_files,
    scan_bundles,
)
from ..aria2_engine import find_fdm
from ..remote_client import RemoteBackendClient
from ..smb_archive import SmbArchiveClient, SmbTarget, parse_smb_uri
from ..downloader import DownloadManager
from ..models import (
    AppSettings,
    CatalogItem,
    ContentType,
    DownloadStatus,
    DownloadTask,
    PkgiConfig,
    Region,
    format_bytes,
    format_eta,
)
from ..pkgi_catalog import (
    load_all_catalogs,
    load_pkgi_config,
    refresh_online_databases,
    save_pkgi_config,
)
from ..pysn_client import PySNClient
from ..transfer import (
    LanHttpServer,
    PS3FtpTransfer,
    StagedFile,
    export_to_usb,
    generate_lan_pkgi_manifest,
    scan_staged_files,
)
from .catalog_model import CatalogFilterProxyModel, CatalogTableModel
from .dialogs import ItemDetailsDialog, PkgiConfigDialog
from .icons import svg_icon, svg_pixmap
from .theme import THEMES, build_stylesheet, get_theme_palette


class _BridgeSignals(QObject):
    """Thread-safe signal bridge from background workers to the Qt UI thread."""

    download_updated = Signal(object)  # DownloadTask
    db_refresh_done = Signal(dict)  # dict[key, (ok, msg)]
    db_refresh_progress = Signal(str)
    pysn_results = Signal(list, str, bool)  # items, message, auto_merge
    archive_progress = Signal(str, int, int)
    archive_done = Signal(int, list)
    smb_test_done = Signal(bool, str)
    smb_index_done = Signal(list, str)
    remote_test_done = Signal(bool, str)
    remote_queue_done = Signal(list, dict)
    remote_library_done = Signal(list, str, str)
    remote_action_done = Signal(str)
    ps3_config_done = Signal(bool, str)
    ps3_ftp_progress = Signal(str, int, int, float)
    ps3_ftp_done = Signal(int, list)
    remote_ftp_status = Signal(dict)


class MainWindow(QMainWindow):
    def __init__(self, settings: Optional[AppSettings] = None) -> None:
        super().__init__()
        self.settings = settings or AppSettings.load()
        self.db_dir = Path(self.settings.pkgi_dir)
        self.staging_dir = Path(self.settings.staging_dir)
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

        self.pkgi_config: PkgiConfig = load_pkgi_config(self.db_dir)
        self.pysn = PySNClient()
        self.lan_server = LanHttpServer(self.staging_dir, port=self.settings.lan_server_port)
        self._staged_bundles: list[BundleRecord] = []
        self._filtered_library_bundles: list[BundleRecord] = []
        self._local_smb_bundles: list[BundleRecord] = []
        self._filtered_smb_local_bundles: list[BundleRecord] = []
        self._archive_bundles: list[BundleRecord] = []
        self._filtered_archive_bundles: list[BundleRecord] = []
        self._pysn_items: list[CatalogItem] = []
        self._remote_poll_busy = False
        self._remote_ftp_poll_busy = False
        self._remote_ftp_was_running = False
        self._local_ftp_cancel = threading.Event()
        self._remote_completed_ids: set[str] = set()
        self._remote_mirror_url: str = ""

        self.signals = _BridgeSignals()
        self.signals.download_updated.connect(self._on_download_updated)
        self.signals.db_refresh_done.connect(self._on_db_refresh_done)
        self.signals.db_refresh_progress.connect(self._set_status)
        self.signals.pysn_results.connect(self._on_pysn_results)
        self.signals.archive_progress.connect(self._on_archive_progress)
        self.signals.archive_done.connect(self._on_archive_done)
        self.signals.smb_test_done.connect(self._on_smb_test_done)
        self.signals.smb_index_done.connect(self._on_smb_index_done)
        self.signals.remote_test_done.connect(self._on_remote_test_done)
        self.signals.remote_queue_done.connect(self._on_remote_queue_done)
        self.signals.remote_library_done.connect(self._on_remote_library_done)
        self.signals.remote_action_done.connect(self._on_remote_action_done)
        self.signals.ps3_config_done.connect(self._on_ps3_config_done)
        self.signals.ps3_ftp_progress.connect(self._on_ps3_ftp_progress)
        self.signals.ps3_ftp_done.connect(self._on_ps3_ftp_done)
        self.signals.remote_ftp_status.connect(self._on_remote_ftp_status)

        self.downloader = DownloadManager(
            staging_dir=self.staging_dir,
            engine=self.settings.download_engine,
            connections_per_file=self.settings.connections_per_file,
            fdm_path=self.settings.fdm_path,
            max_workers=self.settings.max_concurrent_downloads,
            chunk_size_kb=self.settings.chunk_size_kb,
            verify_hashes=self.settings.verify_hashes,
            auto_generate_rap=self.settings.auto_generate_rap,
            combine_ps4_pieces=self.settings.combine_ps4_pieces,
            on_update=lambda task: self.signals.download_updated.emit(task),
        )

        self.setWindowTitle(f"{__app_name__} v{__version__}")
        self.resize(1340, 840)
        self.setMinimumSize(1020, 680)

        self._build_ui()
        self._apply_theme(self.settings.theme)
        self._seed_sample_if_empty()
        self.reload_catalog()
        self._apply_backend_mode_ui()
        self.refresh_staged_files()
        self._refresh_smb_local_bundles()
        self.refresh_archive_index()

        # Periodic aggregate stats refresh (every 400ms) + remote queue polling (every 1200ms)
        self._stats_timer = QTimer(self)
        self._stats_timer.timeout.connect(self._refresh_aggregate_bar)
        self._stats_timer.start(400)

        self._remote_timer = QTimer(self)
        self._remote_timer.timeout.connect(self._poll_remote_queue)
        self._remote_timer.start(1200)

    def _make_page_header(self, title: str, subtitle: str = "") -> tuple[QHBoxLayout, QVBoxLayout]:
        """Build a consistent top page header row (title/subtitle on left, actions on right)."""
        row = QHBoxLayout()
        row.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(10)
        lbl = QLabel(title)
        lbl.setObjectName("pageTitle")
        title_row.addWidget(lbl)
        left.addLayout(title_row)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setObjectName("pageSubtitle")
            left.addWidget(sub)
        row.addLayout(left)
        row.addStretch()
        return row, title_row

    def _style_table(self, tbl: QTableWidget | QTableView, row_height: int = 36) -> None:
        tbl.setAlternatingRowColors(True)
        tbl.setShowGrid(False)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tbl.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        tbl.verticalHeader().setVisible(False)
        tbl.verticalHeader().setDefaultSectionSize(row_height)
        tbl.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        tbl.horizontalHeader().setMinimumSectionSize(56)
        if isinstance(tbl, QTableWidget):
            tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # ---- Left Sidebar Rail ---- #
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(228)
        sb_layout = QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(14, 18, 14, 14)
        sb_layout.setSpacing(6)

        # Brand header
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        self.brand_logo = QLabel()
        self.brand_logo.setPixmap(svg_pixmap("brand", color=get_theme_palette(self.settings.theme)["accent"], size=28))
        self.brand_logo.setFixedSize(28, 28)
        brand_row.addWidget(self.brand_logo)
        brand_col = QVBoxLayout()
        brand_col.setSpacing(0)
        brand_title = QLabel(__app_name__)
        brand_title.setObjectName("brandTitle")
        brand_ver = QLabel(f"v{__version__}")
        brand_ver.setObjectName("brandVersion")
        brand_col.addWidget(brand_title)
        brand_col.addWidget(brand_ver)
        brand_row.addLayout(brand_col)
        brand_row.addStretch()
        sb_layout.addLayout(brand_row)
        sb_layout.addSpacing(12)

        # Primary navigation buttons
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: list[QPushButton] = []

        def _add_nav(idx: int, label: str, icon_name: str) -> QPushButton:
            btn = QPushButton(f"  {label}")
            btn.setObjectName("navBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setIcon(svg_icon(icon_name, "#7c8ca3", "#ffffff", 17))
            btn.setIconSize(QSize(17, 17))
            btn.clicked.connect(lambda _checked=False, i=idx: self.navigate_to(i))
            self.nav_group.addButton(btn, idx)
            self.nav_buttons.append(btn)
            sb_layout.addWidget(btn)
            return btn

        self.nav_catalog = _add_nav(0, "Catalog", "catalog")
        self.nav_pysn = _add_nav(1, "Updates && FW", "updates")
        self.nav_downloads = _add_nav(2, "Downloads", "downloads")
        self.nav_library = _add_nav(3, "My Library", "library")

        sb_layout.addSpacing(6)
        div = QFrame()
        div.setObjectName("sidebarDivider")
        sb_layout.addWidget(div)
        sb_layout.addSpacing(6)

        self.nav_smb = _add_nav(4, "SMB Archive", "smb")
        self.nav_settings = _add_nav(5, "Settings", "settings")

        sb_layout.addStretch()

        # Backend Mode Card at bottom of sidebar
        backend_card = QFrame()
        backend_card.setObjectName("backendCard")
        bc_layout = QVBoxLayout(backend_card)
        bc_layout.setContentsMargins(10, 10, 10, 10)
        bc_layout.setSpacing(8)

        bc_hdr = QHBoxLayout()
        bc_title = QLabel("Backend")
        bc_title.setObjectName("mutedLabel")
        bc_hdr.addWidget(bc_title)
        bc_hdr.addStretch()
        self.sidebar_mode_pill = QLabel("Local")
        self.sidebar_mode_pill.setObjectName("modePillLocal")
        bc_hdr.addWidget(self.sidebar_mode_pill)
        bc_layout.addLayout(bc_hdr)

        seg_frame = QFrame()
        seg_frame.setObjectName("segmentedContainer")
        seg_layout = QHBoxLayout(seg_frame)
        seg_layout.setContentsMargins(2, 2, 2, 2)
        seg_layout.setSpacing(2)
        self.btn_mode_local = QPushButton("Local")
        self.btn_mode_local.setObjectName("segBtn")
        self.btn_mode_local.setCheckable(True)
        self.btn_mode_local.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_local.clicked.connect(lambda: self._switch_backend_mode("local"))
        self.btn_mode_remote = QPushButton("Remote")
        self.btn_mode_remote.setObjectName("segBtn")
        self.btn_mode_remote.setCheckable(True)
        self.btn_mode_remote.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_remote.clicked.connect(lambda: self._switch_backend_mode("remote"))
        seg_layout.addWidget(self.btn_mode_local)
        seg_layout.addWidget(self.btn_mode_remote)
        bc_layout.addWidget(seg_frame)

        self.sidebar_backend_detail = QLabel(self.downloader.active_engine_label)
        self.sidebar_backend_detail.setObjectName("mutedLabel")
        self.sidebar_backend_detail.setWordWrap(True)
        bc_layout.addWidget(self.sidebar_backend_detail)
        sb_layout.addWidget(backend_card)

        shell.addWidget(sidebar)

        # ---- Right Main Area + Unified Footer ---- #
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)

        self.pages = QStackedWidget()
        right_col.addWidget(self.pages, stretch=1)

        self._build_catalog_tab()
        self._build_pysn_tab()
        self._build_downloads_tab()
        self._build_library_tab()
        self._build_smb_archive_tab()
        self._build_settings_tab()

        # Unified Footer Activity Bar (replaces stacked QStatusBar + agg_bar)
        footer = QFrame()
        footer.setObjectName("footerBar")
        footer.setFixedHeight(38)
        f_layout = QHBoxLayout(footer)
        f_layout.setContentsMargins(18, 0, 18, 0)
        f_layout.setSpacing(12)

        self.status_label = QLabel("Ready")
        self.status_label.setObjectName("mutedLabel")
        f_layout.addWidget(self.status_label, stretch=1)

        self.agg_label = QLabel("Idle")
        self.agg_label.setObjectName("mutedLabel")
        f_layout.addWidget(self.agg_label)

        self.agg_progress = QProgressBar()
        self.agg_progress.setFixedWidth(160)
        self.agg_progress.setValue(0)
        f_layout.addWidget(self.agg_progress)

        self.agg_speed_label = QLabel("0.00 MB/s")
        self.agg_speed_label.setObjectName("monoLabel")
        self.agg_speed_label.setMinimumWidth(82)
        self.agg_speed_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        f_layout.addWidget(self.agg_speed_label)

        right_col.addWidget(footer)
        shell.addLayout(right_col, stretch=1)

        self.statusBar().setVisible(False)
        self.navigate_to(0)

    def _apply_theme(self, theme_key: str) -> None:
        self.setStyleSheet(build_stylesheet(theme_key))
        pal = get_theme_palette(theme_key)
        if hasattr(self, "brand_logo"):
            self.brand_logo.setPixmap(svg_pixmap("brand", color=pal["accent"], size=28))

    def navigate_to(self, index: int) -> None:
        if 0 <= index < self.pages.count():
            self.pages.setCurrentIndex(index)
            if index < len(self.nav_buttons):
                self.nav_buttons[index].setChecked(True)

    # ------------------------------------------------------------------ #
    # Page 0: PKGi Catalog
    # ------------------------------------------------------------------ #
    def _build_catalog_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(12)

        # Page header
        hdr_row, title_row = self._make_page_header("Catalog")
        self.catalog_count_label = QLabel("0 items")
        self.catalog_count_label.setObjectName("countPill")
        title_row.addWidget(self.catalog_count_label)
        title_row.addStretch()

        self.btn_import_db = QPushButton("Import DB")
        self.btn_import_db.setObjectName("ghostButton")
        self.btn_import_db.clicked.connect(self._import_db_file)
        hdr_row.addWidget(self.btn_import_db)

        self.btn_config = QPushButton("Sources")
        self.btn_config.setObjectName("ghostButton")
        self.btn_config.clicked.connect(self._open_config_dialog)
        hdr_row.addWidget(self.btn_config)

        self.btn_refresh_db = QPushButton("Refresh Online")
        self.btn_refresh_db.setObjectName("ghostButton")
        self.btn_refresh_db.setIcon(svg_icon("refresh", "#94a3b8", "#ffffff", 14))
        self.btn_refresh_db.clicked.connect(self._refresh_online_dbs)
        hdr_row.addWidget(self.btn_refresh_db)

        self.btn_reload_local = QPushButton("Reload")
        self.btn_reload_local.setObjectName("ghostButton")
        self.btn_reload_local.clicked.connect(self.reload_catalog)
        hdr_row.addWidget(self.btn_reload_local)
        layout.addLayout(hdr_row)

        # Unified Filter Card
        filter_card = QFrame()
        filter_card.setObjectName("card")
        fc_layout = QVBoxLayout(filter_card)
        fc_layout.setContentsMargins(14, 12, 14, 12)
        fc_layout.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search game name, Title ID (BLUS30001), Content ID, or description...")
        self.search_input.setClearButtonEnabled(True)
        top_row.addWidget(self.search_input, stretch=3)

        self.cat_combo = QComboBox()
        for ct in ContentType:
            self.cat_combo.addItem("All Types" if ct == ContentType.ALL else ct.label, ct)
        self.cat_combo.setMinimumWidth(140)
        top_row.addWidget(self.cat_combo)

        self.source_combo = QComboBox()
        self.source_combo.addItem("All Sources", "all")
        self.source_combo.addItem("PKGi DB Only", "pkgi")
        self.source_combo.addItem("PySN Merged", "pysn")
        self.source_combo.setMinimumWidth(130)
        top_row.addWidget(self.source_combo)
        fc_layout.addLayout(top_row)

        pill_row = QHBoxLayout()
        pill_row.setSpacing(6)
        reg_lbl = QLabel("Regions:")
        reg_lbl.setObjectName("mutedLabel")
        pill_row.addWidget(reg_lbl)
        self.region_checks: dict[Region, QPushButton] = {}
        for reg in (Region.USA, Region.EUR, Region.JPN, Region.ASA, Region.UNKNOWN):
            pill = QPushButton(reg.value)
            pill.setObjectName("filterPill")
            pill.setCheckable(True)
            pill.setChecked(True)
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.toggled.connect(self._update_region_filter)
            self.region_checks[reg] = pill
            pill_row.addWidget(pill)
        pill_row.addStretch()
        fc_layout.addLayout(pill_row)
        layout.addWidget(filter_card)

        # Virtualized catalog table
        self.catalog_model = CatalogTableModel(self)
        self.catalog_proxy = CatalogFilterProxyModel(self)
        self.catalog_proxy.setSourceModel(self.catalog_model)

        self.catalog_view = QTableView()
        self.catalog_view.setModel(self.catalog_proxy)
        self.catalog_view.setSortingEnabled(True)
        self.catalog_view.setIconSize(QSize(18, 18))
        self._style_table(self.catalog_view, row_height=36)
        self.catalog_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.catalog_view.customContextMenuRequested.connect(self._show_catalog_context_menu)
        self.catalog_view.doubleClicked.connect(self._queue_selected_catalog_items)

        hdr = self.catalog_view.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 108), (2, 285), (3, 86), (4, 68), (5, 96), (6, 56), (7, 105)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.catalog_view.setColumnWidth(col, width)

        layout.addWidget(self.catalog_view, stretch=1)

        # Bottom action bar
        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        hint = QLabel("Double-click to queue · Right-click for FDM / details")
        hint.setObjectName("mutedLabel")
        action_row.addWidget(hint)
        action_row.addStretch()

        self.btn_details = QPushButton("Details")
        self.btn_details.setObjectName("ghostButton")
        self.btn_details.clicked.connect(self._inspect_selected_item)
        action_row.addWidget(self.btn_details)

        self.btn_check_updates = QPushButton("Check Updates (PySN)")
        self.btn_check_updates.clicked.connect(self._check_updates_for_selected)
        action_row.addWidget(self.btn_check_updates)

        self.btn_queue_selected = QPushButton("Queue Selected")
        self.btn_queue_selected.setObjectName("primaryButton")
        self.btn_queue_selected.clicked.connect(self._queue_selected_catalog_items)
        action_row.addWidget(self.btn_queue_selected)
        layout.addLayout(action_row)

        # Connect filters
        self.search_input.textChanged.connect(self._on_catalog_filter_changed)
        self.cat_combo.currentIndexChanged.connect(self._on_catalog_filter_changed)
        self.source_combo.currentIndexChanged.connect(self._on_catalog_filter_changed)

        self.pages.addWidget(page)

    # ------------------------------------------------------------------ #
    # Page 1: Official Updates & Firmware (PySN)
    # ------------------------------------------------------------------ #
    def _build_pysn_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(12)

        hdr_row, _ = self._make_page_header(
            "Updates & Firmware",
            "Official Sony CDN title updates, patches, and system firmware via PySN",
        )
        layout.addLayout(hdr_row)

        ctrl_card = QFrame()
        ctrl_card.setObjectName("card")
        ctrl_row = QHBoxLayout(ctrl_card)
        ctrl_row.setContentsMargins(14, 12, 14, 12)
        ctrl_row.setSpacing(10)

        self.pysn_tid_input = QLineEdit()
        self.pysn_tid_input.setPlaceholderText("Title ID (e.g. BCUS98114, NPUB30001, CUSA00419, PCSA00017)")
        self.pysn_tid_input.returnPressed.connect(self._run_pysn_update_lookup)
        ctrl_row.addWidget(self.pysn_tid_input, stretch=2)

        self.pysn_console_combo = QComboBox()
        self.pysn_console_combo.addItems(["PS3", "PS4", "PS Vita", "PS5"])
        self.pysn_console_combo.setMinimumWidth(95)
        ctrl_row.addWidget(self.pysn_console_combo)

        self.btn_pysn_updates = QPushButton("Lookup Updates")
        self.btn_pysn_updates.setObjectName("primaryButton")
        self.btn_pysn_updates.clicked.connect(self._run_pysn_update_lookup)
        ctrl_row.addWidget(self.btn_pysn_updates)

        self.btn_pysn_fw = QPushButton("Official Firmware")
        self.btn_pysn_fw.clicked.connect(self._run_pysn_firmware_lookup)
        ctrl_row.addWidget(self.btn_pysn_fw)

        self.btn_pysn_rpcs3 = QPushButton("Scan RPCS3")
        self.btn_pysn_rpcs3.setObjectName("ghostButton")
        self.btn_pysn_rpcs3.clicked.connect(self._run_rpcs3_scan)
        ctrl_row.addWidget(self.btn_pysn_rpcs3)
        layout.addWidget(ctrl_card)

        self.pysn_table = QTableWidget(0, 7)
        self.pysn_table.setHorizontalHeaderLabels(["Name", "Title ID", "Console", "Version", "Region", "Size", "Type"])
        self._style_table(self.pysn_table, row_height=36)
        self.pysn_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.pysn_table, stretch=1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.pysn_auto_merge_cb = QCheckBox("Auto-merge found items into Catalog")
        self.pysn_auto_merge_cb.setChecked(True)
        btn_row.addWidget(self.pysn_auto_merge_cb)
        btn_row.addStretch()

        btn_merge = QPushButton("Merge Selected")
        btn_merge.setObjectName("ghostButton")
        btn_merge.clicked.connect(self._merge_selected_pysn)
        btn_row.addWidget(btn_merge)

        btn_q_all = QPushButton("Queue All")
        btn_q_all.clicked.connect(self._queue_all_pysn)
        btn_row.addWidget(btn_q_all)

        btn_q_sel = QPushButton("Queue Selected")
        btn_q_sel.setObjectName("primaryButton")
        btn_q_sel.clicked.connect(self._queue_selected_pysn)
        btn_row.addWidget(btn_q_sel)
        layout.addLayout(btn_row)

        self.pysn_log = QPlainTextEdit()
        self.pysn_log.setReadOnly(True)
        self.pysn_log.setMaximumHeight(84)
        self.pysn_log.setPlaceholderText("PySN lookup activity log...")
        layout.addWidget(self.pysn_log)

        self.pages.addWidget(page)

    # ------------------------------------------------------------------ #
    # Page 2: Downloads Queue
    # ------------------------------------------------------------------ #
    def _build_downloads_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(12)

        hdr_row, title_row = self._make_page_header("Downloads")
        self.dl_summary_pill = QLabel("0 queued")
        self.dl_summary_pill.setObjectName("countPill")
        title_row.addWidget(self.dl_summary_pill)
        title_row.addStretch()

        btn_pause = QPushButton("Pause")
        btn_pause.clicked.connect(lambda: self._control_selected_downloads("pause"))
        hdr_row.addWidget(btn_pause)

        btn_resume = QPushButton("Resume")
        btn_resume.setObjectName("primaryButton")
        btn_resume.clicked.connect(lambda: self._control_selected_downloads("resume"))
        hdr_row.addWidget(btn_resume)

        btn_cancel = QPushButton("Cancel")
        btn_cancel.setObjectName("dangerButton")
        btn_cancel.clicked.connect(lambda: self._control_selected_downloads("cancel"))
        hdr_row.addWidget(btn_cancel)

        btn_clear = QPushButton("Clear Finished")
        btn_clear.setObjectName("ghostButton")
        btn_clear.clicked.connect(self._clear_finished_downloads)
        hdr_row.addWidget(btn_clear)

        btn_open_staging = QPushButton("Open Folder")
        btn_open_staging.setObjectName("ghostButton")
        btn_open_staging.setIcon(svg_icon("folder", "#94a3b8", "#ffffff", 14))
        btn_open_staging.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.staging_dir))))
        hdr_row.addWidget(btn_open_staging)
        layout.addLayout(hdr_row)

        self.dl_table = QTableWidget(0, 7)
        self.dl_table.setHorizontalHeaderLabels(["Item", "Status", "Progress", "Size", "Speed", "ETA", "Notes"])
        self._style_table(self.dl_table, row_height=38)
        self.dl_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.dl_table.setColumnWidth(1, 105)
        self.dl_table.setColumnWidth(2, 160)
        self.dl_table.setColumnWidth(3, 150)
        self.dl_table.setColumnWidth(4, 95)
        self.dl_table.setColumnWidth(5, 72)
        self.dl_table.setColumnWidth(6, 210)
        layout.addWidget(self.dl_table, stretch=1)

        self._dl_row_map: dict[str, int] = {}
        self.pages.addWidget(page)

    # ------------------------------------------------------------------ #
    # Page 3: My Library & PS3 Transfer Dock
    # ------------------------------------------------------------------ #
    def _build_library_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(12)

        # Page header
        hdr_row, title_row = self._make_page_header("My Library")
        self.lib_mode_pill = QLabel("Local")
        self.lib_mode_pill.setObjectName("modePillLocal")
        title_row.addWidget(self.lib_mode_pill)

        self.staged_summary_label = QLabel("0 games")
        self.staged_summary_label.setObjectName("countPill")
        title_row.addWidget(self.staged_summary_label)
        title_row.addStretch()

        btn_refresh_lib = QPushButton("Refresh")
        btn_refresh_lib.setObjectName("ghostButton")
        btn_refresh_lib.setIcon(svg_icon("refresh", "#94a3b8", "#ffffff", 14))
        btn_refresh_lib.clicked.connect(self.refresh_staged_files)
        hdr_row.addWidget(btn_refresh_lib)

        self.btn_rebuild_lib = QPushButton("Rebuild Index")
        self.btn_rebuild_lib.setObjectName("ghostButton")
        self.btn_rebuild_lib.clicked.connect(self._rebuild_library_index)
        hdr_row.addWidget(self.btn_rebuild_lib)

        self.btn_open_lib = QPushButton("Open Folder")
        self.btn_open_lib.setObjectName("ghostButton")
        self.btn_open_lib.setIcon(svg_icon("folder", "#908caa", "#faf8ff", 14))
        self.btn_open_lib.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.staging_dir))))
        hdr_row.addWidget(self.btn_open_lib)

        self.btn_delete_lib = QPushButton("Delete")
        self.btn_delete_lib.setObjectName("dangerButton")
        self.btn_delete_lib.setIcon(svg_icon("trash", "#ffd6e0", "#ffffff", 14))
        self.btn_delete_lib.setToolTip("Delete selected game bundle(s) from My Library")
        self.btn_delete_lib.clicked.connect(self._delete_selected_library_bundles)
        hdr_row.addWidget(self.btn_delete_lib)
        layout.addLayout(hdr_row)

        # Search input
        self.library_search_input = QLineEdit()
        self.library_search_input.setPlaceholderText("Filter library by game name, Title ID, region, or update version...")
        self.library_search_input.setClearButtonEnabled(True)
        self.library_search_input.textChanged.connect(self._render_library_table)
        layout.addWidget(self.library_search_input)

        # Library table
        self.staged_table = QTableWidget(0, 7)
        self.staged_table.setHorizontalHeaderLabels(["Game", "Title ID", "Region", "PKGs", "Updates", "RAPs", "Size"])
        self._style_table(self.staged_table, row_height=36)
        self.staged_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.staged_table.customContextMenuRequested.connect(self._show_library_context_menu)
        self.staged_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, w in ((1, 105), (2, 70), (3, 62), (4, 105), (5, 62), (6, 95)):
            self.staged_table.setColumnWidth(col, w)
        layout.addWidget(self.staged_table, stretch=1)

        # Bottom PS3 Transfer Dock (clean segmented card: Direct FTP Push | LAN PKGi Mirror)
        dock = QFrame()
        dock.setObjectName("card")
        dock_layout = QVBoxLayout(dock)
        dock_layout.setContentsMargins(16, 12, 16, 12)
        dock_layout.setSpacing(10)

        # Dock header: segmented mode switcher + shared PS3 connection fields
        dock_top = QHBoxLayout()
        dock_top.setSpacing(8)

        dock_seg = QFrame()
        dock_seg.setObjectName("segmentedContainer")
        ds_layout = QHBoxLayout(dock_seg)
        ds_layout.setContentsMargins(2, 2, 2, 2)
        ds_layout.setSpacing(2)

        self.dock_mode_group = QButtonGroup(self)
        self.dock_mode_group.setExclusive(True)

        self.btn_dock_ftp = QPushButton("PS3 FTP Push")
        self.btn_dock_ftp.setObjectName("segBtn")
        self.btn_dock_ftp.setCheckable(True)
        self.btn_dock_ftp.setChecked(True)
        self.btn_dock_ftp.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dock_ftp.clicked.connect(lambda: self.ps3_dock_stack.setCurrentIndex(0))

        self.btn_dock_mirror = QPushButton("LAN PKGi Mirror")
        self.btn_dock_mirror.setObjectName("segBtn")
        self.btn_dock_mirror.setCheckable(True)
        self.btn_dock_mirror.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dock_mirror.clicked.connect(lambda: self.ps3_dock_stack.setCurrentIndex(1))

        self.dock_mode_group.addButton(self.btn_dock_ftp, 0)
        self.dock_mode_group.addButton(self.btn_dock_mirror, 1)
        ds_layout.addWidget(self.btn_dock_ftp)
        ds_layout.addWidget(self.btn_dock_mirror)
        dock_top.addWidget(dock_seg)

        dock_top.addSpacing(8)
        ps3_lbl = QLabel("PS3 IP:")
        ps3_lbl.setObjectName("mutedLabel")
        dock_top.addWidget(ps3_lbl)

        self.ps3_ip_input = QLineEdit(self.settings.ps3_ftp_host)
        self.ps3_ip_input.setPlaceholderText("192.168.1.50")
        self.ps3_ip_input.setMinimumWidth(130)
        dock_top.addWidget(self.ps3_ip_input, stretch=2)

        self.ps3_port_input = QSpinBox()
        self.ps3_port_input.setRange(1, 65535)
        self.ps3_port_input.setValue(self.settings.ps3_ftp_port)
        self.ps3_port_input.setFixedWidth(74)
        dock_top.addWidget(self.ps3_port_input)

        self.ps3_user_input = QLineEdit(self.settings.ps3_ftp_user)
        self.ps3_user_input.setPlaceholderText("anonymous")
        self.ps3_user_input.setMaximumWidth(100)
        dock_top.addWidget(self.ps3_user_input)

        self.ps3_pass_input = QLineEdit(self.settings.ps3_ftp_password)
        self.ps3_pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.ps3_pass_input.setPlaceholderText("password")
        self.ps3_pass_input.setMaximumWidth(86)
        dock_top.addWidget(self.ps3_pass_input)
        dock_layout.addLayout(dock_top)

        self.ps3_dock_stack = QStackedWidget()

        # Sub-page 0: Direct PS3 FTP Push (Fast — default)
        ftp_panel = QWidget()
        fp_layout = QVBoxLayout(ftp_panel)
        fp_layout.setContentsMargins(0, 2, 0, 0)
        fp_layout.setSpacing(8)

        ftp_row = QHBoxLayout()
        ftp_row.setSpacing(10)
        self.btn_ps3_push_ftp = QPushButton("Push Selected → PS3 FTP")
        self.btn_ps3_push_ftp.setObjectName("primaryButton")
        self.btn_ps3_push_ftp.setIcon(svg_icon("upload", "#ffffff", "#ffffff", 15))
        self.btn_ps3_push_ftp.setToolTip(
            "Transfer selected game PKG(s) → /dev_hdd0/packages and RAP(s) → /dev_hdd0/exdata "
            "(runs directly from server in Remote Mode)"
        )
        self.btn_ps3_push_ftp.clicked.connect(self._push_library_to_ps3_ftp)
        ftp_row.addWidget(self.btn_ps3_push_ftp)

        self.btn_ps3_stop_ftp = QPushButton("Stop")
        self.btn_ps3_stop_ftp.setObjectName("dangerButton")
        self.btn_ps3_stop_ftp.setEnabled(False)
        self.btn_ps3_stop_ftp.clicked.connect(self._cancel_ps3_ftp)
        ftp_row.addWidget(self.btn_ps3_stop_ftp)

        self.ps3_ftp_status_label = QLabel("Idle · .pkg → /dev_hdd0/packages, .rap → /dev_hdd0/exdata")
        self.ps3_ftp_status_label.setObjectName("mutedLabel")
        ftp_row.addWidget(self.ps3_ftp_status_label, stretch=1)

        self.ps3_ftp_progress = QProgressBar()
        self.ps3_ftp_progress.setFixedWidth(220)
        self.ps3_ftp_progress.setValue(0)
        ftp_row.addWidget(self.ps3_ftp_progress)
        fp_layout.addLayout(ftp_row)
        self.ps3_dock_stack.addWidget(ftp_panel)

        # Sub-page 1: LAN PKGi Mirror & 1-click PS3 config.txt swap
        mirror_panel = QWidget()
        mp_layout = QVBoxLayout(mirror_panel)
        mp_layout.setContentsMargins(0, 2, 0, 0)
        mp_layout.setSpacing(8)

        m_row1 = QHBoxLayout()
        m_row1.setSpacing(8)
        self.lan_url_display = QLineEdit()
        self.lan_url_display.setReadOnly(True)
        self.lan_url_display.setPlaceholderText("Mirror stopped (or connect to Remote Server)")
        m_row1.addWidget(self.lan_url_display, stretch=1)

        self.lan_config_line = QLineEdit()
        self.lan_config_line.setVisible(False)

        btn_copy_lan = QPushButton("Copy config.txt")
        btn_copy_lan.setObjectName("ghostButton")
        btn_copy_lan.clicked.connect(lambda: QApplication.clipboard().setText(self.lan_config_line.text()))
        m_row1.addWidget(btn_copy_lan)

        self.btn_ps3_apply_mirror = QPushButton("Switch PS3 → Mirror")
        self.btn_ps3_apply_mirror.setObjectName("primaryButton")
        self.btn_ps3_apply_mirror.clicked.connect(self._apply_mirror_to_ps3)
        m_row1.addWidget(self.btn_ps3_apply_mirror)

        self.btn_ps3_restore_cfg = QPushButton("Restore Config")
        self.btn_ps3_restore_cfg.clicked.connect(self._restore_ps3_config)
        m_row1.addWidget(self.btn_ps3_restore_cfg)
        mp_layout.addLayout(m_row1)

        m_row2 = QHBoxLayout()
        m_row2.setSpacing(8)
        self.lan_port_label = QLabel("Local Mirror Port:")
        self.lan_port_label.setObjectName("mutedLabel")
        m_row2.addWidget(self.lan_port_label)
        self.lan_port_spin = QSpinBox()
        self.lan_port_spin.setRange(1024, 65535)
        self.lan_port_spin.setValue(self.settings.lan_server_port)
        self.lan_port_spin.setFixedWidth(84)
        m_row2.addWidget(self.lan_port_spin)

        self.btn_lan_toggle = QPushButton("Start Local Mirror")
        self.btn_lan_toggle.clicked.connect(self._toggle_lan_server)
        m_row2.addWidget(self.btn_lan_toggle)

        self.mirror_mode_label = QLabel("")
        self.mirror_mode_label.setObjectName("mutedLabel")
        m_row2.addWidget(self.mirror_mode_label, stretch=1)
        mp_layout.addLayout(m_row2)
        self.ps3_dock_stack.addWidget(mirror_panel)

        dock_layout.addWidget(self.ps3_dock_stack)
        layout.addWidget(dock)

        self.pages.addWidget(page)

    # ------------------------------------------------------------------ #
    # Page 4: SMB Archive (Dual-Pane: Local Library <-> Remote SMB Share)
    # ------------------------------------------------------------------ #
    def _build_smb_archive_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(12)

        hdr_row, _ = self._make_page_header(
            "SMB Archive",
            "Direct SMB2/SMB3 dual-pane sync — select local games on the left to upload directly to your share",
        )
        self.btn_smb_test = QPushButton("Test SMB")
        self.btn_smb_test.setObjectName("ghostButton")
        self.btn_smb_test.clicked.connect(self._test_smb_connection)
        hdr_row.addWidget(self.btn_smb_test)

        self.btn_load_arch = QPushButton("Load Index")
        self.btn_load_arch.setObjectName("ghostButton")
        self.btn_load_arch.clicked.connect(self.refresh_archive_index)
        hdr_row.addWidget(self.btn_load_arch)

        self.btn_rebuild_arch = QPushButton("Rebuild Index")
        self.btn_rebuild_arch.setObjectName("ghostButton")
        self.btn_rebuild_arch.clicked.connect(self._rebuild_archive_index)
        hdr_row.addWidget(self.btn_rebuild_arch)
        layout.addLayout(hdr_row)

        self.smb_remote_notice = QLabel(
            "Remote Backend Mode is active — your Remote Server's My Library IS your archive. "
            "Use this page only if you also want to browse or sync local PC bundles to a separate SMB share."
        )
        self.smb_remote_notice.setObjectName("noticeBanner")
        self.smb_remote_notice.setWordWrap(True)
        self.smb_remote_notice.setVisible(False)
        layout.addWidget(self.smb_remote_notice)

        # Compact SMB connection strip
        conn_card = QFrame()
        conn_card.setObjectName("card")
        smb_row1 = QHBoxLayout(conn_card)
        smb_row1.setContentsMargins(14, 10, 14, 10)
        smb_row1.setSpacing(8)

        self.smb_host_input = QLineEdit(self.settings.smb_host)
        self.smb_host_input.setPlaceholderText("Host (192.168.1.2 or smb://host/share/path)")
        smb_row1.addWidget(self.smb_host_input, stretch=3)

        self.smb_port_input = QSpinBox()
        self.smb_port_input.setRange(1, 65535)
        self.smb_port_input.setValue(self.settings.smb_port)
        self.smb_port_input.setFixedWidth(74)
        smb_row1.addWidget(self.smb_port_input)

        self.smb_share_input = QLineEdit(self.settings.smb_share)
        self.smb_share_input.setPlaceholderText("Share (drive4)")
        smb_row1.addWidget(self.smb_share_input, stretch=1)

        self.smb_path_input = QLineEdit(self.settings.smb_path)
        self.smb_path_input.setPlaceholderText("Subpath (ps3/PKGi)")
        smb_row1.addWidget(self.smb_path_input, stretch=2)

        self.smb_user_input = QLineEdit(self.settings.smb_username)
        self.smb_user_input.setPlaceholderText("User")
        self.smb_user_input.setMaximumWidth(105)
        smb_row1.addWidget(self.smb_user_input)

        self.smb_pass_input = QLineEdit(self.settings.smb_password)
        self.smb_pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.smb_pass_input.setPlaceholderText("Pass")
        self.smb_pass_input.setMaximumWidth(105)
        smb_row1.addWidget(self.smb_pass_input)
        layout.addWidget(conn_card)

        # Dual-pane splitter: Left = Local Library (this PC), Right = Remote SMB Archive
        dual = QSplitter(Qt.Orientation.Horizontal)
        dual.setHandleWidth(10)

        # Left pane: Local Library
        local_card = QFrame()
        local_card.setObjectName("card")
        lc_layout = QVBoxLayout(local_card)
        lc_layout.setContentsMargins(14, 12, 14, 12)
        lc_layout.setSpacing(8)

        lc_hdr_w = QWidget()
        lc_hdr_w.setFixedHeight(32)
        lc_hdr = QHBoxLayout(lc_hdr_w)
        lc_hdr.setContentsMargins(0, 0, 0, 0)
        lc_hdr.setSpacing(8)
        lc_title = QLabel("Local Library (This PC)")
        lc_title.setObjectName("sectionTitle")
        lc_hdr.addWidget(lc_title)
        self.smb_local_summary = QLabel("0 games")
        self.smb_local_summary.setObjectName("countPill")
        lc_hdr.addWidget(self.smb_local_summary)
        lc_hdr.addStretch()
        btn_ref_local = QPushButton("Refresh")
        btn_ref_local.setObjectName("ghostButton")
        btn_ref_local.setIcon(svg_icon("refresh", "#94a3b8", "#ffffff", 13))
        btn_ref_local.clicked.connect(self._refresh_smb_local_bundles)
        lc_hdr.addWidget(btn_ref_local)
        lc_layout.addWidget(lc_hdr_w)

        self.smb_local_search_input = QLineEdit()
        self.smb_local_search_input.setPlaceholderText("Filter local games...")
        self.smb_local_search_input.setClearButtonEnabled(True)
        self.smb_local_search_input.textChanged.connect(self._render_smb_local_table)
        lc_layout.addWidget(self.smb_local_search_input)

        self.smb_local_table = QTableWidget(0, 5)
        self.smb_local_table.setHorizontalHeaderLabels(["Game", "Title ID", "PKGs", "RAPs", "Size"])
        self._style_table(self.smb_local_table, row_height=34)
        self.smb_local_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.smb_local_table.customContextMenuRequested.connect(self._show_smb_local_context_menu)
        self.smb_local_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, w in ((1, 112), (2, 52), (3, 52), (4, 100)):
            self.smb_local_table.setColumnWidth(col, w)
        lc_layout.addWidget(self.smb_local_table, stretch=1)

        lc_foot_w = QWidget()
        lc_foot_w.setFixedHeight(36)
        lc_actions = QHBoxLayout(lc_foot_w)
        lc_actions.setContentsMargins(0, 0, 0, 0)
        lc_actions.setSpacing(6)
        self.archive_move_cb = QCheckBox("Move")
        self.archive_move_cb.setToolTip("Delete local bundle after successful SMB upload")
        self.archive_move_cb.setChecked(self.settings.archive_move_files)
        lc_actions.addWidget(self.archive_move_cb)

        self.btn_smb_del_local = QPushButton("Delete")
        self.btn_smb_del_local.setObjectName("dangerButton")
        self.btn_smb_del_local.setIcon(svg_icon("trash", "#ffd6e0", "#ffffff", 13))
        self.btn_smb_del_local.clicked.connect(self._delete_selected_smb_local_bundles)
        lc_actions.addWidget(self.btn_smb_del_local)
        lc_actions.addStretch()

        self.btn_archive_all = QPushButton("Upload All")
        self.btn_archive_all.clicked.connect(lambda: self._start_archive_transfer(selected_only=False))
        lc_actions.addWidget(self.btn_archive_all)

        self.btn_archive_sel = QPushButton("Upload →")
        self.btn_archive_sel.setObjectName("primaryButton")
        self.btn_archive_sel.clicked.connect(lambda: self._start_archive_transfer(selected_only=True))
        lc_actions.addWidget(self.btn_archive_sel)
        lc_layout.addWidget(lc_foot_w)
        dual.addWidget(local_card)

        # Right pane: Remote SMB Archive
        remote_card = QFrame()
        remote_card.setObjectName("card")
        rc_layout = QVBoxLayout(remote_card)
        rc_layout.setContentsMargins(14, 12, 14, 12)
        rc_layout.setSpacing(8)

        rc_hdr_w = QWidget()
        rc_hdr_w.setFixedHeight(32)
        rc_hdr = QHBoxLayout(rc_hdr_w)
        rc_hdr.setContentsMargins(0, 0, 0, 0)
        rc_hdr.setSpacing(8)
        rc_title = QLabel("SMB Archive (Share)")
        rc_title.setObjectName("sectionTitle")
        rc_hdr.addWidget(rc_title)
        self.archive_summary_label = QLabel("Not connected")
        self.archive_summary_label.setObjectName("countPill")
        rc_hdr.addWidget(self.archive_summary_label)
        rc_hdr.addStretch()
        btn_ref_smb = QPushButton("Refresh")
        btn_ref_smb.setObjectName("ghostButton")
        btn_ref_smb.setIcon(svg_icon("refresh", "#908caa", "#faf8ff", 13))
        btn_ref_smb.clicked.connect(self.refresh_archive_index)
        rc_hdr.addWidget(btn_ref_smb)
        rc_layout.addWidget(rc_hdr_w)

        self.archive_search_input = QLineEdit()
        self.archive_search_input.setPlaceholderText("Filter SMB archive...")
        self.archive_search_input.setClearButtonEnabled(True)
        self.archive_search_input.textChanged.connect(self._render_archive_table)
        rc_layout.addWidget(self.archive_search_input)

        self.archive_table = QTableWidget(0, 5)
        self.archive_table.setHorizontalHeaderLabels(["Game", "Title ID", "Updates", "RAPs", "Size"])
        self._style_table(self.archive_table, row_height=34)
        self.archive_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.archive_table.customContextMenuRequested.connect(self._show_smb_archive_context_menu)
        self.archive_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, w in ((1, 112), (2, 78), (3, 52), (4, 100)):
            self.archive_table.setColumnWidth(col, w)
        rc_layout.addWidget(self.archive_table, stretch=1)

        rc_foot_w = QWidget()
        rc_foot_w.setFixedHeight(36)
        rc_actions = QHBoxLayout(rc_foot_w)
        rc_actions.setContentsMargins(0, 0, 0, 0)
        rc_actions.setSpacing(6)

        self.btn_smb_restore = QPushButton("← Restore to Library")
        self.btn_smb_restore.setObjectName("primaryButton")
        self.btn_smb_restore.setToolTip("Download selected archived game(s) from SMB back into your Local Library")
        self.btn_smb_restore.clicked.connect(self._start_smb_restore_transfer)
        rc_actions.addWidget(self.btn_smb_restore)
        rc_actions.addStretch()

        self.btn_smb_delete = QPushButton("Delete")
        self.btn_smb_delete.setObjectName("dangerButton")
        self.btn_smb_delete.setIcon(svg_icon("trash", "#ffd6e0", "#ffffff", 13))
        self.btn_smb_delete.setToolTip("Permanently delete selected game bundle(s) from the SMB share")
        self.btn_smb_delete.clicked.connect(self._delete_selected_smb_archive_bundles)
        rc_actions.addWidget(self.btn_smb_delete)
        rc_layout.addWidget(rc_foot_w)
        dual.addWidget(remote_card)

        dual.setSizes([540, 540])
        layout.addWidget(dual, stretch=1)

        self.smb_progress = QProgressBar()
        layout.addWidget(self.smb_progress)

        self.transfer_log = QPlainTextEdit()
        self.transfer_log.setReadOnly(True)
        self.transfer_log.setMaximumHeight(74)
        self.transfer_log.setPlaceholderText("SMB transfer activity log...")
        layout.addWidget(self.transfer_log)

        self.pages.addWidget(page)

    # ------------------------------------------------------------------ #
    # Page 5: Settings (Clean 3-Card Scrollable Layout)
    # ------------------------------------------------------------------ #
    def _build_settings_tab(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(12)

        hdr_row, _ = self._make_page_header(
            "Settings",
            "Configure remote backend, storage paths, and multi-connection download engine",
        )
        save_btn = QPushButton("Save && Apply")
        save_btn.setObjectName("primaryButton")
        save_btn.clicked.connect(self._save_settings)
        hdr_row.addWidget(save_btn)
        layout.addLayout(hdr_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        c_layout = QVBoxLayout(container)
        c_layout.setContentsMargins(0, 0, 0, 8)
        c_layout.setSpacing(14)

        def _row_lbl(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setFixedWidth(136)
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return lbl

        def _make_card(title: str) -> tuple[QFrame, QFormLayout]:
            card = QFrame()
            card.setObjectName("card")
            v = QVBoxLayout(card)
            v.setContentsMargins(18, 14, 18, 16)
            v.setSpacing(12)
            t_lbl = QLabel(title)
            t_lbl.setObjectName("sectionTitle")
            v.addWidget(t_lbl)
            f = QFormLayout()
            f.setSpacing(10)
            f.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            v.addLayout(f)
            return card, f

        # Card 1: Backend & Remote Server
        card1, f1 = _make_card("Appearance & Backend")
        self.set_theme_combo = QComboBox()
        for key, pal in THEMES.items():
            self.set_theme_combo.addItem(pal["label"], key)
        t_idx = self.set_theme_combo.findData(self.settings.theme)
        if t_idx >= 0:
            self.set_theme_combo.setCurrentIndex(t_idx)
        self.set_theme_combo.currentIndexChanged.connect(
            lambda: self._apply_theme(self.set_theme_combo.currentData() or "rose_pine")
        )
        f1.addRow(_row_lbl("Color Theme:"), self.set_theme_combo)

        self.set_backend_mode = QComboBox()
        self.set_backend_mode.addItem("Local (Download & Serve from This PC)", "local")
        self.set_backend_mode.addItem("Remote Server (pkgi-pc-server CLI Backend)", "remote")
        mode_idx = self.set_backend_mode.findData(self.settings.backend_mode)
        if mode_idx >= 0:
            self.set_backend_mode.setCurrentIndex(mode_idx)
        f1.addRow(_row_lbl("Backend Mode:"), self.set_backend_mode)

        remote_row = QHBoxLayout()
        remote_row.setSpacing(8)
        self.set_remote_url = QLineEdit(self.settings.remote_server_url)
        self.set_remote_url.setPlaceholderText("http://192.168.1.2:8089")
        remote_row.addWidget(self.set_remote_url, stretch=2)
        self.set_remote_token = QLineEdit(self.settings.remote_api_token)
        self.set_remote_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.set_remote_token.setPlaceholderText("API token (optional)")
        remote_row.addWidget(self.set_remote_token, stretch=1)
        self.btn_test_remote = QPushButton("Test && Connect")
        self.btn_test_remote.clicked.connect(self._test_remote_server)
        remote_row.addWidget(self.btn_test_remote)
        f1.addRow(_row_lbl("Remote Server:"), remote_row)
        c_layout.addWidget(card1)

        # Card 2: Storage & Paths
        card2, f2 = _make_card("Storage & Targets")
        db_row = QHBoxLayout()
        db_row.setSpacing(8)
        self.set_db_dir = QLineEdit(self.settings.pkgi_dir)
        btn_browse_db = QPushButton("Browse...")
        btn_browse_db.setObjectName("ghostButton")
        btn_browse_db.clicked.connect(lambda: self._pick_dir(self.set_db_dir))
        db_row.addWidget(self.set_db_dir)
        db_row.addWidget(btn_browse_db)
        f2.addRow(_row_lbl("PKGi DB Folder:"), db_row)

        stg_row = QHBoxLayout()
        stg_row.setSpacing(8)
        self.set_staging_dir = QLineEdit(self.settings.staging_dir)
        btn_browse_stg = QPushButton("Browse...")
        btn_browse_stg.setObjectName("ghostButton")
        btn_browse_stg.clicked.connect(lambda: self._pick_dir(self.set_staging_dir))
        stg_row.addWidget(self.set_staging_dir)
        stg_row.addWidget(btn_browse_stg)
        f2.addRow(_row_lbl("Local Library:"), stg_row)

        smb_cfg_row = QHBoxLayout()
        smb_cfg_row.setSpacing(8)
        self.set_smb_host = QLineEdit(self.settings.smb_host)
        self.set_smb_host.setPlaceholderText("Host (192.168.1.2)")
        self.set_smb_share = QLineEdit(self.settings.smb_share)
        self.set_smb_share.setPlaceholderText("Share (drive4)")
        self.set_smb_path = QLineEdit(self.settings.smb_path)
        self.set_smb_path.setPlaceholderText("Path (ps3/PKGi)")
        smb_cfg_row.addWidget(self.set_smb_host, stretch=2)
        smb_cfg_row.addWidget(self.set_smb_share, stretch=1)
        smb_cfg_row.addWidget(self.set_smb_path, stretch=2)
        f2.addRow(_row_lbl("SMB Default:"), smb_cfg_row)

        rpcs3_row = QHBoxLayout()
        rpcs3_row.setSpacing(8)
        self.set_rpcs3_yml = QLineEdit(self.settings.rpcs3_games_yml)
        self.set_rpcs3_yml.setPlaceholderText("~/.config/rpcs3/games.yml (optional)")
        btn_browse_rpcs3 = QPushButton("Browse...")
        btn_browse_rpcs3.setObjectName("ghostButton")
        btn_browse_rpcs3.clicked.connect(self._pick_rpcs3_yml)
        rpcs3_row.addWidget(self.set_rpcs3_yml)
        rpcs3_row.addWidget(btn_browse_rpcs3)
        f2.addRow(_row_lbl("RPCS3 games.yml:"), rpcs3_row)
        c_layout.addWidget(card2)

        # Card 3: Download Engine & Verification
        card3, f3 = _make_card("Download Engine & Verification")
        self.set_engine_combo = QComboBox()
        self.set_engine_combo.addItem("aria2c (Embedded Multi-Connection)", "aria2")
        self.set_engine_combo.addItem("Free Download Manager (External FDM)", "fdm")
        self.set_engine_combo.addItem("Built-in Python (Fallback)", "builtin")
        eng_idx = self.set_engine_combo.findData(self.settings.download_engine)
        if eng_idx >= 0:
            self.set_engine_combo.setCurrentIndex(eng_idx)
        f3.addRow(_row_lbl("Engine:"), self.set_engine_combo)

        perf_row = QHBoxLayout()
        perf_row.setSpacing(12)
        perf_row.addWidget(QLabel("Connections/File:"))
        self.set_connections = QSpinBox()
        self.set_connections.setRange(1, 16)
        self.set_connections.setValue(self.settings.connections_per_file)
        perf_row.addWidget(self.set_connections)

        perf_row.addWidget(QLabel("Max Concurrent:"))
        self.set_concurrency = QSpinBox()
        self.set_concurrency.setRange(1, 16)
        self.set_concurrency.setValue(self.settings.max_concurrent_downloads)
        perf_row.addWidget(self.set_concurrency)

        perf_row.addWidget(QLabel("Chunk KB:"))
        self.set_chunk_kb = QSpinBox()
        self.set_chunk_kb.setRange(16, 4096)
        self.set_chunk_kb.setValue(self.settings.chunk_size_kb)
        perf_row.addWidget(self.set_chunk_kb)
        perf_row.addStretch()
        f3.addRow(_row_lbl("Concurrency:"), perf_row)

        self.set_verify = QCheckBox("Verify SHA-256 / Sony PS3-PKG SHA-1 checksums after download")
        self.set_verify.setChecked(self.settings.verify_hashes)
        f3.addRow(_row_lbl(""), self.set_verify)

        self.set_rap = QCheckBox("Auto-generate 16-byte .rap files inside each game bundle's exdata/")
        self.set_rap.setChecked(self.settings.auto_generate_rap)
        f3.addRow(_row_lbl(""), self.set_rap)

        self.set_combine_ps4 = QCheckBox("Auto-merge PySN PS4 split PKG pieces into a single .pkg")
        self.set_combine_ps4.setChecked(self.settings.combine_ps4_pieces)
        f3.addRow(_row_lbl(""), self.set_combine_ps4)
        c_layout.addWidget(card3)

        c_layout.addStretch()
        scroll.setWidget(container)
        layout.addWidget(scroll, stretch=1)

        self.pages.addWidget(page)

    # ------------------------------------------------------------------ #
    # Catalog Actions
    # ------------------------------------------------------------------ #
    def _seed_sample_if_empty(self) -> None:
        if any(self.db_dir.glob("*.txt")) or any(self.db_dir.glob("*.tsv")):
            return
        import sys

        meipass = getattr(sys, "_MEIPASS", None)
        sample_src = (
            (Path(meipass) / "sample_data")
            if meipass
            else (Path(__file__).resolve().parent.parent.parent / "sample_data")
        )
        if sample_src.exists():
            for f in sample_src.iterdir():
                if f.is_file():
                    shutil.copy2(f, self.db_dir / f.name)

    def reload_catalog(self) -> None:
        self.pkgi_config = load_pkgi_config(self.db_dir)
        items = load_all_catalogs(self.db_dir)
        self.catalog_model.set_items(items)
        self._update_catalog_count()
        self._set_status(f"Loaded {len(items)} catalog item(s) from {self.db_dir}")

    def _on_catalog_filter_changed(self) -> None:
        self.catalog_proxy.set_search_text(self.search_input.text())
        self.catalog_proxy.set_content_type(self.cat_combo.currentData())
        self.catalog_proxy.set_source_filter(self.source_combo.currentData())
        self._update_catalog_count()

    def _update_region_filter(self) -> None:
        active = {reg for reg, cb in self.region_checks.items() if cb.isChecked()}
        self.catalog_proxy.set_regions(active)
        self._update_catalog_count()

    def _update_catalog_count(self) -> None:
        shown = self.catalog_proxy.rowCount()
        total = self.catalog_model.total_count()
        self.catalog_count_label.setText(f"Showing {shown:,} of {total:,} items")

    def _selected_catalog_items(self) -> list[CatalogItem]:
        indexes = self.catalog_view.selectionModel().selectedRows()
        items: list[CatalogItem] = []
        for proxy_idx in indexes:
            src_idx = self.catalog_proxy.mapToSource(proxy_idx)
            it = self.catalog_model.item_at(src_idx.row())
            if it is not None:
                items.append(it)
        return items

    def _show_catalog_context_menu(self, pos) -> None:
        items = self._selected_catalog_items()
        if not items:
            return
        menu = QMenu(self)
        act_queue = QAction(f"Queue {len(items)} item(s) for download", self)
        act_queue.triggered.connect(self._queue_selected_catalog_items)
        menu.addAction(act_queue)

        if find_fdm(self.settings.fdm_path):
            act_fdm = QAction(f"Send {len(items)} item(s) to Free Download Manager (FDM)", self)
            act_fdm.triggered.connect(self._send_selected_to_fdm)
            menu.addAction(act_fdm)

        if len(items) == 1:
            it = items[0]
            act_details = QAction("View Details", self)
            act_details.triggered.connect(self._inspect_selected_item)
            menu.addAction(act_details)
            if it.title_id:
                act_upd = QAction(f"Check Official Updates for {it.title_id} (PySN)", self)
                act_upd.triggered.connect(lambda: self._lookup_and_merge_title_id(it.title_id, it.console))
                menu.addAction(act_upd)
            act_copy = QAction("Copy Download URL", self)
            act_copy.triggered.connect(lambda: QApplication.clipboard().setText(it.url))
            menu.addAction(act_copy)

        menu.exec(self.catalog_view.viewport().mapToGlobal(pos))

    def _inspect_selected_item(self) -> None:
        items = self._selected_catalog_items()
        if not items:
            return
        dlg = ItemDetailsDialog(
            items[0],
            parent=self,
            on_queue=self._enqueue_item,
            on_check_updates=self._lookup_and_merge_title_id,
        )
        dlg.exec()

    def _queue_selected_catalog_items(self) -> None:
        items = self._selected_catalog_items()
        if not items:
            return
        for it in items:
            self._enqueue_item(it)
        self._set_status(f"Queued {len(items)} item(s) for download.")

    def _send_selected_to_fdm(self) -> None:
        items = self._selected_catalog_items()
        if not items:
            return
        sent = 0
        last_msg = ""
        for it in items:
            ok, msg = self.downloader.send_item_to_fdm(it)
            last_msg = msg
            if ok:
                sent += 1
        self.refresh_staged_files()
        self._set_status(f"Sent {sent}/{len(items)} item(s) to FDM. {last_msg}")

    def _check_updates_for_selected(self) -> None:
        items = self._selected_catalog_items()
        tids = [(it.title_id, it.console) for it in items if it.title_id]
        if not tids:
            QMessageBox.information(self, "No Title ID", "Select at least one catalog item with a valid 9-char Title ID.")
            return
        for tid, console in tids[:5]:
            self._lookup_and_merge_title_id(tid, console)

    def _import_db_file(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import PKGi Database or NoPayStation TSV",
            str(Path.home()),
            "Catalog Files (*.txt *.tsv *.csv);;All Files (*)",
        )
        if not paths:
            return
        for p_str in paths:
            src = Path(p_str)
            shutil.copy2(src, self.db_dir / src.name)
        self.reload_catalog()

    def _open_config_dialog(self) -> None:
        dlg = PkgiConfigDialog(self.db_dir, self.pkgi_config, parent=self)
        if dlg.exec():
            self.pkgi_config = dlg.updated_config()
            save_pkgi_config(self.db_dir, self.pkgi_config)
            self._set_status(f"Saved {self.db_dir / 'config.txt'}")

    def _refresh_online_dbs(self) -> None:
        if not self.pkgi_config.urls:
            QMessageBox.information(
                self,
                "No Online DB URLs",
                "No URLs are configured in config.txt yet.\nClick 'DB Sources (config.txt)' to add your PKGi or TSV database URLs.",
            )
            return
        self.btn_refresh_db.setEnabled(False)
        self._set_status("Refreshing online PKGi databases...")

        def _worker():
            res = refresh_online_databases(
                self.db_dir,
                self.pkgi_config,
                progress_cb=lambda k, msg: self.signals.db_refresh_progress.emit(f"DB Sync [{k}]: {msg}"),
            )
            self.signals.db_refresh_done.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_db_refresh_done(self, results: dict) -> None:
        self.btn_refresh_db.setEnabled(True)
        self.reload_catalog()
        ok_count = sum(1 for ok, _ in results.values() if ok)
        fail_msgs = [msg for ok, msg in results.values() if not ok]
        summary = f"Refreshed {ok_count}/{len(results)} online database(s)."
        if fail_msgs:
            summary += " Errors: " + "; ".join(fail_msgs[:3])
        self._set_status(summary)

    # ------------------------------------------------------------------ #
    # PySN Official Updates & Firmware Actions
    # ------------------------------------------------------------------ #
    def _lookup_and_merge_title_id(self, title_id: str, console: str = "PS3") -> None:
        self._set_status(f"PySN: Looking up official updates for {title_id} ({console})...")
        self.pysn_log.appendPlainText(f"Looking up {title_id} ({console})...")

        def _worker():
            items, msg = self.pysn.lookup_title_updates(title_id, console)
            self.signals.pysn_results.emit(items, msg, True)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_pysn_update_lookup(self) -> None:
        tid = self.pysn_tid_input.text().strip().upper()
        console = self.pysn_console_combo.currentText()
        if not tid:
            return
        auto_merge = self.pysn_auto_merge_cb.isChecked()
        self._set_status(f"PySN: Looking up {tid} ({console})...")
        self.pysn_log.appendPlainText(f"Querying Sony update servers for {tid} ({console})...")

        def _worker():
            items, msg = self.pysn.lookup_title_updates(tid, console)
            self.signals.pysn_results.emit(items, msg, auto_merge)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_pysn_firmware_lookup(self) -> None:
        console = self.pysn_console_combo.currentText()
        auto_merge = self.pysn_auto_merge_cb.isChecked()
        self._set_status(f"PySN: Fetching official {console} firmware list...")
        self.pysn_log.appendPlainText(f"Fetching official {console} firmware from Sony...")

        def _worker():
            items = self.pysn.lookup_firmware(console)
            msg = f"Found {len(items)} official {console} firmware package(s)."
            self.signals.pysn_results.emit(items, msg, auto_merge)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_rpcs3_scan(self) -> None:
        yml_str = self.settings.rpcs3_games_yml.strip()
        if not yml_str:
            default_linux = Path.home() / ".config" / "rpcs3" / "games.yml"
            if default_linux.exists():
                yml_path = default_linux
            else:
                picked, _ = QFileDialog.getOpenFileName(self, "Select RPCS3 games.yml", str(Path.home()), "YAML (*.yml *.yaml)")
                if not picked:
                    return
                yml_path = Path(picked)
        else:
            yml_path = Path(yml_str)

        auto_merge = self.pysn_auto_merge_cb.isChecked()
        self._set_status(f"PySN: Scanning {yml_path}...")
        self.pysn_log.appendPlainText(f"Scanning RPCS3 games.yml: {yml_path}")

        def _worker():
            items, logs = self.pysn.scan_rpcs3_games_yml(yml_path)
            msg = f"RPCS3 scan complete: {len(items)} update(s) found across {len(logs)} title(s)."
            self.signals.pysn_results.emit(items, msg, auto_merge)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_pysn_results(self, items: list[CatalogItem], message: str, auto_merge: bool) -> None:
        self.pysn_log.appendPlainText(message)
        self._set_status(message)
        if items:
            self._pysn_items.extend(items)
            for it in items:
                r = self.pysn_table.rowCount()
                self.pysn_table.insertRow(r)
                self.pysn_table.setItem(r, 0, QTableWidgetItem(it.name))
                self.pysn_table.setItem(r, 1, QTableWidgetItem(it.title_id))
                self.pysn_table.setItem(r, 2, QTableWidgetItem(it.console))
                self.pysn_table.setItem(r, 3, QTableWidgetItem(it.version or "-"))
                self.pysn_table.setItem(r, 4, QTableWidgetItem(it.region.value))
                self.pysn_table.setItem(r, 5, QTableWidgetItem(format_bytes(it.size) if it.size else "Unknown"))
                self.pysn_table.setItem(r, 6, QTableWidgetItem(it.content_type.label))
            if auto_merge:
                added = self.catalog_model.merge_items(items)
                self._update_catalog_count()
                if added:
                    self.pysn_log.appendPlainText(f"Merged {added} new item(s) into main Catalog.")

    def _selected_pysn_items(self) -> list[CatalogItem]:
        rows = sorted({idx.row() for idx in self.pysn_table.selectionModel().selectedRows()})
        return [self._pysn_items[r] for r in rows if 0 <= r < len(self._pysn_items)]

    def _merge_selected_pysn(self) -> None:
        items = self._selected_pysn_items()
        if not items:
            return
        added = self.catalog_model.merge_items(items)
        self._update_catalog_count()
        self.pysn_log.appendPlainText(f"Merged {added} item(s) into Catalog.")

    def _queue_selected_pysn(self) -> None:
        items = self._selected_pysn_items()
        for it in items:
            self._enqueue_item(it)

    def _queue_all_pysn(self) -> None:
        for it in self._pysn_items:
            self._enqueue_item(it)

    # ------------------------------------------------------------------ #
    # Backend Mode Helpers (Local vs Remote CLI Server)
    # ------------------------------------------------------------------ #
    def _is_remote_mode(self) -> bool:
        return self.settings.backend_mode == "remote" and bool(self.settings.remote_server_url.strip())

    def _remote_client(self) -> RemoteBackendClient:
        return RemoteBackendClient(
            base_url=self.settings.remote_server_url,
            token=self.settings.remote_api_token,
        )

    def _switch_backend_mode(self, chosen: str) -> None:
        chosen = "remote" if chosen == "remote" else "local"
        if chosen == "remote":
            url = (
                self.set_remote_url.text().strip().rstrip("/")
                if hasattr(self, "set_remote_url")
                else self.settings.remote_server_url.strip().rstrip("/")
            )
            if not url:
                self.btn_mode_local.setChecked(True)
                self.btn_mode_remote.setChecked(False)
                self.navigate_to(5)  # Jump to Settings page
                self._set_status("Enter your Remote Server URL (e.g. http://192.168.1.2:8089) in Settings first.")
                return
            self.settings.remote_server_url = url
            if hasattr(self, "set_remote_token"):
                self.settings.remote_api_token = self.set_remote_token.text().strip()
        self.settings.backend_mode = chosen
        self.settings.save()
        self._remote_completed_ids.clear()
        self._apply_backend_mode_ui()
        self.refresh_staged_files()
        if chosen == "remote":
            self._poll_remote_queue()
            self._set_status(f"Switched to Remote Mode ({self.settings.remote_server_url}).")
        else:
            self.dl_table.setRowCount(0)
            self._dl_row_map.clear()
            for task in self.downloader.get_tasks():
                self._on_download_updated(task)
            self._update_dl_tab_title()
            self._set_status("Switched to Local Mode (This PC).")

    def _apply_backend_mode_ui(self) -> None:
        remote = self._is_remote_mode()
        # Keep sidebar segmented toggle and Settings dropdown in sync
        self.btn_mode_local.blockSignals(True)
        self.btn_mode_remote.blockSignals(True)
        self.btn_mode_local.setChecked(not remote)
        self.btn_mode_remote.setChecked(remote)
        self.btn_mode_local.blockSignals(False)
        self.btn_mode_remote.blockSignals(False)

        if hasattr(self, "set_backend_mode"):
            idx = self.set_backend_mode.findData("remote" if remote else "local")
            if idx >= 0:
                self.set_backend_mode.blockSignals(True)
                self.set_backend_mode.setCurrentIndex(idx)
                self.set_backend_mode.blockSignals(False)

        if remote:
            url = self.settings.remote_server_url.strip().rstrip("/")
            short_host = url.replace("http://", "").replace("https://", "")
            self.sidebar_mode_pill.setText("Remote")
            self.sidebar_mode_pill.setObjectName("modePillRemote")
            self.sidebar_backend_detail.setText(short_host or "Remote server")
            self.lib_mode_pill.setText(f"Remote · {short_host}")
            self.lib_mode_pill.setObjectName("modePillRemote")
            self.btn_open_lib.setEnabled(False)
            self.lan_port_label.setVisible(False)
            self.lan_port_spin.setVisible(False)
            self.btn_lan_toggle.setVisible(False)
            self.mirror_mode_label.setText("Hosted directly by pkgi-pc-server (always on).")
            mirror = self._remote_mirror_url or f"{url}/pkgi.txt"
            self.lan_url_display.setText(mirror)
            self.lan_config_line.setText(f"url {mirror}")
            self.smb_remote_notice.setVisible(True)
            self.nav_smb.setEnabled(False)
            self.nav_smb.setToolTip("Disabled in Remote Mode — your Remote Server's My Library is your archive")
            if self.pages.currentIndex() == 4:
                self.navigate_to(3)
        else:
            self.sidebar_mode_pill.setText("Local")
            self.sidebar_mode_pill.setObjectName("modePillLocal")
            self.sidebar_backend_detail.setText(self.downloader.active_engine_label)
            self.lib_mode_pill.setText("Local")
            self.lib_mode_pill.setObjectName("modePillLocal")
            self.btn_open_lib.setEnabled(True)
            self.lan_port_label.setVisible(True)
            self.lan_port_spin.setVisible(True)
            self.btn_lan_toggle.setVisible(True)
            self.mirror_mode_label.setText("")
            if self.lan_server.is_running:
                self.lan_url_display.setText(f"{self.lan_server.base_url}/pkgi.txt")
                self.lan_config_line.setText(f"url {self.lan_server.base_url}/pkgi.txt")
            else:
                self.lan_url_display.setText("")
                self.lan_config_line.setText("")
            self.smb_remote_notice.setVisible(False)
            self.nav_smb.setEnabled(True)
            self.nav_smb.setToolTip("")

        # Re-polish dynamic objectName pills so QSS updates immediately
        for lbl in (self.sidebar_mode_pill, self.lib_mode_pill):
            lbl.style().unpolish(lbl)
            lbl.style().polish(lbl)

    def _test_remote_server(self) -> None:
        url = self.set_remote_url.text().strip()
        tok = self.set_remote_token.text().strip()
        self.btn_test_remote.setEnabled(False)
        self._set_status(f"Testing remote pkgi-pc-server at {url}...")

        def _worker():
            ok, msg = RemoteBackendClient(url, tok).test_connection()
            self.signals.remote_test_done.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_remote_test_done(self, ok: bool, msg: str) -> None:
        self.btn_test_remote.setEnabled(True)
        self._set_status(msg)
        if ok:
            # Automatically save & activate Remote Mode on successful connection!
            self.settings.remote_server_url = self.set_remote_url.text().strip().rstrip("/")
            self.settings.remote_api_token = self.set_remote_token.text().strip()
            self.settings.backend_mode = "remote"
            self.settings.save()
            self._remote_completed_ids.clear()
            self._apply_backend_mode_ui()
            self.refresh_staged_files()
            self._poll_remote_queue()
            QMessageBox.information(
                self,
                "Remote Server Connected",
                f"{msg}\n\nSwitched to Remote Mode automatically — downloads and My Library now run on the server.",
            )
        else:
            QMessageBox.warning(self, "Remote Server Error", msg)

    def _poll_remote_queue(self) -> None:
        if not self._is_remote_mode():
            return
        client = self._remote_client()
        if not self._remote_poll_busy:
            self._remote_poll_busy = True

            def _worker():
                try:
                    tasks, stats = client.get_queue()
                    self.signals.remote_queue_done.emit(tasks, stats)
                except Exception:
                    self._remote_poll_busy = False

            threading.Thread(target=_worker, daemon=True).start()

        if not self._remote_ftp_poll_busy:
            self._remote_ftp_poll_busy = True

            def _ftp_worker():
                try:
                    st = client.get_ps3_push_status()
                    self.signals.remote_ftp_status.emit(st)
                except Exception:
                    self._remote_ftp_poll_busy = False

            threading.Thread(target=_ftp_worker, daemon=True).start()

    def _on_remote_queue_done(self, tasks: list, stats: dict) -> None:
        self._remote_poll_busy = False
        if not self._is_remote_mode():
            return

        self.dl_table.setRowCount(0)
        self._dl_row_map.clear()
        newly_completed = False
        for t in tasks:
            tid = str(t.get("task_id", ""))
            row = self.dl_table.rowCount()
            self.dl_table.insertRow(row)
            self._dl_row_map[tid] = row

            name_item = QTableWidgetItem(str(t.get("name", "")))
            name_item.setData(Qt.ItemDataRole.UserRole, tid)
            self.dl_table.setItem(row, 0, name_item)
            status = str(t.get("status", ""))
            self.dl_table.setItem(row, 1, QTableWidgetItem(status))

            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setValue(int(float(t.get("progress_pct", 0.0)) * 10))
            self.dl_table.setCellWidget(row, 2, bar)

            dl_b = int(t.get("downloaded_bytes", 0))
            tot_b = int(t.get("total_bytes", 0))
            tot_str = format_bytes(tot_b) if tot_b > 0 else "?"
            self.dl_table.setItem(row, 3, QTableWidgetItem(f"{format_bytes(dl_b)} / {tot_str}"))

            spd = float(t.get("speed_bps", 0.0))
            self.dl_table.setItem(row, 4, QTableWidgetItem(f"{spd / (1024 * 1024):.2f} MB/s" if spd > 0 else "-"))
            self.dl_table.setItem(row, 5, QTableWidgetItem(format_eta(t.get("eta_seconds"))))

            notes = []
            if t.get("error_message"):
                notes.append(str(t["error_message"]))
            else:
                if t.get("hash_verified") is True:
                    notes.append("Hash OK")
                if t.get("rap_path"):
                    notes.append("RAP staged")
            self.dl_table.setItem(row, 6, QTableWidgetItem(" | ".join(notes)))

            if status == DownloadStatus.COMPLETED.value and tid not in self._remote_completed_ids:
                self._remote_completed_ids.add(tid)
                newly_completed = True

        active = int(stats.get("active", 0))
        dl = int(stats.get("downloaded_bytes", 0))
        tot = int(stats.get("total_bytes", 0))
        speed = float(stats.get("speed_bps", 0.0))
        self._set_downloads_badge(active, len(tasks))
        if active > 0:
            self.agg_label.setText(f"Remote: {active} active · {format_bytes(dl)} / {format_bytes(tot)}")
            pct = int((dl / tot) * 100) if tot > 0 else 0
            self.agg_progress.setValue(min(100, pct))
            self.agg_speed_label.setText(f"{speed / (1024 * 1024):.2f} MB/s")
        else:
            self.agg_label.setText("Remote idle")
            self.agg_progress.setValue(100 if tot > 0 and dl >= tot else 0)
            self.agg_speed_label.setText("0.00 MB/s")

        if newly_completed:
            self.refresh_staged_files()

    def _on_remote_action_done(self, msg: str) -> None:
        self._set_status(msg)
        self._poll_remote_queue()

    # ------------------------------------------------------------------ #
    # Download Queue Actions
    # ------------------------------------------------------------------ #
    def _enqueue_item(self, item: CatalogItem) -> Optional[DownloadTask]:
        if self._is_remote_mode():
            client = self._remote_client()
            self._set_status(f"Sending '{item.name}' to remote server...")

            def _worker():
                try:
                    tids = client.enqueue([item])
                    self.signals.remote_action_done.emit(f"Queued '{item.name}' on remote server ({tids[0] if tids else 'ok'}).")
                except Exception as exc:
                    self.signals.remote_action_done.emit(f"Remote enqueue failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()
            return None

        task = self.downloader.enqueue(item)
        self._ensure_dl_row(task)
        self._update_dl_tab_title()
        return task

    def _ensure_dl_row(self, task: DownloadTask) -> int:
        if task.task_id in self._dl_row_map:
            return self._dl_row_map[task.task_id]
        row = self.dl_table.rowCount()
        self.dl_table.insertRow(row)
        self._dl_row_map[task.task_id] = row

        name_item = QTableWidgetItem(task.item.name)
        name_item.setData(Qt.ItemDataRole.UserRole, task.task_id)
        self.dl_table.setItem(row, 0, name_item)
        self.dl_table.setItem(row, 1, QTableWidgetItem(task.status.value))

        bar = QProgressBar()
        bar.setRange(0, 1000)
        bar.setValue(0)
        self.dl_table.setCellWidget(row, 2, bar)

        self.dl_table.setItem(row, 3, QTableWidgetItem(f"0 B / {format_bytes(task.total_bytes)}"))
        self.dl_table.setItem(row, 4, QTableWidgetItem("-"))
        self.dl_table.setItem(row, 5, QTableWidgetItem("--:--"))
        self.dl_table.setItem(row, 6, QTableWidgetItem(""))
        return row

    def _on_download_updated(self, task: DownloadTask) -> None:
        row = self._ensure_dl_row(task)
        self.dl_table.item(row, 1).setText(task.status.value)
        bar = self.dl_table.cellWidget(row, 2)
        if isinstance(bar, QProgressBar):
            bar.setValue(int(task.progress_fraction * 1000))
        tot_str = format_bytes(task.total_bytes) if task.total_bytes > 0 else "?"
        self.dl_table.item(row, 3).setText(f"{format_bytes(task.downloaded_bytes)} / {tot_str}")
        speed_str = f"{task.speed_bps / (1024 * 1024):.2f} MB/s" if task.speed_bps > 0 else "-"
        self.dl_table.item(row, 4).setText(speed_str)
        self.dl_table.item(row, 5).setText(format_eta(task.eta_seconds))

        notes = []
        if task.error_message:
            notes.append(task.error_message)
        else:
            if task.hash_verified is True:
                notes.append("Hash OK")
            if task.rap_path:
                notes.append("RAP staged")
        self.dl_table.item(row, 6).setText(" | ".join(notes))

        if task.status == DownloadStatus.COMPLETED:
            self.refresh_staged_files()
        self._update_dl_tab_title()

    def _control_selected_downloads(self, action: str) -> None:
        rows = sorted({idx.row() for idx in self.dl_table.selectionModel().selectedRows()})
        tids = []
        for r in rows:
            item = self.dl_table.item(r, 0)
            if item:
                tids.append(item.data(Qt.ItemDataRole.UserRole))
        if not tids:
            return

        if self._is_remote_mode():
            client = self._remote_client()

            def _worker():
                try:
                    for tid in tids:
                        if action == "pause":
                            client.pause_task(tid)
                        elif action == "resume":
                            client.resume_task(tid)
                        elif action == "cancel":
                            client.cancel_task(tid)
                    self.signals.remote_action_done.emit(f"Remote {action} sent for {len(tids)} task(s).")
                except Exception as exc:
                    self.signals.remote_action_done.emit(f"Remote {action} failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()
            return

        for tid in tids:
            if action == "pause":
                self.downloader.pause(tid)
            elif action == "resume":
                self.downloader.resume(tid)
            elif action == "cancel":
                self.downloader.cancel(tid)

    def _clear_finished_downloads(self) -> None:
        if self._is_remote_mode():
            client = self._remote_client()

            def _worker():
                try:
                    client.clear_finished()
                    self.signals.remote_action_done.emit("Cleared finished remote downloads.")
                except Exception as exc:
                    self.signals.remote_action_done.emit(f"Remote clear failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()
            return

        self.downloader.clear_finished()
        self.dl_table.setRowCount(0)
        self._dl_row_map.clear()
        for task in self.downloader.get_tasks():
            self._on_download_updated(task)
        self._update_dl_tab_title()

    def _set_downloads_badge(self, active: int, total: int) -> None:
        if total > 0:
            self.nav_downloads.setText(f"  Downloads  ({active}/{total})")
            self.dl_summary_pill.setText(f"{active} active · {total} total")
        else:
            self.nav_downloads.setText("  Downloads")
            self.dl_summary_pill.setText("0 queued")

    def _update_dl_tab_title(self) -> None:
        if self._is_remote_mode():
            return
        tasks = self.downloader.get_tasks()
        active = sum(1 for t in tasks if t.status in (DownloadStatus.QUEUED, DownloadStatus.DOWNLOADING, DownloadStatus.MERGING, DownloadStatus.VERIFYING))
        self._set_downloads_badge(active, len(tasks))

    def _refresh_aggregate_bar(self) -> None:
        if self._is_remote_mode():
            return
        dl, tot, speed, active = self.downloader.aggregate_stats()
        if active > 0:
            self.agg_label.setText(f"Downloading {active} · {format_bytes(dl)} / {format_bytes(tot)}")
            pct = int((dl / tot) * 100) if tot > 0 else 0
            self.agg_progress.setValue(min(100, pct))
            self.agg_speed_label.setText(f"{speed / (1024 * 1024):.2f} MB/s")
        else:
            self.agg_label.setText("Idle")
            self.agg_progress.setValue(100 if tot > 0 and dl >= tot else 0)
            self.agg_speed_label.setText("0.00 MB/s")

    # ------------------------------------------------------------------ #
    # My Library, Local PKGi Mirror & Separate SMB Archive Actions
    # ------------------------------------------------------------------ #
    def refresh_staged_files(self) -> None:
        if self._is_remote_mode():
            client = self._remote_client()
            self.staged_summary_label.setText("Loading remote library...")

            def _worker():
                try:
                    bundles, mirror_url = client.get_library()
                    self.signals.remote_library_done.emit(bundles, mirror_url, "")
                except Exception as exc:
                    self.signals.remote_library_done.emit([], "", f"Remote library error: {exc}")

            threading.Thread(target=_worker, daemon=True).start()
            return

        self._staged_bundles = scan_bundles(self.staging_dir)
        self._render_library_table()
        self._local_smb_bundles = list(self._staged_bundles)
        self._render_smb_local_table()
        if self.lan_server.is_running:
            generate_lan_pkgi_manifest(self.staging_dir, self.lan_server.base_url)

    def _rebuild_library_index(self) -> None:
        if self._is_remote_mode():
            client = self._remote_client()
            self.btn_rebuild_lib.setEnabled(False)
            self._set_status("Rebuilding remote index.json & pkgi.txt...")

            def _worker():
                try:
                    bundles, mirror_url = client.rebuild_library()
                    self.signals.remote_library_done.emit(bundles, mirror_url, f"Rebuilt remote library ({len(bundles)} game(s)).")
                except Exception as exc:
                    self.signals.remote_library_done.emit([], "", f"Remote rebuild failed: {exc}")

            threading.Thread(target=_worker, daemon=True).start()
            return

        self._staged_bundles = rebuild_index(self.staging_dir)
        self._render_library_table()
        if self.lan_server.is_running:
            generate_lan_pkgi_manifest(self.staging_dir, self.lan_server.base_url)
        self._set_status(f"Rebuilt local library index.json ({len(self._staged_bundles)} game(s)).")

    def _on_remote_library_done(self, bundles: list, mirror_url: str, msg: str) -> None:
        self.btn_rebuild_lib.setEnabled(True)
        if not self._is_remote_mode():
            return
        if msg and "error:" in msg.lower() or "failed:" in msg.lower():
            self.staged_summary_label.setText("Remote unreachable")
            self._set_status(msg)
            return
        self._staged_bundles = list(bundles)
        if mirror_url:
            self._remote_mirror_url = mirror_url
            self.lan_url_display.setText(mirror_url)
            self.lan_config_line.setText(f"url {mirror_url}")
        self._render_library_table()
        if msg:
            self._set_status(msg)

    def _render_library_table(self) -> None:
        query = self.library_search_input.text().strip().lower() if hasattr(self, "library_search_input") else ""
        filtered: list[BundleRecord] = []
        for rec in self._staged_bundles:
            if query:
                hay = f"{rec.game_name} {rec.title_id} {rec.region} {rec.update_versions} {rec.folder_name}".lower()
                if not all(tok in hay for tok in query.split()):
                    continue
            filtered.append(rec)
        self._filtered_library_bundles = filtered

        self.staged_table.setRowCount(0)
        total_sz = 0
        for rec in filtered:
            total_sz += rec.total_size
            r = self.staged_table.rowCount()
            self.staged_table.insertRow(r)
            self.staged_table.setItem(r, 0, QTableWidgetItem(rec.game_name))
            self.staged_table.setItem(r, 1, QTableWidgetItem(rec.title_id or "-"))
            self.staged_table.setItem(r, 2, QTableWidgetItem(rec.region))
            self.staged_table.setItem(r, 3, QTableWidgetItem(str(len(rec.packages))))
            self.staged_table.setItem(r, 4, QTableWidgetItem(rec.update_versions))
            self.staged_table.setItem(r, 5, QTableWidgetItem(str(len(rec.raps))))
            self.staged_table.setItem(r, 6, QTableWidgetItem(format_bytes(rec.total_size)))
        self.staged_summary_label.setText(f"{len(filtered)}/{len(self._staged_bundles)} game(s) — {format_bytes(total_sz)}")

    def _selected_staged_bundles(self) -> list[BundleRecord]:
        rows = sorted({idx.row() for idx in self.staged_table.selectionModel().selectedRows()})
        return [self._filtered_library_bundles[r] for r in rows if 0 <= r < len(self._filtered_library_bundles)]

    def _selected_archive_bundles(self) -> list[BundleRecord]:
        rows = sorted({idx.row() for idx in self.archive_table.selectionModel().selectedRows()})
        return [self._filtered_archive_bundles[r] for r in rows if 0 <= r < len(self._filtered_archive_bundles)]

    def _current_smb_target(self, persist: bool = False) -> SmbTarget:
        raw_host = self.smb_host_input.text().strip()
        port = self.smb_port_input.value()
        share = self.smb_share_input.text().strip()
        subpath = self.smb_path_input.text().strip()
        if raw_host.lower().startswith("smb://") or raw_host.startswith("\\\\"):
            p_host, p_port, p_share, p_sub = parse_smb_uri(raw_host)
            raw_host = p_host
            if p_port:
                port = p_port
            if p_share and not share:
                share = p_share
            if p_sub and (not subpath or subpath == "ps3/PKGi"):
                subpath = p_sub
            self.smb_host_input.setText(raw_host)
            self.smb_port_input.setValue(port)
            self.smb_share_input.setText(share)
            self.smb_path_input.setText(subpath)

        target = SmbTarget(
            host=raw_host,
            port=port,
            share=share,
            base_path=subpath,
            username=self.smb_user_input.text().strip(),
            password=self.smb_pass_input.text(),
        )
        if persist:
            self.settings.smb_host = target.host
            self.settings.smb_port = target.port
            self.settings.smb_share = target.share
            self.settings.smb_path = target.base_path
            self.settings.smb_username = target.username
            self.settings.smb_password = target.password
            self.set_smb_host.setText(target.host)
            self.set_smb_share.setText(target.share)
            self.set_smb_path.setText(target.base_path)
            self.settings.save()
        return target

    def _test_smb_connection(self) -> None:
        target = self._current_smb_target(persist=True)
        if not target.is_configured:
            QMessageBox.information(self, "SMB Not Configured", "Enter an SMB Host (e.g. 192.168.1.2) and Share (e.g. drive4) first.")
            return
        self.btn_smb_test.setEnabled(False)
        self.transfer_log.appendPlainText(f"Testing direct SMB connection to {target.display_uri}...")

        def _worker():
            ok, msg = SmbArchiveClient(target).test_connection()
            self.signals.smb_test_done.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_smb_test_done(self, ok: bool, msg: str) -> None:
        self.btn_smb_test.setEnabled(True)
        self.transfer_log.appendPlainText(msg)
        self._set_status(msg)
        if ok:
            self.refresh_archive_index()

    def refresh_archive_index(self) -> None:
        if not hasattr(self, "smb_host_input"):
            return
        target = self._current_smb_target(persist=False)
        if not target.is_configured:
            self._archive_bundles = []
            self._render_archive_table()
            if hasattr(self, "archive_summary_label"):
                self.archive_summary_label.setText("Set SMB Host & Share")
            return
        self.btn_load_arch.setEnabled(False)
        self.archive_summary_label.setText("Loading index.json over SMB...")

        def _worker():
            try:
                records = SmbArchiveClient(target).load_index()
                self.signals.smb_index_done.emit(records, f"Loaded {len(records)} bundle(s) from {target.display_uri}")
            except Exception as exc:
                self.signals.smb_index_done.emit([], f"SMB load failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _rebuild_archive_index(self) -> None:
        target = self._current_smb_target(persist=True)
        if not target.is_configured:
            QMessageBox.information(self, "SMB Not Configured", "Enter an SMB Host and Share first.")
            return
        self.btn_rebuild_arch.setEnabled(False)
        self.transfer_log.appendPlainText(f"Rebuilding remote index.json on {target.display_uri}...")

        def _worker():
            try:
                records = SmbArchiveClient(target).rebuild_index()
                self.signals.smb_index_done.emit(records, f"Rebuilt index.json on {target.display_uri} ({len(records)} bundle(s)).")
            except Exception as exc:
                self.signals.smb_index_done.emit([], f"SMB rebuild failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_smb_index_done(self, records: list, msg: str) -> None:
        self.btn_load_arch.setEnabled(True)
        self.btn_rebuild_arch.setEnabled(True)
        self._archive_bundles = list(records)
        self._render_archive_table()
        if "failed:" in msg.lower():
            self.archive_summary_label.setText("SMB error")
            self.transfer_log.appendPlainText(msg)
        else:
            self.transfer_log.appendPlainText(msg)
        self._set_status(msg)

    def _refresh_smb_local_bundles(self) -> None:
        self._local_smb_bundles = scan_bundles(self.staging_dir)
        self._render_smb_local_table()

    def _render_smb_local_table(self) -> None:
        query = self.smb_local_search_input.text().strip().lower() if hasattr(self, "smb_local_search_input") else ""
        filtered: list[BundleRecord] = []
        for rec in self._local_smb_bundles:
            if query:
                hay = f"{rec.game_name} {rec.title_id} {rec.region} {rec.update_versions} {rec.folder_name}".lower()
                if not all(tok in hay for tok in query.split()):
                    continue
            filtered.append(rec)
        self._filtered_smb_local_bundles = filtered

        if not hasattr(self, "smb_local_table"):
            return
        self.smb_local_table.setRowCount(0)
        total_sz = 0
        for rec in filtered:
            total_sz += rec.total_size
            r = self.smb_local_table.rowCount()
            self.smb_local_table.insertRow(r)
            self.smb_local_table.setItem(r, 0, QTableWidgetItem(rec.game_name))
            self.smb_local_table.setItem(r, 1, QTableWidgetItem(rec.title_id or "-"))
            self.smb_local_table.setItem(r, 2, QTableWidgetItem(str(len(rec.packages))))
            self.smb_local_table.setItem(r, 3, QTableWidgetItem(str(len(rec.raps))))
            self.smb_local_table.setItem(r, 4, QTableWidgetItem(format_bytes(rec.total_size)))
        self.smb_local_summary.setText(f"{len(filtered)}/{len(self._local_smb_bundles)} · {format_bytes(total_sz)}")

    def _selected_smb_local_bundles(self) -> list[BundleRecord]:
        rows = sorted({idx.row() for idx in self.smb_local_table.selectionModel().selectedRows()})
        return [self._filtered_smb_local_bundles[r] for r in rows if 0 <= r < len(self._filtered_smb_local_bundles)]

    def _render_archive_table(self) -> None:
        query = self.archive_search_input.text().strip().lower() if hasattr(self, "archive_search_input") else ""
        filtered: list[BundleRecord] = []
        for rec in self._archive_bundles:
            if query:
                hay = f"{rec.game_name} {rec.title_id} {rec.region} {rec.update_versions} {rec.folder_name}".lower()
                if not all(tok in hay for tok in query.split()):
                    continue
            filtered.append(rec)
        self._filtered_archive_bundles = filtered

        self.archive_table.setRowCount(0)
        total_sz = 0
        for rec in filtered:
            total_sz += rec.total_size
            r = self.archive_table.rowCount()
            self.archive_table.insertRow(r)
            self.archive_table.setItem(r, 0, QTableWidgetItem(rec.game_name))
            self.archive_table.setItem(r, 1, QTableWidgetItem(rec.title_id or "-"))
            self.archive_table.setItem(r, 2, QTableWidgetItem(rec.update_versions))
            self.archive_table.setItem(r, 3, QTableWidgetItem(str(len(rec.raps))))
            self.archive_table.setItem(r, 4, QTableWidgetItem(format_bytes(rec.total_size)))
        if hasattr(self, "archive_summary_label") and self.smb_host_input.text().strip() and self.smb_share_input.text().strip():
            self.archive_summary_label.setText(f"{len(filtered)}/{len(self._archive_bundles)} · {format_bytes(total_sz)}")

    def _start_archive_transfer(self, selected_only: bool) -> None:
        bundles = self._selected_smb_local_bundles() if selected_only else list(self._local_smb_bundles)
        if not bundles:
            QMessageBox.information(
                self,
                "No Local Games Selected",
                "Select one or more games from the Local Library (left table) to upload to SMB.",
            )
            return
        target = self._current_smb_target(persist=True)
        if not target.is_configured:
            QMessageBox.information(
                self,
                "SMB Target Not Configured",
                "Enter your SMB Host (e.g. 192.168.1.2), Share (e.g. drive4), and credentials first.",
            )
            return
        move_mode = self.archive_move_cb.isChecked()
        self.settings.archive_move_files = move_mode
        self.settings.save()

        self.btn_archive_sel.setEnabled(False)
        self.btn_archive_all.setEnabled(False)
        verb = "Moving" if move_mode else "Uploading"
        self.transfer_log.appendPlainText(f"{verb} {len(bundles)} bundle(s) over SMB -> {target.display_uri} ...")

        def _worker():
            archived_count = 0
            logs: list[str] = []
            client = SmbArchiveClient(target)
            for rec in bundles:
                try:
                    dest = client.upload_bundle(
                        rec.bundle_dir,
                        move=move_mode,
                        progress_cb=lambda msg, cur, tot: self.signals.archive_progress.emit(msg, cur, tot),
                    )
                    archived_count += 1
                    logs.append(f"Archived '{rec.game_name}' -> {dest}")
                except Exception as exc:
                    logs.append(f"Failed to archive '{rec.game_name}': {exc}")
            self.signals.archive_done.emit(archived_count, logs)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_archive_progress(self, msg: str, cur: int, tot: int) -> None:
        self._set_status(msg)
        if tot > 0:
            self.smb_progress.setValue(min(100, int((cur / tot) * 100)))

    def _on_archive_done(self, count: int, logs: list[str]) -> None:
        self.btn_archive_sel.setEnabled(True)
        self.btn_archive_all.setEnabled(True)
        self.btn_smb_restore.setEnabled(True)
        self.btn_smb_delete.setEnabled(True)
        self.smb_progress.setValue(100)
        for ln in logs:
            self.transfer_log.appendPlainText(ln)
        self.refresh_staged_files()
        self._refresh_smb_local_bundles()
        self.refresh_archive_index()
        self._set_status(f"SMB operation complete: {count} bundle(s) processed.")

    def _lookup_updates_for_bundle(self, rec: BundleRecord) -> None:
        if not rec.title_id:
            QMessageBox.information(self, "No Title ID", f"'{rec.game_name}' has no Title ID recorded.")
            return
        self.navigate_to(1)  # Updates & FW (PySN)
        self.pysn_tid_input.setText(rec.title_id)
        console = rec.console or "PS3"
        idx = self.pysn_console_combo.findText(console)
        if idx >= 0:
            self.pysn_console_combo.setCurrentIndex(idx)
        self._lookup_and_merge_title_id(rec.title_id, console)

    def _show_library_context_menu(self, pos) -> None:
        bundles = self._selected_staged_bundles()
        if not bundles:
            return
        menu = QMenu(self)
        first = bundles[0]
        if first.title_id:
            act_upd = QAction(f"Check Official Updates (PySN) — {first.title_id}", self)
            act_upd.triggered.connect(lambda: self._lookup_updates_for_bundle(first))
            menu.addAction(act_upd)

        act_ftp = QAction(f"Push {len(bundles)} game(s) → PS3 FTP", self)
        act_ftp.triggered.connect(self._push_library_to_ps3_ftp)
        menu.addAction(act_ftp)

        if not self._is_remote_mode() and first.bundle_dir.exists():
            act_open = QAction("Open Bundle Folder", self)
            act_open.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(first.bundle_dir))))
            menu.addAction(act_open)

        if first.title_id:
            act_copy = QAction(f"Copy Title ID ({first.title_id})", self)
            act_copy.triggered.connect(lambda: QApplication.clipboard().setText(first.title_id))
            menu.addAction(act_copy)

        menu.addSeparator()
        act_del = QAction(f"Delete {len(bundles)} game(s)...", self)
        act_del.triggered.connect(self._delete_selected_library_bundles)
        menu.addAction(act_del)
        menu.exec(self.staged_table.viewport().mapToGlobal(pos))

    def _show_smb_local_context_menu(self, pos) -> None:
        bundles = self._selected_smb_local_bundles()
        if not bundles:
            return
        menu = QMenu(self)
        first = bundles[0]
        act_up = QAction(f"Upload {len(bundles)} game(s) → SMB Archive", self)
        act_up.triggered.connect(lambda: self._start_archive_transfer(selected_only=True))
        menu.addAction(act_up)

        if first.title_id:
            act_upd = QAction(f"Check Official Updates (PySN) — {first.title_id}", self)
            act_upd.triggered.connect(lambda: self._lookup_updates_for_bundle(first))
            menu.addAction(act_upd)

        if first.bundle_dir.exists():
            act_open = QAction("Open Bundle Folder", self)
            act_open.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(first.bundle_dir))))
            menu.addAction(act_open)

        menu.addSeparator()
        act_del = QAction(f"Delete {len(bundles)} local game(s)...", self)
        act_del.triggered.connect(self._delete_selected_smb_local_bundles)
        menu.addAction(act_del)
        menu.exec(self.smb_local_table.viewport().mapToGlobal(pos))

    def _show_smb_archive_context_menu(self, pos) -> None:
        bundles = self._selected_archive_bundles()
        if not bundles:
            return
        menu = QMenu(self)
        first = bundles[0]
        act_dl = QAction(f"← Restore {len(bundles)} game(s) to Local Library", self)
        act_dl.triggered.connect(self._start_smb_restore_transfer)
        menu.addAction(act_dl)

        if first.title_id:
            act_upd = QAction(f"Check Official Updates (PySN) — {first.title_id}", self)
            act_upd.triggered.connect(lambda: self._lookup_updates_for_bundle(first))
            menu.addAction(act_upd)
            act_copy = QAction(f"Copy Title ID ({first.title_id})", self)
            act_copy.triggered.connect(lambda: QApplication.clipboard().setText(first.title_id))
            menu.addAction(act_copy)

        menu.addSeparator()
        act_del = QAction(f"Delete {len(bundles)} game(s) from SMB Archive...", self)
        act_del.triggered.connect(self._delete_selected_smb_archive_bundles)
        menu.addAction(act_del)
        menu.exec(self.archive_table.viewport().mapToGlobal(pos))

    def _delete_local_bundles(self, bundles: list[BundleRecord]) -> None:
        names = "\n".join(f"• {b.game_name} ({b.folder_name})" for b in bundles[:10])
        if len(bundles) > 10:
            names += f"\n... and {len(bundles) - 10} more"
        reply = QMessageBox.question(
            self,
            "Delete Local Game(s)",
            f"Permanently delete {len(bundles)} local game bundle(s) from disk?\n\n{names}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        deleted = 0
        for rec in bundles:
            if rec.bundle_dir.exists():
                shutil.rmtree(rec.bundle_dir, ignore_errors=False)
                deleted += 1
        rebuild_index(self.staging_dir)
        self.refresh_staged_files()
        self._refresh_smb_local_bundles()
        self._set_status(f"Deleted {deleted} local game bundle(s).")

    def _delete_selected_library_bundles(self) -> None:
        bundles = self._selected_staged_bundles()
        if not bundles:
            QMessageBox.information(self, "No Games Selected", "Select one or more games in My Library to delete.")
            return
        if not self._is_remote_mode():
            self._delete_local_bundles(bundles)
            return

        names = "\n".join(f"• {b.game_name} ({b.folder_name})" for b in bundles[:10])
        if len(bundles) > 10:
            names += f"\n... and {len(bundles) - 10} more"
        reply = QMessageBox.question(
            self,
            "Delete Remote Game(s)",
            f"Permanently delete {len(bundles)} game bundle(s) from the Remote Server?\n\n{names}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        client = self._remote_client()
        folders = [b.folder_name for b in bundles]
        self._set_status(f"Deleting {len(folders)} remote bundle(s)...")

        def _worker():
            try:
                deleted, updated, mirror_url = client.delete_bundles(folders)
                self.signals.remote_library_done.emit(
                    updated,
                    mirror_url,
                    f"Deleted {len(deleted)} remote game bundle(s).",
                )
            except Exception as exc:
                self.signals.remote_action_done.emit(f"Remote delete failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _delete_selected_smb_local_bundles(self) -> None:
        bundles = self._selected_smb_local_bundles()
        if not bundles:
            QMessageBox.information(self, "No Local Games Selected", "Select one or more local games on the left to delete.")
            return
        self._delete_local_bundles(bundles)

    def _start_smb_restore_transfer(self) -> None:
        bundles = self._selected_archive_bundles()
        if not bundles:
            QMessageBox.information(
                self,
                "No Archived Games Selected",
                "Select one or more games from the SMB Archive (right table) to restore to your Local Library.",
            )
            return
        target = self._current_smb_target(persist=True)
        if not target.is_configured:
            QMessageBox.information(self, "SMB Target Not Configured", "Enter your SMB Host, Share, and credentials first.")
            return

        self.btn_archive_sel.setEnabled(False)
        self.btn_archive_all.setEnabled(False)
        self.btn_smb_restore.setEnabled(False)
        self.btn_smb_delete.setEnabled(False)
        self.smb_progress.setValue(0)
        self.transfer_log.appendPlainText(f"Restoring {len(bundles)} bundle(s) from SMB -> {self.staging_dir} ...")

        def _worker():
            restored = 0
            logs: list[str] = []
            client = SmbArchiveClient(target)
            for rec in bundles:
                try:
                    dest = client.download_bundle(
                        rec.folder_name,
                        self.staging_dir,
                        progress_cb=lambda msg, cur, tot: self.signals.archive_progress.emit(msg, cur, tot),
                    )
                    restored += 1
                    logs.append(f"Restored '{rec.game_name}' -> {dest}")
                except Exception as exc:
                    logs.append(f"Failed to restore '{rec.game_name}': {exc}")
            self.signals.archive_done.emit(restored, logs)

        threading.Thread(target=_worker, daemon=True).start()

    def _delete_selected_smb_archive_bundles(self) -> None:
        bundles = self._selected_archive_bundles()
        if not bundles:
            QMessageBox.information(
                self,
                "No Archived Games Selected",
                "Select one or more games from the SMB Archive (right table) to delete.",
            )
            return
        target = self._current_smb_target(persist=True)
        if not target.is_configured:
            QMessageBox.information(self, "SMB Target Not Configured", "Enter your SMB Host, Share, and credentials first.")
            return

        names = "\n".join(f"• {b.game_name} ({b.folder_name})" for b in bundles[:10])
        if len(bundles) > 10:
            names += f"\n... and {len(bundles) - 10} more"
        reply = QMessageBox.question(
            self,
            "Delete from SMB Archive",
            f"Permanently delete {len(bundles)} game bundle(s) from {target.display_uri}?\n\n{names}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self.btn_archive_sel.setEnabled(False)
        self.btn_archive_all.setEnabled(False)
        self.btn_smb_restore.setEnabled(False)
        self.btn_smb_delete.setEnabled(False)
        self.transfer_log.appendPlainText(f"Deleting {len(bundles)} bundle(s) from {target.display_uri} ...")

        def _worker():
            deleted = 0
            logs: list[str] = []
            client = SmbArchiveClient(target)
            for rec in bundles:
                try:
                    client.delete_bundle(rec.folder_name)
                    deleted += 1
                    logs.append(f"Deleted '{rec.game_name}' from SMB archive")
                except Exception as exc:
                    logs.append(f"Failed to delete '{rec.game_name}': {exc}")
            self.signals.archive_done.emit(deleted, logs)

        threading.Thread(target=_worker, daemon=True).start()

    def _toggle_lan_server(self) -> None:
        if self.lan_server.is_running:
            self.lan_server.stop()
            self.btn_lan_toggle.setText("Start Local Mirror")
            self.lan_url_display.setText("")
            self.lan_config_line.setText("")
            self._set_status("Local PKGi mirror stopped.")
            return

        port = self.lan_port_spin.value()
        self.lan_server = LanHttpServer(self.staging_dir, port=port)
        try:
            base_url = self.lan_server.start()
        except Exception as exc:
            QMessageBox.critical(self, "Local Mirror Error", f"Could not bind port {port}: {exc}")
            return
        self.btn_lan_toggle.setText("Stop Local Mirror")
        self.lan_url_display.setText(f"{base_url}/pkgi.txt")
        self.lan_config_line.setText(f"url {base_url}/pkgi.txt")
        self._set_status(f"Local PKGi mirror listening at {base_url}/pkgi.txt")

    def _apply_mirror_to_ps3(self) -> None:
        mirror_url = self.lan_url_display.text().strip()
        if not mirror_url:
            QMessageBox.information(
                self,
                "Mirror Not Active",
                "Start the Local Mirror or switch to Remote Server first so there is a pkgi.txt URL to write to the PS3.",
            )
            return
        host = self.ps3_ip_input.text().strip()
        port = self.ps3_port_input.value()
        user = self.ps3_user_input.text().strip() or "anonymous"
        pwd = self.ps3_pass_input.text()
        self.settings.ps3_ftp_host = host
        self.settings.ps3_ftp_port = port
        self.settings.ps3_ftp_user = user
        self.settings.ps3_ftp_password = pwd
        self.settings.save()

        self.btn_ps3_apply_mirror.setEnabled(False)
        self.btn_ps3_restore_cfg.setEnabled(False)
        self._set_status(f"Updating PS3 PKGi config.txt at {host}:{port} -> {mirror_url}...")

        def _worker():
            ok, msg = PS3FtpTransfer.apply_pkgi_mirror_config(
                host=host,
                port=port,
                user=user,
                password=pwd,
                mirror_url=mirror_url,
                webman_notify=self.settings.webman_notify,
            )
            self.signals.ps3_config_done.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _restore_ps3_config(self) -> None:
        host = self.ps3_ip_input.text().strip()
        port = self.ps3_port_input.value()
        user = self.ps3_user_input.text().strip() or "anonymous"
        pwd = self.ps3_pass_input.text()
        self.settings.ps3_ftp_host = host
        self.settings.ps3_ftp_port = port
        self.settings.ps3_ftp_user = user
        self.settings.ps3_ftp_password = pwd
        self.settings.save()

        self.btn_ps3_apply_mirror.setEnabled(False)
        self.btn_ps3_restore_cfg.setEnabled(False)
        self._set_status(f"Restoring original PS3 PKGi config.txt on {host}:{port}...")

        def _worker():
            ok, msg = PS3FtpTransfer.restore_pkgi_config(
                host=host,
                port=port,
                user=user,
                password=pwd,
                webman_notify=self.settings.webman_notify,
            )
            self.signals.ps3_config_done.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_ps3_config_done(self, ok: bool, msg: str) -> None:
        self.btn_ps3_apply_mirror.setEnabled(True)
        self.btn_ps3_restore_cfg.setEnabled(True)
        self._set_status(msg)
        if ok:
            QMessageBox.information(self, "PS3 PKGi Configured", msg)
        else:
            QMessageBox.warning(self, "PS3 FTP Error", msg)

    def _push_library_to_ps3_ftp(self) -> None:
        bundles = self._selected_staged_bundles()
        if not bundles:
            QMessageBox.information(self, "No Games Selected", "Select one or more games in My Library to push to your PS3 via FTP.")
            return
        host = self.ps3_ip_input.text().strip()
        if not host:
            QMessageBox.information(self, "PS3 IP Missing", "Enter your PS3 IP address first.")
            return
        port = self.ps3_port_input.value()
        user = self.ps3_user_input.text().strip() or "anonymous"
        pwd = self.ps3_pass_input.text()
        self.settings.ps3_ftp_host = host
        self.settings.ps3_ftp_port = port
        self.settings.ps3_ftp_user = user
        self.settings.ps3_ftp_password = pwd
        self.settings.save()

        self.btn_ps3_push_ftp.setEnabled(False)
        self.btn_ps3_stop_ftp.setEnabled(True)
        self.ps3_ftp_progress.setValue(0)

        if self._is_remote_mode():
            client = self._remote_client()
            folders = [b.folder_name for b in bundles]
            self.ps3_ftp_status_label.setText(f"Starting server-to-PS3 FTP push ({len(folders)} game(s)) -> {host}:{port}...")

            def _worker():
                try:
                    ok, msg = client.start_ps3_push(
                        host=host,
                        port=port,
                        user=user,
                        password=pwd,
                        folders=folders,
                        packages_dir=self.settings.ps3_ftp_packages_dir,
                        exdata_dir=self.settings.ps3_ftp_exdata_dir,
                        webman_notify=self.settings.webman_notify,
                    )
                    if not ok:
                        self.signals.ps3_ftp_done.emit(0, [msg])
                    else:
                        self.signals.remote_action_done.emit(msg)
                except Exception as exc:
                    self.signals.ps3_ftp_done.emit(0, [f"Remote PS3 FTP push failed: {exc}"])

            threading.Thread(target=_worker, daemon=True).start()
            return

        files = []
        for rec in bundles:
            files.extend(scan_bundle_files(rec.bundle_dir))
        if not files:
            self.btn_ps3_push_ftp.setEnabled(True)
            self.btn_ps3_stop_ftp.setEnabled(False)
            QMessageBox.information(self, "No PKG/RAP Files", "No .pkg or .rap files found in the selected game(s).")
            return

        self._local_ftp_cancel.clear()
        self.ps3_ftp_status_label.setText(f"Pushing {len(files)} file(s) to PS3 {host}:{port}...")

        def _local_worker():
            try:
                uploaded, logs = PS3FtpTransfer.push_files(
                    host=host,
                    port=port,
                    user=user,
                    password=pwd,
                    files=files,
                    packages_dir=self.settings.ps3_ftp_packages_dir,
                    exdata_dir=self.settings.ps3_ftp_exdata_dir,
                    progress_cb=lambda m, sent, tot, spd: self.signals.ps3_ftp_progress.emit(m, sent, tot, spd),
                    cancel_event=self._local_ftp_cancel,
                    webman_notify=self.settings.webman_notify,
                )
            except Exception as exc:
                uploaded, logs = 0, [f"PS3 FTP error: {exc}"]
            self.signals.ps3_ftp_done.emit(uploaded, logs)

        threading.Thread(target=_local_worker, daemon=True).start()

    def _cancel_ps3_ftp(self) -> None:
        if self._is_remote_mode():
            client = self._remote_client()
            threading.Thread(target=lambda: client.cancel_ps3_push(), daemon=True).start()
        else:
            self._local_ftp_cancel.set()
        self.ps3_ftp_status_label.setText("Cancelling PS3 FTP transfer...")

    def _on_ps3_ftp_progress(self, msg: str, sent: int, tot: int, speed_bps: float) -> None:
        pct = int((sent / tot) * 100) if tot > 0 else 0
        self.ps3_ftp_progress.setValue(min(100, pct))
        line = f"{msg} ({pct}% — {speed_bps / (1024 * 1024):.2f} MB/s)"
        self.ps3_ftp_status_label.setText(line)
        self._set_status(line)

    def _on_ps3_ftp_done(self, uploaded: int, logs: list[str]) -> None:
        self.btn_ps3_push_ftp.setEnabled(True)
        self.btn_ps3_stop_ftp.setEnabled(False)
        if uploaded > 0:
            self.ps3_ftp_progress.setValue(100)
        summary = logs[-1] if logs else f"PS3 FTP transfer complete: {uploaded} file(s)."
        self.ps3_ftp_status_label.setText(summary)
        self._set_status(summary)

    def _on_remote_ftp_status(self, st: dict) -> None:
        self._remote_ftp_poll_busy = False
        if not self._is_remote_mode():
            return
        running = bool(st.get("running"))
        msg = str(st.get("message", "Idle"))
        sent = int(st.get("sent_bytes", 0))
        tot = int(st.get("total_bytes", 0))
        spd = float(st.get("speed_bps", 0.0))

        if running:
            self._remote_ftp_was_running = True
            self.btn_ps3_push_ftp.setEnabled(False)
            self.btn_ps3_stop_ftp.setEnabled(True)
            pct = int((sent / tot) * 100) if tot > 0 else 0
            self.ps3_ftp_progress.setValue(min(100, pct))
            spd_str = f" — {spd / (1024 * 1024):.2f} MB/s" if spd > 0 else ""
            self.ps3_ftp_status_label.setText(f"[Server FTP] {msg} ({pct}%{spd_str})")
        elif self._remote_ftp_was_running:
            self._remote_ftp_was_running = False
            self.btn_ps3_push_ftp.setEnabled(True)
            self.btn_ps3_stop_ftp.setEnabled(False)
            self.ps3_ftp_progress.setValue(100 if int(st.get("uploaded", 0)) > 0 else 0)
            self.ps3_ftp_status_label.setText(f"[Server FTP] {msg}")
            self._set_status(msg)

    # ------------------------------------------------------------------ #
    # Settings Actions
    # ------------------------------------------------------------------ #
    def _pick_dir(self, target_input: QLineEdit) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Directory", target_input.text() or str(Path.home()))
        if chosen:
            target_input.setText(chosen)

    def _pick_rpcs3_yml(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "Select RPCS3 games.yml", str(Path.home()), "YAML (*.yml *.yaml)")
        if chosen:
            self.set_rpcs3_yml.setText(chosen)

    def _save_settings(self) -> None:
        self.settings.theme = self.set_theme_combo.currentData() or "rose_pine"
        self._apply_theme(self.settings.theme)
        self.settings.backend_mode = self.set_backend_mode.currentData() or "local"
        self.settings.remote_server_url = self.set_remote_url.text().strip().rstrip("/")
        self.settings.remote_api_token = self.set_remote_token.text().strip()
        self.settings.pkgi_dir = self.set_db_dir.text().strip() or self.settings.pkgi_dir
        self.settings.staging_dir = self.set_staging_dir.text().strip() or self.settings.staging_dir
        self.settings.smb_host = self.set_smb_host.text().strip()
        self.settings.smb_share = self.set_smb_share.text().strip()
        self.settings.smb_path = self.set_smb_path.text().strip()
        self.smb_host_input.setText(self.settings.smb_host)
        self.smb_share_input.setText(self.settings.smb_share)
        self.smb_path_input.setText(self.settings.smb_path)
        self.settings.rpcs3_games_yml = self.set_rpcs3_yml.text().strip()
        self.settings.download_engine = self.set_engine_combo.currentData()
        self.settings.connections_per_file = self.set_connections.value()
        self.settings.max_concurrent_downloads = self.set_concurrency.value()
        self.settings.chunk_size_kb = self.set_chunk_kb.value()
        self.settings.verify_hashes = self.set_verify.isChecked()
        self.settings.auto_generate_rap = self.set_rap.isChecked()
        self.settings.combine_ps4_pieces = self.set_combine_ps4.isChecked()
        self.settings.save()

        self.db_dir = Path(self.settings.pkgi_dir)
        self.staging_dir = Path(self.settings.staging_dir)
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

        self.downloader.configure(
            staging_dir=self.staging_dir,
            engine=self.settings.download_engine,
            connections_per_file=self.settings.connections_per_file,
            max_workers=self.settings.max_concurrent_downloads,
            chunk_size_kb=self.settings.chunk_size_kb,
            verify_hashes=self.settings.verify_hashes,
            auto_generate_rap=self.settings.auto_generate_rap,
            combine_ps4_pieces=self.settings.combine_ps4_pieces,
        )
        self._remote_completed_ids.clear()
        self._apply_backend_mode_ui()
        self.reload_catalog()
        self.refresh_staged_files()
        self._refresh_smb_local_bundles()
        self.refresh_archive_index()
        if self._is_remote_mode():
            self._poll_remote_queue()
        self._set_status("Settings saved and applied.")

    def _set_status(self, message: str) -> None:
        if hasattr(self, "status_label"):
            self.status_label.setText(message)

    def closeEvent(self, event) -> None:
        self.lan_server.stop()
        self.downloader.shutdown()
        super().closeEvent(event)
