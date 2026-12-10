#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Build the host renderer (bin/glhost). macOS now; Linux builds without hardware video decoding.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p ../../bin
CC=${CC:-cc}
case "$(uname -s)" in
  Darwin)
    "$CC" -std=gnu11 -O2 -Wall -Wno-deprecated-declarations glhost.c vdec.c vdec_vt.c \
      -framework GLUT -framework OpenGL -framework VideoToolbox -framework CoreMedia -framework CoreVideo \
      -framework CoreFoundation -o ../../bin/glhost ;;
  Linux)
    "$CC" -std=gnu11 -O2 -Wall -Wno-deprecated-declarations glhost.c vdec.c vdec_none.c -lglut -lGL -lm \
      -o ../../bin/glhost ;;
  MINGW*|MSYS*)   # MSYS2 UCRT64: pacman -S mingw-w64-ucrt-x86_64-{gcc,freeglut,glew}
    "$CC" -std=gnu11 -O2 -Wall -Wno-deprecated-declarations glhost.c vdec.c vdec_mf.c -lfreeglut -lglew32 -lopengl32 \
      -lws2_32 -lmfplat -lmfuuid -lstrmiids -lole32 -loleaut32 -lm -o ../../bin/glhost.exe ;;
  *) echo "unsupported host: $(uname -s)" >&2; exit 1 ;;
esac
echo "built bin/glhost"
