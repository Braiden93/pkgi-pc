"""Tests for 1-click PS3 FTP PKGi config.txt + cached DB backup, swap, and restore."""

import ftplib
from unittest.mock import patch

from pkgi_pc.transfer import PS3FtpTransfer


class _FakePs3Ftp:
    """In-memory ftplib.FTP stand-in supporting subdirectories, nlst, delete, mkd, retr, stor."""

    fs: dict[str, bytes] = {}
    dirs: set[str] = set()

    def __init__(self, encoding: str = "latin-1"):
        self.encoding = encoding
        self.cwd_path = ""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def connect(self, host, port, timeout=10):
        pass

    def login(self, user, password):
        pass

    def set_pasv(self, val):
        pass

    def _norm(self, path: str) -> str:
        if path.startswith("/"):
            return path.rstrip("/")
        return f"{self.cwd_path}/{path}".rstrip("/")

    def cwd(self, path: str):
        full = self._norm(path)
        if full not in self.dirs:
            raise ftplib.error_perm(f"550 No such dir {full}")
        self.cwd_path = full

    def mkd(self, path: str):
        self.dirs.add(self._norm(path))

    def nlst(self):
        prefix = self.cwd_path + "/"
        out = []
        for k in list(self.fs.keys()):
            if k.startswith(prefix) and "/" not in k[len(prefix):]:
                out.append(k[len(prefix):])
        return sorted(out)

    def delete(self, name: str):
        full = self._norm(name)
        if full not in self.fs:
            raise ftplib.error_perm("550 File not found")
        del self.fs[full]

    def retrbinary(self, cmd, callback):
        name = cmd.split(" ", 1)[1]
        full = self._norm(name)
        if full not in self.fs:
            raise ftplib.error_perm("550 File not found")
        callback(self.fs[full])

    def storbinary(self, cmd, fp):
        name = cmd.split(" ", 1)[1]
        full = self._norm(name)
        self.fs[full] = fp.read()


def test_ps3_ftp_apply_mirror_clears_cache_and_restores_both_ways():
    usrdir = "/dev_hdd0/game/NP00PKGI3/USRDIR"
    orig_cfg = (
        "url_games http://example.com/pkgi_games.txt\n"
        "url_dlcs http://example.com/pkgi_dlcs.txt\n"
        "sort name\n"
        "dl_mode_background 1\n"
    ).encode("utf-8")
    orig_games = b"UP0001-OLDGAME01_00-0000000000000000,1,Old Game,,00,http://old/1.pkg,100,\n"
    orig_fmt = b",\ncontentid,type,name,description,rap,url,size,checksum\n"

    _FakePs3Ftp.dirs = {usrdir}
    _FakePs3Ftp.fs = {
        f"{usrdir}/config.txt": orig_cfg,
        f"{usrdir}/pkgi_games.txt": orig_games,
        f"{usrdir}/dbformat.txt": orig_fmt,
        f"{usrdir}/EBOOT.BIN": b"KEEP_ME",
    }

    with patch("pkgi_pc.transfer.ftplib.FTP", _FakePs3Ftp):
        ok, msg = PS3FtpTransfer.apply_pkgi_mirror_config(
            host="192.168.1.50",
            port=21,
            user="anonymous",
            password="",
            mirror_url="http://192.168.1.2:8089/pkgi.txt",
            webman_notify=False,
        )
        assert ok, msg

        # Original files backed up into pkgi_pc_backup/
        assert _FakePs3Ftp.fs[f"{usrdir}/pkgi_pc_backup/config.txt"] == orig_cfg
        assert _FakePs3Ftp.fs[f"{usrdir}/pkgi_pc_backup/pkgi_games.txt"] == orig_games
        assert _FakePs3Ftp.fs[f"{usrdir}/pkgi_pc_backup/dbformat.txt"] == orig_fmt

        # Cached repo files cleared from USRDIR to force clean PS3 refresh; unrelated files untouched
        assert f"{usrdir}/pkgi_games.txt" not in _FakePs3Ftp.fs
        assert f"{usrdir}/dbformat.txt" not in _FakePs3Ftp.fs
        assert _FakePs3Ftp.fs[f"{usrdir}/EBOOT.BIN"] == b"KEEP_ME"

        new_cfg = _FakePs3Ftp.fs[f"{usrdir}/config.txt"].decode("utf-8")
        assert "url http://192.168.1.2:8089/pkgi.txt" in new_cfg
        assert "sort name" in new_cfg
        assert "dl_mode_background 1" in new_cfg
        assert "url_games" not in new_cfg

        # Simulate PS3 downloading our mirror's pkgi.txt
        _FakePs3Ftp.fs[f"{usrdir}/pkgi.txt"] = b"MIRROR_CACHE"

        # Restore original must clear mirror's pkgi.txt AND bring back all original files
        ok2, msg2 = PS3FtpTransfer.restore_pkgi_config(
            host="192.168.1.50",
            port=21,
            user="anonymous",
            password="",
            webman_notify=False,
        )
        assert ok2, msg2
        assert f"{usrdir}/pkgi.txt" not in _FakePs3Ftp.fs
        assert _FakePs3Ftp.fs[f"{usrdir}/config.txt"] == orig_cfg
        assert _FakePs3Ftp.fs[f"{usrdir}/pkgi_games.txt"] == orig_games
        assert _FakePs3Ftp.fs[f"{usrdir}/dbformat.txt"] == orig_fmt
