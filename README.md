<div align="center">
  <img src="assets/ambientsync_logo.png" alt="AmbientSync" width="96" height="96" />
  <h1>AmbientSync</h1>
  <p><strong>Real-time screen-reactive RGB keyboard lighting for Windows 10 &amp; 11.</strong><br />
  No vendor bloat. No background circus. Just 60 Hz screen sync.</p>

  <p>
    <a href="https://github.com/posderd/AmbientSync/releases/latest">
      <img src="https://img.shields.io/github/v/release/posderd/AmbientSync?style=flat-square&color=E5A43B&labelColor=18191E" alt="Latest Release" />
    </a>
    <a href="https://github.com/posderd/AmbientSync/releases">
      <img src="https://img.shields.io/github/downloads/posderd/AmbientSync/total?style=flat-square&color=36D399&labelColor=18191E" alt="Total Downloads" />
    </a>
    <img src="https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-38BDF8?style=flat-square&labelColor=18191E" alt="Windows 10/11 x64" />
    <a href="LICENSE">
      <img src="https://img.shields.io/github/license/posderd/AmbientSync?style=flat-square&color=8B949E&labelColor=18191E" alt="MIT License" />
    </a>
  </p>

  <p>
    <a href="https://github.com/posderd/AmbientSync/releases/latest"><strong>Download Installer</strong></a>
    &nbsp;&middot;&nbsp;
    <a href="#what-it-does">Features</a>
    &nbsp;&middot;&nbsp;
    <a href="#hardware-support">Hardware</a>
    &nbsp;&middot;&nbsp;
    <a href="#install--uninstall">Install</a>
    &nbsp;&middot;&nbsp;
    <a href="#troubleshooting">Troubleshooting</a>
  </p>

  <br />

  <img src="docs/preview.png" alt="AmbientSync Interface" width="900" />
</div>

<br />

I built **AmbientSync** because vendor RGB apps (like Armoury Crate) shouldn't eat 400+ MB of RAM and run six background services just to make your keyboard match what's on screen.

It captures your display on the GPU with **DXGI Desktop Duplication** (`~6.7 ms` frame capture), pushes colors straight to your keyboard controller on a separate non-blocking thread (`~1.7 ms` writes on ASUS ATKACPI), and stays around **1.5–2.5% CPU** in the background. Everything — model name, CPU, GPU, display refresh rate, and RGB bus — is detected automatically on launch.

---

## What It Does

