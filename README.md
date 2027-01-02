# synemu3

synemu3 runs the original software of a Ford SYNC 3 head unit on your computer, on macOS, Linux and Windows. It
emulates the unit's board (TI OMAP5432) in QEMU, draws its screen with your GPU, and stands in for the car around
it: ignition, doors, gear and speed, parking sensors and the reverse camera, faceplate buttons, GPS and the unit's
configuration (AsBuilt). You use it from your browser.

synemu3 contains no Ford software. You supply the official SYNC 3 update package; the installer builds the unit's
disk and boot images from it on your computer and never changes the package itself.

![The synemu3 web interface: the SYNC 3 home screen in the unit's bezel, with the climate temperatures, outside temperature and heated seats; the car's climate panel below; CPU and memory meters at the top; cards for power, car, location, USB stick, phone, gamepad, park aids and radio on the right](docs/screenshots/home.png)

> synemu3 is an independent hobby and research project. It is not affiliated with or endorsed by Ford Motor
> Company. Ford and SYNC are trademarks of Ford Motor Company.

## Supported firmware

Europe with navigation. The unit has the 8" display (800 × 480, as in the Ford Fiesta) unless you choose another *Screen* on the
Features page:

| APIM software | SYNC version | SHA-256 of the package | Download |
|---|---|---|---|
| **NU5T-14G381-AE** | **SYNC 3.4.26057** | `59a7a0bbd40b835d016f89c1272303695706a223c09a5d565cc157771e3bbf58` | [CyanLabs](https://cyanlabs.net/fhub/sync3/sw-db/?ivsu=NU5T-14G381-AE) |
| **NU5T-14G381-AD** | **SYNC 3.4.23188** | `e80fdbd52eb199be57e2a8155d5244c23831852f32e650dd288d291806d753de` | [CyanLabs](https://cyanlabs.net/fhub/sync3/sw-db/?ivsu=NU5T-14G381-AD) |

Other versions are refused (`--force` tries one anyway; expect it to fail). The file is `NU5T-14G381-AE.tar.gz`
(CyanLabs adds a number to the name; either works); on a USB update stick it is in `SyncMyRide/`. Only use firmware
you have the right to use.

## Installing

You need 8 GB of memory and about 12 GB of free disk space. An SSD helps a lot.

### Windows

Download `synemu3-windows.zip` from the latest GitHub release (64-bit Windows 10/11; QEMU, the renderer and Python
are included). Unzip it and drag your firmware package onto `sync3-start.bat`. The first start prepares the unit in
`data\` and starts it; later, just run `sync3-start.bat`. It opens the web interface in your browser. Ctrl+C in its
window, or `sync3-stop.bat`, shuts the unit down.

### Performance mode on Windows and Linux

After Sound and Wi-Fi, use ↑ or ↓ to select **Normal** (default) or **Lite**, then press Enter.
Normal uses two virtual CPUs. Try Lite if typing or menu taps lag after startup. It uses one virtual CPU
and gives the guest more time between timer events. The guest clock and animations can slow down.
Change modes later on **Features** and restart the unit. Both modes use the same saved state.

The [older Windows pacing override](docs/windows-retained-boot.md) still works. Clear
`SYNEMU_WINDOWS_PACED=1` to use the menu.

### macOS and Linux

macOS 13 or newer (Apple silicon or Intel) needs the Xcode command line tools (`xcode-select --install`) and
[Homebrew](https://brew.sh). Linux is tested on Ubuntu 22.04 and 24.04; other distributions need the equivalent
packages. Then:

```bash
git clone https://github.com/carp3/synemu3.git
cd synemu3
./install.sh ~/Downloads/NU5T-14G381-AE.tar.gz
```

The installer checks the build tools and offers to install missing packages (Homebrew or `apt-get`), downloads and
builds QEMU 11.1.2 with the synemu3 board patch, builds the renderer, and builds the unit's images from your firmware
into `out/`. Run it again after updating synemu3.

On Linux the unit's screen also opens in its own window (`GLHOST_SHOW=0` leaves it out); without a desktop a virtual
X server (Xvfb) is used. The start-up animation needs FFmpeg's libavcodec (58 or newer), which the installer offers.

For Android Auto on Linux, your user must be allowed to use the phone's USB device. If Connect fails, add a rule for Google
(`18d1`, every phone in Android Auto mode) and for your phone's maker (here Samsung, `04e8`; `lsusb` shows yours), then plug
the phone in anew:

```bash
printf 'SUBSYSTEM=="usb", ATTR{idVendor}=="%s", TAG+="uaccess"\n' 18d1 04e8 | sudo tee /etc/udev/rules.d/60-synemu3-phone.rules
sudo udevadm control --reload
```

The Linux version also runs on Windows in WSL: see [docs/windows-wsl.md](docs/windows-wsl.md).

## Running

```bash
./start.sh      # start the unit
./web.sh        # open the web interface at http://127.0.0.1:8333/
./stop.sh       # shut it down the way the car does (1 to 3 minutes)
```

On the first start you choose whether the unit has sound and Wi-Fi and how much room it gets for apps and mods
(`/fs/images`: 1 GB as in the car, or 4, 8 or 16 GB; 8 is the default), and the new unit sets itself up. Its screen
appears after about half a minute on a fast Mac, and after about 5 minutes on a slow PC with a hard disk.
`./stop.sh --hard` stops at once but loses what changed since the last start. To reset the unit to factory state,
stop it and delete `out/state.qcow2`.

Sound plays through your computer's speakers and the unit hears your microphone (`SYNEMU_MIC=0` gives it silence).
The microphone is only on while SYNC listens. macOS asks once whether the program you started the unit from may use it.
The round button beside the unit is the voice button of the steering wheel. SYNC's own voice control is optional, see
[Voice control](#voice-control).
On a Linux computer without a sound server (a server, a container) the unit runs without sound.
SYNC's volume control acts on the car's amplifier, which isn't emulated: set the level on your computer.

## The web interface

- **Unit:** click and drag on the screen to touch it; the faceplate buttons and knobs work. The bars at the top show how busy the
  unit's own processor is and its free memory. The cards on the right
  set power, ignition, the driver's door and the outside temperature, the gear and parking sensors, the GPS position,
  the USB stick and the radio. Hover over **i** for details.
- **Units:** the emulated car starts metric (km, °C). Change them in SYNC (Settings › General); as in a real car the
  cluster keeps the choice, here in `out/car_settings.json`, so it stays after a restart.
- **Park aids:** on the Unit page, put the car in reverse and SYNC shows its camera screen. Choose the sensor layout
  (rear, front and rear, 360) and click a sensor to step it through off, far, mid and near; SYNC draws the bars as in
  the car. The camera shows `media/reverse-camera.*` (any video, `.mp4`, `.mov`...; converted with ffmpeg if it is
  installed; on Windows `app\media`), or a moving test picture.

  ![The unit in reverse: SYNC's camera screen showing the video, with the rear parking sensors (one yellow, one red) next to the car icon; the Park aids card on the right with Reverse and the sensor buttons](docs/screenshots/camera.png)

- **Instrument cluster:** the car's cluster isn't emulated, so the Unit page draws its centre display from what SYNC
  sends to it: the next turn with its distance and the road names during route guidance, the track playing, an
  incoming call. Turn on the radio card's speaker to hear a chime at each turn. The drawing is synemu3's own, in the
  size and layout of a Fiesta cluster's screen.

  ![Route guidance in Paris: SYNC's map shows a left turn onto Pont de l'Alma in 250 m; the Instrument cluster card on the right draws the same turn, distance and road, and the Car card has the outside temperature slider at 12.5 °C, which SYNC shows beside the clock](docs/screenshots/navigation.png)

- **Phone (Android Auto):** plug an Android phone into your computer, pick it under Phone and press Connect. SYNC
  switches it to Android Auto by itself (the phone asks for permission the first time). The phone takes the unit's
  only USB port: the stick and the gamepad are unplugged meanwhile. macOS: close apps that use the phone (Android File
  Transfer). Linux: your user needs access to the device (a udev rule, see *Installing*). Windows: press Yes when
  Windows asks for administrator rights: the phone is lent to the emulator with Windows' own generic USB driver. When you
  plug it in anew, it works with your PC as before. "UsbDk Runtime Libraries" must not be installed. On a slow PC, touches can
  take many seconds, and it is best to connect the phone only once SYNC's clock is right and it reacts to taps: connected
  during the start, the phone plays sound but SYNC's screen freezes (Disconnect helps).

  ![Android Auto on the emulated unit: Google Maps at the Eiffel Tower next to the phone's media card playing Beethoven's Moonlight Sonata; the Phone card on the right shows the Pixel connected](docs/screenshots/android-auto.png)

- **USB stick:** choose a `.zip`; its files become a FAT32 flash drive in the unit's USB port (music, software
  updates, mods). Your zip is never changed.
- **Climate control:** open **Climate control** under the unit for the car's buttons: temperatures, fan, air direction, A/C, defrost,
  heated seats, windscreen and steering wheel. SYNC's Climate screen and this panel show and change the same settings. With the
  10" portrait screen SYNC only shows the temperatures (Ford's Climate screen for it is an unfinished draft). Switch it off on the
  **Features** page if your car's SYNC has no Climate screen.
- **Radio:** the car's radio is a separate module, so its "broadcast" plays in your browser while SYNC has a demo
  station on. Put your own `.mp3`, `.ogg`, `.m4a` or `.wav` files in `media/` (on Windows `app\media`; a name
  containing `fm` or `dab` is used for that station).
  On the **Radio** page you can put real FM stations on the air instead: choose a country and take stations from the
  table in your own firmware (frequency and RDS PI code), then type names and RadioText. Seek, tuning and SYNC's station
  list work with them. To test a radio logos update, copy `station_logos.img` to `/fs/images` and the new
  `fm_station_logo.db` over the one in `/fs/mp/resources/FM/station_logo` (Files page), and restart the unit.
- **Features:** change sound, Wi-Fi, the screen and, on Windows and Linux, performance mode at the next restart. Under *Room for apps and mods*,
  make `/fs/images` of the unit larger (4, 8 or 16 GB; the unit restarts twice and keeps its files), or choose what
  a new unit gets.
- **I2C:** change what the gyro, the accelerometer and the power chip report. You can also add chips of your own, even real ones on a USB adapter
  (experimental). See the [I2C guide](docs/i2c.md).
- **Screen** (on the Features page): 8", 6.5", 10" portrait (800 × 1280) or 10" landscape (1280 × 800). SYNC then shows its own
  design for that screen. The AsBuilt values this needs (brand, visual design, welcome animation) are set by themselves when the
  unit starts; your saved AsBuilt is not changed and counts again with the 8" screen. SYNC has the 10" portrait design for
  Ford only and the 10" landscape design for Lincoln only. The unit restarts twice after a change of the screen or of climate
  control, so that SYNC has stored it before it draws its home screen.
- **Network:** two sections. *Wi-Fi:* set up virtual open access points. Connect on the SYNC screen (Settings › Wi-Fi) to put the unit on the
  internet through your computer. WPA2 is not done yet.
  *Port forwarding:* reach a program in the unit, such as an SSH server or your own app, from your computer. The page lists
  the ports that are open in the unit and suggests a free port of your computer for each (22 becomes 8022, since ports below 1024 are
  usually reserved). Only your computer can connect, the unit must be on Wi-Fi, and SYNC's own firewall lets in TCP ports
  22, 23, 80, 443, 8080 and 5353–5354 only. For example, with the OpenSSH mod (by bigunclemax) installed and port 8022
  forwarded to 22: `ssh -i client_ed25519 -p 8022 root@127.0.0.1`; `scp` takes the port as `-P 8022`.
- **CAN / car:** the messages between the unit and the car, gear and speed, and what the unit sends to the cluster.
- **AsBuilt:** the unit's configuration (APIM 7D0). Import a Forscan/UCDS `.ab` file, edit, export and apply (the
  unit restarts twice to store it). Kept in `config/asbuilt.json`.
- **Mods:** install the [FMods](https://syncdb.fmods.net/mods) USB installer and FMods Tools (see below).
- **Files:** browse the unit's files, download and upload them, create files and folders, rename and delete. The
  system partition `/fs/mp` is read-only while the unit runs; the page offers to make it writable until the next
  start. Deleting outside `/fs/tmpfs` and the USB stick asks you to type the name: it can break the unit, and then
  only a new unit helps. Open it on the computer that runs the emulator.
- **Gamepad:** a USB gamepad in the unit that your keyboard drives from the Unit page (switch it on there; the card
  lists the keys). Games that read gamepads, such as FMods' Need for Speed: Underground 2, can be played. It is plugged
  in only while it is switched on (SYNC shows "This USB device is not supported" for it), and it shares the one USB
  port with the stick: while a stick is in, the gamepad is unplugged.
- **Terminal:** a root shell on the unit (QNX 6.6). Most tools are in `/fs/mp/bin`: start with
  `export PATH=$PATH:/fs/mp/bin:/fs/mp/usr/bin`. Only pages of the web interface itself can use it.

## FMods

On the Mods page, choose the FMods Installer zip from syncdb.fmods.net (only the exact published zip is accepted)
and, if you want, the FMods Tools zip, then press **Install**. synemu3 writes the installer straight to the unit (no
jailbreak needed), restarts it, installs FMods Tools from a virtual USB stick and restarts again; a few minutes in
all. Later mods install the usual way: choose the mod's zip as the USB stick, wait until it says it is done, and
eject the stick; the unit then restarts by itself. FMods Tools alone fills the car's 1 GB `/fs/images`: give the
unit more room first (Features page). synemu3 does not include any FMods files.

## Voice control

SYNC understands spoken commands once you add Ford's voice package, `5U5T-14G391-...` (16 languages; tested with
`5U5T-14G391-AT`). It is optional and takes about 2 GB. If the package lies in the same folder as the firmware,
`./install.sh` offers to add it. To add it later, stop the unit and run `./setup-voice.sh`
(Windows: `sync3-setup-voice.bat`). The unit keeps its settings and maps. Without the package the voice button does
nothing in SYNC.

## Navigation maps

Navigation is off until you add the map update that matches the unit. synemu3 was developed with the Europe update
3.2.25342: map packages `1U5T-14G421-BAN` to `-BJN`, voice packages `4U5T-14G422-BAN`, `-BCN`, `-BDN`, and the
licence `1U5T-14G424-BR`. Put the `.TAR.GZ` files in one folder, stop the unit, and run `./setup-navigation.sh`
(Windows: `sync3-setup-navigation.bat`). It adds the maps as extra partitions (about 41 GB on disk for Europe),
installs the licence and switches navigation on. Then set a position under Location.

## What works

| Part of the unit | Status | How |
|---|---|---|
| CPU, memory, timers, boot | ✅ | QEMU board model (2 × Cortex-A15, 2 GB); original QNX boot image with small patches |
| eMMC storage | ✅ | Board model; your firmware image with a patch layer and the unit's own writes on top; `/fs/images` up to 16 GB |
| FMods | ✅ | Installer written straight to the unit; mods from the virtual USB stick; the unit's own reboot request restarts it |
| Root shell | ✅ | Terminal page of the web interface (xterm.js), or `sh.py` |
| Gamepad | ✅ | A USB HID pad in the board model (it presents itself as a Logitech Dual Action); the Unit page maps keys to it |
| Park aids, reverse camera | ✅ | Gear and parking sensors as the car's CAN signals from `vmcu.py`; SYNC's own camera driver and screen, fed by a camera input in the board model (`tools/camera.py`) |
| File access | ✅ | Files page of the web interface, or `tools/qfiles.py`: a shared-memory device in the board model and a helper in the boot image (tens of MB/s) |
| Display, graphics, touch | ✅ | Replacement graphics libraries send OpenGL ES to the host, which draws with your GPU; 8", 6.5" and 10" screens |
| Start-up animation (H.264) | ✅ | Decoded on the host (VideoToolbox, Media Foundation or libavcodec) |
| Power, ignition, doors, CAN signals, clock | ✅ | `vmcu.py` plays the car's vehicle micro with the unit's own protocol |
| Outside temperature, distance and temperature units | ✅ | Sent as the car's CAN signals; the units answer SYNC's settings like the cluster does |
| Faceplate buttons and knobs | ✅ | Sent as the faceplate's button frames |
| AsBuilt configuration | ✅ | Answered from `config/asbuilt.json`: the values SYNC asks for at its start; which one is which was found by testing (`vmcu_oidmap.json`) |
| GPS, gyro, accelerometer | ✅ | Position from the web interface; speed and heading follow from how it moves (or `"speed"`, `"course"` in `out/glctl/gps.json`); the motion sensors report the car at rest, or the values you set on the I2C page |
| I2C chips of your own | ⚠️ experimental | Written in Python, or a real chip on a USB adapter (CH341A) or a Linux I2C bus; real chips are not tested yet. See the [guide](docs/i2c.md) |
| Voice button (steering wheel) | ⚠️ with the voice package | Sent over CAN as the instrument cluster does it; SYNC recognises the speech itself, once its data is added |
| Sound and microphone | ✅ | Board model of the three audio ports; the stock QNX driver runs unchanged |
| USB flash drive | ✅ | QEMU's USB controller in the OMAP5 layout; a zip becomes a FAT32 stick |
| Navigation | ⚠️ with maps | The original app, once maps are added; route guidance works when the position moves along the route |
| Wi-Fi | ⚠️ open networks | A model of the WiLink 8 chip, bridged to your computer's network |
| Wi-Fi network of the unit's own | ⚠️ experimental, 2.4 GHz | For mods that start one (SYNC itself does not). `python3 wifi_station.py NAME --password P` joins it as a simulated phone. On Linux, `sudo python3 wifi_phone.py NAME --password P --adapter wlan0` lets a real phone in through a Wi-Fi adapter that is not connected to another network. Tried with a Galaxy S25: wireless Android Auto with picture, touch and sound, with a mod that adds it and real Bluetooth |
| Climate control | ✅ | Two zones, with heated seats, windscreen and steering wheel. Only for the CGEA 1.3 generation of cars, which the default AsBuilt is (not CGEA 1.2 or C1MCA). No rear zone, no cooled seats; what AUTO and Max do is our own simple version |
| Radio (FM, DAB) | ⚠️ demo | Two demo stations played by the emulated car radio, or FM stations you choose; no presets for them |
| Instrument cluster | ⚠️ centre display | Turn, distance, roads, track and caller from SYNC drawn on the Unit page; no dials, warning lights or compass |
| Android Auto | ⚠️ wired | A phone on your computer's USB is passed to the unit (QEMU `usb-host`, needs libusb); SYNC's own Android Auto runs with it |
| Bluetooth | ⚠️ experimental | A Bluetooth chip for SYNC's own Bluetooth software. Off by default: switch it on under Features in the web interface. By itself it finds no phone; on Linux it can use your computer's adapter: stop the system's Bluetooth service, start the unit with `SYNEMU_BT=own ./start.sh` and run `sudo python3 bluetooth.py --adapter 0`. Calls have no sound |
| CarPlay | ❌ | |

Also missing: the other buttons of the steering wheel; the beep at a touch (the car's radio makes it); on the camera screen,
cross-traffic alert, guide lines and zoom (they come from modules that aren't emulated). The emulated unit starts more
slowly than a real one.

## Troubleshooting

- **Black screen at first:** the unit is still starting; the top bar and the Power card show how far it is.
- **It stays black:** look at `out/logs/console.log` (unit), `out/logs/glhost.log` (graphics) and
  `out/logs/vmcu.log` (car link); `./stop.sh --hard && ./start.sh` restarts everything.
- **"checksum does not match":** the package is not a supported version, or the download is damaged.

## License

GPL-2.0-or-later, see `LICENSE` and `NOTICE`. The board model is based on the omap5-uevm board of
[IDEmu](https://github.com/herrbimmer/IDEmu) (its GPL-2.0-or-later part); QEMU is GPL-2.0-or-later. The firmware you
supply stays under Ford's terms: do not share the contents of `out/`.

synemu3 is an independent hobby project, not affiliated with, endorsed by or sponsored by Ford or QNX. It contains no files,
program code or firmware of theirs. Use only firmware you have a right to use.
