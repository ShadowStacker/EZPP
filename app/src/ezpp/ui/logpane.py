"""Bottom tabs: the DUT's serial log, the Events list and the app's own log.

Both tables follow new rows as they arrive (unless "Follow" is off) and
report a click with the row's time, so the main window can show that moment
on the plot.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QTableView, QTabWidget, QVBoxLayout, QWidget,
)

from . import theme

RULE_COLOR = "#b78cff"
HIT_BG = "#22201a"
LEVEL_COLORS = {"DEBUG": "#7d8796", "TRACE": "#5b6472", "INFO": theme.BLUE, "WARN": theme.AMBER,
                "ERROR": theme.RED, "CRIT": theme.RED}
KIND_COLORS = {"Rule": RULE_COLOR, "Marker": theme.GREEN, "LTC4150": theme.AMBER,
               "Fault": theme.RED, "Device": theme.RED, "Power": theme.TEXT}
BAUDS = (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1000000)
MAX_ROWS = 50_000


def fmt_t(t: float) -> str:
    return f"{t:+.3f}"


class RowsModel(QAbstractTableModel):
    """Rows of a list, appended at the end and trimmed at the front."""

    def __init__(self, headers: list[str], cell, style=None) -> None:
        super().__init__()
        self._headers = headers
        self._cell = cell      # (item, column) -> str
        self._style = style    # (item, column, role) -> value | None
        self.items: list = []

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return len(self._headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):  # noqa: N802
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self._headers[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        item = self.items[index.row()]
        if role == Qt.DisplayRole:
            return self._cell(item, index.column())
        if self._style:
            return self._style(item, index.column(), role)
        return None

    def append(self, new: list) -> None:
        if not new:
            return
        over = len(self.items) + len(new) - MAX_ROWS
        if over > 0:
            over = min(over, len(self.items))
            self.beginRemoveRows(QModelIndex(), 0, over - 1)
            del self.items[:over]
            self.endRemoveRows()
        n = len(self.items)
        self.beginInsertRows(QModelIndex(), n, n + len(new) - 1)
        self.items.extend(new)
        self.endInsertRows()

    def reset(self) -> None:
        self.beginResetModel()
        self.items = []
        self.endResetModel()


class PredicateProxy(QSortFilterProxyModel):
    def __init__(self) -> None:
        super().__init__()
        self.accept = None   # item -> bool

    def set_accept(self, accept) -> None:
        if hasattr(self, "beginFilterChange"):   # Qt ≥ 6.10
            self.beginFilterChange()
            self.accept = accept
            self.endFilterChange()
        else:
            self.accept = accept
            self.invalidateFilter()

    def filterAcceptsRow(self, row, parent) -> bool:  # noqa: N802
        if self.accept is None:
            return True
        return self.accept(self.sourceModel().items[row])


def _table(model, proxy) -> QTableView:
    proxy.setSourceModel(model)
    v = QTableView()
    v.setModel(proxy)
    v.setSelectionBehavior(QAbstractItemView.SelectRows)
    v.setSelectionMode(QAbstractItemView.SingleSelection)
    v.setEditTriggers(QAbstractItemView.NoEditTriggers)
    v.verticalHeader().hide()
    v.verticalHeader().setDefaultSectionSize(20)
    v.setShowGrid(False)
    v.setWordWrap(False)
    v.horizontalHeader().setHighlightSections(False)
    mono = QFont("JetBrains Mono")
    mono.setStyleHint(QFont.Monospace)
    mono.setPointSize(9)
    v.setFont(mono)
    return v


class _Pane(QWidget):
    jump = Signal(float)

    def __init__(self) -> None:
        super().__init__()
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 6, 0, 0)
        self.lay.setSpacing(6)
        self.bar = QHBoxLayout()
        self.bar.setSpacing(8)
        self.lay.addLayout(self.bar)
        self.follow = QCheckBox("Follow")
        self.follow.setChecked(True)
        self.follow.setToolTip("Keep the newest line in view")
        self._seen = 0
        self._generation = 0

    def _finish(self, table: QTableView, hint: str) -> None:
        self.table = table
        self.lay.addWidget(table, 1)
        h = QLabel(hint)
        h.setObjectName("hint")
        self.lay.addWidget(h)
        table.clicked.connect(self._clicked)

    def _clicked(self, index) -> None:
        item = self.model.items[self.proxy.mapToSource(index).row()]
        self.follow.setChecked(False)
        self.jump.emit(float(item.t))

    def pull(self, history) -> None:
        """Take the rows added to a session History since the last call."""
        if history.generation != self._generation:   # a new stream cleared it
            self.model.reset()
            self._seen = 0
            self._generation = history.generation
        new, self._seen = history.since(self._seen)
        if new:
            self.model.append(new)
            if self.follow.isChecked():
                self.table.scrollToBottom()

    def reset(self) -> None:
        """Forget everything (another session): the next pull starts over."""
        self.model.reset()
        self._seen = 0
        self._generation = -1


class UartLogPane(_Pane):
    """The DUT's serial log, with the level and the rules each line matched."""

    capture_changed = Signal(bool)
    baud_changed = Signal(int)
    rules_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.capture = QCheckBox("Capture")
        self.capture.setToolTip("Read the DUT's serial log on the Teensy's pin 0 (DUT TX)")
        self.baud = QComboBox()
        for b in BAUDS:
            self.baud.addItem(f"{b} baud", b)
        self.baud.setCurrentIndex(BAUDS.index(115200))
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter (text or regex)")
        self.filter.setClearButtonEnabled(True)
        self.only_hits = QCheckBox("Rule matches only")
        self.rules_btn = QPushButton("Rules && markers…")
        for w in (self.capture, self.baud):
            self.bar.addWidget(w)
        self.bar.addWidget(self.filter, 1)
        for w in (self.only_hits, self.follow, self.rules_btn):
            self.bar.addWidget(w)

        def cell(e, c):
            if c == 0:
                return fmt_t(e.t)
            if c == 1:
                return e.level
            if c == 2:
                return e.message or e.text
            return "  ".join(f"◆ {h.rule}" for h in e.hits)

        def style(e, c, role):
            if role == Qt.ForegroundRole:
                if c == 1:
                    return QColor(LEVEL_COLORS.get(e.level, theme.MUTED))
                if c == 3:
                    return QColor(RULE_COLOR)
                if c == 0:
                    return QColor(theme.MUTED)
            if role == Qt.BackgroundRole and e.hits:
                return QColor(HIT_BG)
            if role == Qt.ToolTipRole and c in (2, 3) and e.hits:
                return "\n".join(f"{h.rule}: {h.detail}" for h in e.hits)
            return None

        self.model = RowsModel(["Time (s)", "Level", "Line", "Rule"], cell, style)
        self.proxy = PredicateProxy()
        t = _table(self.model, self.proxy)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self._finish(t, "Click a line to show it on the plot. Lines matching a UART rule "
                        "become events: the UART lane, a dashed line on the plot, the Events list.")

        self.capture.toggled.connect(self.capture_changed)
        self.baud.currentIndexChanged.connect(lambda _: self.baud_changed.emit(self.baud.currentData()))
        self.rules_btn.clicked.connect(self.rules_requested)
        self.filter.textChanged.connect(self._refilter)
        self.only_hits.toggled.connect(self._refilter)

    def _refilter(self) -> None:
        import re
        text = self.filter.text()
        try:
            rx = re.compile(text, re.IGNORECASE) if text else None
            self.filter.setStyleSheet("")
        except re.error:
            rx = None
            self.filter.setStyleSheet(f"color: {theme.RED};")
        hits_only = self.only_hits.isChecked()
        if rx is None and not hits_only:
            self.proxy.set_accept(None)
        else:
            self.proxy.set_accept(lambda e: (not hits_only or bool(e.hits)) and
                                  (rx is None or rx.search(e.text) is not None))

    def show_device(self, on: bool | None, baud: int | None) -> None:
        """Reflect the device's settings without sending them back."""
        for w in (self.capture, self.baud):
            w.blockSignals(True)
        self.capture.setEnabled(on is not None)
        self.baud.setEnabled(on is not None)
        self.capture.setChecked(bool(on))
        if baud:
            i = self.baud.findData(baud)
            if i < 0:
                self.baud.addItem(f"{baud} baud", baud)
                i = self.baud.count() - 1
            self.baud.setCurrentIndex(i)
        for w in (self.capture, self.baud):
            w.blockSignals(False)


