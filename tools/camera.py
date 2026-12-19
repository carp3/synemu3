#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Make the reverse camera's video for the board model: out/camera.uyvy ("UYVY", width, height, frames, fps as
little-endian u32, then UYVY 4:2:2 frames, top row first). QEMU's ISS CSI2-A model (OMAP5_CAMERA, set by run.py)
writes them into the buffer the unit's camera program (SS_RVC) gives the capture hardware, as the ADV7281 decoder
would deliver the analog camera.

Source: media/reverse-camera.* (any video; converted with ffmpeg if it is installed), else a moving test pattern.
run.py calls this at start when camera.uyvy is missing or older than the video.

Usage: camera.py [VIDEO]"""
import glob, os, shutil, struct, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'out', 'camera.uyvy')
W, H, FPS, SECONDS = 720, 480, 25, 10       # ADV7281 picture: 720 pixels a line (NTSC height)
MAGIC = 0x59565955                          # "UYVY"


def source():
    v = sorted(glob.glob(os.path.join(ROOT, 'media', 'reverse-camera.*')))
    return v[0] if v else None


def from_video(path):
    ff = shutil.which('ffmpeg')
    if not ff: return None
    r = subprocess.run([ff, '-v', 'error', '-i', path, '-t', str(SECONDS), '-vf', f'fps={FPS},scale={W}:{H}',
                        '-f', 'rawvideo', '-pix_fmt', 'uyvy422', '-'], capture_output=True)
    n = len(r.stdout) // (W * H * 2)
    return (r.stdout[:n * W * H * 2], n) if r.returncode == 0 and n else None


def uyvy(rgb):
    """one row of (r, g, b) tuples to UYVY (BT.601, studio range)"""
    out = bytearray()
    for i in range(0, len(rgb) - 1, 2):
        (r0, g0, b0), (r1, g1, b1) = rgb[i], rgb[i + 1]
        r, g, b = (r0 + r1) / 2, (g0 + g1) / 2, (b0 + b1) / 2
        y0 = 16 + (65.7 * r0 + 129 * g0 + 25 * b0) / 256
        y1 = 16 + (65.7 * r1 + 129 * g1 + 25 * b1) / 256
        u = 128 + (-37.9 * r - 74.5 * g + 112.4 * b) / 256
        v = 128 + (112.4 * r - 94.1 * g - 18.3 * b) / 256
        out += bytes((int(u), int(y0), int(v), int(y1)))
    return out


def pattern():
    """a road with lane lines moving towards the camera, so a running picture is easy to tell from a frozen one"""
    frames = bytearray()
    n = 12
    sky, road, line = (110, 150, 200), (70, 72, 75), (235, 235, 235)
    rows = {}
    for k in range(n):
        for y in range(H):
            if y < H * 0.35:
                key = 'sky'
                if key not in rows: rows[key] = uyvy([sky] * W)
            else:
                d = (y - H * 0.35) / (H * 0.65)                                    # 0 horizon .. 1 bottom
                dash = int((1 / (d + 0.05)) * 3 - k * 0.4) % 2 == 0
                key = (y, dash)
                if key not in rows:
                    half = 0.08 + 0.92 * d / 2
                    rows[key] = uyvy([line if abs(abs(x / W - 0.5) - half * 0.8) < 0.012 + 0.01 * d
                                      or (abs(x / W - 0.5) < 0.006 + 0.01 * d and dash) else road for x in range(W)])
            frames += rows[key]
    return bytes(frames), n


def make(video=None):
    video = video or source()
    got = from_video(video) if video else None
    data, n = got or pattern()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT + '.tmp', 'wb') as f:
        f.write(struct.pack('<5I', MAGIC, W, H, n, FPS) + data)
    os.replace(OUT + '.tmp', OUT)
    print(f'camera: {n} frames from {os.path.basename(video) if got else "test pattern"}')


def needed():
    v = source()
    if not os.path.exists(OUT): return True
    with open(OUT, 'rb') as f: hd = f.read(20)
    return len(hd) < 20 or struct.unpack('<5I', hd)[1:3] != (W, H) or bool(v and os.path.getmtime(v) > os.path.getmtime(OUT))


if __name__ == '__main__':
    make(sys.argv[1] if len(sys.argv) > 1 else None)
