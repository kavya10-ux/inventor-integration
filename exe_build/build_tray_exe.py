"""
Build script for Inventor_Connector.exe
========================================
Usage:
    cd D:\\inventor-integration\\exe_build
    python build_tray_exe.py

Builds a single-file windowed exe from the tray_odoo_app package.
Output:
  exe_build\\dist\\Inventor_Connector_<timestamp>.exe   (archive copy,
      one per build, never overwritten - e.g. ..._20260803_161900.exe)
  exe_build\\dist\\Inventor_Connector.exe                (stable copy,
      always the most recent build - this is the fixed name the installer
      script, Inventor_Odoo_Tray.iss, packages)

After building the exe, this script also packages it into the branded
Inno Setup installer by invoking ISCC.exe (the Inno Setup command-line
compiler) on ..\\installer\\Inventor_Odoo_Tray.iss. Final output:
  installer\\Output\\Inventor_Connector_Setup_<version>_<timestamp>.exe

Only the latest build is kept: after a SUCCESSFUL build (exe and installer)
the script deletes older exes, installers, PyInstaller build folders and
.spec files. If
the build fails, nothing is deleted. A file that is in use (e.g. the exe is
running) is skipped with a message.

If ISCC.exe isn't found automatically, set the ISCC_PATH environment
variable to its full path before running this script, e.g. from a
command prompt:
    set ISCC_PATH=C:\\Program Files (x86)\\Inno Setup 6\\ISCC.exe
    python build_tray_exe.py
"""

import glob
import shutil
import subprocess
import sys
import os
from datetime import datetime
from shutil import which

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(SCRIPT_DIR)
ENTRY_POINT = os.path.join(PROJECT_DIR, "tray_odoo_app", "main.py")
ICON_PNG = os.path.join(PROJECT_DIR, "tray_odoo_app", "odoo_icon.png")
LOGO_SVG = os.path.join(PROJECT_DIR, "tray_odoo_app", "aktiv_logo.svg")
MODELS_DIR = os.path.join(PROJECT_DIR, "assets", "models")
ICONS_DIR = os.path.join(PROJECT_DIR, "tray_odoo_app", "icons")
HERO_IMAGES = [
    os.path.join(folder, name)
    for folder in (os.path.join(PROJECT_DIR, "tray_odoo_app"), os.path.join(PROJECT_DIR, "assets"))
    for name in ("login_hero.png", "login_hero.webp", "login_hero.jpg", "login_hero.jpeg")
    if os.path.isfile(os.path.join(folder, name))
][:1]
# Company (Aktiv) logo, used as the .exe file's own icon (Explorer/taskbar/
# Properties dialog). Swap this file to re-brand without touching this script.
ICON_ICO = os.path.join(PROJECT_DIR, "assets", "aktiv_icon.ico")
if not os.path.isfile(ICON_ICO):
    ICON_ICO = os.path.join(PROJECT_DIR, "assets", "company_icon.ico")
APP_ICONS = [os.path.join(PROJECT_DIR, "tray_odoo_app", n) for n in ("aktiv_icon.ico", "aktiv_icon.png")]
VERSION_FILE = os.path.join(SCRIPT_DIR, "version_info.txt")

# Stamped into the exe's filename (e.g. Inventor_Connector_20260803_161900.exe)
# so successive builds never overwrite each other and you can tell at a
# glance which build you're running/installing.
BUILD_TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
EXE_NAME = f"Inventor_Connector_{BUILD_TIMESTAMP}"

# --- Inno Setup packaging (step 2, after the PyInstaller build below) ---
ISS_FILE = os.path.join(PROJECT_DIR, "installer", "Inventor_Odoo_Tray.iss")
INSTALLER_OUTPUT_DIR = os.path.join(PROJECT_DIR, "installer", "Output")

# Checked in order if ISCC isn't already on PATH. Covers the two normal
# install locations (64-bit and 32-bit "Program Files") plus a per-user
# install under %LOCALAPPDATA%\Programs, which is where Inno Setup's own
# installer defaults to if you don't run it as admin.
CANDIDATE_ISCC_PATHS = [
    os.environ.get("ISCC_PATH", ""),
    r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    r"C:\Program Files\Inno Setup 6\ISCC.exe",
    r"C:\Program Files (x86)\Inno Setup 5\ISCC.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"),
]


def find_iscc():
    on_path = which("ISCC") or which("ISCC.exe")
    if on_path:
        return on_path
    for candidate in CANDIDATE_ISCC_PATHS:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def run_inno_setup():
    print()
    print("=" * 60)
    print("Packaging the installer with Inno Setup")
    print("=" * 60)

    iscc = find_iscc()
    if not iscc:
        print("[!] Could not find ISCC.exe (the Inno Setup command-line compiler).")
        print("    Install Inno Setup from https://jrsoftware.org/isdl.php, or if")
        print("    it's already installed somewhere non-standard, set an")
        print("    environment variable before running this script:")
        print(r'      set ISCC_PATH=C:\Program Files (x86)\Inno Setup 6\ISCC.exe')
        return False

    print(f"[*] Using Inno Setup compiler: {iscc}")
    print(f"[*] Compiling: {ISS_FILE}")
    result = subprocess.run([iscc, ISS_FILE])
    return result.returncode == 0


