# I2C: simulated and real chips

I2C is a two-wire bus that connects small chips, such as sensors, to a processor. SYNC 3 has five of them. synemu3
emulates all five, and QNX's own drivers run on them unchanged.

On the web interface's **I2C** page you can change what three chips report. Chips of your own, simulated or real, are small Python files. Without any
change there, simple built-in stand-ins answer, and the unit works as always.

## Simulated chips

Switch a chip on and change its values while SYNC runs; no restart is needed. *Use at every start* keeps them.

| Chip | What you can set | What SYNC does with it |
|---|---|---|
| Gyro (ST A3G4250D) | turning speed on three axes, temperature | reads it all the time, for the navigation |
| Accelerometer (ADXL312 type) | force on three axes | reads it all the time, for the navigation |
| Power chip (TI Palmas family) | why the unit last switched off | reads it once at each start, so restart the unit to see it |

*Does not answer* makes a sensor fail, to see how SYNC copes: after one failed request it stops reading both motion
sensors until the unit restarts.

Not known yet: whether a positive gyro value is a left or a right turn, and whether the accelerometer shows 1 or -1 g at
rest. The sensors do not follow the GPS position.

## What SYNC reads and writes

The table on the I2C page has one line for each register that SYNC or an app has read or written since the unit started: the
last data, how often, and who answered (Python or the built-in stand-in). It includes chips that are only stand-ins, and
requests from before you opened the page. Use it to see whether your chip is asked, and for what. Bytes are hexadecimal, and
the register is the first byte written, as most chips expect it.

## Real chips (pass-through)

A chip on an adapter of your computer appears at an address inside the unit. **This is experimental: it has not been tested
with real chips yet.** If you try it, please tell us in an [issue](https://github.com/carp3/synemu3/issues).

### What you need

| Adapter | `adapter` | Works on |
|---|---|---|
| CH341A USB board, in I2C mode (USB ID `1a86:5512`) | `ch341` | macOS, Linux; Windows with a WinUSB driver for it |
| Anything Linux has an I2C driver for: CP2112, MCP2221A, a Raspberry Pi's own pins | `linux` | Linux |

The CH341A also needs libusb (`brew install libusb`, or `apt install libusb-1.0-0`). On Linux your user needs access to the
adapter: for a Linux bus, usually membership of the group `i2c`.

### Wiring

Connect four lines: **SDA**, **SCL**, **ground** and the chip's **supply**. SDA and SCL each need a pull-up resistor to the
chip's voltage (4.7 kOhm is usual); most ready-made sensor boards have them.

- **Check the voltage first.** Some CH341A boards drive the lines with 5 V, even when the supply is set to 3.3 V. That can
  destroy a 3.3 V or 1.8 V chip. Measure it, or use a level shifter.
- **Never connect the adapter to a SYNC board.** Its own processor drives the same lines, and a wrong command to the power
  chip can damage the board. Use a chip on a board of its own.

### Add it

1. Find the chip's address: `python3 i2c_adapters.py ch341`, or on Linux `python3 i2c_adapters.py linux device=/dev/i2c-1`.
2. Copy [i2c_chips/examples/real_chip.py](../i2c_chips/examples/real_chip.py) to `i2c_chips/my_sensor.local.py` and set the
   bus, the address and the adapter in it.
3. Refresh the **I2C** page and switch the chip on. If it takes the place of a chip SYNC itself uses, restart the unit: SYNC
   sets its chips up only when it starts.

SYNC itself uses these addresses. Take one of them to replace the simulated chip with yours; take any other for hardware
that only your own app talks to.

| Bus | In SYNC | Used by SYNC |
|---|---|---|
| 1 | `/dev/i2c0` | 0x48 |
| 2 | `/dev/i2c1` | 0x68 |
| 3 | `/dev/i2c2` | 0x15, 0x27, 0x35, 0x71 |
| 4 | `/dev/i2c3` | 0x10, 0x13, 0x18, 0x20, 0x44 |
| 5 | `/dev/i2c4` | 0x53 |

### Use it from your own app

An app in the unit opens the bus, for example `/dev/i2c0`, and uses QNX's
I2C calls (`<hw/i2c.h>`, for example `DCMD_I2C_SENDRECV`). On a real car the same app finds the chip only if it is wired to
that bus, so keep this for experiments on the emulator or on a bench unit.

### If it does not work

- **Nothing answers:** check supply, ground and that SDA and SCL are not swapped.
- **"no CH341A in I2C mode":** the board may be set to serial mode (a jumper on many boards), or another program uses it.
- **It worked, then stopped:** `out/logs/i2c.log` has the adapter's errors. The unit tries again every second.
- **A chip that needs longer than 0.1 s for an answer** looks absent to SYNC.

## Write your own simulated chip

Copy [i2c_chips/examples/simulated_chip.py](../i2c_chips/examples/simulated_chip.py) to `i2c_chips/my_chip.local.py`, change it, and
refresh the page. It appears on the I2C page with a slider for each value. Later changes to the file count at once. Files
ending in `.local.py` stay out of git.

Values can also be changed from a script: `python3 i2c.py set gyro x 12.5`. `python3 i2c.py values` lists them all.
