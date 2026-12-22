from __future__ import annotations

import socket
import ssl
import xmlrpc.client
from typing import Dict, List, Optional, Tuple

from .config_service import ConfigService
from .mapping_rules import RELATIONAL, is_blocked
from .models import AppConfig


# Socket timeout for every Odoo call. Without this, a dead/unreachable
# server (bad IP, VPN drop, etc.) hangs the UI thread indefinitely instead
# of surfacing an error.
DEFAULT_TIMEOUT = 20  # seconds


class _TimeoutTransport(xmlrpc.client.Transport):
    """Plain-HTTP transport with a socket timeout."""

    def __init__(self, timeout: int = DEFAULT_TIMEOUT, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timeout = timeout

    def make_connection(self, host):
        connection = super().make_connection(host)
        connection.timeout = self._timeout
        return connection


class _TimeoutSafeTransport(xmlrpc.client.SafeTransport):
    """HTTPS transport with a socket timeout and configurable certificate
    verification.

    By default (``verify_ssl=True``) this validates the server's
    certificate exactly like a browser would - required for a public
    endpoint such as an ngrok tunnel. Set ``verify_ssl=False`` only for a
    server you already trust on a local/private network (e.g. a
    self-signed certificate on a LAN Odoo instance): it disables hostname
    and certificate-chain checking, which defeats the purpose of HTTPS if
    the connection isn't otherwise trusted.
    """

    def __init__(self, timeout: int = DEFAULT_TIMEOUT, verify_ssl: bool = True, *args, **kwargs):
        context = ssl.create_default_context()
        if not verify_ssl:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        super().__init__(context=context, *args, **kwargs)
        self._timeout = timeout

    def make_connection(self, host):
        connection = super().make_connection(host)
        connection.timeout = self._timeout
        return connection


def _build_transport(url: str, verify_ssl: bool):
    if url.startswith("https://"):
        return _TimeoutSafeTransport(verify_ssl=verify_ssl)
    return _TimeoutTransport()


def list_databases(url: str, verify_ssl: bool = True) -> List[str]:
    """Return the databases available on the given Odoo server, so the
    login screen can auto-fill the Database field instead of making the
    user type it.

    Not every server allows this - Odoo.sh and most hosted/SaaS plans
    disable database listing for security, in which case this raises.
    Callers should treat any exception as "auto-detect isn't available
    here" and fall back to manual entry, not as a login failure.
    """
    normalized = url.rstrip("/")
    transport = _build_transport(normalized, verify_ssl)
    proxy = xmlrpc.client.ServerProxy(f"{normalized}/xmlrpc/2/db", transport=transport)
    return list(proxy.list())


class OdooClient:
    def __init__(self, config: AppConfig, config_service: ConfigService):
        self.url = config_service.normalize_url(config.odoo_url)
        self.db = config.db
        self.username = config.username
        self.password = config.password
        self._field_cache: Dict[Tuple[str, str], bool] = {}
        self._field_type_cache: Dict[Tuple[str, str], Optional[str]] = {}

        verify_ssl = getattr(config, "verify_ssl", True)
        transport = _build_transport(self.url, verify_ssl)
        common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common", transport=transport)

        try:
            self.uid = common.authenticate(self.db, self.username, self.password, {})
        except ssl.SSLCertVerificationError as exc:
            raise RuntimeError(
                "Could not verify the Odoo server's HTTPS certificate.\n\n"
                f"Details: {exc}\n\n"
                "If this is your own server on a local/private network with "
                "a self-signed certificate, tick 'Allow self-signed "
                "certificate' on the login screen.\n\n"
                "If this is a public URL (e.g. an ngrok link), make sure "
                "you typed the exact hostname the tunnel gave you - not a "
                "raw IP address - since the certificate is only valid for "
                "that hostname."
            ) from exc
        except socket.timeout as exc:
            raise RuntimeError(
                f"Timed out connecting to Odoo at {self.url} after "
                f"{DEFAULT_TIMEOUT}s. Check the URL and that the server is reachable."
            ) from exc
        except OSError as exc:
            raise RuntimeError(f"Could not reach Odoo at {self.url}: {exc}") from exc

        if not self.uid:
            raise RuntimeError("Odoo authentication failed. Check URL, database, username, and password.")

        self._models = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object", transport=transport)

    def execute(self, model: str, method: str, *args, **kwargs):
        return self._models.execute_kw(
            self.db,
            self.uid,
            self.password,
            model,
            method,
            list(args),
            kwargs,
        )

    def search_read(self, model: str, domain, fields, limit: int = 0,
                    include_archived: bool = False, order: str = ""):
        """``include_archived=True`` also returns archived records
        (``active_test=False``) - needed whenever we match existing
        products, otherwise an archived match looks like "not found"."""
        params = {"fields": fields}
        if limit:
            params["limit"] = limit
        if order:
            params["order"] = order
        if include_archived:
            params["context"] = {"active_test": False}
        return self.execute(model, "search_read", domain, **params)

    def read(self, model: str, ids, fields):
        if isinstance(ids, int):
            ids = [ids]
        return self.execute(model, "read", ids, fields=fields,
                            context={"active_test": False})

    def search(self, model: str, domain):
        return self.execute(model, "search", domain)

    def create(self, model: str, vals: dict):
        return self.execute(model, "create", vals)

    def write(self, model: str, ids, vals: dict):
        if isinstance(ids, int):
            ids = [ids]
        return self.execute(model, "write", ids, vals)

    def unlink(self, model: str, ids):
        if isinstance(ids, int):
            ids = [ids]
        return self.execute(model, "unlink", ids)

    def has_field(self, model: str, field_name: str) -> bool:
        """Return True if the given model has the given field.

        Results are cached on this client instance so we do not re-query
        Odoo for every call. This is used to make the push BOM-compatible
        with Odoo versions that removed optional fields such as
        ``mrp.bom.origin``.
        """
        cache_key = (model, field_name)
        if cache_key in self._field_cache:
            return self._field_cache[cache_key]
        try:
            fields = self.execute(model, "fields_get", [field_name], ["type"])
        except Exception:
            fields = {}
        exists = field_name in fields
        self._field_cache[cache_key] = exists
        return exists

    def get_field_type(self, model: str, field_name: str) -> Optional[str]:
        """Return the Odoo field type (e.g. 'char', 'float', 'date') for a
        single field, cached per-client instance. Used to convert a raw
        CAD property string into the right Python type before writing it,
        based on the user's saved CAD-property -> Odoo-field mapping.
        """
        cache_key = (model, field_name)
        if cache_key in self._field_type_cache:
            return self._field_type_cache[cache_key]
        try:
            fields = self.execute(model, "fields_get", [field_name], ["type"])
        except Exception:
            fields = {}
        field_type = fields.get(field_name, {}).get("type")
        self._field_type_cache[cache_key] = field_type
        return field_type

    # Field types that are safe/simple targets for the CAD property mapping
    # UI - plain values that can be set directly from a CAD custom-property
    # string, as opposed to relational fields (many2one, one2many, binary,
    # etc.) that need IDs or file bytes instead of text.
    MAPPABLE_FIELD_TYPES = {
        "char",
        "text",
        "html",
        "float",
        "monetary",
        "integer",
        "boolean",
        "date",
        "datetime",
        "selection",
    }

    def list_writable_fields(self, model: str, raise_errors: bool = False) -> Dict[str, dict]:
        """Return ``{field_name: {"string", "type", "selection"}}`` for
        fields on ``model`` that are reasonable targets for the mapping
        dropdown: simple value types, stored, not read-only/computed, and
        not a field Odoo or the connector manages itself (``active``,
        ``company_id``, ``type``... - see mapping_rules.BLOCKED_FIELDS).
        """
        try:
            # NOTE: fields_get's first positional arg is ``allfields`` - if
            # we pass an empty list there (as opposed to omitting it), Odoo
            # reads that as "give me info for these zero fields" and
            # returns an empty dict, not "give me every field". Passing
            # ``attributes`` as a keyword-only argument leaves ``allfields``
            # at its default (None = every field).
            fields = self.execute(
                model, "fields_get",
                attributes=["string", "type", "readonly", "store", "selection", "help"],
            )
        except Exception:
            if raise_errors:
                raise
            return {}
        out: Dict[str, dict] = {}
        for name, meta in fields.items():
            if meta.get("type") not in self.MAPPABLE_FIELD_TYPES:
                continue
            # hs_code is computed (not stored) on product.template but writable.
            if meta.get("readonly") or (meta.get("store") is False and name != "hs_code"):
                continue
            if is_blocked(name):
                continue
            out[name] = {"string": meta.get("string") or name, "type": meta.get("type"),
                         "help": meta.get("help") or ""}
            if meta.get("type") == "selection":
                out[name]["selection"] = [list(opt) for opt in (meta.get("selection") or [])]
        if model == "product.template":
            out.update(self._relational_targets(fields))
        return out

    def list_uoms(self) -> List[dict]:
        """Units of measure in this database: [{id, name, category}] sorted
        by category then name (for the Bill of Materials unit setting)."""
        has_cat = self.has_field("uom.uom", "category_id")
        rows = self.search_read("uom.uom", [], ["id", "name"] + (["category_id"] if has_cat else []))
        out = []
        for r in rows:
            cat = r.get("category_id")
            out.append({"id": r["id"], "name": r.get("name") or str(r["id"]),
                        "category": cat[1] if isinstance(cat, (list, tuple)) and len(cat) > 1 else ""})
        out.sort(key=lambda u: (u["category"].lower(), u["name"].lower()))
        return out

    # ── Lists for the Review screen dropdowns ─────────────────────────
    def list_workcenters(self) -> List[dict]:
        """Active work centers: [{id, name, code}] sorted by name."""
        fields = ["id", "name"] + (["code"] if self.has_field("mrp.workcenter", "code") else [])
        rows = self.search_read("mrp.workcenter", [], fields)
        out = [{"id": r["id"], "name": r.get("name") or "", "code": r.get("code") or ""} for r in rows]
        out.sort(key=lambda w: w["name"].lower())
        return out

    def list_categories(self) -> List[dict]:
        """Product categories: [{id, name}] with the full path ("All / Saleable")
        when available - the same text the push looks categories up by."""
        full = self.has_field("product.category", "complete_name")
        rows = self.search_read("product.category", [], ["id", "complete_name" if full else "name"])
        out = [{"id": r["id"], "name": r.get("complete_name" if full else "name") or ""} for r in rows]
        out.sort(key=lambda c: c["name"].lower())
        return out

    def list_materials(self, limit: int = 5000) -> List[dict]:
        """Purchasable products usable as raw material: [{id, code, name}]."""
        domain = [("purchase_ok", "=", True)] if self.has_field("product.product", "purchase_ok") else []
        rows = self.search_read("product.product", domain, ["id", "default_code", "name"], limit=limit)
        out = [{"id": r["id"], "code": r.get("default_code") or "", "name": r.get("name") or ""} for r in rows]
        out.sort(key=lambda m: (m["code"] or m["name"]).lower())
        return out

    def _relational_targets(self, fields: Dict[str, dict]) -> Dict[str, dict]:
        """Odoo-style "›" targets: Product Category (looked up by name) and
        Vendors › <field> (one vendor line per product and vendor). The
        vendor sub-fields are read live from product.supplierinfo."""
        out: Dict[str, dict] = {}
        for parent, spec in RELATIONAL.items():
            if spec["kind"] in ("component", "operation"):
                # Virtual BoM targets - offered when Manufacturing is installed.
                if "bom_ids" not in fields:
                    continue
                for sub, meta in spec["subs"].items():
                    out[f"{parent}.{sub}"] = dict(meta, string=f"{spec['label']} › {meta['string']}",
                                                  parent=parent, parent_string=spec["label"],
                                                  sub_string=meta["string"])
                continue
            if parent not in fields:
                continue  # e.g. Purchase app not installed -> no seller_ids
            if spec["kind"] == "lookup":
                out[parent] = {"string": spec["label"], "type": "many2one", "relation": spec["model"],
                               "help": spec["help"]}
                continue
            if spec["kind"] == "component":
                continue
            try:
                sub_fields = self.execute(spec["model"], "fields_get",
                                          attributes=["string", "type", "readonly", "store", "selection",
                                                      "help", "relation"])
            except Exception:
                continue
            for sub, meta in sub_fields.items():
                path = f"{parent}.{sub}"
                is_key = sub == spec["key"]
                if is_blocked(path):
                    continue
                if not is_key and (meta.get("type") not in self.MAPPABLE_FIELD_TYPES
                                   or meta.get("readonly") or meta.get("store") is False):
                    continue
                sub_label = spec.get("key_label") if is_key else (meta.get("string") or sub)
                entry = {
                    "string": f"{spec['label']} › {sub_label}",
                    "type": "many2one" if is_key else meta.get("type"),
                    "help": ("Found by name (or Reference) in Odoo; skipped with a warning if missing. "
                             if is_key else "") + (meta.get("help") or ""),
                    "parent": parent,
                    "parent_string": spec["label"],
                    "sub_string": sub_label,
                }
                if is_key:
                    entry["relation"] = spec.get("key_model") or meta.get("relation")
                if meta.get("type") == "selection":
                    entry["selection"] = [list(opt) for opt in (meta.get("selection") or [])]
                out[path] = entry
        return out