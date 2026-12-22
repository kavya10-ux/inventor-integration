# Tray Odoo App

This folder contains a modular version of the Inventor to Odoo tray app.

## Design

- `models.py`: shared data classes
- `config_service.py`: config storage and URL normalization
- `cad_reader.py`: Inventor connection and BOM reading
- `selection_service.py`: selected-node filtering and BOM line building
- `odoo_client.py`: low-level XML-RPC wrapper
- `odoo_sync_service.py`: Odoo business logic
- `theme.py`: aktiv design tokens (indigo #2B1875), app stylesheet, runtime-drawn indicator images
- `ui_widgets.py`: logo, chips, banners, step sidebar, status bar, painted icons
- `login_dialog.py`: Connect-to-Odoo dialog
- `progress_dialog.py`: progress dialog with phase checklist
- `review_dialog.py`: wizard shell (sidebar, pages, footer) + push flow
- `parts_page.py`: step 4 - issues strip, BOM tree, detail panel
- `mapping_page.py`: step 3 - CAD property -> Odoo field mapping
- `summary_page.py`: step 5 - pre-push summary
- `result_dialog.py`: push result
- `thumbnails.py`: background preview-image loading
- `gallery.py`: rotating 3D model gallery (`assets/models/` + `models.json`) shared by login and splash
- `tray_panel.py`: tray flyout (left-click), right-click menu, About dialog
- `history_service.py`: local push history (`push_history.json` next to the config)
- `autostart.py`: "Start with Windows" (HKCU Run key)
- `splash.py`: branded splash window shown while reading the assembly (uses `assets/login_hero.png`, or `splash_model.png` if present)
- `review_model.py`: Qt-free view model (merged rows, issues, Odoo status, suggestions)
- `tray_app.py`: tray controller and app composition
- `main.py`: entry point

## Run

```powershell
python -m tray_odoo_app.main
```

## UI preview without Inventor / Odoo

```powershell
python dev/demo_ui.py --show
```

## Logo

`tray_odoo_app/aktiv_logo.svg` is the official logo (`assets/Aktiv-Logo.svg`) with its
background removed and cropped; brand colour #22317D comes from the same file. It is
bundled by `exe_build/build_tray_exe.py`. If the SVG is missing, a drawn stand-in is used.

## Push window (background push)

The push runs in its own progress window (like a download manager): it has its own
taskbar button titled with the live percentage, **Minimize** hides only that window,
and the review window stays open and updates live (rows turn *Sending… → Synced ✓ /
Failed*). *Show details* lists every product/BoM with its state. After the push -
also after Cancel - product status is re-read from Odoo; **Refresh** on the parts page
does the same any time. Tray-icon click while pushing brings the progress window back.

## Tray

* **Left-click**: flyout panel - connection status, the assembly open in Inventor (with
  preview), *Process active assembly*, *Open file…*, *Field mapping*, last 3 pushes
  (click one to process that file again), footer: Connection / Logs / About / Exit.
  While a push runs it turns into a live progress card (Show push window / Cancel push).
* **Double-click**: process the active assembly straight away.
* **Right-click**: menu with the same actions + Recent assemblies, Last push, Start with Windows.

## 3D model gallery

13 original renders (automotive, engine, aerospace, turbine, drivetrain) in `assets/models/`,
listed with captions in `models.json`. Each time login opens or a sync starts (splash),
one random model is shown - never the same as the previous one. Add a model: drop a transparent PNG in `assets/models/` and add a line to
`models.json`. Sources: `assets/models/source/*.pov` (POV-Ray 3.7,
`povray +I<name>.pov +W1000 +H900 +A0.2 +UA`).

## Thumbnails

Previews come from a sidecar image next to the CAD file or the Windows shell
thumbnail (Inventor shell extension), loaded in the background (`thumbnails.py`).

## Notes

- This folder is separate from the existing scripts and does not modify them.
- The current design supports both active Inventor assembly reading and mapped file reading.
- Push behavior is based on selected tree items only.
