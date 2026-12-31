"""Core data models, enums, and settings for PKGi-PC."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict
from enum import IntEnum, Enum
from pathlib import Path
from typing import Optional


class ContentType(IntEnum):
    """Matches bucanero/pkgi-ps3 ContentType numbering."""

    ALL = 0
    GAME = 1
    DLC = 2
    THEME = 3
    AVATAR = 4
    DEMO = 5
    UPDATE = 6
    EMULATOR = 7
    APP = 8
    TOOL = 9
    FIRMWARE = 10  # PC extension for PySN official firmware

    @property
    def label(self) -> str:
        return {
            ContentType.ALL: "All",
            ContentType.GAME: "Game",
            ContentType.DLC: "DLC",
            ContentType.THEME: "Theme",
            ContentType.AVATAR: "Avatar",
            ContentType.DEMO: "Demo",
            ContentType.UPDATE: "Update",
            ContentType.EMULATOR: "Emulator",
            ContentType.APP: "App",
            ContentType.TOOL: "Tool",
            ContentType.FIRMWARE: "Firmware",
        }[self]

    @property
    def pkgi_tag(self) -> str:
        return {
            ContentType.ALL: "",
            ContentType.GAME: "_games",
            ContentType.DLC: "_dlcs",
            ContentType.THEME: "_themes",
            ContentType.AVATAR: "_avatars",
            ContentType.DEMO: "_demos",
            ContentType.UPDATE: "_updates",
            ContentType.EMULATOR: "_emulators",
            ContentType.APP: "_apps",
            ContentType.TOOL: "_tools",
            ContentType.FIRMWARE: "_firmware",
        }[self]


class Region(str, Enum):
    USA = "USA"
    EUR = "EUR"
    JPN = "JPN"
    ASA = "ASA"
    UNKNOWN = "UNK"


class HashAlgorithm(str, Enum):
    NONE = "none"
    SHA256 = "sha256"
    SHA1 = "sha1"
    PS3_PKG_SHA1 = "ps3_pkg_sha1"  # SHA-1 of file excluding trailing 32-byte signature


class DownloadStatus(str, Enum):
    QUEUED = "Queued"
    DOWNLOADING = "Downloading"
    PAUSED = "Paused"
    MERGING = "Merging"
    VERIFYING = "Verifying"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"


@dataclass
class SplitPiece:
    """A piece of a multi-part PS4 PKG update from PySN manifest JSON."""

    url: str
    offset: int
    size: int
    sha1: str = ""


@dataclass
class CatalogItem:
    """Unified catalog item representing either a PKGi DB entry or a PySN update/firmware."""

    content_id: str
    name: str
    url: str
    content_type: ContentType = ContentType.ALL
    region: Region = Region.UNKNOWN
    description: str = ""
    rap: str = ""  # 32-char hex string (16 bytes)
    size: int = 0
    checksum: str = ""
    hash_algorithm: HashAlgorithm = HashAlgorithm.SHA256
    source: str = "pkgi"  # "pkgi", "pysn_update", "pysn_drm_free", "pysn_firmware"
    console: str = "PS3"  # "PS3", "PS4", "PS Vita", "PS5"
    version: str = ""
    min_fw: str = ""
    title_id: str = ""
    split_pieces: list[SplitPiece] = field(default_factory=list)
    filename_override: str = ""
    staged_path: str = ""

    def __post_init__(self) -> None:
        if not self.title_id:
            self.title_id = extract_title_id(self.content_id)
        if self.region == Region.UNKNOWN:
            self.region = detect_region(self.content_id, self.title_id)

    @property
    def has_rap(self) -> bool:
        cleaned = self.rap.strip()
        return len(cleaned) == 32 and all(c in "0123456789abcdefABCDEF" for c in cleaned)

    @property
    def unique_key(self) -> str:
        return f"{self.source}|{self.content_id}|{self.version}|{self.url}"

    def suggested_filename(self) -> str:
        if self.filename_override:
            return sanitize_filename(self.filename_override)
        if self.content_type == ContentType.FIRMWARE:
            return "PS3UPDAT.PUP" if self.console == "PS3" else f"{self.console}_{self.region.value}_{self.version}.PUP"

        # Use clean human-readable filename instead of opaque 64+ char Sony CDN hash strings
        url_base = self.url.split("?")[0].rstrip("/").split("/")[-1] if self.url else ""
        looks_opaque = bool(url_base) and (len(Path(url_base).stem) >= 40 and "-" not in url_base and " " not in url_base)
        if url_base.lower().endswith((".pkg", ".pup")) and not looks_opaque:
            return sanitize_filename(url_base)

        base_name = clean_game_name(self.name) or self.title_id or self.content_id or "download"
        suffix_parts = []
        if self.title_id:
            suffix_parts.append(f"[{self.title_id}]")
        if self.content_type == ContentType.UPDATE and self.version:
            suffix_parts.append(f"v{self.version}")
        elif self.content_type == ContentType.DLC:
            suffix_parts.append("DLC")
        label = " ".join([base_name] + suffix_parts)
        return f"{sanitize_filename(label)}.pkg"

    def to_dict(self) -> dict:
        return {
            "content_id": self.content_id,
            "name": self.name,
            "url": self.url,
            "content_type": int(self.content_type),
            "region": self.region.value,
            "description": self.description,
            "rap": self.rap,
            "size": self.size,
            "checksum": self.checksum,
            "hash_algorithm": self.hash_algorithm.value,
            "source": self.source,
            "console": self.console,
            "version": self.version,
            "min_fw": self.min_fw,
            "title_id": self.title_id,
            "split_pieces": [asdict(p) for p in self.split_pieces],
            "filename_override": self.filename_override,
            "staged_path": self.staged_path,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CatalogItem":
        pieces = [SplitPiece(**p) for p in data.get("split_pieces", [])]
        return cls(
            content_id=str(data.get("content_id", "")),
            name=str(data.get("name", "")),
            url=str(data.get("url", "")),
            content_type=ContentType(int(data.get("content_type", 0))),
            region=Region(data.get("region", Region.UNKNOWN.value)),
            description=str(data.get("description", "")),
            rap=str(data.get("rap", "")),
            size=int(data.get("size", 0) or 0),
            checksum=str(data.get("checksum", "")),
            hash_algorithm=HashAlgorithm(data.get("hash_algorithm", HashAlgorithm.SHA256.value)),
            source=str(data.get("source", "pkgi")),
            console=str(data.get("console", "PS3")),
            version=str(data.get("version", "")),
            min_fw=str(data.get("min_fw", "")),
            title_id=str(data.get("title_id", "")),
            split_pieces=pieces,
            filename_override=str(data.get("filename_override", "")),
            staged_path=str(data.get("staged_path", "")),
        )


@dataclass
class DownloadTask:
    """State of a single item in the PC download queue."""

    task_id: str
    item: CatalogItem
    dest_path: Path
    rap_path: Optional[Path] = None
    status: DownloadStatus = DownloadStatus.QUEUED
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed_bps: float = 0.0
    error_message: str = ""
    hash_verified: Optional[bool] = None
    combine_pieces: bool = True

    @property
    def progress_fraction(self) -> float:
        if self.total_bytes <= 0:
            return 1.0 if self.status == DownloadStatus.COMPLETED else 0.0
        return min(1.0, max(0.0, self.downloaded_bytes / self.total_bytes))

    @property
    def eta_seconds(self) -> Optional[float]:
        if self.speed_bps <= 0 or self.total_bytes <= 0:
            return None
        remaining = max(0, self.total_bytes - self.downloaded_bytes)
        return remaining / self.speed_bps


@dataclass
class PkgiConfig:
    """Represents PKGi PS3's config.txt settings & online database URLs."""

    urls: dict[str, str] = field(default_factory=dict)  # key: "url", "url_games", "url_dlcs", ...
    sort: str = "name"  # title, region, name, size
    order: str = "asc"  # asc, desc
    content: int = 0
    regions: list[str] = field(default_factory=lambda: ["ASA", "EUR", "JPN", "USA"])
    language: str = "en"
    no_version_check: bool = False
    dl_mode_background: bool = False
    no_music: bool = False


