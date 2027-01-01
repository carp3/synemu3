# SPDX-License-Identifier: GPL-2.0-or-later
"""A real chip, wired to an I2C adapter of this computer (i2c_adapters.py):

  {"passthrough": {"adapter": "ch341", "bus": 4, "addr": "0x10"}}

"bus" and "addr" are where the unit looks for it. "device_addr" is the chip's own address, if that differs. Other
options go to the adapter ("speed", "device"). For more chips, add a name: "passthrough:codec", "passthrough:gyro".
A transfer has 100 ms: at 100 kHz that is about 1000 bytes."""
import time
import i2c_adapters
from i2c import Chip, Nack


class Passthrough(Chip):
    title = 'Real chip'
    about = 'A chip on an I2C adapter of this computer.'

    def __init__(self, adapter, bus, addr, device_addr=None, **options):
        super().__init__()
        self.bus, self.addr = bus, int(str(addr), 0)
        self.device = self.addr if device_addr is None else int(str(device_addr), 0)
        self.adapter = i2c_adapters.adapter(adapter, **options); self.retry_at = 0

    def call(self, f, *args):
        if time.monotonic() < self.retry_at: raise Nack
        try: return f(*args)
        except OSError as e:
            print('passthrough:', e, flush=True); self.retry_at = time.monotonic() + 1
            raise Nack from None

    def write(self, data): self.call(self.adapter.write, self.device, data)
    def read(self, n): return self.call(self.adapter.read, self.device, n)
    def stop(self): self.call(self.adapter.stop)


CHIP = Passthrough
