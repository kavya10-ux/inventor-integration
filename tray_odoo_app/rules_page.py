"""Step "Rules": conditional values sent to Odoo.

    IF  <Inventor property>  <operator>  <value>   (one or more conditions)
    THEN  <Odoo field>  =  value of property … | fixed value … | nothing

Layout: rule list on the left (tick = enabled, order = priority), the
selected rule's editor on the right, and a live preview underneath
("matches 12 of 40 parts" + what each matching part will send).

Every change is saved straight away (debounced) to <mapping>_rules.json,
so the Review screen and the push always use what is shown here.
The engine is rules_engine.py (pure Python, shared with the push).
"""
from __future__ import annotations

from typing import Callable, Dict, List, Tuple

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .logger import get_logger
from .mapping_rules import COMPONENT_PATH, QTY_PATH, UOM_PATH, is_blocked
from .review_model import PropStats, ReviewRow
from .rules_engine import (
    APPLIES_TO,
    MODES,
    OPERATOR_NEEDS_VALUE,
    OPERATORS,
    Action,
    Condition,
    Rule,
    apply_rules,
    default_rules,
    rule_matches,
    validate_rules,
)
from .theme import C
from .ui_widgets import Banner, Chip, button, card, label

log = get_logger()

# Targets always offered first (labels as on the Field mapping page).
BOM_TARGETS = [
    (COMPONENT_PATH, "Bill of Materials › Component (raw material)"),
    (QTY_PATH, "Bill of Materials › Quantity"),
    (UOM_PATH, "Bill of Materials › Unit of measure"),
    ("name", "Product name"),
    ("default_code", "Internal reference"),
]


def raw_material_templates() -> List[Rule]:
    """The default rules (name kept for older callers/tests)."""
    return default_rules()


class NoWheelCombo(QComboBox):
    """Ignores the mouse wheel unless focused (the page scrolls instead)."""

    def wheelEvent(self, event):  # noqa: N802
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


def _combo(items: List[Tuple[str, ...]], value: str, editable: bool = False,
           placeholder: str = "") -> NoWheelCombo:
    """[(display, data[, tooltip])]; an unknown current value is kept (shown as typed)."""
    c = NoWheelCombo()
    c.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    c.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    c.setMinimumContentsLength(6)
    c.setMaxVisibleItems(20)
    if editable:
        c.setEditable(True)
        c.setInsertPolicy(QComboBox.NoInsert)
        if placeholder:
            c.lineEdit().setPlaceholderText(placeholder)
    datas = [it[1] for it in items]
    if value and value not in datas:
        c.addItem(value, value)
    elif not value and editable:
        c.addItem("", "")
    for it in items:
        c.addItem(it[0], it[1])
        if len(it) > 2 and it[2]:
            c.setItemData(c.count() - 1, it[2], Qt.ToolTipRole)
    idx = next((i for i in range(c.count()) if c.itemData(i) == value), 0)
    c.setCurrentIndex(idx)
    if editable:
        comp = QCompleter([c.itemText(i) for i in range(c.count())], c)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        comp.setFilterMode(Qt.MatchContains)
        c.setCompleter(comp)
        c.lineEdit().setCursorPosition(0)
        c.currentIndexChanged.connect(lambda _i, cc=c: cc.lineEdit().setCursorPosition(0))
    return c


def combo_value(c: QComboBox) -> str:
    """Selected data, or the typed text for an editable combo."""
    if c.isEditable():
        text = c.currentText().strip()
        idx = next((i for i in range(c.count()) if c.itemText(i) == text), -1)
        return str(c.itemData(idx) or "") if idx >= 0 else text
    return str(c.currentData() or "")


