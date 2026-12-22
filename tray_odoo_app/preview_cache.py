"""On-disk cache of CAD preview images (PNG bytes).

Keyed by file path + modified time + size, so an edited file gets a
fresh preview automatically. Shared by the UI (thumbnails.py) and the
push (image_exporter.load_thumbnail_bytes), so a preview found once is
instant everywhere afterwards - also after restarting the app.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Optional

_MAX_FILES = 800


def _cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    folder = Path(base) / "AktivInventorConnector" / "previews"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _key(path: str) -> Optional[str]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    raw = f"{os.path.normcase(os.path.abspath(path))}|{int(st.st_mtime)}|{st.st_size}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def get(path: str) -> Optional[bytes]:
    key = _key(path)
    if key is None:
        return None
    try:
        return (_cache_dir() / f"{key}.png").read_bytes()
    except OSError:
        return None


def put(path: str, data: bytes) -> None:
    key = _key(path)
    if key is None or not data:
        return
    try:
        folder = _cache_dir()
        tmp = folder / f"{key}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, folder / f"{key}.png")
        files = sorted(folder.glob("*.png"), key=lambda p: p.stat().st_mtime)
        for old in files[:-_MAX_FILES]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
