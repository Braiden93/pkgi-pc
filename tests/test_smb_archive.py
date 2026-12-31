"""Tests for the direct SMB2/SMB3 Archive client (smbprotocol backend)."""

import json
import os
from pathlib import Path

from pkgi_pc.archive import resolve_bundle_file_dest, update_bundle_metadata
from pkgi_pc.models import CatalogItem, ContentType, HashAlgorithm, Region
from pkgi_pc.pkgi_catalog import write_rap_file
from pkgi_pc.smb_archive import SmbArchiveClient, SmbTarget, parse_smb_uri


class _FakeSmbBackend:
    """In-memory/tmp_path-backed stand-in for smbclient that speaks UNC paths."""

    def __init__(self, root: Path):
        self.root = root
        self.sessions: list[dict] = []

    def _to_local(self, unc: str) -> Path:
        parts = [p for p in unc.lstrip("\\").split("\\") if p]
        return self.root.joinpath(*parts)

    def register_session(self, server, username=None, password=None, port=445, connection_timeout=15):
        self.sessions.append({"server": server, "username": username, "port": port})

    def makedirs(self, path: str, exist_ok: bool = False):
        self._to_local(path).mkdir(parents=True, exist_ok=exist_ok)

    def open_file(self, path: str, mode: str = "r", encoding=None):
        p = self._to_local(path)
        if "w" in mode:
            p.parent.mkdir(parents=True, exist_ok=True)
        if "b" in mode:
            return p.open(mode)
        return p.open(mode, encoding=encoding)

    def scandir(self, path: str):
        return os.scandir(self._to_local(path))

    def remove(self, path: str):
        self._to_local(path).unlink()

    def rmdir(self, path: str):
        self._to_local(path).rmdir()


def test_parse_smb_uri():
    assert parse_smb_uri("smb://192.168.1.2/drive4/ps3/PKGi") == ("192.168.1.2", 445, "drive4", "ps3/PKGi")
    assert parse_smb_uri("smb://192.168.1.2:4450/drive4/ps3/PKGi") == ("192.168.1.2", 4450, "drive4", "ps3/PKGi")
    assert parse_smb_uri(r"\\192.168.1.2\drive4\ps3\PKGi") == ("192.168.1.2", 445, "drive4", "ps3/PKGi")


def test_direct_smb_upload_merge_index_and_stream(tmp_path: Path):
    staging = tmp_path / "staging"
    fake_nas = tmp_path / "fake_nas"
    backend = _FakeSmbBackend(fake_nas)
    target = SmbTarget(host="192.168.1.2", share="drive4", base_path="ps3/PKGi", username="thunder", password="secret")
    client = SmbArchiveClient(target, backend=backend)

    ok, msg = client.test_connection()
    assert ok
    assert "smb://192.168.1.2/drive4/ps3/PKGi" in msg

    # 1. Stage base game + RAP locally and upload directly over SMB (move=True)
    game = CatalogItem(
        content_id="UP9000-NPUA80472_00-GLITTLEBIG000001",
        name="LittleBigPlanet",
        url="http://example.com/qFcxgxEXqEWYODYHhjub4YI3Km5QY1iayRkkO6QXk6bFsTiwn7QW3I1r9rviiaqtGce9VRgWLrNpmYmDr1kC1VjBEsgocCb5HSRh5.pkg",
        content_type=ContentType.GAME,
        region=Region.USA,
        rap="00112233445566778899AABBCCDDEEFF",
        size=1024,
    )
    bdir, pkg_dest = resolve_bundle_file_dest(game, staging)
    pkg_dest.parent.mkdir(parents=True, exist_ok=True)
    pkg_dest.write_bytes(b"P" * 1024)
    rap_path = write_rap_file(game.content_id, game.rap, bdir / "exdata")
    update_bundle_metadata(bdir, game, pkg_dest, rap_path)

    dest_uri = client.upload_bundle(bdir, move=True)
    assert dest_uri == "smb://192.168.1.2/drive4/ps3/PKGi/[NPUA80472] LittleBigPlanet"
    assert not bdir.exists()

    # 2. Later, stage a PySN update for the SAME Title ID and upload -> must merge into existing SMB bundle
    upd = CatalogItem(
        content_id="UP0000-NPUA80472_00-UPDATE0130",
        name="LittleBigPlanet [Update v01.30]",
        url="http://b0.ww.np.dl.playstation.net/tppkg/np/NPUA80472/UP9000-NPUA80472_00-PATCH0130.pkg",
        content_type=ContentType.UPDATE,
        region=Region.USA,
        version="01.30",
        min_fw="03.5000",
        size=512,
        hash_algorithm=HashAlgorithm.PS3_PKG_SHA1,
        source="pysn_update",
        title_id="NPUA80472",
    )
    u_bdir, u_dest = resolve_bundle_file_dest(upd, staging)
    u_dest.parent.mkdir(parents=True, exist_ok=True)
    u_dest.write_bytes(b"U" * 512)
    update_bundle_metadata(u_bdir, upd, u_dest)

    client.upload_bundle(u_bdir, move=True)

    # 3. Verify remote index.json & merged metadata.json
    records = client.load_index()
    assert len(records) == 1
    assert records[0].game_name == "LittleBigPlanet"
    assert records[0].title_id == "NPUA80472"
    assert records[0].update_versions == "01.30"
    assert len(records[0].raps) == 1

    # 4. Verify direct SMB streaming for PS3 FTP push
    remote_files = client.scan_remote_bundle_files(records[0].folder_name)
    assert len(remote_files) == 3  # base pkg + update pkg + rap
    pkg_streams = [f for f in remote_files if f.kind == "PKG"]
    assert len(pkg_streams) == 2
    assert pkg_streams[0].open_stream is not None
    with pkg_streams[0].open_stream() as fh:
        data = fh.read()
    assert len(data) in (512, 1024)

    # 5. Verify restoring (downloading) a bundle back from SMB into a local Library folder
    restore_root = tmp_path / "restored_library"
    restored_dir = client.download_bundle(records[0].folder_name, restore_root)
    assert restored_dir.is_dir()
    assert (restored_dir / "metadata.json").exists()
    assert any(restored_dir.rglob("*.pkg"))
    assert any(restored_dir.rglob("*.rap"))

    # 6. Verify deleting a bundle from SMB archive updates index.json
    assert client.delete_bundle(records[0].folder_name) is True
    assert client.load_index() == []
