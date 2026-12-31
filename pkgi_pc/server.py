"""Headless CLI-only remote backend daemon (`pkgi-pc-server`).

Runs on a NAS / home server (e.g. thunder-server) with zero Qt dependencies:
- Downloads PKGs, PySN updates, and RAPs via aria2c directly into `library_dir`
  using the per-game bundle layout (`[TITLE_ID] Game Name/` + `metadata.json` + `index.json`).
- Exposes a Local PKGi Mirror (`GET /pkgi.txt` + `GET /files/<path>` with HTTP Range resume)
  so a PS3 running PKGi pulls packages directly from the server at full LAN speed.
- Exposes a JSON REST API (`/api/*`) for the PKGi-PC desktop GUI client.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import re
import shutil
import socket
import socketserver
import threading
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urlparse

from . import __version__
from .archive import load_index, rebuild_index, scan_bundle_files
from .downloader import DownloadManager
from .models import CatalogItem, DownloadTask
from .pkgi_catalog import load_all_catalogs, load_pkgi_config, refresh_online_databases
from .transfer import PS3FtpTransfer, generate_lan_pkgi_manifest, get_lan_ip


def _serialize_task(t: DownloadTask) -> dict:
    return {
        "task_id": t.task_id,
        "content_id": t.item.content_id,
        "title_id": t.item.title_id,
        "name": t.item.name,
        "console": t.item.console,
        "content_type": t.item.content_type.label,
        "status": t.status.value,
        "total_bytes": t.total_bytes,
        "downloaded_bytes": t.downloaded_bytes,
        "progress_pct": round(t.progress_fraction * 100.0, 2),
        "speed_bps": round(t.speed_bps, 2),
        "eta_seconds": t.eta_seconds,
        "error_message": t.error_message,
        "dest_path": str(t.dest_path) if t.dest_path else "",
        "rap_path": str(t.rap_path) if t.rap_path else "",
        "hash_verified": t.hash_verified,
    }


class RemoteBackendState:
    """Thread-safe state container shared by HTTP handler threads."""

    def __init__(
        self,
        library_dir: Path,
        db_dir: Path,
        port: int = 8089,
        token: str = "",
        public_host: str = "",
        download_engine: str = "aria2",
        connections_per_file: int = 16,
        max_concurrent: int = 3,
    ) -> None:
        self.library_dir = Path(library_dir)
        self.db_dir = Path(db_dir)
        self.library_dir.mkdir(parents=True, exist_ok=True)
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.port = port
        self.token = token.strip()
        self.public_host = public_host.strip()
        self._lock = threading.Lock()
        self._catalog: list[CatalogItem] = []
        self._ftp_cancel = threading.Event()
        self._ftp_status: dict = {
            "running": False,
            "message": "Idle",
            "sent_bytes": 0,
            "total_bytes": 0,
            "speed_bps": 0.0,
            "uploaded": 0,
            "logs": [],
        }

        self.downloader = DownloadManager(
            staging_dir=self.library_dir,
            engine=download_engine,
            connections_per_file=connections_per_file,
            max_workers=max_concurrent,
            verify_hashes=True,
            auto_generate_rap=True,
            combine_ps4_pieces=True,
        )
        self.reload_catalog()

    def base_url(self, host_header: str = "") -> str:
        if self.public_host:
            return f"http://{self.public_host}:{self.port}"
        if host_header:
            return f"http://{host_header}"
        return f"http://{get_lan_ip()}:{self.port}"

    def reload_catalog(self) -> list[CatalogItem]:
        items = load_all_catalogs(self.db_dir)
        with self._lock:
            self._catalog = items
        return items

    def get_catalog(self) -> list[CatalogItem]:
        with self._lock:
            return list(self._catalog)

    def refresh_catalog(self) -> tuple[int, list[str]]:
        cfg = load_pkgi_config(self.db_dir)
        results = refresh_online_databases(cfg, self.db_dir)
        items = self.reload_catalog()
        logs = [f"{k}: {'OK' if ok else 'ERR'} — {msg}" for k, (ok, msg) in results.items()]
        return len(items), logs

    def get_ps3_ftp_status(self) -> dict:
        with self._lock:
            return dict(self._ftp_status)

    def cancel_ps3_ftp_push(self) -> None:
        self._ftp_cancel.set()

    def start_ps3_ftp_push(
        self,
        host: str,
        port: int,
        user: str,
        password: str,
        folders: list[str],
        packages_dir: str = "/dev_hdd0/packages",
        exdata_dir: str = "/dev_hdd0/exdata",
        webman_notify: bool = True,
    ) -> tuple[bool, str]:
        with self._lock:
            if self._ftp_status.get("running"):
                return False, "A PS3 FTP transfer is already running on the server."

        lib_root = self.library_dir.resolve()
        files = []
        for folder in folders:
            clean = folder.strip("/")
            if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
                continue
            bdir = (self.library_dir / clean).resolve()
            if bdir.parent == lib_root and bdir.is_dir():
                files.extend(scan_bundle_files(bdir))

        if not files:
            return False, "No PKG/RAP files found in selected library bundle(s)."

        self._ftp_cancel.clear()
        total_bytes = sum(f.size for f in files)
        with self._lock:
            self._ftp_status = {
                "running": True,
                "message": f"Connecting to PS3 FTP {host}:{port} ({len(files)} file(s))...",
                "sent_bytes": 0,
                "total_bytes": total_bytes,
                "speed_bps": 0.0,
                "uploaded": 0,
                "logs": [],
            }

        def _on_prog(msg: str, sent: int, tot: int, spd: float) -> None:
            with self._lock:
                self._ftp_status["message"] = msg
                self._ftp_status["sent_bytes"] = sent
                self._ftp_status["total_bytes"] = tot
                self._ftp_status["speed_bps"] = spd

        def _worker() -> None:
            try:
                uploaded, logs = PS3FtpTransfer.push_files(
                    host=host,
                    port=port,
                    user=user,
                    password=password,
                    files=files,
                    packages_dir=packages_dir,
                    exdata_dir=exdata_dir,
                    progress_cb=_on_prog,
                    cancel_event=self._ftp_cancel,
                    webman_notify=webman_notify,
                )
                done_msg = f"PS3 FTP transfer complete: {uploaded} file(s) sent."
            except Exception as exc:
                uploaded, logs = 0, [f"PS3 FTP error: {exc}"]
                done_msg = f"PS3 FTP error: {exc}"
            with self._lock:
                self._ftp_status["running"] = False
                self._ftp_status["uploaded"] = uploaded
                self._ftp_status["logs"] = logs
                self._ftp_status["message"] = done_msg
                self._ftp_status["speed_bps"] = 0.0

        threading.Thread(target=_worker, daemon=True, name="pkgi-server-ps3-ftp").start()
        return True, f"Started server-to-PS3 FTP push ({len(files)} file(s)) -> {host}:{port}"

    def shutdown(self) -> None:
        self.downloader.shutdown()


class _ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_handler(state: RemoteBackendState):
    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            msg = format % args if args else format
            if "/api/queue" in msg or "/api/ps3/push/status" in msg:
                return
            print(f"[{self.client_address[0]}] {msg}", flush=True)

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _send_text(self, code: int, text: str, content_type: str = "text/plain; charset=utf-8", head_only: bool = False) -> None:
            body = text.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def _check_auth(self) -> bool:
            if not state.token:
                return True
            auth = self.headers.get("Authorization", "")
            if auth == f"Bearer {state.token}":
                return True
            self._send_json(401, {"error": "Unauthorized: invalid or missing Bearer token"})
            return False

        def _read_json_body(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _serve_file_with_range(self, file_path: Path, head_only: bool = False) -> None:
            if not file_path.is_file():
                self._send_text(404, "File not found\n", head_only=head_only)
                return
            file_size = file_path.stat().st_size
            range_header = self.headers.get("Range")
            start = 0
            end = file_size - 1
            status = 200

            if range_header:
                m = re.match(r"bytes=(\d+)-(\d*)", range_header)
                if m:
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else file_size - 1
                    if start >= file_size:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        return
                    end = min(end, file_size - 1)
                    status = 206

            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Content-Length", str(length))
            self.send_header("Connection", "close")
            self.end_headers()

            if head_only:
                return

            bufsize = 262144
            remaining = length
            with file_path.open("rb") as fh:
                fh.seek(start)
                while remaining > 0:
                    chunk = fh.read(min(bufsize, remaining))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        break
                    remaining -= len(chunk)

        def do_HEAD(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            host_hdr = self.headers.get("Host", "")
            base = state.base_url(host_hdr)

            if path == "/pkgi.txt":
                manifest = generate_lan_pkgi_manifest(state.library_dir, base, url_prefix="files")
                self._send_text(200, manifest.read_text(encoding="utf-8"), head_only=True)
                return

            if path.startswith("/files/"):
                rel = unquote(path[len("/files/"):]).lstrip("/")
                target = (state.library_dir / rel).resolve()
                lib_root = state.library_dir.resolve()
                if lib_root not in target.parents and target != lib_root:
                    self._send_text(403, "Forbidden\n", head_only=True)
                    return
                self._serve_file_with_range(target, head_only=True)
                return

            self._send_text(404, "Not found\n", head_only=True)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            host_hdr = self.headers.get("Host", "")
            base = state.base_url(host_hdr)

            # Public PS3 PKGi Mirror endpoints (no auth header on PS3)
            if path == "/pkgi.txt":
                manifest = generate_lan_pkgi_manifest(state.library_dir, base, url_prefix="files")
                self._send_text(200, manifest.read_text(encoding="utf-8"))
                return

            if path.startswith("/files/"):
                rel = unquote(path[len("/files/"):]).lstrip("/")
                target = (state.library_dir / rel).resolve()
                lib_root = state.library_dir.resolve()
                if lib_root not in target.parents and target != lib_root:
                    self._send_text(403, "Forbidden\n")
                    return
                self._serve_file_with_range(target)
                return

            # Authenticated API endpoints
            if not self._check_auth():
                return

            if path == "/api/health":
                bundles = load_index(state.library_dir)
                _, _, speed, active = state.downloader.aggregate_stats()
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "version": __version__,
                        "hostname": socket.gethostname(),
                        "engine": state.downloader.active_engine_label,
                        "library_dir": str(state.library_dir),
                        "db_dir": str(state.db_dir),
                        "bundle_count": len(bundles),
                        "active_downloads": active,
                        "speed_bps": speed,
                        "mirror_url": f"{base}/pkgi.txt",
                    },
                )
                return

            if path == "/api/catalog":
                items = [it.to_dict() for it in state.get_catalog()]
                self._send_json(200, {"count": len(items), "items": items})
                return

            if path == "/api/queue":
                tasks = [_serialize_task(t) for t in state.downloader.get_tasks()]
                dl, tot, speed, active = state.downloader.aggregate_stats()
                self._send_json(
                    200,
                    {
                        "tasks": tasks,
                        "stats": {
                            "active": active,
                            "downloaded_bytes": dl,
                            "total_bytes": tot,
                            "speed_bps": speed,
                        },
                    },
                )
                return

            if path == "/api/library":
                bundles = load_index(state.library_dir)
                self._send_json(
                    200,
                    {
                        "mirror_url": f"{base}/pkgi.txt",
                        "bundle_count": len(bundles),
                        "bundles": [b.to_index_entry() for b in bundles],
                    },
                )
                return

            if path == "/api/ps3/push/status":
                self._send_json(200, state.get_ps3_ftp_status())
                return

            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            parsed = urlparse(self.path)
            path = parsed.path
            host_hdr = self.headers.get("Host", "")
            base = state.base_url(host_hdr)

            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
                return

            if path == "/api/catalog/refresh":
                count, logs = state.refresh_catalog()
                self._send_json(200, {"count": count, "logs": logs})
                return

            if path == "/api/queue":
                raw_items = body.get("items") or ([body["item"]] if "item" in body else [])
                if not raw_items:
                    self._send_json(400, {"error": "Provide 'items' list of CatalogItem objects"})
                    return
                task_ids = []
                for raw in raw_items:
                    item = CatalogItem.from_dict(raw)
                    t = state.downloader.enqueue(item)
                    task_ids.append(t.task_id)
                self._send_json(200, {"queued": len(task_ids), "task_ids": task_ids})
                return

            if path == "/api/queue/clear":
                state.downloader.clear_finished()
                self._send_json(200, {"ok": True})
                return

            m = re.match(r"^/api/queue/([^/]+)/(pause|resume|cancel)$", path)
            if m:
                tid, action = m.group(1), m.group(2)
                if action == "pause":
                    state.downloader.pause(tid)
                elif action == "resume":
                    state.downloader.resume(tid)
                elif action == "cancel":
                    state.downloader.cancel(tid)
                self._send_json(200, {"ok": True, "task_id": tid, "action": action})
                return

            if path == "/api/library/rebuild":
                bundles = rebuild_index(state.library_dir)
                generate_lan_pkgi_manifest(state.library_dir, base, url_prefix="files")
                self._send_json(
                    200,
                    {
                        "mirror_url": f"{base}/pkgi.txt",
                        "bundle_count": len(bundles),
                        "bundles": [b.to_index_entry() for b in bundles],
                    },
                )
                return

            if path == "/api/library/delete":
                import shutil as _shutil

                folders = list(body.get("folders", []))
                lib_root = state.library_dir.resolve()
                deleted: list[str] = []
                for folder in folders:
                    clean = str(folder).strip("/\\")
                    if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
                        continue
                    target = (state.library_dir / clean).resolve()
                    if target.parent == lib_root and target.is_dir():
                        _shutil.rmtree(target, ignore_errors=False)
                        deleted.append(clean)
                bundles = rebuild_index(state.library_dir)
                generate_lan_pkgi_manifest(state.library_dir, base, url_prefix="files")
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "deleted": deleted,
                        "mirror_url": f"{base}/pkgi.txt",
                        "bundle_count": len(bundles),
                        "bundles": [b.to_index_entry() for b in bundles],
                    },
                )
                return

            if path == "/api/ps3/push":
                ok, msg = state.start_ps3_ftp_push(
                    host=str(body.get("host", "")).strip(),
                    port=int(body.get("port", 21) or 21),
                    user=str(body.get("user", "anonymous")).strip() or "anonymous",
                    password=str(body.get("password", "")),
                    folders=list(body.get("folders", [])),
                    packages_dir=str(body.get("packages_dir", "/dev_hdd0/packages") or "/dev_hdd0/packages"),
                    exdata_dir=str(body.get("exdata_dir", "/dev_hdd0/exdata") or "/dev_hdd0/exdata"),
                    webman_notify=bool(body.get("webman_notify", True)),
                )
                self._send_json(200 if ok else 400, {"ok": ok, "message": msg})
                return

            if path == "/api/ps3/push/cancel":
                state.cancel_ps3_ftp_push()
                self._send_json(200, {"ok": True})
                return

            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

        def do_DELETE(self) -> None:
            if not self._check_auth():
                return
            parsed = urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/library/"):
                folder = unquote(path[len("/api/library/"):]).strip("/")
                if not folder or "/" in folder or "\\" in folder or folder in (".", ".."):
                    self._send_json(400, {"error": "Invalid bundle folder name"})
                    return
                target = (state.library_dir / folder).resolve()
                if target.parent != state.library_dir.resolve() or not target.is_dir():
                    self._send_json(404, {"error": "Bundle not found"})
                    return
                shutil.rmtree(target)
                bundles = rebuild_index(state.library_dir)
                self._send_json(200, {"deleted": folder, "bundle_count": len(bundles)})
                return
            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

    return _Handler


class PkgiRemoteServer:
    """Lifecycle wrapper for running `pkgi-pc-server` in-process (tests) or as a CLI daemon."""

    def __init__(self, state: RemoteBackendState, host: str = "0.0.0.0") -> None:
        self.state = state
        self.host = host
        self._httpd: Optional[_ThreadedServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self.state.port

    def start(self, background: bool = False) -> None:
        handler_cls = _make_handler(self.state)
        self._httpd = _ThreadedServer((self.host, self.state.port), handler_cls)
        self.state.port = int(self._httpd.server_address[1])
        if background:
            self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="pkgi-pc-server")
            self._thread.start()
        else:
            try:
                self._httpd.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                self.stop()

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        self.state.shutdown()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pkgi-pc-server",
        description="Headless CLI remote backend & LAN PKGi Mirror for PKGi-PC.",
    )
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8089, help="HTTP port for API & LAN PKGi Mirror (default: 8089)")
    parser.add_argument(
        "--library-dir",
        default=os.environ.get("PKGI_LIBRARY_DIR", str(Path.home() / "PKGi-PC" / "library")),
        help="Directory where game bundles, metadata.json, index.json, and pkgi.txt live",
    )
    parser.add_argument(
        "--db-dir",
        default=os.environ.get("PKGI_DB_DIR", str(Path.home() / ".config" / "pkgi-pc-server" / "db")),
        help="Directory for PKGi catalog .txt/.tsv and config.txt",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("PKGI_SERVER_TOKEN", ""),
        help="Optional Bearer token protecting /api/* endpoints (PS3 /pkgi.txt & /files/* stay open on LAN)",
    )
    parser.add_argument("--public-host", default=os.environ.get("PKGI_PUBLIC_HOST", ""), help="Optional LAN IP override for pkgi.txt URLs")
    parser.add_argument("--engine", default="aria2", choices=["aria2", "builtin"], help="Download engine (default: aria2)")
    parser.add_argument("--connections", type=int, default=16, help="aria2c connections per file (default: 16)")
    parser.add_argument("--max-concurrent", type=int, default=3, help="Max concurrent downloads (default: 3)")
    args = parser.parse_args(argv)

    state = RemoteBackendState(
        library_dir=Path(args.library_dir),
        db_dir=Path(args.db_dir),
        port=args.port,
        token=args.token,
        public_host=args.public_host,
        download_engine=args.engine,
        connections_per_file=args.connections,
        max_concurrent=args.max_concurrent,
    )
    server = PkgiRemoteServer(state, host=args.host)
    base = state.base_url()
    print(f"pkgi-pc-server v{__version__} listening on {args.host}:{args.port}", flush=True)
    print(f"  Library dir : {state.library_dir}", flush=True)
    print(f"  DB dir      : {state.db_dir}", flush=True)
    print(f"  Engine      : {state.downloader.active_engine_label}", flush=True)
    print(f"  PS3 Mirror  : {base}/pkgi.txt", flush=True)
    print(f"  API Auth    : {'Bearer token enabled' if state.token else 'Open (LAN)'}", flush=True)
    server.start(background=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
