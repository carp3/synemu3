# Linux version on Windows, in WSL

The [Windows package](../README.md#windows) is the easy way to run synemu3 on Windows. The Linux version also runs there,
in the Windows Subsystem for Linux (WSL 2). That is useful if you want to change the code or build it yourself.

Tested with WSL 3.0.5 and Ubuntu 26.04 on Windows 11, on one laptop (Core i5-8365U, 8 GB for WSL).

## Setting up

1. Install WSL with Ubuntu: in PowerShell as administrator run `wsl --install -d Ubuntu`, restart the computer, open
   *Ubuntu* and choose a user name and password.
2. Clone and install in Ubuntu, **in your Linux home directory**. Files under `/mnt/c` are much slower to reach. The
   firmware package can stay on the Windows disk:

   ```bash
   sudo apt-get update
   cd ~
   git clone https://github.com/carp3/synemu3.git
   cd synemu3
   ./install.sh /mnt/c/Users/YOU/Downloads/NU5T-14G381-AE.tar.gz
   ```

   The installer asks for your Ubuntu password when it installs packages. A new Ubuntu installs updates in the background
   first; the installer waits for that.

## Running

As on Linux: `./start.sh`, `./web.sh`, `./stop.sh`. The unit's screen opens in a window of its own on the Windows
desktop, sound uses the Windows speakers, and `./web.sh` opens your Windows browser.

Don't run the Windows package at the same time: both use a lot of CPU and the same port for the web interface.
Stop the unit with `./stop.sh` before you close the last Ubuntu window, run `wsl --shutdown` or restart Windows.

## Graphics

`glhost.sh` makes Mesa draw with the graphics card of Windows (Direct3D 12). `out/logs/glhost.log` names it, for example
`D3D12 (Intel(R) UHD Graphics 620)`. If the screen stays black or looks wrong, let the CPU draw:

```bash
GALLIUM_DRIVER=llvmpipe ./start.sh
```

## Bluetooth (experimental)

The Windows package cannot use your computer's Bluetooth adapter; the Linux version in WSL can, handed over by
[usbipd-win](https://github.com/dorssel/usbipd-win). Windows itself has no Bluetooth in the meantime.

1. Install usbipd-win in Windows. `usbipd list` shows the adapter and its bus ID, for example `2-10`. In PowerShell as
   administrator, once: `usbipd bind --busid 2-10`.
2. In Ubuntu: `sudo modprobe vhci-hcd; sudo modprobe btusb`.
3. In PowerShell: `usbipd attach --wsl --busid 2-10`. `/sys/class/bluetooth/hci0` must appear in Ubuntu. An Intel adapter also
   needs its firmware files in `/lib/firmware/intel`; `sudo dmesg` names the missing one.
4. If it runs, stop Ubuntu's own service: `sudo systemctl stop bluetooth`.
5. Switch Bluetooth on under Features in the web interface. Then `SYNEMU_BT=own ./start.sh`, and in a second window `sudo python3 bluetooth.py --adapter 0`.
6. Afterwards give the adapter back to Windows: `usbipd detach --busid 2-10`.

Pairing, reconnecting after a restart of the unit and music worked with a Galaxy S25 on the laptop above, but **the music breaks
up there**: after some minutes a third of the time was silent. That laptop is too slow for it.

## Limits

- WSL doesn't see the computer's USB devices by itself. Android Auto worked in a test with a phone handed over by
  [usbipd-win](https://github.com/dorssel/usbipd-win), but slowly on that laptop: 5 to 12 pictures a second. There is
  no guide for that yet.
- On that laptop all sound from WSL stopped a few times during Android Auto tests; the cause is not known. Stopping the
  unit brought it back.
