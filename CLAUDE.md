# CLAUDE.md: notes for coding agents working on synemu3

synemu3 runs a Ford SYNC 3 head unit (APIM, TI OMAP5432, QNX 6.6) in QEMU on macOS, Linux and Windows. The user
supplies the official firmware package; `install.sh` and `prepare.py` build everything else from it on their machine.
`README.md` is for end users. This file is for you: how the project is put together, its rules, and how to
extend it. Keep `README.md` user-facing; put developer notes here or in code comments.

## Hard rules

1. **No Ford data in the repository.** No firmware files, no copied binaries or byte ranges, no extracted
   string or data tables, no disk images, no dumps, no logs from a unit. Anything that comes from the firmware
   is produced on the user's machine from their own package, into `out/` (git-ignored).
   - A patch is written as code: file name, offset or context bytes, expected original bytes, new bytes
     (`tools/emmc_patch.py`, `tools/build_ifs.py`). It must check the original bytes and fail loudly if they
     differ.
   - If you need a table from the firmware, find it at install or run time from the user's copy (see
     `tools/oidcache.py`, which locates its table by structure) and cache it in `out/`.
   - A few numbers learned from the firmware (an offset, an OID, a CAN ID) are fine in code, with a comment
     saying where they come from.
2. **No personal data.** No VINs, no real AsBuilt files named after a VIN, no home or GPS positions (use the
   Eiffel Tower, 48.8584 / 2.2945, in examples and screenshots), no e-mail addresses, no user paths.
   `config/asbuilt.example.json` is a generic Fiesta configuration; keep it that way.
3. **Host side stays portable.** A Windows port is planned. Host tools are Python 3 standard library plus
   `qemu-img`/`qemu-io`. The renderer (`src/glhost`) is C with platform parts kept separate (`vdec_*.c`). Use no
   macOS-only commands in Python code; shell scripts are thin wrappers.
4. **License:** GPL-2.0-or-later. Every source file starts with an `SPDX-License-Identifier` line. The board model
   is derived from IDEmu's GPL part; don't copy code from the rest of IDEmu (PolyForm Noncommercial).
