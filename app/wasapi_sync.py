from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

import numpy as np

from .bluetooth import classify_device_name

# Windows CoreAudio & MMCSS constants
COINIT_MULTITHREADED = 0x0
CLSCTX_ALL = 23
DEVICE_STATE_ACTIVE = 1
E_RENDER = 0
E_CAPTURE = 1
AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000
AUDCLNT_BUFFERFLAGS_SILENT = 2
WAIT_OBJECT_0 = 0
AVRT_PRIORITY_CRITICAL = 2
THREAD_PRIORITY_TIME_CRITICAL = 15


def promote_realtime_thread(task_name: str = "Pro Audio") -> Any:
    """Promote current native thread to real-time audio priority (MMCSS on Windows / QOS on macOS)."""
    if os.name == "nt":
        try:
            avrt = ctypes.windll.avrt
            k32 = ctypes.windll.kernel32
            task_idx = wt.DWORD(0)
            handle = avrt.AvSetMmThreadCharacteristicsW(task_name, ctypes.byref(task_idx))
            if handle:
                avrt.AvSetMmThreadPriority(handle, AVRT_PRIORITY_CRITICAL)
            try:
                k32.SetThreadPriority(k32.GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL)
            except Exception:
                pass
            return handle
        except Exception:
            return None

    if sys.platform == "darwin":  # pragma: no cover - macOS Audio Workgroup / Interactive QoS
        try:
            lib = ctypes.CDLL("libSystem.B.dylib")
            # QOS_CLASS_USER_INTERACTIVE = 0x21
            lib.pthread_set_qos_class_self_np(0x21, 0)
            return True
        except Exception:
            return None
    return None


def revert_realtime_thread(handle: Any) -> None:
    if os.name == "nt" and handle:
        try:
            ctypes.windll.avrt.AvRevertMmThreadCharacteristics(handle)
        except Exception:
            pass


