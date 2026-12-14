#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Start the web interface (display, touch, faceplate keys, car controls, AsBuilt editor) and open it.
#   ./web.sh [--port 8333]
cd "$(dirname "$0")"
PORT=8333
[[ ${1:-} == --port ]] && PORT=$2
python3 -I "$PWD/web/server.py" --port "$PORT" & SPID=$!
sleep 1
URL="http://127.0.0.1:$PORT/"
# open the browser: `open` on macOS; xdg-open on a Linux desktop (Linux's own `open` is a different program),
# quietly, since browsers started from a terminal print their warnings there
if [[ $(uname -s) == Darwin ]]; then open "$URL"
elif [[ -n ${DISPLAY:-}${WAYLAND_DISPLAY:-} ]] && command -v xdg-open >/dev/null; then setsid -f xdg-open "$URL" >/dev/null 2>&1   # own session: Ctrl+C here leaves the browser open
else echo "open $URL in a browser"; fi
wait $SPID
