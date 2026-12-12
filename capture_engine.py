"""
capture_engine.py
Hybrid-GPU / fullscreen-safe screen capture engine with live region cropping
(Full Screen, Center Play Area, Ignore Bottom HUD), HSV saturation-weighted
color extraction, EMA temporal smoothing, and perceptual color naming.
"""

from __future__ import annotations

import colorsys
import inspect
import re
import threading
import time
from typing import Any, Optional

import numpy as np

import ctypes
from dataclasses import dataclass


@dataclass
class MonitorTarget:
    key: str          # e.g. "0:0"
    device_idx: int
    output_idx: int
    width: int
    height: int
    is_primary: bool
    label: str        # e.g. "Display 1 • 1920×1080 (Primary)"
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_ulong),
    ]


def _enumerate_win32_monitors() -> list[tuple[tuple[int, int, int, int], bool]]:
    if not hasattr(ctypes, "windll"):
        return []
    results: list[tuple[tuple[int, int, int, int], bool]] = []
    try:
        user32 = ctypes.windll.user32
        MonitorEnumProc = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_RECT), ctypes.c_longlong
        )

        def _cb(hmon, _hdc, _lprect, _lparam):
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if user32.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(mi)):
                r = mi.rcMonitor
                results.append(((r.left, r.top, r.right, r.bottom), bool(mi.dwFlags & 1)))
            return 1

        user32.EnumDisplayMonitors(0, 0, MonitorEnumProc(_cb), 0)
    except Exception:
        pass
    results.sort(key=lambda item: (not item[1], item[0][0], item[0][1]))
    return results


def discover_monitors() -> list[MonitorTarget]:
    """Enumerates all live DXGI display outputs and pairs them with Win32 monitor rectangles."""
    win_mons = _enumerate_win32_monitors()
    raw_dx: list[tuple[int, int, int, int, bool]] = []
    if dxcam is not None:
        try:
            info = dxcam.output_info()
            pat = re.compile(
                r"Device\[(\d+)\]\s+Output\[(\d+)\]:.*?Res:\((\d+),\s*(\d+)\).*?Primary:(True|False)",
                re.IGNORECASE,
            )
            for m in pat.finditer(info):
                raw_dx.append((int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), m.group(5).lower() == "true"))
        except Exception:
            pass

    if not raw_dx:
        if win_mons:
            for idx, (rc, is_pri) in enumerate(win_mons):
                w = max(1, rc[2] - rc[0])
                h = max(1, rc[3] - rc[1])
                raw_dx.append((0, idx, w, h, is_pri))
        else:
            raw_dx.append((0, 0, 1920, 1080, True))

    raw_dx.sort(key=lambda t: (not t[4], t[0], t[1]))
    targets: list[MonitorTarget] = []
    used_win: set[int] = set()

    for idx, (dev, out, w, h, is_pri) in enumerate(raw_dx, start=1):
        matched_rect = (0, 0, w, h)
        for wi, (rc, w_pri) in enumerate(win_mons):
            if wi in used_win:
                continue
            rw, rh = rc[2] - rc[0], rc[3] - rc[1]
            if w_pri == is_pri and ((rw == w and rh == h) or len(win_mons) == 1):
                matched_rect = rc
                used_win.add(wi)
                break
        else:
            for wi, (rc, _w_pri) in enumerate(win_mons):
                if wi not in used_win:
                    matched_rect = rc
                    used_win.add(wi)
                    break

        tag = " (Primary)" if is_pri else ""
        targets.append(
            MonitorTarget(
                key=f"{dev}:{out}",
                device_idx=dev,
                output_idx=out,
                width=w,
                height=h,
                is_primary=is_pri,
                label=f"Display {idx} • {w}×{h}{tag}",
                rect=matched_rect,
            )
        )
    return targets


def get_active_window_monitor_key(monitors: list[MonitorTarget]) -> Optional[str]:
    """Finds which MonitorTarget currently hosts the active foreground window."""
    if not monitors:
        return None
    if len(monitors) <= 1 or not hasattr(ctypes, "windll"):
        return monitors[0].key
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return monitors[0].key
        hmon = user32.MonitorFromWindow(ctypes.c_void_p(hwnd), 2)
        if not hmon:
            return monitors[0].key
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(mi)):
            return monitors[0].key
        rc = (mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom)
        for m in monitors:
            if m.rect == rc:
                return m.key
        cx = (rc[0] + rc[2]) // 2
        cy = (rc[1] + rc[3]) // 2
        for m in monitors:
            if m.rect[0] <= cx < m.rect[2] and m.rect[1] <= cy < m.rect[3]:
                return m.key
    except Exception:
        pass
    return monitors[0].key