@dataclass
class AppSettings:
    """Persistent PC application settings."""

    pkgi_dir: str = ""
    staging_dir: str = ""
    backend_mode: str = "local"  # "local" or "remote"
    remote_server_url: str = ""
    remote_api_token: str = ""
    archive_dir: str = ""
    archive_move_files: bool = False
    smb_host: str = ""
    smb_port: int = 445
    smb_share: str = ""
    smb_path: str = "ps3/PKGi"
    smb_username: str = ""
    smb_password: str = ""
    download_engine: str = "aria2"  # "aria2", "fdm", "builtin"
    connections_per_file: int = 16
    fdm_path: str = ""
    max_concurrent_downloads: int = 4
    chunk_size_kb: int = 256
    verify_hashes: bool = True
    auto_generate_rap: bool = True
    combine_ps4_pieces: bool = True
    ps3_ftp_host: str = "192.168.1.50"
    ps3_ftp_port: int = 21
    ps3_ftp_user: str = "anonymous"
    ps3_ftp_password: str = ""
    ps3_ftp_packages_dir: str = "/dev_hdd0/packages"
    ps3_ftp_exdata_dir: str = "/dev_hdd0/exdata"
    webman_notify: bool = True
    lan_server_port: int = 8088
    rpcs3_games_yml: str = ""
    theme: str = "rose_pine"

    @classmethod
    def default_config_path(cls) -> Path:
        cfg_dir = Path.home() / ".config" / "pkgi-pc"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        return cfg_dir / "settings.json"

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "AppSettings":
        cfg_path = path or cls.default_config_path()
        defaults = cls()
        base_data = Path.home() / "PKGi-PC"
        defaults.pkgi_dir = str(base_data / "db")
        defaults.staging_dir = str(base_data / "staging")
        if cfg_path.exists():
            try:
                raw = json.loads(cfg_path.read_text(encoding="utf-8"))
                for k, v in raw.items():
                    if hasattr(defaults, k):
                        setattr(defaults, k, v)
            except Exception:
                pass
        return defaults

    def save(self, path: Optional[Path] = None) -> Path:
        cfg_path = path or self.default_config_path()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        return cfg_path


