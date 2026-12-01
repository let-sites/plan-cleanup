"""A step-by-step tour of the main window: the part each step talks about is lit up, the rest dimmed.

Shown the first time Plan Cleanup opens, and any time from Help > Tutorial."""
from __future__ import annotations
from PySide6.QtCore import Qt, QRect, QPoint, QEvent, QObject
from PySide6.QtGui import QPainter, QColor, QPainterPath
from PySide6.QtWidgets import QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout, QFrame


def steps(w):
    """(title, text, the widget to light up or None, what the example shows) for the main window w."""
    return [
        ('Welcome to Plan Cleanup',
         'Plan Cleanup turns a builder\'s electrical plan into a clean LET plan with our blocks. '
         'This quick tour shows the steps. You can open it again any time from Help ▸ Tutorial.', None, 'start'),
        ('Start a plan',
         'Click <b>File ▸ New plan</b>, drop in the builder\'s PDF and choose the builder. '
         'Every sheet in the PDF shows up here. Pick the electrical sheet.', w.pages, 'start'),
        ('Draw a box',
         'Drag a box around one floor plan or option. Leave out the legend and title block. '
         'To move around, scroll with two fingers or hold the Space bar and drag.', w.view, 'box'),
        ('Clean it up',
         'Check <b>This is</b> and <b>Scale</b> (they\'re usually right on their own), then click '
         '<b>Clean up this area</b>. It takes a few seconds.', w.tabs, 'clean'),
        ('Review',
         'Anything the app wasn\'t sure about is listed under <b>Needs a look</b>. Click each one: '
         '<b>Looks Right</b>, change its type, or delete it. Drag a symbol or note to move it. '
         'Then click <b>Add to Plan</b>.', w.tabs, 'review'),
        ('Every area in one place',
         'Each area you add is listed here. Click one to open it again. Drag them to reorder.', w.items, 'items'),
        ('Export',
         'When every area is in, click <b>Export DWGs</b>. The plan goes onto the master template, ready for CAD.', w.save_btn, 'items'),
        ('Something not right?',
         'Use <b>Help ▸ Report a Problem</b>. It sends the admin a picture of the screen and the sheet you were on, '
         'so it can be fixed for everyone.', None, 'items'),
    ]


