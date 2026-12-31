"""PKGi PS3 catalog parser, config.txt / dbformat.txt loader, online DB sync, and RAP generator."""

from __future__ import annotations

import csv
import io
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Optional

import requests

from .models import CatalogItem, ContentType, HashAlgorithm, PkgiConfig, Region, detect_region

# Mapping between PKGi config.txt URL keys, local DB filenames, and auto-assigned ContentType
PKGI_DB_FILES: list[tuple[str, str, ContentType]] = [
    ("url", "pkgi.txt", ContentType.ALL),
    ("url_games", "pkgi_games.txt", ContentType.GAME),
    ("url_dlcs", "pkgi_dlcs.txt", ContentType.DLC),
    ("url_themes", "pkgi_themes.txt", ContentType.THEME),
    ("url_avatars", "pkgi_avatars.txt", ContentType.AVATAR),
    ("url_demos", "pkgi_demos.txt", ContentType.DEMO),
    ("url_updates", "pkgi_updates.txt", ContentType.UPDATE),
    ("url_emulators", "pkgi_emulators.txt", ContentType.EMULATOR),
    ("url_apps", "pkgi_apps.txt", ContentType.APP),
    ("url_tools", "pkgi_tools.txt", ContentType.TOOL),
]

DEFAULT_COLUMNS = [
    "contentid",
    "type",
    "name",
    "description",
    "rap",
    "url",
    "size",
    "checksum",
]

# Known NoPayStation TSV header aliases -> canonical PKGi column names
COLUMN_ALIASES = {
    "contentid": "contentid",
    "content id": "contentid",
    "content_id": "contentid",
    "type": "type",
    "name": "name",
    "title": "name",
    "description": "description",
    "rap": "rap",
    "url": "url",
    "pkg direct link": "url",
    "pkg link": "url",
    "size": "size",
    "file size": "size",
    "checksum": "checksum",
    "sha256": "checksum",
    "region": "region",
    "title id": "title_id",
    "titleid": "title_id",
}


def load_pkgi_config(db_dir: Path) -> PkgiConfig:
    """Parse a PKGi PS3 config.txt file if present, returning defaults otherwise."""
    cfg = PkgiConfig()
    cfg_file = db_dir / "config.txt"
    if not cfg_file.exists():
        return cfg

    for raw_line in cfg_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        parts = line.split(None, 1)
        key = parts[0].lower()
        val = parts[1].strip() if len(parts) > 1 else ""

        if key == "url" or key.startswith("url_"):
            if val:
                cfg.urls[key] = val
        elif key == "sort" and val:
            cfg.sort = val.lower()
        elif key == "order" and val:
            cfg.order = val.lower()
        elif key == "content" and val.isdigit():
            cfg.content = int(val)
        elif key == "filter" and val:
            cfg.regions = [r.strip().upper() for r in val.split(",") if r.strip()]
        elif key == "language" and val:
            cfg.language = val[:2].lower()
        elif key == "no_version_check":
            cfg.no_version_check = True
        elif key == "dl_mode_background":
            cfg.dl_mode_background = True
        elif key == "no_music":
            cfg.no_music = True

    return cfg


def save_pkgi_config(db_dir: Path, cfg: PkgiConfig) -> Path:
    """Write a PKGi-PS3-compatible config.txt file."""
    db_dir.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for url_key, _, _ in PKGI_DB_FILES:
        url_val = cfg.urls.get(url_key, "").strip()
        if url_val:
            lines.append(f"{url_key} {url_val}")
    lines.append(f"language {cfg.language}")
    lines.append(f"content {cfg.content}")
    lines.append(f"sort {cfg.sort}")
    lines.append(f"order {cfg.order}")
    if cfg.regions:
        lines.append(f"filter {','.join(cfg.regions)}")
    if cfg.no_version_check:
        lines.append("no_version_check 1")
    if cfg.dl_mode_background:
        lines.append("dl_mode_background 1")
    if cfg.no_music:
        lines.append("no_music 1")

    cfg_file = db_dir / "config.txt"
    cfg_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cfg_file


