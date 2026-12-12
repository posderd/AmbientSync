"""
system_probe.py
Dynamic hardware discovery, live resource telemetry, Windows 11 bus-conflict
auto-remediation, persistent JSON config, and Windows auto-start management.
Zero hardcoded laptop models, CPUs, GPUs, resolutions, or drive sizes.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Optional

try:
    import winreg
except ImportError:
    winreg = None

try:
    import psutil
except ImportError:
    psutil = None

try:
    import dxcam
except ImportError:
    dxcam = None


CONFLICTING_SERVICES: tuple[str, ...] = (
    "LightingService",
    "AsusAuraService",
    "ArmouryCrateService",
)

TASK_NAME = "AmbientSync_AutoStart"
RUN_REG_VALUE = "AmbientSync"


# =============================================================================
# Persistent Configuration
# =============================================================================
@dataclass
class AppConfig:
    region_mode: str = "full"  # "full", "center", "no_hud"
    monitor_mode: str = "auto"  # "auto" (active window) or "dev:out" e.g. "0:0"
    target_fps: int = 60
    smoothing_pct: int = 15  # 0% = instant, 95% = very slow smooth
    vibrancy: float = 1.35
    brightness_pct: int = 100
    dark_floor_pct: int = 8  # 0%..30% minimum readability floor for dark scenes
    minimize_to_tray: bool = True
    auto_stop_services: bool = True
    battery_saver: bool = True  # Auto-drop to 24 FPS when unplugged on battery
    sync_enabled: bool = True
    paused_color_hex: str = "#E0921B"  # Static color when Screen Sync is OFF
    paused_led_off: bool = False       # True = LEDs off when Screen Sync is OFF


def parse_hex_rgb(hex_str: str, fallback: tuple[int, int, int] = (224, 146, 27)) -> tuple[int, int, int]:
    s = (hex_str or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            pass
    return fallback


def get_config_path() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    folder = os.path.join(base, "AmbientSync")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "config.json")


def load_config() -> AppConfig:
    path = get_config_path()
    cfg = AppConfig()
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            for k, v in raw.items():
                if hasattr(cfg, k):
                    setattr(cfg, k, v)
    except Exception:
        pass
    return cfg


def save_config(cfg: AppConfig) -> None:
    try:
        path = get_config_path()
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(asdict(cfg), fh, indent=2)
    except Exception:
        pass


# =============================================================================
# Dynamic Hardware Discovery (Zero Hardcoding)
# =============================================================================
class _DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32),
        ("dmSpecVersion", ctypes.c_ushort),
        ("dmDriverVersion", ctypes.c_ushort),
        ("dmSize", ctypes.c_ushort),
        ("dmDriverExtra", ctypes.c_ushort),
        ("dmFields", ctypes.c_ulong),
        ("dmPositionX", ctypes.c_long),
        ("dmPositionY", ctypes.c_long),
        ("dmDisplayOrientation", ctypes.c_ulong),
        ("dmDisplayFixedOutput", ctypes.c_ulong),
        ("dmColor", ctypes.c_short),
        ("dmDuplex", ctypes.c_short),
        ("dmYResolution", ctypes.c_short),
        ("dmTTOption", ctypes.c_short),
        ("dmCollate", ctypes.c_short),
        ("dmFormName", ctypes.c_wchar * 32),
        ("dmLogPixels", ctypes.c_ushort),
        ("dmBitsPerPel", ctypes.c_ulong),
        ("dmPelsWidth", ctypes.c_ulong),
        ("dmPelsHeight", ctypes.c_ulong),
        ("dmDisplayFlags", ctypes.c_ulong),
        ("dmDisplayFrequency", ctypes.c_ulong),
        ("dmICMMethod", ctypes.c_ulong),
        ("dmICMIntent", ctypes.c_ulong),
        ("dmMediaType", ctypes.c_ulong),
        ("dmDitherType", ctypes.c_ulong),
        ("dmReserved1", ctypes.c_ulong),
        ("dmReserved2", ctypes.c_ulong),
        ("dmPanningWidth", ctypes.c_ulong),
        ("dmPanningHeight", ctypes.c_ulong),
    ]


@dataclass
class HardwareProfile:
    manufacturer: str
    model_title: str
    model_sku: str
    raw_product: str
    raw_family: str
    app_brand_title: str
    screen_badge: str
    cpu_name: str
    primary_gpu_line: str
    gpu_adapters: list[dict[str, Any]]
    display_resolution: str
    display_width: int
    display_height: int
    display_hz: int


def _read_reg_str(root: Any, subkey: str, value_name: str) -> str:
    if winreg is None:
        return ""
    try:
        with winreg.OpenKey(root, subkey, 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, value_name)
            return str(val).strip()
    except Exception:
        return ""


def _discover_display() -> tuple[int, int, int]:
    if sys.platform != "win32":
        return (1920, 1080, 60)
    try:
        dm = _DEVMODEW()
        dm.dmSize = ctypes.sizeof(_DEVMODEW)
        if ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):
            w = int(dm.dmPelsWidth) or 1920
            h = int(dm.dmPelsHeight) or 1080
            hz = int(dm.dmDisplayFrequency) or 60
            return (w, h, hz)
    except Exception:
        pass
    return (1920, 1080, 60)


def _discover_gpus() -> list[dict[str, Any]]:
    adapters: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    # 1. DXGI via dxcam.device_info() (fast, accurate VRAM & device index)
    if dxcam is not None:
        try:
            raw = dxcam.device_info()
            pattern = re.compile(
                r"Device\[(\d+)\]\s+Name:(.*?)\s+Dedicated\s+VRAM:(\d+)\s*(MB|GB|B)?",
                re.IGNORECASE,
            )
            for m in pattern.finditer(raw):
                idx = int(m.group(1))
                name = m.group(2).strip()
                vram_num = int(m.group(3))
                unit = (m.group(4) or "MB").upper()
                if unit == "GB":
                    vram_gb = float(vram_num)
                elif unit == "B":
                    vram_gb = vram_num / (1024 ** 3)
                else:
                    vram_gb = vram_num / 1024.0
                if name and "MICROSOFT BASIC" not in name.upper():
                    adapters.append({
                        "device_idx": idx,
                        "name": name,
                        "vram_gb": vram_gb,
                    })
                    seen_names.add(name.upper())
        except Exception:
            pass

    # 2. Enrich / fallback from Windows Display Class Registry
    if winreg is not None:
        base_key = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        for i in range(16):
            sub = f"{base_key}\\{i:04d}"
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub, 0, winreg.KEY_READ) as k:
                    name, _ = winreg.QueryValueEx(k, "DriverDesc")
                    name = str(name).strip()
                    if not name or "MICROSOFT BASIC" in name.upper():
                        continue
                    vram_bytes = 0
                    for vkey in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                        try:
                            val, _ = winreg.QueryValueEx(k, vkey)
                            if isinstance(val, bytes):
                                vram_bytes = int.from_bytes(val, "little", signed=False)
                            else:
                                vram_bytes = int(val)
                            if vram_bytes > 0:
                                break
                        except Exception:
                            continue
                    vram_gb = vram_bytes / (1024 ** 3) if vram_bytes > 0 else 0.0
                    upper = name.upper()
                    if upper not in seen_names:
                        adapters.append({
                            "device_idx": len(adapters),
                            "name": name,
                            "vram_gb": vram_gb,
                        })
                        seen_names.add(upper)
                    else:
                        # Update VRAM if DXGI reported 0
                        for a in adapters:
                            if a["name"].upper() == upper and a["vram_gb"] <= 0.1 and vram_gb > 0.1:
                                a["vram_gb"] = vram_gb
            except OSError:
                continue

    return adapters


def _clean_manufacturer(raw: str) -> str:
    up = raw.upper()
    if "ASUSTEK" in up or "ASUS" in up:
        return "ASUS"
    if "LENOVO" in up:
        return "LENOVO"
    if "HEWLETT" in up or up == "HP" or up.startswith("HP "):
        return "HP"
    if "MICRO-STAR" in up or "MSI" in up:
        return "MSI"
    if "ACER" in up:
        return "ACER"
    if "DELL" in up:
        return "DELL"
    if "GIGABYTE" in up:
        return "GIGABYTE"
    if "RAZER" in up:
        return "RAZER"
    cleaned = re.sub(r"\b(INC\.?|CORP\.?|CORPORATION|LTD\.?|COMPUTER|TECHNOLOGY|CO\.?)\b", "", raw, flags=re.I)
    return " ".join(cleaned.split()).upper() or "SYSTEM"


def _derive_branding(manufacturer: str, product: str, family: str) -> tuple[str, str, str]:
    """
    Derives (model_title, app_brand_title, screen_badge) purely from SMBIOS data.
    """
    mfg = _clean_manufacturer(manufacturer)
    prod_clean = product.strip()
    fam_clean = family.strip()

    # Choose the cleanest marketing name
    if prod_clean and prod_clean.lower() not in ("system product name", "to be filled by o.e.m."):
        # Remove internal SKU suffix if family is already descriptive (e.g., "ASUS TUF Gaming F15 FX507VU_FX507VU")
        base_name = re.sub(r"_[A-Za-z0-9\-]+$", "", prod_clean).strip()
        if mfg and not base_name.upper().startswith(mfg):
            model_title = f"{mfg} {base_name}".upper()
        else:
            model_title = base_name.upper()
    elif fam_clean:
        model_title = f"{mfg} {fam_clean}".upper() if not fam_clean.upper().startswith(mfg) else fam_clean.upper()
    else:
        model_title = f"{mfg} {platform.node()}".upper()

    # Keep title tidy if it contains a trailing long SKU code when a nicer series name exists
    tokens = model_title.split()
    if len(tokens) > 5:
        model_title = " ".join(tokens[:5])

    # Derive short series badge for the laptop screen graphic & top-left title
    upper_all = f"{model_title} {fam_clean.upper()}"
    known_series = (
        ("TUF", "TUF Ambilight"),
        ("ROG", "ROG Ambilight"),
        ("ZEPHYRUS", "ROG Ambilight"),
        ("STRIX", "ROG Ambilight"),
        ("LEGION", "Legion Ambilight"),
        ("LOQ", "LOQ Ambilight"),
        ("OMEN", "OMEN Ambilight"),
        ("VICTUS", "Victus Ambilight"),
        ("PREDATOR", "Predator Ambilight"),
        ("NITRO", "Nitro Ambilight"),
        ("ALIENWARE", "Alienware Ambilight"),
        ("BLADE", "Razer Ambilight"),
        ("AORUS", "AORUS Ambilight"),
        ("KATANA", "MSI Ambilight"),
        ("STEALTH", "MSI Ambilight"),
    )
    for badge, _ in known_series:
        if badge in upper_all:
            return (model_title, "AmbientSync", badge)

    fallback_badge = mfg[:8] if mfg else "RGB"
    return (model_title, "AmbientSync", fallback_badge)


def discover_hardware_profile() -> HardwareProfile:
    bios_key = r"HARDWARE\DESCRIPTION\System\BIOS"
    raw_mfg = _read_reg_str(winreg.HKEY_LOCAL_MACHINE, bios_key, "SystemManufacturer") if winreg else ""
    raw_prod = _read_reg_str(winreg.HKEY_LOCAL_MACHINE, bios_key, "SystemProductName") if winreg else ""
    raw_fam = _read_reg_str(winreg.HKEY_LOCAL_MACHINE, bios_key, "SystemFamily") if winreg else ""

    model_title, app_brand_title, screen_badge = _derive_branding(raw_mfg, raw_prod, raw_fam)

    cpu_name = (
        _read_reg_str(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            "ProcessorNameString",
        )
        if winreg
        else ""
    )
    cpu_name = " ".join(cpu_name.split()) or platform.processor() or "Unknown CPU"

    gpus = _discover_gpus()
    # Prefer discrete GPU for headline subtitle if available
    discrete = [
        g for g in gpus
        if any(tag in g["name"].upper() for tag in ("NVIDIA", "GEFORCE", "RTX", "GTX", "RADEON RX", "ARC"))
    ]
    headline_gpu = discrete[0] if discrete else (gpus[0] if gpus else None)
    if headline_gpu:
        vram_gb = float(headline_gpu.get("vram_gb", 0.0))
        if vram_gb >= 1.0:
            primary_gpu_line = f"{headline_gpu['name']}  •  {round(vram_gb)} GB VRAM"
        else:
            primary_gpu_line = headline_gpu["name"]
    else:
        primary_gpu_line = "Primary Display Adapter"

    w, h, hz = _discover_display()
    display_res = f"{w} × {h} ({hz}Hz) • Primary"

    # Dynamically extract alphanumeric hardware SKU (e.g. FX507VU, FA507NV, G614JI, 16ARX8)
    sku_match = re.findall(r"\b(?=[A-Z0-9\-]{4,14}\b)(?=.*[A-Z])(?=.*\d)[A-Z0-9\-]+\b", f"{raw_prod} {model_title}".upper())
    # Ignore generic terms like F15/A15/G16 when a longer exact SKU exists
    exact_skus = [s for s in sku_match if len(s) >= 5 and "_" not in s]
    if exact_skus:
        model_sku = exact_skus[0]
    elif sku_match:
        model_sku = sku_match[0]
    else:
        model_sku = re.sub(r"[^A-Z0-9]+", "_", model_title)[:24].strip("_") or "LAPTOP"

    return HardwareProfile(
        manufacturer=_clean_manufacturer(raw_mfg),
        model_title=model_title,
        model_sku=model_sku,
        raw_product=raw_prod,
        raw_family=raw_fam,
        app_brand_title=app_brand_title,
        screen_badge=screen_badge,
        cpu_name=cpu_name,
        primary_gpu_line=primary_gpu_line,
        gpu_adapters=gpus,
        display_resolution=display_res,
        display_width=w,
        display_height=h,
        display_hz=hz,
    )


class ResourceMonitor:
    """Low-overhead live CPU %, RAM, and System Drive storage monitor."""

    def __init__(self) -> None:
        self._proc = psutil.Process(os.getpid()) if psutil is not None else None
        self._cpu_count = max(1, os.cpu_count() or 1)
        if self._proc is not None:
            try:
                self._proc.cpu_percent(interval=None)
            except Exception:
                pass
        self._sys_drive = (os.environ.get("SystemDrive", "C:") + "\\") if sys.platform == "win32" else "/"

    def sample(self) -> tuple[float, str, str]:
        cpu_pct = 0.0
        if self._proc is not None:
            try:
                cpu_pct = self._proc.cpu_percent(interval=None) / float(self._cpu_count)
            except Exception:
                cpu_pct = 0.0

        ram_str = "— / — GB"
        if psutil is not None:
            try:
                vm = psutil.virtual_memory()
                ram_str = f"{vm.used / (1024 ** 3):.1f} / {vm.total / (1024 ** 3):.1f} GB"
            except Exception:
                pass

        storage_str = "— / — GB"
        try:
            du = shutil.disk_usage(self._sys_drive)
            storage_str = f"{du.used / (1024 ** 3):.1f} / {du.total / (1024 ** 3):.1f} GB"
        except Exception:
            pass

        return (cpu_pct, ram_str, storage_str)


# =============================================================================
# Windows 11 Bus Conflict Auditor & Auto-Stopper
# =============================================================================
@dataclass
class ConflictReport:
    dynamic_lighting_on: bool = False
    running_services: list[str] = field(default_factory=list)
    auto_stopped_services: list[str] = field(default_factory=list)

    @property
    def is_clear(self) -> bool:
        return not self.dynamic_lighting_on and len(self.running_services) == 0

    @property
    def short_status(self) -> str:
        if self.is_clear:
            return "Bus Clear"
        parts: list[str] = []
        if self.dynamic_lighting_on:
            parts.append("Dynamic Lighting ON")
        if self.running_services:
            parts.append(f"{len(self.running_services)} Service(s) Active")
        return " | ".join(parts)

    @property
    def detail_text(self) -> str:
        if self.is_clear:
            if self.auto_stopped_services:
                return f"Bus Clear (auto-stopped: {', '.join(self.auto_stopped_services)})"
            return "Bus Clear — no conflicting lighting services or Dynamic Lighting lock."
        lines: list[str] = []
        if self.dynamic_lighting_on:
            lines.append("• Windows 11 Dynamic Lighting is ON (Settings > Personalization > Dynamic Lighting).")
        if self.running_services:
            lines.append(f"• Running ASUS services: {', '.join(self.running_services)}.")
        return "\n".join(lines)


def is_user_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


class BusConflictManager:
    @staticmethod
    def check_dynamic_lighting() -> bool:
        if winreg is None:
            return False
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Lighting",
                0,
                winreg.KEY_READ,
            ) as key:
                val, _ = winreg.QueryValueEx(key, "AmbientLightingEnabled")
                return int(val) == 1
        except Exception:
            return False

    @staticmethod
    def disable_dynamic_lighting() -> bool:
        """Disables Windows 11 Dynamic Lighting for the current user (HKCU, no UAC needed)."""
        if winreg is None:
            return False
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Lighting") as key:
                winreg.SetValueEx(key, "AmbientLightingEnabled", 0, winreg.REG_DWORD, 0)
            return True
        except Exception:
            return False

    @staticmethod
    def query_running_services() -> list[str]:
        if sys.platform != "win32":
            return []
        running: list[str] = []
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        state_re = re.compile(r"STATE\s*:\s*\d+\s+RUNNING", re.IGNORECASE)

        for svc in CONFLICTING_SERVICES:
            try:
                proc = subprocess.run(
                    ["sc", "query", svc],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    creationflags=creation_flags,
                )
                if proc.returncode == 0 and state_re.search(proc.stdout):
                    running.append(svc)
            except Exception:
                continue
        return running

    @classmethod
    def run_audit(cls, auto_stopped: Optional[list[str]] = None) -> ConflictReport:
        return ConflictReport(
            dynamic_lighting_on=cls.check_dynamic_lighting(),
            running_services=cls.query_running_services(),
            auto_stopped_services=list(auto_stopped or []),
        )

    @classmethod
    def stop_conflicting_services(cls, elevate_if_needed: bool = True) -> ConflictReport:
        """
        Automatically stops any running ASUS lighting services at startup.
        Runs silently if already elevated; otherwise triggers a single hidden
        UAC elevation for `sc stop` / `net stop` and waits briefly for confirmation.
        """
        running = cls.query_running_services()
        if not running:
            return cls.run_audit()

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        if is_user_admin():
            for svc in running:
                try:
                    subprocess.run(
                        ["sc", "stop", svc],
                        capture_output=True,
                        timeout=3.0,
                        creationflags=creation_flags,
                    )
                except Exception:
                    pass
        elif elevate_if_needed and sys.platform == "win32":
            cmd_chain = " & ".join(f'net stop "{s}" /y' for s in running)
            try:
                # ShellExecuteW returns > 32 on success (user accepted UAC)
                rc = ctypes.windll.shell32.ShellExecuteW(
                    None,
                    "runas",
                    "cmd.exe",
                    f"/c {cmd_chain}",
                    None,
                    0,  # SW_HIDE
                )
                if rc <= 32:
                    return cls.run_audit()
            except Exception:
                return cls.run_audit()
        else:
            return cls.run_audit()

        # Wait up to 3.0 seconds for Windows SCM to transition services to STOPPED
        deadline = time.perf_counter() + 3.0
        remaining = running
        while time.perf_counter() < deadline:
            remaining = cls.query_running_services()
            if not remaining:
                break
            time.sleep(0.25)

        stopped = [s for s in running if s not in remaining]
        return ConflictReport(
            dynamic_lighting_on=cls.check_dynamic_lighting(),
            running_services=remaining,
            auto_stopped_services=stopped,
        )


# =============================================================================
# Windows Boot Auto-Start Manager
# =============================================================================
class AutoStartManager:
    @staticmethod
    def _launch_command() -> tuple[str, str]:
        if getattr(sys, "frozen", False):
            return (sys.executable, "--minimized")
        exe = sys.executable
        if exe.lower().endswith("python.exe"):
            pw = exe[:-10] + "pythonw.exe"
            if os.path.exists(pw):
                exe = pw
        script = os.path.abspath(sys.argv[0])
        return (exe, f'"{script}" --minimized')

    @classmethod
    def is_enabled(cls) -> bool:
        # 1. Check elevated Scheduled Task
        if sys.platform == "win32":
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            try:
                proc = subprocess.run(
                    ["schtasks", "/Query", "/TN", TASK_NAME],
                    capture_output=True,
                    timeout=1.5,
                    creationflags=creation_flags,
                )
                if proc.returncode == 0:
                    return True
            except Exception:
                pass

        # 2. Check HKCU Run key
        if winreg is not None:
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run",
                    0,
                    winreg.KEY_READ,
                ) as k:
                    winreg.QueryValueEx(k, RUN_REG_VALUE)
                    return True
            except Exception:
                pass
        return False

    @classmethod
    def set_enabled(cls, enabled: bool) -> bool:
        if sys.platform != "win32":
            return False

        exe, args = cls._launch_command()
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        if not enabled:
            # Remove both Scheduled Task (if permitted) and HKCU Run entry
            try:
                subprocess.run(
                    ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
                    capture_output=True,
                    timeout=2.0,
                    creationflags=creation_flags,
                )
            except Exception:
                pass
            if winreg is not None:
                try:
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion\Run",
                        0,
                        winreg.KEY_SET_VALUE,
                    ) as k:
                        winreg.DeleteValue(k, RUN_REG_VALUE)
                except Exception:
                    pass
            return True

        # Enable: prefer high-privilege Scheduled Task if admin (zero UAC at boot!)
        if is_user_admin():
            tr = f'"{exe}" {args}'
            try:
                proc = subprocess.run(
                    [
                        "schtasks",
                        "/Create",
                        "/TN",
                        TASK_NAME,
                        "/TR",
                        tr,
                        "/SC",
                        "ONLOGON",
                        "/RL",
                        "HIGHEST",
                        "/F",
                    ],
                    capture_output=True,
                    timeout=3.0,
                    creationflags=creation_flags,
                )
                if proc.returncode == 0:
                    return True
            except Exception:
                pass

        # Standard HKCU Run fallback (no UAC required)
        if winreg is not None:
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run",
                    0,
                    winreg.KEY_SET_VALUE,
                ) as k:
                    winreg.SetValueEx(k, RUN_REG_VALUE, 0, winreg.REG_SZ, f'"{exe}" {args}')
                return True
            except Exception:
                pass
        return False


# =============================================================================
# AC vs. Battery Power Awareness
# =============================================================================
def get_battery_state() -> tuple[bool, int]:
    """
    Returns (on_battery, percent).
    Safely returns (False, 100) on desktop PCs without a battery sensor.
    """
    if psutil is not None:
        try:
            bat = psutil.sensors_battery()
            if bat is not None:
                on_bat = bat.power_plugged is False
                pct = max(0, min(100, int(round(bat.percent))))
                return (on_bat, pct)
        except Exception:
            pass
    return (False, 100)


# =============================================================================
# Passive GitHub Releases Update Checker (https://github.com/posderd/AmbientSync)
# =============================================================================
GITHUB_REPO = "posderd/AmbientSync"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"
GITHUB_LATEST_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"


def _parse_semver(tag: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", tag or "")]
    return tuple(nums) if nums else (0,)


def check_github_update(current_version: str, timeout: float = 6.0) -> dict[str, Any]:
    """
    On-demand passive check against GitHub Releases API for posderd/AmbientSync.
    """
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        GITHUB_LATEST_API,
        headers={
            "User-Agent": "AmbientSync-UpdateCheck",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(256 * 1024).decode("utf-8", errors="replace"))
        latest_tag = str(data.get("tag_name") or data.get("name") or "").strip()
        html_url = str(data.get("html_url") or f"{GITHUB_REPO_URL}/releases").strip()
        if not latest_tag:
            return {
                "status": "no_releases",
                "latest_tag": "",
                "release_url": f"{GITHUB_REPO_URL}/releases",
                "message": "No published releases found on GitHub yet.",
            }
        if _parse_semver(latest_tag) > _parse_semver(current_version):
            return {
                "status": "update_available",
                "latest_tag": latest_tag,
                "release_url": html_url,
                "message": f"Update available: {latest_tag} (installed: {current_version}).",
            }
        return {
            "status": "up_to_date",
            "latest_tag": latest_tag,
            "release_url": html_url,
            "message": f"Up to date ({current_version}).",
        }
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "status": "no_releases",
                "latest_tag": "",
                "release_url": f"{GITHUB_REPO_URL}/releases",
                "message": "No GitHub Releases published yet on posderd/AmbientSync.",
            }
        return {
            "status": "error",
            "latest_tag": "",
            "release_url": f"{GITHUB_REPO_URL}/releases",
            "message": f"GitHub API returned HTTP {exc.code}.",
        }
    except Exception as exc:
        return {
            "status": "error",
            "latest_tag": "",
            "release_url": f"{GITHUB_REPO_URL}/releases",
            "message": f"Could not reach GitHub ({exc}).",
        }
