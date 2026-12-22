from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from .logger import get_logger
from .models import AppConfig

log = get_logger()

# The Odoo password / API key used to live as a plain-text string in the
# JSON config file next to the exe - readable by anything with file access
# on the machine (or anyone who copies the file/a backup of it). It is now
# kept in the OS credential store instead (Windows Credential Manager via
# the `keyring` package; the equivalent Keychain/Secret Service on
# mac/Linux if this ever runs there).
#
# Only one Odoo profile is supported at a time by this app, so a single
# fixed service/account pair is enough - there's no need to key it by
# username, which would also break if the user changes the username field.
_KEYRING_SERVICE = "InventorOdooTray"
_KEYRING_ACCOUNT = "odoo_api_credential"

try:
    import keyring

    _KEYRING_IMPORT_ERROR: Exception | None = None
except Exception as exc:  # pragma: no cover - depends on the environment
    keyring = None
    _KEYRING_IMPORT_ERROR = exc


def _keyring_get_password() -> str | None:
    """Return the stored password, or None if unavailable for any reason
    (package not installed, no OS credential backend, first run, etc.).
    Never raises - a credential-store problem must fall back gracefully,
    not crash the login flow.
    """
    if keyring is None:
        return None
    try:
        return keyring.get_password(_KEYRING_SERVICE, _KEYRING_ACCOUNT)
    except Exception as exc:
        log.warning("Could not read password from OS credential store: %s", exc)
        return None


def _keyring_set_password(password: str) -> bool:
    """Try to store the password in the OS credential store. Returns True
    on success. Never raises - callers fall back to the old plain-text
    file storage if this returns False, so a missing/broken keyring
    backend never blocks the user from saving their login.
    """
    if keyring is None:
        return False
    try:
        keyring.set_password(_KEYRING_SERVICE, _KEYRING_ACCOUNT, password or "")
        return True
    except Exception as exc:
        log.warning("Could not save password to OS credential store: %s", exc)
        return False


class ConfigService:
    def __init__(self, path: Path):
        self.path = path

    def load_config(self) -> AppConfig:
        if not self.path.exists():
            return AppConfig()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return AppConfig()

        legacy_password = data.get("password", "")
        stored_password = _keyring_get_password()

        if stored_password is not None:
            # Credential store has the password - always prefer it, and if
            # the JSON file still has an old plain-text copy sitting next
            # to it (from before this change, or because the store was
            # briefly unavailable), scrub it now so it doesn't linger on
            # disk any longer than necessary.
            password = stored_password
            if legacy_password:
                self._rewrite_password_field(data, "")
        elif legacy_password:
            # First run after upgrading: no entry in the credential store
            # yet, but an old plain-text password exists in the file.
            # Migrate it into the credential store and strip it from the
            # file. If the store isn't available right now, keep using the
            # plain-text value so the user is never locked out - we'll
            # retry the migration on a future load/save.
            password = legacy_password
            if _keyring_set_password(legacy_password):
                self._rewrite_password_field(data, "")
        else:
            password = ""

        return AppConfig(
            odoo_url=data.get("odoo_url", ""),
            db=data.get("db", ""),
            username=data.get("username", ""),
            password=password,
            last_source_mode=data.get("last_source_mode", "active"),
            last_mapped_path=data.get("last_mapped_path", ""),
            verify_ssl=bool(data.get("verify_ssl", True)),
        )

    def save_config(self, config: AppConfig) -> None:
        saved_to_keyring = _keyring_set_password(config.password)
        payload = {
            "odoo_url": config.odoo_url,
            "db": config.db,
            "username": config.username,
            # Only fall back to writing the password into the file if the
            # OS credential store isn't available - never write it in
            # addition to the credential store.
            "password": "" if saved_to_keyring else config.password,
            "last_source_mode": config.last_source_mode,
            "last_mapped_path": config.last_mapped_path,
            "verify_ssl": config.verify_ssl,
        }
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _rewrite_password_field(self, data: dict, password: str) -> None:
        """Re-save the config file with just the password field changed,
        used to scrub a legacy plain-text password once it has been
        migrated into the OS credential store. Best-effort: if this fails
        the plain-text copy just lingers until the next successful
        save_config() call, which always scrubs it too.
        """
        try:
            data = dict(data)
            data["password"] = password
            self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as exc:
            log.warning("Could not scrub legacy plain-text password from config file: %s", exc)

    def normalize_url(self, url: str) -> str:
        text = (url or "").strip()
        if not text:
            return ""
        if "://" not in text:
            text = f"http://{text}"
        parsed = urlsplit(text)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError("Enter the Odoo URL as host:port or http(s)://host:port")
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")

    def has_valid_odoo_config(self, config: AppConfig) -> bool:
        return all([config.odoo_url, config.db, config.username, config.password])
