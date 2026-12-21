"""Read-only Windows Core Audio diagnostics via ctypes (no audio is captured, nothing is changed).

- default_output_volume(): master volume + mute of the default playback endpoint.
- render_endpoints(): every active playback endpoint with its friendly name, whether it is the Windows
  default, master volume, mute and the current peak meter value. The meter shows whether sound is
  actually playing on a device, which tells us whether Vinxa is listening to the right output.

On some drivers (verified on the dev machine's Realtek endpoint) WASAPI loopback is captured after the
volume slider, so a very low volume makes captured computer audio too quiet to transcribe.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import POINTER, byref, c_float, c_int, c_uint, c_void_p, wintypes

CLSCTX_ALL = 23
E_RENDER = 0
DEVICE_STATE_ACTIVE = 1


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s: str) -> "GUID":
        g = cls()
        ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p("{" + s + "}"), byref(g))
        return g


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", wintypes.USHORT), ("r1", wintypes.USHORT), ("r2", wintypes.USHORT), ("r3", wintypes.USHORT),
                ("ptr", c_void_p), ("pad", c_void_p)]


CLSID_ENUM = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_ENUM = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_VOLUME = "5CDF2C82-841E-4546-9722-0CF74078229A"
IID_METER = "C02216F6-8C67-4B5B-9D00-D008E73E0064"
PKEY_FRIENDLY_NAME = ("A45C254E-DF1C-4EFD-8020-67D146A850E0", 14)


def _method(ptr: c_void_p, index: int, *argtypes):
    vtable = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, *argtypes)(vtable[index])


def _release(ptr: c_void_p) -> None:
    if ptr:
        vtable = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(vtable[2])(ptr)


def _activate(dev: c_void_p, iid: str) -> c_void_p:
    out = c_void_p()
    g = GUID.parse(iid)
    _method(dev, 3, POINTER(GUID), wintypes.DWORD, c_void_p, POINTER(c_void_p))(dev, byref(g), CLSCTX_ALL, None, byref(out))
    return out


def _device_id(dev: c_void_p) -> str:
    p = ctypes.c_wchar_p()
    _method(dev, 5, POINTER(ctypes.c_wchar_p))(dev, byref(p))
    try:
        return p.value or ""
    finally:
        ctypes.windll.ole32.CoTaskMemFree(p)


def _friendly_name(dev: c_void_p) -> str:
    store = c_void_p()
    _method(dev, 4, wintypes.DWORD, POINTER(c_void_p))(dev, 0, byref(store))  # OpenPropertyStore(STGM_READ)
    try:
        key = PROPERTYKEY(GUID.parse(PKEY_FRIENDLY_NAME[0]), PKEY_FRIENDLY_NAME[1])
        pv = PROPVARIANT()
        _method(store, 5, POINTER(PROPERTYKEY), POINTER(PROPVARIANT))(store, byref(key), byref(pv))
        name = ctypes.wstring_at(pv.ptr) if pv.vt == 31 and pv.ptr else ""  # VT_LPWSTR
        ctypes.windll.ole32.PropVariantClear(byref(pv))
        return name
    finally:
        _release(store)


def _volume(dev: c_void_p) -> tuple[int, bool]:
    vol = _activate(dev, IID_VOLUME)
    try:
        level, muted = c_float(), wintypes.BOOL()
        _method(vol, 9, POINTER(c_float))(vol, byref(level))      # GetMasterVolumeLevelScalar
        _method(vol, 15, POINTER(wintypes.BOOL))(vol, byref(muted))  # GetMute
        return int(round(level.value * 100)), bool(muted.value)
    finally:
        _release(vol)


def _peak(dev: c_void_p) -> float:
    meter = _activate(dev, IID_METER)
    try:
        p = c_float()
        _method(meter, 3, POINTER(c_float))(meter, byref(p))  # GetPeakValue
        return float(p.value)
    finally:
        _release(meter)


class _Com:
    def __enter__(self):
        try:
            ctypes.oledll.ole32.CoInitializeEx(None, 0x2)
        except OSError:
            pass
        self.enum = c_void_p()
        clsid, iid = GUID.parse(CLSID_ENUM), GUID.parse(IID_ENUM)
        ctypes.oledll.ole32.CoCreateInstance(byref(clsid), None, CLSCTX_ALL, byref(iid), byref(self.enum))
        return self

    def default(self) -> c_void_p:
        dev = c_void_p()
        _method(self.enum, 4, c_int, c_int, POINTER(c_void_p))(self.enum, E_RENDER, 1, byref(dev))
        return dev

    def __exit__(self, *exc):
        _release(self.enum)
        ctypes.windll.ole32.CoUninitialize()
        return False


def default_output_volume() -> dict | None:
    """{'volume_percent': int, 'muted': bool, 'name': str} for the default render endpoint, or None."""
    if sys.platform != "win32":
        return None
    try:
        with _Com() as com:
            dev = com.default()
            try:
                vol, muted = _volume(dev)
                return {"volume_percent": vol, "muted": muted, "name": _friendly_name(dev)}
            finally:
                _release(dev)
    except OSError:
        return None


def render_endpoints() -> list[dict]:
    """Active playback endpoints: name, is_default, volume_percent, muted, peak (0..1, current meter)."""
    if sys.platform != "win32":
        return []
    out: list[dict] = []
    try:
        with _Com() as com:
            default = com.default()
            default_id = _device_id(default)
            _release(default)
            coll = c_void_p()
            _method(com.enum, 3, c_int, wintypes.DWORD, POINTER(c_void_p))(com.enum, E_RENDER, DEVICE_STATE_ACTIVE, byref(coll))
            try:
                count = c_uint()
                _method(coll, 3, POINTER(c_uint))(coll, byref(count))
                for i in range(count.value):
                    dev = c_void_p()
                    _method(coll, 4, c_uint, POINTER(c_void_p))(coll, i, byref(dev))
                    try:
                        vol, muted = _volume(dev)
                        out.append({"name": _friendly_name(dev), "is_default": _device_id(dev) == default_id,
                                    "volume_percent": vol, "muted": muted, "peak": round(_peak(dev), 4)})
                    finally:
                        _release(dev)
            finally:
                _release(coll)
    except OSError:
        return out
    return out


if __name__ == "__main__":
    import json
    import time
    for _ in range(int(sys.argv[1]) if len(sys.argv) > 1 else 1):
        print(json.dumps(render_endpoints()))
        time.sleep(0.25)
