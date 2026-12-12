"""
build_installer.py (Developer Build Tool — Not Shipped to End-Users)
Builds the native Windows installer: release\AmbientSync_Setup.exe

Steps performed automatically:
  1. Verifies required Python build dependencies (PyInstaller + runtime libs).
  2. Compiles dist\AmbientSync\AmbientSync.exe using PyInstaller --onedir
     with full --collect-all PySide6 (zero missing DLLs), custom AS icon,
     and native Windows PE version metadata (zero Python shown in Task Manager).
  3. Locates Inno Setup 6 (ISCC.exe) — installing via winget if not present —
     and compiles installer\AmbientSync.iss into release\AmbientSync_Setup.exe.

Usage:
    python build_installer.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys


ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
INSTALLER_DIR = os.path.join(ROOT_DIR, "installer")
ISS_PATH = os.path.join(INSTALLER_DIR, "AmbientSync.iss")
VERSION_FILE = os.path.join(INSTALLER_DIR, "version_info.txt")
ICON_FILE = os.path.join(ROOT_DIR, "assets", "ambientsync.ico")
REQ_FILE = os.path.join(ROOT_DIR, "requirements.txt")
OUTPUT_SETUP = os.path.join(ROOT_DIR, "release", "AmbientSync_Setup.exe")


def run_step(cmd: list[str], label: str) -> None:
    print(f"\n==> {label}")
    print("    " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
    proc = subprocess.run(cmd, cwd=ROOT_DIR)
    if proc.returncode != 0:
        raise SystemExit(f"\n[ERROR] Step failed with exit code {proc.returncode}: {label}")


def find_iscc() -> str | None:
    on_path = shutil.which("ISCC") or shutil.which("iscc")
    if on_path:
        return on_path
    candidates = [
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Inno Setup 6", "ISCC.exe"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Inno Setup 6", "ISCC.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6", "ISCC.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def ensure_inno_setup() -> str:
    iscc = find_iscc()
    if iscc:
        return iscc
    print("\n==> Inno Setup 6 not found. Installing via winget...")
    proc = subprocess.run(
        [
            "winget", "install", "-e", "--id", "JRSoftware.InnoSetup",
            "--accept-package-agreements", "--accept-source-agreements",
        ]
    )
    iscc = find_iscc()
    if proc.returncode == 0 and iscc:
        return iscc
    raise SystemExit(
        "\n[ACTION NEEDED] Inno Setup 6 was not detected automatically.\n"
        "Install it once from https://jrsoftware.org/isdl.php, then re-run:\n"
        "    python build_installer.py"
    )


def main() -> None:
    if sys.platform != "win32":
        raise SystemExit("build_installer.py must be run on Windows.")

    print("============================================================")
    print("  AmbientSync v3.5.0 — Native Windows Installer Builder")
    print("============================================================")

    # 1. Ensure runtime deps + PyInstaller are installed in current Python/venv
    run_step(
        [sys.executable, "-m", "pip", "install", "-r", REQ_FILE, "pyinstaller", "--quiet"],
        "1/3 Ensuring dependencies & PyInstaller",
    )

    # 2. Clean old build/dist folders and compile native --onedir AmbientSync.exe
    for old_dir in ("build", "dist"):
        target = os.path.join(ROOT_DIR, old_dir)
        if os.path.isdir(target):
            shutil.rmtree(target, ignore_errors=True)

    run_step(
        [
            sys.executable, "-m", "PyInstaller",
            "--noconfirm",
            "--onedir",
            "--windowed",
            "--name", "AmbientSync",
            "--icon", ICON_FILE,
            "--version-file", VERSION_FILE,
            "--add-data", "assets;assets",
            "--hidden-import", "hid",
            "--collect-all", "dxcam",
            "--collect-all", "windows_capture",
            "--collect-all", "PySide6",
            "AmbientSync.py",
        ],
        "2/3 Compiling AmbientSync.exe (--onedir, full PySide6, native PE metadata)",
    )

    # 3. Compile branded native Windows Setup & Uninstaller via Inno Setup 6
    iscc = ensure_inno_setup()
    os.makedirs(os.path.join(ROOT_DIR, "release"), exist_ok=True)
    run_step(
        [iscc, ISS_PATH],
        "3/3 Compiling native Windows installer (AmbientSync_Setup.exe)",
    )

    if os.path.isfile(OUTPUT_SETUP):
        size_mb = os.path.getsize(OUTPUT_SETUP) / (1024 * 1024)
        print("\n============================================================")
        print(f"  SUCCESS! Installer built ({size_mb:.1f} MB):")
        print(f"  {OUTPUT_SETUP}")
        print("============================================================")
    else:
        raise SystemExit("[ERROR] Expected installer file was not created.")


if __name__ == "__main__":
    main()
