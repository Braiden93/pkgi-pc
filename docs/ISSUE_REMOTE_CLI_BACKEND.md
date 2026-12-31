# Feature Request: CLI-Only Remote Backend Daemon (`pkgi-pc-server`) for Server-Side Downloads & Direct PS3 Transfer

## Summary
Add an optional headless, CLI-only remote backend daemon (e.g. running on `thunder-server` alongside `ps3netsrv` and `samba_server`) so the PKGi-PC desktop GUI can act as a lightweight remote client instead of downloading to the laptop first and transferring over SMB.

## Motivation
- Downloads land directly on the NAS/server storage (`/media/thunder/drive4/ps3/PKGi/`) at full server bandwidth without filling laptop disk space or doing a double LAN hop.
- The server stays online 24/7 for large queues and can push directly to the PS3 over wired LAN FTP or expose packages to `ps3netsrv` (`PKG/`) via zero-copy hardlinks.
- Keeps the desktop GUI fast and decoupled: same PySide6 UI can toggle between **Local Mode** and **Remote Backend Mode**.

## Proposed Architecture
1. **CLI Daemon (`pkgi-pc-server`)**
   - Headless Python service (FastAPI / aiohttp or stdlib HTTP + WebSocket) running on `thunder-server` (Docker or systemd).
   - Wraps the existing `pkgi_pc` core modules (`pkgi_catalog`, `pysn_client`, `downloader` + `aria2c`, `archive`, `transfer`).
   - Auth via bearer token / API key in config.
2. **Remote API Endpoints**
   - `GET /api/catalog` & `POST /api/catalog/refresh` — catalog browsing & online DB sync.
   - `GET /api/pysn/updates/{title_id}` & `GET /api/pysn/firmware/{console}` — official Sony update/firmware lookups.
   - `GET /api/queue`, `POST /api/queue`, `POST /api/queue/{id}/{pause|resume|cancel}` — server-side `aria2c` download queue with live progress stream (WebSocket/SSE).
   - `GET /api/archive` & `POST /api/archive/rebuild` — reads server-side `index.json` / `metadata.json`.
   - `POST /api/ps3/push` — triggers server-to-PS3 FTP transfer (`/dev_hdd0/packages`, `/dev_hdd0/exdata`) or `ps3netsrv` hardlink publishing into `PKG/`.
3. **Desktop GUI Client Mode**
   - Settings toggle: **Local** vs **Remote Server (`http://<server-ip>:<port>` + API token)**.
   - Reuses the exact same Catalog, PySN, Downloads, and Archive tabs against the remote API.

## Acceptance Criteria
- [ ] `pkgi-pc-server` runs headlessly with zero Qt/GUI dependencies.
- [ ] Downloads write directly into the per-game bundle layout (`[TITLE_ID] Game Name/` + `metadata.json` + `index.json`).
- [ ] Desktop GUI connects to the remote daemon, queues downloads, monitors live progress, and triggers PS3 FTP push remotely.
- [ ] Optional Docker Compose service definition for `thunder-server` mounting `/media/thunder/drive4/ps3`.
