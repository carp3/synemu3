# SPDX-License-Identifier: GPL-2.0-or-later
"""The unit's power chip (TI Palmas family, /dev/i2c0 0x48): a stub with the two registers SYNC uses.

dvfsmgr sets the CPU voltage, which changes nothing here. RCN_ResetCause reads why the chip last switched off, once at the
start; with any bit of 0x37 set it records a power fault. To see that, for example an overheated chip:

  {"pmic": {"reset_status": "0x10"}}"""
from i2c import RegisterChip, Value

CPU_VOLTAGE, RESET_STATUS = 0x23, 0xb1


class Pmic(RegisterChip):
    title = 'Power chip'
    about = 'Why the unit last switched off (0: no fault, 16: too hot) and the CPU voltage SYNC chose.'
    bus, addr = 1, 0x48
    regs = {CPU_VOLTAGE: 63}                       # 1.06 V, the OMAP5's nominal CPU voltage
    values = {'reset_status': Value(0, 0, 255, at_start=True, label='switch-off reason'), 'cpu_voltage': Value(1.06, unit='V', read_only=True, label='CPU voltage')}

    def changed(self): self.mem[RESET_STATUS] = self.now['reset_status']
    def state(self): return {**self.now, 'cpu_voltage': round(0.43 + self.mem[CPU_VOLTAGE] / 100, 2)}

    def write_reg(self, reg, value):
        if reg != RESET_STATUS: super().write_reg(reg, value)


CHIP = Pmic
