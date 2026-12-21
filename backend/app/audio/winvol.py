"""Read the Windows default playback endpoint's master volume and mute state (Core Audio via ctypes).

Read-only diagnostic: Vinxa never changes the user's volume. On some drivers (verified on the dev
machine's Realtek endpoint, 2026-12-04) WASAPI loopback is captured after the volume slider, so a very
low volume makes captured computer audio too quiet to transcribe.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import POINTER, byref, c_float, c_int, c_void_p, wintypes

CLSCTX_ALL = 23


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s: str) -> "GUID":
        g = cls()
        ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p("{" + s + "}"), byref(g))
        return g


def _method(ptr: c_void_p, index: int, *argtypes):
    vtable = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, *argtypes)(vtable[index])


def _release(ptr: c_void_p) -> None:
    if ptr:
        vtable = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(vtable[2])(ptr)


def default_output_volume() -> dict | None:
    """{'volume_percent': int, 'muted': bool} for the default render endpoint, or None if unavailable."""
    if sys.platform != "win32":
        return None
    ole32 = ctypes.oledll.ole32
    try:
        ole32.CoInitializeEx(None, 0x2)  # apartment-threaded; S_FALSE if already initialized
    except OSError:
        pass
    enum = c_void_p()
    dev = c_void_p()
    vol = c_void_p()
    try:
        clsid = GUID.parse("BCDE0395-E52F-467C-8E3D-C4579291692E")
        iid_enum = GUID.parse("A95664D2-9614-4F35-A746-DE8DB63617E6")
        iid_vol = GUID.parse("5CDF2C82-841E-4546-9722-0CF74078229A")
        ole32.CoCreateInstance(byref(clsid), None, CLSCTX_ALL, byref(iid_enum), byref(enum))
        _method(enum, 4, c_int, c_int, POINTER(c_void_p))(enum, 0, 1, byref(dev))  # GetDefaultAudioEndpoint(eRender, eMultimedia)
        _method(dev, 3, POINTER(GUID), wintypes.DWORD, c_void_p, POINTER(c_void_p))(dev, byref(iid_vol), CLSCTX_ALL, None,
                                                                                     byref(vol))  # Activate
        level = c_float()
        muted = wintypes.BOOL()
        _method(vol, 9, POINTER(c_float))(vol, byref(level))   # GetMasterVolumeLevelScalar
        _method(vol, 15, POINTER(wintypes.BOOL))(vol, byref(muted))  # GetMute
        return {"volume_percent": int(round(level.value * 100)), "muted": bool(muted.value)}
    except OSError:
        return None
    finally:
        for p in (vol, dev, enum):
            _release(p)
        ole32.CoUninitialize()
