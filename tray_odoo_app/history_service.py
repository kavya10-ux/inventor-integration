"""Small local history of pushes (feeds "Recent" / "Last push" in the tray).

Stored as JSON next to the Odoo config (odoo_tray_config.json), newest
first, capped at MAX_ENTRIES. Never stores credentials.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import List, Optional

MAX_ENTRIES = 20


class PushHistory:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> List[dict]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def add(self, entry: dict) -> None:
        entries = self.load()
        entry = dict(entry)
        entry.setdefault("time", datetime.now().isoformat(timespec="seconds"))
        entries.insert(0, entry)
        try:
            self.path.write_text(json.dumps(entries[:MAX_ENTRIES], indent=2, ensure_ascii=False),
                                 encoding="utf-8")
        except Exception:
            pass  # history is a convenience, never block the push flow

    def last(self) -> Optional[dict]:
        entries = self.load()
        return entries[0] if entries else None

    def recent_assemblies(self, limit: int = 6) -> List[dict]:
        """Unique assemblies (by file path), newest first."""
        seen, out = set(), []
        for e in self.load():
            key = (e.get("path") or "").lower()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(e)
            if len(out) >= limit:
                break
        return out


def entry_from_result(assembly, result, error_text: str = "", db: str = "") -> dict:
    if result is None or (not result.success and not result.cancelled):
        kind = "failed"
    elif result.cancelled:
        kind = "cancelled"
    elif result.errors or result.skipped_products:
        kind = "partial"
    else:
        kind = "ok"
    return {
        "part_number": assembly.part_number,
        "filename": assembly.filename,
        "path": assembly.full_path,
        "db": db,
        "kind": kind,
        "created": getattr(result, "created_products", 0) if result else 0,
        "updated": getattr(result, "updated_products", 0) if result else 0,
        "skipped": getattr(result, "skipped_products", 0) if result else 0,
        "boms": getattr(result, "total_boms_created", 0) if result else 0,
        "bom_id": getattr(result, "bom_id", None) if result else None,
        "error": (error_text or "; ".join((result.errors if result else [])[:2]))[:300],
    }


def describe(entry: dict) -> tuple:
    """(chip text, chip kind, summary) for UI rows."""
    kind = entry.get("kind")
    if kind == "ok":
        chip = ("Synced", "ok")
    elif kind == "partial":
        n = entry.get("skipped") or 0
        chip = (f"{n} skipped" if n else "With warnings", "warn")
    elif kind == "cancelled":
        chip = ("Cancelled", "update")
    else:
        chip = ("Failed", "error")
    summary = f"{entry.get('created', 0)} created, {entry.get('updated', 0)} updated"
    return chip[0], chip[1], summary


def when(entry: dict) -> str:
    try:
        t = datetime.fromisoformat(entry.get("time", ""))
    except ValueError:
        return ""
    now = datetime.now()
    if t.date() == now.date():
        return f"Today {t:%H:%M}"
    if (now.date() - t.date()).days == 1:
        return f"Yesterday {t:%H:%M}"
    return f"{t:%d %b %H:%M}"
