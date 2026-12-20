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
cp "$SRC"/*.py "$SRC/vmcu_oidmap.json" "$SRC/vmcu_fw.json" "$A/"
cp -r "$SRC/web" "$SRC/config" "$A/"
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
# UsbDk (Red Hat / Daynix, Apache-2.0): a USB filter driver through which libusb, and so QEMU's usb-host, can open any
# device. sync3-install-usbdk.bat installs it once; then a phone can be passed to the unit for Android Auto. The MSI
# must carry a valid code signature from Red Hat (no checksum is published for it).
USBDK_TAG=v1.00-22 USBDK_MSI=UsbDk_1.0.22_x64.msi
mkdir -p "$A/drivers"
curl -fsSL -o "$A/drivers/$USBDK_MSI" "https://github.com/daynix/UsbDk/releases/download/$USBDK_TAG/$USBDK_MSI"
curl -fsSL -o "$A/drivers/UsbDk-LICENSE.txt" "https://raw.githubusercontent.com/daynix/UsbDk/$USBDK_TAG/LICENSE"
powershell -NoProfile -Command "\$s = Get-AuthenticodeSignature '$(cygpath -w "$A/drivers/$USBDK_MSI")';
  if (\$s.Status -ne 'Valid' -or \$s.SignerCertificate.Subject -notmatch 'Red Hat') { Write-Error \$s.StatusMessage; exit 1 }"
unzip -q dist/py.zip -d "$A/python"
rm -f "$A"/python/python*._pth                 # normal sys.path (script folder first), like a regular install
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
cat > "$P/sync3-install-usbdk.bat" <<BAT
@echo off
rem SPDX-License-Identifier: GPL-2.0-or-later
rem Installs UsbDk (Red Hat, Apache-2.0, app\\drivers\\UsbDk-LICENSE.txt), a USB filter driver. With it the unit can use
rem a phone plugged into this PC (Android Auto: Unit page, Phone). Once per PC; Windows asks for administrator rights.
rem Remove it under Settings, Apps ("UsbDk Runtime Libraries").
cd /d "%~dp0"
echo Installing UsbDk, the USB driver synemu3 needs to pass a phone to the unit (Android Auto).
msiexec /i "%~dp0app\\drivers\\$USBDK_MSI" /passive
rem 3010: installed, Windows wants a restart
if errorlevel 3010 if not errorlevel 3011 goto restart
if errorlevel 1 (echo UsbDk was not installed.) else echo UsbDk is installed.
pause
exit /b
:restart
echo UsbDk is installed. Restart the PC before connecting a phone.
pause
BAT
cat > "$P/README.txt" <<'TXT'
synemu3 for Windows (64-bit). Nothing to install (UsbDk only for Android Auto, see below).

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
Android Auto: double-click sync3-install-usbdk.bat once (installs the UsbDk USB driver, asks for administrator
rights). Then plug in the phone and pick it under Phone on the Unit page.
Your own radio songs (.mp3, .wav...) and reverse camera video (reverse-camera.mp4, needs ffmpeg in PATH): put them in app\media.

app\   the program (Python, QEMU, renderer). data\   everything built from your firmware, logs and the unit's
saved state: never share it. Delete data\state.qcow2 for a factory reset.
Source code and license: https://github.com/carp3/synemu3 (GPL-2.0-or-later, see LICENSE and NOTICE).
TXT
(cd dist && zip -qr synemu3-windows.zip synemu3-windows)
ls -l dist/synemu3-windows.zip