* **Smooth 60 Hz Screen Sync:** Decouples screen capture from hardware writes using a latest-frame mailbox, so slow EC/HID frames never queue up or cause lag. Falls back automatically from **DXGI** to **WGC** or **MSS** if a game or hybrid GPU blocks duplication.
* **Multi-Monitor & Crop Modes:** Pick **Full Screen**, **Center Play Area**, or **Ignore Bottom HUD** (skips taskbars and game HUDs). Set **Monitor** to **Auto (Active Window)** to follow whichever display you're actually using, or lock it to one monitor.
* **Live Color Tuning:** Dial in **Update Rate** (`15–60 FPS`), **Transition Smoothing** (`0–95%`), **Color Vibrancy** (`0.50x–2.20x`), **Brightness Cap**, and **Dark Floor** (`0–30%`) so pitch-black games or dark-mode editors still leave your keys readable.
* **Global Hotkey (<kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>A</kbd>):** Toggle sync on/off mid-game without alt-tabbing. Uses native Win32 `RegisterHotKey` (no low-level keyboard hooks, so anti-cheat doesn't care).
* **Works When Sync Is Off:** Pick a static color with the **When Off** swatch (or hit **LEDs Off**) so you don't need Armoury Crate installed just to keep a normal backlight while working.
* **Battery Aware:** Flip **Battery Saver** on to automatically cap sync to `24 FPS` when unplugged, then jump right back to `60 FPS` on AC power.
* **Set-and-Forget Reliability:**
  * Clicking the icon again wakes the running tray window instead of opening a second copy.
  * Automatically pauses lighting on Sleep or <kbd>Win</kbd> + <kbd>L</kbd> lock screen, then re-initializes DXGI and your RGB driver on wake so the keyboard doesn't freeze.
  * Optionally stops conflicting ASUS lighting services on launch so colors never flicker.
  * Silent rotating logs (`%LOCALAPPDATA%\AmbientSync\logs\`) and an on-demand **Check for Updates** button tucked inside the bottom-right gear menu.

---

## Hardware Support

AmbientSync probes these lighting backends automatically in order:

| Priority | Devices | Backend | Notes |
| :---: | :--- | :--- | :--- |
| **1** | ASUS TUF & compatible ROG laptops | `ATKACPI` (`RAM 0xB3`) | Fastest path (`~1.7 ms`). Writes to volatile RAM, not EEPROM. |
| **2** | ASUS Aura USB keyboards | Aura USB HID (`0x0B05`) | Direct `0x5D 0xB3` HID reports. |
| **3** | Lenovo Legion, HP Omen, Acer Predator, MSI, Razer, Win11 RGB | Microsoft HID `LampArray` (`0x0059`) | Standard Windows 11 lighting protocol. |
| **4** | Any OpenRGB-supported device | OpenRGB SDK (`127.0.0.1:6742`) | Automatic fallback when OpenRGB's SDK Server is running. |

---

## Install & Uninstall

### Install
1. Grab **`AmbientSync_Setup.exe`** from the [**Latest Release**](https://github.com/posderd/AmbientSync/releases/latest).
2. Run the setup wizard. You can optionally add a Desktop shortcut and enable silent auto-start on login (minimized to tray, no UAC popup on boot).

> [!NOTE]
> Because this is an unsigned indie open-source build, Windows SmartScreen will show *"Windows protected your PC"* the first time you run the installer. Click **More info → Run anyway**. You can verify the file against the SHA-256 hash on the Release page first:
> ```powershell
> Get-FileHash .\AmbientSync_Setup.exe -Algorithm SHA256
> ```

### Clean Uninstall
Uninstall normally from **Windows Settings → Apps → Installed Apps → AmbientSync**. Before removing files, the uninstaller automatically:
1. Closes AmbientSync and resets your keyboard to a clean static color (`--restore-lighting`).
2. Starts stock ASUS lighting services back up if they exist on your machine.
3. Removes all Windows Startup tasks and registry entries, then asks if you want to wipe saved settings/logs.

---

## Shortcuts & CLI Flags

| Input | What it does |
| :--- | :--- |
| <kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>A</kbd> | Toggle Screen Sync **ON / OFF** from anywhere |
| Bottom-right **Gear** icon | Hardware RGB Test (`R → G → B`), Re-Init Driver, Custom Laptop PNG, Disable Win11 Dynamic Lighting, Check for Updates, Open Logs |
| `AmbientSync.exe --minimized` | Launch straight to the system tray |
| `AmbientSync.exe --restore-lighting` | Headless reset to static keyboard lighting (used by the uninstaller) |

---

## Build from Source

<details>
<summary><strong>Click to expand local run &amp; installer build steps</strong></summary>

<br />

**Requirements:** Windows 10/11 (64-bit), Python 3.10+, and [Inno Setup 6](https://jrsoftware.org/isdl.php) (only needed to compile the installer).

**Run from source:**
```powershell
git clone https://github.com/posderd/AmbientSync.git
cd AmbientSync
python -m venv venv
.\venv\Scripts\pip.exe install -r requirements.txt
.\venv\Scripts\python.exe AmbientSync.py
```

**Compile `release\AmbientSync_Setup.exe`:**
```powershell
.\venv\Scripts\python.exe build_installer.py
```
This builds a standalone `--onedir` package with native Windows version metadata (`installer/version_info.txt`) and compiles `installer/AmbientSync.iss` into `release\AmbientSync_Setup.exe`.

</details>

---

## Troubleshooting

<details>
<summary><strong>Keyboard flickers or fights between two colors</strong></summary>
<br />
Another app is writing to your keyboard at the same time. Open the bottom-right <strong>Gear</strong> menu and click <strong>Stop Conflicting ASUS Services</strong> and <strong>Disable Win11 Dynamic Lighting</strong>, and leave <strong>Auto-Stop ASUS Services</strong> enabled.
</details>

<details>
<summary><strong>Sync freezes in an exclusive fullscreen game or after Sleep</strong></summary>
<br />
AmbientSync automatically falls back to WGC and re-initializes drivers ~1.5 seconds after wake. If a specific game or laptop EC still gets stuck, click <strong>Gear → Re-Init Driver &amp; Capture</strong>. If it keeps happening, grab <code>%LOCALAPPDATA%\AmbientSync\logs\ambientsync.log</code> (via <strong>Gear → Open Logs Folder</strong>) and open an <a href="https://github.com/posderd/AmbientSync/issues/new/choose">issue</a>.
</details>

---

## License

MIT — see [`LICENSE`](LICENSE).