class RulesPage(QWidget):
    rules_changed = Signal()

    def __init__(self, stats: Dict[str, PropStats], parts: List[ReviewRow], mapping_service,
                 mapping_provider: Callable[[], Dict[str, str]],
                 labels_provider: Callable[[], Dict[str, str]],
                 fields_provider: Callable[[], Dict[str, dict]], parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.stats = stats or {}
        self.parts = list(parts or [])
        self.mapping_service = mapping_service
        self.mapping_provider = mapping_provider
        self.labels_provider = labels_provider
        self.fields_provider = fields_provider
        self.rules: List[Rule] = []
        first_time = False
        if mapping_service is not None and hasattr(mapping_service, "load_rules"):
            try:
                path = getattr(mapping_service, "rules_path", None)
                first_time = path is not None and not path.exists()
                self.rules = mapping_service.load_rules()
            except Exception as exc:
                log.warning("could not load rules: %s", exc)
        if first_time:
            # No rules file yet: start with the default rules (saved below),
            # so the client's raw-material rules work out of the box.
            self.rules = default_rules()
        self._current = -1
        self._building = False
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self.save)
        # The preview re-runs every rule on every part: once typing pauses.
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(150)
        self._preview_timer.timeout.connect(self._refresh_preview)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 14)
        outer.setSpacing(12)

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(label("Rules", "h1"))
        titles.addWidget(label(
            "Send different values to Odoo depending on an Inventor property - e.g. the raw-material "
            "quantity is the weight for sheet metal but the length for profiles. Rules run top to "
            "bottom; for each Odoo field the first matching rule wins. A value typed on Review parts "
            "still wins over any rule. Changes are saved automatically.", "muted", wrap=True))
        head.addLayout(titles, 1)
        self.saved_chip = Chip("Saved", "ok")
        self.saved_chip.hide()
        head.addWidget(self.saved_chip, 0, Qt.AlignTop)
        restore = button("Restore default rules", on_click=self._restore_defaults)
        restore.setToolTip("Replace the rule list with the default rules: Chapas → weight in kg, "
                           "Perfilería → length in mm, Fundición → 1 unit.")
        head.addWidget(restore, 0, Qt.AlignTop)
        head.addWidget(button("+ Add rule", "primary", on_click=self._add_rule), 0, Qt.AlignTop)
        outer.addLayout(head)

        self.banner = Banner()
        outer.addWidget(self.banner)

        body = QHBoxLayout()
        body.setSpacing(16)
        outer.addLayout(body, 1)

        # ── Left: rule list ──
        left = card()
        left.setFixedWidth(340)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.setSpacing(8)
        ll.addWidget(label("RULES (TOP = FIRST)", "section"))
        self.list = QListWidget()
        self.list.setWordWrap(False)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setSpacing(2)
        self.list.currentRowChanged.connect(self._on_select)
        self.list.itemChanged.connect(self._on_item_changed)
        ll.addWidget(self.list, 1)
        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.up_btn = button("↑", size="sm", on_click=lambda: self._move(-1))
        self.up_btn.setToolTip("Move up (checked earlier)")
        self.down_btn = button("↓", size="sm", on_click=lambda: self._move(1))
        self.down_btn.setToolTip("Move down")
        self.dup_btn = button("Duplicate", size="sm", on_click=self._duplicate)
        self.del_btn = button("Delete", size="sm", on_click=self._delete)
        for b in (self.up_btn, self.down_btn, self.dup_btn, self.del_btn):
            tools.addWidget(b)
        tools.addStretch(1)
        ll.addLayout(tools)
        body.addWidget(left)

        # ── Right: editor + preview ──
        right = QVBoxLayout()
        right.setSpacing(12)
        body.addLayout(right, 1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.editor_host = QWidget()
        self.editor_lay = QVBoxLayout(self.editor_host)
        self.editor_lay.setContentsMargins(0, 0, 0, 0)
        self.editor_lay.setSpacing(12)
        self.scroll.setWidget(self.editor_host)
        right.addWidget(self.scroll, 3)

        prev = card()
        pl = QVBoxLayout(prev)
        pl.setContentsMargins(14, 12, 14, 12)
        pl.setSpacing(6)
        ph = QHBoxLayout()
        ph.addWidget(label("PREVIEW - WHAT THIS RULE SENDS", "section"))
        ph.addStretch(1)
        self.match_chip = Chip("", "muted")
        ph.addWidget(self.match_chip)
        pl.addLayout(ph)
        self.preview_list = QListWidget()
        self.preview_list.setMinimumHeight(90)
        self.preview_list.setMaximumHeight(170)
        pl.addWidget(self.preview_list, 1)
        self.unmatched_label = label("", "small", wrap=True)
        pl.addWidget(self.unmatched_label)
        right.addWidget(prev, 0)

        self._rebuild_list(select=0 if self.rules else -1)
        if first_time and self.rules:
            if self.save():
                log.info("no rules file yet - default rules loaded")
            self.banner.show_message(
                "info", "Default rules loaded",
                "The three raw-material rules are on. Change, switch off or delete them as needed; "
                "“Restore default rules” brings them back.")

    # ------------------------------------------------------------------
    # Public API (review dialog)
    # ------------------------------------------------------------------
    def effective_rules(self) -> List[Rule]:
        return [r for r in self.rules if r.enabled]

    def enabled_count(self) -> int:
        return len(self.effective_rules())

    def problems(self) -> List[str]:
        return validate_rules(self.effective_rules())

    def flush(self) -> bool:
        """Save now if a save is pending (called before a push)."""
        if self._save_timer.isActive():
            self._save_timer.stop()
            return self.save()
        return True

    def save(self) -> bool:
        if self.mapping_service is None or not hasattr(self.mapping_service, "save_rules"):
            self.banner.show_message("error", "Rules storage not available in this build")
            return False
        try:
            self.mapping_service.save_rules(self.rules)
        except Exception as exc:
            log.exception("saving rules failed")
            self.banner.show_message("error", "Could not save the rules", str(exc))
            return False
        self.saved_chip.show()
        QTimer.singleShot(1500, self.saved_chip.hide)
        log.info("rules saved: %d (%d enabled)", len(self.rules), self.enabled_count())
        return True

    def refresh(self):
        """Mapping or Odoo fields changed elsewhere - rebuild the editor."""
        self._build_editor()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # Changes
    # ------------------------------------------------------------------
    def _changed(self, rebuild_editor: bool = False):
        if self._building:
            return
        self._save_timer.start()
        self._refresh_list_texts()
        if rebuild_editor:
            self._build_editor()
        self._preview_timer.start()
        self._show_problems()
        self.rules_changed.emit()

    def _show_problems(self):
        probs = self.problems()
        if probs:
            self.banner.show_message("warn", "Some rules are incomplete and will do nothing yet",
                                     "\n".join(f"• {p}" for p in probs[:5]))
        else:
            self.banner.clear()

    def _add_rule(self):
        rule = Rule(name=f"Rule {len(self.rules) + 1}",
                    conditions=[Condition("", "equals", "")],
                    actions=[Action(QTY_PATH, "property")])
        self.rules.append(rule)
        self._rebuild_list(select=len(self.rules) - 1)
        self._changed()

    def _restore_defaults(self, confirm: bool = True):
        """Replace the whole rule list with the default rules (after asking)."""
        if confirm and self.rules:
            n = len(self.rules)
            answer = QMessageBox.question(
                self, "Restore default rules?",
                f"This replaces the {n} rule{'s' if n != 1 else ''} in the list with the 3 default rules "
                "(Chapas, Perfilería, Fundición). Your own rules are removed.")
            if answer != QMessageBox.Yes:
                return
        self.rules = default_rules()
        self._rebuild_list(select=0)
        self._changed()
        note = "Chapas → weight in kg, Perfilería → length in mm, Fundición → 1 unit."
        sources = {a.source for r in self.rules for a in r.actions if a.mode == "property" and a.source}
        missing = sorted(s for s in sources if s not in self.stats)
        if missing:
            note += (" None of the scanned parts has " + ", ".join(f"“{m}”" for m in missing)
                     + " - if your parts use another property, pick it in that rule.")
        self.banner.show_message("ok", "Default rules restored", note)

    def _add_templates(self):
        """Older entry point (tests): restore the defaults without asking."""
        self._restore_defaults(confirm=False)

    def _move(self, step: int):
        i = self._current
        j = i + step
        if i < 0 or not (0 <= j < len(self.rules)):
            return
        self.rules[i], self.rules[j] = self.rules[j], self.rules[i]
        self._rebuild_list(select=j)
        self._changed()

    def _duplicate(self):
        if self._current < 0:
            return
        copy = Rule.from_dict(self.rules[self._current].to_dict())
        copy.name += " (copy)"
        self.rules.insert(self._current + 1, copy)
        self._rebuild_list(select=self._current + 1)
        self._changed()

    def _delete(self):
        if self._current < 0:
            return
        del self.rules[self._current]
        self._rebuild_list(select=min(self._current, len(self.rules) - 1))
        self._changed()

    # ------------------------------------------------------------------
    # Rule list
    # ------------------------------------------------------------------
    def _rebuild_list(self, select: int = -1):
        self._building = True
        self.list.clear()
        for rule in self.rules:
            item = QListWidgetItem()
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if rule.enabled else Qt.Unchecked)
            self.list.addItem(item)
        self._building = False
        self._refresh_list_texts()
        self._current = -1
        if 0 <= select < len(self.rules):
            self.list.setCurrentRow(select)
        else:
            self._on_select(-1)
        for b in (self.up_btn, self.down_btn, self.dup_btn, self.del_btn):
            b.setEnabled(bool(self.rules))

    def _refresh_list_texts(self):
        labels = self._labels()
        self._building = True
        for i, rule in enumerate(self.rules):
            item = self.list.item(i)
            if item is None:
                continue
            n = self._match_count(rule)
            item.setText(f"{i + 1}. {rule.name}\n{rule.summary(labels)}\n"
                         f"{'switched off' if not rule.enabled else f'matches {n} part' + ('s' if n != 1 else '')}")
            item.setToolTip(rule.summary(labels))
            item.setForeground(Qt.black if rule.enabled else Qt.gray)
        self._building = False

    def _on_item_changed(self, item: QListWidgetItem):
        if self._building:
            return
        i = self.list.row(item)
        if 0 <= i < len(self.rules):
            enabled = item.checkState() == Qt.Checked
            if self.rules[i].enabled != enabled:
                self.rules[i].enabled = enabled
                if i == self._current:
                    self._build_editor()
                self._changed()

    def _on_select(self, row: int):
        self._current = row
        self._build_editor()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # Editor
    # ------------------------------------------------------------------
    def _labels(self) -> Dict[str, str]:
        labels = dict(self.labels_provider() if self.labels_provider else {})
        labels.update(dict(BOM_TARGETS))
        return labels

    def _prop_items(self) -> List[Tuple[str, str]]:
        names = sorted(self.stats, key=lambda n: (n.startswith("Cut list: "), n.lower()))
        out = []
        for n in names:
            st = self.stats[n]
            sample = f"e.g. {st.sample}" if st.values else "empty on every part"
            out.append((n, n, f"{n}: {sample}"))
        return out

    def _field_items(self) -> List[Tuple[str, str]]:
        labels = self._labels()
        seen = set()
        out = []
        for f, text in BOM_TARGETS:
            out.append((text, f))
            seen.add(f)
        mapping = self.mapping_provider() if self.mapping_provider else {}
        for f in mapping.values():
            if f and f not in seen and not is_blocked(f):
                out.append((f"{labels.get(f, f)}  (mapped)", f))
                seen.add(f)
        fields = self.fields_provider() if self.fields_provider else {}
        rest = sorted(((labels.get(f) or m.get("string") or f), f) for f, m in fields.items()
                      if f not in seen and not is_blocked(f))
        out.extend(rest)
        return out

    def _clear_editor(self):
        while self.editor_lay.count():
            item = self.editor_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _build_editor(self):
        self._building = True
        # One repaint for the new editor instead of one per removed/added row.
        self.editor_host.setUpdatesEnabled(False)
        try:
            self._clear_editor()
            if not (0 <= self._current < len(self.rules)):
                empty = card()
                el = QVBoxLayout(empty)
                el.setContentsMargins(20, 20, 20, 20)
                el.addWidget(label("No rule selected", "h2"))
                el.addWidget(label(
                    "Click “+ Add rule”, or “Restore default rules” for the three rules agreed with the "
                    "client (sheet metal: weight in kg, profiles: length in mm, castings: 1 unit).",
                    "muted", wrap=True))
                self.editor_lay.addWidget(empty)
                self.editor_lay.addStretch(1)
                return
            rule = self.rules[self._current]
            for box in (self._general_card(rule), self._conditions_card(rule), self._actions_card(rule)):
                box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
                self.editor_lay.addWidget(box)
            self.editor_lay.addStretch(1)
            # Scroll instead of squeezing the rows when the rule is long
            # (sizes are only final once the new widgets are polished).
            QTimer.singleShot(0, self._fit_editor)
        finally:
            self._building = False
            self.editor_host.setUpdatesEnabled(True)

    def _fit_editor(self):
        need = 0
        for i in range(self.editor_lay.count()):
            w = self.editor_lay.itemAt(i).widget()
            if w is not None:
                need += w.sizeHint().height() + self.editor_lay.spacing()
        self.editor_host.setMinimumHeight(need)

    def _general_card(self, rule: Rule) -> QWidget:
        box = card()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        col = QVBoxLayout()
        col.addWidget(label("Rule name", "small"))
        name = QLineEdit(rule.name)
        name.textChanged.connect(lambda t: (setattr(rule, "name", t.strip() or "Rule"), self._changed()))
        col.addWidget(name)
        lay.addLayout(col, 2)
        col = QVBoxLayout()
        col.addWidget(label("Applies to", "small"))
        applies = _combo([(t, k) for k, t in APPLIES_TO], rule.applies_to)
        applies.currentIndexChanged.connect(
            lambda _i, c=applies: (setattr(rule, "applies_to", combo_value(c)), self._changed()))
        col.addWidget(applies)
        lay.addLayout(col, 1)
        col = QVBoxLayout()
        col.addWidget(label(" ", "small"))
        enabled = QCheckBox("Enabled")
        enabled.setChecked(rule.enabled)

        def set_enabled(state, r=rule):
            r.enabled = bool(state)
            self._building = True
            item = self.list.item(self._current)
            if item is not None:
                item.setCheckState(Qt.Checked if r.enabled else Qt.Unchecked)
            self._building = False
            self._changed()
        enabled.stateChanged.connect(set_enabled)
        col.addWidget(enabled)
        lay.addLayout(col)
        return box

    def _conditions_card(self, rule: Rule) -> QWidget:
        box = card()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(label("IF (INVENTOR PROPERTY)", "section"))
        head.addStretch(1)
        if len(rule.conditions) > 1:
            head.addWidget(label("match", "small"))
            match = _combo([("all conditions (AND)", "all"), ("any condition (OR)", "any")], rule.match)
            match.setFixedWidth(180)
            match.currentIndexChanged.connect(
                lambda _i, c=match: (setattr(rule, "match", combo_value(c)), self._changed()))
            head.addWidget(match)
        lay.addLayout(head)
        if not rule.conditions:
            lay.addWidget(label("No condition - the rule applies to every part.", "muted"))
        props = self._prop_items()
        for cond in list(rule.conditions):
            lay.addWidget(self._condition_row(rule, cond, props))
        lay.addWidget(button("+ Add condition", "link",
                             on_click=lambda: (rule.conditions.append(Condition("", "equals", "")),
                                               self._changed(rebuild_editor=True))), 0, Qt.AlignLeft)
        return box

    def _condition_row(self, rule: Rule, cond: Condition, props) -> QWidget:
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        prop = _combo(props, cond.property, editable=True, placeholder="Property, e.g. Materia Prima")
        op = _combo([(t, k) for k, t, _v in OPERATORS], cond.op)
        op.setFixedWidth(200)
        value = _combo(self._value_items(cond.property), cond.value, editable=True,
                       placeholder="Value, e.g. Perfilería")
        # Only ever HIDE a widget before it is in the layout: showing a
        # widget that has no parent yet opens it as its own small window
        # for a moment (the flashing "Inventor Connector" boxes).
        if not OPERATOR_NEEDS_VALUE.get(cond.op, True):
            value.hide()

        def on_prop(*_a, c=prop):
            new = combo_value(c)
            if new != cond.property:
                cond.property = new
                self._changed(rebuild_editor=True)   # value list depends on the property

        def on_op(*_a, c=op):
            cond.op = combo_value(c)
            value.setVisible(OPERATOR_NEEDS_VALUE.get(cond.op, True))
            self._changed()

        def on_value(*_a, c=value):
            new = combo_value(c)
            if new != cond.value:
                cond.value = new
                self._changed()

        prop.activated.connect(on_prop)
        prop.lineEdit().editingFinished.connect(on_prop)
        op.currentIndexChanged.connect(on_op)
        value.activated.connect(on_value)
        value.lineEdit().editingFinished.connect(on_value)
        rm = button("✕", "ghost", size="sm",
                    on_click=lambda: (rule.conditions.remove(cond), self._changed(rebuild_editor=True)))
        rm.setToolTip("Remove this condition")
        row.addWidget(prop, 3)
        row.addWidget(op)
        row.addWidget(value, 2)
        row.addWidget(rm)
        return w

    def _value_items(self, prop: str) -> List[Tuple[str, str]]:
        st = self.stats.get(prop)
        return [(v, v) for v in (st.values if st else [])]

    def _actions_card(self, rule: Rule) -> QWidget:
        box = card()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        lay.addWidget(label("THEN SEND TO ODOO", "section"))
        fields = self._field_items()
        props = self._prop_items()
        for act in list(rule.actions):
            lay.addWidget(self._action_row(rule, act, fields, props))
        lay.addWidget(button("+ Add action", "link",
                             on_click=lambda: (rule.actions.append(Action("", "property")),
                                               self._changed(rebuild_editor=True))), 0, Qt.AlignLeft)
        lay.addWidget(label(
            "“nothing” on Bill of Materials › Component removes the raw-material line for these parts. "
            "The unit comes from the raw material in Odoo unless a rule or the mapping sets "
            "Bill of Materials › Unit of measure.", "small", wrap=True))
        return box

    def _action_row(self, rule: Rule, act: Action, fields, props) -> QWidget:
        w = QFrame()
        w.setStyleSheet(f"QFrame#actionRow {{ background: {C.BG}; border-radius: 8px; }}")
        w.setObjectName("actionRow")
        outer = QVBoxLayout(w)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(8)
        outer.addLayout(top)
        outer.addLayout(row)
        target = _combo(fields, act.field, editable=True, placeholder="Odoo field")
        eq = label("=")
        mode = _combo([(t, k) for k, t in MODES], act.mode)
        mode.setFixedWidth(180)
        source = _combo(props, act.source, editable=True, placeholder="Property, e.g. Peso")
        fixed = QLineEdit(act.value)
        fixed.setPlaceholderText("Value, e.g. 1")
        factor = QDoubleSpinBox()
        factor.setDecimals(4)
        factor.setRange(0.0001, 1_000_000)
        factor.setValue(act.factor or 1.0)
        factor.setPrefix("× ")
        factor.setFixedWidth(110)
        factor.setToolTip("Multiply a numeric value (e.g. 0.001 for mm → m, 1.3 for scrap). 1 = as is.")

        def sync_visibility():
            source.setVisible(act.mode == "property")
            factor.setVisible(act.mode == "property")
            fixed.setVisible(act.mode == "fixed")

        def on_target(*_a, c=target):
            new = combo_value(c)
            if new != act.field:
                act.field = new
                self._changed()

        def on_mode(*_a, c=mode):
            act.mode = combo_value(c)
            sync_visibility()
            self._changed()

        def on_source(*_a, c=source):
            new = combo_value(c)
            if new != act.source:
                act.source = new
                self._changed()

        target.activated.connect(on_target)
        target.lineEdit().editingFinished.connect(on_target)
        mode.currentIndexChanged.connect(on_mode)
        source.activated.connect(on_source)
        source.lineEdit().editingFinished.connect(on_source)
        fixed.textChanged.connect(lambda t: (setattr(act, "value", t), self._changed()))
        factor.valueChanged.connect(lambda v: (setattr(act, "factor", float(v)), self._changed()))
        rm = button("✕", "ghost", size="sm",
                    on_click=lambda: (rule.actions.remove(act), self._changed(rebuild_editor=True)))
        rm.setToolTip("Remove this action")
        top.addWidget(label("Odoo field", "small"))
        top.addWidget(target, 1)
        top.addWidget(rm)
        row.addSpacing(64)
        row.addWidget(eq)
        row.addWidget(mode)
        row.addWidget(source, 2)
        row.addWidget(fixed, 2)
        row.addWidget(factor)
        row.addSpacing(30)
        sync_visibility()     # after the widgets are in the row (see _condition_row)
        return w

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------
    def _match_count(self, rule: Rule) -> int:
        return sum(1 for p in self.parts if rule_matches(rule, p.props, p.is_assembly))

    def _refresh_preview(self):
        self.preview_list.clear()
        if not (0 <= self._current < len(self.rules)):
            self.match_chip.setText("")
            self.match_chip.hide()
            self.unmatched_label.setText(self._unmatched_text())
            return
        rule = self.rules[self._current]
        labels = self._labels()
        mapping = self.mapping_provider() if self.mapping_provider else {}
        # The preview shows what the push will send with ALL enabled rules
        # in order, for the parts this rule matches.
        enabled = self.effective_rules()
        matches = [p for p in self.parts if rule_matches(rule, p.props, p.is_assembly)]
        scope = [p for p in self.parts if rule.applies_to == "all"
                 or (rule.applies_to == "assemblies") == bool(p.is_assembly)]
        noun = {"parts": "parts", "assemblies": "assemblies"}.get(rule.applies_to, "parts and assemblies")
        self.match_chip.show()
        self.match_chip.setText(f"Matches {len(matches)} of {len(scope)} {noun}")
        self.match_chip.set_kind("ok" if matches else "warn")
        for p in matches[:200]:
            res = apply_rules(p.props, mapping, enabled, is_assembly=p.is_assembly)
            bits = []
            for act in rule.actions:
                if not act.field:
                    continue
                winner = res.applied.get(act.field)
                prop = next((k for k, f in res.mapping.items() if f == act.field), None)
                val = (res.props.get(prop) or "") if prop else ""
                text = f"{labels.get(act.field, act.field)} = {val or '(nothing)'}"
                if winner and winner != rule.name:
                    text += f"   ← set by earlier rule “{winner}”"
                bits.append(text)
            for w in res.warnings:
                if f"“{rule.name}”" in w:
                    bits.append("⚠ " + w.split(":", 1)[-1].strip())
            item = QListWidgetItem(f"[{p.part_number}]  {p.description or p.filename}\n    " + "\n    ".join(bits))
            self.preview_list.addItem(item)
        if not rule.enabled:
            self.preview_list.addItem(QListWidgetItem("(This rule is switched off - nothing is applied.)"))
        self.unmatched_label.setText(self._unmatched_text())

    def _unmatched_text(self) -> str:
        enabled = self.effective_rules()
        if not enabled:
            return ""
        none = [p for p in self.parts if not p.is_assembly
                and not any(rule_matches(r, p.props, p.is_assembly) for r in enabled)]
        if not none:
            return "Every part matches at least one enabled rule."
        names = ", ".join(p.part_number for p in none[:8]) + ("…" if len(none) > 8 else "")
        return (f"{len(none)} part{'s' if len(none) != 1 else ''} match no rule and use the field mapping "
                f"as is: {names}")
