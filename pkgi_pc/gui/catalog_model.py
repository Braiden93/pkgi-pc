"""High-performance Qt table model and filter proxy for large PKGi + PySN catalogs."""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor, QIcon

from ..models import CatalogItem, ContentType, Region, format_bytes
from .icons import svg_pixmap


_CATEGORY_ICON_SPEC: dict[ContentType, tuple[str, str]] = {
    ContentType.GAME: ("cat_game", "#c4a7e7"),
    ContentType.DLC: ("cat_dlc", "#f6c177"),
    ContentType.THEME: ("cat_theme", "#eb6f92"),
    ContentType.AVATAR: ("cat_avatar", "#9ccfd8"),
    ContentType.DEMO: ("cat_demo", "#a6e3a1"),
    ContentType.UPDATE: ("cat_update", "#38bdf8"),
    ContentType.EMULATOR: ("cat_disc", "#818cf8"),
    ContentType.APP: ("cat_app", "#f59e0b"),
    ContentType.TOOL: ("cat_app", "#34d399"),
    ContentType.FIRMWARE: ("cat_firmware", "#fb7185"),
}


class CatalogTableModel(QAbstractTableModel):
    """Backed by a list of CatalogItem objects; handles 20k+ rows smoothly."""

    HEADERS = ["Name", "Title ID", "Content ID", "Type", "Region", "Size", "RAP", "Source"]
    COL_NAME = 0
    COL_TITLE_ID = 1
    COL_CONTENT_ID = 2
    COL_TYPE = 3
    COL_REGION = 4
    COL_SIZE = 5
    COL_RAP = 6
    COL_SOURCE = 7

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[CatalogItem] = []
        self._keys: set[str] = set()
        self._icon_cache: dict[ContentType, QIcon] = {}
        self._rap_icon: Optional[QIcon] = None

    def _category_icon(self, ctype: ContentType) -> QIcon:
        icon = self._icon_cache.get(ctype)
        if icon is None:
            svg_name, color = _CATEGORY_ICON_SPEC.get(ctype, ("cat_game", "#c4a7e7"))
            icon = QIcon(svg_pixmap(svg_name, color=color, size=18))
            self._icon_cache[ctype] = icon
        return icon

    def _get_rap_icon(self) -> QIcon:
        if self._rap_icon is None:
            self._rap_icon = QIcon(svg_pixmap("rap_key", color="#a6e3a1", size=14))
        return self._rap_icon

    def set_items(self, items: list[CatalogItem]) -> None:
        self.beginResetModel()
        self._items = list(items)
        self._keys = {it.unique_key for it in self._items}
        self.endResetModel()

    def merge_items(self, new_items: list[CatalogItem]) -> int:
        """Append non-duplicate items (e.g. from PySN lookups) and return count added."""
        to_add = [it for it in new_items if it.unique_key not in self._keys]
        if not to_add:
            return 0
        start = len(self._items)
        end = start + len(to_add) - 1
        self.beginInsertRows(QModelIndex(), start, end)
        for it in to_add:
            self._items.append(it)
            self._keys.add(it.unique_key)
        self.endInsertRows()
        return len(to_add)

    def item_at(self, row: int) -> Optional[CatalogItem]:
        if 0 <= row < len(self._items):
            return self._items[row]
        return None

    def total_count(self) -> int:
        return len(self._items)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._items)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        item = self._items[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == self.COL_NAME:
                return item.name
            if col == self.COL_TITLE_ID:
                return item.title_id or "-"
            if col == self.COL_CONTENT_ID:
                return item.content_id
            if col == self.COL_TYPE:
                return item.content_type.label
            if col == self.COL_REGION:
                return item.region.value
            if col == self.COL_SIZE:
                return format_bytes(item.size) if item.size > 0 else "Unknown"
            if col == self.COL_RAP:
                return "RAP" if item.has_rap else "-"
            if col == self.COL_SOURCE:
                return "PySN" if item.source.startswith("pysn") else item.source

        if role == Qt.ItemDataRole.UserRole:
            # Raw sortable values
            if col == self.COL_SIZE:
                return item.size
            if col == self.COL_NAME:
                return item.name.lower()
            if col == self.COL_TITLE_ID:
                return item.title_id
            if col == self.COL_CONTENT_ID:
                return item.content_id
            if col == self.COL_TYPE:
                return int(item.content_type)
            if col == self.COL_REGION:
                return item.region.value
            if col == self.COL_RAP:
                return 1 if item.has_rap else 0
            if col == self.COL_SOURCE:
                return item.source

        if role == Qt.ItemDataRole.DecorationRole:
            if col == self.COL_NAME:
                return self._category_icon(item.content_type)
            if col == self.COL_RAP and item.has_rap:
                return self._get_rap_icon()

        if role == Qt.ItemDataRole.ForegroundRole:
            if col == self.COL_RAP and item.has_rap:
                return QColor("#4ade80")
            if col == self.COL_SOURCE and item.source.startswith("pysn"):
                return QColor("#60a5fa")
            if col == self.COL_REGION:
                return {
                    Region.USA: QColor("#93c5fd"),
                    Region.EUR: QColor("#fcd34d"),
                    Region.JPN: QColor("#f9a8d4"),
                    Region.ASA: QColor("#6ee7b7"),
                }.get(item.region, QColor("#94a3b8"))

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (self.COL_SIZE, self.COL_REGION, self.COL_RAP, self.COL_TYPE):
                return int(Qt.AlignmentFlag.AlignCenter)

        if role == Qt.ItemDataRole.ToolTipRole:
            return item.description or item.url

        return None


class CatalogFilterProxyModel(QSortFilterProxyModel):
    """Multi-criteria PKGi filter: search text + content type + regions + source."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._search_text: str = ""
        self._content_type: ContentType = ContentType.ALL
        self._regions: set[Region] = {Region.USA, Region.EUR, Region.JPN, Region.ASA, Region.UNKNOWN}
        self._source_filter: str = "all"  # "all", "pkgi", "pysn"
        self.setSortRole(Qt.ItemDataRole.UserRole)

    def _refilter(self) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self.endFilterChange()
        else:
            self.invalidateFilter()

    def set_search_text(self, text: str) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self._search_text = text.strip().lower()
            self.endFilterChange()
        else:
            self._search_text = text.strip().lower()
            self.invalidateFilter()

    def set_content_type(self, ctype: ContentType) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self._content_type = ctype
            self.endFilterChange()
        else:
            self._content_type = ctype
            self.invalidateFilter()

    def set_regions(self, regions: set[Region]) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self._regions = set(regions)
            self.endFilterChange()
        else:
            self._regions = set(regions)
            self.invalidateFilter()

    def set_source_filter(self, source_filter: str) -> None:
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            self._source_filter = source_filter
            self.endFilterChange()
        else:
            self._source_filter = source_filter
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, CatalogTableModel):
            return True
        item = model.item_at(source_row)
        if item is None:
            return False

        if self._content_type != ContentType.ALL and item.content_type != self._content_type:
            return False

        if item.region not in self._regions:
            return False

        if self._source_filter == "pysn" and not item.source.startswith("pysn"):
            return False
        if self._source_filter == "pkgi" and item.source.startswith("pysn"):
            return False

        if self._search_text:
            haystack = f"{item.name} {item.title_id} {item.content_id} {item.description}".lower()
            for token in self._search_text.split():
                if token not in haystack:
                    return False

        return True
