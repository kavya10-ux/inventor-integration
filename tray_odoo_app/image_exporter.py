"""Thumbnail / product-image export.

Ported from bom_collect_verify_push_v3.py so the tray app can attach
product images to Odoo product.template / product.product records.

Three fallback strategies are tried in order:
  1. Sidecar preview  - a .png/.jpg/.bmp file next to the .ipt/.iam
  2. Windows shell    - ask Explorer for its cached thumbnail via a tiny
                         PowerShell script using IShellItemImageFactory
  3. Inventor export  - open the doc invisibly in Inventor and save a
                         picture of it with a camera

All functions in this module are safe to call repeatedly. Only
`export_inventor_thumbnail` requires the Inventor COM application,
and it must be called on the thread that owns COM (the main thread in
this app).
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from typing import Optional, Tuple


# When the tray app is built with PyInstaller --windowed there is no
# console. If we spawn PowerShell with default flags, Windows briefly
# creates a console window for the child process and it flashes on
# screen (once per thumbnail). These flags suppress that window.
def _silent_subprocess_kwargs() -> dict:
    kwargs: dict = {}
    if sys.platform == "win32":
        # CREATE_NO_WINDOW prevents the OS from allocating a console.
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        # STARTF_USESHOWWINDOW + SW_HIDE hides any window the child
        # tries to show. Belt-and-suspenders alongside CREATE_NO_WINDOW.
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = startupinfo
    return kwargs

# Size of the picture Inventor renders when it has to export one itself.
INVENTOR_EXPORT_SIZE = 512


def read_binary_file(path: str) -> Optional[bytes]:
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


def find_existing_preview(path: str) -> Optional[str]:
    """Look for a sidecar thumbnail next to the given CAD file."""
    if not path:
        return None
    folder = os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    stem_lower = stem.lower()
    exts = (".png", ".jpg", ".jpeg", ".bmp")

    direct_candidates = []
    for ext in exts:
        direct_candidates.extend(
            [
                os.path.join(folder, stem + ext),
                os.path.join(folder, stem + "_thumbnail" + ext),
                os.path.join(folder, stem + "-thumbnail" + ext),
                os.path.join(folder, stem + "_thumb" + ext),
                os.path.join(folder, stem + "-thumb" + ext),
                os.path.join(folder, "thumbnail_" + stem + ext),
                os.path.join(folder, "thumb_" + stem + ext),
            ]
        )

    for candidate in direct_candidates:
        if os.path.isfile(candidate):
            return candidate

    for subfolder in ("thumbnails", "thumbnail", "preview", "previews", "images"):
        subdir = os.path.join(folder, subfolder)
        if not os.path.isdir(subdir):
            continue
        try:
            for name in os.listdir(subdir):
                name_lower = name.lower()
                if not name_lower.endswith(exts):
                    continue
                if stem_lower in name_lower:
                    return os.path.join(subdir, name)
        except OSError:
            continue

    try:
        for name in os.listdir(folder):
            name_lower = name.lower()
            if not name_lower.endswith(exts):
                continue
            if stem_lower in name_lower and ("thumb" in name_lower or "preview" in name_lower):
                return os.path.join(folder, name)
    except OSError:
        return None

    return None


# PowerShell script that calls IShellItemImageFactory to get the Windows
# Explorer thumbnail cache and save it as PNG.
_SHELL_THUMB_PS1 = r"""
param(
    [string]$TargetPath,
    [string]$OutputPath,
    [int]$Size = 512
)

Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @"
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;