def load_db_format(db_dir: Path) -> tuple[str, list[str]]:
    """Load PKGi dbformat.txt (line 1: delimiter, line 2: column names)."""
    fmt_file = db_dir / "dbformat.txt"
    if not fmt_file.exists():
        return ",", list(DEFAULT_COLUMNS)

    lines = [ln.rstrip("\r\n") for ln in fmt_file.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    if len(lines) < 2:
        return ",", list(DEFAULT_COLUMNS)

    raw_delim = lines[0]
    delimiter = "\t" if raw_delim in ("\\t", "TAB", "tab") else raw_delim[0]
    cols = [COLUMN_ALIASES.get(c.strip().lower(), c.strip().lower()) for c in lines[1].split(delimiter)]
    return delimiter, cols


def parse_catalog_text(
    text: str,
    delimiter: str = ",",
    columns: Optional[list[str]] = None,
    default_type: ContentType = ContentType.ALL,
    source_name: str = "pkgi",
) -> list[CatalogItem]:
    """Parse a PKGi CSV/custom-delimited text or NoPayStation TSV into CatalogItems."""
    items: list[CatalogItem] = []
    if not text or not text.strip():
        return items

    lines = text.splitlines()
    # Auto-detect NoPayStation TSV header on first line
    first_non_empty = next((ln for ln in lines if ln.strip()), "")
    active_delim = delimiter
    active_cols = list(columns) if columns else list(DEFAULT_COLUMNS)
    skip_header = False

    if "\t" in first_non_empty and ("pkg direct link" in first_non_empty.lower() or "title id" in first_non_empty.lower()):
        active_delim = "\t"
        active_cols = [COLUMN_ALIASES.get(c.strip().lower(), c.strip().lower()) for c in first_non_empty.split("\t")]
        skip_header = True
    elif first_non_empty.lower().startswith("contentid" + delimiter) or first_non_empty.lower().startswith("name" + delimiter):
        active_cols = [COLUMN_ALIASES.get(c.strip().lower(), c.strip().lower()) for c in first_non_empty.split(delimiter)]
        skip_header = True

    reader = csv.reader(io.StringIO(text), delimiter=active_delim)
    for row_idx, row in enumerate(reader):
        if row_idx == 0 and skip_header:
            continue
        if not row or all(not cell.strip() for cell in row):
            continue
        if row[0].strip().startswith("#"):
            continue

        mapped: dict[str, str] = {}
        for col_idx, col_name in enumerate(active_cols):
            if col_idx < len(row):
                mapped[col_name] = row[col_idx].strip()

        url = mapped.get("url", "")
        name = mapped.get("name", "")
        if not url or url.upper() in ("MISSING", "CART ONLY", "UNAVAILABLE"):
            continue
        if not name:
            name = mapped.get("contentid") or url.rsplit("/", 1)[-1]

        content_id = mapped.get("contentid", "")
        if not content_id:
            content_id = f"X00000-X{row_idx:08d}_00-0000000000000000"

        # Content type: file-level default overrides 0/unknown, otherwise parse column
        raw_type = mapped.get("type", "")
        if default_type != ContentType.ALL:
            ctype = default_type
        elif raw_type.isdigit() and 0 <= int(raw_type) <= 9:
            ctype = ContentType(int(raw_type))
        else:
            ctype = _parse_type_name(raw_type)

        # Size
        raw_size = mapped.get("size", "0").replace(",", "").strip()
        try:
            size_bytes = int(raw_size) if raw_size else 0
        except ValueError:
            size_bytes = 0

        # Region override if column present
        raw_region = mapped.get("region", "").upper()
        region = _parse_region(raw_region) if raw_region else detect_region(content_id, mapped.get("title_id", ""))

        rap = mapped.get("rap", "")
        if rap.upper() in ("MISSING", "NOT REQUIRED", "UNLOCK/LICENSE BY DEMO", "NONE"):
            rap = ""

        checksum = mapped.get("checksum", "")
        hash_alg = HashAlgorithm.NONE
        if len(checksum) == 64:
            hash_alg = HashAlgorithm.SHA256
        elif len(checksum) == 40:
            hash_alg = HashAlgorithm.SHA1

        items.append(
            CatalogItem(
                content_id=content_id,
                name=name,
                url=url,
                content_type=ctype,
                region=region,
                description=mapped.get("description", ""),
                rap=rap,
                size=size_bytes,
                checksum=checksum,
                hash_algorithm=hash_alg,
                source=source_name,
                console="PS3",
                title_id=mapped.get("title_id", "").upper(),
            )
        )

    return items


def load_all_catalogs(db_dir: Path) -> list[CatalogItem]:
    """Load all pkgi*.txt and *.tsv files from the PKGi directory."""
    if not db_dir.exists():
        return []

    delimiter, columns = load_db_format(db_dir)
    all_items: list[CatalogItem] = []
    seen_files: set[Path] = set()

    # 1. Load canonical PKGi files in order
    for _, filename, ctype in PKGI_DB_FILES:
        fpath = db_dir / filename
        if fpath.exists() and fpath.is_file():
            seen_files.add(fpath.resolve())
            text = fpath.read_text(encoding="utf-8", errors="replace")
            all_items.extend(parse_catalog_text(text, delimiter, columns, default_type=ctype, source_name=filename))

    # 2. Also load any extra .tsv or pkgi_*.txt files dropped into the directory
    for extra in sorted(db_dir.iterdir()):
        if not extra.is_file() or extra.resolve() in seen_files:
            continue
        low = extra.name.lower()
        if low in ("config.txt", "dbformat.txt"):
            continue
        if low.endswith(".tsv") or (low.startswith("pkgi_") and low.endswith(".txt")):
            text = extra.read_text(encoding="utf-8", errors="replace")
            inferred = _infer_type_from_filename(low)
            all_items.extend(parse_catalog_text(text, delimiter, columns, default_type=inferred, source_name=extra.name))

    return all_items


def refresh_online_databases(
    db_dir: Path,
    cfg: PkgiConfig,
    timeout: int = 30,
    progress_cb: Optional[Callable[[str, str], None]] = None,
) -> dict[str, tuple[bool, str]]:
    """Download online DB files defined in config.txt (url, url_games, etc.) concurrently."""
    db_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, tuple[bool, str]] = {}
    targets = [(k, fname, cfg.urls[k]) for k, fname, _ in PKGI_DB_FILES if cfg.urls.get(k, "").strip()]
    if not targets:
        return results

    def _fetch(key: str, fname: str, url: str) -> tuple[str, bool, str]:
        if progress_cb:
            progress_cb(key, f"Fetching {fname}...")
        try:
            resp = requests.get(url, timeout=timeout, headers={"User-Agent": "PKGi-PC/0.1"})
            resp.raise_for_status()
            target_path = db_dir / fname
            target_path.write_bytes(resp.content)
            line_count = len(resp.text.splitlines())
            return key, True, f"{fname} ({line_count} lines)"
        except Exception as exc:
            return key, False, f"{fname}: {exc}"

    with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
        futs = [pool.submit(_fetch, k, f, u) for k, f, u in targets]
        for fut in as_completed(futs):
            k, ok, msg = fut.result()
            results[k] = (ok, msg)
            if progress_cb:
                progress_cb(k, msg)

    return results