def extract_title_id(content_id: str) -> str:
    """Extract 9-character PlayStation Title ID (e.g. BLUS30001 / NPUB30001) from a Content ID."""
    cid = (content_id or "").strip().upper()
    if len(cid) >= 16 and "-" in cid:
        # Standard format: UP0001-NPUB30001_00-0000112223333000
        parts = cid.split("-", 1)
        if len(parts) == 2 and len(parts[1]) >= 9:
            candidate = parts[1][:9]
            if re.match(r"^[A-Z]{4}\d{5}$", candidate):
                return candidate
    m = re.search(r"\b([A-Z]{4}\d{5})\b", cid)
    if m:
        return m.group(1)
    return ""


def detect_region(content_id: str, title_id: str = "") -> Region:
    """Detect region using PKGi PS3's contentid[0] rule with Title ID fallback."""
    cid = (content_id or "").strip().upper()
    if cid:
        first = cid[0]
        if first == "U":
            return Region.USA
        if first == "E":
            return Region.EUR
        if first == "J":
            return Region.JPN
        if first in ("K", "H"):
            return Region.ASA
    tid = (title_id or "").strip().upper()
    if len(tid) >= 4:
        code = tid[2]
        if code == "U":
            return Region.USA
        if code == "E":
            return Region.EUR
        if code == "J":
            return Region.JPN
        if code in ("A", "H", "K"):
            return Region.ASA
    return Region.UNKNOWN


def clean_game_name(name: str) -> str:
    """Strip update/delta/DRM-free tags from a title string to get a clean base game name."""
    cleaned = (name or "").strip()
    cleaned = re.sub(r"\s*\[(Update|Delta Patch)[^\]]*\]", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*\(\d+\s*parts?\)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def sanitize_filename(name: str) -> str:
    """Sanitize a filename while preserving CJK/alphanumeric/safe punctuation."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip())
    cleaned = re.sub(r"[\s.]+$", "", cleaned)
    return cleaned or "download.pkg"


def format_bytes(num_bytes: int | float) -> str:
    if num_bytes < 0:
        return "0 B"
    val = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.2f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.2f} TB"


def format_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    sec = int(seconds)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"
