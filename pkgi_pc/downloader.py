"""Full-speed concurrent download manager powered by embedded aria2c (segmented), FDM handoff, or built-in Python fallback."""

from __future__ import annotations

import hashlib
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

import requests
import urllib3

from .archive import (
    rebuild_index,
    resolve_bundle_dir,
    resolve_bundle_file_dest,
    update_bundle_metadata,
)
from .aria2_engine import Aria2RpcEngine, find_aria2c, find_fdm, send_to_fdm
from .models import (
    CatalogItem,
    ContentType,
    DownloadStatus,
    DownloadTask,
    HashAlgorithm,
)
from .pkgi_catalog import write_rap_file

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


def compute_file_hash(file_path: Path, algorithm: HashAlgorithm) -> str:
    """Compute SHA-256, SHA-1, or Sony PS3/Vita PKG SHA-1 (excluding trailing 32-byte footer)."""
    if algorithm == HashAlgorithm.NONE:
        return ""
    if algorithm == HashAlgorithm.SHA256:
        h = hashlib.sha256()
        with file_path.open("rb") as f:
            for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest().lower()

    h = hashlib.sha1()
    if algorithm == HashAlgorithm.PS3_PKG_SHA1:
        file_size = file_path.stat().st_size
        remaining = max(0, file_size - 32)
        with file_path.open("rb") as f:
            while remaining > 0:
                chunk = f.read(min(4 * 1024 * 1024, remaining))
                if not chunk:
                    break
                h.update(chunk)
                remaining -= len(chunk)
        return h.hexdigest().lower()

    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def resolve_staging_dest(item: CatalogItem, staging_dir: Path) -> Path:
    """Determine the structured per-game bundle destination path for a CatalogItem."""
    _, dest_path = resolve_bundle_file_dest(item, staging_dir)
    return dest_path


