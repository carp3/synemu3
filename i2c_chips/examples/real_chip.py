# SPDX-License-Identifier: GPL-2.0-or-later
"""EXAMPLE: a real chip on a USB adapter, for SYNC or your own app in the unit.

1. Copy this file to i2c_chips/my_sensor.local.py (any name; ".local.py" keeps it out of git).
2. Find the chip:  python3 i2c_adapters.py ch341                    (on Linux also: linux device=/dev/i2c-1)
3. Set the lines below and refresh the I2C page: the chip is there, switch it on.
   If it takes the place of a chip SYNC itself uses, restart the unit: SYNC sets its chips up only when it starts.

CHECK THE VOLTAGE FIRST: some CH341A boards put 5 V on SDA and SCL, which can destroy a 3.3 V or 1.8 V chip.
Never connect the adapter to a SYNC board. Wiring and adapters: docs/i2c.md. Not tested with real chips yet."""
from i2c_chips.passthrough import Passthrough


class MySensor(Passthrough):
    title = 'My sensor'                           # on the I2C page
    about = 'A real chip on my CH341A.'

    bus, addr = 1, 0x41                           # where the unit finds it: bus 1 is /dev/i2c0 in SYNC
    device_addr = None                            # the chip's own address, only if it is not the same

    adapter = 'ch341'                             # or 'linux'
    adapter_options = {'speed': 100}              # kHz: 20, 100, 400 or 750. For 'linux': {'device': '/dev/i2c-1'}


CHIP = MySensor