EVENT_KINDS = ("All", "Rule", "Marker", "Range", "Power", "Fault", "LTC4150", "Stream", "Device")


class EventsPane(_Pane):
    """Everything that happened, in time order: rule matches, marker edges,
    range switches, DUT power and faults, LTC4150 ticks."""

    def __init__(self) -> None:
        super().__init__()
        self.kind = QComboBox()
        for k in EVENT_KINDS:
            self.kind.addItem("All events" if k == "All" else k, k)
        self.bar.addWidget(QLabel("Show"))
        self.bar.addWidget(self.kind)
        self.bar.addStretch(1)
        self.bar.addWidget(self.follow)

        def cell(e, c):
            return (fmt_t(e.t), e.kind, e.text)[c]

        def style(e, c, role):
            if role == Qt.ForegroundRole:
                if c == 1:
                    return QColor(KIND_COLORS.get(e.kind, theme.MUTED))
                if c == 0:
                    return QColor(theme.MUTED)
            return None

        self.model = RowsModel(["Time (s)", "Kind", "Detail"], cell, style)
        self.proxy = PredicateProxy()
        t = _table(self.model, self.proxy)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        self._finish(t, "Click an event to show it on the plot.")
        self.kind.currentIndexChanged.connect(self._refilter)

    def _refilter(self) -> None:
        k = self.kind.currentData()
        self.proxy.set_accept(None if k == "All" else (lambda e: e.kind == k))


