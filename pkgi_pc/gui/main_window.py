"""Main PySide6 desktop window for PKGi-PC."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QAction
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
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
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import __app_name__, __version__
from ..archive import (
    BundleRecord,
    scan_bundle_files,
    scan_bundles,
)
from ..aria2_engine import find_fdm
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
from .theme import DARK_STYLESHEET


class _BridgeSignals(QObject):
    """Thread-safe signal bridge from background workers to the Qt UI thread."""

    download_updated = Signal(object)  # DownloadTask
    db_refresh_done = Signal(dict)  # dict[key, (ok, msg)]
    db_refresh_progress = Signal(str)
    pysn_results = Signal(list, str, bool)  # items, message, auto_merge
    ftp_progress = Signal(str, int, int, float)
    ftp_done = Signal(int, list)
    ftp_test_done = Signal(bool, str)
    archive_progress = Signal(str, int, int)
    archive_done = Signal(int, list)
    smb_test_done = Signal(bool, str)
    smb_index_done = Signal(list, str)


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
        self._ftp_cancel = threading.Event()
        self._staged_bundles: list[BundleRecord] = []
        self._archive_bundles: list[BundleRecord] = []
        self._filtered_archive_bundles: list[BundleRecord] = []
        self._pysn_items: list[CatalogItem] = []

        self.signals = _BridgeSignals()
        self.signals.download_updated.connect(self._on_download_updated)
        self.signals.db_refresh_done.connect(self._on_db_refresh_done)
        self.signals.db_refresh_progress.connect(self._set_status)
        self.signals.pysn_results.connect(self._on_pysn_results)
        self.signals.ftp_progress.connect(self._on_ftp_progress)
        self.signals.ftp_done.connect(self._on_ftp_done)
        self.signals.ftp_test_done.connect(self._on_ftp_test_done)
        self.signals.archive_progress.connect(self._on_archive_progress)
        self.signals.archive_done.connect(self._on_archive_done)
        self.signals.smb_test_done.connect(self._on_smb_test_done)
        self.signals.smb_index_done.connect(self._on_smb_index_done)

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

        self.setWindowTitle(f"{__app_name__} v{__version__} — PlayStation Catalog, PySN & LAN Staging")
        self.resize(1260, 780)
        self.setStyleSheet(DARK_STYLESHEET)

        self._build_ui()
        self._seed_sample_if_empty()
        self.reload_catalog()
        self.refresh_staged_files()
        self.refresh_archive_index()

        # Periodic aggregate stats refresh (every 400ms)
        self._stats_timer = QTimer(self)
        self._stats_timer.timeout.connect(self._refresh_aggregate_bar)
        self._stats_timer.start(400)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(10, 10, 10, 8)
        root_layout.setSpacing(8)

        self.tabs = QTabWidget()
        root_layout.addWidget(self.tabs, stretch=1)

        self._build_catalog_tab()
        self._build_pysn_tab()
        self._build_downloads_tab()
        self._build_transfer_tab()
        self._build_settings_tab()

        # Bottom persistent aggregate download bar
        agg_bar = QHBoxLayout()
        self.engine_badge = QLabel(f"Engine: {self.downloader.active_engine_label}")
        self.agg_label = QLabel("Idle — 0 active downloads")
        self.agg_progress = QProgressBar()
        self.agg_progress.setMaximumWidth(280)
        self.agg_progress.setValue(0)
        self.agg_speed_label = QLabel("0.00 MB/s")
        self.agg_speed_label.setMinimumWidth(90)
        self.agg_speed_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        agg_bar.addWidget(self.engine_badge)
        agg_bar.addWidget(QLabel("|"))
        agg_bar.addWidget(self.agg_label, stretch=1)
        agg_bar.addWidget(self.agg_progress)
        agg_bar.addWidget(self.agg_speed_label)
        root_layout.addLayout(agg_bar)

        self.statusBar().showMessage(f"Ready — DB: {self.db_dir} | Staging: {self.staging_dir}")

    # ------------------------------------------------------------------ #
    # Tab 1: PKGi Catalog
    # ------------------------------------------------------------------ #
    def _build_catalog_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(8)

        # Filter bar
        top_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search name, Title ID (e.g. BLUS30001), Content ID, or description...")
        self.search_input.setClearButtonEnabled(True)
        top_row.addWidget(self.search_input, stretch=2)

        self.cat_combo = QComboBox()
        for ct in ContentType:
            self.cat_combo.addItem(ct.label, ct)
        top_row.addWidget(QLabel("Category:"))
        top_row.addWidget(self.cat_combo)

        self.source_combo = QComboBox()
        self.source_combo.addItem("All Sources", "all")
        self.source_combo.addItem("PKGi DB Only", "pkgi")
        self.source_combo.addItem("PySN Merged Only", "pysn")
        top_row.addWidget(self.source_combo)
        layout.addLayout(top_row)

        # Regions + DB actions row
        second_row = QHBoxLayout()
        second_row.addWidget(QLabel("Regions:"))
        self.region_checks: dict[Region, QCheckBox] = {}
        for reg in (Region.USA, Region.EUR, Region.JPN, Region.ASA, Region.UNKNOWN):
            cb = QCheckBox(reg.value)
            cb.setChecked(True)
            cb.stateChanged.connect(self._update_region_filter)
            self.region_checks[reg] = cb
            second_row.addWidget(cb)

        second_row.addStretch()

        self.btn_import_db = QPushButton("Import DB (.txt/.tsv)")
        self.btn_import_db.clicked.connect(self._import_db_file)
        second_row.addWidget(self.btn_import_db)

        self.btn_config = QPushButton("DB Sources (config.txt)")
        self.btn_config.clicked.connect(self._open_config_dialog)
        second_row.addWidget(self.btn_config)

        self.btn_refresh_db = QPushButton("Refresh Online DBs")
        self.btn_refresh_db.clicked.connect(self._refresh_online_dbs)
        second_row.addWidget(self.btn_refresh_db)

        self.btn_reload_local = QPushButton("Reload Local")
        self.btn_reload_local.clicked.connect(self.reload_catalog)
        second_row.addWidget(self.btn_reload_local)
        layout.addLayout(second_row)

        # Virtualized catalog table
        self.catalog_model = CatalogTableModel(self)
        self.catalog_proxy = CatalogFilterProxyModel(self)
        self.catalog_proxy.setSourceModel(self.catalog_model)

        self.catalog_view = QTableView()
        self.catalog_view.setModel(self.catalog_proxy)
        self.catalog_view.setSortingEnabled(True)
        self.catalog_view.setAlternatingRowColors(True)
        self.catalog_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.catalog_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.catalog_view.verticalHeader().setVisible(False)
        self.catalog_view.verticalHeader().setDefaultSectionSize(28)
        self.catalog_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.catalog_view.customContextMenuRequested.connect(self._show_catalog_context_menu)
        self.catalog_view.doubleClicked.connect(self._queue_selected_catalog_items)

        hdr = self.catalog_view.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 100), (2, 230), (3, 85), (4, 65), (5, 95), (6, 55), (7, 110)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.catalog_view.setColumnWidth(col, width)

        layout.addWidget(self.catalog_view, stretch=1)

        # Bottom action bar
        action_row = QHBoxLayout()
        self.catalog_count_label = QLabel("0 items")
        action_row.addWidget(self.catalog_count_label)
        action_row.addStretch()

        self.btn_details = QPushButton("Details")
        self.btn_details.clicked.connect(self._inspect_selected_item)
        action_row.addWidget(self.btn_details)

        self.btn_check_updates = QPushButton("Check Official Updates (PySN)")
        self.btn_check_updates.clicked.connect(self._check_updates_for_selected)
        action_row.addWidget(self.btn_check_updates)

        self.btn_queue_selected = QPushButton("Queue Selected for Download")
        self.btn_queue_selected.setObjectName("primaryButton")
        self.btn_queue_selected.clicked.connect(self._queue_selected_catalog_items)
        action_row.addWidget(self.btn_queue_selected)
        layout.addLayout(action_row)

        # Connect filters
        self.search_input.textChanged.connect(self._on_catalog_filter_changed)
        self.cat_combo.currentIndexChanged.connect(self._on_catalog_filter_changed)
        self.source_combo.currentIndexChanged.connect(self._on_catalog_filter_changed)

        self.tabs.addTab(tab, "Catalog (PKGi)")

    # ------------------------------------------------------------------ #
    # Tab 2: Official Updates & Firmware (PySN)
    # ------------------------------------------------------------------ #
    def _build_pysn_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(8)

        ctrl_row = QHBoxLayout()
        self.pysn_tid_input = QLineEdit()
        self.pysn_tid_input.setPlaceholderText("Title ID (e.g. BCUS98114, NPUB30001, CUSA00419, PCSA00017)")
        self.pysn_tid_input.returnPressed.connect(self._run_pysn_update_lookup)
        ctrl_row.addWidget(self.pysn_tid_input, stretch=2)

        self.pysn_console_combo = QComboBox()
        self.pysn_console_combo.addItems(["PS3", "PS4", "PS Vita", "PS5"])
        ctrl_row.addWidget(QLabel("Console:"))
        ctrl_row.addWidget(self.pysn_console_combo)

        self.btn_pysn_updates = QPushButton("Lookup Title Updates")
        self.btn_pysn_updates.setObjectName("primaryButton")
        self.btn_pysn_updates.clicked.connect(self._run_pysn_update_lookup)
        ctrl_row.addWidget(self.btn_pysn_updates)

        self.btn_pysn_fw = QPushButton("Lookup Official Firmware")
        self.btn_pysn_fw.clicked.connect(self._run_pysn_firmware_lookup)
        ctrl_row.addWidget(self.btn_pysn_fw)

        self.btn_pysn_rpcs3 = QPushButton("Scan RPCS3 games.yml")
        self.btn_pysn_rpcs3.clicked.connect(self._run_rpcs3_scan)
        ctrl_row.addWidget(self.btn_pysn_rpcs3)
        layout.addLayout(ctrl_row)

        self.pysn_table = QTableWidget(0, 7)
        self.pysn_table.setHorizontalHeaderLabels(["Name", "Title ID", "Console", "Version", "Region", "Size", "Type"])
        self.pysn_table.setAlternatingRowColors(True)
        self.pysn_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pysn_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.pysn_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pysn_table.verticalHeader().setVisible(False)
        self.pysn_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.pysn_table, stretch=1)

        btn_row = QHBoxLayout()
        self.pysn_auto_merge_cb = QCheckBox("Auto-merge found items into main Catalog")
        self.pysn_auto_merge_cb.setChecked(True)
        btn_row.addWidget(self.pysn_auto_merge_cb)
        btn_row.addStretch()

        btn_merge = QPushButton("Merge Selected Into Catalog")
        btn_merge.clicked.connect(self._merge_selected_pysn)
        btn_row.addWidget(btn_merge)

        btn_q_sel = QPushButton("Queue Selected")
        btn_q_sel.setObjectName("primaryButton")
        btn_q_sel.clicked.connect(self._queue_selected_pysn)
        btn_row.addWidget(btn_q_sel)

        btn_q_all = QPushButton("Queue All Found")
        btn_q_all.clicked.connect(self._queue_all_pysn)
        btn_row.addWidget(btn_q_all)
        layout.addLayout(btn_row)

        self.pysn_log = QPlainTextEdit()
        self.pysn_log.setReadOnly(True)
        self.pysn_log.setMaximumHeight(110)
        self.pysn_log.setPlaceholderText("PySN lookup log...")
        layout.addWidget(self.pysn_log)

        self.tabs.addTab(tab, "Official Updates & FW (PySN)")

    # ------------------------------------------------------------------ #
    # Tab 3: Downloads Queue
    # ------------------------------------------------------------------ #
    def _build_downloads_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(8)

        ctrl_row = QHBoxLayout()
        btn_pause = QPushButton("Pause Selected")
        btn_pause.clicked.connect(lambda: self._control_selected_downloads("pause"))
        ctrl_row.addWidget(btn_pause)

        btn_resume = QPushButton("Resume / Retry Selected")
        btn_resume.setObjectName("primaryButton")
        btn_resume.clicked.connect(lambda: self._control_selected_downloads("resume"))
        ctrl_row.addWidget(btn_resume)

        btn_cancel = QPushButton("Cancel Selected")
        btn_cancel.setObjectName("dangerButton")
        btn_cancel.clicked.connect(lambda: self._control_selected_downloads("cancel"))
        ctrl_row.addWidget(btn_cancel)

        btn_clear = QPushButton("Clear Finished")
        btn_clear.clicked.connect(self._clear_finished_downloads)
        ctrl_row.addWidget(btn_clear)

        ctrl_row.addStretch()

        btn_open_staging = QPushButton("Open Staging Folder")
        btn_open_staging.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.staging_dir))))
        ctrl_row.addWidget(btn_open_staging)
        layout.addLayout(ctrl_row)

        self.dl_table = QTableWidget(0, 7)
        self.dl_table.setHorizontalHeaderLabels(["Item", "Status", "Progress", "Size", "Speed", "ETA", "Notes / Verification"])
        self.dl_table.setAlternatingRowColors(True)
        self.dl_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.dl_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.dl_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.dl_table.verticalHeader().setVisible(False)
        self.dl_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.dl_table.setColumnWidth(1, 100)
        self.dl_table.setColumnWidth(2, 160)
        self.dl_table.setColumnWidth(3, 150)
        self.dl_table.setColumnWidth(4, 95)
        self.dl_table.setColumnWidth(5, 70)
        self.dl_table.setColumnWidth(6, 220)
        layout.addWidget(self.dl_table, stretch=1)

        self._dl_row_map: dict[str, int] = {}
        self.tabs.addTab(tab, "Downloads (0)")

    # ------------------------------------------------------------------ #
    # Tab 4: Staging, Archive (SMB) & LAN Transfer
    # ------------------------------------------------------------------ #
    def _build_transfer_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        splitter = QSplitter(Qt.Orientation.Vertical)
        layout.addWidget(splitter)

        # Top: Local Staged Game Bundles (PKG + Updates + RAP + metadata.json bundled per title)
        staged_box = QGroupBox("Local Staged Game Bundles ([TITLE_ID] Game Name + metadata.json + exdata/ + updates/)")
        staged_layout = QVBoxLayout(staged_box)

        staged_top = QHBoxLayout()
        btn_rescan = QPushButton("Rescan Staging")
        btn_rescan.clicked.connect(self.refresh_staged_files)
        staged_top.addWidget(btn_rescan)

        self.btn_archive_sel = QPushButton("Archive Selected -> SMB")
        self.btn_archive_sel.setObjectName("primaryButton")
        self.btn_archive_sel.clicked.connect(lambda: self._start_archive_transfer(selected_only=True))
        staged_top.addWidget(self.btn_archive_sel)

        self.btn_archive_all = QPushButton("Archive All -> SMB")
        self.btn_archive_all.clicked.connect(lambda: self._start_archive_transfer(selected_only=False))
        staged_top.addWidget(self.btn_archive_all)

        self.archive_move_cb = QCheckBox("Move (delete local after archiving)")
        self.archive_move_cb.setChecked(self.settings.archive_move_files)
        staged_top.addWidget(self.archive_move_cb)

        btn_open = QPushButton("Open Folder")
        btn_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.staging_dir))))
        staged_top.addWidget(btn_open)
        staged_top.addStretch()
        self.staged_summary_label = QLabel("0 bundles")
        staged_top.addWidget(self.staged_summary_label)
        staged_layout.addLayout(staged_top)

        self.staged_table = QTableWidget(0, 7)
        self.staged_table.setHorizontalHeaderLabels(["Game Bundle", "Title ID", "Region", "PKGs", "Updates", "RAPs", "Size"])
        self.staged_table.setAlternatingRowColors(True)
        self.staged_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.staged_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.staged_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.staged_table.verticalHeader().setVisible(False)
        self.staged_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        staged_layout.addWidget(self.staged_table)
        splitter.addWidget(staged_box)

        # Middle: Archive Library (Direct SMB2/SMB3 Client — no OS mount required)
        archive_box = QGroupBox("Archive Library (Direct SMB2/SMB3 Client — index.json Mini-Database)")
        archive_layout = QVBoxLayout(archive_box)

        smb_row1 = QHBoxLayout()
        smb_row1.addWidget(QLabel("SMB Host:"))
        self.smb_host_input = QLineEdit(self.settings.smb_host)
        self.smb_host_input.setPlaceholderText("192.168.1.2 (or smb://host/share/path)")
        smb_row1.addWidget(self.smb_host_input, stretch=2)

        smb_row1.addWidget(QLabel("Port:"))
        self.smb_port_input = QSpinBox()
        self.smb_port_input.setRange(1, 65535)
        self.smb_port_input.setValue(self.settings.smb_port)
        smb_row1.addWidget(self.smb_port_input)

        smb_row1.addWidget(QLabel("Share:"))
        self.smb_share_input = QLineEdit(self.settings.smb_share)
        self.smb_share_input.setPlaceholderText("drive4")
        smb_row1.addWidget(self.smb_share_input, stretch=1)

        smb_row1.addWidget(QLabel("Path:"))
        self.smb_path_input = QLineEdit(self.settings.smb_path)
        self.smb_path_input.setPlaceholderText("ps3/PKGi")
        smb_row1.addWidget(self.smb_path_input, stretch=2)
        archive_layout.addLayout(smb_row1)

        smb_row2 = QHBoxLayout()
        smb_row2.addWidget(QLabel("User:"))
        self.smb_user_input = QLineEdit(self.settings.smb_username)
        self.smb_user_input.setPlaceholderText("thunder (blank = guest)")
        smb_row2.addWidget(self.smb_user_input, stretch=1)

        smb_row2.addWidget(QLabel("Pass:"))
        self.smb_pass_input = QLineEdit(self.settings.smb_password)
        self.smb_pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        smb_row2.addWidget(self.smb_pass_input, stretch=1)

        self.btn_smb_test = QPushButton("Test SMB")
        self.btn_smb_test.clicked.connect(self._test_smb_connection)
        smb_row2.addWidget(self.btn_smb_test)

        self.btn_load_arch = QPushButton("Load Index")
        self.btn_load_arch.clicked.connect(self.refresh_archive_index)
        smb_row2.addWidget(self.btn_load_arch)

        self.btn_rebuild_arch = QPushButton("Rebuild index.json")
        self.btn_rebuild_arch.clicked.connect(self._rebuild_archive_index)
        smb_row2.addWidget(self.btn_rebuild_arch)
        archive_layout.addLayout(smb_row2)

        arch_search_row = QHBoxLayout()
        self.archive_search_input = QLineEdit()
        self.archive_search_input.setPlaceholderText("Filter archived games by name, Title ID, region, or update version...")
        self.archive_search_input.setClearButtonEnabled(True)
        self.archive_search_input.textChanged.connect(self._render_archive_table)
        arch_search_row.addWidget(self.archive_search_input, stretch=1)

        btn_push_arch_ftp = QPushButton("Push Selected Archive -> PS3 FTP")
        btn_push_arch_ftp.clicked.connect(self._push_archive_ftp)
        arch_search_row.addWidget(btn_push_arch_ftp)

        self.archive_summary_label = QLabel("Not configured")
        arch_search_row.addWidget(self.archive_summary_label)
        archive_layout.addLayout(arch_search_row)

        self.archive_table = QTableWidget(0, 7)
        self.archive_table.setHorizontalHeaderLabels(["Game", "Title ID", "Region", "PKGs", "Updates", "RAPs", "Size"])
        self.archive_table.setAlternatingRowColors(True)
        self.archive_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.archive_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.archive_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.archive_table.verticalHeader().setVisible(False)
        self.archive_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        archive_layout.addWidget(self.archive_table)
        splitter.addWidget(archive_box)

        # Bottom: FTP Push + LAN HTTP Mirror side by side
        bottom_widget = QWidget()
        bottom_layout = QHBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(0, 0, 0, 0)

        # FTP Push panel
        ftp_box = QGroupBox("FTP Push to PS3 (webMAN MOD / multiMAN / HEN)")
        ftp_layout = QVBoxLayout(ftp_box)
        ftp_form = QFormLayout()

        host_row = QHBoxLayout()
        self.ftp_host_input = QLineEdit(self.settings.ps3_ftp_host)
        self.ftp_port_input = QSpinBox()
        self.ftp_port_input.setRange(1, 65535)
        self.ftp_port_input.setValue(self.settings.ps3_ftp_port)
        host_row.addWidget(self.ftp_host_input, stretch=2)
        host_row.addWidget(QLabel("Port:"))
        host_row.addWidget(self.ftp_port_input)
        ftp_form.addRow("PS3 IP:", host_row)

        cred_row = QHBoxLayout()
        self.ftp_user_input = QLineEdit(self.settings.ps3_ftp_user)
        self.ftp_pass_input = QLineEdit(self.settings.ps3_ftp_password)
        self.ftp_pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        cred_row.addWidget(self.ftp_user_input)
        cred_row.addWidget(QLabel("Pass:"))
        cred_row.addWidget(self.ftp_pass_input)
        ftp_form.addRow("User:", cred_row)

        self.ftp_pkg_dir_input = QLineEdit(self.settings.ps3_ftp_packages_dir)
        self.ftp_rap_dir_input = QLineEdit(self.settings.ps3_ftp_exdata_dir)
        ftp_form.addRow("PKG Dest:", self.ftp_pkg_dir_input)
        ftp_form.addRow("RAP Dest:", self.ftp_rap_dir_input)
        ftp_layout.addLayout(ftp_form)

        self.ftp_notify_cb = QCheckBox("Send webMAN MOD on-screen popup on completion")
        self.ftp_notify_cb.setChecked(self.settings.webman_notify)
        ftp_layout.addWidget(self.ftp_notify_cb)

        ftp_btns = QHBoxLayout()
        btn_ftp_test = QPushButton("Test FTP")
        btn_ftp_test.clicked.connect(self._test_ps3_ftp)
        ftp_btns.addWidget(btn_ftp_test)

        self.btn_ftp_push_sel = QPushButton("Push Selected")
        self.btn_ftp_push_sel.setObjectName("primaryButton")
        self.btn_ftp_push_sel.clicked.connect(lambda: self._push_ftp(selected_only=True))
        ftp_btns.addWidget(self.btn_ftp_push_sel)

        self.btn_ftp_push_all = QPushButton("Push All")
        self.btn_ftp_push_all.clicked.connect(lambda: self._push_ftp(selected_only=False))
        ftp_btns.addWidget(self.btn_ftp_push_all)

        btn_ftp_cancel = QPushButton("Stop")
        btn_ftp_cancel.setObjectName("dangerButton")
        btn_ftp_cancel.clicked.connect(self._ftp_cancel.set)
        ftp_btns.addWidget(btn_ftp_cancel)
        ftp_layout.addLayout(ftp_btns)

        self.ftp_progress = QProgressBar()
        ftp_layout.addWidget(self.ftp_progress)
        self.transfer_log = QPlainTextEdit()
        self.transfer_log.setReadOnly(True)
        self.transfer_log.setMaximumHeight(95)
        ftp_layout.addWidget(self.transfer_log)
        bottom_layout.addWidget(ftp_box, stretch=3)

        # LAN HTTP Server panel
        lan_box = QGroupBox("LAN HTTP Server (Local PKGi Mirror)")
        lan_layout = QVBoxLayout(lan_box)
        lan_desc = QLabel(
            "Serves your staged files over HTTP (with Range resume) and generates a local "
            "<code>pkgi.txt</code> so PKGi on your PS3 can pull packages from this PC at full LAN speed."
        )
        lan_desc.setWordWrap(True)
        lan_layout.addWidget(lan_desc)

        port_row = QHBoxLayout()
        port_row.addWidget(QLabel("Port:"))
        self.lan_port_spin = QSpinBox()
        self.lan_port_spin.setRange(1024, 65535)
        self.lan_port_spin.setValue(self.settings.lan_server_port)
        port_row.addWidget(self.lan_port_spin)
        self.btn_lan_toggle = QPushButton("Start LAN Server")
        self.btn_lan_toggle.setObjectName("primaryButton")
        self.btn_lan_toggle.clicked.connect(self._toggle_lan_server)
        port_row.addWidget(self.btn_lan_toggle)
        lan_layout.addLayout(port_row)

        self.lan_url_display = QLineEdit()
        self.lan_url_display.setReadOnly(True)
        self.lan_url_display.setPlaceholderText("Server stopped")
        lan_layout.addWidget(QLabel("Base URL:"))
        lan_layout.addWidget(self.lan_url_display)

        self.lan_config_line = QLineEdit()
        self.lan_config_line.setReadOnly(True)
        self.lan_config_line.setPlaceholderText("Add this line to PS3 PKGi config.txt when server is running")
        lan_layout.addWidget(QLabel("PS3 PKGi config.txt line:"))
        lan_layout.addWidget(self.lan_config_line)

        btn_copy_lan = QPushButton("Copy config.txt Line")
        btn_copy_lan.clicked.connect(lambda: QApplication.clipboard().setText(self.lan_config_line.text()))
        lan_layout.addWidget(btn_copy_lan)
        lan_layout.addStretch()

        bottom_layout.addWidget(lan_box, stretch=2)
        splitter.addWidget(bottom_widget)
        splitter.setSizes([230, 230, 240])

        self.tabs.addTab(tab, "Staging & Archive")

    # ------------------------------------------------------------------ #
    # Tab 5: Settings
    # ------------------------------------------------------------------ #
    def _build_settings_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        form = QFormLayout()

        db_row = QHBoxLayout()
        self.set_db_dir = QLineEdit(self.settings.pkgi_dir)
        btn_browse_db = QPushButton("Browse...")
        btn_browse_db.clicked.connect(lambda: self._pick_dir(self.set_db_dir))
        db_row.addWidget(self.set_db_dir)
        db_row.addWidget(btn_browse_db)
        form.addRow("PKGi DB Directory:", db_row)

        stg_row = QHBoxLayout()
        self.set_staging_dir = QLineEdit(self.settings.staging_dir)
        btn_browse_stg = QPushButton("Browse...")
        btn_browse_stg.clicked.connect(lambda: self._pick_dir(self.set_staging_dir))
        stg_row.addWidget(self.set_staging_dir)
        stg_row.addWidget(btn_browse_stg)
        form.addRow("Staging Directory:", stg_row)

        smb_cfg_row = QHBoxLayout()
        self.set_smb_host = QLineEdit(self.settings.smb_host)
        self.set_smb_host.setPlaceholderText("192.168.1.2")
        self.set_smb_share = QLineEdit(self.settings.smb_share)
        self.set_smb_share.setPlaceholderText("drive4")
        self.set_smb_path = QLineEdit(self.settings.smb_path)
        self.set_smb_path.setPlaceholderText("ps3/PKGi")
        smb_cfg_row.addWidget(QLabel("Host:"))
        smb_cfg_row.addWidget(self.set_smb_host, stretch=2)
        smb_cfg_row.addWidget(QLabel("Share:"))
        smb_cfg_row.addWidget(self.set_smb_share, stretch=1)
        smb_cfg_row.addWidget(QLabel("Path:"))
        smb_cfg_row.addWidget(self.set_smb_path, stretch=2)
        form.addRow("SMB Archive Target:", smb_cfg_row)

        rpcs3_row = QHBoxLayout()
        self.set_rpcs3_yml = QLineEdit(self.settings.rpcs3_games_yml)
        self.set_rpcs3_yml.setPlaceholderText("~/.config/rpcs3/games.yml (optional)")
        btn_browse_rpcs3 = QPushButton("Browse...")
        btn_browse_rpcs3.clicked.connect(self._pick_rpcs3_yml)
        rpcs3_row.addWidget(self.set_rpcs3_yml)
        rpcs3_row.addWidget(btn_browse_rpcs3)
        form.addRow("RPCS3 games.yml:", rpcs3_row)

        self.set_engine_combo = QComboBox()
        self.set_engine_combo.addItem("aria2c (Embedded Multi-Connection)", "aria2")
        self.set_engine_combo.addItem("Free Download Manager (External FDM)", "fdm")
        self.set_engine_combo.addItem("Built-in Python (Fallback)", "builtin")
        eng_idx = self.set_engine_combo.findData(self.settings.download_engine)
        if eng_idx >= 0:
            self.set_engine_combo.setCurrentIndex(eng_idx)
        form.addRow("Download Engine:", self.set_engine_combo)

        self.set_connections = QSpinBox()
        self.set_connections.setRange(1, 16)
        self.set_connections.setValue(self.settings.connections_per_file)
        form.addRow("Connections per File (aria2c):", self.set_connections)

        self.set_concurrency = QSpinBox()
        self.set_concurrency.setRange(1, 16)
        self.set_concurrency.setValue(self.settings.max_concurrent_downloads)
        form.addRow("Max Concurrent Downloads:", self.set_concurrency)

        self.set_chunk_kb = QSpinBox()
        self.set_chunk_kb.setRange(16, 4096)
        self.set_chunk_kb.setValue(self.settings.chunk_size_kb)
        form.addRow("HTTP Chunk Size (KB):", self.set_chunk_kb)

        self.set_verify = QCheckBox("Verify SHA-256 / Sony PS3-PKG SHA-1 checksums after download")
        self.set_verify.setChecked(self.settings.verify_hashes)
        form.addRow("", self.set_verify)

        self.set_rap = QCheckBox("Auto-generate 16-byte .rap files inside each game bundle's exdata/")
        self.set_rap.setChecked(self.settings.auto_generate_rap)
        form.addRow("", self.set_rap)

        self.set_combine_ps4 = QCheckBox("Auto-merge PySN PS4 split PKG pieces into a single .pkg")
        self.set_combine_ps4.setChecked(self.settings.combine_ps4_pieces)
        form.addRow("", self.set_combine_ps4)

        layout.addLayout(form)

        save_btn = QPushButton("Save & Apply Settings")
        save_btn.setObjectName("primaryButton")
        save_btn.setMaximumWidth(220)
        save_btn.clicked.connect(self._save_settings)
        layout.addWidget(save_btn)
        layout.addStretch()

        self.tabs.addTab(tab, "Settings")

    # ------------------------------------------------------------------ #
    # Catalog Actions
    # ------------------------------------------------------------------ #
    def _seed_sample_if_empty(self) -> None:
        if any(self.db_dir.glob("*.txt")) or any(self.db_dir.glob("*.tsv")):
            return
        sample_src = Path(__file__).resolve().parent.parent.parent / "sample_data"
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
    # Download Queue Actions
    # ------------------------------------------------------------------ #
    def _enqueue_item(self, item: CatalogItem) -> DownloadTask:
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
        for r in rows:
            item = self.dl_table.item(r, 0)
            if not item:
                continue
            tid = item.data(Qt.ItemDataRole.UserRole)
            if action == "pause":
                self.downloader.pause(tid)
            elif action == "resume":
                self.downloader.resume(tid)
            elif action == "cancel":
                self.downloader.cancel(tid)

    def _clear_finished_downloads(self) -> None:
        self.downloader.clear_finished()
        self.dl_table.setRowCount(0)
        self._dl_row_map.clear()
        for task in self.downloader.get_tasks():
            self._on_download_updated(task)
        self._update_dl_tab_title()

    def _update_dl_tab_title(self) -> None:
        tasks = self.downloader.get_tasks()
        active = sum(1 for t in tasks if t.status in (DownloadStatus.QUEUED, DownloadStatus.DOWNLOADING, DownloadStatus.MERGING, DownloadStatus.VERIFYING))
        self.tabs.setTabText(2, f"Downloads ({active}/{len(tasks)})" if tasks else "Downloads (0)")

    def _refresh_aggregate_bar(self) -> None:
        dl, tot, speed, active = self.downloader.aggregate_stats()
        if active > 0:
            self.agg_label.setText(f"Downloading {active} file(s) — {format_bytes(dl)} / {format_bytes(tot)}")
            pct = int((dl / tot) * 100) if tot > 0 else 0
            self.agg_progress.setValue(min(100, pct))
            self.agg_speed_label.setText(f"{speed / (1024 * 1024):.2f} MB/s")
        else:
            self.agg_label.setText("Idle — 0 active downloads")
            self.agg_progress.setValue(100 if tot > 0 and dl >= tot else 0)
            self.agg_speed_label.setText("0.00 MB/s")

    # ------------------------------------------------------------------ #
    # Staging, Archive (SMB) & LAN Transfer Actions
    # ------------------------------------------------------------------ #
    def refresh_staged_files(self) -> None:
        self._staged_bundles = scan_bundles(self.staging_dir)
        self.staged_table.setRowCount(0)
        total_sz = 0
        for rec in self._staged_bundles:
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
        self.staged_summary_label.setText(f"{len(self._staged_bundles)} bundle(s) — {format_bytes(total_sz)}")
        if self.lan_server.is_running:
            generate_lan_pkgi_manifest(self.staging_dir, self.lan_server.base_url)

    def _selected_staged_bundles(self) -> list[BundleRecord]:
        rows = sorted({idx.row() for idx in self.staged_table.selectionModel().selectedRows()})
        return [self._staged_bundles[r] for r in rows if 0 <= r < len(self._staged_bundles)]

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
            self.archive_table.setItem(r, 2, QTableWidgetItem(rec.region))
            self.archive_table.setItem(r, 3, QTableWidgetItem(str(len(rec.packages))))
            self.archive_table.setItem(r, 4, QTableWidgetItem(rec.update_versions))
            self.archive_table.setItem(r, 5, QTableWidgetItem(str(len(rec.raps))))
            self.archive_table.setItem(r, 6, QTableWidgetItem(format_bytes(rec.total_size)))
        if hasattr(self, "archive_summary_label") and self.smb_host_input.text().strip() and self.smb_share_input.text().strip():
            self.archive_summary_label.setText(f"{len(filtered)}/{len(self._archive_bundles)} archived — {format_bytes(total_sz)}")

    def _start_archive_transfer(self, selected_only: bool) -> None:
        bundles = self._selected_staged_bundles() if selected_only else list(self._staged_bundles)
        if not bundles:
            QMessageBox.information(self, "Nothing Staged", "No staged game bundles selected to archive.")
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
            self.ftp_progress.setValue(min(100, int((cur / tot) * 100)))

    def _on_archive_done(self, count: int, logs: list[str]) -> None:
        self.btn_archive_sel.setEnabled(True)
        self.btn_archive_all.setEnabled(True)
        self.ftp_progress.setValue(100)
        for ln in logs:
            self.transfer_log.appendPlainText(ln)
        self.refresh_staged_files()
        self.refresh_archive_index()
        self._set_status(f"Archive transfer complete: {count} bundle(s) synced & index.json updated.")

    def _test_ps3_ftp(self) -> None:
        host = self.ftp_host_input.text().strip()
        port = self.ftp_port_input.value()
        user = self.ftp_user_input.text().strip()
        pwd = self.ftp_pass_input.text()
        self.transfer_log.appendPlainText(f"Testing FTP connection to {host}:{port}...")

        def _worker():
            ok, msg = PS3FtpTransfer.test_connection(host, port, user, pwd)
            self.signals.ftp_test_done.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_ftp_test_done(self, ok: bool, msg: str) -> None:
        self.transfer_log.appendPlainText(msg)
        self._set_status(msg)

    def _push_archive_ftp(self) -> None:
        bundles = self._selected_archive_bundles()
        if not bundles:
            QMessageBox.information(self, "No Archive Selection", "Select one or more archived games to push to PS3 FTP.")
            return
        target = self._current_smb_target(persist=True)
        if not target.is_configured:
            QMessageBox.information(self, "SMB Not Configured", "Enter SMB Host and Share first.")
            return
        host = self.ftp_host_input.text().strip()
        port = self.ftp_port_input.value()
        user = self.ftp_user_input.text().strip()
        pwd = self.ftp_pass_input.text()
        pkg_dir = self.ftp_pkg_dir_input.text().strip() or "/dev_hdd0/packages"
        rap_dir = self.ftp_rap_dir_input.text().strip() or "/dev_hdd0/exdata"
        notify = self.ftp_notify_cb.isChecked()

        self._ftp_cancel.clear()
        self.btn_ftp_push_sel.setEnabled(False)
        self.btn_ftp_push_all.setEnabled(False)
        self.transfer_log.appendPlainText(
            f"Streaming {len(bundles)} archived bundle(s) from {target.display_uri} -> PS3 FTP {host}:{port}..."
        )

        def _worker():
            try:
                client = SmbArchiveClient(target)
                files: list[StagedFile] = []
                for rec in bundles:
                    files.extend(client.scan_remote_bundle_files(rec.folder_name))
                if not files:
                    self.signals.ftp_done.emit(0, ["No PKG/RAP files found in selected SMB archive bundle(s)."])
                    return
                uploaded, logs = PS3FtpTransfer.push_files(
                    host,
                    port,
                    user,
                    pwd,
                    files,
                    packages_dir=pkg_dir,
                    exdata_dir=rap_dir,
                    progress_cb=lambda m, sent, tot, spd: self.signals.ftp_progress.emit(m, sent, tot, spd),
                    cancel_event=self._ftp_cancel,
                    webman_notify=notify,
                )
            except Exception as exc:
                uploaded, logs = 0, [f"SMB->FTP error: {exc}"]
            self.signals.ftp_done.emit(uploaded, logs)

        threading.Thread(target=_worker, daemon=True).start()

    def _push_ftp(self, selected_only: bool) -> None:
        bundles = self._selected_staged_bundles() if selected_only else list(self._staged_bundles)
        files: list[StagedFile] = []
        for rec in bundles:
            files.extend(scan_bundle_files(rec.bundle_dir))
        self._push_ftp_files(files)

    def _push_ftp_files(self, files: list[StagedFile]) -> None:
        if not files:
            QMessageBox.information(self, "No Files", "Select staged or archived game bundles to push over FTP.")
            return
        host = self.ftp_host_input.text().strip()
        port = self.ftp_port_input.value()
        user = self.ftp_user_input.text().strip()
        pwd = self.ftp_pass_input.text()
        pkg_dir = self.ftp_pkg_dir_input.text().strip() or "/dev_hdd0/packages"
        rap_dir = self.ftp_rap_dir_input.text().strip() or "/dev_hdd0/exdata"
        notify = self.ftp_notify_cb.isChecked()

        # Persist latest FTP settings
        self.settings.ps3_ftp_host = host
        self.settings.ps3_ftp_port = port
        self.settings.ps3_ftp_user = user
        self.settings.ps3_ftp_password = pwd
        self.settings.ps3_ftp_packages_dir = pkg_dir
        self.settings.ps3_ftp_exdata_dir = rap_dir
        self.settings.webman_notify = notify
        self.settings.save()

        self._ftp_cancel.clear()
        self.btn_ftp_push_sel.setEnabled(False)
        self.btn_ftp_push_all.setEnabled(False)
        self.transfer_log.appendPlainText(f"Pushing {len(files)} file(s) to PS3 FTP {host}:{port}...")

        def _worker():
            try:
                uploaded, logs = PS3FtpTransfer.push_files(
                    host,
                    port,
                    user,
                    pwd,
                    files,
                    packages_dir=pkg_dir,
                    exdata_dir=rap_dir,
                    progress_cb=lambda m, sent, tot, spd: self.signals.ftp_progress.emit(m, sent, tot, spd),
                    cancel_event=self._ftp_cancel,
                    webman_notify=notify,
                )
            except Exception as exc:
                uploaded, logs = 0, [f"FTP error: {exc}"]
            self.signals.ftp_done.emit(uploaded, logs)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_ftp_progress(self, msg: str, sent: int, tot: int, speed_bps: float) -> None:
        pct = int((sent / tot) * 100) if tot > 0 else 0
        self.ftp_progress.setValue(min(100, pct))
        self._set_status(f"{msg} ({pct}% — {speed_bps / (1024 * 1024):.2f} MB/s)")

    def _on_ftp_done(self, uploaded: int, logs: list[str]) -> None:
        self.btn_ftp_push_sel.setEnabled(True)
        self.btn_ftp_push_all.setEnabled(True)
        for ln in logs:
            self.transfer_log.appendPlainText(ln)
        self._set_status(f"FTP transfer complete: {uploaded} file(s).")

    def _toggle_lan_server(self) -> None:
        if self.lan_server.is_running:
            self.lan_server.stop()
            self.btn_lan_toggle.setText("Start LAN Server")
            self.lan_url_display.setText("")
            self.lan_config_line.setText("")
            self._set_status("LAN HTTP server stopped.")
            return

        port = self.lan_port_spin.value()
        self.lan_server = LanHttpServer(self.staging_dir, port=port)
        try:
            base_url = self.lan_server.start()
        except Exception as exc:
            QMessageBox.critical(self, "LAN Server Error", f"Could not bind port {port}: {exc}")
            return
        self.btn_lan_toggle.setText("Stop LAN Server")
        self.lan_url_display.setText(base_url)
        self.lan_config_line.setText(f"url {base_url}/pkgi.txt")
        self._set_status(f"LAN HTTP server listening at {base_url}")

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
        self.engine_badge.setText(f"Engine: {self.downloader.active_engine_label}")
        self.reload_catalog()
        self.refresh_staged_files()
        self.refresh_archive_index()
        self._set_status("Settings saved and applied.")

    def _set_status(self, message: str) -> None:
        self.statusBar().showMessage(message)

    def closeEvent(self, event) -> None:
        self.lan_server.stop()
        self.downloader.shutdown()
        super().closeEvent(event)
