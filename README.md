# PKGi-PC

Standalone cross-platform desktop GUI (Python + PySide6) inspired by [PKGi PS3](https://github.com/bucanero/pkgi-ps3) with [PySN](https://github.com/AphelionWasTaken/PySN) official update & firmware integration, full-speed PC downloads, and PS3 staging / LAN transfer.

## Features

- **PKGi Catalog Engine**
  - Reads standard `pkgi.txt` and category databases (`pkgi_games.txt`, `pkgi_dlcs.txt`, `pkgi_themes.txt`, `pkgi_avatars.txt`, `pkgi_demos.txt`, `pkgi_updates.txt`, `pkgi_emulators.txt`, `pkgi_apps.txt`, `pkgi_tools.txt`).
  - Supports `config.txt` online DB sync (`url`, `url_games`, `url_dlcs`, ...), custom `dbformat.txt` delimiters/columns, and auto-detects NoPayStation `.tsv` files.
  - Virtualized Qt table handles 20,000+ entries with instant search, category, region (`USA`/`EUR`/`JPN`/`ASA`), and source filtering.
- **PySN Official Updates & Firmware**
  - Queries official Sony update XMLs for **PS3** (including DRM-free updates), **PS4** (HMAC-SHA256 + manifest JSON split pieces + delta patches), and **PS Vita**.
  - Queries official Sony regional firmware lists for **PS3**, **PS4**, **PS Vita**, and **PS5**.
  - Scans RPCS3 `games.yml` for batch update checks.
  - Merges found updates & firmware directly into the main catalog and download queue.
- **Full-Speed PC Downloader**
  - Concurrent resumable HTTP downloads (`.part` files + `Range` resume), pause/resume/cancel/retry, live speed & ETA.
  - Verifies PKGi SHA-256 checksums, Sony PS3/Vita PKG SHA-1 checksums (excluding trailing 32-byte signature), and auto-merges PS4 split PKG pieces.
  - Auto-generates 16-byte `.rap` files in `staging/exdata/`.
- **PS3 Staging & LAN Transfer**
  - Stages into PS3-ready layout: `packages/`, `exdata/`, `PS3/UPDATE/PS3UPDAT.PUP`.
  - **FTP Push** directly to PS3 (`/dev_hdd0/packages` & `/dev_hdd0/exdata`) with skip-if-same-size and optional webMAN MOD popup notification.
  - **LAN HTTP Server** with Range support + auto-generated local `pkgi.txt` so PKGi on PS3 can pull from your PC at full LAN speed.
  - **USB Export** with automatic FAT32 (>4 GiB) warning.

## Quick Start

```bash
cd /home/hermes/pkgi-pc
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

## Running Tests

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -v
```
