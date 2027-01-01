# SPDX-License-Identifier: GPL-2.0-or-later
"""EXAMPLE: a made-up thermometer, for an app of your own in the unit.

1. Copy this file to i2c_chips/my_chip.local.py (any name; ".local.py" keeps it out of git).
2. Change it and refresh the I2C page: the chip is there, switch it on. Later changes to the file count at once.

The chip has 8-bit registers, as most have. For others, start from Chip in i2c.py (write, read, stop)."""
from i2c import RegisterChip, Value


class Thermometer(RegisterChip):
    title = 'Thermometer'                         # on the I2C page
    about = 'A made-up sensor for my app.'

    bus, addr = 1, 0x40                           # bus 1 is /dev/i2c0 in SYNC
    regs = {0x00: 0x7a}                           # registers with a fixed start value: here an ID
    values = {'celsius': Value(20, -40, 85, '°C', label='temperature')}      # start, lowest, highest: a slider on the page

    def changed(self):
        """at the start, and after every change on the page"""
        self.mem[0x01] = self.now['celsius'] & 0xff

    def write_reg(self, reg, value):
        """the app writes a register; here the ID cannot be changed"""
        if reg != 0x00: super().write_reg(reg, value)


CHIP = Thermometer
