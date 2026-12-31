#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYINSTALLER="${PYINSTALLER:-$ROOT_DIR/.venv/bin/pyinstaller}"
if [[ ! -x "$PYINSTALLER" ]]; then
  echo "PyInstaller not found at $PYINSTALLER. Install with: .venv/bin/pip install pyinstaller" >&2
  exit 1
fi

ARCH="$(uname -m)"
rm -rf build dist

echo "==> Building headless CLI remote backend (pkgi-pc-server-linux-${ARCH})..."
"$PYINSTALLER" \
  --clean \
  --noconfirm \
  --onefile \
  --name "pkgi-pc-server-linux-${ARCH}" \
  --exclude-module PySide6 \
  --exclude-module shiboken6 \
  --exclude-module pkgi_pc.gui \
  --exclude-module tkinter \
  --exclude-module pytest \
  pkgi_server.py

echo "==> Building desktop GUI binary (pkgi-pc-linux-${ARCH})..."
"$PYINSTALLER" \
  --clean \
  --noconfirm \
  --onefile \
  --windowed \
  --name "pkgi-pc-linux-${ARCH}" \
  --add-data "pkgi_pc/gui/assets:pkgi_pc/gui/assets" \
  --add-data "sample_data:sample_data" \
  --hidden-import smbclient \
  --hidden-import smbprotocol \
  --exclude-module tkinter \
  --exclude-module pytest \
  run.py

echo "==> Generating SHA256SUMS.txt..."
(
  cd dist
  sha256sum "pkgi-pc-linux-${ARCH}" "pkgi-pc-server-linux-${ARCH}" > SHA256SUMS.txt
)

ls -lh dist/
cat dist/SHA256SUMS.txt
