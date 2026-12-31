"""Direct SMB2/SMB3 Archive client using smbprotocol (no OS mount required)."""

from __future__ import annotations

import json
import shutil
import stat as stat_mod
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Optional
from urllib.parse import urlparse

from .archive import (
    INDEX_FILENAME,
    METADATA_FILENAME,
    BundleRecord,
    _now_iso,
    rebuild_index as rebuild_local_index,
)
from .transfer import FAT32_MAX_BYTES, StagedFile

try:
    import smbclient  # type: ignore
except ImportError:  # pragma: no cover
    smbclient = None  # type: ignore

CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming chunks over LAN


@dataclass
class SmbTarget:
    """Connection parameters for a direct SMB2/SMB3 archive share."""

    host: str
    share: str
    base_path: str = ""
    username: str = ""
    password: str = ""
    port: int = 445

    @property
    def is_configured(self) -> bool:
        return bool(self.host.strip() and self.share.strip())

    @property
    def display_uri(self) -> str:
        sub = self.base_path.strip("/\\").replace("\\", "/")
        base = f"smb://{self.host.strip()}/{self.share.strip()}"
        return f"{base}/{sub}" if sub else base


def parse_smb_uri(uri: str) -> tuple[str, int, str, str]:
    """Parse smb://host[:port]/share/path or \\\\host\\share\\path into (host, port, share, path)."""
    raw = (uri or "").strip()
    if raw.startswith("\\\\"):
        parts = [p for p in raw.lstrip("\\").split("\\") if p]
        host = parts[0] if len(parts) >= 1 else ""
        share = parts[1] if len(parts) >= 2 else ""
        sub = "/".join(parts[2:]) if len(parts) > 2 else ""
        return host, 445, share, sub

    if raw.lower().startswith("smb://"):
        parsed = urlparse(raw)
        host = parsed.hostname or ""
        port = parsed.port or 445
        parts = [p for p in (parsed.path or "").split("/") if p]
        share = parts[0] if len(parts) >= 1 else ""
        sub = "/".join(parts[1:]) if len(parts) > 1 else ""
        return host, port, share, sub

    return raw, 445, "", ""


def _merge_remote_metadata(existing: dict, incoming: dict, folder_name: str, total_size: int) -> dict:
    """Merge incoming bundle metadata.json into an existing remote bundle's metadata.json."""
    merged = dict(existing)
    if not merged.get("game_name") or (incoming.get("packages") and not existing.get("packages")):
        merged["game_name"] = incoming.get("game_name", merged.get("game_name", folder_name))
    merged["title_id"] = merged.get("title_id") or incoming.get("title_id", "")
    merged["content_id"] = merged.get("content_id") or incoming.get("content_id", "")
    merged["region"] = merged.get("region") if merged.get("region") not in ("", "UNK") else incoming.get("region", "UNK")
    merged["console"] = merged.get("console") or incoming.get("console", "PS3")
    merged["folder_name"] = folder_name

    for key in ("packages", "updates", "raps"):
        by_rel = {item.get("rel_path", idx): item for idx, item in enumerate(merged.get(key, []))}
        for item in incoming.get(key, []):
            by_rel[item.get("rel_path", item.get("filename", ""))] = item
        items_list = list(by_rel.values())
        if key == "updates":
            items_list.sort(key=lambda u: u.get("version", ""))
        merged[key] = items_list

    merged["total_size"] = total_size
    merged["updated_at"] = _now_iso()
    return merged


