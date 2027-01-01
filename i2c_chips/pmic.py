# SPDX-License-Identifier: GPL-2.0-or-later
"""The unit's power chip (TI Palmas family, /dev/i2c0 0x48): a stub. At its start SYNC reads three voltages
(0x23, 0x2b, 0x37) and switches on two small supplies (0x50/51, 0x56/57); these are plain registers here.

dvfsmgr sets the CPU voltage, which changes nothing here. RCN_ResetCause reads why the chip last switched off, once at the
start; with any bit of 0x37 set it records a power fault. To see that, for example an overheated chip:

  {"pmic": {"reset_status": "0x10"}}"""
from i2c import RegisterChip, Value

CPU_VOLTAGE, RESET_STATUS = 0x23, 0xb1
REASONS = {0: 'no fault', 16: 'overheated', 32: 'watchdog: SYNC no longer answered', 2: 'supply voltage too low', 4: 'reset by software',
           1: 'shut down by the chip\'s own measurements', 8: 'reset line (no fault to SYNC)', 64: 'power-down line (no fault to SYNC)',
           128: 'power button held (no fault to SYNC)'}


class Pmic(RegisterChip):
    title = 'Power chip'
    about = 'TI Palmas family. Why the unit last switched off, and the CPU voltage SYNC chose.'
    bus, addr = 1, 0x48
    regs = {CPU_VOLTAGE: 63}                       # 1.06 V, the OMAP5's nominal CPU voltage
    values = {'reset_status': Value(0, 0, 255, at_start=True, label='switch-off reason', choices=REASONS), 'cpu_voltage': Value(1.06, unit='V', read_only=True, label='CPU voltage')}

    def changed(self): self.mem[RESET_STATUS] = self.now['reset_status']
    def state(self): return {**self.now, 'cpu_voltage': round(0.43 + self.mem[CPU_VOLTAGE] / 100, 2)}

    def write_reg(self, reg, value):
        if reg != RESET_STATUS: super().write_reg(reg, value)


CHIP = Pmic
