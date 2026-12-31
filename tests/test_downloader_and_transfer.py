"""Integration tests for resumable HTTP downloader, PS3-PKG SHA-1, PS4 piece merging, LAN server, and USB export."""

import hashlib
import threading
import time
from pathlib import Path

from pkgi_pc.downloader import DownloadManager, compute_file_hash
from pkgi_pc.models import CatalogItem, ContentType, DownloadStatus, HashAlgorithm, SplitPiece
from pkgi_pc.transfer import LanHttpServer, export_to_usb, scan_staged_files


def _wait_done(dm: DownloadManager, task_id: str, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        t = dm.get_task(task_id)
        if t and t.status in (DownloadStatus.COMPLETED, DownloadStatus.FAILED, DownloadStatus.CANCELLED):
            return t
        time.sleep(0.05)
    raise TimeoutError("Download did not finish in time")


def test_download_verify_ps3_sha1_rap_and_lan_server(tmp_path: Path):
    # Create a fake source server hosting a PS3 PKG (payload + 32-byte footer)
    src_dir = tmp_path / "remote"
    (src_dir / "packages").mkdir(parents=True)
    payload = b"PKG_BODY_DATA_" * 4096
    footer = b"\xAA" * 32
    pkg_bytes = payload + footer
    pkg_file = src_dir / "packages" / "UP0001-NPUB30001_00-TEST.pkg"
    pkg_file.write_bytes(pkg_bytes)

    expected_ps3_sha1 = hashlib.sha1(payload).hexdigest()
    assert compute_file_hash(pkg_file, HashAlgorithm.PS3_PKG_SHA1) == expected_ps3_sha1

    srv = LanHttpServer(src_dir, port=0)
    # Bind ephemeral port manually via start() using an unused port
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free_port = s.getsockname()[1]

    srv = LanHttpServer(src_dir, port=free_port)
    base_url = srv.start()
    try:
        staging = tmp_path / "staging"
        dm = DownloadManager(staging_dir=staging, engine="aria2", connections_per_file=8, max_workers=2, verify_hashes=True, auto_generate_rap=True)
        assert "aria2c" in dm.active_engine_label
        item = CatalogItem(
            content_id="UP0001-NPUB30001_00-TEST",
            name="Test PS3 PKG",
            url=f"http://127.0.0.1:{free_port}/packages/UP0001-NPUB30001_00-TEST.pkg",
            content_type=ContentType.GAME,
            rap="00112233445566778899AABBCCDDEEFF",
            size=len(pkg_bytes),
            checksum=expected_ps3_sha1,
            hash_algorithm=HashAlgorithm.PS3_PKG_SHA1,
        )
        task = dm.enqueue(item)
        done = _wait_done(dm, task.task_id)
        dm.shutdown()

        assert done.status == DownloadStatus.COMPLETED, done.error_message
        assert done.hash_verified is True
        assert done.dest_path.exists()
        assert done.rap_path is not None and done.rap_path.exists()
        assert len(done.rap_path.read_bytes()) == 16

        # Scan staged files & test USB export
        staged = scan_staged_files(staging)
        kinds = {s.kind for s in staged}
        assert kinds == {"PKG", "RAP"}

        usb_dir = tmp_path / "usb"
        copied, msgs = export_to_usb(staged, usb_dir)
        assert copied == 2
        assert (usb_dir / "packages" / "UP0001-NPUB30001_00-TEST.pkg").exists()
        assert (usb_dir / "exdata" / "UP0001-NPUB30001_00-TEST.rap").exists()
    finally:
        srv.stop()


def test_ps4_split_piece_download_and_merge(tmp_path: Path):
    src_dir = tmp_path / "remote"
    src_dir.mkdir()
    part0 = b"PART_ZERO_" * 1024
    part1 = b"PART_ONE__" * 1024
    (src_dir / "update_0.pkg").write_bytes(part0)
    (src_dir / "update_1.pkg").write_bytes(part1)

    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free_port = s.getsockname()[1]

    srv = LanHttpServer(src_dir, port=free_port)
    srv.start()
    try:
        staging = tmp_path / "staging"
        dm = DownloadManager(staging_dir=staging, max_workers=2, verify_hashes=True, combine_ps4_pieces=True)
        item = CatalogItem(
            content_id="UP0000-CUSA00419_00-UPDATE0101",
            name="PS4 Split Update",
            url=f"http://127.0.0.1:{free_port}/update_0.pkg",
            content_type=ContentType.UPDATE,
            console="PS4",
            size=len(part0) + len(part1),
            filename_override="CUSA00419_update.pkg",
            split_pieces=[
                SplitPiece(url=f"http://127.0.0.1:{free_port}/update_0.pkg", offset=0, size=len(part0), sha1=hashlib.sha1(part0).hexdigest()),
                SplitPiece(url=f"http://127.0.0.1:{free_port}/update_1.pkg", offset=len(part0), size=len(part1), sha1=hashlib.sha1(part1).hexdigest()),
            ],
        )
        task = dm.enqueue(item)
        done = _wait_done(dm, task.task_id)
        dm.shutdown()

        assert done.status == DownloadStatus.COMPLETED, done.error_message
        assert done.dest_path.read_bytes() == part0 + part1
    finally:
        srv.stop()
