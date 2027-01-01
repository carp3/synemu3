# SPDX-License-Identifier: GPL-2.0-or-later
"""The navigation's gyro (ST A3G4250D, /dev/i2c1 0x68; fixed range of 245 deg/s). NAV_Manager writes 0x9f to 0x20, waits for bit 3 of STATUS (0x27) and reads
0x26 to 0x2d with the auto-increment flag (0xa6), about every 7 ms. The chip stands upright in the unit: NAV_Manager
takes -x as the car's yaw. Which way the car then turns is not known. SYNC can also take the gyro from CAN, depending on the car's
configuration. It is read all the time, also without maps."""
from i2c import RegisterChip, Value

DEGREES = 0.00875                                # per second and count


class Gyro(RegisterChip):
    title = 'Gyro'
    about = 'ST A3G4250D. How fast the car turns, for the navigation. The temperature is relative: one step less is 1 °C warmer.'
    bus, addr = 2, 0x68
    pointer_mask = 0x7f
    regs = {0x0f: 0xd3,                          # WHO_AM_I
            0x27: 0x0f}                          # STATUS: new data on all axes
    values = {'x': Value(0.0, -245, 245, 'deg/s', label='x (turning)'), 'y': Value(0.0, -245, 245, 'deg/s'), 'z': Value(0.0, -245, 245, 'deg/s'),
              'temperature': Value(0, -128, 127, 'steps'), 'fail': Value(False, label='does not answer')}

    def changed(self):
        self.mem[0x26] = self.now['temperature'] & 0xff
        for reg, axis in (0x28, 'x'), (0x2a, 'y'), (0x2c, 'z'): self.put16(reg, round(self.now[axis] / DEGREES))


CHIP = Gyro
