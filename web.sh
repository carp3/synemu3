#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Start the web interface (display, touch, faceplate keys, car controls, AsBuilt editor) and open it.
#   ./web.sh [--port 8333]
cd "$(dirname "$0")"
PORT=8333
[[ ${1:-} == --port ]] && PORT=$2
python3 -I "$PWD/web/server.py" --port "$PORT" &
sleep 1
command -v open >/dev/null && open "http://127.0.0.1:$PORT/"
wait
