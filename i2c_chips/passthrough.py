# SPDX-License-Identifier: GPL-2.0-or-later
"""A real chip, wired to an I2C adapter of this computer (i2c_adapters.py). examples/real_chip.py is a template.

A subclass says which chip; config/i2c.json can do the same without a file, and overrides the class:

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
    adapter = 'ch341'
    adapter_options = {}
    device_addr = None

    def __init__(self, adapter=None, bus=None, addr=None, device_addr=None, **options):
        super().__init__()
        if bus is not None: self.bus = bus
        if addr is not None: self.addr = int(str(addr), 0)
        if self.bus is None or self.addr is None: raise ValueError('a real chip needs "bus" and "addr"')
        own = self.device_addr if device_addr is None else device_addr
        self.device = self.addr if own is None else int(str(own), 0)
        self.port = i2c_adapters.adapter(adapter or self.adapter, **{**self.adapter_options, **options}); self.retry_at = 0

    def call(self, f, *args):
        if time.monotonic() < self.retry_at: raise Nack
        try: return f(*args)
        except OSError as e:
            print('passthrough:', e, flush=True); self.retry_at = time.monotonic() + 1
            raise Nack from None

    def write(self, data): self.call(self.port.write, self.device, data)
    def read(self, n): return self.call(self.port.read, self.device, n)
    def stop(self): self.call(self.port.stop)


CHIP = Passthrough
