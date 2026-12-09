#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Write two short generated tunes for the emulated radio: media/demo-fm.wav and media/demo-dab.wav.
The web UI plays them while the Demo FM / Demo DAB station is on. Replace them with your own music any time."""
import math, os, struct, wave

RATE = 22050
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'media')


def note(freq, beats, bpm, wave_fn, vol):
    n = int(RATE * beats * 60 / bpm)
    for i in range(n):
        t = i / RATE
        env = min(1.0, i / 300) * math.exp(-3.0 * i / n)
        yield vol * env * wave_fn(2 * math.pi * freq * t)


def tune(path, chords, bpm, wave_fn, repeat=4):
    samples = []
    for _ in range(repeat):
        for root in chords:
            for step in (0, 4, 7, 12, 7, 4, 0, 7):                     # major arpeggio, eighth notes
                f = 440 * 2 ** ((root + step - 9) / 12)
                bass = 440 * 2 ** ((root - 21) / 12)
                a = list(note(f, 0.5, bpm, wave_fn, 0.35))
                b = list(note(bass, 0.5, bpm, math.sin, 0.25))
                samples += [x + y for x, y in zip(a, b)]
    with wave.open(path, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(b''.join(struct.pack('<h', int(max(-1, min(1, s)) * 32000)) for s in samples))
    print('wrote', os.path.relpath(path))


if __name__ == '__main__':
    os.makedirs(OUT, exist_ok=True)
    tune(os.path.join(OUT, 'demo-fm.wav'), [0, 5, 7, 5], 112, math.sin)
    tune(os.path.join(OUT, 'demo-dab.wav'), [-3, 2, 4, -1], 96, lambda x: 0.6 * math.sin(x) + 0.4 * math.sin(2 * x))