class BottomTabs(QTabWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("bottomTabs")
        self.uart = UartLogPane()
        self.events = EventsPane()
        self.app_log = QPlainTextEdit()
        self.app_log.setReadOnly(True)
        self.app_log.setMaximumBlockCount(500)
        self.states = StatesPane()
        self.addTab(self.uart, "UART log")
        self.addTab(self.events, "Events")
        self.addTab(self.states, "States")
        self.addTab(self.app_log, "App log")

    def append_app_log(self, text: str, wall_time: float | None = None) -> None:
        stamp = time.strftime("%H:%M:%S", time.localtime(wall_time or time.time()))
        self.app_log.appendPlainText(f"{stamp}  {text}")


class StatesPane(QWidget):
    """Time, current and charge per power state, for the span on screen."""

    edit_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.setSpacing(6)
        bar = QHBoxLayout()
        self.title = QLabel("")
        self.title.setObjectName("hint")
        self.edit_btn = QPushButton("Edit states…")
        self.edit_btn.clicked.connect(self.edit_requested)
        bar.addWidget(self.title, 1)
        bar.addWidget(self.edit_btn)
        lay.addLayout(bar)
        from PySide6.QtWidgets import QTableWidget
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["State", "Time", "% of time", "Average", "Charge", "% of charge", "Count"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        lay.addWidget(self.table, 1)
        hint = QLabel("States are tried top to bottom; a stretch shorter than a state's minimum "
                      "duration falls through to the next. Computed from the fused trace.")
        hint.setObjectName("hint")
        lay.addWidget(hint)

    def show_rows(self, rows, span_s: float) -> None:
        from PySide6.QtWidgets import QTableWidgetItem

        from .main_window import fmt_current

        def fmt_t(s):
            return f"{s * 1e3:.1f} ms" if s < 1 else f"{s:.2f} s"

        def fmt_q(c):
            mah = c / 3.6
            return f"{mah * 1e3:.2f} µAh" if abs(mah) < 0.01 else f"{mah:.4g} mAh"

        self.title.setText(f"STATES OVER THE {fmt_t(span_s).upper()} ON SCREEN")
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            vals = [row.name, fmt_t(row.seconds), f"{row.fraction * 100:.1f}%",
                    fmt_current(row.mean_A) if row.count else "—", fmt_q(row.charge_C),
                    f"{row.charge_fraction * 100:.1f}%", str(row.count)]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                if c == 0:
                    item.setForeground(QColor(row.color))
                else:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, item)