def latest_installer():
    pattern = os.path.join(INSTALLER_OUTPUT_DIR, "Inventor_Connector_Setup_*.exe")
    matches = glob.glob(pattern)
    if not matches:
        return None
    return max(matches, key=os.path.getmtime)


def _remove(path):
    """Delete a file or folder; never stops the build if it can't."""
    try:
        if os.path.isdir(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        print(f"    removed {os.path.relpath(path, PROJECT_DIR)}")
        return True
    except OSError as exc:
        print(f"    [!] could not remove {os.path.relpath(path, PROJECT_DIR)} ({exc.strerror}) - close it and delete by hand")
        return False


def clean_old_outputs(keep):
    """Keep only this build's files; delete everything older.

    keep = full paths to keep (this build's exe, its stable copy, the new
    installer).
    """
    keep = {os.path.normcase(os.path.abspath(p)) for p in keep if p}
    prefixes = ("Inventor_Connector",)
    candidates = []
    dist = os.path.join(SCRIPT_DIR, "dist")
    for folder, pattern in (
        (dist, "*.exe"),                              # old exes
        (INSTALLER_OUTPUT_DIR, "*_Setup_*.exe"),       # old installers
        (SCRIPT_DIR, "*.spec"),                        # PyInstaller spec files (re-made on each build)
        (os.path.join(SCRIPT_DIR, "build"), "*"),      # PyInstaller work folders (incl. this build's)
    ):
        for path in glob.glob(os.path.join(folder, pattern)):
            if os.path.basename(path).startswith(prefixes):
                candidates.append(path)
    old = [p for p in candidates if os.path.normcase(os.path.abspath(p)) not in keep]
    print()
    print("=" * 60)
    print("Cleaning up older builds (keeping only this one)")
    print("=" * 60)
    if not old:
        print("    nothing to remove")
        return
    removed = sum(_remove(p) for p in sorted(old))
    print(f"[OK] Removed {removed} of {len(old)} old item(s).")


def check_assets():
    """Stop before a 2-minute build if something the app needs is missing."""
    required = [ENTRY_POINT, ICON_ICO, VERSION_FILE, LOGO_SVG, ISS_FILE]
    missing = [p for p in required if not os.path.isfile(p)]
    if not os.path.isdir(MODELS_DIR):
        missing.append(MODELS_DIR)
    if missing:
        print("[!] Missing files needed for the build:")
        for p in missing:
            print("    " + p)
        sys.exit(1)
    print("[OK] All assets found.")


def main():
    check_assets()
    # Ensure pyinstaller is installed
    try:
        import PyInstaller  # noqa: F401
        print("[OK] PyInstaller is already installed.")
    except ImportError:
        print("[*] Installing PyInstaller...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller"])

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile",
        "--windowed",                   # No console window (GUI app)
        "--name", EXE_NAME,
        "--distpath", os.path.join(SCRIPT_DIR, "dist"),
        "--workpath", os.path.join(SCRIPT_DIR, "build"),
        "--specpath", SCRIPT_DIR,
        "--noconfirm",
        # Add the project root to the search path so tray_odoo_app is importable
        "--paths", PROJECT_DIR,
        # Sets the .exe file's own icon (what Explorer/Windows shows before
        # the app is even running). Needs a .ico, not a .png.
        "--icon", ICON_ICO,
        # Embeds company/product metadata into the exe (Properties > Details
        # tab in Windows). Edit exe_build/version_info.txt to change it.
        "--version-file", VERSION_FILE,
        # Bundles the PNG used at runtime for the tray/window/taskbar icon.
        # "SRC{sep}DEST" - DEST is the folder *inside* the exe's extracted
        # temp dir, matching Path(__file__).parent in tray_app.py so the
        # frozen build finds it the same way the source does.
        "--add-data", f"{ICON_PNG}{os.pathsep}tray_odoo_app",
        # aktiv app/taskbar/tray icon
        *[arg for ic in APP_ICONS if os.path.isfile(ic) for arg in ("--add-data", f"{ic}{os.pathsep}tray_odoo_app")],
        # Official aktiv logo (white, transparent) used by the UI.
        "--add-data", f"{LOGO_SVG}{os.pathsep}tray_odoo_app",
        # 3D model gallery (login panel + splash), see tray_odoo_app/gallery.py.
        *([ "--add-data", f"{MODELS_DIR}{os.pathsep}tray_odoo_app/models"] if os.path.isdir(MODELS_DIR) else []),
        # Optional 3D picture for the login screen (see ui_widgets.BrandArt).
        *[arg for hero in HERO_IMAGES for arg in ("--add-data", f"{hero}{os.pathsep}tray_odoo_app")],
        # pywin32 / COM hidden imports
        "--hidden-import", "win32com",
        "--hidden-import", "win32com.client",
        "--hidden-import", "win32com.server",
        "--hidden-import", "pythoncom",
        "--hidden-import", "pywintypes",
        "--hidden-import", "win32api",
        # PySide6 hidden imports
        "--hidden-import", "PySide6.QtCore",
        "--hidden-import", "PySide6.QtGui",
        "--hidden-import", "PySide6.QtWidgets",
        # tray_odoo_app package modules
        "--hidden-import", "tray_odoo_app",
        "--hidden-import", "tray_odoo_app.tray_app",
        "--hidden-import", "tray_odoo_app.models",
        "--hidden-import", "tray_odoo_app.cad_reader",
        "--hidden-import", "tray_odoo_app.config_service",
        "--hidden-import", "tray_odoo_app.login_dialog",
        "--hidden-import", "tray_odoo_app.odoo_client",
        "--hidden-import", "tray_odoo_app.odoo_sync_service",
        "--hidden-import", "tray_odoo_app.review_dialog",
        "--hidden-import", "tray_odoo_app.selection_service",
        # redesigned UI (aktiv theme)
        "--hidden-import", "PySide6.QtSvg",
        "--hidden-import", "tray_odoo_app.theme",
        "--hidden-import", "tray_odoo_app.ui_widgets",
        "--hidden-import", "tray_odoo_app.review_model",
        "--hidden-import", "tray_odoo_app.parts_page",
        "--hidden-import", "tray_odoo_app.mapping_page",
        "--hidden-import", "tray_odoo_app.summary_page",
        "--hidden-import", "tray_odoo_app.result_dialog",
        "--hidden-import", "tray_odoo_app.thumbnails",
        "--hidden-import", "tray_odoo_app.splash",
        "--hidden-import", "tray_odoo_app.gallery",
        "--hidden-import", "tray_odoo_app.tray_panel",
        "--hidden-import", "tray_odoo_app.history_service",
        "--hidden-import", "tray_odoo_app.autostart",
        "--hidden-import", "tray_odoo_app.shell_thumbnail",
        "--hidden-import", "tray_odoo_app.preview_cache",
        "--hidden-import", "tray_odoo_app.win_icons",
        "--hidden-import", "tray_odoo_app.property_labels",
        "--hidden-import", "tray_odoo_app.push_worker",
        "--hidden-import", "tray_odoo_app.splash_preview",
        "--hidden-import", "tray_odoo_app.progress_dialog",
        "--hidden-import", "tray_odoo_app.image_exporter",
        "--hidden-import", "tray_odoo_app.attachment_service",
        "--hidden-import", "tray_odoo_app.field_mapping_service",
        "--hidden-import", "tray_odoo_app.logger",
        *(["--add-data", f"{ICONS_DIR}{os.pathsep}tray_odoo_app/icons"] if os.path.isdir(ICONS_DIR) else []),
        "--hidden-import", "winreg",
        ENTRY_POINT,
    ]

    print(f"[*] Building exe from: {ENTRY_POINT}")
    print(f"[*] Project root: {PROJECT_DIR}")
    print(f"[*] Output: {os.path.join(SCRIPT_DIR, 'dist')}")
    print()

    result = subprocess.run(cmd, cwd=PROJECT_DIR)
    if result.returncode == 0:
        exe_path = os.path.join(SCRIPT_DIR, "dist", f"{EXE_NAME}.exe")
        if os.path.isfile(exe_path):
            size_mb = os.path.getsize(exe_path) / (1024 * 1024)

            # Also drop a stable-named copy so the Inno Setup installer
            # script (which packages a fixed filename) always has
            # something to find, without needing to know this build's
            # timestamp. The timestamped file above stays untouched as
            # the archive copy for this specific build.
            stable_path = os.path.join(SCRIPT_DIR, "dist", "Inventor_Connector.exe")
            shutil.copy2(exe_path, stable_path)

            print()
            print("=" * 60)
            print(f"  SUCCESS! Exe created:")
            print(f"  {exe_path}")
            print(f"  Also copied to (stable name for the installer):")
            print(f"  {stable_path}")
            print(f"  Size: {size_mb:.1f} MB")
            print("=" * 60)

            if not run_inno_setup():
                print("[!] Inno Setup packaging failed - exe was built but no installer was produced.")
                sys.exit(1)

            installer_path = latest_installer()
            print()
            print("=" * 60)
            print("  SUCCESS! Installer created:")
            print(f"  {installer_path or INSTALLER_OUTPUT_DIR}")
            print("=" * 60)

            # Everything worked: keep only this build.
            clean_old_outputs([exe_path, stable_path, installer_path])
        else:
            print("[!] Build reported success but exe not found.")
            sys.exit(1)
    else:
        print(f"[!] Build failed with exit code {result.returncode}")
        sys.exit(1)


if __name__ == "__main__":
    main()
