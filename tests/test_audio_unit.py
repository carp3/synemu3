# SPDX-License-Identifier: GPL-2.0-or-later
"""The emulated audio head unit's answers (vmcu.py, ahu_answer): the steps a car's head unit takes."""
import io, os, sys, unittest
from contextlib import redirect_stdout
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import vmcu

RADIO, VOICE, APIM, NONE = (0, 7), (4, 4), (8, 11), (12, 14)


def ask(op, src=NONE):
    """frames sent for a request, as (operation, response, source, status, its source)"""
    vmcu.AHU['req'].update({0xC3: op, 0xC1: src[0], 0xC0: src[1]})
    with redirect_stdout(io.StringIO()): vmcu.ahu_answer()
    out = []
    for f in [vmcu.CAN_DATA[0x1E6]] + vmcu.AHU['steps']:
        b = bytes(reversed(f)); out.append((b[0] >> 2 & 7, b[0] >> 5, b[1] & 15, b[2] >> 1 & 7, b[3] >> 4))
    return out


def update(status, src): return (0, 4, 12, status, src[0])


class AudioUnit(unittest.TestCase):
    def setUp(self): vmcu.AHU['stack'].clear(); vmcu.AHU['req'].clear()

    def test_request(self):
        self.assertEqual(ask(1, RADIO), [(1, 1, 0, 0, 12), update(2, RADIO), update(4, RADIO)])
        self.assertEqual(ask(1, APIM), [(1, 1, 8, 0, 12), update(2, APIM), update(1, RADIO), update(4, APIM)])

    def test_interrupted(self):
        ask(1, APIM)
        self.assertEqual(ask(1, VOICE), [(1, 1, 4, 0, 12), update(2, VOICE), update(3, APIM), update(4, VOICE)])
        self.assertEqual(ask(2, VOICE), [(2, 1, 4, 0, 12), update(2, APIM), update(1, VOICE), update(4, APIM)])

    def test_release_all(self):
        ask(1, APIM)
        self.assertEqual(ask(3), [(3, 1, 12, 0, 12), update(1, APIM), update(1, NONE)])
        self.assertEqual(ask(1, APIM)[-1], update(4, APIM))
        ask(1, VOICE); self.assertEqual(ask(3)[1:], [update(1, VOICE), update(1, APIM), update(1, NONE)])


if __name__ == '__main__': unittest.main()
