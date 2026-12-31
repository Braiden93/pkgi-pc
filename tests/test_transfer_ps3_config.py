"""Tests for 1-click PS3 FTP PKGi config.txt swap and restore."""

import ftplib
from unittest.mock import patch

from pkgi_pc.transfer import PS3FtpTransfer


class _FakePs3Ftp:
    """In-memory ftplib.FTP stand-in for /dev_hdd0/game/NP00PKGI3/USRDIR."""

    files: dict[str, bytes] = {}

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

    def cwd(self, path):
        self.cwd_path = path

    def retrbinary(self, cmd, callback):
        name = cmd.split(" ", 1)[1]
        if name not in self.files:
            raise ftplib.error_perm("550 File not found")
        callback(self.files[name])

    def storbinary(self, cmd, fp):
        name = cmd.split(" ", 1)[1]
        self.files[name] = fp.read()


def test_ps3_ftp_apply_mirror_and_restore():
    original = (
        "url_games http://example.com/pkgi_games.txt\n"
        "url_dlcs http://example.com/pkgi_dlcs.txt\n"
        "sort name\n"
        "dl_mode_background 1\n"
    ).encode("utf-8")
    _FakePs3Ftp.files = {"config.txt": original}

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
        assert _FakePs3Ftp.files["config.txt.pkgi_pc.bak"] == original
        new_cfg = _FakePs3Ftp.files["config.txt"].decode("utf-8")
        assert "url http://192.168.1.2:8089/pkgi.txt" in new_cfg
        assert "sort name" in new_cfg
        assert "dl_mode_background 1" in new_cfg
        assert "url_games" not in new_cfg
        assert "url_dlcs" not in new_cfg

        # Applying a second time must NOT overwrite the original backup
        ok2, _ = PS3FtpTransfer.apply_pkgi_mirror_config(
            host="192.168.1.50",
            port=21,
            user="anonymous",
            password="",
            mirror_url="http://192.168.1.2:9000/pkgi.txt",
            webman_notify=False,
        )
        assert ok2
        assert _FakePs3Ftp.files["config.txt.pkgi_pc.bak"] == original

        # Restore must bring back the exact original config.txt
        ok3, msg3 = PS3FtpTransfer.restore_pkgi_config(
            host="192.168.1.50",
            port=21,
            user="anonymous",
            password="",
            webman_notify=False,
        )
        assert ok3, msg3
        assert _FakePs3Ftp.files["config.txt"] == original