class Tour(QWidget):
    """A dimmed layer over the window with a hole over the step's widget, and a card that explains it."""
    def __init__(self, win, on_done=None):
        super().__init__(win); self.win = win; self.on_done = on_done; self.i = 0
        self.setAttribute(Qt.WA_NoSystemBackground); self.setAttribute(Qt.WA_TranslucentBackground)
        self.card = QFrame(self); self.card.setObjectName('tourcard')
        self.card.setStyleSheet('#tourcard{background:white;border:1px solid #c9d3db;border-radius:12px}'
                                'QLabel{background:transparent}')
        v = QVBoxLayout(self.card); v.setContentsMargins(20, 16, 20, 14); v.setSpacing(8)
        self.count = QLabel(''); self.count.setStyleSheet('color:#4a90b8;font-size:12px;font-weight:700;letter-spacing:1px'); v.addWidget(self.count)
        self.title = QLabel(''); self.title.setStyleSheet('font-size:18px;font-weight:700'); v.addWidget(self.title)
        self.text = QLabel(''); self.text.setWordWrap(True); self.text.setStyleSheet('font-size:14px;color:#33414c'); v.addWidget(self.text)
        row = QHBoxLayout(); row.setContentsMargins(0, 6, 0, 0)
        self.skip = QPushButton('Skip Tour'); self.skip.setFlat(True); self.skip.setCursor(Qt.PointingHandCursor)
        self.skip.setStyleSheet('QPushButton{border:none;background:transparent;color:#6b7a86;padding:4px}'); self.skip.clicked.connect(self.finish)
        self.back = QPushButton('Back'); self.back.clicked.connect(lambda: self.go(self.i - 1))
        self.next = QPushButton('Next'); self.next.setProperty('kind', 'primary'); self.next.clicked.connect(lambda: self.go(self.i + 1))
        for b in (self.back, self.next): b.setProperty('round', True); b.setCursor(Qt.PointingHandCursor)
        row.addWidget(self.skip); row.addStretch(); row.addWidget(self.back); row.addWidget(self.next); v.addLayout(row)
        self.card.setFixedWidth(380)
        win.installEventFilter(self)
        self.demo_start()
        self.setGeometry(win.rect()); self.show(); self.raise_(); self.go(0)

    # ---- the example sheet the tour is shown on (made up; assets/example_plan.pdf)
    EX_BOX = (300, 160, 1160, 870)      # the example box around the main plan, page points

    def demo_start(self):
        w = self.win
        self.saved = (w.plan, w.pages.currentRow(), w.tabs.currentIndex())
        from .style import asset
        ex = asset('example_plan.pdf'); self.demo = bool(ex)
        if not ex: return
        w.plan = None; w.load([str(ex)], index=1)
        w.setWindowTitle(w.windowTitle().split(' — ')[0] + ' — Tutorial example')

    def stage(self, k):
        w = self.win
        if not self.demo: return
        from PySide6.QtCore import QRectF
        from PySide6.QtWidgets import QListWidgetItem
        sh = w.sheet
        if k in ('box', 'clean', 'review', 'items') and sh is not None:
            (ax, ay), (bx, by) = sh.to_view(*self.EX_BOX[:2]), sh.to_view(*self.EX_BOX[2:])
            w.view.show_region(QRectF(min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay)))
        elif w.view.region_item is not None: w.view.region_item.setVisible(False)
        w.tabs.setCurrentIndex(2 if k in ('review', 'items') else 0)
        if k == 'clean':
            w.area_lbl.setText('Box drawn. Click <b>Clean up this area</b>.'); w.clean_btn.setEnabled(True)
        else: w.clean_btn.setEnabled(False); w.area_lbl.setText('')
        w.review.clear()
        if k in ('review', 'items'):
            w.summary.setText('14 symbols, 4 room names, 1 note')
            for t in ('Ceiling fan: Turned into a fan from the builder note', 'Switch: Low match (0.72)', 'Note: TO LIGHT ABOVE'):
                w.review.addItem(QListWidgetItem(t))
        w.items.clear()
        if k == 'items':
            for t, head in (('PLANS', True), ('Pg. 2 - Main', False), ('OPTIONS', True), ('Pg. 2 - Opt. Loft', False)):
                it = QListWidgetItem(t)
                if head: it.setFlags(Qt.NoItemFlags)
                w.items.addItem(it)

    def demo_end(self):
        w = self.win
        if not self.demo: return
        plan, row, tab = self.saved
        w.review.clear(); w.items.clear(); w.summary.setText('')
        w.plan = plan
        if plan is not None:
            w.load(plan.files, max(row, 0)); w.fill_items()
        else:
            w.load([]); w.sheet = None
            from PySide6.QtGui import QPixmap
            pm = QPixmap(10, 10); pm.fill(Qt.transparent); w.view.set_sheet(pm)
            w.setWindowTitle(w.windowTitle().split(' — ')[0])
        w.tabs.setCurrentIndex(0); w.update_info()

    def eventFilter(self, obj, e):
        if obj is self.win and e.type() == QEvent.Resize: self.setGeometry(self.win.rect()); self.place()
        return False

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape: self.finish()
        elif e.key() in (Qt.Key_Right, Qt.Key_Return, Qt.Key_Enter): self.go(self.i + 1)
        elif e.key() == Qt.Key_Left: self.go(self.i - 1)

    def go(self, i):
        S = steps(self.win)
        if i >= len(S): self.finish(); return
        self.i = max(0, i); t, txt, self.target, k = S[self.i]
        self.stage(k)
        self.count.setText(f'STEP {self.i + 1} OF {len(S)}' if 0 < self.i < len(S) - 1 else 'TUTORIAL')
        self.title.setText(t); self.text.setText(txt)
        self.back.setVisible(self.i > 0); self.next.setText('Done' if self.i == len(S) - 1 else 'Next')
        self.place(); self.update(); self.setFocus()

    def hole(self):
        w = self.target
        if w is None or not w.isVisible(): return None
        tl = w.mapTo(self.win, QPoint(0, 0))
        return QRect(tl, w.size()).adjusted(-6, -6, 6, 6)

    def place(self):
        lay = self.card.layout(); lay.invalidate(); lay.activate()
        ch = lay.totalHeightForWidth(380) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        self.card.resize(380, ch); cw = 380; W, H = self.width(), self.height()
        r = self.hole()
        if r is None: x, y = (W - cw) // 2, (H - ch) // 2
        elif r.right() + 16 + cw < W: x, y = r.right() + 16, r.top() + 10          # beside it, right
        elif r.left() - 16 - cw > 0: x, y = r.left() - 16 - cw, r.top() + 10       # beside it, left
        else: x, y = r.center().x() - cw // 2, min(r.bottom() + 16, H - ch - 16)  # under it
        x = max(16, min(x, W - cw - 16)); y = max(16, min(y, H - ch - 16))
        self.card.move(x, y)

    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath(); path.addRect(self.rect())
        r = self.hole()
        if r is not None:
            h = QPainterPath(); h.addRoundedRect(r, 10, 10); path = path.subtracted(h)
        p.fillPath(path, QColor(20, 40, 55, 120))
        if r is not None:
            p.setPen(QColor('#4a90b8')); p.drawRoundedRect(r, 10, 10)

    def mousePressEvent(self, e):
        e.accept()                                  # the window underneath waits until the tour is done

    def finish(self):
        self.win.removeEventFilter(self); self.hide(); self.deleteLater()
        try: self.demo_end()
        except Exception: pass
        if self.on_done: self.on_done()
