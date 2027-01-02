# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise setup and QEMU argument selection without firmware or a running unit."""
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class PerformanceMode(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ('features.py', 'hostipc.py', 'ports.py', 'run.py'):
            shutil.copyfile(ROOT / name, self.root / name)
        (self.root / 'config').mkdir()
        (self.root / 'out').mkdir()
        self.config = self.root / 'config/features.json'
        self.running = self.root / 'out/features.run'
        with patch.dict(os.environ):
            os.environ.pop('SYNEMU_WINDOWS_PACED', None)
            self.f = runpy.run_path(str(self.root / 'features.py'))

    def test_arrow_keys(self):
        for chosen, keys in [(False, ['enter']), (True, ['down', 'enter']), (False, ['up', 'enter'])]:
            with patch.dict(self.f['menu'].__globals__, HAS_MODES=True,
                            NAMES=('sound', 'wifi', 'navigation', 'lite'),
                            keys=Mock(side_effect=[iter(['space', 'enter']), iter(keys)])), \
                 patch.object(sys.stdin, 'isatty', return_value=True), patch('sys.stdout', new=io.StringIO()) as out, \
                 patch.object(out, 'isatty', return_value=True), patch.dict(os.environ, TERM='xterm'), \
                 patch('builtins.input', return_value=''), patch('os.system'):
                self.f['menu']()
                self.assertIn('Performance mode', out.getvalue())
                saved = json.loads(self.config.read_text())
                self.assertIs(saved['lite'], chosen)
                self.assertTrue(saved['wifi'])
                self.assertEqual(saved['images_gb'], 8)

    def test_line_prompt(self):
        with patch('builtins.input', side_effect=['bad', 'Lite', '', 'n']), patch('sys.stdout', new=io.StringIO()):
            choose = self.f['ask_mode']
            self.assertTrue(choose(False, False))
            self.assertTrue(choose(True, False))
            self.assertFalse(choose(True, False))

    def test_pending_change(self):
        with patch.dict(self.f['load'].__globals__, HAS_MODES=True, NAMES=('sound', 'wifi', 'navigation', 'lite')):
            self.config.write_text('{"sound":false,"images_gb":4}')
            self.assertFalse(self.f['load']()['lite'])
            self.running.write_text('{"sound":false}')
            self.f['save'](lite=True)
            self.assertFalse(self.f['running']()['lite'])
            self.running.write_text(json.dumps(self.f['load']()))
            self.f['save'](lite=False)
            self.assertTrue(self.f['running']()['lite'])
            self.assertEqual(self.f['images_gb'](), 4)
            self.assertFalse(self.f['load']()['sound'])

    def test_launch(self):
        # Exercise the actual command builder. Stop before launching QEMU.
        for platform, lite, legacy, shift in [
                ('linux', False, False, None), ('linux', True, False, 2),
                ('darwin', True, False, None), ('win32', True, False, 2),
                ('win32', False, False, None), ('win32', True, True, 3)]:
            if (platform == 'win32') != (os.name == 'nt'): continue
            self.config.write_text(json.dumps({'lite': lite}))
            args = ['run.py', '--disk', 'unused.raw', '--qemu', 'unused']
            with self.subTest(platform=platform, lite=lite, legacy=legacy), \
                 patch.dict(sys.modules, camera=Mock()), patch.object(sys, 'path', sys.path.copy()), \
                 patch.object(sys, 'platform', platform), patch.object(sys, 'argv', args), \
                 patch.dict(os.environ, SYNEMU_WINDOWS_PACED=str(int(legacy))), \
                 patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'', b'')), \
                 patch('subprocess.Popen', side_effect=SystemExit) as popen, \
                 patch('os.execvpe', side_effect=SystemExit) as execute, patch('sys.stdout', new=io.StringIO()):
                os.environ.pop('SYNC3_SMP', None)
                for name in ('features', 'hostipc', 'ports'): sys.modules.pop(name, None)
                with self.assertRaises(SystemExit): runpy.run_path(str(self.root / 'run.py'))
                cmd = popen.call_args[0][0] if os.name == 'nt' else execute.call_args[0][1]
                self.assertEqual(cmd[cmd.index('-smp') + 1], '1' if shift else '2')
                self.assertIn('tcg,thread=single' if shift else 'tcg,thread=multi', cmd)
                self.assertEqual('-icount' in cmd, bool(shift))
                if shift: self.assertIn(f'shift={shift},sleep=on', cmd)
                self.assertEqual('nodelay=on' in ' '.join(cmd), platform == 'win32' and shift == 2)


if __name__ == '__main__':
    unittest.main()
