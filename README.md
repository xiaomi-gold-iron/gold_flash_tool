# Gold Flash Tool

Desktop flashing utility for **Redmi Note 13 5G**, **Redmi Note 13R Pro**, and **POCO X6 Neo** (gold/iron). 
Connects directly over MediaTek Preloader USB without needing fastboot or an authorized Xiaomi service account.

> [!CAUTION]
> Flashing, erasing, or modifying critical partitions can brick your device or wipe user data. Back up critical partitions before making changes, double-check that any firmware matches your exact device model, and do not unplug the USB cable while an operation is running.

## Features

| Section | What it does |
| --- | --- |
| **Device** | Connect or disconnect a powered-off phone in Preloader mode, choose how Windows reaches it (COM port, UsbDk, or Auto), monitor USB link status, inspect SoC/hardware/storage details, and reboot straight to **Fastboot** or **System**. Switch the active boot slot or perform a factory reset that erases userdata, metadata, and cache. |
| **Firmware** | Load a MediaTek scatter `.txt` file from an extracted Xiaomi fastboot ROM, verify partition sizes and available images, and flash to the active slot, the inactive slot (`Invert slot`), or both A/B slots (`Flash both slots`). |
| **Partitions** | Browse and search the device's GPT partition table. Dump partitions to `.img`/`.bin` files, write custom images back, or erase individual partitions. |
| **Quick tools** | One-click backup of critical calibration and persist partitions (NVRAM, NVDATA, protect, proinfo, persist, seccfg, etc.), export the GPT layout to JSON, **instant bootloader unlock**, and **lock-state spoofing**. |
| **Console** | Real-time Preloader/DA logs, error details, log export, and transfer progress in the status footer. |
| **Credits & Updates** | View project contributors and check for new versions from the app header, with minimizable background update downloads. |

## Requirements, Downloads, and Installation

- A supported device (`gold` / `iron`) capable of entering MediaTek Preloader mode, a reliable data USB cable, and a Windows, Linux, or macOS PC.
- For full firmware flashes, an **official** Xiaomi fastboot ROM package extracted locally.
- The OS-specific USB drivers or permissions listed below.

Download the latest build for your platform from [GitHub Releases](https://github.com/ayusc/gold_flash_tool/releases/latest):

| Platform | Release asset |
| --- | --- |
| Windows (64-bit) | `GoldFlashTool.exe` |
| Linux (x86_64) | `GoldFlashTool-x86_64.AppImage` |
| macOS (Apple Silicon) | `GoldFlashTool-macOS-arm64.dmg` |
| macOS (Intel) | `GoldFlashTool-macOS-x86_64.dmg` |

### Windows USB drivers

1. Install the **MediaTek USB VCOM / Preloader drivers** so Windows recognizes the phone when plugged in powered off. ([MediaTek USB VCOM driver guide](https://teamandroid.com/download-mediatek-usb-vcom-drivers/))
2. Launch `GoldFlashTool.exe`. The **Connection** setting on the **Device** page starts on **COM port**, which needs no other driver.
3. Only if you want to use the **UsbDk** or **Auto** setting, also install **UsbDk** (from the GitHub Releases page linked on the site) so the tool can claim raw USB access. ([UsbDk downloads](https://usbdk.com/))

| Connection | How it reaches the phone |
| --- | --- |
| **COM port** (default) | Uses only the MediaTek VCOM port. |
| **UsbDk** | Uses only raw USB access through UsbDk. |
| **Auto (UsbDk, then COM)** | Tries UsbDk first, then the COM port. This can be too slow for a phone that still boots normally, because it leaves Preloader mode after about 1.5 seconds. |

The setting is Windows-only and is remembered between starts. If the Console reports that raw USB access was blocked, switch to **COM port**, or right-click the app and run it as Administrator with UsbDk installed.

### Linux USB access

Make sure `libusb-1.0` is installed and grant your user session permission to access MediaTek USB devices (`0e8d`). On systemd-based distributions, add the udev rule below and reload udev before plugging the phone in ([ArchWiki udev guide](https://wiki.archlinux.org/title/Udev#Allowing_regular_users_to_use_devices)):

```bash
sudo tee /etc/udev/rules.d/70-gold-flash-tool.rules >/dev/null <<'EOF_RULE'
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="0e8d", TAG+="uaccess"
EOF_RULE
sudo udevadm control --reload
```

Mark the AppImage executable and run it:

```bash
chmod +x GoldFlashTool-x86_64.AppImage
./GoldFlashTool-x86_64.AppImage
```

### macOS installation and USB access

1. Open the DMG matching your Mac architecture (Apple Silicon or Intel) and drag **GoldFlashTool.app** into **Applications**.
2. Open **GoldFlashTool** from **Applications**. Because the app is not notarized, macOS may ask you to allow it in System Settings — see [Apple's guide on opening unverified apps](https://support.apple.com/en-us/102445).
3. Plug in the phone when ready. On Apple Silicon MacBooks, unlock the Mac and approve the USB accessory prompt if asked ([Apple's USB accessory guide](https://support.apple.com/en-us/102282)).

The macOS bundle ships with `libusb` built in and falls back to `/dev/cu.usbmodem*` serial ports when macOS creates one. If the Console says the port is busy, close any other flashing or serial tools and reconnect the cable.

### Running from source

Clone the repository and run the commands below from the project root. The same USB driver and permission steps still apply.

**Windows (PowerShell)**

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

**Linux**

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

**macOS**

```bash
brew install libusb
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

## Connecting a phone

1. Disconnect the USB cable and power the phone off completely.
2. On the **Device** page, click **Connect phone**. On Windows, choose the **Connection** setting first; it is locked while the tool is waiting or connected.
3. Plug the USB cable in without pressing any volume or power buttons, and wait until the header badge switches to **Connected**.
4. Switch to **Partitions** to inspect/dump the GPT layout, or **Firmware** to load a scatter file.

If the port shows up briefly and drops or fails the handshake, check the **Console** tab for the exact error. Most connection issues come down to missing drivers/udev permissions, a charge-only cable, or using a hub instead of a direct USB port. On Windows, also close other flashing tools and extra copies of this app, since only one program can use the COM port at a time.

## Credits

- [Ayus](https://github.com/ayusc) — Authentication bypass, DA integration, and bootloader unlock exploit.
- [bkerler](https://github.com/bkerler) — Author of [mtkclient](https://github.com/bkerler/mtkclient), on top of which the tool is built.
- [ukriu](https://github.com/ukriu) — UI development and general improvements.
- [R0rt1z2](https://github.com/R0rt1z2) — For [kaeru](https://github.com/R0rt1z2) and [liblk](https://github.com/R0rt1z2/liblk).

## License

Licensed under the [GNU General Public License v3](LICENSE).
