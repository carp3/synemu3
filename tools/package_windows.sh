#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Assemble dist/synemu3-windows.zip (run in MSYS2 UCRT64 after qemu/build.sh, src/glhost/build.sh and
# src/shim/build.sh; see .github/workflows/windows.yml). Contains no firmware: the user's package is prepared on
# first start (synemu.bat).
set -euo pipefail
cd "$(dirname "$0")/.."
PYVER=${PYVER:-3.12.8}
P=dist/synemu3-windows
rm -rf dist; mkdir -p "$P/bin" "$P/python" "$P/src/shim/prebuilt"
if git rev-parse --git-dir >/dev/null 2>&1; then git archive HEAD | tar -x -C "$P"
else tar -c --exclude=./build --exclude=./out --exclude=./bin --exclude=./dist --exclude=./src/shim/out --exclude=./src/shim/lib . | tar -x -C "$P"; fi
rm -rf "$P/.github" "$P/qemu" "$P/src/glhost" "$P"/*.sh
cp bin/*.exe "$P/bin/"
# the DLLs the programs need from MSYS2
for f in bin/*.exe; do ldd "$f"; done | awk '/\/ucrt64\//{print $3}' | sort -u | xargs -I{} cp {} "$P/bin/"
cp src/shim/out/*.so* "$P/src/shim/prebuilt/"
rm -f "$P/src/shim/prebuilt/libagnsT.so.1"     # never built without firmware; extracted by prepare.py
curl -fsSL -o dist/py.zip "https://www.python.org/ftp/python/$PYVER/python-$PYVER-embed-amd64.zip"
unzip -q dist/py.zip -d "$P/python"
rm -f "$P"/python/python*._pth                 # normal sys.path (script folder first), like a regular install
cat > "$P/synemu.bat" <<'BAT'
@echo off
rem SPDX-License-Identifier: GPL-2.0-or-later
rem First start: drag the firmware package onto this file (or give its path when asked).
cd /d "%~dp0"
python\python.exe synemu.py %*
pause
BAT
cat > "$P/stop.bat" <<'BAT'
@echo off
rem SPDX-License-Identifier: GPL-2.0-or-later
cd /d "%~dp0"
python\python.exe synemu.py stop %*
BAT
(cd dist && zip -qr synemu3-windows.zip synemu3-windows)
ls -l dist/synemu3-windows.zip
