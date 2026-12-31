"""Per-game bundle staging, metadata.json / index.json mini-database, and SMB Archive transfers."""

from __future__ import annotations

import json
import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .models import CatalogItem, ContentType, clean_game_name, sanitize_filename
from .transfer import FAT32_MAX_BYTES, StagedFile

INDEX_FILENAME = "index.json"
METADATA_FILENAME = "metadata.json"
_METADATA_LOCK = threading.Lock()


@dataclass
class BundleRecord:
    """In-memory view of a staged or archived game bundle."""

    bundle_dir: Path
    folder_name: str
    title_id: str
    game_name: str
    content_id: str
    region: str
    console: str
    packages: list[dict] = field(default_factory=list)
    updates: list[dict] = field(default_factory=list)
    raps: list[dict] = field(default_factory=list)
    total_size: int = 0
    updated_at: str = ""

    @property
    def update_versions(self) -> str:
        vers = [u.get("version", "") for u in self.updates if u.get("version")]
        return ", ".join(vers) if vers else "-"

    def to_index_entry(self) -> dict:
        return {
            "folder_name": self.folder_name,
            "title_id": self.title_id,
            "game_name": self.game_name,
            "content_id": self.content_id,
            "region": self.region,
            "console": self.console,
            "pkg_count": len(self.packages),
            "update_count": len(self.updates),
            "update_versions": [u.get("version", "") for u in self.updates if u.get("version")],
            "rap_count": len(self.raps),
            "total_size": self.total_size,
            "updated_at": self.updated_at,
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def find_existing_bundle_dir(root_dir: Path, title_id: str) -> Optional[Path]:
    """Return an existing '[TITLE_ID] ...' folder under root_dir if one already exists."""
    if not title_id or not root_dir.exists():
        return None
    prefix = f"[{title_id.upper()}] "
    for child in sorted(root_dir.iterdir()):
        if child.is_dir() and child.name.upper().startswith(prefix):
            return child
    return None


def resolve_bundle_dir(item: CatalogItem, root_dir: Path) -> Path:
    """Resolve the per-game bundle folder under root_dir.

    Reuses an existing '[TITLE_ID] Game Name' folder so updates, DLCs, and RAPs stay bundled
    together with the base game.
    """
    root = Path(root_dir)
    if item.content_type == ContentType.FIRMWARE:
        ver = item.version or "latest"
        folder = sanitize_filename(f"[FIRMWARE] {item.console} v{ver} ({item.region.value})")
        return root / folder

    if item.title_id:
        existing = find_existing_bundle_dir(root, item.title_id)
        if existing is not None:
            return existing
        base_name = clean_game_name(item.name) or item.title_id
        folder = sanitize_filename(f"[{item.title_id.upper()}] {base_name}")
        return root / folder

    base_name = clean_game_name(item.name) or item.content_id or "Unknown"
    return root / sanitize_filename(base_name)


def resolve_bundle_file_dest(item: CatalogItem, root_dir: Path) -> tuple[Path, Path]:
    """Return (bundle_dir, dest_file_path) keeping PKG, updates, DLC, and RAP in one hierarchy."""
    bundle_dir = resolve_bundle_dir(item, root_dir)
    fname = item.suggested_filename()

    if item.content_type == ContentType.FIRMWARE:
        if item.console == "PS3":
            return bundle_dir, bundle_dir / "PS3" / "UPDATE" / "PS3UPDAT.PUP"
        return bundle_dir, bundle_dir / fname
    if item.content_type == ContentType.UPDATE:
        return bundle_dir, bundle_dir / "updates" / fname
    if item.content_type == ContentType.DLC:
        return bundle_dir, bundle_dir / "dlc" / fname
    return bundle_dir, bundle_dir / fname


def update_bundle_metadata(
    bundle_dir: Path,
    item: CatalogItem,
    dest_file: Path,
    rap_path: Optional[Path] = None,
) -> dict:
    """Create or update <bundle_dir>/metadata.json with game name, packages, updates, and RAPs."""
    with _METADATA_LOCK:
        return _update_bundle_metadata_unlocked(bundle_dir, item, dest_file, rap_path)


def _update_bundle_metadata_unlocked(
    bundle_dir: Path,
    item: CatalogItem,
    dest_file: Path,
    rap_path: Optional[Path] = None,
) -> dict:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    meta_path = bundle_dir / METADATA_FILENAME
    meta: dict = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    clean_name = clean_game_name(item.name) or item.name
    # Preserve base game's name if already set; overwrite if current item is a base Game
    existing_name = meta.get("game_name", "")
    if not existing_name or item.content_type == ContentType.GAME:
        meta["game_name"] = clean_name
    meta["title_id"] = item.title_id or meta.get("title_id", "")
    if item.content_type == ContentType.GAME or not meta.get("content_id"):
        meta["content_id"] = item.content_id
    meta["region"] = item.region.value if item.region.value != "UNK" else meta.get("region", "UNK")
    meta["console"] = item.console or meta.get("console", "PS3")
    meta["folder_name"] = bundle_dir.name

    packages: list[dict] = list(meta.get("packages", []))
    updates: list[dict] = list(meta.get("updates", []))
    raps: list[dict] = list(meta.get("raps", []))

    rel_file = str(dest_file.relative_to(bundle_dir)).replace("\\", "/")
    file_size = dest_file.stat().st_size if dest_file.exists() else item.size
    entry = {
        "filename": dest_file.name,
        "rel_path": rel_file,
        "name": item.name,
        "content_id": item.content_id,
        "content_type": item.content_type.label,
        "size": file_size,
        "checksum": item.checksum,
        "hash_algorithm": item.hash_algorithm.value,
        "source": item.source,
        "downloaded_at": _now_iso(),
    }

    if item.content_type == ContentType.UPDATE:
        entry["version"] = item.version
        entry["min_fw"] = item.min_fw
        entry["drm_free"] = item.source == "pysn_drm_free"
        updates = [u for u in updates if u.get("rel_path") != rel_file]
        updates.append(entry)
        updates.sort(key=lambda u: u.get("version", ""))
    else:
        packages = [p for p in packages if p.get("rel_path") != rel_file]
        packages.append(entry)

    if rap_path is not None and rap_path.exists():
        rel_rap = str(rap_path.relative_to(bundle_dir)).replace("\\", "/")
        rap_entry = {
            "content_id": item.content_id,
            "filename": rap_path.name,
            "rel_path": rel_rap,
            "rap_hex": item.rap.strip().upper(),
        }
        raps = [r for r in raps if r.get("rel_path") != rel_rap]
        raps.append(rap_entry)

    meta["packages"] = packages
    meta["updates"] = updates
    meta["raps"] = raps
    meta["total_size"] = _compute_bundle_size(bundle_dir)
    meta["updated_at"] = _now_iso()

    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return meta


def _compute_bundle_size(bundle_dir: Path) -> int:
    total = 0
    if not bundle_dir.exists():
        return 0
    for p in bundle_dir.rglob("*"):
        if p.is_file() and p.name != METADATA_FILENAME and not p.name.endswith((".part", ".merging")):
            total += p.stat().st_size
    return total


def load_bundle_record(bundle_dir: Path) -> Optional[BundleRecord]:
    """Load a BundleRecord from <bundle_dir>/metadata.json (or synthesize from files on disk)."""
    if not bundle_dir.is_dir():
        return None
    meta_path = bundle_dir / METADATA_FILENAME
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            return BundleRecord(
                bundle_dir=bundle_dir,
                folder_name=bundle_dir.name,
                title_id=meta.get("title_id", ""),
                game_name=meta.get("game_name", bundle_dir.name),
                content_id=meta.get("content_id", ""),
                region=meta.get("region", "UNK"),
                console=meta.get("console", "PS3"),
                packages=list(meta.get("packages", [])),
                updates=list(meta.get("updates", [])),
                raps=list(meta.get("raps", [])),
                total_size=int(meta.get("total_size", 0) or _compute_bundle_size(bundle_dir)),
                updated_at=meta.get("updated_at", ""),
            )
        except Exception:
            pass

    # Fallback: synthesize metadata for legacy/manual folders containing .pkg/.rap/.pup
    files = scan_bundle_files(bundle_dir)
    if not files:
        return None
    pkgs = [{"filename": f.path.name, "rel_path": f.rel_path, "size": f.size} for f in files if f.kind in ("PKG", "FIRMWARE")]
    raps = [{"filename": f.path.name, "rel_path": f.rel_path} for f in files if f.kind == "RAP"]
    return BundleRecord(
        bundle_dir=bundle_dir,
        folder_name=bundle_dir.name,
        title_id="",
        game_name=bundle_dir.name,
        content_id="",
        region="UNK",
        console="PS3",
        packages=pkgs,
        updates=[],
        raps=raps,
        total_size=sum(f.size for f in files),
        updated_at="",
    )


def scan_bundles(root_dir: Path) -> list[BundleRecord]:
    """Scan all game bundle folders under root_dir."""
    root = Path(root_dir)
    if not root.exists():
        return []
    records: list[BundleRecord] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        # Skip legacy flat folders only if they have no metadata.json AND we want clean bundle view
        rec = load_bundle_record(child)
        if rec is not None:
            records.append(rec)
    return records


def rebuild_index(root_dir: Path) -> list[BundleRecord]:
    """Scan root_dir, regenerate <root_dir>/index.json, and return all BundleRecords."""
    root = Path(root_dir)
    root.mkdir(parents=True, exist_ok=True)
    records = scan_bundles(root)
    payload = {
        "schema_version": 1,
        "updated_at": _now_iso(),
        "bundle_count": len(records),
        "total_size": sum(r.total_size for r in records),
        "bundles": [r.to_index_entry() for r in records],
    }
    (root / INDEX_FILENAME).write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return records


def load_index(root_dir: Path) -> list[BundleRecord]:
    """Fast-load <root_dir>/index.json (mini-database), rebuilding if missing."""
    root = Path(root_dir)
    if not root.exists():
        return []
    idx_path = root / INDEX_FILENAME
    if not idx_path.exists():
        return rebuild_index(root)
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
        out: list[BundleRecord] = []
        for entry in data.get("bundles", []):
            fname = entry.get("folder_name", "")
            bdir = root / fname
            out.append(
                BundleRecord(
                    bundle_dir=bdir,
                    folder_name=fname,
                    title_id=entry.get("title_id", ""),
                    game_name=entry.get("game_name", fname),
                    content_id=entry.get("content_id", ""),
                    region=entry.get("region", "UNK"),
                    console=entry.get("console", "PS3"),
                    packages=[{}] * int(entry.get("pkg_count", 0)),
                    updates=[{"version": v} for v in entry.get("update_versions", [])]
                    or [{}] * int(entry.get("update_count", 0)),
                    raps=[{}] * int(entry.get("rap_count", 0)),
                    total_size=int(entry.get("total_size", 0)),
                    updated_at=entry.get("updated_at", ""),
                )
            )
        return out
    except Exception:
        return rebuild_index(root)


def scan_bundle_files(bundle_dir: Path) -> list[StagedFile]:
    """Return all .pkg, .rap, and .pup files inside a single game bundle folder."""
    root = Path(bundle_dir)
    if not root.exists():
        return []
    out: list[StagedFile] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.name.endswith((".part", ".merging")):
            continue
        low = p.suffix.lower()
        if low == ".pkg":
            kind = "PKG"
        elif low == ".rap":
            kind = "RAP"
        elif low == ".pup":
            kind = "FIRMWARE"
        else:
            continue
        size = p.stat().st_size
        out.append(
            StagedFile(
                path=p,
                rel_path=str(p.relative_to(root)).replace("\\", "/"),
                kind=kind,
                size=size,
                exceeds_fat32=size > FAT32_MAX_BYTES,
            )
        )
    return out


def _merge_metadata_dicts(existing: dict, incoming: dict, dest_dir: Path) -> dict:
    """Merge incoming bundle metadata.json into an existing archive bundle's metadata.json."""
    merged = dict(existing)
    if not merged.get("game_name") or (incoming.get("packages") and not existing.get("packages")):
        merged["game_name"] = incoming.get("game_name", merged.get("game_name", dest_dir.name))
    merged["title_id"] = merged.get("title_id") or incoming.get("title_id", "")
    merged["content_id"] = merged.get("content_id") or incoming.get("content_id", "")
    merged["region"] = merged.get("region") if merged.get("region") not in ("", "UNK") else incoming.get("region", "UNK")
    merged["console"] = merged.get("console") or incoming.get("console", "PS3")
    merged["folder_name"] = dest_dir.name

    for key in ("packages", "updates", "raps"):
        by_rel = {item.get("rel_path", idx): item for idx, item in enumerate(merged.get(key, []))}
        for item in incoming.get(key, []):
            by_rel[item.get("rel_path", item.get("filename", ""))] = item
        items_list = list(by_rel.values())
        if key == "updates":
            items_list.sort(key=lambda u: u.get("version", ""))
        merged[key] = items_list

    merged["total_size"] = _compute_bundle_size(dest_dir)
    merged["updated_at"] = _now_iso()
    return merged


def archive_bundle(
    src_bundle_dir: Path,
    archive_root: Path,
    move: bool = False,
    progress_cb: Optional[Callable[[str, int, int], None]] = None,
) -> Path:
    """Transfer a staged game bundle folder to the SMB/local Archive root, preserving folder hierarchy.

    Merges into an existing '[TITLE_ID] ...' archive folder if present, merges metadata.json,
    and updates <archive_root>/index.json. No zipping.
    """
    src = Path(src_bundle_dir)
    archive = Path(archive_root)
    archive.mkdir(parents=True, exist_ok=True)

    src_meta: dict = {}
    src_meta_path = src / METADATA_FILENAME
    if src_meta_path.exists():
        try:
            src_meta = json.loads(src_meta_path.read_text(encoding="utf-8"))
        except Exception:
            src_meta = {}

    tid = src_meta.get("title_id", "")
    existing_dest = find_existing_bundle_dir(archive, tid) if tid else None
    dest = existing_dest if existing_dest is not None else (archive / src.name)
    dest.mkdir(parents=True, exist_ok=True)

    all_files = [p for p in sorted(src.rglob("*")) if p.is_file() and p.name != METADATA_FILENAME and not p.name.endswith((".part", ".merging"))]
    total_bytes = sum(p.stat().st_size for p in all_files)
    copied_bytes = 0

    for f in all_files:
        rel = f.relative_to(src)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if progress_cb:
            progress_cb(f"Archiving {src.name}/{rel}...", copied_bytes, total_bytes)
        shutil.copy2(f, target)
        copied_bytes += f.stat().st_size
        if progress_cb:
            progress_cb(f"Archived {src.name}/{rel}", copied_bytes, total_bytes)

    # Merge or write metadata.json
    dest_meta_path = dest / METADATA_FILENAME
    if dest_meta_path.exists():
        try:
            existing_meta = json.loads(dest_meta_path.read_text(encoding="utf-8"))
        except Exception:
            existing_meta = {}
        merged = _merge_metadata_dicts(existing_meta, src_meta, dest)
    else:
        merged = dict(src_meta)
        merged["folder_name"] = dest.name
        merged["total_size"] = _compute_bundle_size(dest)
        merged["updated_at"] = _now_iso()
    dest_meta_path.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Optionally remove local staged bundle after verified transfer
    if move and src.resolve() != dest.resolve():
        shutil.rmtree(src, ignore_errors=True)
        rebuild_index(src.parent)

    rebuild_index(archive)
    return dest
