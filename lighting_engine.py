"""
lighting_engine.py
Universal, low-latency, non-hardcoded keyboard RGB lighting controller.

Auto-probed hardware backends (in priority order):
  1. ASUS TUF ACPI WMI (\\.\ATKACPI, TUF_KB 0x00100056 / 0x0010005A, fast 0xB3 RAM mode)
  2. ASUS USB Aura HID (dynamically scans any VID=0x0B05 vendor page >= 0xFF00, len >= 17)
  3. Universal Microsoft HID LampArray (Usage Page 0x0059 — works across modern brands)
  4. OpenRGB SDK Client (127.0.0.1:6742 — universal fallback if OpenRGB Server is running)
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import socket
import struct
import threading
import time
from typing import Any, Optional

try:
    import hid  # from `pip install hidapi`
except ImportError:
    hid = None


ASUS_VID = 0x0B05
PREFERRED_AURA_USAGE_PAGES = (0xFF31, 0xFF59, 0xFF30)

# ASUS ATKACPI WMI Driver Constants
ATKACPI_PATH = r"\\.\ATKACPI"
ATKACPI_CONTROL_CODE = 0x0022240C
ATKACPI_DEVS = 0x53564544  # "DEVS"

TUF_KB = 0x00100056
TUF_KB2 = 0x0010005A
TUF_KB_STATE = 0x00100057
TUF_KB_BRIGHTNESS = 0x00050021

TUF_CMD_SET_RAM = 0xB3
TUF_CMD_SAVE_BIOS = 0xB4

# G-Helper verified USB Aura HID initialization handshake (Report ID 0x5D)
PKT_INIT_HANDSHAKE: tuple[bytes, ...] = (
    bytes([0x5D, 0xB9]),
    bytes([
        0x5D, 0x41, 0x53, 0x55, 0x53, 0x20, 0x54, 0x65,
        0x63, 0x68, 0x2E, 0x49, 0x6E, 0x63, 0x2E,
    ]),
    bytes([0x5D, 0x05, 0x20, 0x31, 0x00, 0x1A]),
    bytes([0x5D, 0xBD, 0x01, 0xFF, 0x1F, 0xFF, 0xFF, 0xFF]),
)
PKT_COMMIT_1 = bytes([0x5D, 0xB5, 0x00, 0x00, 0x00])
PKT_COMMIT_2 = bytes([0x5D, 0xB4])

EXIT_RESTORE_RGB: tuple[int, int, int] = (224, 146, 27)  # Clean warm amber on exit

MAX_ACPI_WRITE_HZ = 60.0
MAX_HID_WRITE_HZ = 60.0

_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x00000080
_HIDP_STATUS_SUCCESS = 0x00110000


class _HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", ctypes.c_ushort),
        ("UsagePage", ctypes.c_ushort),
        ("InputReportByteLength", ctypes.c_ushort),
        ("OutputReportByteLength", ctypes.c_ushort),
        ("FeatureReportByteLength", ctypes.c_ushort),
        ("Reserved", ctypes.c_ushort * 17),
        ("NumberLinkCollectionNodes", ctypes.c_ushort),
        ("NumberInputButtonCaps", ctypes.c_ushort),
        ("NumberInputValueCaps", ctypes.c_ushort),
        ("NumberInputDataIndices", ctypes.c_ushort),
        ("NumberOutputButtonCaps", ctypes.c_ushort),
        ("NumberOutputValueCaps", ctypes.c_ushort),
        ("NumberOutputDataIndices", ctypes.c_ushort),
        ("NumberFeatureButtonCaps", ctypes.c_ushort),
        ("NumberFeatureValueCaps", ctypes.c_ushort),
        ("NumberFeatureDataIndices", ctypes.c_ushort),
    ]


class _HIDP_RANGE(ctypes.Structure):
    _fields_ = [
        ("UsageMin", ctypes.c_ushort),
        ("UsageMax", ctypes.c_ushort),
        ("StringMin", ctypes.c_ushort),
        ("StringMax", ctypes.c_ushort),
        ("DesignatorMin", ctypes.c_ushort),
        ("DesignatorMax", ctypes.c_ushort),
        ("DataIndexMin", ctypes.c_ushort),
        ("DataIndexMax", ctypes.c_ushort),
    ]


class _HIDP_NOT_RANGE(ctypes.Structure):
    _fields_ = [
        ("Usage", ctypes.c_ushort),
        ("Reserved1", ctypes.c_ushort),
        ("StringIndex", ctypes.c_ushort),
        ("Reserved2", ctypes.c_ushort),
        ("DesignatorIndex", ctypes.c_ushort),
        ("Reserved3", ctypes.c_ushort),
        ("DataIndex", ctypes.c_ushort),
        ("Reserved4", ctypes.c_ushort),
    ]


class _HIDP_VALUE_UNION(ctypes.Union):
    _fields_ = [("Range", _HIDP_RANGE), ("NotRange", _HIDP_NOT_RANGE)]


class _HIDP_VALUE_CAPS(ctypes.Structure):
    _fields_ = [
        ("UsagePage", ctypes.c_ushort),
        ("ReportID", ctypes.c_ubyte),
        ("IsAlias", ctypes.c_ubyte),
        ("BitField", ctypes.c_ushort),
        ("LinkCollection", ctypes.c_ushort),
        ("LinkUsage", ctypes.c_ushort),
        ("LinkUsagePage", ctypes.c_ushort),
        ("IsRange", ctypes.c_ubyte),
        ("IsStringRange", ctypes.c_ubyte),
        ("IsDesignatorRange", ctypes.c_ubyte),
        ("IsAbsolute", ctypes.c_ubyte),
        ("HasNull", ctypes.c_ubyte),
        ("Reserved", ctypes.c_ubyte),
        ("BitSize", ctypes.c_ushort),
        ("ReportCount", ctypes.c_ushort),
        ("Reserved2", ctypes.c_ushort * 5),
        ("UnitsExp", ctypes.c_ulong),
        ("Units", ctypes.c_ulong),
        ("LogicalMin", ctypes.c_long),
        ("LogicalMax", ctypes.c_long),
        ("PhysicalMin", ctypes.c_long),
        ("PhysicalMax", ctypes.c_long),
        ("u", _HIDP_VALUE_UNION),
    ]


def _setup_win32_file_api() -> Any:
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.DeviceIoControl.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k32.DeviceIoControl.restype = wintypes.BOOL
    return k32


def query_hid_caps(device_path: str) -> tuple[int, int, dict[int, int]]:
    try:
        k32 = _setup_win32_file_api()
        hid_dll = ctypes.windll.hid
        hid_dll.HidD_GetPreparsedData.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        hid_dll.HidD_GetPreparsedData.restype = wintypes.BOOLEAN
        hid_dll.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        hid_dll.HidD_FreePreparsedData.restype = wintypes.BOOLEAN
        hid_dll.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HIDP_CAPS)]
        hid_dll.HidP_GetCaps.restype = ctypes.c_long
        hid_dll.HidP_GetValueCaps.argtypes = [
            ctypes.c_int,
            ctypes.POINTER(_HIDP_VALUE_CAPS),
            ctypes.POINTER(ctypes.c_ushort),
            ctypes.c_void_p,
        ]
        hid_dll.HidP_GetValueCaps.restype = ctypes.c_long

        handle = k32.CreateFileW(
            device_path,
            0,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE,
            None,
            _OPEN_EXISTING,
            0,
            None,
        )
        if not handle or handle == _INVALID_HANDLE_VALUE:
            return (0, 0, {})

        preparsed = ctypes.c_void_p()
        feature_map: dict[int, int] = {}
        try:
            if not hid_dll.HidD_GetPreparsedData(handle, ctypes.byref(preparsed)):
                return (0, 0, {})
            caps = _HIDP_CAPS()
            if hid_dll.HidP_GetCaps(preparsed, ctypes.byref(caps)) != _HIDP_STATUS_SUCCESS:
                return (0, 0, {})

            n_feat = int(caps.NumberFeatureValueCaps)
            if n_feat > 0:
                arr = (_HIDP_VALUE_CAPS * n_feat)()
                length = ctypes.c_ushort(n_feat)
                if hid_dll.HidP_GetValueCaps(2, arr, ctypes.byref(length), preparsed) == _HIDP_STATUS_SUCCESS:
                    for i in range(int(length.value)):
                        vc = arr[i]
                        if vc.UsagePage == 0x0059:
                            rid = int(vc.ReportID)
                            if vc.IsRange:
                                for u in range(int(vc.u.Range.UsageMin), int(vc.u.Range.UsageMax) + 1):
                                    feature_map[u] = rid
                            else:
                                feature_map[int(vc.u.NotRange.Usage)] = rid
                            if vc.LinkUsagePage == 0x0059 and vc.LinkUsage:
                                feature_map[int(vc.LinkUsage)] = rid

            return (
                int(caps.OutputReportByteLength),
                int(caps.FeatureReportByteLength),
                feature_map,
            )
        finally:
            if preparsed.value:
                hid_dll.HidD_FreePreparsedData(preparsed)
            k32.CloseHandle(handle)
    except Exception:
        return (0, 0, {})


# =============================================================================
# Backend 1: ASUS TUF ACPI WMI Controller (\\.\ATKACPI — Fast 0xB3 RAM Mode)
# =============================================================================
class AsusTufAcpiDriver:
    def __init__(self) -> None:
        self._k32 = _setup_win32_file_api()
        self._handle: Any = None
        self._active_dev_id: int = TUF_KB
        self._active_cmd_byte: int = TUF_CMD_SET_RAM
        self._last_error: str = ""
        self._in_buf = ctypes.create_string_buffer(18)
        self._out_buf = ctypes.create_string_buffer(16)
        self._bytes_ret = wintypes.DWORD(0)

    @property
    def is_open(self) -> bool:
        return self._handle is not None and self._handle != _INVALID_HANDLE_VALUE

    @property
    def target_device_name(self) -> str:
        mode = "RAM 0xB3" if self._active_cmd_byte == TUF_CMD_SET_RAM else "BIOS 0xB4"
        return f"ASUS TUF Keyboard ({mode})"

    @property
    def status_bar_name(self) -> str:
        mode = "RAM 0xB3" if self._active_cmd_byte == TUF_CMD_SET_RAM else "BIOS 0xB4"
        return f"ATKACPI ({mode})"

    @property
    def last_error(self) -> str:
        return self._last_error

    def _call_method(self, method_id: int, args: bytes) -> Optional[bytes]:
        if not self.is_open:
            return None
        acpi_buf = struct.pack("<II", method_id, len(args)) + args
        in_buf = ctypes.create_string_buffer(acpi_buf, len(acpi_buf))
        out_buf = ctypes.create_string_buffer(16)
        bytes_returned = wintypes.DWORD(0)
        ok = self._k32.DeviceIoControl(
            self._handle,
            ATKACPI_CONTROL_CODE,
            in_buf,
            len(acpi_buf),
            out_buf,
            len(out_buf),
            ctypes.byref(bytes_returned),
            None,
        )
        return out_buf.raw if ok else None

    def device_set_int(self, device_id: int, status: int) -> int:
        res = self._call_method(ATKACPI_DEVS, struct.pack("<II", device_id, status & 0xFFFFFFFF))
        return int(struct.unpack("<I", res[:4])[0]) if res and len(res) >= 4 else -1

    def device_set_bytes(self, device_id: int, params: bytes) -> int:
        res = self._call_method(ATKACPI_DEVS, struct.pack("<I", device_id) + params)
        return int(struct.unpack("<I", res[:4])[0]) if res and len(res) >= 4 else -1

    def open_and_probe(self) -> bool:
        self.close()
        handle = self._k32.CreateFileW(
            ATKACPI_PATH,
            _GENERIC_READ | _GENERIC_WRITE,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE,
            None,
            _OPEN_EXISTING,
            _FILE_ATTRIBUTE_NORMAL,
            None,
        )
        if not handle or handle == _INVALID_HANDLE_VALUE:
            self._last_error = f"ATKACPI unavailable (WinError {ctypes.GetLastError()})"
            return False

        self._handle = handle
        self.device_set_int(TUF_KB_BRIGHTNESS, 0x80 | 3)
        if self.device_set_int(TUF_KB_STATE, 0x00FF01BD) != 1:
            self.device_set_int(TUF_KB_STATE, 0x00FF00BD)

        for dev_id in (TUF_KB, TUF_KB2):
            for cmd in (TUF_CMD_SET_RAM, TUF_CMD_SAVE_BIOS):
                if self.device_set_bytes(dev_id, bytes([cmd, 0x00, 0xE0, 0x92, 0x1B, 0xEB])) == 1:
                    self._active_dev_id = dev_id
                    self._active_cmd_byte = cmd
                    self._last_error = ""
                    return True

        self._last_error = "ATKACPI present, TUF_KB not supported on this motherboard"
        self.close()
        return False

    def set_color(self, r: int, g: int, b: int) -> bool:
        if not self.is_open:
            return False
        struct.pack_into(
            "<IIIBBBBBB",
            self._in_buf,
            0,
            ATKACPI_DEVS,
            10,
            self._active_dev_id,
            self._active_cmd_byte,
            0x00,
            r,
            g,
            b,
            0xEB,
        )
        ok = self._k32.DeviceIoControl(
            self._handle,
            ATKACPI_CONTROL_CODE,
            self._in_buf,
            18,
            self._out_buf,
            16,
            ctypes.byref(self._bytes_ret),
            None,
        )
        if ok and struct.unpack_from("<I", self._out_buf, 0)[0] == 1:
            return True

        alt = TUF_CMD_SAVE_BIOS if self._active_cmd_byte == TUF_CMD_SET_RAM else TUF_CMD_SET_RAM
        if self.device_set_bytes(self._active_dev_id, bytes([alt, 0x00, r, g, b, 0xEB])) == 1:
            self._active_cmd_byte = alt
            return True
        return False

    def close(self) -> None:
        if self.is_open:
            try:
                self._k32.CloseHandle(self._handle)
            except Exception:
                pass
        self._handle = None


# =============================================================================
# Backend 4: Minimal Pure-Python OpenRGB SDK Client (127.0.0.1:6742)
# =============================================================================
class OpenRGBClient:
    """Lightweight TCP client for OpenRGB SDK Server (fallback for any brand)."""

    MAGIC = b"ORGB"
    PKT_REQUEST_CONTROLLER_COUNT = 0
    PKT_REQUEST_CONTROLLER_DATA = 1
    PKT_SET_CLIENT_NAME = 50
    PKT_RGBCONTROLLER_UPDATELEDS = 1050

    def __init__(self, host: str = "127.0.0.1", port: int = 6742) -> None:
        self.host = host
        self.port = port
        self._sock: Optional[socket.socket] = None
        self._devices: list[tuple[int, str, int]] = []  # (dev_idx, name, led_count)

    @property
    def is_connected(self) -> bool:
        return self._sock is not None and len(self._devices) > 0

    @property
    def summary_name(self) -> str:
        if not self._devices:
            return "OpenRGB Server"
        return self._devices[0][1]

    def _send_packet(self, dev_idx: int, pkt_id: int, payload: bytes) -> None:
        assert self._sock is not None
        header = struct.pack("<4sIII", self.MAGIC, dev_idx, pkt_id, len(payload))
        self._sock.sendall(header + payload)

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        buf = bytearray()
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("OpenRGB socket closed")
            buf.extend(chunk)
        return bytes(buf)

    def _recv_packet(self) -> tuple[int, int, bytes]:
        hdr = self._recv_exact(16)
        magic, dev_idx, pkt_id, length = struct.unpack("<4sIII", hdr)
        if magic != self.MAGIC:
            raise ValueError("Invalid OpenRGB magic")
        data = self._recv_exact(length) if length > 0 else b""
        return (dev_idx, pkt_id, data)

    @staticmethod
    def _parse_controller_name_and_leds(data: bytes) -> tuple[str, int]:
        """Minimal safe parser for OpenRGB ControllerData (protocol v0)."""
        off = 4  # skip data_size
        if len(data) < 12:
            return ("OpenRGB Device", 1)
        off += 4  # skip device type
        name_len = struct.unpack_from("<H", data, off)[0]
        off += 2
        name = data[off : off + name_len].rstrip(b"\x00").decode("utf-8", errors="replace")
        off += name_len
        # Skip description, version, serial, location (4 length-prefixed strings)
        for _ in range(4):
            if off + 2 > len(data):
                return (name or "OpenRGB Device", 1)
            slen = struct.unpack_from("<H", data, off)[0]
            off += 2 + slen
        # Skip modes
        if off + 2 > len(data):
            return (name or "OpenRGB Device", 1)
        num_modes = struct.unpack_from("<H", data, off)[0]
        off += 2
        off += 4  # active_mode
        for _ in range(num_modes):
            if off + 2 > len(data):
                return (name or "OpenRGB Device", 1)
            mlen = struct.unpack_from("<H", data, off)[0]
            off += 2 + mlen
            off += 4 * 9  # value..color_mode (9 uint32s)
            if off + 2 > len(data):
                return (name or "OpenRGB Device", 1)
            num_cols = struct.unpack_from("<H", data, off)[0]
            off += 2 + num_cols * 4
        # Skip zones
        if off + 2 > len(data):
            return (name or "OpenRGB Device", 1)
        num_zones = struct.unpack_from("<H", data, off)[0]
        off += 2
        for _ in range(num_zones):
            if off + 2 > len(data):
                return (name or "OpenRGB Device", 1)
            zlen = struct.unpack_from("<H", data, off)[0]
            off += 2 + zlen
            off += 4 * 4  # type, leds_min, leds_max, leds_count
            if off + 2 > len(data):
                return (name or "OpenRGB Device", 1)
            mlen = struct.unpack_from("<H", data, off)[0]
            off += 2 + mlen
        # Read num_leds
        if off + 2 > len(data):
            return (name or "OpenRGB Device", 1)
        num_leds = struct.unpack_from("<H", data, off)[0]
        return (name or "OpenRGB Device", max(1, min(num_leds, 512)))

    def connect(self) -> bool:
        self.close()
        try:
            sock = socket.create_connection((self.host, self.port), timeout=0.25)
            sock.settimeout(0.5)
            self._sock = sock
            self._send_packet(0, self.PKT_SET_CLIENT_NAME, b"AmbientSync\x00")
            self._send_packet(0, self.PKT_REQUEST_CONTROLLER_COUNT, b"")
            _, _, data = self._recv_packet()
            count = struct.unpack("<I", data[:4])[0] if len(data) >= 4 else 0
            if count == 0:
                self.close()
                return False

            for idx in range(min(count, 16)):
                self._send_packet(idx, self.PKT_REQUEST_CONTROLLER_DATA, b"")
                _, _, cdata = self._recv_packet()
                name, leds = self._parse_controller_name_and_leds(cdata)
                self._devices.append((idx, name, leds))

            return len(self._devices) > 0
        except Exception:
            self.close()
            return False

    def set_color(self, r: int, g: int, b: int) -> bool:
        if not self.is_connected or self._sock is None:
            return False
        try:
            color_word = struct.pack("<BBBB", r, g, b, 0)
            for idx, _, led_count in self._devices:
                body = struct.pack("<H", led_count) + (color_word * led_count)
                payload = struct.pack("<I", 4 + len(body)) + body
                self._send_packet(idx, self.PKT_RGBCONTROLLER_UPDATELEDS, payload)
            return True
        except Exception:
            self.close()
            return False

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
        self._sock = None
        self._devices.clear()


# =============================================================================
# Unified Lighting Controller (Auto-Detects Any Supported Hardware)
# =============================================================================
@dataclass
class AuraEndpoint:
    path_bytes: bytes
    path_str: str
    usage_page: int
    usage: int
    output_len: int
    feature_len: int
    handle: Any
    product_str: str = ""
    verified: bool = False
    active_method: str = "write"
    feature_map: dict[int, int] = field(default_factory=dict)
    lamp_count: int = 1


class UnifiedLightingController:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._backend_kind: str = "none"  # "acpi", "aura_hid", "lamparray", "openrgb"
        self._acpi = AsusTufAcpiDriver()
        self._openrgb = OpenRGBClient()
        self._endpoints: list[AuraEndpoint] = []
        self._primary_ep: Optional[AuraEndpoint] = None

        self._frames_written: int = 0
        self._last_rgb: Optional[tuple[int, int, int]] = None
        self._last_write_ts: float = 0.0
        self._last_write_ms: float = 0.0
        self._target_device_label: str = "Probing..."
        self._status_bar_label: str = "Probing RGB driver..."
        self._diag_lines: list[str] = []

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._backend_kind != "none"

    @property
    def frames_written(self) -> int:
        with self._lock:
            return self._frames_written

    @property
    def last_write_ms(self) -> float:
        with self._lock:
            return self._last_write_ms

    @property
    def target_device_label(self) -> str:
        with self._lock:
            return self._target_device_label

    @property
    def status_bar_label(self) -> str:
        with self._lock:
            return self._status_bar_label

    @property
    def diag_log(self) -> str:
        with self._lock:
            return "\n".join(self._diag_lines)

    @staticmethod
    def _pad_packet(payload: bytes, target_len: int) -> bytes:
        length = target_len if target_len > 0 else 65
        return payload[:length] if len(payload) >= length else payload + bytes(length - len(payload))

    def _send_aura_packet(self, ep: AuraEndpoint, payload: bytes) -> bool:
        for length in ([ep.output_len] if ep.output_len >= 17 else [65, 17]):
            try:
                res = ep.handle.write(self._pad_packet(payload, length))
                if res is not None and res > 0:
                    ep.output_len = length
                    ep.active_method = "write"
                    return True
            except Exception:
                pass
        for length in ([ep.feature_len] if ep.feature_len >= 17 else [65, 17]):
            try:
                res = ep.handle.send_feature_report(self._pad_packet(payload, length))
                if res is not None and res > 0:
                    ep.feature_len = length
                    ep.active_method = "feature"
                    return True
            except Exception:
                pass
        return False

    def _send_lamparray_rgb(self, ep: AuraEndpoint, r: int, g: int, b: int) -> bool:
        range_rid = ep.feature_map.get(0x61) or ep.feature_map.get(0x62) or 0x05
        end_id = max(0, ep.lamp_count - 1)
        pkt = struct.pack("<BBHHBBBB", range_rid, 0x01, 0, end_id, r, g, b, 0xFF)
        if ep.feature_len > len(pkt):
            pkt += bytes(ep.feature_len - len(pkt))
        try:
            res = ep.handle.send_feature_report(pkt)
            return res is not None and res > 0
        except Exception:
            return False

    def _close_all_unlocked(self) -> None:
        self._acpi.close()
        self._openrgb.close()
        for ep in self._endpoints:
            if self._backend_kind == "lamparray":
                try:
                    ctrl_rid = ep.feature_map.get(0x70) or ep.feature_map.get(0x71) or 0x06
                    ep.handle.send_feature_report(bytes([ctrl_rid, 0x01]))
                except Exception:
                    pass
            try:
                ep.handle.close()
            except Exception:
                pass
        self._endpoints.clear()
        self._primary_ep = None
        self._backend_kind = "none"
        self._last_rgb = None

    def _try_connect_aura_hid_unlocked(self, diag: list[str]) -> bool:
        if hid is None or not hasattr(hid, "device"):
            diag.append("Aura HID: hidapi unavailable")
            return False

        # Scan ALL ASUS VID=0x0B05 HID collections dynamically (no hardcoded PID list)
        try:
            raw_devices = hid.enumerate(ASUS_VID, 0)
        except Exception as exc:
            diag.append(f"Aura HID enumerate error: {exc}")
            return False

        candidates: list[tuple[int, dict[str, Any], int, int]] = []
        seen: set[bytes] = set()
        for info in raw_devices:
            raw_path = info.get("path")
            if not raw_path:
                continue
            path_bytes = raw_path if isinstance(raw_path, bytes) else str(raw_path).encode("utf-8")
            if path_bytes in seen:
                continue
            seen.add(path_bytes)
            path_str = path_bytes.decode("utf-8", errors="replace")
            up = int(info.get("usage_page", 0))
            pid = int(info.get("product_id", 0))
            out_len, feat_len, _ = query_hid_caps(path_str)

            if up >= 0xFF00 and (max(out_len, feat_len) >= 17 or max(out_len, feat_len) == 0):
                diag.append(f"Aura HID candidate: 0B05:{pid:04X} page=0x{up:04X} out={out_len}B feat={feat_len}B")
                try:
                    prio = PREFERRED_AURA_USAGE_PAGES.index(up)
                except ValueError:
                    prio = 10
                candidates.append((prio, info, out_len, feat_len))

        candidates.sort(key=lambda item: item[0])

        for _, info, out_len, feat_len in candidates:
            raw_path = info["path"]
            path_bytes = raw_path if isinstance(raw_path, bytes) else str(raw_path).encode("utf-8")
            path_str = path_bytes.decode("utf-8", errors="replace")
            try:
                dev = hid.device()
                dev.open_path(path_bytes)
                dev.set_nonblocking(1)
            except Exception:
                continue

            ep = AuraEndpoint(
                path_bytes=path_bytes,
                path_str=path_str,
                usage_page=int(info.get("usage_page", 0)),
                usage=int(info.get("usage", 0)),
                output_len=out_len,
                feature_len=feat_len,
                handle=dev,
                product_str=str(info.get("product_string") or "").strip(),
            )
            ep_ok = False
            for idx, pkt in enumerate(PKT_INIT_HANDSHAKE):
                if self._send_aura_packet(ep, pkt):
                    ep_ok = True
                if idx < len(PKT_INIT_HANDSHAKE) - 1:
                    time.sleep(0.01)
            if ep_ok:
                ep.verified = True
                self._endpoints.append(ep)
            else:
                try:
                    dev.close()
                except Exception:
                    pass

        if self._endpoints:
            self._primary_ep = self._endpoints[0]
            self._backend_kind = "aura_hid"
            pname = self._primary_ep.product_str or f"ASUS Aura HID (0x{self._primary_ep.usage_page:04X})"
            self._target_device_label = pname
            self._status_bar_label = f"Connected to Aura HID (0x{self._primary_ep.usage_page:04X})"
            return True

        diag.append("Aura HID: No writable vendor 0xFFxx endpoint (>=17B)")
        return False

    def _try_connect_lamparray_unlocked(self, diag: list[str]) -> bool:
        if hid is None or not hasattr(hid, "device"):
            return False
        try:
            all_devs = hid.enumerate(0, 0)
        except Exception:
            return False

        lamps = [d for d in all_devs if int(d.get("usage_page", 0)) == 0x0059]
        if not lamps:
            diag.append("HID LampArray: No Usage Page 0x0059 device found")
            return False

        for info in lamps:
            raw_path = info.get("path")
            if not raw_path:
                continue
            path_bytes = raw_path if isinstance(raw_path, bytes) else str(raw_path).encode("utf-8")
            path_str = path_bytes.decode("utf-8", errors="replace")
            out_len, feat_len, fmap = query_hid_caps(path_str)
            try:
                dev = hid.device()
                dev.open_path(path_bytes)
                dev.set_nonblocking(1)
            except Exception as exc:
                diag.append(f"HID LampArray open failed: {exc}")
                continue

            lamp_count = 1
            attr_rid = fmap.get(0x02) or fmap.get(0x01) or 0x01
            try:
                attr_data = dev.get_feature_report(attr_rid, max(feat_len, 32))
                if attr_data and len(attr_data) >= 3:
                    cnt = int(attr_data[1]) | (int(attr_data[2]) << 8)
                    if 1 <= cnt <= 256:
                        lamp_count = cnt
            except Exception:
                pass

            ctrl_rid = fmap.get(0x71) or fmap.get(0x70) or 0x06
            try:
                dev.send_feature_report(bytes([ctrl_rid, 0x00]))
            except Exception:
                pass

            pname = str(info.get("product_string") or "").strip() or "HID LampArray Keyboard"
            ep = AuraEndpoint(
                path_bytes=path_bytes,
                path_str=path_str,
                usage_page=0x0059,
                usage=int(info.get("usage", 0)),
                output_len=out_len,
                feature_len=max(feat_len, 16),
                handle=dev,
                product_str=pname,
                verified=True,
                active_method="feature",
                feature_map=fmap,
                lamp_count=lamp_count,
            )
            if self._send_lamparray_rgb(ep, *EXIT_RESTORE_RGB):
                self._endpoints.append(ep)
                self._primary_ep = ep
                self._backend_kind = "lamparray"
                self._target_device_label = f"{pname} ({lamp_count}-Zone)"
                self._status_bar_label = f"Connected to HID LampArray ({lamp_count} lamps)"
                diag.append(f"HID LampArray: Connected ({pname}, {lamp_count} lamps)")
                return True
            try:
                dev.close()
            except Exception:
                pass

        return False

    def connect(self) -> bool:
        with self._lock:
            self._close_all_unlocked()
            diag: list[str] = []

            # 1. ASUS TUF ACPI WMI (fast 0xB3 RAM mode)
            if self._acpi.open_and_probe():
                self._backend_kind = "acpi"
                self._target_device_label = self._acpi.target_device_name
                self._status_bar_label = f"Connected to {self._acpi.status_bar_name}"
                diag.append(f"ATKACPI: Active ({self._acpi.target_device_name})")
                self._diag_lines = diag
                return True
            diag.append(f"ATKACPI: {self._acpi.last_error}")

            # 2. ASUS USB Aura HID
            if self._try_connect_aura_hid_unlocked(diag):
                self._diag_lines = diag
                return True

            # 3. Universal HID LampArray
            if self._try_connect_lamparray_unlocked(diag):
                self._diag_lines = diag
                return True

            # 4. OpenRGB SDK Server fallback (127.0.0.1:6742)
            if self._openrgb.connect():
                self._backend_kind = "openrgb"
                self._target_device_label = self._openrgb.summary_name
                self._status_bar_label = "Connected to OpenRGB (Port 6742)"
                diag.append(f"OpenRGB: Connected ({self._openrgb.summary_name})")
                self._diag_lines = diag
                return True
            diag.append("OpenRGB: No local SDK server on port 6742")

            self._diag_lines = diag
            self._target_device_label = "No RGB Controller Found"
            self._status_bar_label = "RGB Hardware Disconnected"
            return False

    def write_color_sync(self, r: int, g: int, b: int, force: bool = False) -> bool:
        r = max(0, min(255, int(r)))
        g = max(0, min(255, int(g)))
        b = max(0, min(255, int(b)))
        rgb = (r, g, b)

        with self._lock:
            if self._backend_kind == "none":
                return False

            now = time.perf_counter()
            max_hz = MAX_ACPI_WRITE_HZ if self._backend_kind == "acpi" else MAX_HID_WRITE_HZ

            if not force:
                if self._last_rgb == rgb:
                    return False
                if (now - self._last_write_ts) < (1.0 / max_hz):
                    return False
                if self._backend_kind == "acpi" and self._last_rgb is not None:
                    if max(
                        abs(r - self._last_rgb[0]),
                        abs(g - self._last_rgb[1]),
                        abs(b - self._last_rgb[2]),
                    ) < 2:
                        return False

            t0 = time.perf_counter()
            ok = False
            if self._backend_kind == "acpi":
                ok = self._acpi.set_color(r, g, b)
            elif self._backend_kind == "aura_hid":
                pkt_color = bytes([
                    0x5D, 0xB3, 0x00, 0x00, r, g, b, 0xEB,
                    0x00, 0x00, r, g, b, 0x00, 0x00, 0x00, 0x00,
                ])
                for ep in self._endpoints:
                    ok_c = self._send_aura_packet(ep, pkt_color)
                    ok_1 = self._send_aura_packet(ep, PKT_COMMIT_1)
                    ok_2 = self._send_aura_packet(ep, PKT_COMMIT_2)
                    if ok_c and (ok_1 or ok_2):
                        ok = True
                        if ep.usage_page == 0xFF31:
                            break
            elif self._backend_kind == "lamparray" and self._primary_ep is not None:
                ok = self._send_lamparray_rgb(self._primary_ep, r, g, b)
            elif self._backend_kind == "openrgb":
                ok = self._openrgb.set_color(r, g, b)

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if ok:
                self._last_rgb = rgb
                self._last_write_ts = time.perf_counter()
                self._last_write_ms = elapsed_ms
                self._frames_written += 1
                return True
            return False

    def reinit(self) -> bool:
        return self.connect()

    def close(self, restore_rgb: Optional[tuple[int, int, int]] = EXIT_RESTORE_RGB) -> None:
        if restore_rgb is not None and self.is_connected:
            try:
                self.write_color_sync(*restore_rgb, force=True)
                time.sleep(0.02)
            except Exception:
                pass
        with self._lock:
            self._close_all_unlocked()
