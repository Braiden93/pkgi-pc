"""Embedded aria2c JSON-RPC engine and Free Download Manager (FDM) handoff helpers."""

from __future__ import annotations

import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

import requests


def find_aria2c() -> Optional[str]:
    return shutil.which("aria2c")


def find_fdm(custom_path: str = "") -> Optional[str]:
    if custom_path and Path(custom_path).exists():
        return custom_path
    found = shutil.which("fdm")
    if found:
        return found
    for candidate in (
        "/usr/bin/fdm",
        "/opt/freedownloadmanager/fdm",
        r"C:\Program Files\Softdeluxe\Free Download Manager\fdm.exe",
        "/Applications/Free Download Manager.app/Contents/MacOS/fdm",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def send_to_fdm(url: str, fdm_path: str = "") -> tuple[bool, str]:
    """Hand a download URL off to Free Download Manager (FDM)."""
    exe = find_fdm(fdm_path)
    if not exe:
        return False, "Free Download Manager (fdm) not found in PATH."
    try:
        subprocess.Popen(
            [exe, url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, f"Sent to FDM: {url}"
    except Exception as exc:
        return False, f"Failed to launch FDM: {exc}"


class Aria2RpcEngine:
    """Manages an embedded private aria2c JSON-RPC daemon for segmented multi-connection downloads."""

    def __init__(self, max_concurrent: int = 4, connections_per_file: int = 16) -> None:
        self.max_concurrent = max(1, max_concurrent)
        self.connections_per_file = max(1, min(16, connections_per_file))
        self._proc: Optional[subprocess.Popen] = None
        self._port: int = 0
        self._secret: str = secrets.token_hex(16)
        self._lock = threading.Lock()
        self._session = requests.Session()
        self._req_id = 0

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def ensure_started(self) -> bool:
        with self._lock:
            if self.is_running:
                return True
            exe = find_aria2c()
            if not exe:
                return False

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                self._port = s.getsockname()[1]

            cmd = [
                exe,
                "--enable-rpc=true",
                "--rpc-listen-all=false",
                f"--rpc-listen-port={self._port}",
                f"--rpc-secret={self._secret}",
                f"--max-concurrent-downloads={self.max_concurrent}",
                f"--max-connection-per-server={self.connections_per_file}",
                f"--split={self.connections_per_file}",
                "--min-split-size=1M",
                "--continue=true",
                "--allow-overwrite=true",
                "--auto-file-renaming=false",
                "--check-certificate=false",
                "--file-allocation=none",
                "--console-log-level=error",
                "--summary-interval=0",
                "--user-agent=PKGi-PC/0.1",
            ]
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        # Wait up to 4s for RPC readiness
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if not self.is_running:
                return False
            try:
                self._call("aria2.getVersion")
                return True
            except Exception:
                time.sleep(0.08)
        return False

    def _call(self, method: str, params: Optional[list[Any]] = None) -> Any:
        self._req_id += 1
        rpc_params = [f"token:{self._secret}"] + (params or [])
        payload = {
            "jsonrpc": "2.0",
            "id": str(self._req_id),
            "method": method,
            "params": rpc_params,
        }
        resp = self._session.post(f"http://127.0.0.1:{self._port}/jsonrpc", json=payload, timeout=5)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(data["error"].get("message", str(data["error"])))
        return data.get("result")

    def update_options(self, max_concurrent: int, connections_per_file: int) -> None:
        self.max_concurrent = max(1, max_concurrent)
        self.connections_per_file = max(1, min(16, connections_per_file))
        if self.is_running:
            try:
                self._call(
                    "aria2.changeGlobalOption",
                    [{"max-concurrent-downloads": str(self.max_concurrent)}],
                )
            except Exception:
                pass

    def add_uri(self, url: str, out_dir: Path, filename: str, connections: Optional[int] = None) -> str:
        conn = max(1, min(16, connections or self.connections_per_file))
        out_dir.mkdir(parents=True, exist_ok=True)
        opts = {
            "dir": str(out_dir),
            "out": filename,
            "max-connection-per-server": str(conn),
            "split": str(conn),
            "continue": "true",
            "allow-overwrite": "true",
            "auto-file-renaming": "false",
        }
        return str(self._call("aria2.addUri", [[url], opts]))

    def tell_status(self, gid: str) -> dict[str, Any]:
        keys = ["status", "totalLength", "completedLength", "downloadSpeed", "errorMessage", "errorCode"]
        return self._call("aria2.tellStatus", [gid, keys])

    def pause(self, gid: str) -> None:
        try:
            self._call("aria2.forcePause", [gid])
        except Exception:
            pass

    def unpause(self, gid: str) -> None:
        try:
            self._call("aria2.unpause", [gid])
        except Exception:
            pass

    def remove(self, gid: str) -> None:
        try:
            self._call("aria2.forceRemove", [gid])
        except Exception:
            pass

    def shutdown(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                self._call("aria2.forceShutdown")
                proc.wait(timeout=2)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
