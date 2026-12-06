# CraftCAD

CraftCAD — desktop CAD application built with Python and PySide6.

## Project structure

- `app/main.py` — application entry point and main window
- `app/canvas_2d.py` — 2D drawing workspace and geometry tools
- `app/engine_3d.py` — 3D engine integration
- `app/theme.py` — application theme and appearance settings
- `app/updater.py` — update checking and installation
- `app/assets/` — application icon and splash screen
- `latest.json` — update manifest used by the application updater

## Run from source

Use Python 3.11 or newer, then install dependencies:

```bash
python -m pip install -r requirements.txt
python app/main.py
```

The 3D engine dependencies are included because `app/engine_3d.py` imports them.

## Releases and updates

Published update packages are distributed through GitHub Releases. The root `latest.json` file identifies the current release package and its SHA-256 checksum. Do not change the manifest checksum unless the corresponding release asset has also been replaced.
