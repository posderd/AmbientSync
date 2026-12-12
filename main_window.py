"""
main_window.py (AmbientSync v3.5.0)
Universal Windows 11 RGB Ambilight Studio UI:
  - Single-instance wake (QLocalServer + WM_APP wake)
  - Native Sleep/Wake (WM_POWERBROADCAST) & Lock-Screen (WTS) auto-recovery
  - Crash-safe rotating watchdog logging (%LOCALAPPDATA%\AmbientSync\logs\)
  - Anti-cheat-safe Global Toggle Hotkey (Ctrl+Alt+A via RegisterHotKey)
  - Dark-Scene Readability Floor slider (0%-30%)
  - AC vs. Battery Awareness (auto 24 FPS cap when unplugged)
  - Multi-Monitor Selector (Auto Active Window + explicit DXGI display list)
  - Paused-State Static Color Picker + LEDs Off toggle
  - Passive GitHub Releases Update Checker (posderd/AmbientSync)
  - Version displayed ONLY inside the app (never in taskbar, tray, or installer)
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import logging
import os
import sys
import threading
import time
from typing import Optional
import webbrowser

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QMouseEvent
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
)

from capture_engine import (
    AmbilightColorProcessor,
    MonitorTarget,
    ScreenCaptureEngine,
    describe_rgb_color,
    discover_monitors,
    get_active_window_monitor_key,
)
from device_assets import DeviceAssetManager, DeviceRenderResult
from lighting_engine import EXIT_RESTORE_RGB, UnifiedLightingController
from logger_setup import get_logs_dir
from system_probe import (
    GITHUB_REPO,
    GITHUB_REPO_URL,
    AppConfig,
    AutoStartManager,
    BusConflictManager,
    ConflictReport,
    HardwareProfile,
    ResourceMonitor,
    check_github_update,
    discover_hardware_profile,
    get_battery_state,
    load_config,
    parse_hex_rgb,
    save_config,
)
from ui_widgets import (
    Amber3DSlider,
    AmberRadioButton,
    AmberToggleSwitch,
    BentoCard,
    BrandLogoWidget,
    CardIconWidget,
    ChamferedSyncButton,
    ColorSwatchButton,
    GradientTitleLabel,
    Laptop3DPreviewWidget,
    ObsidianStudioCanvas,
    RegionPillButton,
    SegmentedLedBar,
    Tactile3DButton,
    build_tray_pixmap,
    get_asset_path,
)


APP_NAME = "AmbientSync"
APP_VERSION = "v3.5.0"
IPC_SERVER_NAME = "AmbientSync_IPC_v3"

# Win32 Native Event Constants
WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012

WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8

WM_HOTKEY = 0x0312
HOTKEY_TOGGLE_ID = 0xA501
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_A = 0x41

WM_AMBIENTSYNC_WAKE = 0x8000 + 0x42


class _WinMSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_ulong),
        ("pt_x", ctypes.c_long),
        ("pt_y", ctypes.c_long),
    ]


class _AssetSignalBridge(QObject):
    render_ready = Signal(object)
    update_checked = Signal(dict)


# =============================================================================
# Live Telemetry Snapshot & Two-Thread Zero-Queue Engine
# =============================================================================
@dataclass
class TelemetrySnapshot:
    rgb: tuple[int, int, int] = EXIT_RESTORE_RGB
    capture_ms: float = 0.0
    hw_write_ms: float = 0.0
    actual_fps: float = 0.0
    capture_short: str = "Initializing..."
    sampling_method: str = "Initializing..."
    render_adapter: str = "Detecting..."
    target_device: str = "Probing..."
    status_bar_conn: str = "Probing RGB driver..."
    connected: bool = False
    frames_written: int = 0
    rgb_test_active: bool = False
    rgb_test_label: str = ""
    diag_log: str = ""
    battery_throttled: bool = False


class AmbilightCoreEngine:
    def __init__(self, config: AppConfig, hw_profile: HardwareProfile, monitors: list[MonitorTarget]) -> None:
        self.config = config
        self.hw_profile = hw_profile
        self._monitors = list(monitors)
        self._logger = logging.getLogger("AmbientSync")

        self.lighting = UnifiedLightingController()
        self.capture = ScreenCaptureEngine(sample_grid=24, gpu_adapters=hw_profile.gpu_adapters)
        self.processor = AmbilightColorProcessor()

        if config.monitor_mode and config.monitor_mode != "auto":
            self.capture.set_preferred_target(config.monitor_mode)

        self._state_lock = threading.Lock()
        self._telemetry = TelemetrySnapshot(render_adapter=hw_profile.primary_gpu_line.split("•")[0].strip())

        self._mailbox_lock = threading.Lock()
        self._pending_rgb: Optional[tuple[int, int, int]] = None
        self._pending_force: bool = False
        self._mailbox_event = threading.Event()

        self._stop_event = threading.Event()
        self._rgb_test_event = threading.Event()
        self._reinit_event = threading.Event()
        self._monitor_switch_event = threading.Event()
        self._system_paused = threading.Event()
        self._on_battery = False

        self._capture_thread: Optional[threading.Thread] = None
        self._writer_thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._stop_event.clear()
        self._writer_thread = threading.Thread(target=self._writer_loop, name="RGBWriter", daemon=True)
        self._capture_thread = threading.Thread(target=self._capture_loop, name="ScreenCapture", daemon=True)
        self._writer_thread.start()
        self._capture_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._rgb_test_event.clear()
        self._mailbox_event.set()
        if self._capture_thread and self._capture_thread.is_alive():
            self._capture_thread.join(timeout=1.5)
        if self._writer_thread and self._writer_thread.is_alive():
            self._writer_thread.join(timeout=1.5)
        self.capture.close()
        restore = (0, 0, 0) if self.config.paused_led_off else parse_hex_rgb(self.config.paused_color_hex, EXIT_RESTORE_RGB)
        self.lighting.close(restore_rgb=restore)

    def _deposit_rgb(self, rgb: tuple[int, int, int], force: bool = False) -> None:
        with self._mailbox_lock:
            self._pending_rgb = rgb
            if force:
                self._pending_force = True
        self._mailbox_event.set()

    def set_battery_state(self, on_battery: bool) -> None:
        self._on_battery = bool(on_battery)

    def update_monitors(self, monitors: list[MonitorTarget]) -> None:
        self._monitors = list(monitors)

    def set_monitor_mode(self, mode: str) -> None:
        self.config.monitor_mode = mode
        if mode != "auto":
            if self.capture.set_preferred_target(mode):
                self._monitor_switch_event.set()
        else:
            active_key = get_active_window_monitor_key(self._monitors)
            if active_key and self.capture.set_preferred_target(active_key):
                self._monitor_switch_event.set()

    def get_paused_rgb(self) -> tuple[int, int, int]:
        if self.config.paused_led_off:
            return (0, 0, 0)
        return parse_hex_rgb(self.config.paused_color_hex, EXIT_RESTORE_RGB)

    def apply_paused_lighting(self) -> None:
        rgb = self.get_paused_rgb()
        self._deposit_rgb(rgb, force=True)
        with self._state_lock:
            self._telemetry.rgb = rgb

    def set_system_paused(self, paused: bool, turn_off: bool = True) -> None:
        if paused:
            self._system_paused.set()
            if turn_off:
                self._deposit_rgb((0, 0, 0), force=True)
        else:
            self._system_paused.clear()
            if not self.config.sync_enabled:
                self.apply_paused_lighting()

    def request_reinit(self) -> None:
        self._reinit_event.set()
        self._mailbox_event.set()

    def toggle_rgb_test(self) -> bool:
        if self._rgb_test_event.is_set():
            self._rgb_test_event.clear()
            return False
        self._rgb_test_event.set()
        return True

    def get_snapshot(self) -> TelemetrySnapshot:
        with self._state_lock:
            return TelemetrySnapshot(
                rgb=self._telemetry.rgb,
                capture_ms=self._telemetry.capture_ms,
                hw_write_ms=self.lighting.last_write_ms,
                actual_fps=self._telemetry.actual_fps,
                capture_short=self._telemetry.capture_short,
                sampling_method=self._telemetry.sampling_method,
                render_adapter=self._telemetry.render_adapter,
                target_device=self.lighting.target_device_label,
                status_bar_conn=self.lighting.status_bar_label,
                connected=self.lighting.is_connected,
                frames_written=self.lighting.frames_written,
                rgb_test_active=self._telemetry.rgb_test_active,
                rgb_test_label=self._telemetry.rgb_test_label,
                diag_log=self.lighting.diag_log,
                battery_throttled=self._telemetry.battery_throttled,
            )

    def _writer_loop(self) -> None:
        ok = self.lighting.connect()
        self._logger.info("Lighting backend connected=%s target='%s'", ok, self.lighting.target_device_label)
        if not self.config.sync_enabled:
            self.apply_paused_lighting()

        while not self._stop_event.is_set():
            self._mailbox_event.wait(timeout=0.05)
            self._mailbox_event.clear()
            if self._stop_event.is_set():
                break

            if self._reinit_event.is_set():
                self._reinit_event.clear()
                self.lighting.reinit()
                self._logger.info("Lighting backend re-initialized: %s", self.lighting.target_device_label)
                if not self.config.sync_enabled and not self._system_paused.is_set():
                    rgb = self.get_paused_rgb()
                    self.lighting.write_color_sync(*rgb, force=True)
                continue

            with self._mailbox_lock:
                rgb = self._pending_rgb
                force = self._pending_force
                self._pending_rgb = None
                self._pending_force = False

            if rgb is not None:
                self.lighting.write_color_sync(*rgb, force=force)

    def _run_rgb_test(self) -> None:
        seq = (
            ("RED #FF0000", (255, 0, 0)),
            ("GREEN #00FF00", (0, 255, 0)),
            ("BLUE #0000FF", (0, 0, 255)),
        ) * 2
        with self._state_lock:
            self._telemetry.rgb_test_active = True
        try:
            for label, rgb in seq:
                if self._stop_event.is_set() or not self._rgb_test_event.is_set():
                    break
                self._deposit_rgb(rgb, force=True)
                with self._state_lock:
                    self._telemetry.rgb = rgb
                    self._telemetry.rgb_test_label = f"RGB Test: {label}"
                end_t = time.perf_counter() + 0.8
                while time.perf_counter() < end_t:
                    if self._stop_event.is_set() or not self._rgb_test_event.is_set():
                        break
                    time.sleep(0.02)
        finally:
            self._rgb_test_event.clear()
            self.processor.reset()
            with self._state_lock:
                self._telemetry.rgb_test_active = False
                self._telemetry.rgb_test_label = ""
            if not self.config.sync_enabled:
                self.apply_paused_lighting()

    def _capture_loop(self) -> None:
        com_inited = False
        if sys.platform == "win32":
            try:
                hr = ctypes.windll.ole32.CoInitializeEx(None, 0x0)
                com_inited = hr in (0, 1)
            except Exception:
                pass

        try:
            self.capture.initialize()
            self._logger.info("Capture backend initialized: %s (%s)", self.capture.backend_short, self.capture.render_adapter_name)
            fps_frames = 0
            fps_t0 = time.perf_counter()
            cur_fps = 0.0
            last_mon_poll = 0.0
            last_sync_state = self.config.sync_enabled

            while not self._stop_event.is_set():
                loop_t0 = time.perf_counter()

                if self._reinit_event.is_set() or self._monitor_switch_event.is_set():
                    self._monitor_switch_event.clear()
                    self.capture.initialize()
                    self.processor.reset()

                if self._rgb_test_event.is_set():
                    self._run_rgb_test()
                    continue

                # Sleep / Lock-screen pause
                if self._system_paused.is_set():
                    with self._state_lock:
                        self._telemetry.capture_short = "Standby / Locked"
                        self._telemetry.actual_fps = 0.0
                    self._stop_event.wait(0.12)
                    continue

                # User paused Screen Sync -> maintain chosen static backlight color
                if not self.config.sync_enabled:
                    if last_sync_state:
                        self.apply_paused_lighting()
                    last_sync_state = False
                    paused_rgb = self.get_paused_rgb()
                    with self._state_lock:
                        self._telemetry.rgb = paused_rgb
                        self._telemetry.capture_short = f"{self.capture.backend_short} (Paused)"
                        self._telemetry.sampling_method = self.capture.sampling_method_desc
                        self._telemetry.render_adapter = self.capture.render_adapter_name
                        self._telemetry.actual_fps = 0.0
                        self._telemetry.battery_throttled = False
                    self._stop_event.wait(0.08)
                    continue

                last_sync_state = True

                # Dynamic Active-Window Multi-Monitor tracking (polled every 0.5s)
                if self.config.monitor_mode == "auto" and len(self._monitors) > 1:
                    if (loop_t0 - last_mon_poll) >= 0.5:
                        last_mon_poll = loop_t0
                        active_key = get_active_window_monitor_key(self._monitors)
                        if active_key and active_key != self.capture.active_target_key:
                            if self.capture.set_preferred_target(active_key):
                                self._logger.info("Auto-switching capture to active monitor %s", active_key)
                                self.capture.initialize()
                                self.processor.reset()

                small_rgb, cap_ms = self.capture.grab_downsampled()
                bat_throttled = bool(self.config.battery_saver and self._on_battery)
                if small_rgb is not None:
                    rgb = self.processor.process(
                        small_rgb=small_rgb,
                        region_mode=self.config.region_mode,
                        smoothing_pct=float(self.config.smoothing_pct),
                        vibrancy=float(self.config.vibrancy),
                        brightness_pct=float(self.config.brightness_pct),
                        dark_floor_pct=float(self.config.dark_floor_pct),
                    )
                    self._deposit_rgb(rgb, force=False)

                    fps_frames += 1
                    now = time.perf_counter()
                    if (now - fps_t0) >= 0.5:
                        cur_fps = fps_frames / (now - fps_t0)
                        fps_frames = 0
                        fps_t0 = now

                    with self._state_lock:
                        self._telemetry.rgb = rgb
                        self._telemetry.capture_ms = cap_ms
                        self._telemetry.actual_fps = cur_fps
                        self._telemetry.capture_short = self.capture.backend_short
                        self._telemetry.sampling_method = self.capture.sampling_method_desc
                        self._telemetry.render_adapter = self.capture.render_adapter_name
                        self._telemetry.battery_throttled = bat_throttled
                else:
                    with self._state_lock:
                        self._telemetry.capture_short = self.capture.backend_short
                        self._telemetry.sampling_method = self.capture.sampling_method_desc
                        self._telemetry.battery_throttled = bat_throttled

                fps_target = max(15, min(60, int(self.config.target_fps)))
                if bat_throttled:
                    fps_target = min(fps_target, 24)
                sleep_s = (1.0 / float(fps_target)) - (time.perf_counter() - loop_t0)
                if sleep_s > 0.001:
                    self._stop_event.wait(sleep_s)
        finally:
            self.capture.close()
            if com_inited:
                try:
                    ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    pass


# =============================================================================
# Diagnostics, GitHub Updates, Logs & Hardware Tools Modal
# =============================================================================
class DiagnosticsDialog(QDialog):
    def __init__(self, parent: "MainWindow") -> None:
        super().__init__(parent)
        self._mw = parent
        self.setWindowTitle(f"{APP_NAME} — Tools & Diagnostics")
        self.setFixedSize(600, 505)
        self.setStyleSheet(
            """
            QDialog { background-color: #101012; color: #ECEEF2; border: 1px solid #2A2B30; }
            QLabel { color: #DCE0E8; font-size: 12px; background: transparent; }
            QTextEdit {
                background-color: #09090B; color: #B8BCC6;
                border: 1px solid #24252A; border-radius: 8px;
                font-family: Consolas; font-size: 11px; padding: 8px;
            }
            """
        )

        self._bridge = _AssetSignalBridge()
        self._bridge.update_checked.connect(self._on_update_result)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(9)

        hdr = QLabel(f"Hardware Controls, Updates & Diagnostics ({APP_VERSION})")
        hdr.setStyleSheet("font-size: 14px; font-weight: 700; color: #F5B54D;")
        lay.addWidget(hdr)

        row1 = QHBoxLayout()
        btn_test = Tactile3DButton("Test Hardware RGB (R → G → B)", accent=True)
        btn_test.clicked.connect(self._on_rgb_test)
        btn_reinit = Tactile3DButton("Re-Init Driver & Capture")
        btn_reinit.clicked.connect(self._on_reinit)
        row1.addWidget(btn_test)
        row1.addWidget(btn_reinit)
        lay.addLayout(row1)

        row2 = QHBoxLayout()
        btn_refetch = Tactile3DButton("Download Official Render")
        btn_refetch.clicked.connect(self._on_refetch_image)
        btn_browse = Tactile3DButton("Browse Custom PNG...")
        btn_browse.clicked.connect(self._on_browse_image)
        btn_builtin = Tactile3DButton("Fixed 3D Laptop")
        btn_builtin.clicked.connect(self._on_reset_builtin)
        row2.addWidget(btn_refetch)
        row2.addWidget(btn_browse)
        row2.addWidget(btn_builtin)
        lay.addLayout(row2)

        row3 = QHBoxLayout()
        btn_stop_svc = Tactile3DButton("Stop Conflicting ASUS Services")
        btn_stop_svc.clicked.connect(self._on_stop_services)
        btn_dl = Tactile3DButton("Disable Win11 Dynamic Lighting")
        btn_dl.clicked.connect(self._on_disable_dl)
        row3.addWidget(btn_stop_svc)
        row3.addWidget(btn_dl)
        lay.addLayout(row3)

        row4 = QHBoxLayout()
        self.btn_update = Tactile3DButton("Check for Updates (GitHub)")
        self.btn_update.clicked.connect(self._on_check_updates)
        btn_logs = Tactile3DButton("Open Logs Folder")
        btn_logs.clicked.connect(self._on_open_logs)
        row4.addWidget(self.btn_update)
        row4.addWidget(btn_logs)
        lay.addLayout(row4)

        self.lbl_update_status = QLabel(f"GitHub: {GITHUB_REPO_URL}   •   Global Hotkey: Ctrl + Alt + A")
        self.lbl_update_status.setStyleSheet("color: #8E95A4; font-size: 11px;")
        lay.addWidget(self.lbl_update_status)

        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        lay.addWidget(self.log_box)

        btn_close = Tactile3DButton("Close")
        btn_close.setFixedWidth(100)
        btn_close.clicked.connect(self.accept)
        lay.addWidget(btn_close, alignment=Qt.AlignRight)

        self.refresh_log()

    def refresh_log(self) -> None:
        snap = self._mw.engine.get_snapshot()
        rep = self._mw.conflict_report
        hw = self._mw.hw_profile
        rend = self._mw.active_render
        on_bat, bat_pct = get_battery_state()
        pwr_str = f"Battery ({bat_pct}%)" if on_bat else f"AC Power ({bat_pct}%)"
        render_info = (
            f"{rend.source_label} ({rend.image_path})"
            if rend is not None
            else "Fixed 3D Laptop (Built-In)"
        )
        lines = [
            f"App Version      : {APP_VERSION}  ({GITHUB_REPO})",
            f"System Model     : {hw.model_title}  [SKU: {hw.model_sku}]",
            f"CPU              : {hw.cpu_name}",
            f"Detected GPUs    : {', '.join(g['name'] for g in hw.gpu_adapters) or hw.primary_gpu_line}",
            f"Display Mode     : {self._mw.config.monitor_mode}  ({len(self._mw.monitors)} monitor(s) detected)",
            f"Power State      : {pwr_str}  (Battery Saver: {'ON' if self._mw.config.battery_saver else 'OFF'})",
            f"Global Hotkey    : Ctrl + Alt + A  ({'Registered' if self._mw.hotkey_registered else 'Unavailable'})",
            f"Laptop Preview   : {render_info}",
            f"RGB Controller   : {snap.target_device}",
            f"RGB Frames Sent  : {snap.frames_written:,}",
            f"Capture / HW ms  : {snap.capture_ms:.2f} ms / {snap.hw_write_ms:.2f} ms ({snap.actual_fps:.1f} FPS)",
            f"Bus Conflict     : {rep.detail_text}",
            f"Logs Directory   : {get_logs_dir()}",
            "--- Driver Probe Log ---",
            snap.diag_log or "(probing...)",
        ]
        self.log_box.setPlainText("\n".join(lines))

    def _on_rgb_test(self) -> None:
        self._mw.engine.toggle_rgb_test()
        self.refresh_log()

    def _on_reinit(self) -> None:
        self._mw.reinit_all()
        QTimer.singleShot(500, self.refresh_log)

    def _on_refetch_image(self) -> None:
        self._mw.trigger_device_image_fetch(force_refresh=True)
        QTimer.singleShot(1500, self.refresh_log)

    def _on_browse_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Custom Laptop Image",
            "",
            "Images (*.png *.webp *.jpg *.jpeg)",
        )
        if path:
            res = self._mw.asset_manager.save_custom_png(path)
            if res is not None:
                self._mw.apply_device_render(res)
            self.refresh_log()

    def _on_reset_builtin(self) -> None:
        self._mw.asset_manager.clear_cache()
        self._mw.apply_device_render(None)
        self.refresh_log()

    def _on_stop_services(self) -> None:
        self._mw.stop_services_now(elevate=True)
        QTimer.singleShot(500, self.refresh_log)

    def _on_disable_dl(self) -> None:
        BusConflictManager.disable_dynamic_lighting()
        self._mw.refresh_conflict_status()
        self.refresh_log()

    def _on_open_logs(self) -> None:
        try:
            os.startfile(get_logs_dir())
        except Exception:
            pass

    def _on_check_updates(self) -> None:
        self.btn_update.setEnabled(False)
        self.lbl_update_status.setStyleSheet("color: #F5B54D; font-size: 11px;")
        self.lbl_update_status.setText("Checking GitHub Releases (posderd/AmbientSync)...")

        def _worker() -> None:
            res = check_github_update(APP_VERSION)
            self._bridge.update_checked.emit(res)

        threading.Thread(target=_worker, name="GitHubUpdateCheck", daemon=True).start()

    def _on_update_result(self, res: dict) -> None:
        self.btn_update.setEnabled(True)
        status = res.get("status", "error")
        msg = res.get("message", "")
        url = res.get("release_url", f"{GITHUB_REPO_URL}/releases")
        if status == "update_available":
            self.lbl_update_status.setStyleSheet("color: #4AE8AA; font-size: 11px; font-weight: 600;")
            self.lbl_update_status.setText(f"{msg} Opening GitHub Releases...")
            try:
                webbrowser.open(url)
            except Exception:
                pass
        elif status == "up_to_date":
            self.lbl_update_status.setStyleSheet("color: #4AE8AA; font-size: 11px;")
            self.lbl_update_status.setText(msg)
        else:
            self.lbl_update_status.setStyleSheet("color: #A0A6B4; font-size: 11px;")
            self.lbl_update_status.setText(msg)


# =============================================================================
# Main Frameless AmbientSync Studio Window
# =============================================================================
class MainWindow(QMainWindow):
    def __init__(self, start_minimized: bool = False) -> None:
        super().__init__()
        self._logger = logging.getLogger("AmbientSync")
        self.config = load_config()
        self.hw_profile = discover_hardware_profile()
        self.monitors = discover_monitors()
        self.resource_monitor = ResourceMonitor()
        self.asset_manager = DeviceAssetManager(self.hw_profile)
        self.active_render: Optional[DeviceRenderResult] = None
        self._asset_bridge = _AssetSignalBridge()
        self._asset_bridge.render_ready.connect(self.apply_device_render)

        self.conflict_report = ConflictReport()
        self._drag_pos: Optional[QPoint] = None
        self._tray_last_rgb: tuple[int, int, int] = (-1, -1, -1)
        self._tray_last_on: Optional[bool] = None
        self._ipc_server: Optional[QLocalServer] = None
        self._wts_registered = False
        self.hotkey_registered = False
        self._on_battery = False

        if self.config.auto_stop_services:
            self.conflict_report = BusConflictManager.stop_conflicting_services(elevate_if_needed=True)
        else:
            self.conflict_report = BusConflictManager.run_audit()

        self.engine = AmbilightCoreEngine(self.config, self.hw_profile, self.monitors)

        self._setup_window_chrome()
        self._build_ui()
        self._setup_tray()
        self._fit_window_to_screen()
        self._setup_ipc_and_native_hooks()

        # Fixed built-in 3D laptop model with live RGB keys by default
        self.apply_device_render(None)

        self.engine.start()

        self._ui_timer = QTimer(self)
        self._ui_timer.timeout.connect(self._update_live_ui)
        self._ui_timer.start(33)

        self._res_timer = QTimer(self)
        self._res_timer.timeout.connect(self._update_resources)
        self._res_timer.start(1200)
        self._update_resources()

        if start_minimized and self.config.minimize_to_tray and self._tray is not None:
            self.hide()
        else:
            self.show()

    def _setup_window_chrome(self) -> None:
        # NO version in Window Title so taskbar hover shows clean "AmbientSync"
        self.setWindowTitle(APP_NAME)
        ico_path = get_asset_path("ambientsync.ico")
        if os.path.exists(ico_path):
            self.setWindowIcon(QIcon(ico_path))
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
        self.setMinimumSize(980, 585)
        self.resize(1065, 622)
        self.setStyleSheet(
            """
            QMainWindow {
                background-color: #0B0B0D;
                border: 1px solid #24252A;
            }
            QLabel {
                background: transparent;
                border: none;
                color: #E2E5EC;
                font-family: "Segoe UI";
            }
            QComboBox {
                background-color: #16171C;
                color: #E6EAF2;
                border: 1px solid #2E313A;
                border-radius: 6px;
                padding: 4px 10px;
                font-family: "Segoe UI";
                font-size: 11px;
                min-height: 20px;
            }
            QComboBox:hover {
                border-color: #C88C32;
            }
            QComboBox::drop-down {
                border: none;
                width: 22px;
            }
            QComboBox QAbstractItemView {
                background-color: #15161B;
                color: #ECEEF2;
                border: 1px solid #353844;
                selection-background-color: #2E2314;
                selection-color: #F7C266;
                outline: 0;
            }
            """
        )

    def _fit_window_to_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        w = min(1065, avail.width() - 24)
        h = min(622, avail.height() - 18)
        self.resize(max(960, w), max(570, h))
        x = avail.x() + (avail.width() - self.width()) // 2
        y = avail.y() + (avail.height() - self.height()) // 2
        self.move(x, y)

    # ---- Single-Instance IPC, Global Hotkey & Sleep/Wake/Lock Hooks ----
    def _setup_ipc_and_native_hooks(self) -> None:
        # 1. Single-instance QLocalServer (named pipe)
        try:
            QLocalServer.removeServer(IPC_SERVER_NAME)
            self._ipc_server = QLocalServer(self)
            if self._ipc_server.listen(IPC_SERVER_NAME):
                self._ipc_server.newConnection.connect(self._on_ipc_connection)
        except Exception as exc:
            self._logger.warning("Could not start single-instance IPC server: %s", exc)

        # 2. Save HWND + register WTS Session Lock/Unlock + Global Hotkey (Ctrl+Alt+A)
        try:
            hwnd = int(self.winId())
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            hwnd_file = os.path.join(base, "AmbientSync", "instance.hwnd")
            os.makedirs(os.path.dirname(hwnd_file), exist_ok=True)
            with open(hwnd_file, "w", encoding="utf-8") as fh:
                fh.write(str(hwnd))

            if sys.platform == "win32":
                try:
                    ok_wts = ctypes.windll.wtsapi32.WTSRegisterSessionNotification(ctypes.c_void_p(hwnd), 0)
                    self._wts_registered = bool(ok_wts)
                except Exception as exc:
                    self._logger.warning("WTSRegisterSessionNotification failed: %s", exc)

                try:
                    ok_hk = ctypes.windll.user32.RegisterHotKey(
                        ctypes.c_void_p(hwnd),
                        HOTKEY_TOGGLE_ID,
                        MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
                        VK_A,
                    )
                    self.hotkey_registered = bool(ok_hk)
                    self._logger.info("Global hotkey Ctrl+Alt+A registered=%s", self.hotkey_registered)
                except Exception as exc:
                    self._logger.warning("RegisterHotKey failed: %s", exc)
        except Exception as exc:
            self._logger.warning("Native window hook init failed: %s", exc)

    def _cleanup_native_hooks(self) -> None:
        try:
            hwnd = int(self.winId())
            if sys.platform == "win32":
                if self.hotkey_registered:
                    ctypes.windll.user32.UnregisterHotKey(ctypes.c_void_p(hwnd), HOTKEY_TOGGLE_ID)
                    self.hotkey_registered = False
                if self._wts_registered:
                    ctypes.windll.wtsapi32.WTSUnRegisterSessionNotification(ctypes.c_void_p(hwnd))
                    self._wts_registered = False
        except Exception:
            pass

        if self._ipc_server is not None:
            try:
                self._ipc_server.close()
            except Exception:
                pass
        try:
            base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            hwnd_file = os.path.join(base, "AmbientSync", "instance.hwnd")
            if os.path.exists(hwnd_file):
                os.remove(hwnd_file)
        except Exception:
            pass

    def _on_ipc_connection(self) -> None:
        if self._ipc_server is None:
            return
        while self._ipc_server.hasPendingConnections():
            sock = self._ipc_server.nextPendingConnection()
            if sock is None:
                continue
            sock.waitForReadyRead(200)
            data = bytes(sock.readAll())
            sock.disconnectFromServer()
            sock.deleteLater()
            if b"WAKE" in data:
                self._restore_from_tray()

    def nativeEvent(self, eventType, message):
        try:
            if sys.platform == "win32" and message is not None:
                msg = ctypes.cast(int(message), ctypes.POINTER(_WinMSG)).contents
                m_id = msg.message

                if m_id == WM_AMBIENTSYNC_WAKE:
                    QTimer.singleShot(0, self._restore_from_tray)
                    return True, 0

                if m_id == WM_HOTKEY and msg.wParam == HOTKEY_TOGGLE_ID:
                    QTimer.singleShot(0, self._toggle_sync_via_hotkey)
                    return True, 0

                if m_id == WM_POWERBROADCAST:
                    if msg.wParam == PBT_APMSUSPEND:
                        self._logger.info("System suspending (WM_POWERBROADCAST) — pausing RGB sync.")
                        self.engine.set_system_paused(True, turn_off=True)
                    elif msg.wParam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
                        self._logger.info("System resumed from sleep — scheduling driver recovery.")
                        QTimer.singleShot(1500, self._recover_after_power_event)

                if m_id == WM_WTSSESSION_CHANGE:
                    if msg.wParam == WTS_SESSION_LOCK:
                        self._logger.info("Windows session locked — pausing RGB sync.")
                        self.engine.set_system_paused(True, turn_off=True)
                    elif msg.wParam == WTS_SESSION_UNLOCK:
                        self._logger.info("Windows session unlocked — scheduling driver recovery.")
                        QTimer.singleShot(1000, self._recover_after_power_event)
        except Exception:
            pass
        return super().nativeEvent(eventType, message)

    def _toggle_sync_via_hotkey(self) -> None:
        self._logger.info("Global hotkey Ctrl+Alt+A triggered.")
        self.btn_power.setChecked(not self.btn_power.isChecked())

    def _recover_after_power_event(self) -> None:
        self.monitors = discover_monitors()
        self.engine.update_monitors(self.monitors)
        self._populate_monitor_combo(preserve_selection=True)
        self.engine.set_system_paused(False)
        self.engine.request_reinit()

    def trigger_device_image_fetch(self, force_refresh: bool = False) -> None:
        self.laptop_preview.set_status_hint(f"Fetching official {self.hw_profile.model_sku} render...")

        def _worker() -> None:
            res = self.asset_manager.download_official_render(force_refresh=force_refresh)
            self._asset_bridge.render_ready.emit(res)

        threading.Thread(target=_worker, name="DeviceAssetFetcher", daemon=True).start()

    def apply_device_render(self, res: Optional[DeviceRenderResult]) -> None:
        self.active_render = res
        if res is not None:
            self.laptop_preview.set_official_image(res.image_path, status_hint="")
        else:
            self.laptop_preview.set_official_image(None, status_hint="")

    def _build_ui(self) -> None:
        root = ObsidianStudioCanvas()
        self.setCentralWidget(root)

        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- Top Frameless Title Bar (Clean AmbientSync + AS Logo, no duplicate version) ----
        titlebar = QFrame()
        titlebar.setFixedHeight(42)
        titlebar.setStyleSheet("QFrame { background-color: #0C0C0E; border-bottom: 1px solid #1B1C20; }")
        tb_lay = QHBoxLayout(titlebar)
        tb_lay.setContentsMargins(16, 0, 10, 0)
        tb_lay.setSpacing(10)

        tb_lay.addWidget(BrandLogoWidget(size=25))
        lbl_app = QLabel(APP_NAME)
        lbl_app.setStyleSheet("color: #F5F6FA; font-size: 15.5px; font-weight: 700; letter-spacing: 0.3px;")
        tb_lay.addWidget(lbl_app)
        tb_lay.addStretch()

        for glyph, slot, is_close in (
            ("—", self._on_minimize_clicked, False),
            ("□", self._on_max_toggle, False),
            ("✕", self._on_close_clicked, True),
        ):
            btn = QPushButton(glyph)
            btn.setFixedSize(34, 26)
            btn.setCursor(Qt.PointingHandCursor)
            hover_bg = "#B91C1C" if is_close else "#23252C"
            btn.setStyleSheet(
                f"QPushButton {{ background: transparent; color: #9DA2AE; border: 1px solid transparent; "
                f"font-size: 11px; border-radius: 6px; }}"
                f"QPushButton:hover {{ background: {hover_bg}; border-color: {'#EF4444' if is_close else '#3A3E4A'}; color: #FFFFFF; }}"
            )
            btn.clicked.connect(slot)
            tb_lay.addWidget(btn)

        outer.addWidget(titlebar)

        # ---- Main Two-Column Content Body ----
        body = QHBoxLayout()
        body.setContentsMargins(20, 10, 20, 8)
        body.setSpacing(18)
        outer.addLayout(body, stretch=1)

        # ================== LEFT COLUMN ==================
        left_col = QVBoxLayout()
        left_col.setSpacing(5)
        body.addLayout(left_col, stretch=38)

        self.laptop_preview = Laptop3DPreviewWidget()
        left_col.addWidget(self.laptop_preview)

        self.lbl_model = GradientTitleLabel(self.hw_profile.model_title)
        left_col.addWidget(self.lbl_model)

        self.lbl_cpu = QLabel(self.hw_profile.cpu_name)
        self.lbl_cpu.setAlignment(Qt.AlignCenter)
        self.lbl_cpu.setStyleSheet("color: #A4A9B4; font-size: 10.5px;")
        left_col.addWidget(self.lbl_cpu)

        self.lbl_gpu = QLabel(self.hw_profile.primary_gpu_line)
        self.lbl_gpu.setAlignment(Qt.AlignCenter)
        self.lbl_gpu.setStyleSheet("color: #848994; font-size: 10px; margin-bottom: 6px;")
        left_col.addWidget(self.lbl_gpu)

        sync_hdr = QHBoxLayout()
        sync_hdr.setSpacing(8)
        sync_hdr.setContentsMargins(4, 0, 0, 2)
        sync_hdr.addWidget(CardIconWidget("sync"))
        lbl_sync = QLabel("Ambilight Screen Sync")
        lbl_sync.setStyleSheet("color: #EAECEF; font-size: 13px; font-weight: 600;")
        sync_hdr.addWidget(lbl_sync)
        sync_hdr.addStretch()
        lbl_hk = QLabel("Ctrl+Alt+A")
        lbl_hk.setStyleSheet("color: #6B707D; font-size: 10px; font-weight: 600; padding-right: 4px;")
        sync_hdr.addWidget(lbl_hk)
        left_col.addLayout(sync_hdr)

        self.btn_power = ChamferedSyncButton()
        self.btn_power.setChecked(self.config.sync_enabled)
        self.btn_power.toggled.connect(self._on_sync_toggled)
        left_col.addWidget(self.btn_power, alignment=Qt.AlignHCenter)

        self.lbl_active_pill = QLabel("● ACTIVE")
        self.lbl_active_pill.setAlignment(Qt.AlignCenter)
        self.lbl_active_pill.setFixedHeight(21)
        self._style_active_pill(self.config.sync_enabled)
        left_col.addWidget(self.lbl_active_pill, alignment=Qt.AlignHCenter)

        left_col.addSpacing(2)
        self.lbl_color_readout = QLabel("Current Keyboard Color: #E0921B (Amber)")
        self.lbl_color_readout.setStyleSheet("color: #A6ABB6; font-size: 11px; padding-left: 2px;")
        left_col.addWidget(self.lbl_color_readout)

        self.led_bar = SegmentedLedBar(segments=24)
        left_col.addWidget(self.led_bar)

        # Compact Paused-State Static Backlight Picker row
        paused_row = QHBoxLayout()
        paused_row.setContentsMargins(2, 4, 2, 0)
        paused_row.setSpacing(8)
        lbl_when_off = QLabel("When Off:")
        lbl_when_off.setStyleSheet("color: #848994; font-size: 11px;")
        self.btn_paused_color = ColorSwatchButton(self.config.paused_color_hex)
        self.btn_paused_color.setToolTip("Choose static keyboard backlight color used when Screen Sync is OFF")
        self.btn_paused_color.set_swatch_color(self.config.paused_color_hex, dimmed=self.config.paused_led_off)
        self.btn_paused_color.clicked.connect(self._on_pick_paused_color)

        self.btn_paused_off = QPushButton("LEDs Off")
        self.btn_paused_off.setCheckable(True)
        self.btn_paused_off.setChecked(self.config.paused_led_off)
        self.btn_paused_off.setCursor(Qt.PointingHandCursor)
        self.btn_paused_off.setFixedHeight(25)
        self._style_paused_off_btn(self.config.paused_led_off)
        self.btn_paused_off.toggled.connect(self._on_paused_off_toggled)

        paused_row.addWidget(lbl_when_off)
        paused_row.addWidget(self.btn_paused_color)
        paused_row.addWidget(self.btn_paused_off)
        paused_row.addStretch()
        left_col.addLayout(paused_row)

        left_col.addStretch()

        # ================== RIGHT COLUMN (2x2 3D Glassmorphic Bento Grid) ==================
        grid = QGridLayout()
        grid.setSpacing(12)
        body.addLayout(grid, stretch=62)

        # ---- Card 1: Screen Capture Region (+ Multi-Monitor Selector) ----
        region_card = BentoCard("region", "Screen Capture Region")
        region_card.card_layout.setSpacing(6)
        grid.addWidget(region_card, 0, 0)

        pills_row1 = QHBoxLayout()
        pills_row1.setSpacing(8)
        self.pill_full = RegionPillButton("Full Screen (Default)")
        self.pill_center = RegionPillButton("Center Play Area")
        pills_row1.addWidget(self.pill_full)
        pills_row1.addWidget(self.pill_center)
        pills_row1.addStretch()
        region_card.card_layout.addLayout(pills_row1)

        pills_row2 = QHBoxLayout()
        self.pill_nohud = RegionPillButton("Ignore Bottom HUD")
        pills_row2.addWidget(self.pill_nohud)
        pills_row2.addStretch()
        region_card.card_layout.addLayout(pills_row2)

        self._region_group = QButtonGroup(self)
        self._region_group.setExclusive(True)
        for btn, mode in ((self.pill_full, "full"), (self.pill_center, "center"), (self.pill_nohud, "no_hud")):
            self._region_group.addButton(btn)
            btn.setChecked(self.config.region_mode == mode)
            btn.clicked.connect(lambda _=False, m=mode: self._set_region_mode(m))

        # Multi-Monitor Selector Dropdown
        mon_row = QHBoxLayout()
        mon_row.setSpacing(8)
        lbl_mon = QLabel("Monitor:")
        lbl_mon.setStyleSheet("color: #828791; font-size: 11px;")
        self.cmb_monitor = QComboBox()
        self.cmb_monitor.setCursor(Qt.PointingHandCursor)
        self._populate_monitor_combo(preserve_selection=False)
        self.cmb_monitor.currentIndexChanged.connect(self._on_monitor_changed)
        mon_row.addWidget(lbl_mon)
        mon_row.addWidget(self.cmb_monitor, stretch=1)
        region_card.card_layout.addLayout(mon_row)

        self.lbl_display_val = self._add_stacked_meta(
            region_card.card_layout, "Display:", self.hw_profile.display_resolution
        )
        self.lbl_adapter_val = self._add_stacked_meta(
            region_card.card_layout, "Render Adapter:", self.hw_profile.primary_gpu_line.split("•")[0].strip()
        )
        self.lbl_sampling_val = self._add_stacked_meta(
            region_card.card_layout, "Sampling Method:", "Initializing capture..."
        )
        region_card.card_layout.addStretch()

        # ---- Card 2: Sync Tuning (5 Sliders incl. Dark Floor) ----
        tuning_card = BentoCard("tuning", "Sync Tuning")
        tuning_card.card_layout.setSpacing(5)
        grid.addWidget(tuning_card, 0, 1)

        self.lbl_fps_val, self.sld_fps = self._add_tuning_slider(
            tuning_card.card_layout, "Update Rate", 15, 60, int(self.config.target_fps), f"{self.config.target_fps} FPS"
        )
        self.sld_fps.valueChanged.connect(self._on_fps_changed)

        self.lbl_smooth_val, self.sld_smooth = self._add_tuning_slider(
            tuning_card.card_layout,
            "Transition Smoothing",
            0,
            95,
            int(self.config.smoothing_pct),
            f"{self.config.smoothing_pct}%",
        )
        self.sld_smooth.valueChanged.connect(self._on_smooth_changed)

        self.lbl_vib_val, self.sld_vib = self._add_tuning_slider(
            tuning_card.card_layout,
            "Color Vibrancy",
            50,
            220,
            int(round(self.config.vibrancy * 100)),
            f"{self.config.vibrancy:.2f}x",
        )
        self.sld_vib.valueChanged.connect(self._on_vib_changed)

        self.lbl_bright_val, self.sld_bright = self._add_tuning_slider(
            tuning_card.card_layout,
            "Brightness Cap",
            0,
            100,
            int(self.config.brightness_pct),
            f"{self.config.brightness_pct}%",
        )
        self.sld_bright.valueChanged.connect(self._on_bright_changed)

        self.lbl_floor_val, self.sld_floor = self._add_tuning_slider(
            tuning_card.card_layout,
            "Dark Floor",
            0,
            30,
            int(self.config.dark_floor_pct),
            f"{self.config.dark_floor_pct}%",
        )
        self.sld_floor.valueChanged.connect(self._on_floor_changed)
        tuning_card.card_layout.addStretch()

        # ---- Card 3: App & Hardware Telemetry ----
        telem_card = BentoCard("telemetry", "App & Hardware Telemetry")
        grid.addWidget(telem_card, 1, 0)

        self.lbl_latency_val = self._add_kv_row(telem_card.card_layout, "Frame Latency", "0.0 ms")
        self.lbl_cpu_ov_val = self._add_kv_row(telem_card.card_layout, "CPU Overhead", "< 1.0 %")
        self.lbl_target_val = self._add_kv_row(telem_card.card_layout, "Target Device", "Probing...")
        self.lbl_cap_mode_val = self._add_kv_row(telem_card.card_layout, "Capture Sampling", "Initializing...")
        self.lbl_bus_val = self._add_kv_row(telem_card.card_layout, "Bus Status", self.conflict_report.short_status)
        telem_card.card_layout.addStretch()

        # ---- Card 4: Application Behavior (+ Battery Saver Toggle) ----
        beh_card = BentoCard("behavior", "Application Behavior")
        beh_card.card_layout.setSpacing(6)
        grid.addWidget(beh_card, 1, 1)

        lbl_min = QLabel("Minimize Action")
        lbl_min.setStyleSheet("color: #9A9FA9; font-size: 11px;")
        beh_card.card_layout.addWidget(lbl_min)

        min_row = QHBoxLayout()
        min_row.setSpacing(12)
        self.rad_tray = AmberRadioButton("Hide to System Tray")
        self.rad_taskbar = AmberRadioButton("Minimize to Taskbar")
        self._min_group = QButtonGroup(self)
        self._min_group.setExclusive(True)
        self._min_group.addButton(self.rad_tray)
        self._min_group.addButton(self.rad_taskbar)
        self.rad_tray.setChecked(self.config.minimize_to_tray)
        self.rad_taskbar.setChecked(not self.config.minimize_to_tray)
        self.rad_tray.toggled.connect(self._on_minimize_pref_changed)
        min_row.addWidget(self.rad_tray)
        min_row.addWidget(self.rad_taskbar)
        min_row.addStretch()
        beh_card.card_layout.addLayout(min_row)

        boot_row = QHBoxLayout()
        lbl_boot = QLabel("Auto-Start on Windows Boot")
        lbl_boot.setStyleSheet("color: #D4D7DF; font-size: 11.5px;")
        self.tog_autostart = AmberToggleSwitch(checked=AutoStartManager.is_enabled())
        self.tog_autostart.toggled.connect(self._on_autostart_toggled)
        boot_row.addWidget(lbl_boot)
        boot_row.addStretch()
        boot_row.addWidget(self.tog_autostart)
        beh_card.card_layout.addLayout(boot_row)

        svc_row = QHBoxLayout()
        is_asus = "ASUS" in self.hw_profile.manufacturer.upper() or "ASUS" in self.hw_profile.model_title.upper()
        lbl_svc = QLabel("Auto-Stop ASUS Services" if is_asus else "Auto-Stop Lighting Conflicts")
        lbl_svc.setStyleSheet("color: #D4D7DF; font-size: 11.5px;")
        self.tog_autostop = AmberToggleSwitch(checked=self.config.auto_stop_services)
        self.tog_autostop.toggled.connect(self._on_autostop_toggled)
        svc_row.addWidget(lbl_svc)
        svc_row.addStretch()
        svc_row.addWidget(self.tog_autostop)
        beh_card.card_layout.addLayout(svc_row)

        bat_row = QHBoxLayout()
        lbl_bat = QLabel("Battery Saver (24 FPS Unplugged)")
        lbl_bat.setStyleSheet("color: #D4D7DF; font-size: 11.5px;")
        self.tog_battery = AmberToggleSwitch(checked=self.config.battery_saver)
        self.tog_battery.toggled.connect(self._on_battery_saver_toggled)
        bat_row.addWidget(lbl_bat)
        bat_row.addStretch()
        bat_row.addWidget(self.tog_battery)
        beh_card.card_layout.addLayout(bat_row)

        self.lbl_storage_val = self._add_kv_row(beh_card.card_layout, "Storage", "— / — GB")
        self.lbl_ram_val = self._add_kv_row(beh_card.card_layout, "RAM", "— / — GB")
        beh_card.card_layout.addStretch()

        grid.setRowStretch(0, 1)
        grid.setRowStretch(1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        # ---- Bottom Status Bar (Version shown ONLY inside the app here) ----
        status_bar = QFrame()
        status_bar.setFixedHeight(34)
        status_bar.setStyleSheet("QFrame { background-color: #0B0B0D; border-top: 1px solid #1C1D22; }")
        sb_lay = QHBoxLayout(status_bar)
        sb_lay.setContentsMargins(18, 0, 12, 0)
        sb_lay.setSpacing(10)

        sb_lay.addStretch()
        self.lbl_status_dot = QLabel("●")
        self.lbl_status_dot.setStyleSheet("color: #22C55E; font-size: 10px;")
        self.lbl_status_text = QLabel("Initializing...")
        self.lbl_status_text.setStyleSheet("color: #8E939E; font-size: 11px;")
        sb_lay.addWidget(self.lbl_status_dot)
        sb_lay.addWidget(self.lbl_status_text)
        sb_lay.addStretch()

        lbl_sb_ver = QLabel(APP_VERSION)
        lbl_sb_ver.setStyleSheet("color: #6B707B; font-size: 11px;")
        sb_lay.addWidget(lbl_sb_ver)

        btn_gear = QPushButton()
        btn_gear.setFixedSize(26, 26)
        btn_gear.setCursor(Qt.PointingHandCursor)
        btn_gear.setToolTip("Tools, Updates, Logs & Diagnostics")
        btn_gear.setStyleSheet(
            "QPushButton { background: transparent; border: 1px solid transparent; border-radius: 6px; }"
            "QPushButton:hover { background: #22242B; border-color: #3B3F4C; }"
        )
        gear_lay = QHBoxLayout(btn_gear)
        gear_lay.setContentsMargins(4, 4, 4, 4)
        gear_lay.addWidget(CardIconWidget("gear"))
        btn_gear.clicked.connect(self._open_diagnostics)
        sb_lay.addWidget(btn_gear)

        outer.addWidget(status_bar)

    def _populate_monitor_combo(self, preserve_selection: bool = False) -> None:
        current_key = self.config.monitor_mode if not preserve_selection else (self.cmb_monitor.currentData() or "auto")
        self.cmb_monitor.blockSignals(True)
        self.cmb_monitor.clear()
        self.cmb_monitor.addItem("Auto (Active Window)", "auto")
        for m in self.monitors:
            self.cmb_monitor.addItem(m.label, m.key)
        idx = self.cmb_monitor.findData(current_key)
        self.cmb_monitor.setCurrentIndex(idx if idx >= 0 else 0)
        self.cmb_monitor.blockSignals(False)

    @staticmethod
    def _add_stacked_meta(parent_layout: QVBoxLayout, key: str, value: str) -> QLabel:
        k_lbl = QLabel(key)
        k_lbl.setStyleSheet("color: #828791; font-size: 10px;")
        v_lbl = QLabel(value)
        v_lbl.setStyleSheet("color: #E2E5EC; font-size: 11px; font-weight: 500; margin-bottom: 1px;")
        v_lbl.setWordWrap(True)
        parent_layout.addWidget(k_lbl)
        parent_layout.addWidget(v_lbl)
        return v_lbl

    @staticmethod
    def _add_kv_row(parent_layout: QVBoxLayout, key: str, value: str) -> QLabel:
        row = QHBoxLayout()
        k_lbl = QLabel(key)
        k_lbl.setStyleSheet("color: #8D929C; font-size: 11.5px;")
        v_lbl = QLabel(value)
        v_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        v_lbl.setStyleSheet("color: #ECEEF2; font-size: 11.5px; font-weight: 500;")
        row.addWidget(k_lbl)
        row.addStretch()
        row.addWidget(v_lbl)
        parent_layout.addLayout(row)
        return v_lbl

    @staticmethod
    def _add_tuning_slider(
        parent_layout: QVBoxLayout,
        label: str,
        min_v: int,
        max_v: int,
        val: int,
        init_text: str,
    ) -> tuple[QLabel, Amber3DSlider]:
        top = QHBoxLayout()
        k_lbl = QLabel(label)
        k_lbl.setStyleSheet("color: #B4B8C2; font-size: 11px;")
        v_lbl = QLabel(init_text)
        v_lbl.setStyleSheet("color: #F4F5F8; font-size: 11px; font-weight: 600;")
        top.addWidget(k_lbl)
        top.addStretch()
        top.addWidget(v_lbl)
        parent_layout.addLayout(top)

        sld = Amber3DSlider(min_v, max_v, val)
        parent_layout.addWidget(sld)
        return (v_lbl, sld)

    def _style_active_pill(self, active: bool) -> None:
        if active:
            self.lbl_active_pill.setText("● ACTIVE")
            self.lbl_active_pill.setStyleSheet(
                "background-color: rgba(24, 118, 78, 95); color: #4AE8AA; "
                "border: 1px solid rgba(74, 232, 170, 110); "
                "border-radius: 10px; padding: 1px 14px; font-size: 10px; font-weight: 700;"
            )
        else:
            self.lbl_active_pill.setText("● PAUSED")
            self.lbl_active_pill.setStyleSheet(
                "background-color: rgba(30, 32, 38, 160); color: #8A8F9B; "
                "border: 1px solid #2D2F36; "
                "border-radius: 10px; padding: 1px 14px; font-size: 10px; font-weight: 700;"
            )

    def _style_paused_off_btn(self, is_off: bool) -> None:
        if is_off:
            self.btn_paused_off.setStyleSheet(
                "QPushButton { background-color: #2E2212; color: #F7C266; "
                "border: 1px solid #C88C32; border-radius: 6px; padding: 0 10px; "
                "font-size: 10.5px; font-weight: 600; }"
            )
        else:
            self.btn_paused_off.setStyleSheet(
                "QPushButton { background-color: #191B21; color: #9DA3B0; "
                "border: 1px solid #30333C; border-radius: 6px; padding: 0 10px; "
                "font-size: 10.5px; font-weight: 500; }"
                "QPushButton:hover { border-color: #4A4E5C; color: #E2E5EC; }"
            )

    # ---- System Tray (Clean Tooltip — NO Version!) ----
    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = None
            return
        self._tray = QSystemTrayIcon(self)
        self._tray.setIcon(QIcon(build_tray_pixmap(*EXIT_RESTORE_RGB, self.config.sync_enabled)))
        self._tray.setToolTip(APP_NAME)

        menu = QMenu()
        menu.setStyleSheet(
            "QMenu { background-color: #141518; color: #ECEEF2; border: 1px solid #2B2C32; padding: 4px; }"
            "QMenu::item { padding: 6px 18px; border-radius: 4px; }"
            "QMenu::item:selected { background-color: #2A2115; color: #F5B54D; }"
        )
        act_open = QAction(f"Open {APP_NAME}", self)
        act_open.triggered.connect(self._restore_from_tray)
        self._act_toggle = QAction(
            "Pause Screen Sync (Ctrl+Alt+A)" if self.config.sync_enabled else "Resume Screen Sync (Ctrl+Alt+A)",
            self,
        )
        self._act_toggle.triggered.connect(lambda: self.btn_power.setChecked(not self.btn_power.isChecked()))
        act_test = QAction("Test Hardware RGB (R → G → B)", self)
        act_test.triggered.connect(lambda: self.engine.toggle_rgb_test())
        act_quit = QAction("Quit", self)
        act_quit.triggered.connect(self._quit_application)

        menu.addAction(act_open)
        menu.addAction(self._act_toggle)
        menu.addAction(act_test)
        menu.addSeparator()
        menu.addAction(act_quit)

        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                ctypes.windll.user32.ShowWindow(ctypes.c_void_p(hwnd), 9)  # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
            except Exception:
                pass

    # ---- Frameless Dragging ----
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and event.position().y() <= 44:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._drag_pos = None

    # ---- Control Slots ----
    def _on_minimize_clicked(self) -> None:
        if self.config.minimize_to_tray and self._tray is not None:
            self.hide()
        else:
            self.showMinimized()

    def _on_max_toggle(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _on_close_clicked(self) -> None:
        if self.config.minimize_to_tray and self._tray is not None:
            self.hide()
        else:
            self._quit_application()

    def _on_sync_toggled(self, checked: bool) -> None:
        self.config.sync_enabled = checked
        save_config(self.config)
        self._style_active_pill(checked)
        if not checked:
            self.engine.apply_paused_lighting()
        if hasattr(self, "_act_toggle"):
            self._act_toggle.setText(
                "Pause Screen Sync (Ctrl+Alt+A)" if checked else "Resume Screen Sync (Ctrl+Alt+A)"
            )

    def _on_pick_paused_color(self) -> None:
        initial = QColor(self.config.paused_color_hex)
        chosen = QColorDialog.getColor(initial, self, "Select Paused Keyboard Color")
        if chosen.isValid():
            hex_col = chosen.name().upper()
            self.config.paused_color_hex = hex_col
            self.config.paused_led_off = False
            self.btn_paused_off.blockSignals(True)
            self.btn_paused_off.setChecked(False)
            self.btn_paused_off.blockSignals(False)
            self._style_paused_off_btn(False)
            self.btn_paused_color.set_swatch_color(hex_col, dimmed=False)
            save_config(self.config)
            if not self.config.sync_enabled:
                self.engine.apply_paused_lighting()

    def _on_paused_off_toggled(self, is_off: bool) -> None:
        self.config.paused_led_off = is_off
        self._style_paused_off_btn(is_off)
        self.btn_paused_color.set_swatch_color(self.config.paused_color_hex, dimmed=is_off)
        save_config(self.config)
        if not self.config.sync_enabled:
            self.engine.apply_paused_lighting()

    def _set_region_mode(self, mode: str) -> None:
        self.config.region_mode = mode
        save_config(self.config)

    def _on_monitor_changed(self, _idx: int) -> None:
        mode = str(self.cmb_monitor.currentData() or "auto")
        self.config.monitor_mode = mode
        save_config(self.config)
        self.engine.set_monitor_mode(mode)

    def _on_fps_changed(self, val: int) -> None:
        self.config.target_fps = val
        self._refresh_fps_label()
        save_config(self.config)

    def _refresh_fps_label(self) -> None:
        if self.config.battery_saver and self._on_battery and self.config.target_fps > 24:
            self.lbl_fps_val.setText("24 FPS (Battery)")
        else:
            self.lbl_fps_val.setText(f"{self.config.target_fps} FPS")

    def _on_smooth_changed(self, val: int) -> None:
        self.config.smoothing_pct = val
        self.lbl_smooth_val.setText(f"{val}%")
        save_config(self.config)

    def _on_vib_changed(self, val: int) -> None:
        vib = round(val / 100.0, 2)
        self.config.vibrancy = vib
        self.lbl_vib_val.setText(f"{vib:.2f}x")
        save_config(self.config)

    def _on_bright_changed(self, val: int) -> None:
        self.config.brightness_pct = val
        self.lbl_bright_val.setText(f"{val}%")
        save_config(self.config)

    def _on_floor_changed(self, val: int) -> None:
        self.config.dark_floor_pct = val
        self.lbl_floor_val.setText(f"{val}%")
        save_config(self.config)

    def _on_minimize_pref_changed(self, tray_checked: bool) -> None:
        self.config.minimize_to_tray = tray_checked
        save_config(self.config)

    def _on_autostart_toggled(self, enabled: bool) -> None:
        AutoStartManager.set_enabled(enabled)

    def _on_autostop_toggled(self, enabled: bool) -> None:
        self.config.auto_stop_services = enabled
        save_config(self.config)
        if enabled and self.conflict_report.running_services:
            self.stop_services_now(elevate=True)

    def _on_battery_saver_toggled(self, enabled: bool) -> None:
        self.config.battery_saver = enabled
        save_config(self.config)
        self._refresh_fps_label()

    def _open_diagnostics(self) -> None:
        dlg = DiagnosticsDialog(self)
        dlg.exec()

    def stop_services_now(self, elevate: bool = True) -> None:
        self.conflict_report = BusConflictManager.stop_conflicting_services(elevate_if_needed=elevate)
        self.engine.request_reinit()
        self._update_conflict_labels()

    def refresh_conflict_status(self) -> None:
        self.conflict_report = BusConflictManager.run_audit(self.conflict_report.auto_stopped_services)
        self._update_conflict_labels()

    def reinit_all(self) -> None:
        self.monitors = discover_monitors()
        self.engine.update_monitors(self.monitors)
        self._populate_monitor_combo(preserve_selection=True)
        self.refresh_conflict_status()
        self.engine.request_reinit()

    def _update_conflict_labels(self) -> None:
        if self.conflict_report.is_clear:
            self.lbl_bus_val.setText("Bus Clear")
            self.lbl_bus_val.setStyleSheet("color: #36D399; font-size: 11.5px; font-weight: 600;")
        else:
            self.lbl_bus_val.setText(self.conflict_report.short_status)
            self.lbl_bus_val.setStyleSheet("color: #F87171; font-size: 11.5px; font-weight: 600;")

    def _update_resources(self) -> None:
        cpu_pct, ram_str, storage_str = self.resource_monitor.sample()
        self._last_cpu_pct = cpu_pct
        self.lbl_cpu_ov_val.setText("< 1.0 %" if cpu_pct < 1.0 else f"{cpu_pct:.1f} %")
        self.lbl_ram_val.setText(ram_str)
        self.lbl_storage_val.setText(storage_str)

        on_bat, _pct = get_battery_state()
        if on_bat != self._on_battery:
            self._on_battery = on_bat
            self.engine.set_battery_state(on_bat)
            self._refresh_fps_label()

        self._update_conflict_labels()

    def _update_live_ui(self) -> None:
        snap = self.engine.get_snapshot()
        r, g, b = snap.rgb
        sync_active = self.config.sync_enabled or snap.rgb_test_active
        leds_lit = sync_active or (not self.config.paused_led_off)

        self.laptop_preview.set_live_color(r, g, b, leds_lit)
        self.led_bar.set_color(r, g, b, leds_lit)

        hex_str = f"#{r:02X}{g:02X}{b:02X}"
        cname = describe_rgb_color(r, g, b)
        if snap.rgb_test_active:
            self.lbl_color_readout.setText(f"{snap.rgb_test_label} ({cname})")
        elif not sync_active:
            if self.config.paused_led_off:
                self.lbl_color_readout.setText("Paused Keyboard Color: LEDs Off")
            else:
                self.lbl_color_readout.setText(f"Paused Static Color: {hex_str} ({cname})")
        else:
            self.lbl_color_readout.setText(f"Current Keyboard Color: {hex_str} ({cname})")

        self.lbl_adapter_val.setText(snap.render_adapter)
        self.lbl_sampling_val.setText(snap.sampling_method)
        self.lbl_latency_val.setText(f"{snap.capture_ms:.1f} ms  (HW {snap.hw_write_ms:.1f} ms)")
        self.lbl_target_val.setText(snap.target_device)
        self.lbl_cap_mode_val.setText(snap.capture_short)

        cpu_tag = "< 1%" if getattr(self, "_last_cpu_pct", 0.0) < 1.0 else f"{getattr(self, '_last_cpu_pct', 0.0):.1f}%"
        bus_tag = "Bus: Clear" if self.conflict_report.is_clear else f"Bus: {self.conflict_report.short_status}"
        svc_tag = "Services Stopped" if self.conflict_report.is_clear else "Services Active"
        self.lbl_status_dot.setStyleSheet(
            f"color: {'#22C55E' if snap.connected and self.conflict_report.is_clear else '#F59E0B'}; font-size: 10px;"
        )
        self.lbl_status_text.setText(
            f"{snap.status_bar_conn}   |   {bus_tag}   |   {svc_tag}   |   CPU Impact {cpu_tag}"
        )

        q_rgb = (r // 16 * 16, g // 16 * 16, b // 16 * 16)
        if self._tray is not None and (q_rgb != self._tray_last_rgb or leds_lit != self._tray_last_on):
            self._tray.setIcon(QIcon(build_tray_pixmap(r, g, b, leds_lit)))
            self._tray_last_rgb = q_rgb
            self._tray_last_on = leds_lit

    def _quit_application(self) -> None:
        self._ui_timer.stop()
        self._res_timer.stop()
        self._cleanup_native_hooks()
        if self._tray is not None:
            self._tray.hide()
        self.engine.stop()
        QApplication.instance().quit()

    def closeEvent(self, event) -> None:
        if self.config.minimize_to_tray and self._tray is not None and self._tray.isVisible():
            event.ignore()
            self.hide()
        else:
            self._quit_application()
            event.accept()
