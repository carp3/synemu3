# SPDX-License-Identifier: GPL-2.0-or-later
"""The navigation's accelerometer (/dev/i2c4 0x53). NAV_Manager writes 0x0b to 0x2c (200 Hz), 0x09 to 0x31 and 8 to 0x2d, then
reads 0x32 to 0x37 about every 7 ms. It counts 2.9 mg per step, as an ADXL312 has (an ADXL345 has 3.9). The chip stands upright
in the unit: to NAV_Manager x is vertical and -z is forward. Whether x is 1 or -1 g at rest is not known."""
from i2c import RegisterChip, Value

G = 0.0029                                       # per count


class Accelerometer(RegisterChip):
    title = 'Accelerometer'
    about = 'ADXL312 type. The force on each axis, for the navigation. At rest x shows 1 g: the chip stands upright.'
    bus, addr = 5, 0x53
    regs = {0x00: 0xe5,                          # DEVID
            0x30: 0x80}                          # INT_SOURCE: DATA_READY
    values = {'x': Value(1.0, -3, 3, 'g', label='x (vertical)'), 'y': Value(0.0, -3, 3, 'g'), 'z': Value(0.0, -3, 3, 'g', label='z (backward)'), 'fail': Value(False, label='does not answer')}

    def changed(self):
        for reg, axis in (0x32, 'x'), (0x34, 'y'), (0x36, 'z'): self.put16(reg, round(self.now[axis] / G))


CHIP = Accelerometer
