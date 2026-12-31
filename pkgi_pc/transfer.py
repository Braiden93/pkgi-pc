"""PS3 staging scanner, USB exporter, FTP pusher (webMAN/multiMAN), and LAN HTTP server."""

from __future__ import annotations

import ftplib
import http.server
import io
import os
import re
import shutil
import socket
import socketserver
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Optional
from urllib.parse import quote

import requests

FAT32_MAX_BYTES = 4 * 1024 * 1024 * 1024 - 1  # 4 GiB - 1 byte


@dataclass
class StagedFile:
    path: Path
    rel_path: str
    kind: str  # "PKG", "RAP", "FIRMWARE", "OTHER"
    size: int
    exceeds_fat32: bool
    open_stream: Optional[Callable[[], BinaryIO]] = None


def scan_staged_files(staging_dir: Path) -> list[StagedFile]:
    """List all staged .pkg, .rap, and .pup files under staging_dir."""
    root = Path(staging_dir)
    if not root.exists():
        return []
    out: list[StagedFile] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if p.name.endswith((".part", ".merging")):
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
                rel_path=str(p.relative_to(root)),
                kind=kind,
                size=size,
                exceeds_fat32=size > FAT32_MAX_BYTES,
            )
        )
    return out


def export_to_usb(
    staged_files: list[StagedFile],
    usb_root: Path,
    progress_cb: Optional[Callable[[str, int, int], None]] = None,
) -> tuple[int, list[str]]:
    """Copy staged files to a USB drive using PS3-compatible folder layout.

    Returns (copied_count, warnings_or_errors).
    """
    usb = Path(usb_root)
    copied = 0
    messages: list[str] = []
    total_files = len(staged_files)

    for idx, sf in enumerate(staged_files, start=1):
        if sf.kind == "PKG":
            dest = usb / "packages" / sf.path.name
            if sf.exceeds_fat32:
                messages.append(f"Warning: {sf.path.name} exceeds 4 GiB (FAT32 limit — use NTFS/exFAT or FTP/LAN instead).")
        elif sf.kind == "RAP":
            dest = usb / "exdata" / sf.path.name
        elif sf.kind == "FIRMWARE":
            dest = usb / "PS3" / "UPDATE" / "PS3UPDAT.PUP"
        else:
            dest = usb / sf.path.name

        if progress_cb:
            progress_cb(f"Copying {sf.path.name} ({idx}/{total_files})...", idx - 1, total_files)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sf.path, dest)
            copied += 1
        except Exception as exc:
            messages.append(f"Failed to copy {sf.path.name}: {exc}")

    if progress_cb:
        progress_cb(f"USB export complete ({copied}/{total_files}).", total_files, total_files)
    return copied, messages


