"""End-to-end tests for the headless CLI remote backend (pkgi-pc-server) and RemoteBackendClient."""

import http.server
import socketserver
import threading
import time
from pathlib import Path

import requests

from pkgi_pc.models import CatalogItem, ContentType, HashAlgorithm, Region
from pkgi_pc.remote_client import RemoteBackendClient
from pkgi_pc.server import PkgiRemoteServer, RemoteBackendState


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def _start_fixture_http_server(root: Path):
    class _H(_QuietHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root), **kwargs)

    httpd = socketserver.TCPServer(("127.0.0.1", 0), _H)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port


def test_remote_cli_server_download_library_and_lan_pkgi_mirror(tmp_path: Path):
    # Fixture HTTP server hosting a dummy PS3 PKG
    src_dir = tmp_path / "upstream"
    src_dir.mkdir()
    pkg_bytes = b"PS3_PKG_DATA_" * 100
    (src_dir / "UP9000-NPUA80472_00-GAME.pkg").write_bytes(pkg_bytes)
    upstream, up_port = _start_fixture_http_server(src_dir)

    lib_dir = tmp_path / "library"
    db_dir = tmp_path / "db"
    state = RemoteBackendState(
        library_dir=lib_dir,
        db_dir=db_dir,
        port=0,
        token="secret-token",
        download_engine="builtin",
    )
    server = PkgiRemoteServer(state, host="127.0.0.1")
    server.start(background=True)

    try:
        base_url = f"http://127.0.0.1:{server.port}"

        # Unauthorized API call must be rejected
        r_unauth = requests.get(f"{base_url}/api/health", timeout=5)
        assert r_unauth.status_code == 401

        client = RemoteBackendClient(base_url, token="secret-token")
        ok, msg = client.test_connection()
        assert ok, msg

        # Enqueue a PS3 game with RAP via REST API
        item = CatalogItem(
            content_id="UP9000-NPUA80472_00-GLITTLEBIG000001",
            name="LittleBigPlanet",
            url=f"http://127.0.0.1:{up_port}/UP9000-NPUA80472_00-GAME.pkg",
            content_type=ContentType.GAME,
            region=Region.USA,
            rap="00112233445566778899AABBCCDDEEFF",
            size=len(pkg_bytes),
            hash_algorithm=HashAlgorithm.NONE,
        )
        tids = client.enqueue([item])
        assert len(tids) == 1

        # Poll remote queue until Completed
        deadline = time.monotonic() + 10.0
        final_status = ""
        while time.monotonic() < deadline:
            tasks, _ = client.get_queue()
            if tasks and tasks[0]["status"] in ("Completed", "Failed"):
                final_status = tasks[0]["status"]
                break
            time.sleep(0.1)
        assert final_status == "Completed"

        # Remote My Library should list the downloaded bundle (and IS the archive)
        bundles, mirror_url = client.get_library()
        assert len(bundles) == 1
        assert bundles[0].game_name == "LittleBigPlanet"
        assert bundles[0].title_id == "NPUA80472"
        assert len(bundles[0].raps) == 1
        assert mirror_url.endswith("/pkgi.txt")

        # PS3 LAN PKGi Mirror (/pkgi.txt) must work WITHOUT auth token and include RAP + real CID
        r_pkgi = requests.get(mirror_url, timeout=5)
        assert r_pkgi.status_code == 200
        line = r_pkgi.text.strip().splitlines()[0]
        cols = line.split(",")
        assert cols[0] == "UP9000-NPUA80472_00-GLITTLEBIG000001"
        assert cols[1] == "1"
        assert cols[2] == "LittleBigPlanet"
        assert cols[4] == "00112233445566778899AABBCCDDEEFF"
        pkg_mirror_url = cols[5]
        assert "/files/" in pkg_mirror_url

        # Verify HEAD (used by PS3 PKGi / XMB Download Manager) and HTTP Range resume on /files/...
        r_head = requests.head(pkg_mirror_url, timeout=5)
        assert r_head.status_code == 200
        assert int(r_head.headers["Content-Length"]) == len(pkg_bytes)
        assert r_head.headers.get("Accept-Ranges") == "bytes"

        r_range = requests.get(pkg_mirror_url, headers={"Range": "bytes=0-12"}, timeout=5)
        assert r_range.status_code == 206
        assert r_range.content == b"PS3_PKG_DATA_"

        # Verify server-to-PS3 direct FTP push API (/api/ps3/push + /status)
        from unittest.mock import patch as mock_patch

        pushed_records: list[tuple[str, str]] = []

        def _fake_push(host, port, user, password, files, **kwargs):
            for sf in files:
                pushed_records.append((sf.kind, sf.path.name))
            return len(files), [f"Uploaded {len(files)} file(s)"]

        with mock_patch("pkgi_pc.server.PS3FtpTransfer.push_files", side_effect=_fake_push):
            ok_push, msg_push = client.start_ps3_push(
                host="192.168.1.50",
                port=21,
                user="anonymous",
                password="",
                folders=[bundles[0].folder_name],
                webman_notify=False,
            )
            assert ok_push, msg_push
            deadline = time.monotonic() + 5.0
            st = {}
            while time.monotonic() < deadline:
                st = client.get_ps3_push_status()
                if not st.get("running"):
                    break
                time.sleep(0.05)
            assert not st.get("running")
            assert st.get("uploaded") == 2  # 1 PKG + 1 RAP
            assert {k for k, _ in pushed_records} == {"PKG", "RAP"}

        # Verify remote library delete API (/api/library/delete)
        deleted, remaining, _ = client.delete_bundles([bundles[0].folder_name])
        assert deleted == [bundles[0].folder_name]
        assert remaining == []
    finally:
        server.stop()
        upstream.shutdown()
        upstream.server_close()
