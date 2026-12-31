"""HTTP client for controlling a remote `pkgi-pc-server` backend from the PKGi-PC GUI."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import requests

from .archive import BundleRecord
from .models import CatalogItem


class RemoteBackendClient:
    """Thin REST client for `pkgi-pc-server`."""

    def __init__(self, base_url: str, token: str = "", timeout: int = 12) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.token = (token or "").strip()
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return self.base_url.startswith(("http://", "https://"))

    def _headers(self) -> dict[str, str]:
        hdrs = {"Accept": "application/json"}
        if self.token:
            hdrs["Authorization"] = f"Bearer {self.token}"
        return hdrs

    def _get(self, path: str, timeout: Optional[int] = None) -> dict:
        resp = requests.get(f"{self.base_url}{path}", headers=self._headers(), timeout=timeout or self.timeout)
        resp.raise_for_status()
        return resp.json()

    def _post(self, path: str, payload: Optional[dict] = None, timeout: Optional[int] = None) -> dict:
        resp = requests.post(
            f"{self.base_url}{path}",
            headers=self._headers(),
            json=payload or {},
            timeout=timeout or self.timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def health(self) -> dict:
        return self._get("/api/health", timeout=6)

    def test_connection(self) -> tuple[bool, str]:
        if not self.is_configured:
            return False, "Enter a Remote Server URL (e.g. http://192.168.1.2:8089)."
        try:
            info = self.health()
            return (
                True,
                f"Connected to {info.get('hostname', 'server')} ({info.get('engine', 'aria2')}) — "
                f"{info.get('bundle_count', 0)} game(s), Mirror: {info.get('mirror_url', '')}",
            )
        except Exception as exc:
            return False, f"Remote server connection failed: {exc}"

    def get_catalog(self) -> list[CatalogItem]:
        data = self._get("/api/catalog", timeout=20)
        return [CatalogItem.from_dict(raw) for raw in data.get("items", [])]

    def refresh_catalog(self) -> tuple[int, list[str]]:
        data = self._post("/api/catalog/refresh", timeout=60)
        return int(data.get("count", 0)), list(data.get("logs", []))

    def enqueue(self, items: list[CatalogItem]) -> list[str]:
        data = self._post("/api/queue", {"items": [it.to_dict() for it in items]})
        return list(data.get("task_ids", []))

    def get_queue(self) -> tuple[list[dict], dict]:
        data = self._get("/api/queue", timeout=6)
        return list(data.get("tasks", [])), dict(data.get("stats", {}))

    def pause_task(self, task_id: str) -> None:
        self._post(f"/api/queue/{task_id}/pause")

    def resume_task(self, task_id: str) -> None:
        self._post(f"/api/queue/{task_id}/resume")

    def cancel_task(self, task_id: str) -> None:
        self._post(f"/api/queue/{task_id}/cancel")

    def clear_finished(self) -> None:
        self._post("/api/queue/clear")

    def _parse_bundles(self, raw_bundles: list[dict]) -> list[BundleRecord]:
        out: list[BundleRecord] = []
        for entry in raw_bundles:
            fname = entry.get("folder_name", "")
            out.append(
                BundleRecord(
                    bundle_dir=Path(fname),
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

    def get_library(self) -> tuple[list[BundleRecord], str]:
        data = self._get("/api/library", timeout=10)
        return self._parse_bundles(data.get("bundles", [])), str(data.get("mirror_url", ""))

    def rebuild_library(self) -> tuple[list[BundleRecord], str]:
        data = self._post("/api/library/rebuild", timeout=30)
        return self._parse_bundles(data.get("bundles", [])), str(data.get("mirror_url", ""))

    def delete_bundles(self, folders: list[str]) -> tuple[list[str], list[BundleRecord], str]:
        data = self._post("/api/library/delete", payload={"folders": folders}, timeout=30)
        return (
            list(data.get("deleted", [])),
            self._parse_bundles(data.get("bundles", [])),
            str(data.get("mirror_url", "")),
        )

    def start_ps3_push(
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
        resp = requests.post(
            f"{self.base_url}/api/ps3/push",
            headers=self._headers(),
            json={
                "host": host,
                "port": port,
                "user": user,
                "password": password,
                "folders": folders,
                "packages_dir": packages_dir,
                "exdata_dir": exdata_dir,
                "webman_notify": webman_notify,
            },
            timeout=12,
        )
        data = resp.json()
        return bool(data.get("ok")), str(data.get("message", ""))

    def get_ps3_push_status(self) -> dict:
        return self._get("/api/ps3/push/status", timeout=6)

    def cancel_ps3_push(self) -> None:
        self._post("/api/ps3/push/cancel", timeout=6)
