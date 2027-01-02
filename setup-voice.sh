#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Add SYNC's own voice control to the unit (optional). Asks for Ford's voice package.
cd "$(dirname "$0")"
exec python3 -I "$PWD/setup_voice.py" "$@"
