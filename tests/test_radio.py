# SPDX-License-Identifier: GPL-2.0-or-later
"""The emulated car radio's stations (radio.py), with made-up data: no firmware needed."""
import os, sqlite3, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import radio

A = {'freq': 93500, 'pi': '3F01', 'name': 'ONE', 'text': 'Hello', 'tp': True}
B = {'freq': 99800, 'pi': '3F02', 'name': 'TWO', 'text': '', 'tp': False}


class Radio(unittest.TestCase):
    def setUp(self):
        self.t = 100.0; self.r = radio.Tuner([A, B], now=lambda: self.t)

    def run_for(self, s):
        for _ in range(int(s / 0.1)): self.t += 0.1; self.r.tick(True)

    def test_frames(self):
        f = self.r.frames()
        self.assertEqual(f[0x2D5], bytes([1, 4, 0x3F, 0x01, 1, 0x5E, 0, 0])); self.assertEqual(f[0x1E9], b'ONE     '); self.assertEqual(f[0x2D8][0], 0x20)

    def test_seek_and_step(self):
        self.r.request(0xEE, 2); self.assertEqual(self.r.frames()[0x2D5][1:4], b'\x05\xff\xff')
        self.run_for(10); self.assertEqual(self.r.station(), B)
        self.r.request(0xEE, 2); self.run_for(20); self.assertEqual(self.r.station(), A)          # round the end of the band
        self.r.request(0xEE, 5); self.assertEqual((self.r.freq, self.r.station()), (93450, None))
        self.r.request(0xEE, 6); self.run_for(1); self.r.request(0xEE, 1); self.assertIsNone(self.r.seek)
        self.r.tune(93500); self.r.request(0xEE, 2); self.run_for(1); self.r.request(0xEE, 1); self.run_for(10); self.assertEqual(self.r.station(), B)

    def test_messages(self):
        self.run_for(1); m = self.r.messages.pop(0); self.assertEqual(bytes(m[9:]), b'\x3b\x01\x00\x01Hello\0'); self.assertEqual(m[4], len(m) - 9)
        for i, v in ((0xE2, 1), (0xE5, 30), (0xE6, 2)): self.r.request(i, v)
        self.r.request_end(); self.assertEqual(bytes(self.r.messages.pop()[9:25]), b'\x60\x04\0\x01\x02\x02\x02\0\x01\x01\x5e\x02\0ONE')
        self.r.request(0xEF, 2); self.assertEqual(self.r.station(), B)

    def test_check(self):
        self.assertEqual(radio.check({'country': 'pl', 'stations': [dict(A, name='Łódź FM long')]})['stations'][0]['name'], 'Lodz FM ')
        for bad in ({}, {'stations': [dict(A, freq=93510)]}, {'stations': [dict(A, pi='XYZ')]}, {'stations': [A, A]}, {'stations': [dict(A, freq=60000)]}):
            with self.assertRaises(ValueError): radio.check(bad)

    def test_table(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.db'); db = sqlite3.connect(p)
            db.execute('CREATE TABLE fm_station_logo (ECC, STATION_ID, RECEIVER_TYPE, FREQUENCY, LOGO_FILENAME)')
            db.executemany('INSERT INTO fm_station_logo VALUES (?,?,?,?,?)', [('E2', '3F01', 'F', '093500', 'A'), ('E2', '3F01', 'F', '093500', 'B'),
                           ('E2', '3F02', 'F', '000000', 'C'), ('E2', 'bad', 'F', 'x', 'D')]); db.commit(); db.close()
            with open(p, 'rb') as f: self.assertEqual(radio.rows(f.read()), [('E2', '3F01', 93500)])
        self.assertEqual(radio.country('E2', '3F01'), 'PL')
        self.assertEqual([s['freq'] for s in radio.typical({'PL': {'3F01': [93500], '3F02': [93600, 99800]}}, 'PL')], [93500, 99800])


if __name__ == '__main__': unittest.main()
