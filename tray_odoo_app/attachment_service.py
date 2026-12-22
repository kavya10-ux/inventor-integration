"""Attach Inventor source files to Odoo records via ir.attachment.

Ported from bom_collect_verify_push_v3.py so the tray app can attach
the .ipt / .iam file to every mrp.bom it creates, matching the
behaviour of the working standalone script.
"""
from __future__ import annotations

import base64
import mimetypes
import os
from typing import Optional

from .image_exporter import read_binary_file


def read_attachment_payload(path: str) -> Optional[dict]:
    """Return the values needed to create an ir.attachment record for
    ``path``, or ``None`` if the file is missing / unreadable.
    """
    content = read_binary_file(path)
    if not content:
        return None
    return {
        "name": os.path.basename(path),
        "datas": base64.b64encode(content).decode("ascii"),
        "mimetype": mimetypes.guess_type(path)[0] or "application/octet-stream",
    }


def replace_record_attachment(
    odoo,
    model: str,
    res_id: int,
    source_path: str,
    description: str,
) -> bool:
    """Create (or refresh) an ir.attachment on ``model/res_id`` with the
    contents of ``source_path``.

    Any previous attachment with the same filename on the same record is
    deleted first so the push is idempotent.
    Returns True if an attachment was written, False otherwise.
    """
    payload = read_attachment_payload(source_path)
    if not payload:
        return False

    existing = odoo.search(
        "ir.attachment",
        [
            ("res_model", "=", model),
            ("res_id", "=", res_id),
            ("name", "=", payload["name"]),
        ],
    )
    if existing:
        odoo.unlink("ir.attachment", existing)

    odoo.create(
        "ir.attachment",
        {
            "name": payload["name"],
            "datas": payload["datas"],
            "type": "binary",
            "mimetype": payload["mimetype"],
            "res_model": model,
            "res_id": res_id,
            "description": description,
        },
    )
    return True
