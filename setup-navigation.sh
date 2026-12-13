#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Add navigation (maps and licence) to the unit, or switch it on and off. Asks for what it needs.
cd "$(dirname "$0")"
exec python3 -I "$PWD/setup_navigation.py" "$@"
