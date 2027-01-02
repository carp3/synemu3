#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Assemble dist/synemu3-windows.zip (run in MSYS2 UCRT64 after qemu/build.sh, src/glhost/build.sh and
# src/shim/build.sh; see .github/workflows/windows.yml). Contains no firmware: the user's package is prepared on
# first start (synemu.bat).
set -euo pipefail
cd "$(dirname "$0")/.."
PYVER=${PYVER:-3.12.8}
P=dist/synemu3-windows
A=$P/app                                      # the program; data/ (= app/out, a junction) is the user's
rm -rf dist; mkdir -p "$A/bin" "$A/python" "$A/src/shim/prebuilt" "$P/data"
SRC=$(mktemp -d)
if git rev-parse --git-dir >/dev/null 2>&1; then git archive HEAD | tar -x -C "$SRC"
else tar -c --exclude=./build --exclude=./out --exclude=./bin --exclude=./dist --exclude=./src/shim/out --exclude=./src/shim/lib . | tar -x -C "$SRC"; fi
# only what runs: the Python host programs, web interface, image tools, default config
cp "$SRC"/*.py "$SRC/vmcu_oidmap.json" "$A/"
cp -r "$SRC/web" "$SRC/config" "$SRC/i2c_chips" "$A/"
mkdir -p "$A/tools" "$A/media"; cp "$SRC"/tools/*.py "$A/tools/"
cp "$SRC/src/shim/agnss_orig.py" "$A/src/shim/"
cp "$SRC/LICENSE" "$SRC/NOTICE" "$P/"
rm -rf "$SRC"
cp bin/*.exe "$A/bin/"
# the DLLs the programs need from MSYS2
for f in bin/*.exe; do ldd "$f"; done | awk '/\/ucrt64\//{print $3}' | sort -u | xargs -I{} cp {} "$A/bin/"
cp src/shim/out/*.so* src/shim/out/synemu-files "$A/src/shim/prebuilt/"
rm -f "$A/src/shim/prebuilt/libagnsT.so.1"     # never built without firmware; extracted by prepare.py
curl -fsSL -o dist/py.zip "https://www.python.org/ftp/python/$PYVER/python-$PYVER-embed-amd64.zip"
unzip -q dist/py.zip -d "$A/python"
rm -f "$A"/python/python*._pth                 # normal sys.path (script folder first), like a regular install
cat > "$A/python/sitecustomize.py" <<'PY'
# SPDX-License-Identifier: GPL-2.0-or-later
# An installed Python 3.12 names its folders in the registry, and this one searches them too. Files of another 3.12.x crash it
# ("import ctypes": access violation). Keep only our own folder and PYTHONPATH; Python adds the script's folder afterwards.
import os, sys
_own = os.path.normcase(sys.prefix)
_env = {os.path.normcase(os.path.abspath(p)) for p in os.environ.get('PYTHONPATH', '').split(os.pathsep) if p}
sys.path[:] = [p for p in sys.path if not p or os.path.normcase(os.path.abspath(p)) in _env
               or (os.path.normcase(os.path.abspath(p)) + os.sep).startswith(_own + os.sep)]
PY
cat > "$P/sync3-start.bat" <<'BAT'
@echo off
rem SPDX-License-Identifier: GPL-2.0-or-later
rem First start: drag the firmware package onto this file, or give its path when asked.
cd /d "%~dp0"
echo synemu3: Ford SYNC 3 head unit emulator
echo.
echo Supported firmware packages (APIM software part number, SYNC version), download from CyanLabs:
echo   NU5T-14G381-AE  SYNC 3.4.26057  https://cyanlabs.net/fhub/sync3/sw-db/?ivsu=NU5T-14G381-AE
echo   NU5T-14G381-AD  SYNC 3.4.23188  https://cyanlabs.net/fhub/sync3/sw-db/?ivsu=NU5T-14G381-AD
echo First start: drag the package (for example NU5T-14G381-AE_1778770590000.TAR.GZ) onto sync3-start.bat.
echo.
if not exist data mkdir data
rem the link holds a full path: make it anew, the folder may have been moved (rmdir removes only the link)
rmdir app\out 2>nul
if not exist app\out mklink /J app\out data >nul
app\python\python.exe app\synemu.py %*
pause
BAT
cat > "$P/sync3-stop.bat" <<'BAT'
@echo off
rem SPDX-License-Identifier: GPL-2.0-or-later
cd /d "%~dp0"
app\python\python.exe app\synemu.py stop %*
BAT
cat > "$P/sync3-setup-navigation.bat" <<'BAT'
@echo off
rem SPDX-License-Identifier: GPL-2.0-or-later
rem Adds navigation to the unit: asks for the map packages and the licence. Stop the unit first (sync3-stop.bat).
cd /d "%~dp0"
app\python\python.exe app\setup_navigation.py %*
pause
BAT
cat > "$P/sync3-setup-voice.bat" <<'BAT'
@echo off
rem SPDX-License-Identifier: GPL-2.0-or-later
rem Adds SYNC's own voice control (optional): asks for Ford's voice package. Stop the unit first (sync3-stop.bat).
cd /d "%~dp0"
app\python\python.exe app\setup_voice.py %*
pause
BAT
cat > "$P/README.txt" <<'TXT'
synemu3 for Windows (64-bit). Nothing to install.

Supported firmware packages (APIM software part number, SYNC version), Europe with navigation:
  NU5T-14G381-AE  SYNC 3.4.26057  https://cyanlabs.net/fhub/sync3/sw-db/?ivsu=NU5T-14G381-AE
  NU5T-14G381-AD  SYNC 3.4.23188  https://cyanlabs.net/fhub/sync3/sw-db/?ivsu=NU5T-14G381-AD

First start: drag your firmware package (the .tar.gz / .TAR.GZ file) onto sync3-start.bat. You are asked
about sound and Wi-Fi (arrow keys, Space, Enter). Choose Normal (default) or Lite with Up/Down and Enter.
Lite uses one virtual CPU and can slow the guest clock. The unit is prepared and started. Its screen appears after
several minutes. The web interface in your browser shows how far it is.
Later starts: double-click sync3-start.bat.
Stop: Ctrl+C in its window, or sync3-stop.bat (the unit shuts down gracefully and keeps its settings).
Change sound, Wi-Fi and performance mode on the Features page. Restart to apply.
Navigation: download the map packages, stop the unit, double-click sync3-setup-navigation.bat.
Voice control (optional): download the voice package 5U5T-14G391-..., stop the unit, double-click sync3-setup-voice.bat.
Your own radio songs (.mp3, .wav...) and reverse camera video (reverse-camera.mp4, needs ffmpeg in PATH): put them in app\media.

app\   the program (Python, QEMU, renderer). data\   everything built from your firmware, logs and the unit's
saved state: never share it. Delete data\state.qcow2 for a factory reset.
Source code and license: https://github.com/carp3/synemu3 (GPL-2.0-or-later, see LICENSE and NOTICE).
TXT
(cd dist && zip -qr synemu3-windows.zip synemu3-windows)
ls -l dist/synemu3-windows.zip
