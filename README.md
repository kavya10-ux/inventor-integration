# Inventor Connector (v1.0)

A Windows tray application by **Aktiv Software** that pushes Inventor assemblies and
parts to **Odoo**: it creates or updates the products, builds the bills of materials
(BoMs) and attaches preview images and CAD files - after you have reviewed everything.

---

## Contents

1. [Features](#features)
2. [How a sync works](#how-a-sync-works)
3. [Requirements](#requirements)
4. [Run from source](#run-from-source)
5. [Build the exe and installer](#build-the-exe-and-installer)
6. [Files written on the user's PC](#files-written-on-the-users-pc)
7. [Settings you can change in code](#settings-you-can-change-in-code)
8. [Project layout](#project-layout)
9. [Troubleshooting](#troubleshooting)

---

## Features

### Odoo connection
- Side-by-side **login window**: Aktiv branding and a 3D model on the left, connection
  form on the right (Odoo URL, database, username, API key / password).
- **Test connection** and **Save & connect**; databases can be detected from the URL
  (not on Odoo 20+ / Odoo Online, which removed database listing - type the name there,
  e.g. `edu-inventor`).
- Tip banner recommending an **Odoo API key** instead of the account password.
- **Self-signed / company certificates**: an inline error with a *Trust this server* option.
- Credentials are stored only on this computer and are never written to the push history.
- A background **Odoo pre-fetch** (login, fields, existing products) runs *in parallel*
  with the Inventor read, so the review opens without waiting for Odoo.

### Reading from Inventor
- **Process active document** - reads the assembly *or single part* open in Inventor.
- **Open file…** - pick any `.iam` / `.ipt`; the file is opened in Inventor and read.
- **Inventor is started automatically** when *Open file…* is used and Inventor isn't
  running: it launches the installed Inventor (found from its Windows registration),
  waits until it is ready (`Application.Ready`, up to 5 minutes, Cancel works) and then
  opens the file.
- **Single parts** are supported: a part is pushed as one product (no BoM).
- **Tree**: the assembly is walked occurrence by occurrence (one line per instance,
  identical children summed by the push). Suppressed occurrences and occurrences
  excluded from the BOM (BOM structure *Reference* or *Excluded*) are skipped. Each
  sub-assembly gets its own BoM. Virtual components (no file) are skipped (logged).
- **Model State** = what a configuration is in SolidWorks: same file in another model state is
  another product.
- **iProperties**: all non-empty standard properties (Summary, Document Summary,
  Design Tracking) and all custom (User Defined) properties are read and can be mapped.
  Part Number, Description, Revision Number, Material, Cost, Vendor, User Status,
  Project and Engr Approved Date fill the standard columns; empty Part Number /
  Description fall back to the file name. Repeated parts are read once.
- Plain-language errors (file locked, not found, drawing/presentation instead of
  part/assembly, ...).

### Reading splash
- Frameless, branded splash with logo, version, live status line, progress bar and
  component counter (*Component 43/78: …*), plus **Minimize** and **Cancel**.
- **Live model picture**: the splash shows the model being read instead of a stock image:
  1. a sharp, high-resolution render of the current Inventor view (up to 1200 px,
     `View.SaveAsBitmap`; work features, sketches and the selection are hidden while
     capturing), or
  2. the preview Inventor saved inside the file, if the view can't be used.
  The background is removed automatically (plain and gradient backgrounds), edges are
  cleaned (no white halo) and the picture is scaled for the screen's DPI. Views that
  contain floor shadows fall back to the file preview.
  Results are cached per file version, so the next sync of the same file is instant.
- Falls back to a random **gallery model** (13 renders: automotive, engine, aerospace,
  turbine, drivetrain - never the same one twice in a row).
- The 3D model "breaks out" of the card, like a CAD application's start-up screen.

### Review window (wizard)
- Step sidebar: **Parts → Field mapping → Summary**, with a connection status bar.
- **Parts page**
  - BoM tree with quantities, type chips (Assembly / Part) and **Odoo status** chips:
    *New, Update, Synced, Failed, Sending…*.
  - **Issue cards** (*Part No missing*, *Vendor not set*, *Material not set*, ...) - click
    one to filter the tree to those parts.
  - Search and filters (type, Odoo status), **Refresh** re-reads status from Odoo.
  - Detail panel with a **preview thumbnail** and all properties, **labels in English**
    (Spanish/other property names are translated for display only - values are never changed).
  - Choose which parts get their CAD files attached.
- **Field mapping page**: map CAD custom properties to Odoo product fields, with type
  inference, suggestions, filter chips and English labels (original name in the tooltip).
  Saving keeps mappings for properties not present in the current file.
- **Summary page**: totals (to create, to update, BoMs, attachments) and the list of changes.

### Pushing to Odoo
- The push runs on a **background thread** - the windows stay smooth while it works.
- **Progress window** in a download-manager style: phase checklist, live percentage in
  the title/taskbar, *Show details* list with the state of every product and BoM.
- **Minimize into the review window**: the progress window shrinks (animated) into a
  strip at the bottom of the review window; click it to open the progress again.
- **Cancel** at any time; products already sent keep their state.
- **Live status**: rows change to *Sending… → Synced ✓ / Failed* during the push; after
  the push - and after a cancel - status is re-read from Odoo.
- **Result window** with counts, errors and **Open BoM in Odoo** / **Open product in Odoo**.
- Preview images are pushed to Odoo (shell thumbnail → saved preview → Inventor export).

### Previews / thumbnails
- In-process Windows shell thumbnails (no PowerShell) - typically 20-200 ms.
- Loaded in the background with priorities (the selected part first) and prefetched for all rows.
- On-disk **preview cache** keyed by path + modified time + size, shared by the UI and the push.

### Tray icon
- **Left-click**: flyout panel - connection status, the document open in Inventor (with
  preview), *Process active document*, *Open file…*, *Field mapping*, last pushes
  (click one to process that file again), and a footer with Connection / Logs / About / Exit.
  While a push runs it becomes a live progress card (*Show push window* / *Cancel push*).
- **Double-click**: process the active document straight away.
- **Right-click**: menu with the same actions plus *Recent assemblies*, *Last push* and
  *Start with Windows*.
- **Push history** of recent syncs (no credentials stored).
- **Start with Windows** (per-user autostart).

### Look and feel
- Aktiv brand theme (indigo `#22317D`) on every screen, official Aktiv logo (SVG).
- Correct **taskbar / Alt-Tab icon** (Aktiv mark) via a dedicated AppUserModelID and
  native window icons.
- **Flicker-free hand-over** from the splash to the review window: the review window is
  sized for the screen, built and painted while hidden (Windows DWM cloaking), and the
  splash closes only once it is on screen. No stray windows during start-up.

---

## How a sync works

1. Tray → **Process active document** (or **Open file…**).
2. If needed, log in to Odoo (credentials are remembered).
3. The splash reads the Inventor document while Odoo data is fetched in parallel.
4. Review the parts, fix issues, adjust the field mapping, check the summary.
5. **Push to Odoo** - minimize it if you like and keep working.
6. Open the result (BoM or product) in Odoo.

---

## Requirements

- Windows 10/11 (64-bit)
- Autodesk Inventor (tested target: Inventor Professional 2024; the API is used through COM)
- Python 3.12 with **PySide6** and **pywin32** (for running from source)
- An Odoo database with Manufacturing (BoMs) and a user / API key with product rights

---

## Run from source

```powershell
cd D:\inventor-integration
python -m tray_odoo_app.main
```

### UI preview without Inventor / Odoo

```powershell
python dev/demo_ui.py --show          # interactive demo with fake data
python dev/demo_ui.py <out_dir>       # renders screenshots (offscreen)
```

---

## Build the exe and installer

```powershell
cd exe_build
python build_tray_exe.py              # PyInstaller one-file exe (bundles logo, icons, models)
```

Then compile `installer/Inventor_Odoo_Tray.iss` with **Inno Setup**; the setup is written
to `installer/Output/`.

---

## Files written on the user's PC

| File / folder | Purpose |
| --- | --- |
| `odoo_tray_config.json` (next to the app) | Odoo URL, database, user and password / API key - **keep private, never commit** |
| `field_mapping.json` | CAD property → Odoo field mapping |
| `push_history.json` | Recent pushes shown in the tray (no credentials) |
| `cad_tray.log` (+ dated copies) | Log file - the first place to look when something goes wrong |
| `%LOCALAPPDATA%\AktivInventorConnector\previews` | Cached preview thumbnails |
| `%LOCALAPPDATA%\AktivInventorConnector\splash` | Cached splash pictures (live model) |
| `HKCU\...\Run\AktivInventorConnector` | Only when *Start with Windows* is on |

---

## Settings you can change in code

| Where | Setting | Effect |
| --- | --- | --- |
| `tray_odoo_app/splash_preview.py` | `LIVE_PREVIEW_ENABLED = False` | Splash always shows gallery models |
| `tray_odoo_app/splash_preview.py` | `CAPTURE_FROM_INVENTOR = False` | Never render the Inventor view; use the file preview only |
| `tray_odoo_app/cad_reader.py` | `InventorConnector.STARTUP_TIMEOUT_S` | How long to wait for Inventor to start (default 300 s) |
| `tray_odoo_app/splash.py` | `APP_VERSION` | Version shown on the splash |
| `assets/models/models.json` | entries | Gallery models (drop a transparent PNG in `assets/models/` and add a line) |

---

## Project layout

```
assets/                     logo, icons, login hero, gallery models (+ POV-Ray sources)
dev/demo_ui.py              UI demo / screenshots with fake data
exe_build/                  PyInstaller build script and version info
installer/                  Inno Setup script (output in installer/Output/)
tools/                      helper scripts
tray_odoo_app/
  main.py                   entry point (AppUserModelID, palette, native icons)
  tray_app.py               tray controller: read → review flow, splash hand-over
  tray_panel.py             tray flyout, right-click menu, About dialog
  cad_reader.py             Inventor connection / start-up, assembly + part reader
  splash.py                 reading splash window
  splash_preview.py         live model picture (view capture, background removal, cache)
  gallery.py                3D model gallery (login + splash)
  login_dialog.py           Odoo connection window
  review_dialog.py          review wizard shell + push flow
  parts_page.py             parts tree, issues, detail panel
  mapping_page.py           field mapping
  summary_page.py           pre-push summary
  review_model.py           Qt-free view model (rows, issues, Odoo status, suggestions)
  progress_dialog.py        push progress window (minimize into the review window)
  push_worker.py            background push thread + UI-thread COM bridge
  result_dialog.py          push result
  odoo_client.py            XML-RPC wrapper
  odoo_sync_service.py      products / BoMs / attachments in Odoo
  thumbnails.py             background preview loading
  shell_thumbnail.py        fast Windows shell thumbnails
  preview_cache.py          on-disk preview cache
  image_exporter.py         preview images for the push
  property_labels.py        English display labels for CAD properties
  history_service.py        push history
  autostart.py              Start with Windows
  win_icons.py              native taskbar icons
  theme.py, ui_widgets.py   Aktiv theme and shared widgets
  config_service.py, field_mapping_service.py, selection_service.py, models.py, logger.py
```

---

## Troubleshooting

- **Check the log first**: `cad_tray.log` next to the app (tray → *Logs*).
- *"Inventor is not running"* with **Process active document** - open the document in
  Inventor, or use **Open file…** (Inventor is started for you).
- **Splash shows a gallery model instead of my model** - the log says why
  (no saved preview, unusable background, or floor shadows). For the sharpest picture,
  turn off ground shadows (*View → Appearance → Shadows*) in Inventor.
- **Login fails with a certificate error** - use *Trust this server* in the login window.
- **Reads are slow** - the log ends each read with a timing breakdown
  (property collection / structural reads / other).

---

© Aktiv Software
