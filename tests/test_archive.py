"""Tests for per-game bundle staging, metadata.json, index.json, and SMB archive transfer."""

import json
from pathlib import Path

from pkgi_pc.archive import (
    archive_bundle,
    load_index,
    rebuild_index,
    resolve_bundle_file_dest,
    scan_bundle_files,
    update_bundle_metadata,
)
from pkgi_pc.models import CatalogItem, ContentType, HashAlgorithm, Region
from pkgi_pc.pkgi_catalog import write_rap_file


def test_opaque_cdn_filename_becomes_readable():
    item = CatalogItem(
        content_id="UP9000-NPUA80472_00-GLITTLEBIG000001",
        name="LittleBigPlanet",
        url="http://zeus.dl.playstation.net/cdn/qFcxgxEXqEWYODYHhjub4YI3Km5QY1iayRkkO6QXk6bFsTiwn7QW3I1r9rviiaqtGce9VRgWLrNpmYmDr1kC1VjBEsgocCb5HSRh5.pkg",
        content_type=ContentType.GAME,
        region=Region.USA,
    )
    assert item.suggested_filename() == "LittleBigPlanet [NPUA80472].pkg"


def test_bundle_staging_updates_metadata_and_smb_archive(tmp_path: Path):
    staging = tmp_path / "staging"
    smb_archive = tmp_path / "smb_drive4_pkgi"

    base_game = CatalogItem(
        content_id="UP9000-NPUA80472_00-GLITTLEBIG000001",
        name="LittleBigPlanet",
        url="http://zeus.dl.playstation.net/cdn/qFcxgxEXqEWYODYHhjub4YI3Km5QY1iayRkkO6QXk6bFsTiwn7QW3I1r9rviiaqtGce9VRgWLrNpmYmDr1kC1VjBEsgocCb5HSRh5.pkg",
        content_type=ContentType.GAME,
        region=Region.USA,
        rap="00112233445566778899AABBCCDDEEFF",
        size=1024,
    )
    bdir, pkg_dest = resolve_bundle_file_dest(base_game, staging)
    pkg_dest.parent.mkdir(parents=True, exist_ok=True)
    pkg_dest.write_bytes(b"A" * 1024)
    rap_path = write_rap_file(base_game.content_id, base_game.rap, bdir / "exdata")
    meta = update_bundle_metadata(bdir, base_game, pkg_dest, rap_path)

    assert bdir.name == "[NPUA80472] LittleBigPlanet"
    assert pkg_dest.parent == bdir
    assert rap_path == bdir / "exdata" / "UP9000-NPUA80472_00-GLITTLEBIG000001.rap"
    assert meta["game_name"] == "LittleBigPlanet"
    assert meta["title_id"] == "NPUA80472"
    assert len(meta["packages"]) == 1
    assert len(meta["raps"]) == 1

    # Now add a PySN update for the SAME Title ID — must land in the SAME bundle folder under updates/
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
    upd_bdir, upd_dest = resolve_bundle_file_dest(upd, staging)
    assert upd_bdir == bdir
    upd_dest.parent.mkdir(parents=True, exist_ok=True)
    upd_dest.write_bytes(b"B" * 512)
    meta2 = update_bundle_metadata(upd_bdir, upd, upd_dest)

    assert meta2["game_name"] == "LittleBigPlanet"
    assert len(meta2["updates"]) == 1
    assert meta2["updates"][0]["version"] == "01.30"
    assert len(scan_bundle_files(bdir)) == 3  # base pkg + update pkg + rap

    # Archive to SMB folder (move=True) and verify hierarchy + metadata.json + index.json
    archived_dir = archive_bundle(bdir, smb_archive, move=True)
    assert not bdir.exists()
    assert (archived_dir / "metadata.json").exists()
    assert (archived_dir / "exdata" / "UP9000-NPUA80472_00-GLITTLEBIG000001.rap").exists()
    assert (archived_dir / "updates" / "UP9000-NPUA80472_00-PATCH0130.pkg").exists()
    assert (smb_archive / "index.json").exists()

    idx_entries = load_index(smb_archive)
    assert len(idx_entries) == 1
    assert idx_entries[0].game_name == "LittleBigPlanet"
    assert idx_entries[0].title_id == "NPUA80472"
    assert idx_entries[0].update_versions == "01.30"

    # Rebuild index from scratch
    rebuilt = rebuild_index(smb_archive)
    assert len(rebuilt) == 1
    raw_idx = json.loads((smb_archive / "index.json").read_text(encoding="utf-8"))
    assert raw_idx["bundle_count"] == 1
    assert raw_idx["bundles"][0]["update_versions"] == ["01.30"]