try:
    import dxcam
except ImportError:
    dxcam = None

try:
    from windows_capture import Frame, InternalCaptureControl, WindowsCapture
except ImportError:
    WindowsCapture = None
    Frame = None
    InternalCaptureControl = None

try:
    import mss
except ImportError:
    mss = None


# =============================================================================
# Human-Readable Color Naming
# =============================================================================
def describe_rgb_color(r: int, g: int, b: int) -> str:
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    if v < 0.08:
        return "Off / Black"
    if s < 0.14:
        if v > 0.85:
            return "White"
        if v > 0.45:
            return "Silver"
        return "Charcoal"
    deg = h * 360.0
    if deg < 15 or deg >= 345:
        return "Crimson" if v < 0.7 else "Red"
    if deg < 32:
        return "Orange"
    if deg < 48:
        return "Amber"
    if deg < 68:
        return "Gold" if v < 0.8 else "Yellow"
    if deg < 95:
        return "Lime"
    if deg < 155:
        return "Emerald" if s > 0.5 else "Green"
    if deg < 185:
        return "Teal" if v < 0.7 else "Mint"
    if deg < 208:
        return "Cyan"
    if deg < 235:
        return "Azure"
    if deg < 262:
        return "Blue"
    if deg < 285:
        return "Indigo"
    if deg < 312:
        return "Violet"
    return "Magenta" if s > 0.5 else "Rose"


