#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Start the web interface (display, touch, faceplate keys, car controls, AsBuilt editor) and open it.
# If it already runs on that port (another web.sh), only the browser is opened.
#   ./web.sh [--port 8333]
cd "$(dirname "$0")"
PORT=8333
[[ ${1:-} == --port ]] && PORT=$2
URL="http://127.0.0.1:$PORT/"
# open the browser: `open` on macOS; xdg-open on a Linux desktop (Linux's own `open` is a different program),
# quietly, since browsers started from a terminal print their warnings there
browse() {
  if [[ $(uname -s) == Darwin ]]; then open "$URL"
  elif [[ $(uname -r) == *[Mm]icrosoft* ]] && command -v explorer.exe >/dev/null; then
    explorer.exe "$URL" >/dev/null 2>&1 || true   # WSL: the browser of Windows (it returns 1 also when it worked)
  elif [[ -n ${DISPLAY:-}${WAYLAND_DISPLAY:-} ]] && command -v xdg-open >/dev/null; then
    setsid -f xdg-open "$URL" >/dev/null 2>&1   # own session: Ctrl+C here leaves the browser open
  else echo "open $URL in a browser"; fi
}
# our server already on the port? (it names itself in the Server header)
if python3 -I -c 'import sys, http.client
try:
    c = http.client.HTTPConnection("127.0.0.1", int(sys.argv[1]), timeout=2); c.request("HEAD", "/")
    sys.exit(not c.getresponse().getheader("Server", "").startswith("synemu3-web"))
except Exception: sys.exit(1)' "$PORT" 2>/dev/null; then
  echo "the web UI already runs on $URL (stop it with Ctrl+C where it was started)"; browse; exit 0
fi
python3 -I "$PWD/web/server.py" --port "$PORT" & SPID=$!
# a background job of a script ignores Ctrl+C: pass it on, or the server outlives this script and holds the port
trap 'kill $SPID 2>/dev/null; exit 130' INT TERM HUP
sleep 1
kill -0 $SPID 2>/dev/null || exit 1        # it could not start (the port is in use, for example)
browse
wait $SPID
