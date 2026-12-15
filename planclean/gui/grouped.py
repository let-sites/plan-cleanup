"""Lists split into groups (one per elevation) under headers with a little arrow that folds the group away."""
from __future__ import annotations
from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QListWidget, QListWidgetItem

HEAD_ROLE = Qt.UserRole + 7        # a header row carries its group's name here


def make_header(text, folded, sub=False):
    """A header row: '▾ ELEVATION A' (open) or '▸ ELEVATION A' (folded). sub: a smaller, unfoldable one (Plans, Options)."""
    h = QListWidgetItem(text.upper() if sub else f'{"▸" if folded else "▾"}  {text}')
    h.setFlags(Qt.ItemIsEnabled); h.setSizeHint(QSize(160, 22 if sub else 26))
    f = h.font(); f.setBold(True)
    if sub: f.setPointSizeF(max(8.0, f.pointSizeF() - 2.5))
    h.setFont(f); h.setForeground(QColor('#9aa5af' if sub else '#4f5b66'))
    if not sub: h.setData(HEAD_ROLE, text)
    return h


def fold_rows(lst, folded):
    """Hide the rows under each folded header (up to the next header of the same kind)."""
    hidden = False
    for r in range(lst.count()):
        it = lst.item(r) if not isinstance(lst, SheetList) else QListWidget.item(lst, r)
        g = it.data(HEAD_ROLE)
        if g is not None:
            hidden = g in folded
            it.setText(f'{"▸" if hidden else "▾"}  {g}'); lst.setRowHidden(r, False)
        else: lst.setRowHidden(r, hidden)


class SheetList(QListWidget):
    """The Sheets list, grouped by elevation. Everyone else talks to it in sheet numbers (the place in
    the window's sheets), never list rows: currentRow, setCurrentRow, item, row and sheetChanged all use sheet numbers."""
    sheetChanged = Signal(int)

    def __init__(self, *a):
        super().__init__(*a)
        self._rows = []; self._sheet_at = {}; self.folded = set(); self._last = -1
        self.currentRowChanged.connect(self._row_changed)
        self.itemClicked.connect(self._clicked)

    def fill(self, labels, groups):
        """labels: one per sheet. groups: [(name, [sheet numbers])] in order; a single group gets no header."""
        icons = {i: QListWidget.item(self, r).icon() for i, r in enumerate(self._rows) if r < QListWidget.count(self)}
        self.blockSignals(True); self.clear(); self._rows = [0] * len(labels); self._sheet_at = {}; self._last = -1
        heads = len(groups) > 1
        for name, idx in groups:
            if heads: self.addItem(make_header(name, name in self.folded))
            for i in idx:
                it = QListWidgetItem(labels[i]); it.setSizeHint(QSize(160, 34))
                if i in icons and not icons[i].isNull(): it.setIcon(icons[i])
                self.addItem(it); r = QListWidget.count(self) - 1; self._rows[i] = r; self._sheet_at[r] = i
        fold_rows(self, self.folded if heads else set())
        self.blockSignals(False)

    def _row_changed(self, r):
        i = self._sheet_at.get(r, -1)
        if i >= 0: self._last = i; self.sheetChanged.emit(i); return
        if r < 0: return
        # on a header (arrow keys or a click): step on to the next sheet that way, or stay on the sheet you were on
        was = self._rows[self._last] if 0 <= self._last < len(self._rows) else -1
        step = 1 if r > was else -1; k = r + step
        while 0 <= k < QListWidget.count(self) and (k not in self._sheet_at or self.isRowHidden(k)): k += step
        moving = 0 <= k < QListWidget.count(self) and not QListWidget.item(self, r).data(HEAD_ROLE) is None and self._key_move
        self._key_move = False
        if moving: super().setCurrentRow(k); return          # emits again, for that sheet
        self.blockSignals(True); super().setCurrentRow(was); self.blockSignals(False)

    def keyPressEvent(self, e):
        self._key_move = True
        try: super().keyPressEvent(e)
        finally: self._key_move = False

    def _clicked(self, it):
        g = it.data(HEAD_ROLE)
        if g is None: return
        self.folded ^= {g}; fold_rows(self, self.folded)

    def show_sheet(self, i):
        """Open the group a sheet is in (going to a sheet in a folded group)."""
        r = self._rows[i] if 0 <= i < len(self._rows) else -1
        for k in range(r - 1, -1, -1):
            g = QListWidget.item(self, k).data(HEAD_ROLE)
            if g is not None:
                if g in self.folded: self.folded.discard(g); fold_rows(self, self.folded)
                return

    # ---- sheet numbers in, sheet numbers out
    _key_move = False

    def currentRow(self):
        return self._last

    def setCurrentRow(self, i):
        if 0 <= i < len(self._rows):
            self.show_sheet(i); self._last = i; super().setCurrentRow(self._rows[i])
        else: self._last = -1; super().setCurrentRow(-1)

    def item(self, i):
        return QListWidget.item(self, self._rows[i]) if 0 <= i < len(self._rows) else None

    def row(self, it):
        return self._sheet_at.get(super().row(it), -1)

    def sheet_at(self, pos):
        return self._sheet_at.get(self.indexAt(pos).row(), -1)