[ComImport]
[Guid("bcc18b79-ba16-442f-80c4-8a59c30c463b")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IShellItemImageFactory
{
    void GetImage(SIZE size, SIIGBF flags, out IntPtr phbm);
}

[StructLayout(LayoutKind.Sequential)]
public struct SIZE
{
    public int cx;
    public int cy;
    public SIZE(int x, int y)
    {
        cx = x;
        cy = y;
    }
}

[Flags]
public enum SIIGBF
{
    RESIZETOFIT = 0x00,
    BIGGERSIZEOK = 0x01,
    MEMORYONLY = 0x02,
    ICONONLY = 0x04,
    THUMBNAILONLY = 0x08,
    INCACHEONLY = 0x10
}

public static class NativeMethods
{
    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    public static extern void SHCreateItemFromParsingName(
        string pszPath,
        IntPtr pbc,
        [MarshalAs(UnmanagedType.LPStruct)] Guid riid,
        [MarshalAs(UnmanagedType.Interface)] out IShellItemImageFactory ppv
    );

    [DllImport("gdi32.dll")]
    public static extern bool DeleteObject(IntPtr hObject);
}

public static class ShellThumbnailExporter
{
    public static bool Save(string path, string outputPath, int size)
    {
        IShellItemImageFactory factory = null;
        IntPtr hBitmap = IntPtr.Zero;
        try
        {
            Guid iid = typeof(IShellItemImageFactory).GUID;
            NativeMethods.SHCreateItemFromParsingName(path, IntPtr.Zero, iid, out factory);
            factory.GetImage(new SIZE(size, size), SIIGBF.THUMBNAILONLY | SIIGBF.BIGGERSIZEOK, out hBitmap);
            using (Bitmap bitmap = Image.FromHbitmap(hBitmap))
            {
                bitmap.Save(outputPath, ImageFormat.Png);
            }
            return System.IO.File.Exists(outputPath);
        }
        catch
        {
            return false;
        }
        finally
        {
            if (hBitmap != IntPtr.Zero)
            {
                NativeMethods.DeleteObject(hBitmap);
            }
            if (factory != null)
            {
                Marshal.ReleaseComObject(factory);
            }
        }
    }
}
"@

[ShellThumbnailExporter]::Save($TargetPath, $OutputPath, $Size) | Out-Null
"""


def export_windows_shell_thumbnail(path: str, size: int = 512) -> Optional[bytes]:
    if not path or not os.path.isfile(path):
        return None

    # Fast path: ask the shell in-process (ctypes, milliseconds). The
    # PowerShell route below is kept only as a fallback - it starts a new
    # PowerShell and compiles C# on every call, i.e. several seconds.
    try:
        from .shell_thumbnail import get_thumbnail_png

        fast = get_thumbnail_png(path, size)
        if fast:
            return fast
    except Exception:
        pass

    output_path = os.path.join(
        tempfile.gettempdir(),
        f"explorer_thumb_{os.path.splitext(os.path.basename(path))[0]}.png",
    )
    script_path = os.path.join(tempfile.gettempdir(), "cad_tray_shell_thumbnail.ps1")

    try:
        if not os.path.isfile(script_path):
            with open(script_path, "w", encoding="utf-8") as handle:
                handle.write(_SHELL_THUMB_PS1)

        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                script_path,
                path,
                output_path,
                str(size),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            **_silent_subprocess_kwargs(),
        )
        if completed.returncode == 0 and os.path.isfile(output_path):
            return read_binary_file(output_path)
    except Exception:
        return None
    finally:
        if os.path.isfile(output_path):
            try:
                os.remove(output_path)
            except OSError:
                pass

    return None


_MAIN_THREAD_INVOKER = None


def set_main_thread_invoker(invoker) -> None:
    """Register a callable ``invoker(fn) -> fn()`` that runs ``fn`` on the
    UI thread. Used when the push runs on a worker thread: Inventor COM
    calls must happen on the thread that owns the Inventor objects."""
    global _MAIN_THREAD_INVOKER
    _MAIN_THREAD_INVOKER = invoker


def export_inventor_thumbnail(cad_app, path: str) -> Optional[bytes]:
    if cad_app is None:
        return None
    invoker = _MAIN_THREAD_INVOKER
    if invoker is not None:
        import threading

        if threading.current_thread() is not threading.main_thread():
            try:
                return invoker(lambda: _export_inventor_thumbnail(cad_app, path))
            except Exception:
                return None
    return _export_inventor_thumbnail(cad_app, path)


def _find_open_document(cad_app, path: str):
    """The Inventor Document for ``path`` if it is already open, else None."""
    target = os.path.normcase(os.path.abspath(path))
    try:
        docs = cad_app.Documents
        for i in range(1, int(docs.Count) + 1):
            doc = docs.Item(i)
            name = str(doc.FullFileName or "")
            if name and os.path.normcase(os.path.abspath(name)) == target:
                return doc
    except Exception:
        pass
    return None


def _export_inventor_thumbnail(cad_app, path: str) -> Optional[bytes]:
    """Open the given CAD file in Inventor invisibly and save a PNG of it
    (isometric, fitted) with a camera.

    Must be called on the main thread (COM affinity). Caller is responsible
    for ensuring ``cad_app`` is not None. A document that was already open
    is used as is and left open; one opened here is closed again without
    saving.
    """
    if cad_app is None or not path or not os.path.isfile(path):
        return None

    temp_path = os.path.join(
        tempfile.gettempdir(),
        f"inv_tray_thumb_{os.path.splitext(os.path.basename(path))[0]}.png",
    )
    doc = _find_open_document(cad_app, path)
    opened_here = False

    try:
        if doc is None:
            try:
                doc = cad_app.Documents.Open(path, False)   # False = invisible
                opened_here = doc is not None
            except Exception:
                doc = None
        if doc is None:
            return None

        try:
            transient = cad_app.TransientObjects
            camera = transient.CreateCamera()
            camera.SceneObject = doc.ComponentDefinition
            try:
                import win32com.client

                iso = int(win32com.client.constants.kIsoTopRightViewOrientation)
            except Exception:
                iso = 10759     # kIsoTopRightViewOrientation
            camera.ViewOrientationType = iso
            camera.Fit()
            camera.ApplyWithoutTransition()
            white = transient.CreateColor(255, 255, 255)
            camera.SaveAsBitmap(temp_path, INVENTOR_EXPORT_SIZE, INVENTOR_EXPORT_SIZE, white, white)
        except Exception:
            return None

        if os.path.isfile(temp_path):
            return read_binary_file(temp_path)
        return None
    finally:
        if opened_here:
            try:
                doc.Close(True)     # True = skip saving
            except Exception:
                pass
        if os.path.isfile(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def load_thumbnail_bytes(cad_app, path: str) -> Tuple[Optional[bytes], str]:
    """Try every fallback and return (bytes, source_description).

    Order:
      1. sidecar preview file (fastest)
      2. Windows Explorer shell thumbnail (fast, uses OS cache)
      3. Inventor camera export (slow – opens the doc)
    """
    preview = find_existing_preview(path)
    if preview:
        data = read_binary_file(preview)
        if data:
            return data, "sidecar preview"

    from . import preview_cache

    cached = preview_cache.get(path)
    if cached:
        return cached, "preview cache"

    shell_thumb = export_windows_shell_thumbnail(path)
    if shell_thumb:
        preview_cache.put(path, shell_thumb)
        return shell_thumb, "windows shell thumbnail"

    inv_thumb = export_inventor_thumbnail(cad_app, path)
    if inv_thumb:
        preview_cache.put(path, inv_thumb)
        return inv_thumb, "inventor export"

    return None, "not found"
