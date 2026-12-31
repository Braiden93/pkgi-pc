"""Unit tests for PKGi catalog parsing, dbformat.txt, NoPayStation TSV, config.txt, and RAP writing."""

from pathlib import Path

from pkgi_pc.models import ContentType, PkgiConfig, Region
from pkgi_pc.pkgi_catalog import (
    load_all_catalogs,
    load_db_format,
    load_pkgi_config,
    parse_catalog_text,
    save_pkgi_config,
    write_rap_file,
)


def test_default_pkgi_csv_parsing():
    csv_text = (
        "UP0001-NPUB30001_00-0000112223333000,1,Test Game USA,Great game,00112233445566778899AABBCCDDEEFF,http://example.com/game.pkg,123456789,\n"
        "EP0001-NPEB00002_00-0000112223333000,2,Test DLC EUR,Extra pack,,http://example.com/dlc.pkg,4096,\n"
    )
    items = parse_catalog_text(csv_text)
    assert len(items) == 2
    assert items[0].title_id == "NPUB30001"
    assert items[0].region == Region.USA
    assert items[0].content_type == ContentType.GAME
    assert items[0].has_rap is True
    assert items[0].size == 123456789

    assert items[1].region == Region.EUR
    assert items[1].content_type == ContentType.DLC
    assert items[1].has_rap is False


def test_custom_dbformat_and_multiple_files(tmp_path: Path):
    (tmp_path / "dbformat.txt").write_text("|\nREGION|TITLE|name|url|rap|contentid|DATE|PKG FILENAME|size|checksum\n", encoding="utf-8")
    (tmp_path / "pkgi_games.txt").write_text(
        "JP|T|Sample JPN Game|http://example.com/jp.pkg|FFEEDDCCBBAA99887766554433221100|JP0001-NPJB00001_00-0000000000000000|2025-01-01|jp.pkg|9999|\n",
        encoding="utf-8",
    )
    delim, cols = load_db_format(tmp_path)
    assert delim == "|"
    assert "contentid" in cols

    items = load_all_catalogs(tmp_path)
    assert len(items) == 1
    assert items[0].content_type == ContentType.GAME
    assert items[0].region == Region.JPN
    assert items[0].name == "Sample JPN Game"


def test_nopaystation_tsv_autodetect():
    tsv = (
        "Title ID\tRegion\tName\tPKG direct link\tRAP\tContent ID\tLast Modification Date\tDownload .RAP file\tFile Size\tSHA256\n"
        "NPUB30123\tUS\tNPS Demo Game\thttp://zeus.dl.playstation.net/test.pkg\t0123456789ABCDEF0123456789ABCDEF\tUP0001-NPUB30123_00-TEST000000000000\t2020-01-01\t\t5242880\t"
        + "a" * 64
        + "\n"
    )
    items = parse_catalog_text(tsv)
    assert len(items) == 1
    assert items[0].title_id == "NPUB30123"
    assert items[0].region == Region.USA
    assert items[0].has_rap is True
    assert items[0].size == 5242880


def test_config_roundtrip_and_rap_writer(tmp_path: Path):
    cfg = PkgiConfig(
        urls={"url": "http://192.168.1.10:8088/pkgi.txt", "url_games": "http://example.com/games.tsv"},
        sort="size",
        order="desc",
        regions=["USA", "EUR"],
    )
    save_pkgi_config(tmp_path, cfg)
    loaded = load_pkgi_config(tmp_path)
    assert loaded.urls["url"] == "http://192.168.1.10:8088/pkgi.txt"
    assert loaded.urls["url_games"] == "http://example.com/games.tsv"
    assert loaded.sort == "size"
    assert loaded.order == "desc"
    assert loaded.regions == ["USA", "EUR"]

    rap_file = write_rap_file("UP0001-NPUB30001_00-TEST", "00112233445566778899AABBCCDDEEFF", tmp_path / "exdata")
    assert rap_file is not None and rap_file.exists()
    assert len(rap_file.read_bytes()) == 16
