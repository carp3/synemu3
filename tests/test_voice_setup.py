# SPDX-License-Identifier: GPL-2.0-or-later
"""Map and voice images on the unit's disk (tools/emmc_grow.py, tools/disk.py), with small made-up images: no firmware needed.
Needs qemu-img and qemu-io (bin/ or PATH)."""
import contextlib, io, os, shutil, struct, sys, tarfile, tempfile, time, unittest
from unittest.mock import patch
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'tools')]
import disk, emmc_grow as eg, features, setup_voice
MiB = eg.MiB


def image(tag, size=3 * MiB):
    """looks like a QNX6 image: the superblock's magic at 8 KiB, and its name to recognise it by"""
    return tag.encode().ljust(0x2000, b'.') + b'\x22\x11\x19\x68' + tag[-1:].encode() * (size - 0x2004)


@unittest.skipUnless(shutil.which(eg.tool('qemu-img')) and shutil.which(eg.tool('qemu-io')), 'no qemu-img')
class VoiceSetup(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.dir = t.name
        p = lambda f: os.path.join(self.dir, f)
        for m, names in ((eg, {'OUT': self.dir, 'BASE': p('emmc.qcow2'), 'MAPS': p('maps.qcow2'), 'STATE': p('state.qcow2'), 'LAYOUT': p('maps_layout.json')}),
                         (disk, {'OUT': self.dir, 'BASE': p('emmc.qcow2'), 'MAPS': p('maps.qcow2'), 'STATE': p('state.qcow2'), 'CFG': p('images.json')}),
                         (features, {'OUT': self.dir})):
            for k, v in names.items():
                q = patch.object(m, k, v); q.start(); self.addCleanup(q.stop)
        q = contextlib.redirect_stdout(io.StringIO()); q.__enter__(); self.addCleanup(q.__exit__, None, None, None)
        eg.run(eg.tool('qemu-img'), 'create', '-q', '-f', 'qcow2', eg.BASE, '4G')
        eg.write(eg.BASE, 0, eg.boot_sector([eg.entry(t, MiB * a, MiB) for t, a in ((177, 1), (180, 2), (181, 3))]))
        eg.run(eg.tool('qemu-img'), 'create', '-q', '-f', 'qcow2', '-b', eg.BASE, '-F', 'qcow2', eg.STATE)
        eg.write(eg.STATE, 4096 * MiB - MiB, b'DPS!'.ljust(512, b'\0'))                     # the unit's settings
        disk.new_unit(4, eg.STATE)

    def package(self, name, **images):
        with tarfile.open(os.path.join(self.dir, name), 'w:gz') as t:
            for n, b in images.items(): i = tarfile.TarInfo(n + '.img'); i.size = len(b); t.addfile(i, io.BytesIO(b))
        return os.path.join(self.dir, name)

    def chain(self):
        """[(type, start of the data)] as the unit finds the logical partitions; checks the settings on the way"""
        self.assertEqual(eg.read(eg.STATE, eg.DISK - MiB, 512)[:4], b'DPS!')
        self.assertGreaterEqual(os.path.getmtime(eg.STATE), os.path.getmtime(eg.MAPS))      # otherwise run.py drops the state
        out, off = [], eg.EXT_START
        while True:
            b = eg.read(eg.STATE, off, 512); self.assertEqual(b[510:], b'\x55\xaa')
            kind, lba = b[450], struct.unpack_from('<I', b, 454)[0]
            out.append((kind, eg.read(eg.STATE, off + lba * 512, 512).split(b'.')[0].decode('latin1') if kind != 180 else ''))
            if not b[466]: return out
            off = eg.EXT_START + struct.unpack_from('<I', b, 470)[0] * 512

    def maps(self, tag):
        d = os.path.join(self.dir, tag); os.mkdir(d)
        os.replace(self.package('1U5T-14G421-BAN.tar.gz', map_comn=image(tag + 'A'), voice_nav_1=image(tag + 'N')), os.path.join(d, '1U5T-14G421-BAN.tar.gz'))
        eg.build(eg.images(d)); eg.attach()

    def test_voice_only(self):
        setup_voice.install(self.package('5U5T-14G391-AT.tar.gz', voice_new=image('V')))
        self.assertEqual(self.chain(), [(184, 'V'), (180, '')])
        self.assertTrue(features.has_voice()); self.assertFalse(features.has_maps()); self.assertFalse(features.load()['navigation'])

    def test_with_maps(self):
        self.maps('m'); self.assertEqual(self.chain(), [(183, 'mA'), (184, 'mN'), (180, '')]); self.assertFalse(features.has_voice())
        setup_voice.install(self.package('5U5T-14G391-AT.tar.gz', voice_new=image('V')))
        self.assertEqual(self.chain(), [(183, 'mA'), (184, 'mN'), (184, 'V'), (180, '')]); self.assertTrue(features.has_maps())
        setup_voice.install(self.package('5U5T-14G391-AU.tar.gz', voice_new=image('W', 5 * MiB)))       # a newer one in its place
        self.assertEqual(self.chain(), [(183, 'mA'), (184, 'mN'), (184, 'W'), (180, '')])
        self.maps('n'); self.assertEqual(self.chain(), [(183, 'nA'), (184, 'nN'), (184, 'W'), (180, '')])   # new maps keep it
        p = eg.layout()[-1]; self.assertEqual(eg.read(eg.STATE, p['off'] + 5 * MiB - 512, 512), b'W' * 512)

    def test_interrupted(self):
        self.maps('m'); pkg = self.package('5U5T-14G391-AT.tar.gz', voice_new=image('V'))
        for _ in range(2):                                   # while it is added, and while it is replaced
            with patch.object(eg, 'copy', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): setup_voice.install(pkg)
            self.assertEqual(self.chain(), [(183, 'mA'), (184, 'mN'), (180, '')]); self.assertFalse(features.has_voice())
            setup_voice.install(pkg); self.assertEqual(self.chain()[2:], [(184, 'V'), (180, '')])

    def test_wrong_package(self):
        with self.assertRaises(eg.Problem): setup_voice.install(self.package('5U5T-14G391-AT.tar.gz', gracenotes=image('G')))
        bad = self.package('5U5T-14G391-AU.tar.gz', voice_new=os.urandom(MiB))
        with self.assertRaises(eg.Problem): setup_voice.install(bad)
        with open(bad, 'r+b') as f: f.truncate(MiB // 2)
        with self.assertRaises(eg.Problem): setup_voice.install(bad)
        self.assertFalse(os.path.exists(eg.MAPS))

    def test_find(self):
        self.assertIsNone(setup_voice.find(self.dir)); p = self.package('5U5T-14G391-AT_17.TAR.GZ', voice_new=b'x')
        self.assertEqual(setup_voice.find(self.dir), p); self.assertEqual(setup_voice.find(p), p)


if __name__ == '__main__':
    unittest.main()