def write_rap_file(content_id: str, rap_hex: str, exdata_dir: Path) -> Optional[Path]:
    """Convert a 32-char hex RAP string to a 16-byte <contentid>.rap binary file."""
    cleaned = (rap_hex or "").strip()
    if len(cleaned) != 32:
        return None
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError:
        return None
    if len(raw) != 16:
        return None
    exdata_dir.mkdir(parents=True, exist_ok=True)
    out = exdata_dir / f"{content_id}.rap"
    out.write_bytes(raw)
    return out


def _parse_type_name(val: str) -> ContentType:
    low = (val or "").strip().lower()
    mapping = {
        "game": ContentType.GAME,
        "psn": ContentType.GAME,
        "ps3": ContentType.GAME,
        "dlc": ContentType.DLC,
        "theme": ContentType.THEME,
        "avatar": ContentType.AVATAR,
        "demo": ContentType.DEMO,
        "update": ContentType.UPDATE,
        "patch": ContentType.UPDATE,
        "emulator": ContentType.EMULATOR,
        "app": ContentType.APP,
        "tool": ContentType.TOOL,
        "firmware": ContentType.FIRMWARE,
    }
    return mapping.get(low, ContentType.ALL)


def _infer_type_from_filename(filename: str) -> ContentType:
    low = filename.lower()
    for token, ctype in (
        ("game", ContentType.GAME),
        ("dlc", ContentType.DLC),
        ("theme", ContentType.THEME),
        ("avatar", ContentType.AVATAR),
        ("demo", ContentType.DEMO),
        ("update", ContentType.UPDATE),
        ("emu", ContentType.EMULATOR),
        ("app", ContentType.APP),
        ("tool", ContentType.TOOL),
    ):
        if token in low:
            return ctype
    return ContentType.ALL


def _parse_region(val: str) -> Region:
    up = (val or "").strip().upper()
    if up in ("US", "USA"):
        return Region.USA
    if up in ("EU", "EUR", "UK"):
        return Region.EUR
    if up in ("JP", "JPN"):
        return Region.JPN
    if up in ("AS", "ASA", "ASIA", "HK", "KR", "TW"):
        return Region.ASA
    return Region.UNKNOWN