class DownloadManager:
    """Manages queued downloads using embedded aria2c RPC (multi-connection), FDM handoff, or Python fallback."""

    def __init__(
        self,
        staging_dir: Path,
        engine: str = "aria2",
        connections_per_file: int = 16,
        fdm_path: str = "",
        max_workers: int = 4,
        chunk_size_kb: int = 256,
        verify_hashes: bool = True,
        auto_generate_rap: bool = True,
        combine_ps4_pieces: bool = True,
        on_update: Optional[Callable[[DownloadTask], None]] = None,
    ) -> None:
        self.staging_dir = Path(staging_dir)
        self.engine = engine  # "aria2", "fdm", "builtin"
        self.connections_per_file = max(1, min(16, connections_per_file))
        self.fdm_path = fdm_path
        self.max_workers = max(1, max_workers)
        self.chunk_size = max(16, chunk_size_kb) * 1024
        self.verify_hashes = verify_hashes
        self.auto_generate_rap = auto_generate_rap
        self.combine_ps4_pieces = combine_ps4_pieces
        self.on_update = on_update

        self._lock = threading.Lock()
        self._tasks: dict[str, DownloadTask] = {}
        self._task_order: list[str] = []
        self._pause_flags: dict[str, threading.Event] = {}
        self._cancel_flags: dict[str, threading.Event] = {}
        self._aria2_gids: dict[str, str] = {}
        self._executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="pkgi-dl")
        self._aria2 = Aria2RpcEngine(max_concurrent=self.max_workers, connections_per_file=self.connections_per_file)
        self._shutdown = False

    @property
    def active_engine_label(self) -> str:
        if self.engine == "fdm":
            return "FDM (External)" if find_fdm(self.fdm_path) else "Built-in (FDM not found)"
        if self.engine == "aria2" and find_aria2c():
            return f"aria2c ({self.connections_per_file}x segmented)"
        return "Built-in Python"

    def configure(
        self,
        staging_dir: Optional[Path] = None,
        engine: Optional[str] = None,
        connections_per_file: Optional[int] = None,
        fdm_path: Optional[str] = None,
        max_workers: Optional[int] = None,
        chunk_size_kb: Optional[int] = None,
        verify_hashes: Optional[bool] = None,
        auto_generate_rap: Optional[bool] = None,
        combine_ps4_pieces: Optional[bool] = None,
    ) -> None:
        if staging_dir is not None:
            self.staging_dir = Path(staging_dir)
        if engine is not None:
            self.engine = engine
        if connections_per_file is not None:
            self.connections_per_file = max(1, min(16, connections_per_file))
        if fdm_path is not None:
            self.fdm_path = fdm_path
        if chunk_size_kb is not None:
            self.chunk_size = max(16, chunk_size_kb) * 1024
        if verify_hashes is not None:
            self.verify_hashes = verify_hashes
        if auto_generate_rap is not None:
            self.auto_generate_rap = auto_generate_rap
        if combine_ps4_pieces is not None:
            self.combine_ps4_pieces = combine_ps4_pieces
        if max_workers is not None and max_workers != self.max_workers:
            self.max_workers = max(1, max_workers)
            old_pool = self._executor
            self._executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="pkgi-dl")
            old_pool.shutdown(wait=False)
        self._aria2.update_options(self.max_workers, self.connections_per_file)

    def send_item_to_fdm(self, item: CatalogItem) -> tuple[bool, str]:
        """Directly hand an item's URL(s) off to FDM and stage its .rap + metadata in its game bundle."""
        bundle_dir, dest_file = resolve_bundle_file_dest(item, self.staging_dir)
        rap_path = None
        if self.auto_generate_rap and item.has_rap:
            rap_path = write_rap_file(item.content_id, item.rap, bundle_dir / "exdata")
        update_bundle_metadata(bundle_dir, item, dest_file, rap_path)
        rebuild_index(self.staging_dir)
        urls = [p.url for p in item.split_pieces] if item.split_pieces else [item.url]
        last_msg = ""
        for u in urls:
            ok, msg = send_to_fdm(u, self.fdm_path)
            if not ok:
                return False, msg
            last_msg = msg
        return True, f"Sent {len(urls)} URL(s) to FDM" + (" (+ RAP & metadata staged)" if item.has_rap else " (+ metadata staged)") + f" — {last_msg}"

    def enqueue(self, item: CatalogItem) -> DownloadTask:
        """Add a CatalogItem to the download queue and dispatch to the active engine."""
        dest = resolve_staging_dest(item, self.staging_dir)
        task_id = uuid.uuid4().hex[:10]
        task = DownloadTask(
            task_id=task_id,
            item=item,
            dest_path=dest,
            total_bytes=item.size,
            combine_pieces=self.combine_ps4_pieces,
        )
        pause_ev = threading.Event()
        cancel_ev = threading.Event()
        with self._lock:
            self._tasks[task_id] = task
            self._task_order.append(task_id)
            self._pause_flags[task_id] = pause_ev
            self._cancel_flags[task_id] = cancel_ev
        self._notify(task)
        self._executor.submit(self._run_task, task_id)
        return task

    def get_tasks(self) -> list[DownloadTask]:
        with self._lock:
            return [self._tasks[tid] for tid in self._task_order if tid in self._tasks]

    def get_task(self, task_id: str) -> Optional[DownloadTask]:
        with self._lock:
            return self._tasks.get(task_id)

    def pause(self, task_id: str) -> None:
        with self._lock:
            ev = self._pause_flags.get(task_id)
            task = self._tasks.get(task_id)
            gid = self._aria2_gids.get(task_id)
        if ev and task and task.status in (DownloadStatus.DOWNLOADING, DownloadStatus.QUEUED):
            ev.set()
            if gid and self._aria2.is_running:
                self._aria2.pause(gid)
            task.status = DownloadStatus.PAUSED
            task.speed_bps = 0.0
            self._notify(task)

    def resume(self, task_id: str) -> None:
        with self._lock:
            pause_ev = self._pause_flags.get(task_id)
            cancel_ev = self._cancel_flags.get(task_id)
            task = self._tasks.get(task_id)
            gid = self._aria2_gids.get(task_id)
        if not task or not pause_ev or not cancel_ev:
            return
        if task.status in (DownloadStatus.PAUSED, DownloadStatus.FAILED, DownloadStatus.CANCELLED):
            pause_ev.clear()
            cancel_ev.clear()
            task.error_message = ""
            if gid and self._aria2.is_running and task.status == DownloadStatus.PAUSED:
                task.status = DownloadStatus.DOWNLOADING
                self._aria2.unpause(gid)
                self._notify(task)
                return
            task.status = DownloadStatus.QUEUED
            self._notify(task)
            self._executor.submit(self._run_task, task_id)

    def cancel(self, task_id: str) -> None:
        with self._lock:
            ev = self._cancel_flags.get(task_id)
            task = self._tasks.get(task_id)
            gid = self._aria2_gids.get(task_id)
        if ev and task:
            ev.set()
            if gid and self._aria2.is_running:
                self._aria2.remove(gid)
            if task.status in (DownloadStatus.QUEUED, DownloadStatus.PAUSED):
                task.status = DownloadStatus.CANCELLED
                task.speed_bps = 0.0
                self._notify(task)

    def clear_finished(self) -> None:
        with self._lock:
            keep = []
            for tid in self._task_order:
                t = self._tasks.get(tid)
                if t and t.status not in (DownloadStatus.COMPLETED, DownloadStatus.CANCELLED):
                    keep.append(tid)
                else:
                    self._tasks.pop(tid, None)
                    self._pause_flags.pop(tid, None)
                    self._cancel_flags.pop(tid, None)
                    self._aria2_gids.pop(tid, None)
            self._task_order = keep

    def aggregate_stats(self) -> tuple[int, int, float, int]:
        """Return (downloaded_bytes, total_bytes, total_speed_bps, active_count)."""
        with self._lock:
            tasks = list(self._tasks.values())
        dl = 0
        tot = 0
        speed = 0.0
        active = 0
        for t in tasks:
            if t.status in (DownloadStatus.CANCELLED,):
                continue
            dl += t.downloaded_bytes
            tot += max(t.total_bytes, t.downloaded_bytes)
            if t.status == DownloadStatus.DOWNLOADING:
                speed += t.speed_bps
                active += 1
        return dl, tot, speed, active

    def shutdown(self) -> None:
        self._shutdown = True
        with self._lock:
            for ev in self._cancel_flags.values():
                ev.set()
        self._aria2.shutdown()
        self._executor.shutdown(wait=False)

    def _notify(self, task: DownloadTask) -> None:
        if self.on_update:
            try:
                self.on_update(task)
            except Exception:
                pass

    def _use_aria2(self) -> bool:
        return self.engine == "aria2" and self._aria2.ensure_started()

    def _run_task(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            pause_ev = self._pause_flags.get(task_id)
            cancel_ev = self._cancel_flags.get(task_id)
        if not task or not pause_ev or not cancel_ev:
            return
        if cancel_ev.is_set() or self._shutdown:
            task.status = DownloadStatus.CANCELLED
            self._notify(task)
            return
        if pause_ev.is_set():
            task.status = DownloadStatus.PAUSED
            self._notify(task)
            return

        # External FDM handoff mode
        if self.engine == "fdm" and find_fdm(self.fdm_path):
            ok, msg = self.send_item_to_fdm(task.item)
            if ok:
                if self.auto_generate_rap and task.item.has_rap:
                    task.rap_path = self.staging_dir / "exdata" / f"{task.item.content_id}.rap"
                task.status = DownloadStatus.COMPLETED
                task.error_message = "Handed off to FDM"
            else:
                task.status = DownloadStatus.FAILED
                task.error_message = msg
            self._notify(task)
            return

        task.dest_path.parent.mkdir(parents=True, exist_ok=True)
        task.status = DownloadStatus.DOWNLOADING
        self._notify(task)

        use_aria2 = self._use_aria2()

        try:
            if task.item.split_pieces:
                self._download_split_pieces(task, pause_ev, cancel_ev, use_aria2=use_aria2)
            elif use_aria2:
                self._download_single_aria2(task, task.item.url, task.dest_path, pause_ev, cancel_ev)
            else:
                self._download_single_builtin(task, task.item.url, task.dest_path, pause_ev, cancel_ev)

            if cancel_ev.is_set() or self._shutdown:
                task.status = DownloadStatus.CANCELLED
                task.speed_bps = 0.0
                self._notify(task)
                return
            if pause_ev.is_set():
                task.status = DownloadStatus.PAUSED
                task.speed_bps = 0.0
                self._notify(task)
                return

            # Generate RAP file inside the game's own bundle exdata/ folder
            bundle_dir = resolve_bundle_dir(task.item, self.staging_dir)
            if self.auto_generate_rap and task.item.has_rap:
                exdata_dir = bundle_dir / "exdata"
                rap_path = write_rap_file(task.item.content_id, task.item.rap, exdata_dir)
                task.rap_path = rap_path

            # Verify hash for single-file downloads
            if self.verify_hashes and not task.item.split_pieces and task.item.checksum and task.item.hash_algorithm != HashAlgorithm.NONE:
                task.status = DownloadStatus.VERIFYING
                task.speed_bps = 0.0
                self._notify(task)
                actual = compute_file_hash(task.dest_path, task.item.hash_algorithm)
                expected = task.item.checksum.strip().lower()
                task.hash_verified = (actual == expected)
                if not task.hash_verified:
                    task.status = DownloadStatus.FAILED
                    task.error_message = f"Hash mismatch (expected {expected[:12]}..., got {actual[:12]}...)"
                    self._notify(task)
                    return

            # Write per-game metadata.json and refresh staging index.json
            update_bundle_metadata(bundle_dir, task.item, task.dest_path, task.rap_path)
            rebuild_index(self.staging_dir)

            task.item.staged_path = str(task.dest_path)
            task.status = DownloadStatus.COMPLETED
            task.speed_bps = 0.0
            if task.total_bytes > 0:
                task.downloaded_bytes = task.total_bytes
            self._notify(task)

        except Exception as exc:
            task.status = DownloadStatus.FAILED
            task.speed_bps = 0.0
            task.error_message = str(exc)
            self._notify(task)
        finally:
            with self._lock:
                self._aria2_gids.pop(task.task_id, None)

    def _download_single_aria2(
        self,
        task: DownloadTask,
        url: str,
        dest_path: Path,
        pause_ev: threading.Event,
        cancel_ev: threading.Event,
        base_offset_bytes: int = 0,
    ) -> None:
        gid = self._aria2.add_uri(url, dest_path.parent, dest_path.name, connections=self.connections_per_file)
        with self._lock:
            self._aria2_gids[task.task_id] = gid

        while True:
            if cancel_ev.is_set() or self._shutdown:
                self._aria2.remove(gid)
                return

            st = self._aria2.tell_status(gid)
            a_status = st.get("status", "")
            comp = int(st.get("completedLength", "0") or 0)
            tot = int(st.get("totalLength", "0") or 0)
            spd = float(st.get("downloadSpeed", "0") or 0.0)

            task.downloaded_bytes = base_offset_bytes + comp
            if tot > 0 and base_offset_bytes == 0:
                task.total_bytes = tot
            task.speed_bps = spd

            if a_status == "complete":
                self._notify(task)
                return
            if a_status == "error":
                raise RuntimeError(st.get("errorMessage") or f"aria2 error code {st.get('errorCode')}")
            if a_status == "removed":
                cancel_ev.set()
                return
            if a_status == "paused":
                task.status = DownloadStatus.PAUSED
                task.speed_bps = 0.0
                self._notify(task)
                while pause_ev.is_set() and not cancel_ev.is_set() and not self._shutdown:
                    time.sleep(0.2)
                if cancel_ev.is_set() or self._shutdown:
                    self._aria2.remove(gid)
                    return
                task.status = DownloadStatus.DOWNLOADING
            else:
                self._notify(task)

            time.sleep(0.25)

    def _download_single_builtin(
        self,
        task: DownloadTask,
        url: str,
        dest_path: Path,
        pause_ev: threading.Event,
        cancel_ev: threading.Event,
        base_offset_bytes: int = 0,
    ) -> None:
        part_path = dest_path.with_suffix(dest_path.suffix + ".part")
        existing = part_path.stat().st_size if part_path.exists() else 0

        headers = {"User-Agent": "PKGi-PC/0.1"}
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"

        with requests.get(url, headers=headers, stream=True, verify=False, timeout=(15, 60)) as resp:
            if resp.status_code == 416:
                part_path.replace(dest_path)
                return
            resp.raise_for_status()

            if resp.status_code == 206:
                mode = "ab"
                content_len = int(resp.headers.get("Content-Length", "0") or 0)
                if task.total_bytes <= 0 and content_len > 0:
                    task.total_bytes = base_offset_bytes + existing + content_len
            else:
                mode = "wb"
                existing = 0
                content_len = int(resp.headers.get("Content-Length", "0") or 0)
                if task.total_bytes <= 0 and content_len > 0:
                    task.total_bytes = base_offset_bytes + content_len

            downloaded_local = existing
            task.downloaded_bytes = base_offset_bytes + downloaded_local
            last_t = time.monotonic()
            last_bytes = downloaded_local

            with part_path.open(mode) as fh:
                for chunk in resp.iter_content(chunk_size=self.chunk_size):
                    if cancel_ev.is_set() or pause_ev.is_set() or self._shutdown:
                        return
                    if not chunk:
                        continue
                    fh.write(chunk)
                    downloaded_local += len(chunk)
                    task.downloaded_bytes = base_offset_bytes + downloaded_local

                    now = time.monotonic()
                    dt = now - last_t
                    if dt >= 0.25:
                        task.speed_bps = (downloaded_local - last_bytes) / dt
                        last_t = now
                        last_bytes = downloaded_local
                        self._notify(task)

        part_path.replace(dest_path)

    def _download_split_pieces(
        self,
        task: DownloadTask,
        pause_ev: threading.Event,
        cancel_ev: threading.Event,
        use_aria2: bool = False,
    ) -> None:
        pieces = task.item.split_pieces
        task.total_bytes = sum(p.size for p in pieces) or task.total_bytes
        piece_paths: list[Path] = []
        completed_prior = 0

        for idx, piece in enumerate(pieces):
            if cancel_ev.is_set() or pause_ev.is_set() or self._shutdown:
                return
            p_dest = task.dest_path.with_name(f"{task.dest_path.stem}_{idx}{task.dest_path.suffix}")
            piece_paths.append(p_dest)
            if p_dest.exists() and piece.size > 0 and p_dest.stat().st_size == piece.size:
                completed_prior += piece.size
                task.downloaded_bytes = completed_prior
                self._notify(task)
                continue

            if use_aria2:
                self._download_single_aria2(task, piece.url, p_dest, pause_ev, cancel_ev, base_offset_bytes=completed_prior)
            else:
                self._download_single_builtin(task, piece.url, p_dest, pause_ev, cancel_ev, base_offset_bytes=completed_prior)

            if cancel_ev.is_set() or pause_ev.is_set() or self._shutdown:
                return

            if self.verify_hashes and piece.sha1:
                task.status = DownloadStatus.VERIFYING
                self._notify(task)
                actual = compute_file_hash(p_dest, HashAlgorithm.SHA1)
                if actual != piece.sha1.lower():
                    raise ValueError(f"Piece {idx} SHA-1 mismatch (expected {piece.sha1[:12]}, got {actual[:12]})")
                task.status = DownloadStatus.DOWNLOADING

            completed_prior += p_dest.stat().st_size
            task.downloaded_bytes = completed_prior
            self._notify(task)

        if task.combine_pieces and len(piece_paths) >= 1:
            task.status = DownloadStatus.MERGING
            task.speed_bps = 0.0
            self._notify(task)
            tmp_merged = task.dest_path.with_suffix(task.dest_path.suffix + ".merging")
            with tmp_merged.open("wb") as out_f:
                for p_path in piece_paths:
                    with p_path.open("rb") as in_f:
                        shutil.copyfileobj(in_f, out_f, length=4 * 1024 * 1024)
            tmp_merged.replace(task.dest_path)
            for p_path in piece_paths:
                try:
                    p_path.unlink()
                except OSError:
                    pass
            task.hash_verified = True
