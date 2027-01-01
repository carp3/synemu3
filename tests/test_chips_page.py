# SPDX-License-Identifier: GPL-2.0-or-later
"""web/chips.py: what the I2C page shows and changes."""
import json, os, shutil, sys, tempfile, unittest
from unittest.mock import patch
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'web')]
import chips, hostipc, i2c

REAL = {'adapter': 'ch341', 'bus': 4, 'addr': '0x11', 'speed': 400}


class Page(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir)
        for target, value in ((i2c, 'FILE'), 'i2c.json'), ((hostipc, 'OUT'), ''):
            p = patch.object(*target, os.path.join(self.dir, value)); p.start(); self.addCleanup(p.stop)

    def put(self, name, d):
        with open(os.path.join(self.dir, name), 'w') as f: json.dump(d, f)

    def chip(self, name, unit_on=True): return next(c for c in chips.state(unit_on)['chips'] if c['name'] == name)
    def value(self, name, value): return next(v for v in self.chip(name)['values'] if v['name'] == value)

    def test_on_and_off(self):
        self.assertFalse(self.chip('gyro')['on']); chips.change({'chip': 'gyro', 'on': True})
        self.assertTrue(self.chip('gyro')['on']); self.assertEqual(i2c.config(), {'gyro': {}})
        self.put('i2c_state.json', {'gyro': {}}); self.assertFalse(chips.state(True)['restart_needed'])
        chips.change({'chip': 'gyro', 'on': False}); self.assertEqual(i2c.config(), {})
        self.assertTrue(chips.state(True)['restart_needed']); self.assertFalse(chips.state(False)['restart_needed'])

    def test_settings_stay(self):
        self.put('i2c.json', {'passthrough:a': REAL})
        chips.change({'chip': 'passthrough:a', 'on': False}); self.assertEqual(i2c.saved()['passthrough:a'], {**REAL, 'enabled': False})
        self.assertNotIn('ch341', json.dumps(chips.state(True)))                # options that are no values stay here
        chips.change({'chip': 'passthrough:a', 'on': True}); self.assertEqual(i2c.config(), {'passthrough:a': REAL})

    def test_cannot_start(self):
        self.put('i2c.json', {'gyro': {}, 'passthrough:a': {**REAL, 'bus': 2, 'addr': '0x68', 'enabled': False}})
        for name, why in ('passthrough', 'Add the settings'), ('passthrough:a', 'taken'):
            with self.assertRaisesRegex(ValueError, why): chips.change({'chip': name, 'on': True})
        self.assertEqual(i2c.config(), {'gyro': {}})

    def test_values(self):
        chips.change({'chip': 'gyro', 'start': {'z': 5, 'x': 0}}); self.assertEqual(i2c.saved(), {'gyro': {'z': 5.0}})
        with self.assertRaisesRegex(ValueError, 'not running'): chips.change({'chip': 'gyro', 'now': {'z': 1}})
        self.put('i2c_state.json', {'gyro': {'z': 7.0}, 'pmic': {'reset_status': 0}})
        chips.change({'chip': 'gyro', 'now': {'z': 1, 'fail': True}})
        with open(os.path.join(self.dir, 'i2c_set')) as f: self.assertEqual(f.read(), 'gyro z 1.0\ngyro fail true\n')
        self.assertEqual([self.value('gyro', 'z')[k] for k in ('now', 'start')], [7.0, 5.0])
        chips.change({'chip': 'pmic', 'start': {'reset_status': 16}}); self.assertTrue(chips.state(True)['restart_needed'])

    def test_refused(self):
        self.put('i2c_state.json', {'gyro': {}, 'pmic': {}})
        for req in ([], {}, {'chip': 'gyro'}, {'chip': '../i2c', 'on': True}, {'chip': 'gyro', 'on': 1}, {'chip': 'gyro', 'now': {}},
                    {'chip': 'gyro', 'now': {'z': '1\ngyro x 5'}}, {'chip': 'gyro', 'start': {'z': 251}}, {'chip': 'gyro', 'now': {'w': 1}},
                    {'chip': 'pmic', 'now': {'cpu_voltage': 1}}):
            with self.assertRaises(ValueError, msg=req): chips.change(req)
        self.assertEqual(os.listdir(self.dir), ['i2c_state.json'])

    def test_broken_config(self):
        with open(i2c.FILE, 'w') as f: f.write('{')
        self.assertIn('config/i2c.json', chips.state(True)['error'])


if __name__ == '__main__': unittest.main()
