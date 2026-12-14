# synemu3

synemu3 runs the original software of a Ford SYNC 3 head unit on your computer. It emulates the unit's board
(TI OMAP5432) in QEMU, draws the unit's screen with your computer's GPU, and stands in for the car around it:
ignition, doors, gear and speed, the faceplate buttons, GPS, and the unit's configuration (AsBuilt).
You use it from your browser.

You supply the firmware: synemu3 contains no Ford software. The installer reads the official SYNC 3 update
package you downloaded, builds the emulator's disk and boot images from it on your computer, and patches what an
emulated unit needs. The package itself is never changed.

![The synemu3 web interface: the SYNC 3 home screen with the navigation map at the Eiffel Tower and the demo FM station, in the unit's bezel, with power, ignition, door and GPS controls](docs/screenshots/navigation.png)

The map needs the navigation map packages (see "Adding navigation maps").

> synemu3 is an independent hobby and research project. It is not affiliated with or endorsed by Ford Motor
> Company. Ford and SYNC are trademarks of Ford Motor Company.

## Supported firmware

synemu3 supports exactly these firmware versions (Europe, with navigation; 8" display, 800 × 480, as in the Ford
Fiesta):

| APIM software | SYNC version | SHA-256 of the package | Download |
|---|---|---|---|
| **NU5T-14G381-AE** | **SYNC 3.4.26057** | `59a7a0bbd40b835d016f89c1272303695706a223c09a5d565cc157771e3bbf58` | [CyanLabs](https://cyanlabs.net/fhub/sync3/sw-db/?ivsu=NU5T-14G381-AE) |
| **NU5T-14G381-AD** | **SYNC 3.4.23188** | `e80fdbd52eb199be57e2a8155d5244c23831852f32e650dd288d291806d753de` | [CyanLabs](https://cyanlabs.net/fhub/sync3/sw-db/?ivsu=NU5T-14G381-AD) |

The patches are made for these builds: other versions are refused by the installer (`--force` lets you try one
anyway, but expect it to fail). Other display sizes and vehicle models are not supported yet.

### Getting the firmware

Download one of the packages above for a vehicle you own (the CyanLabs links, the USB update Ford offers for
SYNC 3 units, or a tool that fetches the official packages). The file is `NU5T-14G381-AE.tar.gz` (CyanLabs names
it `NU5T-14G381-AE_<number>.TAR.GZ`; either name works); on a prepared USB stick it is inside `SyncMyRide/`.
Only use firmware you have the right to use.

## Requirements

- macOS 13 or newer, Apple silicon or Intel, or Linux (see below)
- 8 GB of memory, about 12 GB of free disk space
- Xcode command line tools (`xcode-select --install`), Python 3.8 or newer, [Homebrew](https://brew.sh)
- Homebrew packages `glib pixman dtc pkgconf ninja lld`. The installer checks for them and offers to install
  any that are missing.

### Windows (experimental)

A ready-made package for 64-bit Windows 10/11 is attached to the GitHub release (`synemu3-windows.zip`): QEMU, the
renderer and Python are included, nothing to install. Unzip it, then drag your firmware package onto
`sync3-start.bat`. The first start prepares the unit in `data\` (a few minutes) and starts it; later starts just run
`sync3-start.bat`, which starts the unit and opens the web interface in your browser. Ctrl+C in its window, or
`sync3-stop.bat`, shuts the unit down. The program itself lives in `app\`. The package is built by GitHub Actions (`.github/workflows/windows.yml`) and has not been tested as much as
the macOS version; the welcome animation uses the H.264 decoder built into Windows (Windows "N" editions need the free Media Feature Pack).

If the unit still stalls during startup on a very slow PC, there is an [opt-in paced mode](docs/windows-retained-boot.md)
(slower, one CPU).

### Linux

Tested on Ubuntu 22.04 and 24.04 (x86-64); other distributions need the equivalent packages. `./install.sh` checks for them
and offers to install the missing ones with `apt-get`:

```bash
sudo apt-get install python3-venv curl patch gcc clang lld ninja-build pkg-config libglib2.0-dev libpixman-1-dev \
  libslirp-dev libpulse-dev libgl-dev libx11-dev freeglut3-dev xvfb
```

plus FFmpeg's libavcodec for the welcome animation (`libavcodec58` or newer, for example `libavcodec60` on Ubuntu
24.04; loaded at run time, without it the animation is skipped).

The renderer draws with the host's OpenGL through GLX. On a desktop the unit's screen opens in its own window, where
the mouse or a touch screen works as the unit's touch screen (`GLHOST_SHOW=0 ./start.sh` leaves the window out).
Without a desktop (a server, an SSH session) `glhost.sh` starts a virtual X server (Xvfb) itself; you then see the
screen in the web interface. Sound goes through PulseAudio (or PipeWire's PulseAudio service). Keep the folder on a
fast disk: on a USB stick the unit waits for its disk and may not shut down in time.

## Installing

```bash
git clone <this repository> synemu3
cd synemu3
./install.sh ~/Downloads/NU5T-14G381-AE.tar.gz
```

You can also pass the folder that contains the package (for example the copy of your USB stick). The installer:

1. checks the build tools,
2. downloads the QEMU 11.1.2 source (about 140 MB, checksum-verified; QEMU's build also fetches a few small
   Python build packages from PyPI), applies `qemu/synemu3-qemu-11.1.2.patch`
   and builds it into `bin/`,
3. builds the display renderer (`bin/glhost`),
4. builds the unit's images from your firmware into `out/` (`prepare.py`): a 4 GiB eMMC image (sparse, so it
   takes less space on disk), a patched boot image and the emulator's own graphics and video libraries,
5. writes two generated demo tunes for the radio into `media/`.

Running it again skips what is already built. After updating synemu3, run `./install.sh <firmware>` again to
rebuild the images.

## Running

```bash
./start.sh
./web.sh
```

`start.sh` starts the emulated unit (QEMU), the display renderer and the stand-in for the car's vehicle micro
(VMCU). `web.sh` opens the interface at <http://127.0.0.1:8333/>. Booting takes about two minutes, like a real
unit.

**First start:** you are asked what the unit should have (sound, Wi-Fi: arrow keys, Space, Enter). Then a new unit
sets itself up on its first boot. `start.sh` (and `sync3-start.bat` on Windows) watches that boot, and the web
interface shows how far it is; the screen appears after about half a minute on a fast Mac and
after about 5 minutes on our test PC (a 2012 laptop with a hard disk). An SSD helps, and the start takes longer while
something else keeps the disk busy. If something goes wrong it starts over, up to three times. Stopping it with a hard
stop during its first minutes discards the half set-up unit, so the next start begins anew.

**Sound:** what the unit plays comes out of your computer's speakers: USB music, and any prompt or chime, since
they use the same audio ports. SYNC's own volume control acts on the car's amplifier, which isn't emulated, so set the level on your
computer. When the unit listens (voice commands), it records from your computer's microphone; your system may ask
you to allow that the first time. `SYNEMU_MIC=0 ./start.sh` gives it silence instead. Sound can be switched
off as a whole on the Features page.

To stop:

```bash
./stop.sh
```

This shuts the unit down the way the car does, so it saves its settings (1–3 minutes). `./stop.sh --hard` stops
it immediately, but loses whatever was changed since the last boot.

### The web interface

- **Screen:** click and drag on the display to use the touch screen. Faceplate buttons and knobs on the drawing
  of the unit work like the real ones.
- **Car:** ignition (off / accessory / run / start), doors, gear and speed. With the ignition off, opening the
  driver's door shuts SYNC down, and unlocking the car wakes it up again.
- **Location (GPS):** set the position the unit's navigation sees, or use your browser's location. It stays on
  your computer (`out/glctl/gps.json`).
- **Radio:** the car's radio is a separate module, so the emulator plays the "broadcast" in your browser. It plays
  a track from `media/` while SYNC has the Demo FM or Demo DAB station on. Click "Speaker" to allow sound. Put
  your own `.mp3`, `.ogg`, `.m4a` or `.wav` files in `media/`: a name containing `fm` or `dab` is picked for that
  station.
- **USB stick:** choose a `.zip` file and its folders and files become a flash drive in the unit's USB port
  (FAT32). SYNC lists it as a USB audio source and indexes its music. Eject and Insert unplug and replug it. The
  stick is built in `out/usb/` and kept until you choose another zip; your zip is never changed. Large zips
  take a moment to copy.
- **AsBuilt** (link at the top of the side panel): the unit's configuration blocks (APIM 7D0). Import a
  Forscan/UCDS `.ab` file, edit lines, export, and apply (SYNC restarts twice to store it). Your configuration
  is kept in `config/asbuilt.json`. The first install starts from `config/asbuilt.example.json` (a Fiesta with
  an 8" screen and navigation). The page links the CyanLabs SYNC 3 APIM AsBuilt database, which explains what
  each bit means.
- **CAN** (link at the top): the messages exchanged with the VMCU, and what the unit sends to the instrument
  cluster.
- **Features** (link at the top): switch sound and Wi-Fi on or off. The change takes effect when the unit restarts,
  which a button on the page does. What is switched off says so on its own page.
- **Wi-Fi** (link at the top): configure virtual open access points by SSID. The
  networks appear in SYNC scans on 2.4 GHz channel 1. To put the unit on the internet through an open access
  point (no passphrase), connect on the SYNC screen: Settings › Wi-Fi › View available networks, then tap the
  network. The unit remembers it and reconnects at the next start. It gets an address from QEMU's user network
  (the unit is `10.0.2.15`, behind your computer's connection). From a terminal, `python3 wifi_connect.py
  [SSID]` does the same. WPA2 connections are not done yet.

### Resetting the unit

The unit's own storage (settings, paired data, logs) is `out/state.qcow2`. Stop the emulator and delete that file
for a factory-fresh unit; the next start sets it up again (see "First start").

### Adding navigation maps

Navigation is off until you add maps; the unit then has no Navigation tab. It needs the map update that matches the
unit. synemu3 was developed with the Europe map update 3.2.25342: map packages `1U5T-14G421-BAN` to `-BJN`, voice
packages `4U5T-14G422-BAN`, `-BCN`, `-BDN`, and the licence `1U5T-14G424-BR`. Put the downloaded `.TAR.GZ` packages in
one folder, stop the unit, and run:

```bash
./setup-navigation.sh
```

On Windows, double-click `sync3-setup-navigation.bat`. It asks for the folder and for the map licence (found by itself
when its package is in the same folder; Enter skips it), checks every package, and then

- grows the virtual eMMC to 64 GiB and adds each map and voice image as its own partition (`out/maps.qcow2`, about
  41 GB on disk for Europe),
- installs the licence where the unit's own installer keeps it,
- switches navigation on in the AsBuilt.

The unit keeps its settings. Run it again to switch navigation off and on, or to replace the maps. Set a position
under Location in the web interface, otherwise the map has nothing to show.

## What works

The table lists the parts of a real SYNC 3 unit and how synemu3 provides each one. There are four ways:

- **Board model:** QEMU emulates the hardware at register level, so the original drivers run unchanged.
- **Library replacement:** synemu3 adds its own build of a system library to the boot image, under the same
  name. The unit's programs load it instead of the original, and it sends the work to the host (your computer).
- **Stand-in:** a program on the host plays a device outside the main processor, such as the vehicle micro.
- **Patch:** a small change to a firmware file, made by the installer on your computer.

| Feature | Status | How it is done |
|---|---|---|
| CPU, memory, interrupts, timers | ✅ Works | Board model: OMAP5432 (2 × Cortex-A15, 2 GB) in QEMU. A boot stub answers the secure-monitor calls, which the emulated board doesn't have. |
| Boot image and kernel | ✅ Works | Original QNX boot image, with patches for RAM layout, display detection and secondary image mounting (`tools/build_ifs.py`) |
| eMMC storage | ✅ Works | Board model: OMAP HSMMC/SDHCI controller with ADMA2 transfers. The disk is your firmware's image with a patch layer (`out/emmc.qcow2`) and the unit's own writes on top (`out/state.qcow2`). |
| Display and graphics (Qt Quick, OpenGL ES 2.0) | ✅ Works | Library replacement: `libscreen`, `libEGL` and `libGLESv2` send OpenGL ES calls through shared memory to `bin/glhost`, which draws them with your GPU. Several apps (HMI, map) are composed by window order. There is no PowerVR GPU model. |
| Touch screen | ✅ Works | Host renderer, then the Screen library replacement. The touch goes to the window under the finger. |
| Display link (serializer, panel detection) | ⚠️ Faked | Board model I²C register presets, and a patch in `disp_rsrmgr` that reports the panel as connected |
| Welcome animation, H.264 video | ✅ Works | Library replacement: `libdce` sends video to the host, which decodes it (VideoToolbox on macOS, Media Foundation on Windows, FFmpeg's libavcodec on Linux). `libmemmgr` replaces the TILER memory manager. |
| Vehicle micro (VMCU): power, ignition, doors, wake/sleep | ✅ Works | Stand-in: `vmcu.py` speaks the unit's UART protocol (link setup, credits, power ports) |
| CAN bus (car signals, clock, gear, speed) | ✅ Works | Stand-in: CAN messages travel over the VMCU link, as on a real unit. `vmcu.py` models the car and sends the frames the unit subscribes to. |
| Instrument cluster | ⚠️ Partly | Stand-in: the unit's cluster messages (navigation, media, phone) are received and shown on the CAN page |
| Faceplate buttons and knobs | ✅ Works | Stand-in: sent as the LIN button frame the faceplate would send, through the VMCU |
| AsBuilt configuration | ✅ Works | Stand-in: `vmcu.py` answers the unit's configuration requests from `config/asbuilt.json`. A patch makes the unit ask on every boot. Before each boot, `run.py` also writes the values into the unit's own AsBuilt cache, which it reads early for region and navigation (`tools/oidcache.py`). |
| GPS | ✅ Works | Library replacement: `libagnss` gives the navigation app the position from the web interface. The TI WiLink GNSS chip isn't emulated. |
| Gyro and accelerometer (dead reckoning) | ✅ Works (car at rest) | Board model: I²C devices that answer like an L3G-type gyro and an ADXL345-type accelerometer, reporting no motion |
| Door switch (GPIO) | ✅ Works | Board model: GPIO banks; the host sets the door pin |
| Navigation and maps | ⚠️ Works (with maps) | Original app, enabled by the AsBuilt (EU, navigation). Map and voice packages are added as extra eMMC partitions (`setup_navigation.py`). |
| Radio (FM, DAB) | ⚠️ Demo | Stand-in: the car's audio head unit is played by `vmcu.py` on CAN, with two demo stations. The sound plays in your browser. |
| Clock | ✅ Works | Stand-in: the car's clock CAN message, from your computer's time |
| Sound from the unit and microphone | ✅ Works (tested: USB music, all three audio ports) | Board model: the three McBSP audio ports with the system DMA that feeds them, played and recorded through QEMU's audio backend (Core Audio on macOS, PulseAudio on Linux). The stock QNX `io-audio` driver runs unchanged. The codec and the car's amplifier aren't emulated: volume is your computer's. |
| Wi-Fi | ⚠️ Internet through an open access point, connected from the SYNC screen | Chip model: `wilink.py` answers the stock QNX WiLink 8 driver over the emulated SDIO link and bridges the station's frames to QEMU's user network. Scans list the access points configured on the Wi-Fi page. Binary patch: the driver waits 64 s instead of 15 s for a firmware command, so a busy emulated boot doesn't make it reset the chip. |
| Bluetooth and phone | ❌ Missing | |
| USB flash drive (media) | ✅ Works | Board model: QEMU's DWC3/xHCI controller in the OMAP5 layout, with fixes in QEMU's xHCI for the stock QNX driver (register layout, command ring cycle bit, control transfers queued one stage at a time). The web interface turns a zip into a FAT32 image (`tools/usbdisk.py`) and plugs it in as a `usb-storage` device. |
| USB phone projection (CarPlay, Android Auto) | ❌ Missing | |
| Rear camera | ❌ Missing | |

## Limitations

- Only the firmware version above, the 8" display and the Fiesta configuration have been tested.
- No phone, Bluetooth, CarPlay/Android Auto or camera yet. There is no way yet to press the steering wheel's voice
  button, so voice commands can't be started. A USB stick is
  read from a copy: what the unit writes to it is not saved back to your zip. Wi-Fi
  connects only to open access points.
- Navigation needs about 41 GB of map files that you supply. The map and the full-screen navigation work; route
  guidance has not been tested.
- The emulated unit is slower than a real one while it boots.

## Files

| Path | What it is |
|---|---|
| `install.sh`, `prepare.py` | installer; builds `out/` from your firmware |
| `start.sh`, `stop.sh`, `web.sh` | run, stop, web interface |
| `synemu.py` | the same in one command on every OS (Windows: `sync3-start.bat`, `sync3-stop.bat`): prepare, start, web interface, stop |
| `run.py` | starts QEMU with the emulated board (`out/logs/console.log` = the unit's console) |
| `vmcu.py`, `vmcu_oidmap.json` | stand-in for the vehicle micro (power, CAN signals, AsBuilt) |
| `src/shim/` | libraries the emulator adds to the unit: graphics (Screen, EGL, OpenGL ES), video decode, GPS |
| `src/glhost/` | the host renderer that draws the unit's screen |
| `qemu/` | the QEMU patch (board model) and its build script |
| `tools/` | image tools: QNX6 filesystem, boot image unpacking and patching, eMMC overlay, maps, AsBuilt cache, USB stick images |
| `web/` | the web interface |
| `sh.py`, `mon.py`, `door.py` | developer helpers: a root shell on the unit, the QEMU monitor, the door switch |
| `out/` | everything built from your firmware (never commit or share it) |

## Troubleshooting

- **Black screen on the first start:** the unit is still starting (see "First start"). The web interface shows its
  progress under Status.
- **Nothing happens / the screen stays black:** look at `out/logs/console.log` (unit), `out/logs/glhost.log`
  (graphics) and `out/logs/vmcu.log` (car link). `./stop.sh --hard && ./start.sh` restarts everything.
- **"checksum does not match":** the package is not one of the supported versions, or the download is damaged.
- **`ld.lld` not found:** `brew install lld`.

## License

GPL-2.0-or-later, see `LICENSE` and `NOTICE`. The board model is based on the omap5-uevm board of
[IDEmu](https://github.com/herrbimmer/IDEmu) (GPL-2.0-or-later part of that project); QEMU is GPL-2.0-or-later.
The firmware you supply stays under Ford's terms: do not share the contents of `out/`.