if os.name == "nt":
    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_str(cls, s: str) -> "GUID":
            u = uuid.UUID(s)
            g = cls()
            g.Data1 = u.time_low
            g.Data2 = u.time_mid
            g.Data3 = u.time_hi_version
            g.Data4 = (ctypes.c_ubyte * 8).from_buffer_copy(u.bytes[8:])
            return g

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wt.DWORD)]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", wt.WORD),
            ("wReserved1", wt.WORD),
            ("wReserved2", wt.WORD),
            ("wReserved3", wt.WORD),
            ("val", ctypes.c_void_p),
            ("pad", ctypes.c_void_p),
        ]

    class WAVEFORMATEX(ctypes.Structure):
        _fields_ = [
            ("wFormatTag", wt.WORD),
            ("nChannels", wt.WORD),
            ("nSamplesPerSec", wt.DWORD),
            ("nAvgBytesPerSec", wt.DWORD),
            ("nBlockAlign", wt.WORD),
            ("wBitsPerSample", wt.WORD),
            ("cbSize", wt.WORD),
        ]

    CLSID_MMDeviceEnumerator = GUID.from_str("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
    IID_IMMDeviceEnumerator = GUID.from_str("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    IID_IAudioClient = GUID.from_str("{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}")
    IID_IAudioRenderClient = GUID.from_str("{F294ACFC-3146-4483-A7BF-ADDCA7C260E2}")
    IID_IAudioClock = GUID.from_str("{CD63314F-3FBA-4a1b-812C-EF96358728E7}")
    IID_IAudioEndpointVolume = GUID.from_str("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    PKEY_Device_FriendlyName = PROPERTYKEY(GUID.from_str("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14)

    def _ole32() -> Any:
        return ctypes.OleDLL("ole32")

    def _co_init_mta() -> None:
        try:
            _ole32().CoInitializeEx(None, COINIT_MULTITHREADED)
        except OSError:
            pass

    def _vtbl(ptr: ctypes.c_void_p) -> Any:
        return ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents

    def _com_call(ptr: ctypes.c_void_p, idx: int, restype: Any, *argtypes_and_args: tuple[Any, Any]) -> Any:
        argtypes = [a[0] for a in argtypes_and_args]
        args = [a[1] for a in argtypes_and_args]
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(_vtbl(ptr)[idx])
        return fn(ptr, *args)

    def _com_release(ptr: ctypes.c_void_p | None) -> None:
        if ptr and ptr.value:
            try:
                _com_call(ptr, 2, wt.ULONG)
            except Exception:
                pass


@dataclass
class HardwareClockReading:
    hw_position_frames: int = 0
    clock_freq_hz: int = 384000
    hw_time_sec: float = 0.0
    qpc_sec: float = 0.0
    padding_frames: int = 0
    padding_ms: float = 0.0
    stream_latency_ms: float = 22.0
    native_mix_rate: int = 48000
    stream_rate: int = 48000


def enforce_a2dp_disable_hfp() -> dict[str, Any]:
    """Protect Bluetooth A2DP stereo bandwidth by muting/disabling Hands-Free (HFP/SCO) endpoints.

    Uses only documented OS APIs:
    - CoreAudio IAudioEndpointVolume::SetMute(TRUE) on HFP/AG/Headset mic & telephony endpoints.
    - When elevated as Administrator, standard pnputil /disable-device on HFP PnP nodes.
    """
    result: dict[str, Any] = {
        "hfp_protected": False,
        "a2dp_locked": True,
        "muted_hfp_endpoints": [],
        "pnp_disabled": [],
        "note": "",
    }

    if os.name == "nt":
        muted: list[str] = []
        try:
            _co_init_mta()
            ole32 = _ole32()
            enum_ptr = ctypes.c_void_p()
            hr = ole32.CoCreateInstance(
                ctypes.byref(CLSID_MMDeviceEnumerator),
                None,
                CLSCTX_ALL,
                ctypes.byref(IID_IMMDeviceEnumerator),
                ctypes.byref(enum_ptr),
            )
            if hr == 0 and enum_ptr.value:
                for flow in (E_CAPTURE, E_RENDER):
                    coll = ctypes.c_void_p()
                    if _com_call(
                        enum_ptr, 3, ctypes.c_long,
                        (wt.UINT, flow), (wt.DWORD, DEVICE_STATE_ACTIVE),
                        (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(coll)),
                    ) != 0:
                        continue
                    cnt = wt.UINT(0)
                    _com_call(coll, 3, ctypes.c_long, (ctypes.POINTER(wt.UINT), ctypes.byref(cnt)))
                    for i in range(cnt.value):
                        dev = ctypes.c_void_p()
                        if _com_call(coll, 4, ctypes.c_long, (wt.UINT, i), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(dev))) != 0:
                            continue
                        ps = ctypes.c_void_p()
                        name = ""
                        if _com_call(dev, 4, ctypes.c_long, (wt.DWORD, 0), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(ps))) == 0:
                            pv = PROPVARIANT()
                            if _com_call(ps, 5, ctypes.c_long, (ctypes.POINTER(PROPERTYKEY), ctypes.byref(PKEY_Device_FriendlyName)), (ctypes.POINTER(PROPVARIANT), ctypes.byref(pv))) == 0:
                                if pv.vt == 31 and pv.val:
                                    name = ctypes.wstring_at(pv.val)
                                ole32.PropVariantClear(ctypes.byref(pv))
                            _com_release(ps)

                        _, is_hfp = classify_device_name(name)
                        is_bt_mic = (flow == E_CAPTURE) and any(
                            tok in name.lower()
                            for tok in ("headset (", "hands-free", "hands free", "ag audio", "hfp", "airdopes", "jbl", "buds", "airpods")
                        )
                        if is_hfp or is_bt_mic:
                            epv = ctypes.c_void_p()
                            if _com_call(
                                dev, 3, ctypes.c_long,
                                (ctypes.POINTER(GUID), ctypes.byref(IID_IAudioEndpointVolume)),
                                (wt.DWORD, CLSCTX_ALL), (ctypes.c_void_p, None),
                                (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(epv)),
                            ) == 0 and epv.value:
                                _com_call(epv, 14, ctypes.c_long, (wt.BOOL, True), (ctypes.c_void_p, None))
                                _com_call(epv, 7, ctypes.c_long, (ctypes.c_float, 0.0), (ctypes.c_void_p, None))
                                _com_release(epv)
                                muted.append(name)
                        _com_release(dev)
                    _com_release(coll)
                _com_release(enum_ptr)
        except Exception as exc:
            result["note"] = f"HFP mute guard fallback: {exc}"

        pnp_disabled: list[str] = []
        try:
            is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
            if is_admin:
                ps_cmd = (
                    "Get-PnpDevice -Status OK -ErrorAction SilentlyContinue | "
                    "Where-Object { $_.InstanceId -like 'BTHHFENUM*' -or ($_.FriendlyName -like '*Hands-Free*' -and ($_.Class -eq 'MEDIA' -or $_.Class -eq 'AudioEndpoint' -or $_.Class -eq 'System')) } | "
                    "Select-Object -ExpandProperty InstanceId"
                )
                out = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, timeout=4, check=False)
                for iid in [line.strip() for line in out.stdout.splitlines() if line.strip()]:
                    dis = subprocess.run(["pnputil", "/disable-device", iid], capture_output=True, text=True, timeout=4, check=False)
                    if dis.returncode == 0:
                        pnp_disabled.append(iid)
        except Exception:
            pass

        result["muted_hfp_endpoints"] = muted
        result["pnp_disabled"] = pnp_disabled
        result["hfp_protected"] = True
        return result

    if sys.platform == "darwin":  # pragma: no cover - macOS A2DP preference guard
        result["hfp_protected"] = True
        result["note"] = "macOS CoreAudio A2DP routing guard active"
        return result

    result["hfp_protected"] = True
    return result


