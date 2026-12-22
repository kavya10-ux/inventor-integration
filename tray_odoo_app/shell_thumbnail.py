"""Fast, in-process Windows shell thumbnail (no PowerShell).

Asks Explorer's thumbnail provider (the Inventor shell extension for
.ipt/.iam) for a preview through IShellItemImageFactory, via plain
ctypes. Typically 20-200 ms and served from the OS thumbnail cache after
the first time - versus several seconds for the old PowerShell route,
which started a new PowerShell process *and* compiled C# on every call.

Safe to call from any thread: COM is initialised per call (STA) when the
thread hasn't done it yet. Returns PNG bytes or None; never raises.
"""
from __future__ import annotations

import struct
import sys
import uuid
import zlib
from typing import Optional

_SIIGBF_RESIZETOFIT = 0x00
_SIIGBF_BIGGERSIZEOK = 0x01
_SIIGBF_THUMBNAILONLY = 0x08   # never fall back to the generic file-type icon
_IID_ISHELLITEMIMAGEFACTORY = "bcc18b79-ba16-442f-80c4-8a59c30c463b"


def _png_bytes(width: int, height: int, bgra: bytes) -> bytes:
    """Minimal PNG encoder for top-down 32-bit BGRA pixels."""
    stride = width * 4
    # BGRA -> RGBA; if the bitmap carries no alpha at all, make it opaque.
    px = bytearray(bgra)
    px[0::4], px[2::4] = px[2::4], px[0::4]
    if not any(px[3::4]):
        px[3::4] = b"\xff" * (width * height)
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter: none
        raw += px[y * stride:(y + 1) * stride]

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
            + chunk(b"IEND", b""))


def get_thumbnail_png(path: str, size: int = 256) -> Optional[bytes]:
    if sys.platform != "win32" or not path:
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                    ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    class SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    class BITMAP(ctypes.Structure):
        _fields_ = [("bmType", ctypes.c_long), ("bmWidth", ctypes.c_long), ("bmHeight", ctypes.c_long),
                    ("bmWidthBytes", ctypes.c_long), ("bmPlanes", ctypes.c_ushort),
                    ("bmBitsPixel", ctypes.c_ushort), ("bmBits", ctypes.c_void_p)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", ctypes.c_ushort), ("biBitCount", ctypes.c_ushort),
                    ("biCompression", ctypes.c_uint32), ("biSizeImage", ctypes.c_uint32),
                    ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                    ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]

    def make_guid(text: str) -> GUID:
        u = uuid.UUID(text)
        g = GUID()
        g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
        for i, b in enumerate(u.bytes[8:]):
            g.Data4[i] = b
        return g

    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    gdi32 = ctypes.windll.gdi32
    user32 = ctypes.windll.user32

    # 64-bit safe signatures (handles must not be truncated to int).
    gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]

    hr_init = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    factory = ctypes.c_void_p()
    hbitmap = wintypes.HBITMAP()
    try:
        iid = make_guid(_IID_ISHELLITEMIMAGEFACTORY)
        shell32.SHCreateItemFromParsingName.argtypes = [
            wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        hr = shell32.SHCreateItemFromParsingName(path, None, ctypes.byref(iid), ctypes.byref(factory))
        if hr != 0 or not factory:
            return None

        vtbl = ctypes.cast(factory, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_image = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, SIZE, ctypes.c_int,
                                       ctypes.POINTER(wintypes.HBITMAP))(vtbl[3])
        hr = get_image(factory, SIZE(size, size), _SIIGBF_RESIZETOFIT | _SIIGBF_THUMBNAILONLY,
                       ctypes.byref(hbitmap))
        if hr != 0 or not hbitmap:
            return None

        bm = BITMAP()
        gdi32.GetObjectW(hbitmap, ctypes.sizeof(bm), ctypes.byref(bm))
        w, h = int(bm.bmWidth), int(abs(bm.bmHeight))
        if w <= 0 or h <= 0:
            return None
        bih = BITMAPINFOHEADER()
        bih.biSize = ctypes.sizeof(bih)
        bih.biWidth, bih.biHeight = w, -h        # negative = top-down rows
        bih.biPlanes, bih.biBitCount, bih.biCompression = 1, 32, 0
        buf = ctypes.create_string_buffer(w * h * 4)
        hdc = user32.GetDC(None)
        try:
            lines = gdi32.GetDIBits(hdc, hbitmap, 0, h, buf, ctypes.byref(bih), 0)
        finally:
            user32.ReleaseDC(None, hdc)
        if lines != h:
            return None
        return _png_bytes(w, h, buf.raw)
    except Exception:
        return None
    finally:
        try:
            if hbitmap:
                gdi32.DeleteObject(hbitmap)
            if factory:
                vtbl = ctypes.cast(factory, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(factory)  # Release
        except Exception:
            pass
        if hr_init in (0, 1):  # S_OK / S_FALSE -> we own this init
            ole32.CoUninitialize()
