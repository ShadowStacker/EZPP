"""Power states dialog: the list of states (core/states.py), top to bottom."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ezpp.core.states import DEFAULT_STATES, StateDef

from . import theme

COLS = ["Name", "Colour", "From (mA)", "To (mA)", "Condition", "Min duration (ms)"]


def _cond_label(c: str) -> str:
    if c.startswith("marker:"):
        return f"M{c.split(':')[1]} high"
    if c.startswith("between:"):
        _, a, b = c.split(":", 2)
        return f"between {a} … {b}"
    return "none"


class StatesDialog(QDialog):
    def __init__(self, defs: list[StateDef], rule_names: list[str], marker_names: list[str],
                 parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Power states")
        self.resize(900, 480)
        self._conds = [""] + [f"marker:{i}" for i in range(4)] + [
            f"between:{a}:{b}" for a in rule_names for b in rule_names if a != b]
        self._marker_names = marker_names
        lay = QVBoxLayout(self)
        hint = QLabel(
            "Each stretch of time gets the first state (top to bottom) whose rule holds: a current "
            "band, optionally only while a marker input is high or between two UART rules. A "
            "stretch shorter than the minimum duration falls through to the states below, so "
            "short glitches do not flip the state. Empty From / To = no limit.")
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        lay.addWidget(hint)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        lay.addWidget(self.table, 1)
        bar = QHBoxLayout()
        for text, fn in (("+ Add", self._add), ("Delete", self._delete), ("Up", lambda: self._move(-1)),
                         ("Down", lambda: self._move(1)), ("Defaults", lambda: self._fill(DEFAULT_STATES))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)
        self.error = QLabel("")
        self.error.setStyleSheet(f"color: {theme.RED};")
        lay.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self._fill(defs)

    def _fill(self, defs: list[StateDef]) -> None:
        self.table.setRowCount(0)
        for d in defs:
            self._row(d)

    def _row(self, d: StateDef, at: int | None = None) -> None:
        r = self.table.rowCount() if at is None else at
        self.table.insertRow(r)
        mA = lambda x: "" if x is None else f"{x * 1e3:g}"  # noqa: E731
        for c, v in enumerate([d.name, d.color, mA(d.lo_A), mA(d.hi_A), None, f"{d.min_s * 1e3:g}"]):
            if v is not None:
                self.table.setItem(r, c, QTableWidgetItem(v))
        box = QComboBox()
        conds = self._conds if d.condition in self._conds else [*self._conds, d.condition]
        for cnd in conds:
            label = _cond_label(cnd)
            if cnd.startswith("marker:"):
                i = int(cnd.split(":")[1])
                name = self._marker_names[i] if i < len(self._marker_names) else f"M{i}"
                label = f"M{i}{'' if name == f'M{i}' else ' ' + name} high"
            box.addItem(label, cnd)
        box.setCurrentIndex(conds.index(d.condition))
        self.table.setCellWidget(r, 4, box)

    def _read_row(self, r: int) -> StateDef:
        def text(c):
            item = self.table.item(r, c)
            return item.text().strip() if item else ""

        def mA(c):
            t = text(c).replace(",", ".")
            return None if not t else float(t) * 1e-3
        return StateDef(text(0), text(1) or "#9aa4b2", mA(2), mA(3),
                        self.table.cellWidget(r, 4).currentData(),
                        float((text(5) or "0").replace(",", ".")) * 1e-3)

    def states(self) -> list[StateDef]:
        return [self._read_row(r) for r in range(self.table.rowCount())]

    def _add(self) -> None:
        self._row(StateDef(f"State {self.table.rowCount() + 1}", "#b78cff", None, None))

    def _delete(self) -> None:
        for r in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(r)

    def _move(self, step: int) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if len(rows) != 1:
            return
        r, s = rows[0], rows[0] + step
        if not 0 <= s < self.table.rowCount():
            return
        defs = self.states()
        defs[r], defs[s] = defs[s], defs[r]
        self._fill(defs)
        self.table.selectRow(s)

    def _accept(self) -> None:
        try:
            defs = self.states()
        except ValueError as e:
            self.error.setText(f"Not a number: {e}")
            return
        names = [d.name for d in defs]
        if any(not n for n in names) or len(set(names)) != len(names):
            self.error.setText("Every state needs its own name.")
            return
        self.accept()