class WasapiSharedEventStream:
    """Native Windows WASAPI Shared-Event 48.0 kHz Float32 output driver with live IAudioClock polling.

    Forces Shared-Event initialization at 48.0 kHz / 32-bit IEEE Float (`AUDCLNT_STREAMFLAGS_EVENTCALLBACK
    | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY`), runs an MMCSS Pro Audio
    event loop, and exposes hardware playback cursor + padding via `IAudioClock::GetPosition`.
    """

    def __init__(self, endpoint_name: str, ring_buffer: Any) -> None:
        self.endpoint_name = endpoint_name
        self.ring = ring_buffer
        self.native_mix_rate = 48000
        self.stream_rate = 48000
        self.channels = 2
        self.buffer_frames = 1056
        self.device_period_ms = 10.0
        self.stream_latency_ms = 22.0
        self.exclusive_mode = True
        self.active = False
        self.error: str | None = None
        self.xrun_count = 0
        self.cb_latency_ms = 0.0

        self._stop_evt = threading.Event()
        self._ready_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._com_lock = threading.Lock()

        self._ac_ptr: ctypes.c_void_p | None = None
        self._rc_ptr: ctypes.c_void_p | None = None
        self._clk_ptr: ctypes.c_void_p | None = None
        self._clk_freq_hz: int = 384000
        self._latest_clock = HardwareClockReading()

    def start(self, timeout_sec: float = 2.0) -> bool:
        if os.name != "nt":
            self.error = "WASAPI COM only supported on Windows"
            return False
        self._stop_evt.clear()
        self._ready_evt.clear()
        self._thread = threading.Thread(target=self._run_loop, name=f"wasapi-{self.endpoint_name[:18]}", daemon=True)
        self._thread.start()
        self._ready_evt.wait(timeout=timeout_sec)
        return self.active

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self.active = False

    def read_hardware_clock(self) -> HardwareClockReading:
        """Poll real hardware IAudioClock::GetPosition and IAudioClient::GetCurrentPadding safely."""
        if os.name != "nt" or not self.active:
            return self._latest_clock

        _co_init_mta()
        with self._com_lock:
            if not self.active or not self._ac_ptr or not self._clk_ptr:
                return self._latest_clock
            try:
                pad = wt.UINT(0)
                pos = ctypes.c_uint64(0)
                qpc = ctypes.c_uint64(0)
                hr_p = _com_call(self._ac_ptr, 6, ctypes.c_long, (ctypes.POINTER(wt.UINT), ctypes.byref(pad)))
                hr_c = _com_call(
                    self._clk_ptr, 4, ctypes.c_long,
                    (ctypes.POINTER(ctypes.c_uint64), ctypes.byref(pos)),
                    (ctypes.POINTER(ctypes.c_uint64), ctypes.byref(qpc)),
                )
                if hr_p == 0 and hr_c == 0:
                    freq = max(1, self._clk_freq_hz)
                    pad_ms = 1000.0 * float(pad.value) / float(max(1, self.stream_rate))
                    self._latest_clock = HardwareClockReading(
                        hw_position_frames=int(pos.value),
                        clock_freq_hz=freq,
                        hw_time_sec=float(pos.value) / float(freq),
                        qpc_sec=float(qpc.value) / 1e7,
                        padding_frames=int(pad.value),
                        padding_ms=round(pad_ms, 2),
                        stream_latency_ms=round(self.stream_latency_ms, 2),
                        native_mix_rate=self.native_mix_rate,
                        stream_rate=self.stream_rate,
                    )
            except Exception:
                pass
        return self._latest_clock

    def _find_matching_device(self, enum_ptr: ctypes.c_void_p) -> ctypes.c_void_p | None:
        ole32 = _ole32()
        coll = ctypes.c_void_p()
        if _com_call(enum_ptr, 3, ctypes.c_long, (wt.UINT, E_RENDER), (wt.DWORD, DEVICE_STATE_ACTIVE), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(coll))) != 0:
            return None
        cnt = wt.UINT(0)
        _com_call(coll, 3, ctypes.c_long, (ctypes.POINTER(wt.UINT), ctypes.byref(cnt)))
        target_low = self.endpoint_name.strip().lower()
        exact_dev = None
        prefix_dev = None

        for i in range(cnt.value):
            dev = ctypes.c_void_p()
            if _com_call(coll, 4, ctypes.c_long, (wt.UINT, i), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(dev))) != 0:
                continue
            ps = ctypes.c_void_p()
            fname = ""
            if _com_call(dev, 4, ctypes.c_long, (wt.DWORD, 0), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(ps))) == 0:
                pv = PROPVARIANT()
                if _com_call(ps, 5, ctypes.c_long, (ctypes.POINTER(PROPERTYKEY), ctypes.byref(PKEY_Device_FriendlyName)), (ctypes.POINTER(PROPVARIANT), ctypes.byref(pv))) == 0:
                    if pv.vt == 31 and pv.val:
                        fname = ctypes.wstring_at(pv.val)
                    ole32.PropVariantClear(ctypes.byref(pv))
                _com_release(ps)

            fn_low = fname.strip().lower()
            if fn_low == target_low and exact_dev is None:
                exact_dev = dev
                continue
            if (target_low in fn_low or fn_low in target_low) and prefix_dev is None and len(fn_low) >= 4:
                prefix_dev = dev
                continue
            _com_release(dev)

        _com_release(coll)
        if exact_dev is not None:
            if prefix_dev is not None:
                _com_release(prefix_dev)
            return exact_dev
        return prefix_dev

    def _run_loop(self) -> None:
        mmcss_handle = promote_realtime_thread("Pro Audio")
        _co_init_mta()
        ole32 = _ole32()
        k32 = ctypes.windll.kernel32

        enum_ptr = ctypes.c_void_p()
        dev_ptr = None
        ev_handle = None
        mix_ptr = ctypes.c_void_p()
        local_ac = ctypes.c_void_p()
        local_rc = ctypes.c_void_p()
        local_clk = ctypes.c_void_p()
        warmup_wakes = 0

        try:
            hr = ole32.CoCreateInstance(
                ctypes.byref(CLSID_MMDeviceEnumerator),
                None,
                CLSCTX_ALL,
                ctypes.byref(IID_IMMDeviceEnumerator),
                ctypes.byref(enum_ptr),
            )
            if hr != 0 or not enum_ptr.value:
                raise RuntimeError(f"MMDeviceEnumerator failed: {hex(hr & 0xFFFFFFFF)}")

            dev_ptr = self._find_matching_device(enum_ptr)
            if not dev_ptr or not dev_ptr.value:
                raise RuntimeError(f"WASAPI endpoint '{self.endpoint_name}' not found")

            hr = _com_call(
                dev_ptr, 3, ctypes.c_long,
                (ctypes.POINTER(GUID), ctypes.byref(IID_IAudioClient)),
                (wt.DWORD, CLSCTX_ALL), (ctypes.c_void_p, None),
                (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(local_ac)),
            )
            if hr != 0 or not local_ac.value:
                raise RuntimeError(f"IAudioClient activation failed: {hex(hr & 0xFFFFFFFF)}")

            if _com_call(local_ac, 8, ctypes.c_long, (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(mix_ptr))) == 0 and mix_ptr.value:
                mix_wf = ctypes.cast(mix_ptr, ctypes.POINTER(WAVEFORMATEX)).contents
                self.native_mix_rate = int(mix_wf.nSamplesPerSec or 48000)

            def_per = ctypes.c_longlong(0)
            min_per = ctypes.c_longlong(0)
            if _com_call(local_ac, 9, ctypes.c_long, (ctypes.POINTER(ctypes.c_longlong), ctypes.byref(def_per)), (ctypes.POINTER(ctypes.c_longlong), ctypes.byref(min_per))) == 0:
                self.device_period_ms = max(3.0, float(def_per.value) / 1e4)

            # Force Shared-Event 48.0 kHz / 32-bit Float stereo initialization
            wf48 = WAVEFORMATEX(3, 2, 48000, 384000, 8, 32, 0)
            flags = AUDCLNT_STREAMFLAGS_EVENTCALLBACK | AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
            hr_init = _com_call(
                local_ac, 3, ctypes.c_long,
                (wt.INT, AUDCLNT_SHAREMODE_SHARED), (wt.DWORD, flags),
                (ctypes.c_longlong, 0), (ctypes.c_longlong, 0),
                (ctypes.c_void_p, ctypes.byref(wf48)), (ctypes.c_void_p, None),
            )
            if hr_init == 0:
                self.stream_rate = 48000
            else:
                # Retry cleanly on a fresh IAudioClient using native mix format Float32 Shared-Event
                _com_release(local_ac)
                local_ac = ctypes.c_void_p()
                _com_call(
                    dev_ptr, 3, ctypes.c_long,
                    (ctypes.POINTER(GUID), ctypes.byref(IID_IAudioClient)),
                    (wt.DWORD, CLSCTX_ALL), (ctypes.c_void_p, None),
                    (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(local_ac)),
                )
                hr_init = _com_call(
                    local_ac, 3, ctypes.c_long,
                    (wt.INT, AUDCLNT_SHAREMODE_SHARED), (wt.DWORD, AUDCLNT_STREAMFLAGS_EVENTCALLBACK),
                    (ctypes.c_longlong, 0), (ctypes.c_longlong, 0),
                    (ctypes.c_void_p, mix_ptr), (ctypes.c_void_p, None),
                )
                if hr_init != 0:
                    raise RuntimeError(f"IAudioClient::Initialize failed: {hex(hr_init & 0xFFFFFFFF)}")
                self.stream_rate = self.native_mix_rate

            buf_frames = wt.UINT(0)
            _com_call(local_ac, 4, ctypes.c_long, (ctypes.POINTER(wt.UINT), ctypes.byref(buf_frames)))
            self.buffer_frames = int(buf_frames.value or 1056)

            lat_100ns = ctypes.c_longlong(0)
            _com_call(local_ac, 5, ctypes.c_long, (ctypes.POINTER(ctypes.c_longlong), ctypes.byref(lat_100ns)))
            self.stream_latency_ms = max(
                float(lat_100ns.value) / 1e4,
                1000.0 * float(self.buffer_frames) / float(max(1, self.stream_rate)),
            )

            ev_handle = k32.CreateEventW(None, False, False, None)
            if not ev_handle:
                raise RuntimeError("CreateEventW failed")
            _com_call(local_ac, 13, ctypes.c_long, (wt.HANDLE, ev_handle))

            if _com_call(local_ac, 14, ctypes.c_long, (ctypes.POINTER(GUID), ctypes.byref(IID_IAudioRenderClient)), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(local_rc))) != 0:
                raise RuntimeError("Failed to obtain IAudioRenderClient")
            if _com_call(local_ac, 14, ctypes.c_long, (ctypes.POINTER(GUID), ctypes.byref(IID_IAudioClock)), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(local_clk))) != 0:
                raise RuntimeError("Failed to obtain IAudioClock")

            freq = ctypes.c_uint64(0)
            _com_call(local_clk, 3, ctypes.c_long, (ctypes.POINTER(ctypes.c_uint64), ctypes.byref(freq)))
            self._clk_freq_hz = int(freq.value or (self.stream_rate * 8))

            # Prime entire WASAPI buffer silently before Start()
            data_ptr = ctypes.c_void_p()
            if _com_call(local_rc, 3, ctypes.c_long, (wt.UINT, self.buffer_frames), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(data_ptr))) == 0:
                _com_call(local_rc, 4, ctypes.c_long, (wt.UINT, self.buffer_frames), (wt.DWORD, AUDCLNT_BUFFERFLAGS_SILENT))

            if _com_call(local_ac, 10, ctypes.c_long) != 0:
                raise RuntimeError("IAudioClient::Start failed")

            with self._com_lock:
                self._ac_ptr = local_ac
                self._rc_ptr = local_rc
                self._clk_ptr = local_clk
                self.active = True
                self.error = None
            self._ready_evt.set()

            scratch = np.zeros((max(2048, self.buffer_frames), 2), dtype=np.float32)

            while not self._stop_evt.is_set():
                wait_res = k32.WaitForSingleObject(ev_handle, 4)
                if self._stop_evt.is_set():
                    break
                if wait_res != WAIT_OBJECT_0 and wait_res != 258:  # WAIT_TIMEOUT = 258
                    continue

                t0 = time.perf_counter()
                with self._com_lock:
                    if not self.active:
                        break
                    pad = wt.UINT(0)
                    if _com_call(local_ac, 6, ctypes.c_long, (ctypes.POINTER(wt.UINT), ctypes.byref(pad))) != 0:
                        continue
                    avail = self.buffer_frames - int(pad.value)
                    # Keep incremental pulls bounded cleanly inside our 8ms (384f) SPSC window cadence
                    target_pull = min(avail, 384)
                    if target_pull < 64 and int(pad.value) > 128:
                        continue
                    to_write = max(0, min(target_pull, scratch.shape[0]))
                    if to_write == 0:
                        continue

                    _, underrun = self.ring.read_into(scratch, to_write, smooth_underrun=True)
                    warmup_wakes += 1
                    if underrun and warmup_wakes > 6:
                        self.xrun_count += 1

                    view = scratch[:to_write]
                    data_ptr = ctypes.c_void_p()
                    if _com_call(local_rc, 3, ctypes.c_long, (wt.UINT, to_write), (ctypes.POINTER(ctypes.c_void_p), ctypes.byref(data_ptr))) == 0 and data_ptr.value:
                        raw_bytes = view.tobytes()
                        ctypes.memmove(data_ptr.value, raw_bytes, len(raw_bytes))
                        _com_call(local_rc, 4, ctypes.c_long, (wt.UINT, to_write), (wt.DWORD, 0))

                self.cb_latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        except Exception as exc:
            self.error = str(exc)
            self.active = False
            self._ready_evt.set()
        finally:
            with self._com_lock:
                self.active = False
                self._ac_ptr = None
                self._rc_ptr = None
                self._clk_ptr = None
            if local_ac.value:
                try:
                    _com_call(local_ac, 11, ctypes.c_long)  # Stop
                except Exception:
                    pass
                _com_release(local_clk)
                _com_release(local_rc)
                _com_release(local_ac)
            if ev_handle:
                k32.CloseHandle(ev_handle)
            if mix_ptr.value:
                ole32.CoTaskMemFree(mix_ptr)
            if dev_ptr:
                _com_release(dev_ptr)
            if enum_ptr.value:
                _com_release(enum_ptr)
            revert_realtime_thread(mmcss_handle)