class SmbArchiveClient:
    """Pure-Python SMB2/SMB3 client for reading/writing PKGi-PC bundles directly on a NAS share."""

    def __init__(self, target: SmbTarget, timeout: int = 15, backend=None):
        self.target = target
        self.timeout = timeout
        self._smb = backend if backend is not None else smbclient
        if self._smb is None:
            raise RuntimeError("smbprotocol is not installed. Run: pip install smbprotocol")

    def _unc(self, *parts: str) -> str:
        host = self.target.host.strip()
        share = self.target.share.strip().strip("/\\")
        segs: list[str] = []
        base = self.target.base_path.strip().strip("/\\")
        if base:
            segs.extend(p for p in base.replace("/", "\\").split("\\") if p)
        for part in parts:
            if part:
                segs.extend(p for p in str(part).replace("/", "\\").split("\\") if p)
        tail = "\\".join(segs)
        return f"\\\\{host}\\{share}\\{tail}" if tail else f"\\\\{host}\\{share}"

    def connect(self) -> None:
        if not self.target.is_configured:
            raise ValueError("SMB host and share name are required.")
        user = self.target.username.strip() or "guest"
        pwd = self.target.password or ""
        self._smb.register_session(
            self.target.host.strip(),
            username=user,
            password=pwd,
            port=int(self.target.port or 445),
            connection_timeout=self.timeout,
        )

    def _ensure_dir(self, unc_dir: str) -> None:
        self._smb.makedirs(unc_dir, exist_ok=True)

    def _read_text(self, unc_file: str) -> Optional[str]:
        try:
            with self._smb.open_file(unc_file, mode="r", encoding="utf-8") as fh:
                return fh.read()
        except FileNotFoundError:
            return None
        except OSError:
            return None

    def _write_text(self, unc_file: str, text: str) -> None:
        with self._smb.open_file(unc_file, mode="w", encoding="utf-8") as fh:
            fh.write(text)

    def _walk_remote_files(self, root_unc: str, rel_prefix: str = "") -> list[tuple[str, str, int]]:
        """Recursively list (unc_path, posix_rel_path, size) under root_unc."""
        found: list[tuple[str, str, int]] = []
        try:
            entries = list(self._smb.scandir(root_unc))
        except OSError:
            return found

        for entry in sorted(entries, key=lambda e: e.name):
            child_unc = f"{root_unc}\\{entry.name}"
            child_rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            if entry.is_dir():
                found.extend(self._walk_remote_files(child_unc, child_rel))
            elif entry.is_file():
                try:
                    st = entry.stat()
                    sz = int(st.st_size)
                except OSError:
                    sz = 0
                found.append((child_unc, child_rel, sz))
        return found

    def _compute_remote_bundle_size(self, bundle_unc: str) -> int:
        total = 0
        for _, rel, sz in self._walk_remote_files(bundle_unc):
            name = PurePosixPath(rel).name
            if name != METADATA_FILENAME and not name.endswith((".part", ".merging")):
                total += sz
        return total

    def _find_existing_remote_bundle(self, title_id: str) -> Optional[str]:
        if not title_id:
            return None
        prefix = f"[{title_id.upper()}] "
        root_unc = self._unc()
        try:
            for entry in sorted(self._smb.scandir(root_unc), key=lambda e: e.name):
                if entry.is_dir() and entry.name.upper().startswith(prefix):
                    return entry.name
        except OSError:
            return None
        return None

    def test_connection(self) -> tuple[bool, str]:
        """Connect to SMB share, ensure base_path exists, and count folders."""
        try:
            self.connect()
            root_unc = self._unc()
            self._ensure_dir(root_unc)
            entries = list(self._smb.scandir(root_unc))
            dirs = sum(1 for e in entries if e.is_dir())
            return True, f"SMB connected: {self.target.display_uri} ({dirs} folder(s))"
        except Exception as exc:
            return False, f"SMB connection failed: {exc}"

    def _load_remote_bundle_record(self, folder_name: str) -> Optional[BundleRecord]:
        bundle_unc = self._unc(folder_name)
        meta_raw = self._read_text(f"{bundle_unc}\\{METADATA_FILENAME}")
        if meta_raw:
            try:
                meta = json.loads(meta_raw)
                return BundleRecord(
                    bundle_dir=Path(bundle_unc),
                    folder_name=folder_name,
                    title_id=meta.get("title_id", ""),
                    game_name=meta.get("game_name", folder_name),
                    content_id=meta.get("content_id", ""),
                    region=meta.get("region", "UNK"),
                    console=meta.get("console", "PS3"),
                    packages=list(meta.get("packages", [])),
                    updates=list(meta.get("updates", [])),
                    raps=list(meta.get("raps", [])),
                    total_size=int(meta.get("total_size", 0) or self._compute_remote_bundle_size(bundle_unc)),
                    updated_at=meta.get("updated_at", ""),
                )
            except Exception:
                pass

        # Fallback: synthesize from remote .pkg/.rap/.pup files
        files = self._walk_remote_files(bundle_unc)
        pkgs = []
        raps = []
        total_sz = 0
        for _, rel, sz in files:
            low = PurePosixPath(rel).suffix.lower()
            if low in (".pkg", ".pup"):
                pkgs.append({"filename": PurePosixPath(rel).name, "rel_path": rel, "size": sz})
                total_sz += sz
            elif low == ".rap":
                raps.append({"filename": PurePosixPath(rel).name, "rel_path": rel})
                total_sz += sz
        if not pkgs and not raps:
            return None
        return BundleRecord(
            bundle_dir=Path(bundle_unc),
            folder_name=folder_name,
            title_id="",
            game_name=folder_name,
            content_id="",
            region="UNK",
            console="PS3",
            packages=pkgs,
            updates=[],
            raps=raps,
            total_size=total_sz,
            updated_at="",
        )

    def rebuild_index(self) -> list[BundleRecord]:
        """Walk the remote SMB archive directory, regenerate index.json, and return BundleRecords."""
        self.connect()
        root_unc = self._unc()
        self._ensure_dir(root_unc)

        records: list[BundleRecord] = []
        for entry in sorted(self._smb.scandir(root_unc), key=lambda e: e.name):
            if not entry.is_dir():
                continue
            rec = self._load_remote_bundle_record(entry.name)
            if rec is not None:
                records.append(rec)

        payload = {
            "schema_version": 1,
            "updated_at": _now_iso(),
            "bundle_count": len(records),
            "total_size": sum(r.total_size for r in records),
            "bundles": [r.to_index_entry() for r in records],
        }
        self._write_text(self._unc(INDEX_FILENAME), json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        return records

    def load_index(self) -> list[BundleRecord]:
        """Fast-load remote index.json over SMB (rebuilds automatically if missing)."""
        self.connect()
        root_unc = self._unc()
        self._ensure_dir(root_unc)
        raw = self._read_text(self._unc(INDEX_FILENAME))
        if not raw:
            return self.rebuild_index()
        try:
            data = json.loads(raw)
            out: list[BundleRecord] = []
            for entry in data.get("bundles", []):
                fname = entry.get("folder_name", "")
                out.append(
                    BundleRecord(
                        bundle_dir=Path(self._unc(fname)),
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
            return self.rebuild_index()

    def upload_bundle(
        self,
        src_bundle_dir: Path,
        move: bool = False,
        progress_cb: Optional[Callable[[str, int, int], None]] = None,
    ) -> str:
        """Stream a local staged game bundle directly to the SMB Archive share.

        Preserves the exact folder hierarchy (no zipping), merges into an existing
        '[TITLE_ID] ...' remote folder if present, merges metadata.json, and refreshes index.json.
        """
        self.connect()
        src = Path(src_bundle_dir)
        root_unc = self._unc()
        self._ensure_dir(root_unc)

        src_meta: dict = {}
        src_meta_path = src / METADATA_FILENAME
        if src_meta_path.exists():
            try:
                src_meta = json.loads(src_meta_path.read_text(encoding="utf-8"))
            except Exception:
                src_meta = {}

        tid = src_meta.get("title_id", "")
        existing_folder = self._find_existing_remote_bundle(tid) if tid else None
        dest_folder = existing_folder or src.name
        dest_unc = self._unc(dest_folder)
        self._ensure_dir(dest_unc)

        all_files = [
            p
            for p in sorted(src.rglob("*"))
            if p.is_file() and p.name != METADATA_FILENAME and not p.name.endswith((".part", ".merging"))
        ]
        total_bytes = sum(p.stat().st_size for p in all_files)
        copied_bytes = 0

        for f in all_files:
            rel_posix = str(f.relative_to(src)).replace("\\", "/")
            rel_parts = rel_posix.split("/")
            remote_file_unc = self._unc(dest_folder, *rel_parts)
            if len(rel_parts) > 1:
                self._ensure_dir(self._unc(dest_folder, *rel_parts[:-1]))

            if progress_cb:
                progress_cb(f"SMB uploading {dest_folder}/{rel_posix}...", copied_bytes, total_bytes)

            with f.open("rb") as local_fh, self._smb.open_file(remote_file_unc, mode="wb") as remote_fh:
                while True:
                    chunk = local_fh.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    remote_fh.write(chunk)
                    copied_bytes += len(chunk)
                    if progress_cb:
                        progress_cb(f"SMB uploading {dest_folder}/{rel_posix}...", copied_bytes, total_bytes)

        # Merge or write remote metadata.json
        remote_meta_unc = f"{dest_unc}\\{METADATA_FILENAME}"
        remote_total_sz = self._compute_remote_bundle_size(dest_unc)
        existing_raw = self._read_text(remote_meta_unc)
        if existing_raw:
            try:
                existing_meta = json.loads(existing_raw)
            except Exception:
                existing_meta = {}
            merged = _merge_remote_metadata(existing_meta, src_meta, dest_folder, remote_total_sz)
        else:
            merged = dict(src_meta)
            merged["folder_name"] = dest_folder
            merged["total_size"] = remote_total_sz
            merged["updated_at"] = _now_iso()
        self._write_text(remote_meta_unc, json.dumps(merged, indent=2, ensure_ascii=False) + "\n")

        if move:
            shutil.rmtree(src, ignore_errors=True)
            rebuild_local_index(src.parent)

        self.rebuild_index()
        return f"{self.target.display_uri}/{dest_folder}"

    def download_bundle(
        self,
        folder_name: str,
        dest_library_root: Path,
        progress_cb: Optional[Callable[[str, int, int], None]] = None,
    ) -> Path:
        """Download an archived game bundle from SMB back into a local Library folder."""
        self.connect()
        clean = folder_name.strip("/\\")
        if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
            raise ValueError(f"Invalid SMB bundle folder name: {folder_name!r}")

        bundle_unc = self._unc(clean)
        remote_files = self._walk_remote_files(bundle_unc)
        if not remote_files:
            raise FileNotFoundError(f"No files found in SMB bundle '{clean}'.")

        dest_dir = Path(dest_library_root) / clean
        dest_dir.mkdir(parents=True, exist_ok=True)
        total_bytes = sum(sz for _, _, sz in remote_files)
        copied_bytes = 0

        for unc_path, rel_posix, _ in remote_files:
            rel_parts = [p for p in rel_posix.split("/") if p and p not in (".", "..")]
            if not rel_parts:
                continue
            local_file = dest_dir.joinpath(*rel_parts)
            local_file.parent.mkdir(parents=True, exist_ok=True)
            if progress_cb:
                progress_cb(f"SMB downloading {clean}/{rel_posix}...", copied_bytes, total_bytes)

            with self._smb.open_file(unc_path, mode="rb") as remote_fh, local_file.open("wb") as local_fh:
                while True:
                    chunk = remote_fh.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    local_fh.write(chunk)
                    copied_bytes += len(chunk)
                    if progress_cb:
                        progress_cb(f"SMB downloading {clean}/{rel_posix}...", copied_bytes, total_bytes)

        rebuild_local_index(Path(dest_library_root))
        return dest_dir

    def _rmtree_remote(self, dir_unc: str) -> None:
        """Recursively delete a directory tree on the SMB share."""
        try:
            entries = list(self._smb.scandir(dir_unc))
        except Exception:
            return
        for entry in entries:
            if entry.name in (".", ".."):
                continue
            child_unc = f"{dir_unc}\\{entry.name}"
            if entry.is_dir():
                self._rmtree_remote(child_unc)
            else:
                try:
                    self._smb.remove(child_unc)
                except Exception:
                    pass
        try:
            self._smb.rmdir(dir_unc)
        except Exception:
            pass

    def delete_bundle(self, folder_name: str) -> bool:
        """Delete a game bundle folder from the SMB Archive share and rebuild index.json."""
        self.connect()
        clean = folder_name.strip("/\\")
        if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
            raise ValueError(f"Invalid SMB bundle folder name: {folder_name!r}")
        bundle_unc = self._unc(clean)
        self._rmtree_remote(bundle_unc)
        self.rebuild_index()
        return True

    def scan_remote_bundle_files(self, folder_name: str) -> list[StagedFile]:
        """List .pkg, .rap, and .pup files in a remote SMB bundle with direct SMB read streams."""
        self.connect()
        bundle_unc = self._unc(folder_name)
        out: list[StagedFile] = []
        for unc_path, rel_posix, sz in self._walk_remote_files(bundle_unc):
            name = PurePosixPath(rel_posix).name
            if name.endswith((".part", ".merging")):
                continue
            low = PurePosixPath(rel_posix).suffix.lower()
            if low == ".pkg":
                kind = "PKG"
            elif low == ".rap":
                kind = "RAP"
            elif low == ".pup":
                kind = "FIRMWARE"
            else:
                continue

            smb_mod = self._smb

            def _make_opener(target_unc: str):
                return lambda: smb_mod.open_file(target_unc, mode="rb")

            out.append(
                StagedFile(
                    path=Path(name),
                    rel_path=rel_posix,
                    kind=kind,
                    size=sz,
                    exceeds_fat32=sz > FAT32_MAX_BYTES,
                    open_stream=_make_opener(unc_path),
                )
            )
        return out
