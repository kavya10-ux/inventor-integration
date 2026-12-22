from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from .config_service import ConfigService
from .models import AppConfig
from .odoo_client import list_databases
from .odoo_sync_service import OdooSyncService
from .theme import C
from .ui_widgets import Banner, BrandArt, FeatureRow, LogoWidget, button, label, make_icon, repolish


def _is_certificate_error(exc: Exception) -> bool:
    text = str(exc).upper()
    return "CERTIFICATE_VERIFY_FAILED" in text or "SELF SIGNED" in text or "SELF-SIGNED" in text


def _field_label(text: str) -> "QWidget":
    lbl = label(text)
    lbl.setStyleSheet("font-weight: 600; color: %s;" % C.INK_2)
    return lbl


class OdooLoginDialog(QDialog):
    """Connect-to-Odoo dialog.

    Layout: indigo brand header -> form -> inline message banner ->
    Test / Save & connect. Behaviour is unchanged from the previous
    version (same config fields, same connection test, same save).
    """

    def __init__(self, config: AppConfig, config_service: ConfigService, sync_service: OdooSyncService, icon, parent=None):
        super().__init__(parent)
        self.config_service = config_service
        self.sync_service = sync_service
        self.setWindowTitle("Connect to Odoo")
        self.setWindowIcon(icon)
        self.setModal(True)

        root = QHBoxLayout(self)
        # Grow/shrink with the inline banner instead of clipping it.
        root.setSizeConstraint(QLayout.SetFixedSize)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Brand panel (left) ─────────────────────────────────────────
        brand = QFrame()
        brand.setObjectName("Sidebar")  # brand-colour surface
        brand.setFixedWidth(300)
        bl = QVBoxLayout(brand)
        bl.setContentsMargins(30, 34, 30, 28)
        bl.setSpacing(10)
        bl.addWidget(LogoWidget(40, on_dark=True))
        bl.addSpacing(6)
        tagline = label("Connect your Inventor data to Odoo - products, BoMs and CAD files.", wrap=True)
        tagline.setStyleSheet("color: rgba(255,255,255,0.78); font-size: 10pt;")
        bl.addWidget(tagline)
        bl.addStretch(1)
        bl.addWidget(BrandArt(), 0, Qt.AlignHCenter)
        bl.addStretch(1)
        for feature in ("Sync assemblies", "Push parts to Odoo", "Attach CAD files", "Simple and secure"):
            bl.addWidget(FeatureRow(feature))
        root.addWidget(brand)

        # ── Form ───────────────────────────────────────────────────────
        body = QWidget()
        body.setFixedWidth(480)
        body.setObjectName("Canvas")
        body.setStyleSheet(f"QWidget#Canvas {{ background: {C.CARD}; }}")
        form = QVBoxLayout(body)
        form.setContentsMargins(34, 34, 34, 26)
        form.setSpacing(6)

        title = label("Sign in to Odoo", "h1")
        form.addWidget(title)
        subtitle = label("Enter your Odoo connection details. They are saved on this computer only.", "muted", wrap=True)
        form.addWidget(subtitle)
        form.addSpacing(10)
        tip = Banner()
        form.addWidget(tip)   # add before showing - otherwise it flashes up as its own window
        tip.show_message("info", "", "Tip: use an Odoo API key instead of your account password - "
                         "safer, and it can be revoked any time.",
                         "How?", self._show_api_key_help)
        self.tip_banner = tip
        form.addSpacing(8)

        self.url_input = QLineEdit(config.odoo_url)
        self.url_input.setPlaceholderText("https://your-company.odoo.com")
        # Editable combo box: auto-detected databases show up as a
        # dropdown, but the user can always type a name directly (needed
        # on Odoo.sh and most hosted plans, which disable db listing).
        self.db_combo = QComboBox()
        self.db_combo.setEditable(True)
        self.db_combo.setInsertPolicy(QComboBox.NoInsert)
        self.db_combo.lineEdit().setPlaceholderText("Select or type a database name")
        if config.db:
            self.db_combo.addItem(config.db)
            self.db_combo.setCurrentText(config.db)
        self.user_input = QLineEdit(config.username)
        self.user_input.setPlaceholderText("name@company.com")
        self.password_input = QLineEdit(config.password)
        self.password_input.setPlaceholderText("API key (recommended) or password")

        # Make absolutely sure no validator or mask is stripping characters.
        for edit in (self.url_input, self.db_combo.lineEdit(), self.user_input, self.password_input):
            edit.setValidator(None)
            edit.setInputMask("")
            # Disable any IME / predictive-text interference.
            edit.setAttribute(Qt.WA_InputMethodEnabled, False)

        self.password_input.setEchoMode(QLineEdit.Password)
        self._reveal_action = self.password_input.addAction(
            make_icon("eye", C.MUTED, 16), QLineEdit.TrailingPosition
        )
        self._reveal_action.setToolTip("Show / hide")
        self._reveal_action.triggered.connect(self._toggle_password)

        form.addWidget(_field_label("Odoo URL"))
        form.addWidget(self.url_input)
        form.addSpacing(8)

        db_head = QHBoxLayout()
        db_head.addWidget(_field_label("Database"))
        db_head.addStretch(1)
        self.db_hint = label("", "small")
        db_head.addWidget(self.db_hint)
        form.addLayout(db_head)
        db_row = QHBoxLayout()
        db_row.setSpacing(8)
        db_row.addWidget(self.db_combo, 1)
        self.detect_db_button = button("", icon=make_icon("refresh", C.INK_2))
        self.detect_db_button.setToolTip("Detect databases on this server")
        self.detect_db_button.setFixedWidth(40)
        self.detect_db_button.clicked.connect(self._detect_databases)
        db_row.addWidget(self.detect_db_button)
        form.addLayout(db_row)
        form.addSpacing(8)

        form.addWidget(_field_label("Username"))
        form.addWidget(self.user_input)
        form.addSpacing(8)

        pw_head = QHBoxLayout()
        pw_head.addWidget(_field_label("API key / Password"))
        pw_head.addStretch(1)
        form.addLayout(pw_head)
        form.addWidget(self.password_input)
        form.addSpacing(10)

        self.verify_ssl_checkbox = QCheckBox(
            "Allow self-signed HTTPS certificate (trusted local network only)"
        )
        self.verify_ssl_checkbox.setChecked(not getattr(config, "verify_ssl", True))
        self.verify_ssl_checkbox.setStyleSheet(f"color: {C.INK_2}; font-size: 9pt;")
        form.addWidget(self.verify_ssl_checkbox)
        form.addSpacing(8)

        self.banner = Banner()
        form.addWidget(self.banner)
        form.addSpacing(10)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.test_button = button("Test connection", on_click=self._test_connection)
        buttons.addWidget(self.test_button)
        buttons.addStretch(1)
        self.cancel_button = button("Cancel", on_click=self.reject)
        buttons.addWidget(self.cancel_button)
        self.save_button = button("Save && connect", variant="primary", on_click=self.try_accept)
        self.save_button.setDefault(True)
        buttons.addWidget(self.save_button)
        form.addLayout(buttons)

        root.addWidget(body)

        # If we already have a URL (re-opening settings), try auto-detecting
        # databases once the dialog is actually on screen. Skipped when the
        # URL is empty (first-time setup) since there's nothing to query yet.
        if config.odoo_url:
            QTimer.singleShot(200, lambda: self._detect_databases(quiet=True))

    # ------------------------------------------------------------------
    def _toggle_password(self):
        hidden = self.password_input.echoMode() == QLineEdit.Password
        self.password_input.setEchoMode(QLineEdit.Normal if hidden else QLineEdit.Password)

    def _show_api_key_help(self):
        self.tip_banner.clear()
        self.banner.show_message(
            "info",
            "Create an Odoo API key",
            "In Odoo: your avatar (top right) → My Profile → Account Security → "
            "New API Key. Paste the key here instead of your password. It can be "
            "revoked any time and is required when two-factor authentication is on.",
        )

    def _mark_url_error(self, on: bool):
        self.url_input.setProperty("state", "error" if on else "")
        repolish(self.url_input)

    def _trust_and_retry(self):
        self.verify_ssl_checkbox.setChecked(True)
        self._detect_databases()

    def _show_error(self, exc: Exception, title: str, retry_label: str = "Trust this server"):
        if _is_certificate_error(exc):
            self._mark_url_error(True)
            self.banner.show_message(
                "error",
                "Certificate not trusted",
                "This server uses a self-signed or unknown HTTPS certificate. Only "
                "continue if it is your own server on a trusted network.",
                retry_label,
                self._trust_and_retry,
            )
        else:
            self.banner.show_message("error", title, str(exc))

    # ------------------------------------------------------------------
    def _detect_databases(self, quiet: bool = False):
        raw_url = self.url_input.text().strip()
        if not raw_url:
            if not quiet:
                self.banner.show_message("warn", "Enter the Odoo URL first", "Then click the refresh button to detect databases.")
            return
        try:
            url = self.config_service.normalize_url(raw_url)
        except ValueError as exc:
            self._mark_url_error(True)
            self.banner.show_message("error", "Invalid URL", str(exc))
            return

        self.detect_db_button.setEnabled(False)
        self.db_hint.setText("Detecting…")
        QApplication.processEvents()

        previous = self.db_combo.currentText().strip()
        try:
            verify_ssl = not self.verify_ssl_checkbox.isChecked()
            databases = list_databases(url, verify_ssl=verify_ssl)
        except Exception as exc:
            self.detect_db_button.setEnabled(True)
            self.db_hint.setText("")
            if _is_certificate_error(exc):
                self._show_error(exc, "")
            elif not quiet:
                # Perfectly normal on Odoo.sh / most hosted plans - they
                # disable database listing. Just fall back to manual entry.
                self.banner.show_message(
                    "info",
                    "Database list not available",
                    "This server does not publish its databases (normal on Odoo.sh "
                    "and hosted plans). Type the database name instead.",
                )
            else:
                self.db_hint.setText("Type the name manually")
            return

        self._mark_url_error(False)
        self.detect_db_button.setEnabled(True)
        if not databases:
            self.db_hint.setText("None found - type the name")
            return

        self.db_combo.clear()
        self.db_combo.addItems(databases)
        if previous and previous in databases:
            self.db_combo.setCurrentText(previous)
        else:
            self.db_combo.setCurrentIndex(0)
        self.db_hint.setText(f"{len(databases)} found")
        if not quiet:
            self.banner.clear()

    def current_config(self) -> AppConfig:
        try:
            normalized_url = self.config_service.normalize_url(self.url_input.text().strip())
        except ValueError:
            normalized_url = self.url_input.text().strip()
        # Preserve every character the user typed for the database name –
        # only strip leading/trailing whitespace. Do NOT transform '_' or
        # any other character.
        return AppConfig(
            odoo_url=normalized_url,
            db=self.db_combo.currentText().strip(),
            username=self.user_input.text().strip(),
            password=self.password_input.text(),
            verify_ssl=not self.verify_ssl_checkbox.isChecked(),
        )

    def _validated_config(self):
        try:
            config = self.current_config()
            config.odoo_url = self.config_service.normalize_url(config.odoo_url)
        except ValueError as exc:
            self._mark_url_error(True)
            self.banner.show_message("error", "Invalid URL", str(exc))
            return None
        self._mark_url_error(False)
        if not self.config_service.has_valid_odoo_config(config):
            self.banner.show_message("warn", "Some fields are empty", "Fill in URL, database, username and API key / password.")
            return None
        return config

    def _run_test(self, config: AppConfig) -> bool:
        self.test_button.setEnabled(False)
        self.save_button.setEnabled(False)
        self.banner.show_message("info", "Connecting…", f"{config.odoo_url} · {config.db}")
        QApplication.processEvents()
        try:
            self.sync_service.test_connection(config)
            return True
        except Exception as exc:
            if _is_certificate_error(exc):
                self._show_error(exc, "")
            else:
                self.banner.show_message(
                    "error",
                    "Login failed",
                    f"Database '{config.db}', user '{config.username}': {exc}",
                )
            return False
        finally:
            self.test_button.setEnabled(True)
            self.save_button.setEnabled(True)

    def _test_connection(self):
        config = self._validated_config()
        if config is None:
            return
        if self._run_test(config):
            self.banner.show_message("ok", "Connection successful", f"Signed in to {config.db} as {config.username}.")

    def try_accept(self):
        config = self._validated_config()
        if config is None:
            return
        if not self._run_test(config):
            return
        self.config_service.save_config(config)
        self.accept()
