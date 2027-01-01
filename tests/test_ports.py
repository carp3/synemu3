# SPDX-License-Identifier: GPL-2.0-or-later
import os, socket, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ports

NETSTAT = """Active Internet connections (including servers)
Proto Recv-Q Send-Q  Local Address          Foreign Address        State
tcp        0      0  10.0.2.15.7000         10.0.2.2.61000         ESTABLISHED
tcp        0      0  *.7000                 *.*                    LISTEN
tcp        0      0  127.0.0.1.9000         *.*                    LISTEN
udp        0      0  *.5353                 *.*
"""
USERNET = """Hub 97 (wifi-uplink):
  Protocol[State]    FD  Source Address  Port   Dest. Address  Port RecvQ SendQ
  TCP[HOST_FORWARD]  33       127.0.0.1 18700       10.0.2.15  7000     0     0
  UDP[236 sec]       32       10.0.2.15  5353     224.0.0.251  5353     0     0
"""


class Ports(unittest.TestCase):
    def setUp(self):
        self.old, self.dir = ports.FILE, tempfile.TemporaryDirectory()
        ports.FILE = os.path.join(self.dir.name, 'ports.json')
        self.busy = socket.socket(); self.busy.bind(('127.0.0.1', 0)); self.busy.listen(1)
        self.port = self.busy.getsockname()[1]

    def tearDown(self):
        ports.FILE = self.old; self.busy.close(); self.dir.cleanup()

    def test_unit_ports(self):
        self.assertEqual([(o['port'], o['local']) for o in ports.listening(NETSTAT)], [(7000, False), (9000, True)])

    def test_active(self):
        self.assertEqual(ports.active(USERNET), [{'proto': 'tcp', 'host': 18700, 'unit': 7000}])

    def test_connected(self):
        line = 'default            10.0.2.2           UG          1        0      -  tiw_sta0'
        self.assertTrue(ports.connected(line)); self.assertFalse(ports.connected(''))

    def test_firewall(self):
        rules = ('block return in on tiw_sta0 all\npass out quick on tiw_sta0 all keep state\n'
                 'pass in on tiw_sta0 proto udp from any port = bootp to any port = bootpc label "x"\n'
                 'pass in quick on tiw_sta0 proto tcp from any to any port = ssh keep state\n'
                 'pass in on tiw_sta0 proto tcp from any to any port 5353:5354 keep state\n')
        allowed = ports.firewall('Status: Enabled for 0 days', rules)
        self.assertEqual(allowed, [('tcp', 22, 22), ('tcp', 5353, 5354)])
        self.assertTrue(ports.blocked(allowed, 'tcp', 7000)); self.assertFalse(ports.blocked(allowed, 'tcp', 5354))
        self.assertFalse(ports.blocked(ports.firewall('Status: Disabled', rules), 'tcp', 7000))

    def test_port_in_use(self):
        self.assertIn('already used', ports.problem('tcp', self.port))
        self.assertNotEqual(ports.suggest('tcp', self.port), self.port)

    def test_reserved_port_is_not_suggested(self):
        self.assertGreaterEqual(ports.suggest('tcp', 22), 8022)
        self.assertNotEqual(ports.suggest('tcp', 22, taken=[8022]), 8022)

    def test_start_leaves_busy_ports_out(self):
        free = ports.suggest('tcp', 18765)
        ports.save([{'proto': 'tcp', 'host': self.port, 'unit': 1}, {'proto': 'tcp', 'host': free, 'unit': 22}])
        self.assertEqual(ports.netdev(), f',hostfwd=tcp:127.0.0.1:{free}-10.0.2.15:22')

    def test_bad_entries(self):
        for bad in ({}, {'host': 0, 'unit': 1}, {'host': 1, 'unit': 65536}, {'host': True, 'unit': 1}, {'host': '1,x', 'unit': 1},
                    {'proto': 'unix', 'host': 1, 'unit': 1}):
            with self.assertRaises(ValueError): ports.entry(bad)


if __name__ == '__main__': unittest.main()