5. Only firmware `NU5T-14G381-AD` (SYNC 3.4.23188) and `NU5T-14G381-AE` (SYNC 3.4.26057), Europe with
   navigation, 8" display, are supported and tested (`prepare.py` `FIRMWARES`). The other screen types ("Screen types" below) were tested
   on a Mac (6.5" with AD only) and 10" portrait briefly on Windows, there with Android Auto (picture only looked at), without maps. Don't claim more in the docs.

## Layout

| Path | Role |
|---|---|
| `install.sh`, `prepare.py` | check dependencies, build QEMU and glhost, build `out/` from the firmware package |
| `start.sh`, `stop.sh`, `run.py` | run: glhost, then QEMU (`run.py`), then `vmcu.py`. `stop.sh` shuts the unit down gracefully. |
| `firstboot.py` | follows a new unit through its set-up (used by `start.sh` and `synemu.py`) |
| `features.py` | sound, Wi-Fi, navigation on/off, screen type (`config/features.json`); first-launch menu |
| `setup_voice.py` | adds SYNC's own voice control (optional) |
| `setup_navigation.py` | asks for maps and licence, adds them (`tools/emmc_grow.py`), switches navigation on |
| `synemu.py`, `hostipc.py` | the same without a shell (Windows package: `sync3-start.bat` / `sync3-stop.bat`; `app\` holds the program, `data\` is `app\out` through a junction); local endpoints: unix sockets in `out/*.sock`, on Windows TCP ports from 18450 (`SYNEMU_PORT_BASE`). Open sockets through `hostipc`, never `AF_UNIX` directly. |
| `.github/workflows/windows.yml`, `tools/package_windows.sh` | Windows package (MSYS2 UCRT64): QEMU, `glhost.exe` (freeglut, GLEW, WGL), prebuilt guest libraries, embedded Python |
| `.github/workflows/linux.yml` | Linux build check (Ubuntu): QEMU, `glhost` (freeglut, GLX, libavcodec at run time), guest libraries |
| `qemu/synemu3-qemu-11.1.2.patch` | the board model (`hw/arm/omap5-uevm.c`, Wi-Fi and sDMA in `omap5-wlan.c`, sound in `omap5-audio.c`, the Bluetooth UART in `omap5-bt.c`) plus small SD/SDHCI, xHCI, tick timer and speed fixes |
| `wilink.py`, `wifi_ap.py`, `wifi_network.py` | WL18xx Wi-Fi chip model behind QEMU's MMC3 SDIO card, virtual access points, Ethernet bridge to QEMU user networking |
| `wifi_air.py`, `wifi_station.py`, `wifi_phone.py` | stations for the unit's own access point: the local "air", a simulated phone, a real phone through a Linux adapter |
| `bluetooth.py` | the Bluetooth chip behind UART5: alone, or with a Linux adapter of the host |
| `i2c.py`, `i2c_chips/` | I2C chips in Python (`config/i2c.json`): gyro, accelerometer, power chip, a real chip passed through |
| `i2c_adapters.py` | I2C adapters of this computer (CH341A, Linux `/dev/i2c-N`), bus scan |
| `wifi_connect.py` | connect the running unit to an open virtual access point (wpa_cli, DHCP) |
| `src/shim/` | guest libraries (ARM, clang + lld; linked against empty `libc.so.3`/`libagnsT.so.1` stand-ins, so they need no firmware and can be prebuilt) |
| `src/glhost/` | host renderer: OpenGL ES calls to desktop GL, composition, frame export, touch, GPS, video decode |
| `vmcu.py` | stand-in for the vehicle micro: UART link, power, CAN signals, AsBuilt OIDs, cluster, emulated ECUs |
| `vmcu_oidmap.json` | AsBuilt OID to DE bit mapping, found by test starts (`tools/oidmap_build.py`) |
| `tools/` | QNX6 reader (`qnx6.py`), boot image unpack and patch (`ifs_patch.py`, `ucl.py`, `build_ifs.py`), eMMC patch overlay (`emmc_patch.py`), maps (`emmc_grow.py`), writing into images (`qimg.py`), AsBuilt cache (`oidcache.py`), USB stick images (`usbdisk.py`) |
| `web/` | web interface (`server.py`, standard library only); every page starts with the same top bar (`#top`), copied into each HTML file |
| `tools/fmods.py` | FMods installer and FMods Tools on the unit (Mods page) |
| `tools/disk.py` | a larger `/fs/images` (room for apps and mods), Features page and new units |
| `sh.py`, `mon.py`, `door.py` | root shell in the guest, QEMU monitor, door GPIO |
| `web/files.html`, `tools/qfiles.py`, `src/shim/files.c` | Files page: the board model's file pipe and the unit's helper `/proc/boot/synemu-files` |
| `web/terminal.html`, `web/vendor/xterm/` | Terminal page: xterm.js 6.0.0 and its fit add-on 0.11.0 (MIT, from npm, unchanged but for the source-map line) |

Disk chain: `out/ford-emmc.raw` (never written) ← `out/emmc.qcow2` (patches) ← `out/maps.qcow2` (optional,
64 GiB) ← `out/state.qcow2` (the unit's own writes; delete it for a factory reset).

## How each part is emulated

Pick the lowest layer that is still simple, in this order:

1. **Stand-in on the host (`vmcu.py`)** for anything outside the main CPU that talks to it through the vehicle
   micro (VMCU): CAN and LIN signals, power, other ECUs, diagnostics. The firmware stays unchanged and the
   protocol is the real one.
2. **Board model (QEMU patch)** for simple on-board chips that stock QNX drivers reach over registers, I²C or
   GPIO. Model the registers the driver uses, not the whole chip.
3. **Library replacement (`src/shim`)** for complex coprocessors that would take too long to model (PowerVR
   GPU, IVA-HD video, TILER, WiLink GNSS). Replace the user-space library under the same soname. `build_ifs.py`
   adds it to `/proc/boot`, which comes first in every `LD_LIBRARY_PATH` of the firmware (mods set their own, so
   `build_ifs.py` also links the names in `/usr/lib` to ours at boot). Forward the work to the host over the
   GL bridge.
4. **Binary patch** only for a check that can't be satisfied otherwise (for example, display detection over an
   unmodelled I²C path). Keep it small, checked and commented.

### GL bridge (guest libraries ↔ glhost)

- Shared memory window at guest physical `0x7e000000` (16 MiB: request half, reply half at +8 MiB), registers at
  `0x7ff00000`. The board model forwards each request to glhost over a Unix socket (`OMAP5_GLSOCK`; TCP on Windows).
- Protocol: `src/shim/gbproto.h`. Records are `GB_HDR(op, words)`; each batch starts with `GB_CLIENT(pid)`.
  Plain GL calls come from the `GB_PLAIN_CALLS` X-macro. To add a call or service: add an op in `gbproto.h`,
  encode it in the shim (`gb_call` for a reply, queued otherwise), and handle it in `glhost.c`.
- A program that draws from several threads calls `gb_contexts()` (`dlsym` in libscreen.so.1): then each EGL context has its own GL state and
  its own context on the host (`GB_CLIENT pid context`). Without the call everything is as before. Each GL window keeps its own picture
  (`GB_WINSTATE` names the window).
- The lock of the window table holds the owner's pid; a program that ended while holding it loses it to the next one.
- `eglCreateContext` refuses OpenGL ES 3 (`EGL_BAD_CONFIG`), like the unit's chip.
- glhost keeps a context, the GL objects and the window of 15 guest processes and cannot see one end. The shim reports
  it: a new process (`setup()` in `gb.c`), one that draws (every 128 swaps) and the window manager (`wt_reap()` in
  `screen.c`, which also closes the windows of crashed programs) ask for the list (`GB_CLIENTS`) and send `GB_GONE` for
  every pid that no longer exists. Never free a place just because its process is silent: Ford's own programs draw
  rarely and need their objects. "too many GL processes" in `glhost.log` means the places ran out: programs then share one
  context and draw wrong pictures. Both sides must be new: with older guest libraries the limit is as before.
- The guest is soft-float ARM: floats travel as `u32`. The firmware's libc lacks some AEABI helpers
  (`__aeabi_i2f` and others), so don't let the compiler emit them (see `aeabi.c`, `int_to_float` in `gl.c`).

### VMCU link (`vmcu.py`)

- UART3 of the board (`out/vmcu.sock`), COBS-like framing, per-port credits. Ports: 0 link, 8 power/RTC,
  24 buttons, 28 CAN signals ("CAN IL"), 33 cluster transport, 34 diagnostic transport, 38 AsBuilt OIDs,
  63 end-of-line. Read the comments at the top of `vmcu.py` before changing the link: a missing answer tears the
  link down, and some failures last until the next reboot.
- CAN signals: the unit subscribes to IDs (`0x0180xxxx | CAN ID`) and sends its own. Push at most 4 changed
  records per cycle (the unit's receive window is 8). One record per message: the unit takes each record's
  length from its CAN database.
- The unit interrupts a long frame to send an urgent short one, then sends the rest of the long one in a frame that
  starts with `0xD1`. The cut falls between code groups and interruptions nest; the pieces are joined while still
  encoded (`Deframer` in `vmcu.py`). Frames used to be dropped here (`BADSUM`, short frames): the long AsBuilt
  request among them, which broke the link and lost the power-off message. The slower the PC, the more often. With
  the joining, `BADSUM` and `incomplete frame` lines are a bug, not normal. QEMU's UART does not lose bytes
  (checked with counters). The checksum is a plain sum: the first part of a cut frame can pass for a complete one
  (`98 7e 03 | 19 01`), so `Deframer` also tries a continuation on the last complete frames, and no bad message may
  raise out of the main loop: without `vmcu.py` the unit is cut off. A shutdown also ends after 45 s of silence from the unit.
- Data frames are numbered per port (7 bits), and the unit drops every frame but the next one it expects; its
  acknowledgement (`port << 2 | 2`, even number) names that one. `Sender` in `vmcu.py` keeps what is not acknowledged and
  sends it again after 1 s. Up to v0.10 nothing was sent again: one lost frame made its port deaf until the number came
  round (two minutes on port 8), and a shutdown request in that time was ignored (the unit was cut off after 5 minutes).
  Seen on the slow Windows PC: the unit repeated a message whose acknowledgement came late, each copy was answered as a new
  one, and the burst lost a frame. `Repeats` now only acknowledges copies. `not acknowledged, sending again` in
  `vmcu.log` is harmless now and then. To reproduce: drop one port 8 frame in `send()`, then ask for a shutdown.
- `SS_SCM_IPC`, the unit's side of the link, is started once, by `launch_ComPackage.sh` in the boot image, and is
  not restarted when it exits. On some boots it was missing and the link stayed silent for good (no bytes in
  `uart1.log`). A watchdog added by `tools/build_ifs.py` starts it again until it has stayed up for 30 s.
  This works when it was missing from the start (its queued start message is still there). Killed after the link had
  come up, a new copy idles forever: whoever tells it to set the link up does so once, and neither a teardown nor a
  setup request from the VMCU side wakes it. Then only a restart of the unit helps.
- Link silent for good, `SS_SCM_IPC` gone, no crash dump, exit status 137: the QNX kernel killed it. It owns timers of
  2 and 3 ms. QNX moves the tick compare register forward by 1 ms per interrupt, so after a pause of the host all
  missed ticks came back to back and their timer events piled up. A pause of 0.2 s was enough, and a busy PC does that
  often. The QEMU patch (`target/arm/helper.c`) leaves 1 ms after every 20 overdue ticks. To reproduce:
  `OMAP5_TICK_BURST=0`, then stop and continue the QEMU process (`kill -STOP`, `kill -CONT`) a few times.
- Runtime control: `out/vmcu_set` lines (`gear R`, `speed 50`, `can 3B3 ...`), `out/vmcu_inject`. The web CAN page
  shows live traffic (`out/can_state.json`). `vmcu.py` takes these files (and `vmcu_ign`, `vmcu_door`, `vmcu_cmd`)
  with `take()`: rename to `.work`, read 0.2 s later. Read-then-delete (up to v0.5) lost lines written in between, and
  on Windows the delete failed with PermissionError while a writer had the file open, which ended `vmcu.py`.

### Wi-Fi (WL18xx)

- QEMU exposes the SDIO card on MMC3 and forwards chip accesses to `wilink.py` over `out/wifi.sock`. The stock
  QNX driver uses GPIO1 bit 15 as an active-low interrupt.
- After the driver reads the reply to command 60, the model publishes the regulatory-domain completion event.
  The driver acknowledges events through the doorbell. The model alternates the A and B mailboxes.
- The model signals hardware available when the running chip wakes through the ELP register. It handles role
  enable and disable and puts scan results in the RX FIFO with the QNX one-shot scan tag.
- The Network page writes `out/wifi-aps.json`. `wifi_ap.py` builds open and WPA2-Personal beacons from those settings
  and derives the PMK when saving a passphrase. WPA2 key exchange is not done.
- Open networks work end to end. The model answers authentication and association itself, converts the station's
  802.11 data frames to Ethernet and back, and `wifi_network.py` carries them over `out/wifi-net.sock` to a QEMU
  `stream` netdev on a hub with `-netdev user` (`run.py`; QEMU needs slirp, see `qemu/build.sh`).
  `wifi_connect.py` drives the unit's `wpa_cli` and `dhcp.client` through the shell. ICMP beyond the gateway is not
  forwarded by user networking; test with TCP.
- The unit's own access point (`ApRole`): nothing in SYNC starts one, but the firmware has `hostapd_ti18xx` and a dhcpd subnet for
  `tiw_sap0` (192.168.100.0/24), which wireless Android Auto mods use. hostapd does authentication, association and the WPA2 key
  exchange. The chip sends the beacon and probe response templates (command 12, types 13 and 14), and knows a global, a broadcast
  and one link per station (37 adds, 38 removes: the driver waits for event bit 15). A station without a link goes to the global one.
- `wilink.py` listens on `out/wifi-air.sock` (`wifi_air.py`: records of channel + 802.11 frame, not encrypted: the chip model takes off
  the CCMP header the driver leaves space for, and marks received frames of a link with a key as decrypted, flags 0x60).
  `wifi_station.py` joins with the real WPA2 key exchange. `wifi_phone.py` runs one such station per phone (same MAC) between the air
  and an interface; to test without a phone, `--interface` with a veth pair whose other end is in a network namespace.
- Real phone (2026-12-31, Ubuntu, a Galaxy S25, `bluetooth.py --adapter`, a wireless Android Auto mod): the phone pairs, joins through
  `wifi_phone.py`, and Android Auto runs with music; 10 of 10 starts had sound, with 0 to 4 s of gaps per minute. CarPlay, the
  assistant and a long session were not tried. Android Auto's own sound can stay silent when the phone starts the session again and
  again: SYNC then is in "Audio OFF", and the radio's power button brings the sound back.
- To start one by hand: copy `/etc/hostapd_ti18xx.conf`, set ssid, `ctrl_interface=/fs/tmpfs/hostapd` (or none), `wps_state=0`,
  `ht_capab=[SHORT-GI-20]` (HT40 is refused on 2.4 GHz), wpa=2 and the passphrase; `cp /lib/firmware/ti18xx/roleAp_ti18xx.bin
  /tmp/roleAp.bin`; `LD_LIBRARY_PATH` with `/fs/mp/usr/lib`; then `ifconfig tiw_sap0 192.168.100.1/24 up` and dhcpd with its lease
  file in `/fs/tmpfs`. No 5 GHz: `/tmp/tiwlan_18xx.ini` says the unit has no antenna for it, and hostapd refuses mode a.
- Measured on an i5-8365U (Ubuntu): 2.1 to 2.4 MB/s to the unit, 3 MB/s from it, 20 MB in one go without an error (3.3 to 3.7 and 4.8
  to 6.4 before packets were reported as sent 3 ms later). It also works with the unit on a virtual access point at the same time. Tests without a unit: `python3 -m unittest tests.test_wifi_ap`.
- The FW status block must carry the per-link TX thresholds (bytes 0xe0..0xe6). Left at zero, the driver lets
  every link queue zero packets and never transmits a data or management frame.
- QEMU asks the model synchronously from a vCPU, holding the BQL: while it waits, the whole unit stands still, and a
  stall of some 20 s makes the eMMC driver exit (then `/dev/hd0` is gone, nothing more can be started, "cannot
  execute" fills the console, the VMCU link never comes up). Windows needs care: `qemu_set_fd_handler()` makes the
  socket non-blocking, QEMU's `socket()` returns a C file descriptor (close it with `close()`, never `closesocket()`),
  and a refused local connection takes 2 s. Up to v0.2 all three went wrong, and Wi-Fi froze many boots there.
- The driver's interrupt and timer pulses run at priority 21. During boot the HMI (30), the eMMC driver working
  for it, and `SS_SCM_IPC` (60) keep both emulated CPUs busy, so that thread can wait more than 15 s, the driver's
  stock command timeout. It then resets the chip, often several times ("Recovery already in progress, run
  again!" in `sloginfo`), and its scan concentrator keeps a request that never completes: `wpa_state=SCANNING`,
  `wpa_cli scan` gives FAIL-BUSY, no command 7 reaches the model, and neither a later recovery nor a reconnect
  clears it. `tools/emmc_patch.py` therefore raises the timeout to 64 s. The driver sits in the UCL-compressed
  `/fs/mp/ifs/second-ifs`; the changed byte happens to be a literal in the NRV2B stream, and a second byte keeps
  the image checksum. `emmc_patch.py --update` applies new patches to an existing `emmc.qcow2` (run.py does this
  when the patch list changes) without discarding `state.qcow2`.
- Issue #6 (A22-Alex) added three more driver changes, made by the same patch (`emmc_patch.py` `wifi_driver()`,
  comments there): the worker thread at a fixed priority 21 (it took the priority of whatever woke it and could wait
  15 s at boot: "firmware started" twice in `wilink.log`, often no network; on the Mac 2 of 3 boots before, 5 of 5 good
  after), no bpf tap on an already queued packet (needed with the first), and `wait_pulse` with a 100 ms limit that
  finishes a DMA read whose end the handler let pass (Wi-Fi silent until a restart; flood pings triggered it on
  Windows). Their bytes are not literals in the NRV2B stream: `tools/nrv2b_pack.py` re-packs the two blocks to their old
  length and the result must decode to exactly the intended image. The output equals the issue's own builder byte for
  byte; the wait routine needs the exact driver file (`WIFI_DRV`, the same in AD and AE). Check the file, not the whole
  decoded second-ifs: that differs between AD and AE, and v0.8-rc2 refused AE for it.
- Tried and dropped: reporting the sDMA end of an MMC3 transfer later in `omap5-wlan.c`. The driver switches a send's
  channel off right after starting it, so a late end landed on the next receive; and with that handled, the handler
  still let ends pass under load.
- Known issue: on the Mac, flood pings (`ping -f` from the unit) hang the whole unit within two minutes, with or without
  the driver changes: both CPUs spin with interrupts masked, the VMCU link drops ("Failed to send watch dog message").
  It was the missing
  barriers (see "Speed"): on 2027-01-01 the unit hung in 3 of 6 runs without them and in none of 18 with them. Starts: 2 of 35 hung
  without (both CPUs in WFI at fc409500, no interrupts), none of 105 with them.
- A packet is reported as sent 3 ms after the model took it (`report_sent()`), as a real chip needs its time to send. The driver takes a
  packet off its send queue only after handing it over; reported at once, its memory was freed and used again too early, io-pkt crashed
  on a null pointer under load (many short connections) and the unit restarted.
- Receive: the ring takes 31 frames, not 32 (full looks empty to the driver, and Wi-Fi hung). What does not fit is dropped. Keeping it
  in a queue and refilling the ring as the driver reads gave 4 MB/s instead of 1-2, but io-pkt died after 3-10 MB (SIGSEGV at address 8
  under the driver's receive path: a NULL mbuf; `/fs/rwdata/dumps`) and SYNC rebooted the unit (Mac and Windows). Not solved.
- Connecting from the HMI: Settings › Wi-Fi › View available networks asks the supplicant to scan and lists the
  results; tapping an open network connects and runs DHCP. The network is saved and reconnects at the next boot.
  The unit then asks whether to send usage data to Ford; answer No when testing.
- `NET_WifiConnectionMgr` only scans on its own when the gear changes into park from a known gear (CAN 0x109,
  read in `WifiGearPosCB`). The value layout `vmcu.py` sends for 0x109 has not been verified, so the manager logs
  "Skip SCAN due to unknown gear pos" at boot. Scans from the HMI and the supplicant are not affected.
- Debugging: `WILINK_TRACE=1` logs register reads (it slows the model enough to cause the restarts above);
  `OMAP5_WLTRACE=1` traces SDIO in QEMU; lines `event <vector> [payload hex]` in `out/wilink_ctl` publish a
  firmware event at run time. In the guest, `wlan_cu_ti18xx -itiw_sta0` has debug menus (`r`, `l 2` for INFO
  logging to slog; `e`, `p 2001` to trigger a driver recovery).
- Logs: `out/qemu.out` and `out/logs/wilink.log`.
- The driver sends packets in groups (one SDIO transfer): all but the last are marked unpadded and 4-byte aligned, the
  last is padded so the whole group ends on a 256-byte block (`Chip.transmit` keeps `tx_offset`). Up to v0.6 the model
  padded the last packet alone, lost its place and reported packet IDs that did not exist: io-pkt crashed (issue #5).
- Known issue (before v0.8; probably what the `wait_pulse` limit above now recovers, not re-tested): killing a program
  in the middle of a fast upload sometimes left Wi-Fi dead until a restart. The driver handles its last interrupt and never unmasks it (`pidin -p io-pkt-v6-hc irqs`: mask count 1 on
  vector 0x3f7; GPIO1 IRQENABLE bit 15 clear while the line is asserted); it then sends nothing, not even its periodic
  ACX 0x3f. Not the QEMU changes of PR #4 (reverted: still stalls). Rarer with fewer interrupts: holding DATA
  interrupts about 20 ms gave no stall in 40 kills but 0.9 MB/s instead of 17 MB/s; a 5 ms gap still stalled. A
  driver race that the model's instant TX completions make likely; finding it means reading the driver. To reproduce:
  open network, a guest program that writes to a TCP socket on 10.0.2.2 as fast as it can, `slay` it after 0.5-1.5 s,
  then ping; stalls within a few tries.

### Bluetooth (`bluetooth.py`, `omap5-bt.c`)

- UART5 (0x48066000, SPI 105) carries HCI (H4) between `devc-seromap_hci-pasa` and the chip, over `out/bt.sock`. The driver resets
  the chip, asks for its ROM version (0xFE1F), sends TI's patch script (about 75 commands of group 0x3F; only a Command
  Complete counts) and then makes `/dev/serbt5`, which `BtStack` opens. It does not try again: `bluetooth.py` must be up before the unit.
- The driver sets a receive trigger of 60 bytes through TLR, which QEMU's 16550 does not have, hence our own UART. After an interrupt
  it can leave a few bytes below the trigger in the FIFO: the timeout must run for those too, or long events never complete.
- Commands SYNC gets no Command Complete for leave it waiting. An adapter's "unknown command" is passed on as done.
- At start SYNC calls the phones it knows. When one does not answer, it asks for the version of that failed connection and does
  nothing more (not even become visible) until it gets one. An adapter gives the failure the handle 0xFFFF and refuses the
  question, so `bluetooth.py` gives it the handle 0 and answers itself.
- The line also carries TI's GPS channel (type 9) and sleep bytes (0x30-0x33).
- With an adapter: Linux's HCI user channel, exclusive, so bluetoothd must be stopped. If the adapter no longer answers a reset
  (seen once on an Intel 9560 after several starts), reload `btusb`.
- On a slow computer (i5-8365U in WSL) music breaks up after some minutes, for a third of the time; with the speed changes
  of PRs #9 and #16 it had 1.4 s of gaps in 300 s. Tried without success: a line speed in the UART, and leaving out late music.
- Missing: sound of calls (the chip's PCM lines, a McBSP).

### USB (DWC3 / xHCI)

- `io-usb-otg -dhcd-omap5-xhci ioport=0x4a030000,irq=124` drives the controller; `usblauncher_otg` starts
  `devb-umass` for mass storage (rules in `/fs/mp/etc/usblauncher/rules.lua`), which mounts FAT at `/fs/usb0`.
  The board model puts QEMU's `usb_dwc3` there, interrupt SPI 92.
- Three QEMU xHCI changes (in the patch) were needed for the QNX driver:
  - `dwc3-layout`: the driver maps only 0xb00 bytes, so capability, operational, port, runtime, doorbell and
    extended-capability registers sit where the real DWC3 has them (CAPLENGTH 0x20, runtime 0x440, doorbells
    0x480, extended capabilities 0x8c0).
  - The command ring's initial cycle state comes from CRCR.RCS (QNX uses 0; QEMU assumed 1).
  - Control transfers queued one stage at a time (`xhci_ctl_stage`): the driver queues SETUP alone and waits for
    its event before queuing DATA, then STATUS.
- Plug-in: `drive_add 0 if=none,id=usbstick,format=raw,file=IMG`, then
  `device_add usb-storage,drive=usbstick,id=usbstick,removable=on,port=1`; unplug with `device_del usbstick`.
  `port=1` matters: with one free port QEMU would add a hub first. `web/server.py` does this (`/api/usb`) with an
  image from `tools/usbdisk.py` (zip to MBR + FAT32, standard library) in `out/usb/`.

### Sound (McBSP + sDMA, `omap5-audio.c`)

- The boot script starts three `io-audio` instances with `deva-ctrl-mcbsp-omap4.so`: card 0 = McBSP1 (16 kHz,
  playback and capture), card 1 = McBSP3 (48 kHz, playback and capture; media plays here, and `io-acoustic` takes the
  microphone for the assistant and calls from it), card 2 = McBSP2 (48 kHz,
  playback and capture, clock slave). The driver uses the L3 addresses 0x49022000/24000/26000.
- Each stream is a ring of fragments moved by an sDMA channel: packet sync, CEN elements per fragment, CFN
  fragments, linked to itself (`CLNK_CTRL = ch | 0x8000`), a frame interrupt per fragment. The interrupt handler
  insists that exactly one more fragment finished (CFN - CCFN), so the model finishes the next fragment only after
  the driver has written CSR. Position comes from CCFN/CCEN, which the model keeps.
- The sDMA sets a channel's IRQSTATUS bit whether or not IRQENABLE has it: QNX masks the channel there while its
  handler runs, and an interrupt raised in that window would otherwise be lost (io-audio then waits forever, the
  media player gives up on the track).
- Playback is paced by the host audio callback, capture too: the callback takes all host input into a queue at once, and
  a fragment is filled when the queue holds enough. The driver's fragments are 32 KiB (170 ms at 48 kHz), QEMU's own
  buffer holds 46 ms: read once per fragment (up to v0.8), three quarters of every recording were silence. Without host
  input a timer fills in silence. After the driver's acknowledgement (CSR) the next fragment waits half a fragment: its
  handler clears IRQSTATUS later and would lose the interrupt, and recording stopped for good. Fragment sizes differ:
  32 KiB by default, 1920 bytes (10 ms) for `io-acoustic`; test both (`waverec -f 1920`). To check: play a 1 kHz tone into QEMU's input and record in the guest with
  `waverec -a1:0 -r 48000 FILE.wav`.
- When the host takes no sound, or far too little (more than 250 ms behind), `stream_out_tick()` ends the playback
  fragments in real time and their sound is lost. Without that a stalled host stalled SYNC's player: `MM_GalService`
  queues Android Auto's music with two file descriptors per 43 ms, ran out of them after about 40 s, could not open the
  microphone and crashed. To try it, use a private PulseAudio and `kill -STOP` it: a tone must still end on time.
- `-audiodev <driver>,id=snd0` comes from `run.py` (`SYNEMU_AUDIO` overrides it; `wav,path=FILE` records what the
  unit plays, handy for checking). On Linux it tries the driver first: QEMU ends at once without a sound server. `SYNEMU_MIC=0` (`OMAP5_AUDIO_NOMIC`) gives capture silence;
  `OMAP5_AUDIO_TRACE=1` logs stream starts and stops to `out/qemu.out`.
- In the guest, `/fs/mp/usr/bin/wave -a<card>:1 FILE.wav` and `waverec -a<card>:0` (with `/lib` in
  `LD_LIBRARY_PATH`) play and record on one card.
- When playback stops, the driver polls XBUFFSTAT (McBSP + 0xb4) for "transmit buffer empty" (0x80), up to 100,000 times,
  with the lock held that the capture interrupt needs too. The register has to read 0x80 from the start: with 0, each stop
  took 0.6 s on a slow PC, and the assistant's voice in Android Auto, which comes in many pieces, was mostly silence.
- Not modelled: the codec on I²C (a register file), the McBSP FIFO and its interrupts, volume (the car's amplifier).

- QEMU's CoreAudio backend has no input; our patch adds it (`audio/coreaudio.m`, an AudioQueue, mono or as the guest asks).
  It exists only while SYNC records. Start and stop run on a serial dispatch queue: the first start waits for the user's
  answer to macOS's microphone question, which must not hold up QEMU. To check it: `waverec` on the unit (needs
  `LD_LIBRARY_PATH` with `/fs/mp/lib`), and `pmset -g assertions` shows when the Mac's microphone is in use.
- The beep at a touch is not SYNC's: it sends 0x120 = 1, then 0, and the car's radio beeps. We ignore it on
  purpose: a beep of our own was tried and sounded bad (2027-01-02). Do not use 0x120 as a sign for a tuner key either.

### Voice button (`vmcu.py` `wheel_frame()`, `/key` with `voice`)

- AsBuilt DE00 byte 1 bits 2-0 (OID 160,1) says how the steering wheel's buttons reach SYNC; `HMI_AL` ignores the other ways.
  2 = through the instrument cluster (a Fiesta): 0x2A1, decoded b0..b3 = four button numbers, b4/b5 = their state, a nibble each,
  the high one first (1 pressed, 0 released; the number stays in the release). Voice is 48 (the table is in `HMI_AL`'s memory).
  1 = directly: 0x081, one bit per button plus one "exists" bit each. We send both; only the first was tried to the end.
- `VCA_Manager` starts the recogniser (`VCA_APP`) only when `/fs/Nuance` has its data: Ford's package 5U5T-14G391 (one QNX6
  image, `voice_new.img`, 2 GB). Optional: `setup_voice.py` adds it, `prepare.py` offers it when it lies next to the firmware.
  It becomes a partition of type 184 in `out/maps.qcow2`, always the last image there, so `emmc_grow.add_voice()` can add or
  replace it without copying the maps again, and `build()` takes it along when the maps are replaced. So `maps.qcow2` can
  exist without maps: ask `features.has_maps()` / `has_voice()`. Tests: `tests/test_voice_setup.py` (made-up images).
  Voice control is ready about a minute after the start; a press before that does nothing. A second press ends the session.

### eMMC (MMC2)

- The QNX driver uses DMA only if CAPA bit 22 (SDMA) is set, and ADMA2 if HL_HWINFO bit 0 (wrapper register at
  0x480b4004) is set too. Without DMA every block goes through the data port and one guest CPU is busy for most
  of the boot. In ADMA mode the driver relies on Auto CMD23 (TRNMOD bit 3, block count in register 0), which the
  QEMU patch adds to `sdhci.c`.
- The QEMU patch also gives the card model (`sd.c`) a 256 KiB read-ahead cache (dropped on any write, reset or
  medium change) and remembers whether a card is inserted. Each block-layer call from the card model is a
  coroutine round trip in QEMU's main loop. On Windows hosts that cost kept the main loop busy most of the time,
  and the emulated CPUs waited for its lock, so the boot crawled and the HMI never appeared.

### Speed (TCG)

- QNX 6.5 uses only the old barrier instructions (CP15 c7,c10,4 and 5). QEMU ignores them by default; on Apple silicon, with one thread
  per CPU, the kernel's spin locks then leak and the unit crashes now and then (`Shutdown[1,0]`, pc fe07880c). The patch makes them
  real barriers (`target/arm/tcg/translate.c`), on x86 without the store-load part: only that costs an instruction there (`lock orl`).
- Almost all of a start is spent emulating the two ARM cores, one host thread each. More host cores don't help.
- `mc->minimum_page_bits = 12` in `omap5-uevm.c`: without it QEMU uses 1 KiB pages, and flushing one 4 KiB page of
  the guest empties the whole TLB. This alone made a start about a quarter shorter.
- System calls, aborts and exception returns don't take QEMU's global lock (`arm_cpu_do_interrupt_nobql()` in
  `target/arm/helper.c`); this holds only while the PMU has no per-EL filters, which is checked each time. Changing
  the interrupt masks (`cpsid`, `cpsie`) does not recompute the CPU's translation flags.
- QNX changes address space about 10,000 times a second, with two CONTEXTIDR writes and a TLBIASID each time. QEMU
  has no ASIDs in its TLB and emptied it on every one. `tlb_ctx_switch()` (`accel/tcg/cputlb.c`) keeps one TLB and
  one jump cache per ASID instead; flushes that arrive meanwhile are applied when it comes back.
  `arm_tlb_asid_contexts()` limits this to a CPU like ours (ARMv7, no EL2/EL3, short descriptors). TLBIMVAIS (2,000
  to 3,000 a second) no longer stops both CPUs: `tlbi_wait_others()` waits for what the exclusive section guaranteed. It
  relies on `exit_request` being cleared only in `qemu_process_cpu_events()`: check that again when updating QEMU.
  Together a fifth less time to the HMI, and a quarter less CPU time while the screens are used. How long a screen
  takes to settle after a tap (about 1 s) did not change; what limits that is not known.
- `tb_lookup_code()` (`accel/tcg/cpu-exec.c`, `tb-jmp-cache.h`) is a second level behind the jump cache, found by the
  host address of the code. QNX programs share most of their code, but each address space has its own jump cache, and
  every miss went to QEMU's global hash table: a third of the CPU threads' time with Android Auto playing music. An
  entry needs no clearing when a mapping changes, because each lookup starts from the TLB. A jump cache by physical
  address instead was slower. For the same reason invalidating a block no longer clears all jump caches.
- To compare builds, start the same copy of `out/state.qcow2` several times, in turns, on an otherwise idle PC, and
  take the time to `eglSwapBuffers 3` in `glhost.log`. Single starts differ by 10%.

### AsBuilt and region

- At every boot, `VS_DiagService` asks the VMCU for its software version, OID (210, 0), and then for the AsBuilt OIDs
  that version has (298 for 05.04.28, the newest its own table knows; 115 with no version). `vmcu.py` answers them from
  `config/asbuilt.json` via `vmcu_oidmap.json`.
- `vmcu_oidmap.json` comes from test starts: the OIDs are answered with patterns and `/fs/rwdata/DE_BYTES.xml` shows what
  VS_DiagService made of them. `tools/oidmap_build.py` explains how and builds the file. Without a place an OID is answered 0,
  which switches features on or off (a Climate tab appeared). Up to v0.13 a table decoded from a VMCU firmware did part of this; it was
  removed on 2026-12-26. Don't add data from VMCU firmware again.
- After a change, start with the normal AsBuilt and compare DE_BYTES.xml with `asbuilt.de_bytes()`: they must be equal except for
  `asbuilt.NO_MODULE`.
- SET_RTC on port 8 (0x09, u32 little-endian Unix seconds) sets the clock that `vmcu.py` also sends as the car's clock.
- `SS_SetRegion` decides REGION, COUNTRY and NAVIGATION before the link is up. It reads a raw cache block at
  `/dev/hd0` end − `0xFF400`. On a real unit the firmware keeps that block filled; in the emulator nothing
  writes it (open question why). So `run.py` fills it with `tools/oidcache.py` before each boot. Without that, the
  unit starts as NA without navigation.

## Working with a running unit

- `./start.sh`, `./stop.sh` (graceful, saves state), `./stop.sh --hard`. A new `state.qcow2` gave a black
  first boot (the HMI drew two frames and stopped): the "always refresh AsBuilt" patch kept VS_DiagService from
  publishing its calibration service after the first-boot DE refresh; see the patch after it in `tools/emmc_patch.py`.
  run.py marks a new unit with `out/state.new`; `firstboot.py setup` waits until the HMI has drawn its third frame
  (`eglSwapBuffers 3` in glhost.log; a black boot stops at 2), the link is up and the AsBuilt has been answered. If
  that never happens, start.sh / synemu.py start over with a clean unit; after three tries it is left off and new,
  never half set up. `firstboot.py settle` removes the marker once the unit has stayed ready for a while, vmcu.py does
  at a clean power-off; a hard stop before that discards `state.qcow2`. Up to v0.3 the set-up ended with an automatic
  restart. `SYNEMU_NO_FIRSTBOOT=1` skips all this. `out/setup_status` is shown in the web interface.
- Root shell: `python3 sh.py 'cmd' ...` (UART4). The web Terminal page uses the same port (`Term` in
  `web/server.py`): while a Terminal page is open, sh.py gets "connection refused" (QEMU serves one client); it lets
  go 30 s after the page closes. To type into the same shell yourself while a page is open: `POST /api/term/input`
  (body = keys, header `X-Synemu: term`, `\r` ends a line) and read with `GET /api/term?after=N` (base64). `fmods.guest()` takes the port from it (`fmods.HOOK`). The other shell, on
  `/dev/ser1` (`out/shell.sock`), is no use for typing: `Receiver_DAB_DDS_Client` reads that port as well and gets
  most keys. `/dev/ser3` (the Ford console) is every boot program's stdin. Commands in `/fs/mp/bin` need
  `export PATH=$PATH:/fs/mp/bin:/fs/mp/usr/bin`. Logs inside the unit: `sloginfo`.
- Don't run `dd` with `skip` beyond 4 GiB on `/dev/hd0` in the guest: it reads through the whole disk and blocks
  the shell. Read the disk from the host instead (`qemu-img convert` with a `json:` raw offset; add `-U` while
  QEMU runs).
- A start on Windows can stand almost idle between the first shell prompt and the first message on the car link. It
  waits for its disk: while something else uses the PC's hard disk (unpacking, a scan), that message comes after 70 to
  100 s instead of 20 (reproduced by copying big files next to it). That needs patience, not a restart. Once nothing at
  all happened for 15 minutes, and then it went on (cause not known). For that `run_watched()` in `run.py` follows
  QEMU's CPU time and bytes read until that message. If both stand still for a minute, it appends the unit's registers
  and interrupt counts to `out/logs/stalled-start.log` and starts QEMU again; `vmcu.py` then connects again. To test
  it, send the monitor `stop` a few seconds after the start.
- Speed on the Windows test PC (i7-3632QM, 2012) against an M5 Pro Mac: per operation QEMU is 2.4x (translated code)
  to 6-7x (its C helpers) slower there, about the CPU gap; nothing Windows-specific. But an idle unit has a fixed load
  every real second (1 ms tick, about 8,000 context switches, the VMCU link, the HMI; about 62 % of one Mac core). On
  the PC that needs more than the 2 emulated CPUs can get, so the guest never goes idle: priority-10 programs starve
  (`RCN_DiagnosticsAgent`), `NAV_LocationService` piles up hundreds of threads waiting for it (clears by itself), and
  everything looks 25-35x slower in `pidin times`. The PC's hard disk is not the cause (about 1 % busy). Halving that
  fixed load would be the lever. Profiles show the same hot functions on both hosts (BQL
  waits about 15 %). Each QNX context switch writes CONTEXTIDR twice and does a TLBIASID: in QEMU three full TLB
  flushes plus a jump-cache wipe, about 24,000 flushes a second, roughly 30 % of vCPU time.
  Since then the TLB is kept per ASID ("Speed (TCG)" above): the two CPUs of an idle unit went from 148 % to 118 % of a
  host CPU on an Ubuntu PC. Not measured on this Windows PC.
- QEMU must end by its own `quit` (or SIGTERM on macOS): killed, it loses qcow2 metadata it holds in memory, and the unit
  finds "Corrupted file system" at the next start. The monitor serves one client at a time, so a tool that keeps it open
  blocks the power-off. `synemu.py` `quit_qemu()` tries for 20 s before it kills.
- QEMU monitor: `python3 mon.py "info registers"`. Trace events (for example `trace-event sdcard_read_block on`)
  print to `out/qemu.out`, and show which disk offsets the guest really reads. Guest debugging:
  `python3 mon.py "gdbserver tcp::1234"`.
- Screen: `touch out/glctl/glshot.req` makes glhost write `out/glctl/glshot.ppm` (800×480 RGB). Touch: send
  `"110 X Y"` (down), `"111 X Y"` (move) and `"112 X Y"` (up) as datagrams to `out/glctl/input.sock`. GPS: `out/glctl/gps.json`.
- A finger on the PC's touch screen (Linux): under Xwayland (GNOME 50) the window gets neither clicks nor touch events for
  it, only raw XInput2 events reach the root window. `poll_touch()` in `glhost.c` turns those into touches when its
  window is on top there. A real X server makes clicks of touches; nothing is done there.
- WSL (`docs/windows-wsl.md`): Mesa 26.0 on Ubuntu 26.04 picks llvmpipe; `glhost.sh` sets `GALLIUM_DRIVER=d3d12` when `/dev/dxg` and
  `/usr/lib/wsl/lib/libd3d12.so` exist. On an i5-8365U `glhost` then used 6 to 7 % of a CPU instead of 50 to 53 % while the
  tabs of the HMI were tapped (two runs each); start time, touch delay and an idle unit did not differ clearly.
- Logs: `out/logs/console.log` (unit console), `glhost.log`, `vmcu.log`, `uart1.log` (raw VMCU bytes).
- Process-matching commands (`pkill -f`) must not contain the literal script names of the emulator in their
  own command line, or they match the shell running them. Use the patterns in `stop.sh`.
- Don't accept the HMI's "turn on features / connectivity" dialog when testing; "Ask Me Later" is fine.
- A tap is a down and an up. If the up never arrives (for example `111` sent where `112` was meant), the HMI keeps
  the button pressed: it highlights, but no page opens and later taps are ignored until a real release.
- HMI debug log: Qt's own messages (view loading, state machine, QML warnings) are off by default. Point
  `Launch22` in `ss_launch_config.cfg` (after `mount -uw /fs/mp`) at a script in `/fs/rwdata` that sets
  `QT_LOGGING_RULES="*.debug=true"` and execs `/fs/mp/fordhmi/bin/fordhmi` with output to `/fs/tmpfs`. Restore the
  file afterwards: the change lives in `state.qcow2`.
- After writing to `/fs/mp` in the guest, `sync` and stop with `./stop.sh` (graceful). A `--hard` stop soon after
  can leave the file with its size but no content. If `ss_launch_config.cfg` is hit, the screen stays black and
  nothing from the launcher (HMI, Wi-Fi manager) starts. Copy the file back from `out/emmc.qcow2` (patched copy)
  through the shell.
- `ls`, `grep` and most tools live in `/fs/mp/bin`, not `/bin`; a missing `/bin/ls` is normal.

### Files page (file pipe)

- A byte stream between the web server and `/proc/boot/synemu-files` (`src/shim/files.c`, started by the boot script at
  priority 15). The board model (`fp_init` in the QEMU patch) has registers at `0x7ff01000` and a 512 KiB RAM window at
  `0x7ff80000` (both in the top MiB of the unused shim window), and a `-chardev socket,id=files` (`out/files.sock`; TCP
  on Windows). Host bytes collect in a 4 MiB ring from QEMU's main loop; nothing blocks a vCPU. The helper polls: every
  millisecond for two seconds after a request, then ten times a second.
- Protocol and operations: top of `files.c`; host side `tools/qfiles.py` (`Client`, also a command line). Reads and
  writes go in 256 KiB pieces, four in flight. On a Mac: 100 MB/s up, 40 MB/s down. (The serial shell managed
  9 KB/s, and lost bytes at higher baud rates.)
- Op 9 (helper version 2) is the meter in the Unit page's top bar (`/api/load`): what the kernel's idle threads (process 1, threads 1 and 2) ran
  and the free memory (the size of `/proc`). It does not wake the helper's fast polling: that alone would be load. An older helper answers
  "not supported", and the page shows no meter. `hostload.py` adds the computer's side: QEMU's CPU time and the free memory (tried on
  macOS and Windows, not on Linux; on Windows `pids.json` names run.py, QEMU is its child).
- Port forwarding (`ports.py`, `/api/ports`, Network page): QEMU's `hostfwd` on `wifi-uplink`, 127.0.0.1 only; run.py passes the saved ones
  whose port is free (QEMU does not start with a busy one), the web server changes them through the monitor. Helper op 10 runs the unit's
  netstat and pfctl, four fixed commands. SYNC turns its firewall (`pf-tiw_sta0.conf`) on when Wi-Fi is connected on its screen, not with
  `wifi_connect.py`: test through the screen.
- QEMU serves one connection: while the web server runs, `qfiles.py` gets "connection refused". When the client
  connects again, the device's generation counter changes and the helper drops half a request.
- `synemu-files` is an executable built like the guest libraries: its own `_start` calls `_init_libc` like the
  firmware's programs, and it links against a `libc.so.3` stand-in that names the functions it calls (`build.sh`).
  Struct offsets (QNX `stat`: size at 8, mtime at 32, mode at 44; `dirent` name at 20) were checked against `ls`.
- In the Windows build (MSYS2) bash rewrote `--dynamic-linker=/usr/lib/ldqnx.so.2` into a Windows path, so QNX could not
  start the helper (v0.5 on Windows: no Files page, the Mods check fell back to the slow shell). `build.sh` now keeps the
  argument (`MSYS2_ARG_CONV_EXCL`) and fails if the loader path is wrong. Any `/path` argument to a native tool there
  needs the same care.
- Creating a file in read-only `/fs/mp` fails with "No such file", not "Read-only"; `server.py` flags it so the page
  offers `mount -uw /fs/mp` (through the shell).

### Gamepad (`synemu-pad`)

- FMods games read gamepads only: FMods Tools runs its own HID server (`/fs/rwdata/dev/my-hid`, `io-hid` with
  `devh-usb.so`), and its `libSDL3input.so.1` knows pads from SDL's controller database (USB vendor and product ID).
  Need for Speed: Underground 2 opens an SDL gamepad and has no keyboard path.
- `hw/usb/dev-synemu-pad.c` in the QEMU patch is a full-speed HID pad that says it is a Logitech Dual Action
  (046d:c216): 7-byte reports (X, Y, Z, Rz, hat and 12 buttons, a vendor byte), the device's own report descriptor.
  SDL maps it as b0 X, b1 A, b2 B, b3 Y, b4 LB, b5 RB, b6 LT, b7 RT, b8 Back, b9 Start, b10/b11 stick clicks, hat =
  D-pad, a0/a1 left stick, a2/a3 right stick. Its state comes over `-chardev socket,id=pad` (`out/pad.sock`): frames of
  0xA5 plus the 7 bytes; when the connection closes, every key is released.
- The board's DWC3 has one physical USB port (`p2=1`, `p3=1`; a third xHCI port register would land on the runtime
  registers at 0x440). The pad is plugged only while the Unit page's "Keyboard -> gamepad" is on (`/api/pad`
  `{"plug": ...}`): SYNC shows "This USB device is not supported" for it, and up to v0.5 run.py plugged it at every
  start. `run.py` writes `out/pad_ok` (this QEMU has it: `-device help`); `web/server.py` unplugs it for the stick and
  plugs it back at eject if it is on. A hub would put the stick behind a 12 Mbit/s port.
- Key mapping: `PAD_KEYS` in `web/index.html` (`KeyboardEvent.code`); the card's legend is generated from it.

### Opaque windows

- glhost blends every GL window above the lowest one by its pixels' alpha (premultiplied, like Screen). A window that is
  opaque on a real unit (Screen format RGBX8888, or transparency NONE) must not be: Need for Speed (a Direct3D port)
  leaves junk alpha, and the HMI showed through. The shim sends bit 8 of the global alpha in `GB_SWAP` for those, and
  glhost then uses only the window's own alpha. `glhost.log` marks them "opaque".

### Park aids (Unit page card, `vmcu.py` `car_park()`, reverse camera)

- Signal layouts are from the public Ford DBC (commaai/opendbc `ford_lincoln_base_pt.dbc`); its IDs match what
  VS_CANShadow subscribes to: 0x3AA front/side sensors, chimes and `PrkAidMsgTxt_D_Rq`, 0x3AB rear/side sensors,
  0x3A6/0x3A7 cross traffic, 0x202 GearRvrse_D_Actl. `out/vmcu_set` lines: `gear R`,
  `park fl 3`, `park cta_l 2`, `park clear`. Sensors are sent in any gear.
- Gear: with AsBuilt Reverse Gear = Legacy (DE05) VS_CANShadow takes it from 0x109 record byte 1 bits 0-1 and passes
  GearInfo 0 / 1 / 17 / 18 to SS_RVC; 1 is reverse. 2 and 3 made the unit's gear position flap, so P, N, D send 0.
- 0x3B3 (ignition) must be sent byte-reversed like every record; up to v0.5 it was not, the unit read Ignition_Status 0
  and PASA_HMI_IF dropped the park sensors ("received before ignition run").
- `PrkAidMsgTxt_D_Rq` 0 means All_Park_Sensors_Off: the HMI then hides the distance display. 1 rear, 2 front, 5 both.
- Reverse camera, the real path:
  - `/apps/SS_RVC` (started by sys_manager) is the camera driver. It exits at once unless ISS_CLKSTAT (0x52000088) shows
    the clocks running (`run.py` SETBITS).
  - It talks to an ADV7281 video decoder on I2C4 @0x20 and polls its lock status: Status 1 (0x10) needs IN_LOCK |
    FSC_LOCK and Status 3 (0x13) 0x60 (`OMAP5_I2C_PRESET`; preset registers are read-only in the board model, since
    SS_RVC's setup writes would clear them). Without lock: DTC, "Camera is unavailable, please contact your dealership".
  - SS_RVC creates a Screen window (UYVY, one 720x1900 buffer, source 720x480), takes the buffer's physical address
    (`mem_offset64`) and programs the ISS CSI2-A context 0 with it (ping = pong, line offset 1440) and a line-number
    interrupt. The shim gives UYVY/YUY2 buffers physically contiguous memory (`MAP_PHYS | MAP_ANON`).
  - The board model's ISS CSI2-A receiver (`iss_tick` in the QEMU patch) writes frames from `OMAP5_CAMERA`
    (`out/camera.uyvy`, made by `tools/camera.py` from `media/reverse-camera.*` with ffmpeg, else a test pattern) to
    that address while the receiver and context 0 are on, and raises CTX0 -> CSI2A -> ISS HL_IRQSTATUS_5 bit 4 -> GIC
    SPI 24 (SS_RVC logs "Line count trigger" for each frame).
  - SS_RVC posts the window once; the display scans the buffer. The shim's `live_scan` thread stands in for that and
    sends the window to glhost whenever its pixels change.
  - SS_PLM stacks it: camera window z 75 under the HMI's transparent camera screen (z 100: text, zoom, distance
    display, CTA icons). glhost composes GL and raster windows in one z-ordered pass, and the window manager's
    visibility / z changes of other processes' windows reach it at once (`GB_WINSTATE`): the HMI's overlay is shown
    again without redrawing.
  - The display type matters: `disp_rsrmgr` reports what `tools/build_ifs.py` patches in (`features.py` `SCREENS`). With 9 (SDM10_JDI, up to
    v0.5) SS_RVC laid the picture out for a 1280x800 panel; 8 (SDM8_SHARP) is the 8" 800x480 one.
- AsBuilt: Cross-Traffic Alert is OID (0xA0, 120), DE01 byte 7 bit 2. VS_DiagService disables AsBuilt fields by VMCU software
  version (`g_VS_VMCU_MAP_DETAILS`, "Vector_VMCU_05.xx.yy"). The version is OID (210, 0) on port 38, asked at boot (with (0x5a, 0)
  and (0x32, 2)); answered with one zero byte (as up to v0.5), 189 fields were disabled, CTA among them. `vmcu.py` answers it with a
  64-byte string (`VMCU_VERSION`), the newest in that table.
- `asbuilt.NO_MODULE`: AsBuilt OIDs answered 0 whatever the AsBuilt says: 202 (Active Park Assist: without an APA module
  SYNC turns the camera off) and 127 (reverse gear source: only Legacy, 0x109, is emulated).
- CTA on screen is not done: the web page has no CTA buttons (`park cta_l` / `cta_r` lines still work).
- Sensor zones: zone 1 is the closest. SYNC turns zones into bars per sensor (hmirvc `ParkDistanceControl.qml`, CGEA
  1.3): centre and corner sensors red 1, yellow 2-3, green 4+ (rear centre: more green bars up to 11; 12 draws no bar); side sensors
  red 1-4, yellow 5-8, green 9-13. The web card sends per-sensor values (`ZONE` in `web/index.html`).
- Guide lines and zoom come from the camera module on these cars (SYNC passes a steering angle only to a digital
  camera; it decodes the camera's zoom and line state from 0x303: byte 5 bits 0-2 zoom, 3-4 path lines, byte 4 bits 2-3
  fixed lines, bytes as sent). Not emulated.

### Instrument cluster view (Unit page)

- SYNC's cluster messages arrive on VMCU port 33 (`vmcu.py` `cluster_tp()` logs them to `out/cluster.jsonl`).
  `web/server.py` `cluster_decode()` turns them into `nav`, `media` and `phone` state for `/api/cluster`; the message
  layouts are in its comment. They were learned by capturing a route and USB playback on a unit with maps. The turn
  direction byte (0..255, counter-clockwise from straight on: 0x40 left, 0xc0 right) and the distance (unit 06 = 5 yd
  steps, 04 = 5 m steps) were checked against the unit's own screen; 01 (tenths of a km) and other values are not. Phone layouts are not checked (no phone).
- `web/index.html` `ipcDraw()` draws a 480x272 SVG in the Fiesta cluster's grid (header, 416x178 main area, bottom
  bar): monochrome, own arrow and icons. The chime is synthesised (Web Audio). Don't use images, fonts or sounds from
  a cluster's firmware, not even at run time: this view must stay our own work.
- The compass frame APIMGPS_Data_Nav_2 (CAN 0x463) is never sent, even with speed and heading working (0x464 carries
  them). What makes VS_CANShadow send it is not known.
- GPS speed and heading: glhost derives them from position changes (a step faster than 100 m/s is a jump, 3 s
  without a change is standing still) and sends them as floats; `agnss.c` writes TI's velocity block (DWARF of the
  original library) and the NMEA RMC fields.
- Testing guidance needs a unit with real maps, then a destination in the HMI and positions written along the route.
- Units and outside temperature (`vmcu.py` `SETTINGS`, saved in `out/car_settings.json`): SYNC does not own distance
  and temperature units. Its General Settings sends a request (CAN-IL signals 0x07A, 0x07B, value 3 for either choice;
  tapping the option already selected sends nothing) and shows what the cluster reports in 0x2FD and 0x430; `vmcu.py`
  flips the unit on each request. Time format and language in 0x2FD stay 0 (invalid): SYNC keeps its own. Outside
  temperature: 0x3B3 byte 4 (x 0.5 - 40 deg C) with the valid bit, byte 6 bit 0 (SYNC's BodyInformation_3 decoder,
  0x14ba28); the opendbc DBC has it in 0x41A, which this SYNC doesn't read.
- Known issue: twice in some ten boots (v0.6.1 code too) SYNC resent one port 34 open four times, 0.12 s apart, although
  `vmcu.py` acknowledged each like any other, then tore the link down (reason 2) for good. Logs and analysis not done.

### Android Auto (Unit page Phone card)

- `qemu/build.sh` builds QEMU with libusb when `pkg-config` finds it (`install.sh` asks for it and rebuilds a QEMU without
  `usb-host`; up to v0.18 it did neither); `run.py` writes `out/usbhost_ok`. `web/server.py`
  lists host devices from the monitor's `info usbhost` (phones: known vendor IDs; Apple left out) and plugs one with
  `device_add usb-host,hostbus=B,hostport=P,id=phone,port=1`: by port, not ID, because the phone comes back with other IDs.
  On macOS QEMU prints `libusb_kernel_driver_active: -5` and carries on; check `info qtree` instead.
- The phone is gone for about 0.5 s when it switches to accessory mode; QEMU scans the ports every 2 s. On Linux nothing
  failed on the old handle (`/proc/<qemu>/fd`: `/dev/bus/usb/... (deleted)`), so SYNC kept the phone in its old mode
  and Android Auto never started; Disconnect and Connect did not help ("This is same device ... which got device error"
  from `MM_GalService`). `usb_host_auto_check()` in the QEMU patch now closes the handle when the device on that port
  has another address, and opens the new one on a later scan.
- Windows: two drivers were in the way. In file transfer mode the MTP driver (`WUDFWpdMtp`) holds the phone: libusb opens it,
  but every control transfer fails (`LIBUSB_ERROR_NOT_FOUND`), so SYNC's accessory request never arrived. And Windows has
  no driver for the phone in accessory mode (18d1:2d00, or interface 0 of 2d01). `tools/phone_driver.py` assigns WinUSB from
  Windows' own `winusb.inf` to both, by hardware ID (its names are translated) and after setting the device class (only
  drivers of the device's class are offered). `phone_connect()` calls it before `device_add`; needs administrator rights.
  The normal mode's device is then uninstalled, so the MTP driver returns at the next plug-in. A phone still in accessory mode is refused:
  WinUSB cannot reset it, and SYNC dropped its old session within milliseconds. Tested with a OnePlus 12 and a Pixel 6 Pro.
- UsbDk 1.0.22 (2020), the other way, took a webcam and a card reader over but refused a Pixel 6 Pro ("Redirector startup
  failed", Windows 11 26H2). The QEMU patch still asks libusb for UsbDk (`LIBUSB_OPTION_USE_USBDK`). With it, `info usbhost`
  opens each device to read its name, which takes it from Windows for a moment: the Phone card lists only on its refresh button.
- With UsbDk installed QEMU prefers it to WinUSB, and `info usbhost` hung for half a minute with a phone plugged in: `usbdk()` in
  `web/server.py` refuses then. Only devices that look like a phone get another driver (`android`, `PHONE_DRIVERS`).
  v0.18 refused phones with Samsung's own driver (`dg_ssudbus`); since v0.18.1 they are accepted (a user confirmed it with a Samsung phone).
- The Windows package has no `python312._pth`, so its Python also searches the folders of an installed Python 3.12 (registry);
  another 3.12.x there crashed `import ctypes`. `python/sitecustomize.py` (package_windows.sh) removes them.
- SYNC's `usblauncher_otg` sends every USB device that is not on its `AOA` blacklist (`rules_otg.lua`: Apple, SanDisk,
  Kingston, hubs) the Android accessory request. The phone drops off, comes back as 18d1:2d00..2d05 on the same port,
  and `MM_GalService` runs Android Auto (video through `mm-renderer`, our H.264 decoder). The Android Auto tile in Settings
  appears once a phone has connected; no AsBuilt change was needed.
- Touch: on the car the touch chip's driver (`devi-synaptics-controller` for SDM8_SHARP, started by `disp_rsrmgr`;
  `devi-atmel-mxt`, `devi-cypress-s3` for other panels) sends every touch to the POSIX queue `/HMI_SERVICE` (40 bytes,
  layout in `screen.c` `touch_to_hmi`). HMI_AL reads it, drives the HMI with it and passes it to the projection
  (`ProjectionTouchReq` -> `MM_ProjectionService` -> `MM_GalService`, which reads no Screen events). So the shim sends a
  stroke that starts on the HMI's window (`HMI_*`) only to that queue, and Screen events only to other windows (FMods
  games). Sent both ways, buttons were pressed twice and stayed pressed.
  Since then every touch goes to the queue, as on the car, with the finger's number in byte 32; only the first finger's strokes also become
  Screen events, for a program's own window (synkit3, Qt and FMods programs read those).
- Sound from the phone was heard on Linux (a Galaxy S25). The assistant hears the host's microphone since PR #8 (see
  "Sound": capture used to be three quarters silence; and `vmcu.py`'s audio head unit hands the sound back afterwards).
  The host microphone is in use only while SYNC records: at idle no sDMA channel reads a McBSP receive register (checked
  after boot, 2026-12-23).
- `MM_GalService` gives the assistant's voice (16 kHz) a buffer of 1 to 2 fragments of 40 ms and all other sound 7 to 8,
  and after every gap it fills that buffer with silence. Under emulation the voice came in dozens of pieces.
  `emmc_patch.py` gives both the larger buffer (same file in NU5T-14G381-AD and -AE); the voice starts 0.25 s later.
- Under Xwayland, glhost's "window on top" test for raw touches sees only X windows: a native Wayland window over the
  emulator does not stop a touch on it from reaching the unit.

### FMods (`tools/fmods.py`, Mods page)

- No FMods file is in the repository: the user picks the zips from syncdb.fmods.net. The FMods Installer zip must have
  the published MD5 (`DAEMON_MD5`); only `usb_installer.sh` from its `SyncMyRide/DAEMON.tar.gz` is used. FMods Tools is
  not pinned (it gets updates); it must have `SyncMyMod/autoinstall.sh` with `MODNAME="FMODS_TOOLS..."`.
- The package's own route (jailbreak, then the updater runs `post_script.sh`) is not needed: the daemon goes straight
  to `/fs/mp/scripts/usb_installer.sh` through the root shell (`printf` with octal escapes), and `# DC_USB_INSTALLER`
  plus `/fs/mp/scripts/usb_installer.sh &` are appended to `/fs/mp/scripts/startup_gf.sh`, like `post_script.sh` does.
  The unit's `printf` uses only its first argument: write each line with its own `echo`.
- The daemon polls for `/pps/qnx/mount/umass0` and runs `/fs/usb0/SyncMyMod/autoinstall.sh` once per stick. Our USB
  stick triggers it within seconds. FMods Tools then waits for the stick to go and asks the PowerManager to reboot
  (`instutility`, through `libNS_MessageCenter`); the unit sends the VMCU SET_PM_STATE(8), and `vmcu.py` power-cycles
  it: QEMU quits and a detached helper starts the emulator again once `vmcu.py` has ended (`restart_later`).
- Whether the daemon runs: the line after its start line in `startup_gf.sh` writes its process ID to
  `/fs/tmpfs/usb_installer.pid` (`fmods.PIDF`), and the check looks in `/proc`. `pidin ar` took 1-2 minutes on the
  slow Windows PC, longer than the checks waited, and the install gave up although the daemon ran.
- `Forensics: Failed IPC message send, code 13: Permission denied` on the console is stock boot noise (also on units
  without FMods).
- `web/server.py` `mods_install()` runs only with the car link up (the restarts must power off gracefully: a hard stop
  soon after writing `/fs/mp` can lose the file) and not while a new unit is settling.
- The Mods page asks what is installed through the Files helper (`fmods.installed_files`: a few small files and
  `/proc/<pid>`, milliseconds), and only falls back to the shell when the helper does not answer. Through the shell
  that check took minutes on the slow PC, and while a Terminal page held the port it never ran: the page then said
  the unit was not running although it was.
- The shell check runs `pidin ar` only when the daemon is there without its PID line (installed by an older synemu3).
  Run on every check, it took more than the 4-minute limit on the slow PC, so a unit without FMods never got an answer
  and the Mods page kept its Install button off (v0.4).
- One shell client at a time (`fmods.SHELL`): the unit runs every command it was sent, also those of a client that gave
  up waiting. On the slow Windows PC overlapping status checks piled up in the shell and each took minutes.

### Room for apps and mods (`tools/disk.py`)

- The stock `/fs/images` (1008 MiB, primary partition type 180) is full after FMods Tools (`fmods_apps_data`). The boot
  image mounts `/dev/hd0t180` on `/fs/images` itself, so a larger one is a logical partition of type 180 at the end of
  the 64 GiB disk (before the DPS, the last MiB), and the stock entry is retired (type 0x7f). Only `state.qcow2` is
  written; `out/images.json` lists the sectors written outside the partition (MBR, EBRs) so `relayout()` can put them
  back. The maps (`emmc_grow.py`) come first in the EBR chain, ours is linked from the last map EBR (or is the only EBR,
  at 4 GiB); `emmc_grow.attach()` calls `relayout()` and `build()` keeps the maps below it (`disk.limit()`).
- New unit: `run.py` formats it before the first start (`features.images_gb()`, asked at first launch, default 8).
  Unit in use (Features page, `disk_grow` in `web/server.py`): graceful shutdown, `stage()` adds it as type 186, the
  unit starts and copies `/fs/images` onto it (`copy_commands`; FMods' `devb-loopback` of `virtual_usb.img` keeps that
  file open, so those drivers are ended first), shutdown, `switch()`, start. On a failure the stock table comes back
  (`cancel`). One grow, from the stock size only. The copy's output goes to `out/logs/disk.log`.
- `qnx6.make()` writes filesystems over 2 GiB with a two-level bitmap tree and several inode-table pointer blocks in
  the superblock root (one block holds 256 pointers). `chkqnx6fs` on a mounted filesystem only says "potentially
  unstable"; check an unmounted one (on the slow Windows PC it never finished, so the grow checks by mounting).
  `qemu-io` writes at most 2 GiB per command. QNX `wc` pads its numbers.

### Screen types (`features.py` `SCREENS`)

- One choice sets three things at the next start, and all three have to agree:
  - the panel number `disp_rsrmgr` reports (index in its type-name table; 8 SDM8_SHARP, 7 SDM6_SHARP, 9 SDM10_JDI, 10
    SDM10_JDI_PORTRAIT), `graphics_l.conf` or `graphics_p.conf`, and the camera layout that follows (`tools/build_ifs.py`);
  - the size of the emulated display: `build_ifs.py` writes it behind a marker in `libscreen.so.1` (`synemu_panel` in `scr.h`),
    so the prebuilt libraries of the Windows package work for every size;
  - AsBuilt (`web/asbuilt.py` `de_bytes()`, not saved): Visual Design Variants (DE02 byte 2, line 7D0-03-01), Brand (DE00 byte 5
    bits 7-6, line 7D0-01-02) and Splash Screen (DE01 byte 2, line 7D0-02-01).
- The HMI picks its design from brand, visual design and splash (`/fordhmi/themeMappingConfig`), not from the panel: with only the
  panel changed it draws the 800x480 design in the top left. 8 is Ford 10" portrait, 7 Lincoln 10" landscape; there is no Ford
  landscape and no 4" design. A welcome animation of the right size exists for few vehicles only (18 and 11 portrait, 17).
- The HMI starts with the design it saved at its last shutdown (`theme`, `animationTheme`, `vehicleBrand` in
  `/fs/rwdata/ALPersistence/SourceSettings.ini`), not with the AsBuilt, and changes it while it runs. On a slow Windows PC that
  scrambled the home screen (first drawings, `eglSwapBuffers 3` in `glhost.log`, in the old size), and Android Auto did not appear
  in such a start. It saves the new design only if it has run with it: a first start cut short 60 s after the AsBuilt request (as up
  to v0.18.2) saved the old one again. So `restart()` in `web/server.py` waits for the HMI's pictures before the second start, and
  `/api/features/apply` uses it when `screen` or `climate` changed. The Mac never showed the scrambled screen.
  Changing `features.json` by hand still means one start. `synemu.py` (Windows) appends to the logs, `start.sh` begins
  them anew: look only at what the new start wrote.
- Video buffers carry padding; `dce.c` tells `screen.c` the size of the picture (`synemu_video`). Guessing it from the window (up
  to v0.14) left a green edge when window and video differ in size.
- Qt copies icons out of its atlas with `glCopyTexImage2D` and BGRA as internal format, which desktop GL refuses: glhost uses
  RGBA. Before that, the icons of the Lincoln landscape menu bar were plain squares.
- The Unit page takes `bezel-portrait.svg` (own drawing) when the picture is taller than wide; parking aid, hazard and camera keys
  on it are drawn only. `/?fascia=portrait` shows it without a unit.

### Climate control (`climate.py`)

- `climate.py` is the car's climate module: one state, changed by SYNC's buttons (CAN-IL signal 0x365: a code, then 0) and by the
  Unit page (`POST /api/climate`, line "climate NAME STEPS" in `out/vmcu_set`), kept in `out/climate.json`. SYNC reads the
  result from 0x360 (button lights) and 0x361 (fan, temperatures as text). Records go out byte-reversed like the others.
- Values: a button light is 0 off, 1 on, 2 greyed out. Heated seat level 1-3 is 4-6 (1-3 is probably cooling). The third digit of a
  temperature is 1 for .0 and 2 for .5. Not in the decoder's log, found by trying bits: 0x360 bits 42 (rear window) and 44 (face vents).
- 0x361 bits 4-6 say what was just turned on the car's panel: 1 driver's temperature, 2 passenger's, 3 blower. SYNC then shows its
  round pop-up with the value; we send it for a second, and not for SYNC's own buttons.
- AUTO: blower 0 and no air direction go to SYNC and the page (`shown()`); the module keeps its own values for the next fan step.
- These frames are for CGEA 1.3 (AsBuilt DE00 byte 9 bit 7), which the emulated car is. Older cars (CGEA 1.2, C1MCA) use others
  (0x295, 0x355, 0x35C) and are not emulated.
- SYNC shows the Climate tab only with automatic climate (DE03 byte 3 bit 7 = 0) and dual zone (DE00 byte 3 bit 2 = 0).
  `web/asbuilt.py` `CLIMATE` sets these and the options for seats, wheel, windscreen and the Max buttons while the feature is on.
- 10" portrait: the firmware's Climate screen is a draft with overlapping controls and the note that it is not for production
  vehicles, so the tab stays off there (`climate_tab` in `SCREENS`); SYNC shows the temperatures in its top bar.
- Not emulated: rear zone (0x35D, 0x36D), cooled seats, MyTemp, the temperature set by voice (0x315, 0x368).
- `web/climate.webp` is the panel with all lights off and empty displays; `index.html` draws lights and digits over it.

### Features (`features.py`)

- Read at every start. `run.py` rebuilds the boot image when `tools/build_ifs.py`, the guest libraries or the sound
  switch changed (`build_ifs.py --if-needed`, about 1 s) and writes what the unit started with to `out/features.run`;
  the web pages compare that with the current choice.
- Sound off: the three `io-audio` commands in the boot script name a program that does not exist, and their waits are
  zero. Wi-Fi off: no `wilink.py`, no netdevs; the stock driver finds no chip and gives up quietly.
- Navigation off: DE00 byte 5 bits 2-1 = 0 (OID 53) in `web/asbuilt.py` `de_bytes()`, which `vmcu.py` and
  `tools/oidcache.py` both use. Without maps it is always off: the HMI would only say "Navigation malfunction".
- Cost on a fast Mac is small (a few percent of CPU for sound plus Wi-Fi); the shutdown gets shorter without sound.
- `emmc_grow.attach()` grows `state.qcow2` before rebasing it onto `maps.qcow2`. In the other order qemu-img fills the new
  part with zeros and hides the maps. DPS (the last MiB: OID cache, licence text at end - 0xFD200) moves along.
- `qemu-io` splits its command at spaces and has no quoting: give it bare file names and set the working directory.
- Never write data into an image with `qemu-io` `write -s FILE`: it opens FILE with `fopen(..., "r")`, text mode on
  Windows, so the data ends at the first 0x1A byte (CR LF becomes LF) and qemu-io repeats what it read to fill the length,
  without an error. That made the 4 GB `/fs/images` unmountable on Windows. Use `tools/qimg.py` `write()` (qemu-img into
  a raw window of the image, checked by reading back).

## Supporting another firmware version

1. Add the package name and SHA-256 to `prepare.py`. Keep the old version working: key per-version data by
   package.
2. Run `python3 prepare.py <package> --force`, then `tools/emmc_patch.py`. Each patch checks its original bytes. A mismatch tells
   you which patch to port. Find the same code in the new build by its strings, its imports or a nearby unique
   byte pattern, never by a fixed address alone.
3. Boot-image patches in `tools/build_ifs.py` (`mount_ifs`, `disp_rsrmgr`, RAM layout) use virtual addresses:
   port each one and update its comment.
4. Guest libraries: if a program fails to load with a missing symbol, add the
   function to the shim. Check `ss_launch_config.cfg` for new rows that need the runmask or `waitfor` fixes.
5. AsBuilt: OIDs may change. Check `VS_DiagService`'s request in `out/logs/vmcu.log`. `vmcu_oidmap.json` must be
   remapped if the OID list differs (`tools/oidmap_build.py`). `oidcache.py` finds its table by structure, so it usually needs no change.
6. VMCU ports, message IDs and CAN IDs: compare `SS_SCM_IPC` and `VS_CANShadow` with the old build.
7. Update the "Supported firmware" table in `README.md` only after a full boot to the HMI with touch, power
   modes and AsBuilt working.

## Adding hardware: worked approach

First find how the real unit reaches the device. Look for the service in
`/fs/mp/etc/system/config/ss_launch_config.cfg`, its device nodes (`/dev/ser*`, `/dev/i2c*`, `/dev/socket/*`,
USB, PPS objects), and whether its state arrives as CAN signals via `VS_CANShadow`. Then choose the layer as
described above.

- **An ECU on CAN (for example a TCU / modem module, climate, parking aid):** emulate it in `vmcu.py`, like the
  audio head unit (`AHU`) and the clock. Watch what the unit sends (CAN page, `vmcu.log`), answer with the frames
  the real ECU would send, and decode bytes against the handler in `VS_CANShadow`. If the module also has a data
  path (the TCU's network connection uses USB or Ethernet on some units), that is a separate task (see
  "Networking" below).
- **An I²C chip:** the board model's I²C controllers (`omap5_i2c_init`) treat every slave as a 256-byte register
  file. Add initial register values with `OMAP5_I2C_PRESET="bus:addr:reg=val,..."` (in `run.py`) or in code, and
  add behaviour (status bits, auto-increment) where the driver needs it, as done for the gyro and accelerometer (at rest; the Python ones can move).
  `OMAP5_I2C_TRACE=1` logs every transfer. QNX `/dev/i2cN` is bus N+1 in the model. `OMAP5_I2C_NACK` makes an
  address absent.
- **An I²C chip with behaviour of its own:** write it in Python as `i2c_chips/<name>.py` (`i2c.py`: `RegisterChip` for
  8-bit registers, `Chip` for raw transfers) and list it in `config/i2c.json`. No QEMU rebuild and no restart:
  `i2c.py` always runs with the unit, watches that file and `i2c_chips/*.local.py`, and tells QEMU which addresses it takes over
  (message `C`). When it ends, the built-in register files answer again.
  `i2c_chips/<name>.local.py` is ignored by git and comes before `<name>.py`. The
  board model keeps the bus busy until the answer comes and the CPUs run on, unlike Wi-Fi. A chip that takes more than
  100 ms must raise `Nack` meanwhile: the unit's driver resets the bus after 1 s (150 ms for 0x11 on `/dev/i2c3`).
  Tests without a unit: `python3 -m unittest tests.test_i2c` (they drive the controller through QEMU's `qtest` mode); the page:
  `tests.test_chips_page`.
- **Table of transfers** (I2C page): the board model keeps one entry for each register and direction, for built-in chips too
  (`i2c_log_add()`; 1,024 at most; about 10 ns per read). It is sent only on request (message `L`): `i2c.py` asks once a second while
  `out/i2c_watch` is renewed by `/api/i2c/log`, and writes `out/i2c_log.json`. For every single transfer: `OMAP5_I2C_TRACE=1`.
- **Values of a chip** (`values`, class `Value`) are its options in `config/i2c.json` and can change while the unit runs:
  `i2c.py set gyro z 12.5`, or a line `gyro z 12.5` in `out/i2c_set`. Current values: `out/i2c_state.json`. Everything that
  sets values goes through `Value.parse()`, which checks type and range.
- **I2C page** (`web/i2c.html`, `web/chips.py`, `/api/i2c`): built from `title`, `about` and `values` of each chip class, so a
  new chip needs no change there. Options that are no values are never sent to the browser.
  Templates for new chips: `i2c_chips/examples/`.
  `i2c.py` renews the date of `out/i2c_state.json` every second; older than 5 s, the page says the program has ended. Off is `"enabled": false` in
  `config/i2c.json`. A value that SYNC reads only at its start has `at_start=True`: the page saves it instead of setting it.
- **Navigation sensors** (`i2c_chips/gyro.py`, `i2c_chips/accelerometer.py`): scales are those `NAV_Manager` uses (0.00875
  deg/s and 2.9 mg per count, so 1 g is 345). The gyro is an ST A3G4250D. Both chips stand upright: `drlibinit` gives the dead reckoning library a matrix for each,
  with yaw = -x of the gyro, and forward = -z, vertical = -x of the accelerometer. Both are read all the time (about 660 transfers per second in all), also without maps. Open: whether positive yaw is left or right, and
  whether our AsBuilt uses this gyro or the one on CAN (`VS_CAL_SVC_IF_INTERNAL_GYRO`). SYNC's Gyro/Accelerometer debug page shows the raw values.
- **The power chip** (`i2c_chips/pmic.py`, bus 1, 0x48) is a stub: the CPU voltage (0x23, `dvfsmgr`) and the switch-off
  reason (0xB1, `RCN_ResetCause`; 0 is no fault). At its start SYNC also reads 0x2B and 0x37 and writes 0x50/51, 0x56/57, 0xA0. Without it the register file answers, and the voltage starts at 0.
- **A real I²C chip:** `i2c_chips/passthrough.py` forwards an address to an adapter in `i2c_adapters.py`. Another USB
  bridge is one more class there (`write`, `read`, `stop`; interface at the top of the file). `i2c_adapters.py ch341` scans.
- **A GPIO line:** `OMAP5_GPIO_PRESET="bank:bit=level"` at start, `omap5_gpio_set()` at run time (the door pin is
  the example).
- **A UART device:** route a free `-serial` to a Unix socket in `run.py` and write the device's side in Python,
  as `vmcu.py` does.
- **A coprocessor with its own firmware (DSP, Wi-Fi/BT chip, GPU):** replace the user-space library or
  resource manager interface the apps use, and do the work on the host (`dce.c` and `agnss.c` are the models).
- **Networking:** the unit reaches the internet over the emulated Wi-Fi (see "Wi-Fi" above). A wired path (the
  xHCI port plus QEMU's `usb-net`, with the firmware's `devnp-usbdnet.so`) is not done.

Whatever you add: show its state in the web interface if a user would want to see or change it, add a row to the
feature table in `README.md`, and say how it is implemented.

## Checking your work

There is no automated test suite. Verify on a running unit:

1. `./install.sh <package>` still runs clean on a fresh clone (no files from `out/` needed).
2. Boot a new unit to the HMI, check touch and the web interface, with both firmwares.
3. `stop.sh` shuts down gracefully ("unit powered off").
4. Search the diff for personal data and firmware bytes before committing.
