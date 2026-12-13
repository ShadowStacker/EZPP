"""Rules & markers dialog: the UART rules, and which marker inputs are wired
to the DUT (with a name for each)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ezpp.core.uartlog import PRESETS, Rule, RuleSet, clean

from . import theme

COL_ON, COL_NAME, COL_PATTERN, COL_MATCHES = range(4)


class RulesDialog(QDialog):
    def __init__(self, rules: RuleSet, marker_mask: int, marker_names: list[str],
                 parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("UART rules and markers")
        self.resize(900, 600)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        title = QLabel("UART RULES")
        title.setObjectName("cardTitle")
        lay.addWidget(title)
        intro = QLabel(
            "Each line from the DUT's serial log is checked against these patterns (Python "
            "regular expressions). A match becomes an event: on the UART lane, as a dashed line "
            "on the plot and in the Events list. The first group in brackets, if any, is shown "
            "as the detail. Presets are a starting point: check them against your node's log.")
        intro.setWordWrap(True)
        intro.setObjectName("hint")
        lay.addWidget(intro)

        bar = QHBoxLayout()
        self.preset = QComboBox()
        for name in PRESETS:
            self.preset.addItem(name)
        load = QPushButton("Load preset")
        add = QPushButton("+ Add rule")
        self.delete = QPushButton("Delete")
        bar.addWidget(QLabel("Preset"))
        bar.addWidget(self.preset)
        bar.addWidget(load)
        bar.addStretch(1)
        bar.addWidget(add)
        bar.addWidget(self.delete)
        lay.addLayout(bar)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["On", "Event name", "Pattern (regex)", "Matches"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_ON, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(COL_NAME, QHeaderView.Interactive)
        hh.setSectionResizeMode(COL_PATTERN, QHeaderView.Stretch)
        hh.setSectionResizeMode(COL_MATCHES, QHeaderView.ResizeToContents)
        self.table.setColumnWidth(COL_NAME, 140)
        lay.addWidget(self.table, 1)

        test = QHBoxLayout()
        self.test_line = QLineEdit()
        self.test_line.setPlaceholderText("Paste a line from your DUT's log to try the rules")
        self.test_result = QLabel("")
        test.addWidget(QLabel("Test a line"))
        test.addWidget(self.test_line, 1)
        lay.addLayout(test)
        lay.addWidget(self.test_result)

        mtitle = QLabel("MARKER INPUTS")
        mtitle.setObjectName("cardTitle")
        lay.addWidget(mtitle)
        mhint = QLabel(
            "Teensy pins 20–23 (M0–M3), 3.3 V logic, to DUT GPIOs. Turn on only the inputs that "
            "are wired: an unconnected input floats and fires at random.")
        mhint.setWordWrap(True)
        mhint.setObjectName("hint")
        lay.addWidget(mhint)
        grid = QGridLayout()
        self.marker_on: list[QCheckBox] = []
        self.marker_name: list[QLineEdit] = []
        for i in range(4):
            on = QCheckBox(f"M{i} (pin {20 + i})")
            on.setChecked(bool(marker_mask & (1 << i)))
            name = QLineEdit(marker_names[i] if marker_names[i] != f"M{i}" else "")
            name.setPlaceholderText("name, e.g. TX")
            name.setMaxLength(12)
            grid.addWidget(on, i // 2, (i % 2) * 2)
            grid.addWidget(name, i // 2, (i % 2) * 2 + 1)
            self.marker_on.append(on)
            self.marker_name.append(name)
        lay.addLayout(grid)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.error = QLabel("")
        self.error.setStyleSheet(f"color: {theme.RED};")
        lay.addWidget(self.error)

        load.clicked.connect(lambda: self._fill(RuleSet.preset(self.preset.currentText())))
        add.clicked.connect(self._add)
        self.delete.clicked.connect(self._delete)
        self.table.itemChanged.connect(lambda _: self._test())
        self.test_line.textChanged.connect(self._test)
        self._fill(rules)

    # ---------------------------------------------------------------- table
    def _fill(self, rules: RuleSet) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for r in rules.rules:
            self._append_row(r.name, r.pattern, r.enabled, getattr(r, "matches", 0))
        self.table.blockSignals(False)
        self._test()

    def _append_row(self, name: str, pattern: str, enabled: bool, matches: int = 0) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        on = QTableWidgetItem()
        on.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        on.setCheckState(Qt.Checked if enabled else Qt.Unchecked)
        self.table.setItem(row, COL_ON, on)
        self.table.setItem(row, COL_NAME, QTableWidgetItem(name))
        self.table.setItem(row, COL_PATTERN, QTableWidgetItem(pattern))
        m = QTableWidgetItem(str(matches))
        m.setFlags(Qt.ItemIsEnabled)
        m.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.setItem(row, COL_MATCHES, m)

    def _add(self) -> None:
        self._append_row(f"rule{self.table.rowCount() + 1}", "", True)
        row = self.table.rowCount() - 1
        self.table.setCurrentCell(row, COL_PATTERN)
        self.table.editItem(self.table.item(row, COL_PATTERN))

    def _delete(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)
        self._test()

    # --------------------------------------------------------------- result
    def rules(self) -> RuleSet:
        out = []
        for row in range(self.table.rowCount()):
            name = self.table.item(row, COL_NAME).text().strip()
            pattern = self.table.item(row, COL_PATTERN).text()
            enabled = self.table.item(row, COL_ON).checkState() == Qt.Checked
            out.append(Rule(name, pattern, enabled))
        return RuleSet(out)

    def marker_mask(self) -> int:
        return sum(1 << i for i, cb in enumerate(self.marker_on) if cb.isChecked())

    def marker_names(self) -> list[str]:
        return [n.text().strip() or f"M{i}" for i, n in enumerate(self.marker_name)]

    def _problems(self, rs: RuleSet) -> list[str]:
        problems = []
        names = [r.name for r in rs.rules]
        for r in rs.rules:
            if not r.name:
                problems.append("a rule has no event name")
            elif names.count(r.name) > 1:
                problems.append(f"two rules are called {r.name!r}")
            err = r.error()
            if err:
                problems.append(f"{r.name or 'rule'}: {err}")
        return sorted(set(problems))

    def _test(self) -> None:
        rs = self.rules()
        problems = self._problems(rs)
        self.error.setText("; ".join(problems))
        line = clean(self.test_line.text())
        if not line:
            self.test_result.setText("")
            return
        hits = rs.match(line)
        if hits:
            self.test_result.setStyleSheet(f"color: {theme.GREEN};")
            self.test_result.setText("✓ " + " · ".join(
                f"{h.rule} · {h.detail}" for h in hits))
        else:
            self.test_result.setStyleSheet(f"color: {theme.MUTED};")
            self.test_result.setText("no rule matches this line")

    def _accept(self) -> None:
        problems = self._problems(self.rules())
        if problems:
            self.error.setText("Fix first: " + "; ".join(problems))
            return
        self.accept()
