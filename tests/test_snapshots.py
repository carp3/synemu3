# SPDX-License-Identifier: GPL-2.0-or-later
"""tools/snapshots.py on small made-up disk images, run as its command line in a folder of its own."""
import json, os, shutil, socket, subprocess, sys, tempfile, unittest
from unittest.mock import patch
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'tools')]
import emmc_grow
QIMG, QIO = emmc_grow.tool('qemu-img'), emmc_grow.tool('qemu-io')
MiB, GiB = 1 << 20, 1 << 30


@unittest.skipUnless(shutil.which(QIMG) and shutil.which(QIO), 'needs qemu-img and qemu-io')
class Snapshots(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.root)
        for d in 'tools', 'config', 'out/fw': os.makedirs(self.p(d))
        for n in os.listdir(os.path.join(ROOT, 'tools')):
            if n.endswith('.py'): shutil.copy(os.path.join(ROOT, 'tools', n), self.p('tools', n))
        for n in 'features.py', 'hostipc.py': shutil.copy(os.path.join(ROOT, n), self.p(n))
        if os.path.isdir(os.path.join(ROOT, 'bin')): os.symlink(os.path.join(ROOT, 'bin'), self.p('bin'))
        with open(self.p('out/ford-emmc.raw'), 'wb') as f: f.truncate(4 * GiB); f.seek(5 * MiB); f.write(b'B' * 4096)
        self.put('out/fw/firmware.txt', 'TEST'); self.put('out/emmc.qcow2.patches', 'one'); self.put('config/asbuilt.json', '{"v": 1}')
        self.layer('emmc.qcow2', 'ford-emmc.raw', 'raw'); self.layer('state.qcow2', 'emmc.qcow2')
        p = patch.object(emmc_grow, 'OUT', self.p('out')); p.start(); self.addCleanup(p.stop)
        self.poke(1)

    def p(self, *a): return os.path.join(self.root, *a)
    def put(self, name, s):
        with open(self.p(name), 'w') as f: f.write(s)
    def get(self, name):
        with open(self.p(name)) as f: return f.read()
    def layer(self, name, base, fmt='qcow2', *size):
        subprocess.run([QIMG, 'create', '-q', '-f', 'qcow2', '-b', self.p('out', base), '-F', fmt, self.p('out', name), *size], check=True)
    def poke(self, n, at=20 * MiB, img='state.qcow2'):
        subprocess.run([QIO, '-f', 'qcow2', '-c', f'write -P {n} {at} 64k', self.p('out', img)], check=True, capture_output=True)
    def has(self, n, at=20 * MiB):
        r = subprocess.run([QIO, '-r', '-f', 'qcow2', '-c', f'read -P {n} {at} 4k', self.p('out/state.qcow2')], capture_output=True, text=True)
        return 'verification failed' not in r.stdout + r.stderr and r.returncode == 0
    def cli(self, *a, fails=None):
        r = subprocess.run([sys.executable, self.p('tools/snapshots.py'), *a], capture_output=True, text=True)
        if fails: self.assertNotEqual(r.returncode, 0); self.assertRegex(r.stderr, fails)
        else: self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_there_and_back(self):
        sid = self.cli('save', ' before  the mod ')
        self.assertIn('before the mod', self.cli('list'))
        self.poke(2); self.put('config/asbuilt.json', '{"v": 2}'); self.put('config/features.json', '{"screen": "10p", "sound": false}')
        self.put('out/images.json', '{"gib": 8, "state": "done", "written": []}'); self.put('out/state.new', 'x')
        self.cli('restore', sid)
        self.assertTrue(self.has(1)); self.assertTrue(self.has(ord('B'), 5 * MiB))      # its own writes, and the layers below
        self.assertEqual(json.loads(self.get('config/asbuilt.json')), {'v': 1})
        f = json.loads(self.get('config/features.json')); self.assertEqual((f['screen'], f['sound']), ('8', False))
        for n in 'out/images.json', 'out/state.new', 'out/state.qcow2.old', 'out/state.qcow2.new':
            self.assertFalse(os.path.exists(self.p(n)), n)
        self.assertGreaterEqual(os.path.getmtime(self.p('out/state.qcow2')), os.path.getmtime(self.p('out/emmc.qcow2')))
        self.assertEqual(self.get('out/emmc.qcow2.patches'), 'one')
        self.poke(3); self.cli('restore', sid); self.assertTrue(self.has(1))            # the snapshot itself is unchanged

    def test_patches_changed(self):
        sid = self.cli('save', 'a'); self.put('out/emmc.qcow2.patches', 'two'); self.cli('restore', sid)
        self.assertFalse(os.path.exists(self.p('out/emmc.qcow2.patches')))              # run.py then applies them again

    def test_other_firmware(self):
        sid = self.cli('save', 'a'); self.poke(2)
        with open(self.p('out/ford-emmc.raw'), 'r+b') as f: f.seek(16 * MiB); f.write(b'x')
        self.cli('restore', sid, fails='another firmware'); self.assertTrue(self.has(2))

    def maps(self):
        """a maps layer with one partition, as emmc_grow.build() leaves it"""
        self.layer('maps.qcow2', 'emmc.qcow2', 'qcow2', '64G'); ebr = emmc_grow.EXT_START; off = ebr + MiB
        mbr = emmc_grow.boot_sector([])[:446] + bytes(48) + emmc_grow.entry(5, ebr, emmc_grow.DISK - ebr) + b'\x55\xaa'
        emmc_grow.write(self.p('out/maps.qcow2'), 0, mbr)
        emmc_grow.write(self.p('out/maps.qcow2'), ebr, emmc_grow.boot_sector([emmc_grow.entry(177, MiB, 64 * MiB)]))
        emmc_grow.write(self.p('out/maps.qcow2'), off + 0x2000, b'\x22\x11\x19\x68' + bytes(508))
        self.put('out/maps_layout.json', json.dumps({'parts': [{'name': 'm', 'type': 177, 'ebr': ebr, 'off': off, 'size': 64 * MiB}]}))

    def test_maps_added_since(self):
        self.poke(7, 4 * GiB - MiB)                                                      # the unit's parameter storage: last MiB
        sid = self.cli('save', 'a'); self.maps(); self.cli('restore', sid)
        self.assertTrue(self.has(1)); self.assertTrue(self.has(7, 64 * GiB - MiB))
        self.assertEqual(emmc_grow.read(self.p('out/state.qcow2'), emmc_grow.EXT_START + MiB + 0x2000, 512)[:4], b'\x22\x11\x19\x68')
        with_maps = self.cli('save', 'b'); self.poke(2); self.cli('restore', with_maps); self.assertTrue(self.has(1))
        os.remove(self.p('out/maps.qcow2')); self.cli('restore', with_maps, fails='Add the maps again')

    def test_failure_keeps_the_unit(self):
        sid = self.cli('save', 'a'); self.poke(2); self.put('config/asbuilt.json', '{"v": 2}'); self.maps()
        self.put('out/maps_layout.json', json.dumps({'parts': [{'ebr': 5 * GiB, 'off': 6 * GiB, 'size': MiB}]}))     # attach() finds no map there
        self.cli('restore', sid, fails='maps are not visible')
        self.assertTrue(self.has(2)); self.assertEqual(self.get('config/asbuilt.json'), '{"v": 2}')
        self.assertFalse([n for n in os.listdir(self.p('out')) if n.endswith(('.old', '.new'))])

    def test_refused(self):
        self.cli('save', '  ', fails='name'); self.cli('restore', '../x', fails='does not exist'); self.cli('delete', '..', fails='does not exist')
        self.put('out/state.new', 'x'); self.cli('save', 'a', fails='still being set up'); os.remove(self.p('out/state.new'))
        sid = self.cli('save', 'a'); self.cli('rename', sid, 'b'); self.assertTrue(self.cli('list').endswith('  b'))
        if os.name != 'nt':
            s = socket.socket(socket.AF_UNIX); self.addCleanup(s.close); s.bind(self.p('out/monitor.sock')); s.listen(1)
            self.cli('save', 'c', fails='is running'); self.cli('restore', sid, fails='is running')
        self.cli('delete', sid); self.assertEqual(self.cli('list'), '')


if __name__ == '__main__': unittest.main()