class PS3FtpTransfer:
    """Direct FTP push to a PS3 running webMAN MOD / multiMAN / Rebug / HEN FTP."""

    @staticmethod
    def test_connection(host: str, port: int = 21, user: str = "anonymous", password: str = "", timeout: int = 8) -> tuple[bool, str]:
        try:
            with ftplib.FTP(encoding="latin-1") as ftp:
                ftp.connect(host, port, timeout=timeout)
                ftp.login(user or "anonymous", password or "")
                welcome = ftp.getwelcome()
                return True, f"Connected to {host}:{port} — {welcome}"
        except Exception as exc:
            return False, f"FTP connection failed: {exc}"

    @staticmethod
    def send_webman_notify(host: str, message: str, timeout: int = 3) -> bool:
        """Send an optional on-screen notification to a PS3 running webMAN MOD."""
        try:
            url = f"http://{host}/popup.ps3?{quote(message)}"
            resp = requests.get(url, timeout=timeout)
            return resp.status_code == 200
        except Exception:
            return False

    @staticmethod
    def push_files(
        host: str,
        port: int,
        user: str,
        password: str,
        files: list[StagedFile],
        packages_dir: str = "/dev_hdd0/packages",
        exdata_dir: str = "/dev_hdd0/exdata",
        progress_cb: Optional[Callable[[str, int, int, float], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        webman_notify: bool = True,
    ) -> tuple[int, list[str]]:
        """Upload staged PKG/RAP files to PS3 over FTP with live speed and skip-if-same-size."""
        uploaded = 0
        logs: list[str] = []
        total_bytes = sum(f.size for f in files)
        sent_total = 0

        with ftplib.FTP(encoding="latin-1") as ftp:
            ftp.connect(host, port, timeout=15)
            ftp.login(user or "anonymous", password or "")
            ftp.set_pasv(True)

            def _ensure_remote_dir(path_str: str) -> None:
                try:
                    ftp.cwd(path_str)
                except ftplib.error_perm:
                    parts = [p for p in path_str.split("/") if p]
                    cur = ""
                    for p in parts:
                        cur += "/" + p
                        try:
                            ftp.cwd(cur)
                        except ftplib.error_perm:
                            try:
                                ftp.mkd(cur)
                            except ftplib.error_perm:
                                pass
                            ftp.cwd(cur)

            for sf in files:
                if cancel_event and cancel_event.is_set():
                    logs.append("Transfer cancelled by user.")
                    break

                if sf.kind == "RAP":
                    remote_dir = exdata_dir
                elif sf.kind == "PKG":
                    remote_dir = packages_dir
                else:
                    logs.append(f"Skipped {sf.path.name} (firmware PUP should be installed via USB PS3/UPDATE/PS3UPDAT.PUP).")
                    sent_total += sf.size
                    continue

                _ensure_remote_dir(remote_dir)
                remote_name = sf.path.name

                # Skip if remote file exists with identical size
                try:
                    remote_size = ftp.size(remote_name)
                    if remote_size == sf.size:
                        logs.append(f"Skipped {remote_name} (already on PS3 with matching size).")
                        sent_total += sf.size
                        uploaded += 1
                        if progress_cb:
                            progress_cb(f"Skipped {remote_name}", sent_total, total_bytes, 0.0)
                        continue
                except Exception:
                    pass

                start_t = time.monotonic()
                file_sent = 0

                def _cb(block: bytes) -> None:
                    nonlocal file_sent, sent_total
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Cancelled")
                    n = len(block)
                    file_sent += n
                    sent_total += n
                    elapsed = max(0.05, time.monotonic() - start_t)
                    if progress_cb:
                        progress_cb(f"Uploading {remote_name}", sent_total, total_bytes, file_sent / elapsed)

                stream_ctx = sf.open_stream() if sf.open_stream is not None else sf.path.open("rb")
                with stream_ctx as fh:
                    ftp.storbinary(f"STOR {remote_name}", fh, blocksize=262144, callback=_cb)

                uploaded += 1
                logs.append(f"Uploaded {remote_name} -> {remote_dir}/{remote_name}")

        if webman_notify and uploaded > 0:
            PS3FtpTransfer.send_webman_notify(host, f"PKGi-PC: {uploaded} file(s) transferred!")
        return uploaded, logs

    @staticmethod
    def _build_mirror_config_text(existing_text: str, mirror_url: str) -> str:
        """Strip existing url/url_* lines and prepend our LAN PKGi mirror URL while keeping user prefs.

        Note: bucanero/pkgi-ps3 expects pure `key value` lines with no `#` comments.
        """
        kept_lines: list[str] = []
        for raw in (existing_text or "").splitlines():
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            low = stripped.lower()
            if low.startswith("url ") or low.startswith("url_"):
                continue
            kept_lines.append(stripped)
        return "\n".join([f"url {mirror_url.strip()}"] + kept_lines) + "\n"

    @staticmethod
    def _is_pkgi_cache_file(filename: str) -> bool:
        """Return True for PKGi PS3 cached database/format files in USRDIR."""
        low = filename.lower()
        return low == "pkgi.txt" or low == "dbformat.txt" or (low.startswith("pkgi_") and low.endswith(".txt"))

    @staticmethod
    def _list_ftp_filenames(ftp: ftplib.FTP) -> list[str]:
        """List plain filenames in the current FTP working directory."""
        names: list[str] = []
        try:
            for entry in ftp.nlst():
                base = entry.rstrip("/").split("/")[-1]
                if base and base not in (".", ".."):
                    names.append(base)
        except ftplib.error_perm:
            pass
        return names

    @staticmethod
    def apply_pkgi_mirror_config(
        host: str,
        port: int,
        user: str,
        password: str,
        mirror_url: str,
        pkgi_usrdir: str = "/dev_hdd0/game/NP00PKGI3/USRDIR",
        webman_notify: bool = True,
        timeout: int = 10,
    ) -> tuple[bool, str]:
        """Connect to PS3 FTP, back up existing PKGi config + cached DBs once, clear cache, and point to our LAN mirror."""
        if not host.strip():
            return False, "Enter your PS3 IP address first."
        if not mirror_url.strip():
            return False, "Start the Local Mirror or connect to Remote Server first so a mirror URL is available."

        cfg_name = "config.txt"
        bak_dir = "pkgi_pc_backup"
        legacy_bak = "config.txt.pkgi_pc.bak"
        try:
            with ftplib.FTP(encoding="latin-1") as ftp:
                ftp.connect(host.strip(), int(port or 21), timeout=timeout)
                ftp.login(user.strip() or "anonymous", password or "")
                ftp.set_pasv(True)
                ftp.cwd(pkgi_usrdir)

                def _download_bytes(path_or_name: str) -> Optional[bytes]:
                    buf = io.BytesIO()
                    try:
                        ftp.retrbinary(f"RETR {path_or_name}", buf.write)
                        return buf.getvalue()
                    except ftplib.error_perm:
                        return None

                def _ensure_backup_dir() -> None:
                    try:
                        ftp.mkd(bak_dir)
                    except ftplib.error_perm:
                        pass

                usrdir_files = PS3FtpTransfer._list_ftp_filenames(ftp)
                existing_cfg = _download_bytes(cfg_name)
                has_backup = _download_bytes(f"{bak_dir}/{cfg_name}") is not None
                backed_up_files: list[str] = []

                # Back up original config.txt + all cached pkgi*.txt / dbformat.txt once
                if not has_backup:
                    _ensure_backup_dir()
                    # If an earlier version created config.txt.pkgi_pc.bak, migrate it into pkgi_pc_backup/config.txt
                    legacy_bytes = _download_bytes(legacy_bak)
                    if legacy_bytes is not None:
                        ftp.storbinary(f"STOR {bak_dir}/{cfg_name}", io.BytesIO(legacy_bytes))
                        backed_up_files.append(cfg_name)
                    elif existing_cfg is not None:
                        ftp.storbinary(f"STOR {bak_dir}/{cfg_name}", io.BytesIO(existing_cfg))
                        backed_up_files.append(cfg_name)

                    for fname in usrdir_files:
                        if PS3FtpTransfer._is_pkgi_cache_file(fname):
                            raw = _download_bytes(fname)
                            if raw is not None:
                                ftp.storbinary(f"STOR {bak_dir}/{fname}", io.BytesIO(raw))
                                backed_up_files.append(fname)

                # Clear all cached pkgi.txt / pkgi_*.txt / dbformat.txt so PS3 PKGi is forced to refresh cleanly
                cleared = 0
                for fname in usrdir_files:
                    if PS3FtpTransfer._is_pkgi_cache_file(fname):
                        try:
                            ftp.delete(fname)
                            cleared += 1
                        except ftplib.error_perm:
                            pass

                existing_text = existing_cfg.decode("utf-8", errors="replace") if existing_cfg else ""
                new_text = PS3FtpTransfer._build_mirror_config_text(existing_text, mirror_url)
                ftp.storbinary(f"STOR {cfg_name}", io.BytesIO(new_text.encode("utf-8")))

                # Also push the live pkgi.txt directly to USRDIR so PS3 PKGi loads the mirror immediately
                pushed_pkgi = False
                try:
                    resp = requests.get(mirror_url.strip(), timeout=timeout)
                    if resp.status_code == 200 and resp.content is not None:
                        ftp.storbinary("STOR pkgi.txt", io.BytesIO(resp.content))
                        pushed_pkgi = True
                except Exception:
                    pass

            if webman_notify:
                msg_popup = (
                    "PKGi-PC: LAN Mirror synced! Open PKGi to browse."
                    if pushed_pkgi
                    else "PKGi-PC: LAN Mirror active! Open PKGi and press Refresh."
                )
                PS3FtpTransfer.send_webman_notify(host.strip(), msg_popup)
            bak_note = f"backed up {len(backed_up_files)} file(s) to {bak_dir}/" if backed_up_files else f"existing {bak_dir}/ preserved"
            sync_note = ", pushed fresh pkgi.txt" if pushed_pkgi else ""
            return True, f"Switched PS3 PKGi -> {mirror_url} ({bak_note}, cleared {cleared} cached DB file(s){sync_note})."
        except Exception as exc:
            return False, f"PS3 FTP config update failed: {exc}"

    @staticmethod
    def restore_pkgi_config(
        host: str,
        port: int,
        user: str,
        password: str,
        pkgi_usrdir: str = "/dev_hdd0/game/NP00PKGI3/USRDIR",
        webman_notify: bool = True,
        timeout: int = 10,
    ) -> tuple[bool, str]:
        """Clear mirror cache and restore original config.txt + backed-up DB files from pkgi_pc_backup/."""
        if not host.strip():
            return False, "Enter your PS3 IP address first."
        cfg_name = "config.txt"
        bak_dir = "pkgi_pc_backup"
        legacy_bak = "config.txt.pkgi_pc.bak"
        try:
            with ftplib.FTP(encoding="latin-1") as ftp:
                ftp.connect(host.strip(), int(port or 21), timeout=timeout)
                ftp.login(user.strip() or "anonymous", password or "")
                ftp.set_pasv(True)
                ftp.cwd(pkgi_usrdir)

                def _download_bytes(path_or_name: str) -> Optional[bytes]:
                    buf = io.BytesIO()
                    try:
                        ftp.retrbinary(f"RETR {path_or_name}", buf.write)
                        return buf.getvalue()
                    except ftplib.error_perm:
                        return None

                # List files inside pkgi_pc_backup/
                backup_files: list[str] = []
                try:
                    ftp.cwd(f"{pkgi_usrdir}/{bak_dir}")
                    backup_files = PS3FtpTransfer._list_ftp_filenames(ftp)
                    ftp.cwd(pkgi_usrdir)
                except ftplib.error_perm:
                    ftp.cwd(pkgi_usrdir)

                if not backup_files:
                    legacy_bytes = _download_bytes(legacy_bak)
                    if legacy_bytes is None:
                        return False, f"No backup found in {pkgi_usrdir}/{bak_dir}/."
                    # Clear mirror cache before restoring legacy backup
                    for fname in PS3FtpTransfer._list_ftp_filenames(ftp):
                        if PS3FtpTransfer._is_pkgi_cache_file(fname):
                            try:
                                ftp.delete(fname)
                            except ftplib.error_perm:
                                pass
                    ftp.storbinary(f"STOR {cfg_name}", io.BytesIO(legacy_bytes))
                    if webman_notify:
                        PS3FtpTransfer.send_webman_notify(host.strip(), "PKGi-PC: Original PKGi config restored!")
                    return True, f"Restored {pkgi_usrdir}/config.txt from legacy backup and cleared mirror cache."

                # Clear our mirror's cached pkgi*.txt / dbformat.txt before restoring original repo files
                cleared = 0
                for fname in PS3FtpTransfer._list_ftp_filenames(ftp):
                    if PS3FtpTransfer._is_pkgi_cache_file(fname):
                        try:
                            ftp.delete(fname)
                            cleared += 1
                        except ftplib.error_perm:
                            pass

                restored = 0
                for fname in backup_files:
                    raw = _download_bytes(f"{bak_dir}/{fname}")
                    if raw is not None:
                        ftp.storbinary(f"STOR {fname}", io.BytesIO(raw))
                        restored += 1

            if webman_notify:
                PS3FtpTransfer.send_webman_notify(host.strip(), "PKGi-PC: Original PKGi repo & config restored!")
            return True, f"Restored {restored} file(s) from {bak_dir}/ and cleared {cleared} mirror cache file(s)."
        except Exception as exc:
            return False, f"PS3 FTP restore failed: {exc}"


def get_lan_ip() -> str:
    """Detect the primary local LAN IPv4 address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def _clean_csv_field(text: str) -> str:
    return (text or "").replace(",", " ").replace("\r", " ").replace("\n", " ").strip()


def generate_lan_pkgi_manifest(staging_dir: Path, base_url: str, url_prefix: str = "") -> Path:
    """Generate a local pkgi.txt inside staging_dir pointing to the LAN HTTP server.

    Reads per-bundle metadata.json when available so PS3 PKGi gets accurate Content IDs,
    content types, human-readable names, RAP licenses, and checksums; falls back to raw
    .pkg/.rap scanning for manual folders.
    """
    import json
    from .models import ContentType

    root = Path(staging_dir)
    root.mkdir(parents=True, exist_ok=True)
    prefix = url_prefix.strip("/")
    base = base_url.rstrip("/")
    type_by_label = {ct.label.lower(): int(ct) for ct in ContentType}

    lines: list[str] = []
    seen_rel: set[str] = set()

    def _build_url(rel_posix: str) -> str:
        parts = [quote(p) for p in Path(rel_posix).parts]
        if prefix:
            return f"{base}/{prefix}/" + "/".join(parts)
        return f"{base}/" + "/".join(parts)

    # 1. Read structured bundle folders with metadata.json
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        meta_path = child / "metadata.json"
        if not meta_path.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue

        rap_by_cid: dict[str, str] = {}
        fallback_rap = ""
        for r in meta.get("raps", []):
            r_hex = (r.get("rap_hex") or "").strip().upper()
            if not r_hex and r.get("rel_path"):
                rp = child / r["rel_path"]
                if rp.exists() and rp.stat().st_size == 16:
                    r_hex = rp.read_bytes().hex().upper()
            if r_hex:
                if r.get("content_id"):
                    rap_by_cid[r["content_id"]] = r_hex
                if not fallback_rap:
                    fallback_rap = r_hex

        entries = list(meta.get("packages", [])) + list(meta.get("updates", []))
        for idx, entry in enumerate(entries):
            rel_in_bundle = entry.get("rel_path") or entry.get("filename", "")
            if not rel_in_bundle or not rel_in_bundle.lower().endswith(".pkg"):
                continue
            full_path = child / rel_in_bundle
            if not full_path.exists():
                continue
            rel_from_root = str(full_path.relative_to(root)).replace("\\", "/")
            seen_rel.add(rel_from_root)

            cid = entry.get("content_id") or meta.get("content_id") or f"UP0000-LOCAL{idx:04d}_00-0000000000000000"
            ct_label = str(entry.get("content_type", "Game")).lower()
            ct_num = type_by_label.get(ct_label, 1)
            name = _clean_csv_field(entry.get("name") or meta.get("game_name") or full_path.stem)
            desc = _clean_csv_field(f"LAN Mirror ({meta.get('title_id') or meta.get('region', 'PS3')})")
            rap_hex = "" if ct_num == int(ContentType.UPDATE) else rap_by_cid.get(cid, fallback_rap)
            size = full_path.stat().st_size
            checksum = entry.get("checksum", "") if entry.get("hash_algorithm") == "sha256" else ""
            lines.append(f"{cid},{ct_num},{name},{desc},{rap_hex},{_build_url(rel_from_root)},{size},{checksum}")

    # 2. Fallback for any unindexed .pkg files on disk
    staged = scan_staged_files(root)
    rap_map: dict[str, str] = {}
    for sf in staged:
        if sf.kind == "RAP":
            raw = sf.path.read_bytes()
            if len(raw) == 16:
                rap_map[sf.path.stem] = raw.hex().upper()

    cid_re = re.compile(r"([A-Z]{2}\d{4}-[A-Z]{4}\d{5}_\d{2}-[A-Z0-9]{16})", re.IGNORECASE)
    for idx, sf in enumerate(staged):
        if sf.kind != "PKG":
            continue
        rel_posix = sf.rel_path.replace("\\", "/")
        if rel_posix in seen_rel:
            continue
        stem = sf.path.stem
        m_cid = cid_re.search(stem)
        cid = m_cid.group(1).upper() if m_cid else f"UP0000-LOCAL{idx:04d}_00-0000000000000000"
        rap_hex = rap_map.get(cid, rap_map.get(stem, ""))
        lines.append(f"{cid},1,{_clean_csv_field(stem)},Local LAN package,{rap_hex},{_build_url(rel_posix)},{sf.size},")

    manifest_path = root / "pkgi.txt"
    manifest_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return manifest_path


class _RangeHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    """SimpleHTTPRequestHandler with HTTP Range support for PS3 resumable LAN pulls."""

    def send_head(self):
        range_header = self.headers.get("Range")
        if not range_header:
            return super().send_head()

        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            return super().send_head()

        m = re.match(r"bytes=(\d+)-(\d*)", range_header)
        if not m:
            return super().send_head()

        file_size = os.path.getsize(path)
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else file_size - 1
        if start >= file_size:
            self.send_error(416, "Requested Range Not Satisfiable")
            return None
        end = min(end, file_size - 1)
        length = end - start + 1

        f = open(path, "rb")
        f.seek(start)
        self.send_response(206)
        self.send_header("Content-type", self.guess_type(path))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        self._range_remaining = length
        return f

    def copyfile(self, source, outputfile):
        remaining = getattr(self, "_range_remaining", None)
        if remaining is None:
            return super().copyfile(source, outputfile)
        self._range_remaining = None
        bufsize = 262144
        while remaining > 0:
            chunk = source.read(min(bufsize, remaining))
            if not chunk:
                break
            outputfile.write(chunk)
            remaining -= len(chunk)

    def log_message(self, format, *args):
        pass


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class LanHttpServer:
    """Background LAN HTTP server serving the staging directory + auto-generated pkgi.txt."""

    def __init__(self, staging_dir: Path, port: int = 8088) -> None:
        self.staging_dir = Path(staging_dir)
        self.port = port
        self._server: Optional[_ThreadedHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def is_running(self) -> bool:
        return self._server is not None

    @property
    def base_url(self) -> str:
        return f"http://{get_lan_ip()}:{self.port}"

    def start(self) -> str:
        if self._server is not None:
            return self.base_url
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        generate_lan_pkgi_manifest(self.staging_dir, self.base_url)

        directory = str(self.staging_dir)

        class _BoundHandler(_RangeHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=directory, **kwargs)

        self._server = _ThreadedHTTPServer(("0.0.0.0", self.port), _BoundHandler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="pkgi-lan-http")
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
            self._thread = None