# =============================================================================
# Windows.Graphics.Capture (WGC) Fallback Wrapper
# =============================================================================
class _WGCCaptureSession:
    def __init__(self, monitor_index: int = 1, sample_grid: int = 24) -> None:
        self.monitor_index = monitor_index
        self.sample_grid = sample_grid
        self._lock = threading.Lock()
        self._latest_small_rgb: Optional[np.ndarray] = None
        self._stop_flag = False
        self._closed = False
        self._control: Any = None
        self._capture: Any = None

    def start(self) -> bool:
        if WindowsCapture is None:
            return False
        self._stop_flag = False
        self._closed = False

        try:
            capture = WindowsCapture(
                cursor_capture=False,
                draw_border=False,
                monitor_index=self.monitor_index,
                window_name=None,
            )
        except Exception:
            try:
                capture = WindowsCapture(
                    cursor_capture=False,
                    draw_border=False,
                    monitor_index=None,
                    window_name=None,
                )
            except Exception:
                return False

        @capture.event
        def on_frame_arrived(frame: Frame, capture_control: InternalCaptureControl) -> None:
            if self._stop_flag:
                try:
                    capture_control.stop()
                except Exception:
                    pass
                return
            try:
                buf = frame.frame_buffer
                h, w = buf.shape[:2]
                if h == 0 or w == 0:
                    return
                sy = max(1, h // self.sample_grid)
                sx = max(1, w // self.sample_grid)
                small_rgb = np.ascontiguousarray(buf[::sy, ::sx, 2::-1])
                with self._lock:
                    self._latest_small_rgb = small_rgb
            except Exception:
                pass

        @capture.event
        def on_closed() -> None:
            self._closed = True

        try:
            self._capture = capture
            self._control = capture.start_free_threaded()
            return True
        except Exception:
            self._closed = True
            return False

    def grab_downsampled(self) -> Optional[np.ndarray]:
        with self._lock:
            return self._latest_small_rgb

    @property
    def is_alive(self) -> bool:
        return not self._closed and not self._stop_flag

    def stop(self) -> None:
        self._stop_flag = True
        ctrl = self._control
        self._control = None
        if ctrl is not None:
            try:
                ctrl.stop()
            except Exception:
                pass


# =============================================================================
# Optimus / Fullscreen-Safe Screen Capture Engine
# =============================================================================
class ScreenCaptureEngine:
    def __init__(self, sample_grid: int = 24, gpu_adapters: Optional[list[dict[str, Any]]] = None) -> None:
        self.sample_grid = sample_grid
        self._gpu_adapters = gpu_adapters or []
        self._preferred_target: Optional[tuple[int, int]] = None
        self._active_target_key: str = "0:0"
        self.backend_short: str = "Initializing..."
        self.sampling_method_desc: str = "Initializing capture..."
        self.render_adapter_name: str = "Detecting GPU..."

        self._mode: str = "none"
        self._dxcam_cam: Any = None
        self._dxcam_supports_nfo: bool = False
        self._dxcam_backend_name: str = "dxgi"
        self._wgc_session: Optional[_WGCCaptureSession] = None
        self._mss_ctx: Any = None
        self._last_valid_small: Optional[np.ndarray] = None
        self._black_streak: int = 0
        self._error_streak: int = 0

    def _adapter_name_for_idx(self, dev_idx: int) -> str:
        for a in self._gpu_adapters:
            if int(a.get("device_idx", -1)) == dev_idx:
                return str(a.get("name", f"GPU {dev_idx}"))
        if self._gpu_adapters:
            return str(self._gpu_adapters[0].get("name", f"GPU {dev_idx}"))
        return f"DXGI Adapter {dev_idx}"

    @staticmethod
    def _downsample_rgb(frame: np.ndarray, grid: int = 24) -> Optional[np.ndarray]:
        if frame is None or frame.ndim != 3 or frame.shape[0] == 0 or frame.shape[1] == 0:
            return None
        h, w = frame.shape[:2]
        sy = max(1, h // grid)
        sx = max(1, w // grid)
        return frame[::sy, ::sx, :3]

    @staticmethod
    def _discover_dxcam_targets() -> list[tuple[int, int]]:
        targets: list[tuple[int, int, bool]] = []
        if dxcam is not None:
            try:
                info = dxcam.output_info()
                pat = re.compile(
                    r"Device\[(\d+)\]\s+Output\[(\d+)\]:.*?Primary:(True|False)",
                    re.IGNORECASE,
                )
                for m in pat.finditer(info):
                    targets.append((int(m.group(1)), int(m.group(2)), m.group(3).lower() == "true"))
            except Exception:
                pass
        if targets:
            targets.sort(key=lambda t: (not t[2], t[0], t[1]))
            ordered = [(d, o) for d, o, _ in targets]
        else:
            ordered = [(0, 0), (1, 0), (0, 1), (1, 1)]
        for pair in ((0, 0), (1, 0), (0, 1), (1, 1)):
            if pair not in ordered:
                ordered.append(pair)
        return ordered

    @staticmethod
    def _dxcam_create_supports_backend() -> bool:
        if dxcam is None:
            return False
        try:
            return "backend" in inspect.signature(dxcam.create).parameters
        except Exception:
            return False

    @staticmethod
    def _dxcam_grab_supports_nfo(cam: Any) -> bool:
        try:
            return "new_frame_only" in inspect.signature(cam.grab).parameters
        except Exception:
            return False

    def _safe_dxcam_grab(self, cam: Any, supports_nfo: bool) -> Optional[np.ndarray]:
        return cam.grab(new_frame_only=False) if supports_nfo else cam.grab()

    def set_preferred_target(self, target_key: Optional[str]) -> bool:
        parsed: Optional[tuple[int, int]] = None
        if target_key and ":" in target_key:
            try:
                d_s, o_s = target_key.split(":", 1)
                parsed = (int(d_s), int(o_s))
            except ValueError:
                parsed = None
        if parsed != self._preferred_target:
            self._preferred_target = parsed
            return True
        return False

    @property
    def active_target_key(self) -> str:
        return self._active_target_key

    def _try_init_dxcam(self, backends: tuple[str, ...]) -> bool:
        if dxcam is None:
            return False
        supports_backend_kw = self._dxcam_create_supports_backend()
        backend_list = backends if supports_backend_kw else ("dxgi",)
        targets = self._discover_dxcam_targets()
        if self._preferred_target is not None:
            targets = [self._preferred_target] + [t for t in targets if t != self._preferred_target]
        black_candidate: Optional[tuple[Any, bool, str, int, int]] = None

        for backend in backend_list:
            for dev_idx, out_idx in targets:
                cam = None
                try:
                    kwargs: dict[str, Any] = {
                        "device_idx": dev_idx,
                        "output_idx": out_idx,
                        "output_color": "RGB",
                    }
                    if supports_backend_kw:
                        kwargs["backend"] = backend
                    cam = dxcam.create(**kwargs)
                    if cam is None:
                        continue

                    supports_nfo = self._dxcam_grab_supports_nfo(cam)
                    frame = None
                    for _ in range(4):
                        frame = self._safe_dxcam_grab(cam, supports_nfo)
                        if frame is not None and frame.size > 0:
                            break
                        time.sleep(0.012)

                    if frame is None or frame.size == 0:
                        try:
                            cam.release()
                        except Exception:
                            pass
                        continue

                    small = self._downsample_rgb(frame, self.sample_grid)
                    if small is not None and int(small.max()) > 0:
                        if black_candidate is not None:
                            try:
                                black_candidate[0].release()
                            except Exception:
                                pass
                        self._bind_dxcam(cam, supports_nfo, backend, dev_idx, out_idx, small)
                        return True

                    if black_candidate is None:
                        black_candidate = (cam, supports_nfo, backend, dev_idx, out_idx)
                    else:
                        try:
                            cam.release()
                        except Exception:
                            pass
                except Exception:
                    if cam is not None:
                        try:
                            cam.release()
                        except Exception:
                            pass
                    continue

        if black_candidate is not None:
            cam, supports_nfo, backend, dev_idx, out_idx = black_candidate
            self._bind_dxcam(cam, supports_nfo, backend, dev_idx, out_idx, None)
            return True
        return False

    def _bind_dxcam(
        self,
        cam: Any,
        supports_nfo: bool,
        backend: str,
        dev_idx: int,
        out_idx: int,
        initial_small: Optional[np.ndarray],
    ) -> None:
        self._dxcam_cam = cam
        self._dxcam_supports_nfo = supports_nfo
        self._dxcam_backend_name = backend
        self._mode = "dxcam"
        self._active_target_key = f"{dev_idx}:{out_idx}"
        self.backend_short = f"{backend.upper()} GPU{dev_idx}:OUT{out_idx}"
        self.sampling_method_desc = (
            "DXGI Desktop Duplication (GPU Accelerated)"
            if backend == "dxgi"
            else "WinRT Desktop Capture (GPU Accelerated)"
        )
        self.render_adapter_name = self._adapter_name_for_idx(dev_idx)
        if initial_small is not None:
            self._last_valid_small = initial_small
        self._black_streak = 0
        self._error_streak = 0

    def _try_init_wgc(self) -> bool:
        if WindowsCapture is None:
            return False
        session = _WGCCaptureSession(monitor_index=1, sample_grid=self.sample_grid)
        if not session.start():
            return False
        deadline = time.perf_counter() + 0.5
        while time.perf_counter() < deadline:
            frame = session.grab_downsampled()
            if frame is not None:
                self._wgc_session = session
                self._mode = "wgc"
                self.backend_short = "WGC Framebuffer"
                self.sampling_method_desc = "Windows.Graphics.Capture (WGC)"
                self.render_adapter_name = self._adapter_name_for_idx(0)
                self._last_valid_small = frame
                self._black_streak = 0
                self._error_streak = 0
                return True
            time.sleep(0.02)
        session.stop()
        return False

    def _try_init_mss(self) -> bool:
        if mss is None:
            return False
        try:
            ctx = mss.mss()
            mon = ctx.monitors[1] if len(ctx.monitors) > 1 else ctx.monitors[0]
            raw = ctx.grab(mon)
            arr = np.asarray(raw, dtype=np.uint8)
            if arr.ndim == 3 and arr.shape[2] >= 3:
                self._mss_ctx = ctx
                self._mode = "mss"
                self.backend_short = "MSS GDI"
                self.sampling_method_desc = "MSS Desktop BitBlt (Fallback)"
                self.render_adapter_name = self._adapter_name_for_idx(0)
                self._black_streak = 0
                self._error_streak = 0
                return True
            ctx.close()
        except Exception:
            pass
        return False

    def initialize(self) -> bool:
        self.close()
        if self._try_init_dxcam(("dxgi", "winrt")):
            return True
        if self._try_init_wgc():
            return True
        if self._try_init_mss():
            return True
        self._mode = "none"
        self.backend_short = "No Capture Backend"
        self.sampling_method_desc = "Unavailable"
        return False

    def _probe_wgc_rescue(self) -> bool:
        if WindowsCapture is None:
            return False
        probe = _WGCCaptureSession(monitor_index=1, sample_grid=self.sample_grid)
        if not probe.start():
            return False
        deadline = time.perf_counter() + 0.35
        while time.perf_counter() < deadline:
            frame = probe.grab_downsampled()
            if frame is not None and int(frame.max()) > 0:
                self.close()
                self._wgc_session = probe
                self._mode = "wgc"
                self.backend_short = "WGC Framebuffer (Auto)"
                self.sampling_method_desc = "Windows.Graphics.Capture (Auto-Switched)"
                self._last_valid_small = frame
                self._black_streak = 0
                self._error_streak = 0
                return True
            time.sleep(0.02)
        probe.stop()
        return False

    def grab_downsampled(self) -> tuple[Optional[np.ndarray], float]:
        t0 = time.perf_counter()
        if self._mode == "none":
            self.initialize()
            if self._mode == "none":
                return (None, 0.0)

        small: Optional[np.ndarray] = None
        if self._mode == "dxcam" and self._dxcam_cam is not None:
            try:
                frame = self._safe_dxcam_grab(self._dxcam_cam, self._dxcam_supports_nfo)
                if frame is not None and frame.size > 0:
                    small = self._downsample_rgb(frame, self.sample_grid)
                    self._error_streak = 0
                else:
                    small = self._last_valid_small
                    self._error_streak += 1
            except Exception:
                self._error_streak += 1
                small = None

            if self._error_streak >= 25:
                self._error_streak = 0
                self.initialize()
                return (self._last_valid_small, (time.perf_counter() - t0) * 1000.0)

            if small is not None:
                if int(small.max()) == 0:
                    self._black_streak += 1
                    if self._black_streak == 60 and self._dxcam_backend_name == "dxgi":
                        self._probe_wgc_rescue()
                else:
                    self._black_streak = 0
                self._last_valid_small = small

        elif self._mode == "wgc" and self._wgc_session is not None:
            if not self._wgc_session.is_alive:
                self.initialize()
                return (self._last_valid_small, (time.perf_counter() - t0) * 1000.0)
            small = self._wgc_session.grab_downsampled() or self._last_valid_small
            if small is not None:
                self._last_valid_small = small

        elif self._mode == "mss" and self._mss_ctx is not None:
            try:
                mon = self._mss_ctx.monitors[1] if len(self._mss_ctx.monitors) > 1 else self._mss_ctx.monitors[0]
                raw = self._mss_ctx.grab(mon)
                arr = np.asarray(raw, dtype=np.uint8)
                h, w = arr.shape[:2]
                sy = max(1, h // self.sample_grid)
                sx = max(1, w // self.sample_grid)
                small = np.ascontiguousarray(arr[::sy, ::sx, 2::-1])
                self._last_valid_small = small
            except Exception:
                self.initialize()
                small = self._last_valid_small

        return (small, (time.perf_counter() - t0) * 1000.0)

    def close(self) -> None:
        if self._dxcam_cam is not None:
            try:
                self._dxcam_cam.release()
            except Exception:
                pass
            self._dxcam_cam = None
        if self._wgc_session is not None:
            try:
                self._wgc_session.stop()
            except Exception:
                pass
            self._wgc_session = None
        if self._mss_ctx is not None:
            try:
                self._mss_ctx.close()
            except Exception:
                pass
            self._mss_ctx = None
        self._mode = "none"


# =============================================================================
# Vectorized Color Processor with Region Cropping & Smoothing %
# =============================================================================
class AmbilightColorProcessor:
    def __init__(self) -> None:
        self._ema_rgb: Optional[np.ndarray] = None
        self._last_ts: float = time.perf_counter()

    def reset(self) -> None:
        self._ema_rgb = None
        self._last_ts = time.perf_counter()

    @staticmethod
    def _crop_region(small_rgb: np.ndarray, region_mode: str) -> np.ndarray:
        h, w = small_rgb.shape[:2]
        if region_mode == "center" and h >= 5 and w >= 5:
            y0, y1 = int(h * 0.20), max(int(h * 0.80), int(h * 0.20) + 1)
            x0, x1 = int(w * 0.20), max(int(w * 0.80), int(w * 0.20) + 1)
            return small_rgb[y0:y1, x0:x1]
        if region_mode == "no_hud" and h >= 5:
            y1 = max(1, int(h * 0.82))
            return small_rgb[:y1, :]
        return small_rgb

    def process(
        self,
        small_rgb: np.ndarray,
        region_mode: str,
        smoothing_pct: float,
        vibrancy: float,
        brightness_pct: float,
        dark_floor_pct: float = 8.0,
    ) -> tuple[int, int, int]:
        cropped = self._crop_region(small_rgb, region_mode)
        pixels = cropped.reshape(-1, 3)

        max_c = pixels.max(axis=1)
        min_c = pixels.min(axis=1)

        valid_mask = (max_c >= 18) & (min_c <= 240)
        if int(valid_mask.sum()) >= 4:
            sel_pixels = pixels[valid_mask].astype(np.float32)
            sel_max = max_c[valid_mask].astype(np.float32)
            sel_min = min_c[valid_mask].astype(np.float32)
        else:
            sel_pixels = pixels.astype(np.float32)
            sel_max = max_c.astype(np.float32)
            sel_min = min_c.astype(np.float32)

        v = sel_max * (1.0 / 255.0)
        delta = (sel_max - sel_min) * (1.0 / 255.0)
        s = np.divide(delta, np.maximum(v, 1e-6), out=np.zeros_like(v), where=sel_max > 0)

        weights = np.power(s, 1.6) * v
        w_sum = float(weights.sum())
        if w_sum > 1e-3:
            target_rgb = (sel_pixels * weights[:, None]).sum(axis=0) / w_sum
        else:
            target_rgb = sel_pixels.mean(axis=0)

        h, sat, val = colorsys.rgb_to_hsv(
            float(target_rgb[0]) / 255.0,
            float(target_rgb[1]) / 255.0,
            float(target_rgb[2]) / 255.0,
        )
        sat = min(1.0, max(0.0, sat * float(vibrancy)))
        br_r, br_g, br_b = colorsys.hsv_to_rgb(h, sat, val)
        boosted = np.array([br_r * 255.0, br_g * 255.0, br_b * 255.0], dtype=np.float32)

        now = time.perf_counter()
        dt = max(0.005, min(0.25, now - self._last_ts))
        self._last_ts = now

        # smoothing_pct: 0% -> responsiveness 1.0 (instant), 35% -> 0.65, 95% -> 0.05
        resp = max(0.05, min(1.0, 1.0 - (float(smoothing_pct) / 100.0)))
        if resp >= 0.99 or self._ema_rgb is None:
            self._ema_rgb = boosted
        else:
            alpha = 1.0 - ((1.0 - resp) ** (dt * 30.0))
            alpha = max(0.02, min(1.0, alpha))
            self._ema_rgb = self._ema_rgb + alpha * (boosted - self._ema_rgb)

        rgb_out = self._ema_rgb.copy()
        floor_v = max(0.0, min(0.35, float(dark_floor_pct) / 100.0))
        if floor_v > 0.001 and float(brightness_pct) > 0.0:
            fh, fs, fv = colorsys.rgb_to_hsv(
                float(np.clip(rgb_out[0], 0.0, 255.0)) / 255.0,
                float(np.clip(rgb_out[1], 0.0, 255.0)) / 255.0,
                float(np.clip(rgb_out[2], 0.0, 255.0)) / 255.0,
            )
            if fv < floor_v:
                if fv < 0.02 and fs < 0.08:
                    fh, fs = 0.095, 0.35
                fr, fg, fb = colorsys.hsv_to_rgb(fh, fs, floor_v)
                rgb_out = np.array([fr * 255.0, fg * 255.0, fb * 255.0], dtype=np.float32)

        scale = max(0.0, min(1.0, float(brightness_pct) / 100.0))
        out = np.clip(np.rint(rgb_out * scale), 0, 255).astype(np.int32)
        return (int(out[0]), int(out[1]), int(out[2]))
