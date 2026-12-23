"""Auto mode: a whole PDF at once. The drawings on every sheet are found by themselves (planclean.autofind), you look
them over (fix a box, change what it is, untick what you don't want, add one it missed), and the ticked ones are
cleaned one after another in the background and go into the plan, ready for Export DWGs.

Manual mode (drag a box, Clean up this area) is untouched: this is a second way in, beside it.

What was found, and what you changed, is kept in the plan's folder (auto_found.json), so closing the window or the
app loses nothing: Auto mode picks up where it was.
"""
from __future__ import annotations
import difflib, json, multiprocessing as mp, os, queue, re, time, traceback
from pathlib import Path

import pymupdf
from PySide6.QtCore import Qt, QRectF, QPointF, QTimer, Signal
from PySide6.QtGui import QPen, QColor, QBrush, QFont, QPainter, QCursor
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QListWidget, QListWidgetItem,
                               QGraphicsView, QGraphicsScene, QGraphicsRectItem, QGraphicsSimpleTextItem, QSplitter,
                               QWidget, QComboBox, QCheckBox, QMessageBox, QFrame, QScrollArea, QSizePolicy)

from .sources import PdfSheet

# What a found drawing goes in the plan as: (what it's cleaned as, where it goes on the template)
CHOICES = {
    'Floor plan':          ('blank?', 'Electrical plan'),    # blank, unless switches and lights are found on it
    'Electrical plan':     ('plan', 'Electrical plan'),
    'Blank plan':          ('blank', 'Electrical plan'),    # cleaned blank, then the electrical copied onto it
    'Option':              ('option', 'Option'),
    'Exterior elevation':  ('elevation', 'Exterior elevation'),
    'Interior elevation':  ('elevation', 'Interior elevation'),
    'Building section':    ('section', 'Building section'),
    'Let it decide':       ('auto', ''),
}
FROM_KIND = {'floor plan': 'Floor plan', 'electrical plan': 'Electrical plan', 'elevation': 'Exterior elevation',
             'interior elevation': 'Interior elevation',
             'section': 'Building section'}
OPTION_RE = re.compile(r'\bOPT(\.|ION|IONAL)?\b')

FOUND_FILE = 'auto_found.json'
FINDER_VERSION = 7       # sheets found by an older finder are found again (the words already read are kept)


# a plan's title words that only say which plan it is; any other real word names an option (GOURMET KITCHEN)
BASE_WORDS = set("""UNIT UNITS LEVEL LEVELS FLOOR FLOORS PLAN PLANS RCP REFLECTED CEILING ELECTRICAL LIGHTING POWER FIRST SECOND
THIRD FOURTH 1ST 2ND 3RD 4TH MAIN UPPER LOWER BASEMENT GARDEN STANDARD BASE TYPICAL TYP OVERALL ROOF WITH AND THE ALL
FLR FL ELEV ELEVATION UNFINISHED FINISHED CRAWL SPACE""".split())

def elevation_of(title):
    """Which elevation a drawing is drawn for, from its title: 1ST LEVEL FLOOR PLAN - 'A' -> 'A', or ''."""
    t = (title or '').upper()
    m = re.search(r"[-–:]\s*['‘’\"`]\s*([A-Z])\s*['‘’\"`]", t) or re.search(r"\bELEV(?:ATION|\.)?\s+['‘’\"]?([A-H])['‘’\"]?\s*$", t)
    return m.group(1) if m else ''

def level_of(title):
    """Which level a plan is of, the same however it's written: 'crawl', 'basement', '1', '2', '3', 'roof', or ''.
    A unit's name goes with it (townhomes: UNIT A - LEVEL 2 -> 'A2')."""
    t = (title or '').upper()
    u = re.search(r'\bUNIT\s+([A-Z0-9])\b', t); u = u.group(1) if u else ''
    if re.search(r'CRAWL', t): return u + 'crawl'
    if re.search(r'BASEMENT|LOWER\s+LEVEL|GARDEN\s+LEVEL', t): return u + 'basement'
    if re.search(r'ROOF(?!\s*TOP)', t): return u + 'roof'        # a rooftop kitchen is on the level below
    for k, pat in (('1', r'\b(1ST|FIRST|MAIN)\b|LEVEL\s*1\b|\bL1\b'), ('2', r'\b(2ND|SECOND|UPPER)\b|LEVEL\s*2\b|\bL2\b'),
                   ('3', r'\b(3RD|THIRD)\b|LEVEL\s*3\b'), ('4', r'\b(4TH|FOURTH)\b|LEVEL\s*4\b')):
        if re.search(pat, t): return u + k
    return u + ''

def _names_option(title):
    """A plan titled with more than which unit and level it is ('LEVEL 2 GOURMET KITCHEN RCP') is an option.
    Misread bits ('UNITD-LCVCLZRCP') and titles saying STANDARD don't count."""
    t = (title or '').upper()
    if OPTION_RE.search(t): return True
    if re.search(r'\bSTANDARD\b|\bBASE\b', t): return False
    words = re.findall(r'[A-Z]{3,}', re.sub(r'\bUNIT\s+[A-Z]\b', ' ', t))
    real = [w for w in words if w not in BASE_WORDS and re.search(r'[AEIOU]', w) and not re.search(r'N[I1]+T|LEVEL|RCP|LCV|LVL', w)
            and not re.search(r'[^AEIOUY]{4}', w)]
    return len(real) >= 1

def choice_for(d):
    """What a found drawing is, as Auto mode offers it."""
    c = FROM_KIND.get(d.get('kind'), 'Let it decide')
    if c in ('Floor plan', 'Electrical plan') and _names_option(d.get('title')): c = 'Option'
    return c


# ---------------------------------------------------------------- what was found, kept with the plan

class Found:
    """{file: {'pages': {page: {'turn', 'items': [drawing]}}, 'done': bool}} kept in the plan's folder.
    A drawing: {'box', 'title', 'kind', 'choice', 'keep', 'scale', 'state'}; state '' (not cleaned yet), 'queued',
    'cleaning', 'added', 'failed'."""
    def __init__(self, folder):
        self.path = Path(folder) / FOUND_FILE
        try: d = json.loads(self.path.read_text())
        except Exception: d = {}
        self.files = d.get('files', {})
        if self.files and d.get('version') != FINDER_VERSION:
            for v in self.files.values():          # what you changed or already cleaned stays; the rest is found again
                for i in [i for i, p in v['pages'].items()
                          if not any(x.get('user') or x.get('state') in ('added', 'queued', 'cleaning') for x in p['items'])]:
                    del v['pages'][i]
                v['done'] = False

    def save(self):
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps({'version': FINDER_VERSION, 'files': self.files, 'open': bool(getattr(self, 'open', False))},
                                  indent=1)); os.replace(tmp, self.path)

    def file(self, f):
        return self.files.setdefault(f, {'pages': {}, 'done': False})

    def page(self, f, i):
        return self.file(f)['pages'].get(str(i))

    def set_page(self, f, i, r):
        items = []
        for d in r['drawings']:
            items.append({'box': [round(v, 2) for v in d['box']], 'title': d['title'], 'kind': d['kind'],
                          'choice': choice_for(d), 'keep': bool(d['keep']), 'scale': d.get('scale', 0), 'state': ''})
        # a sheet of interior elevations: its few other drawings ('LEVEL 2 PWDR', 'LEVEL 1 OPT. BATH 3') are too
        ie = sum(1 for d in items if d['kind'] == 'interior elevation')
        if items and ie >= 0.6 * len(items):
            for d in items:
                if d['kind'] in ('floor plan', 'unknown'): d['choice'] = 'Interior elevation'; d['keep'] = True
        self.file(f)['pages'][str(i)] = {'turn': r.get('turn', 0), 'items': items, 'cover': bool(r.get('cover'))}

    def all_items(self):
        for f, v in self.files.items():
            for i, p in v['pages'].items():
                for d in p['items']: yield f, int(i), d


# ---------------------------------------------------------------- finding, in its own process

def _find_worker(jobs, cache_dir, q):
    """jobs: [(pdf path, [page indexes])]. Puts ('page', path, i, result), ('progress', text), ('file_done', path),
    ('done', None) or ('failed', traceback)."""
    try:
        from planclean import autofind
        os.makedirs(cache_dir, exist_ok=True)
        for path, pages in jobs:
            n = len(pymupdf.open(path))
            for r in autofind.find_in_pdf(path, pages, cache_dir=cache_dir):
                q.put(('page', path, r['page'], {'drawings': r['drawings'], 'turn': r['turn'], 'cover': r.get('cover', False)}))
                q.put(('progress', f'{Path(path).stem}: sheet {r["page"] + 1} of {n} read', None, None))
            q.put(('file_done', path, None, None))
        q.put(('done', None, None, None))
    except Exception:
        q.put(('failed', traceback.format_exc(), None, None))


class FindJob:
    def __init__(self, jobs, cache_dir):
        ctx = mp.get_context('spawn'); self.q = ctx.Queue()
        self.proc = ctx.Process(target=_find_worker, args=(jobs, cache_dir, self.q), daemon=True)
        self.finished = False

    def start(self): self.proc.start()

    def poll(self):
        out = []
        while True:
            try: m = self.q.get_nowait()
            except queue.Empty: break
            out.append(m)
            if m[0] in ('done', 'failed'): self.finished = True
        if not self.finished and not self.proc.is_alive():
            try: m = self.q.get(timeout=0.5); out.append(m); self.finished = m[0] in ('done', 'failed')
            except queue.Empty: pass
            if not self.finished:
                self.finished = True; out.append(('failed', f'Finding stopped unexpectedly (exit code {self.proc.exitcode}).', None, None))
        return out

    def cancel(self):
        if self.proc.is_alive(): self.proc.terminate(); self.proc.join(2)
        self.finished = True


# ---------------------------------------------------------------- a box you can move, resize and pick

KEEP_PEN = QColor('#2f7fb0'); SKIP_PEN = QColor('#9a9a9a'); DONE_PEN = QColor('#3c9a5f'); FAIL_PEN = QColor('#c0392b')
EDGE = 7          # px on screen: how close to an edge grabs it for resizing


class BoxItem(QGraphicsRectItem):
    def __init__(self, rect, d, on_change, on_pick):
        super().__init__(rect)
        self.d = d; self.on_change = on_change; self.on_pick = on_pick
        self.setFlags(QGraphicsRectItem.ItemIsSelectable | QGraphicsRectItem.ItemIsFocusable)
        self.setAcceptHoverEvents(True); self.setZValue(5)
        self.label = QGraphicsSimpleTextItem('', self); self.label.setFont(QFont('Arial', 11, QFont.Bold))
        self.label.setFlag(QGraphicsSimpleTextItem.ItemIgnoresTransformations); self.label.setZValue(6)
        self._grab = None
        self.restyle()

    def restyle(self):
        d = self.d
        st = d.get('state', '')
        c = DONE_PEN if st == 'added' else FAIL_PEN if st == 'failed' else KEEP_PEN if d['keep'] else SKIP_PEN
        pen = QPen(c, 3.5 if self.isSelected() else 2.2); pen.setCosmetic(True)
        if not d['keep'] and st != 'added': pen.setStyle(Qt.DashLine)
        self.setPen(pen)
        a = 40 if self.isSelected() else 18
        self.setBrush(QBrush(QColor(c.red(), c.green(), c.blue(), a if (d['keep'] or st == 'added') else 8)))
        mark = '✓ ' if st == 'added' else '⚠ ' if st == 'failed' else '' if d['keep'] else '✗ '
        if d['keep'] or st: self.label.setText(f'{mark}{d["choice"]}: {d.get("title") or "(no title)"}'[:48])
        else: self.label.setText('✗ skip')
        self.label.setBrush(c.darker(130)); self.place_label()

    def place_label(self):
        """The label at the box's top left corner as it's seen (a sheet shown turned upright turns the box too)."""
        r = self.rect(); corners = [r.topLeft(), r.topRight(), r.bottomLeft(), r.bottomRight()]
        v = self.scene().views()[0] if self.scene() and self.scene().views() else None
        if v is None: self.label.setPos(r.topLeft()); return
        self.label.setPos(min(corners, key=lambda p: (lambda q: q.x() + q.y())(v.mapFromScene(p))))

    def itemChange(self, change, value):
        if change == QGraphicsRectItem.ItemSelectedHasChanged:
            self.restyle()
            if value: self.on_pick(self)
        return super().itemChange(change, value)

    def _edges(self, pos):
        """Which edges the point is near: a string of l, r, t, b."""
        v = self.scene().views()[0] if self.scene() and self.scene().views() else None
        k = EDGE / max(1e-6, (v.transform().m11() ** 2 + v.transform().m12() ** 2) ** 0.5) if v else EDGE
        r = self.rect(); e = ''
        if abs(pos.x() - r.left()) < k: e += 'l'
        elif abs(pos.x() - r.right()) < k: e += 'r'
        if abs(pos.y() - r.top()) < k: e += 't'
        elif abs(pos.y() - r.bottom()) < k: e += 'b'
        return e

    def hoverMoveEvent(self, e):
        ed = self._edges(e.pos())
        self.setCursor(Qt.SizeFDiagCursor if ed in ('lt', 'rb') else Qt.SizeBDiagCursor if ed in ('rt', 'lb')
                       else Qt.SizeHorCursor if ed in ('l', 'r') else Qt.SizeVerCursor if ed in ('t', 'b') else Qt.SizeAllCursor)

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton: return super().mousePressEvent(e)
        self.scene().clearSelection(); self.setSelected(True)
        self._grab = (self._edges(e.pos()) or 'move', e.scenePos(), QRectF(self.rect()))
        e.accept()

    def mouseMoveEvent(self, e):
        if not self._grab: return
        how, p0, r0 = self._grab; dx = e.scenePos().x() - p0.x(); dy = e.scenePos().y() - p0.y()
        r = QRectF(r0)
        if how == 'move': r.translate(dx, dy)
        else:
            if 'l' in how: r.setLeft(min(r0.left() + dx, r0.right() - 10))
            if 'r' in how: r.setRight(max(r0.right() + dx, r0.left() + 10))
            if 't' in how: r.setTop(min(r0.top() + dy, r0.bottom() - 10))
            if 'b' in how: r.setBottom(max(r0.bottom() + dy, r0.top() + 10))
        self.setRect(r); self.place_label()

    def mouseReleaseEvent(self, e):
        if self._grab and self.rect() != self._grab[2]: self.on_change(self)
        self._grab = None


class SheetBoxes(QGraphicsView):
    """A sheet with its found boxes. Scroll or pinch to zoom, drag the paper to move around; in Add mode, drag a new box."""
    boxDrawn = Signal(QRectF)

    def __init__(self):
        super().__init__()
        self.scene_ = QGraphicsScene(self); self.setScene(self.scene_)
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.ScrollHandDrag); self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QColor('#e9e9e9')); self.adding = False; self._start = None; self._band = None

    def set_adding(self, on):
        self.adding = on
        self.setDragMode(QGraphicsView.NoDrag if on else QGraphicsView.ScrollHandDrag)
        self.viewport().setCursor(Qt.CrossCursor if on else Qt.OpenHandCursor)

    def wheelEvent(self, e):
        f = 1.0015 ** e.angleDelta().y(); self.scale(f, f)

    def fit(self):
        if self.scene_.items(): self.fitInView(self.scene_.itemsBoundingRect(), Qt.KeepAspectRatio)

    def mousePressEvent(self, e):
        if self.adding and e.button() == Qt.LeftButton:
            self._start = self.mapToScene(e.position().toPoint())
            pen = QPen(KEEP_PEN, 2, Qt.DashLine); pen.setCosmetic(True)
            self._band = self.scene_.addRect(QRectF(self._start, self._start), pen); self._band.setZValue(9); return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._band is not None:
            self._band.setRect(QRectF(self._start, self.mapToScene(e.position().toPoint())).normalized()); return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._band is not None:
            r = self._band.rect(); self.scene_.removeItem(self._band); self._band = None; self.set_adding(False)
            if r.width() > 10 and r.height() > 10: self.boxDrawn.emit(r)
            return
        super().mouseReleaseEvent(e)


# ---------------------------------------------------------------- small helpers

def res_kind(it):
    return 'elevation' if it.area_type in ('Exterior elevation', 'Interior elevation', 'Building section') else 'plan'


class quiet:
    """While Auto mode fills a drawing in by itself: the main window's message boxes and questions are answered
    with their default and not shown."""
    def __init__(self, main): self.main = main

    def __enter__(self):
        from planclean.gui import main as M
        self.M = M; self.saved = (M.QMessageBox, M.QInputDialog)
        class Box:
            Yes, No, Cancel, Ok = QMessageBox.Yes, QMessageBox.No, QMessageBox.Cancel, QMessageBox.Ok
            @staticmethod
            def information(*a, **k): return QMessageBox.Ok
            warning = critical = information
            @staticmethod
            def question(*a, **k): return QMessageBox.No
        class Ask:
            @staticmethod
            def getItem(*a, **k): return '', False
            @staticmethod
            def getText(*a, **k): return '', False
        M.QMessageBox, M.QInputDialog = Box, Ask
        return self

    def __exit__(self, *exc):
        self.M.QMessageBox, self.M.QInputDialog = self.saved
        return False


def notify(main, title, text):
    """Done: a notification (and the Dock icon bounces) when the app isn't the one in front."""
    try:
        QApplication.alert(main, 0)
        import sys
        if sys.platform == 'darwin':
            # the Mac shows nothing for Qt's tray messages from an app run by Python: Notification Center, by AppleScript
            import subprocess
            q = lambda v: '"' + str(v).replace('\\', '\\\\').replace('"', '\\"') + '"'
            subprocess.Popen(['osascript', '-e', f'display notification {q(text)} with title {q("Plan Cleanup")} '
                              f'subtitle {q(title)} sound name "Glass"'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            # a sound as well, which plays even when notifications aren't allowed
            subprocess.Popen(['afplay', '/System/Library/Sounds/Glass.aiff'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        from PySide6.QtWidgets import QSystemTrayIcon
        if QSystemTrayIcon.isSystemTrayAvailable():
            tray = getattr(main, '_tray', None)
            if tray is None:
                tray = QSystemTrayIcon(main.windowIcon() if not main.windowIcon().isNull() else QApplication.windowIcon(), main)
                main._tray = tray
            tray.show(); tray.showMessage(title, text, QSystemTrayIcon.Information, 8000)
        QApplication.beep()
    except Exception:
        pass


# ---------------------------------------------------------------- the review window

class AutoReview(QDialog):
    """Every sheet with the drawings found on it. Tick, change, fix and add boxes; then Clean the ticked ones."""

    def __init__(self, main, files):
        super().__init__(main)
        self.main = main; self.plan = main.plan; self.files = files
        self.setWindowTitle(f'Auto mode: {self.plan.name}')
        self.found = Found(self.plan.folder)
        self.docs = {f: pymupdf.open(f) for f in files}
        self.sheets = [(f, i) for f in files for i in range(len(self.docs[f]))]
        self.job = None; self.cur = None; self.boxes = []; self._sheet = None; self._fit_next = True
        self._build()
        self._fill_pages()
        self.pages.setCurrentRow(0)
        self.timer = QTimer(self); self.timer.timeout.connect(self._tick); self.timer.start(300)
        self._start_finding()

    # layout
    def _build(self):
        v = QVBoxLayout(self)
        # while the sheets are being read: a progress bar only (the review opens when they're all read)
        from PySide6.QtWidgets import QStackedWidget, QProgressBar
        self.stack = QStackedWidget(); v.addWidget(self.stack, 1)
        wait = QWidget(); wv = QVBoxLayout(wait); wv.addStretch(2)
        self.wait_lbl = QLabel('<b>Finding the drawings on every sheet…</b>'); self.wait_lbl.setAlignment(Qt.AlignCenter)
        self.wait_lbl.setStyleSheet('font-size:18px'); wv.addWidget(self.wait_lbl)
        self.bar = QProgressBar(); self.bar.setFixedWidth(520); self.bar.setTextVisible(True)
        r_ = QHBoxLayout(); r_.addStretch(); r_.addWidget(self.bar); r_.addStretch(); wv.addLayout(r_)
        self.wait_sub = QLabel(''); self.wait_sub.setAlignment(Qt.AlignCenter); self.wait_sub.setWordWrap(True)
        self.wait_sub.setStyleSheet('font-size:13px;color:#555'); wv.addWidget(self.wait_sub)
        self.wait_cancel = QPushButton('Cancel'); self.wait_cancel.clicked.connect(self._cancel_wait)
        r2 = QHBoxLayout(); r2.addStretch(); r2.addWidget(self.wait_cancel); r2.addStretch(); wv.addLayout(r2); wv.addStretch(3)
        self.stack.addWidget(wait)
        sp = QSplitter(Qt.Horizontal); self.stack.addWidget(sp)
        self.pages = QListWidget(); self.pages.setMinimumWidth(210); self.pages.currentRowChanged.connect(self._show_page); sp.addWidget(self.pages)
        self.view = SheetBoxes(); self.view.boxDrawn.connect(self._add_box); sp.addWidget(self.view)
        side = QWidget(); sv = QVBoxLayout(side); sv.setContentsMargins(6, 0, 0, 0); sp.addWidget(side)
        self.sheet_lbl = QLabel(''); self.sheet_lbl.setWordWrap(True); self.sheet_lbl.setStyleSheet('font-size:13px'); sv.addWidget(self.sheet_lbl)
        self.list = QScrollArea(); self.list.setWidgetResizable(True); self.list.setFrameShape(QFrame.NoFrame)
        self.list_w = QWidget(); self.list_v = QVBoxLayout(self.list_w); self.list_v.setContentsMargins(0, 0, 0, 0); self.list_v.addStretch(1)
        self.list.setWidget(self.list_w); sv.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.add_btn = QPushButton('+ Add a box'); self.add_btn.setToolTip('Then drag a box round a drawing it missed')
        self.add_btn.clicked.connect(lambda: self.view.set_adding(True)); row.addWidget(self.add_btn)
        self.del_btn = QPushButton('Delete box'); self.del_btn.clicked.connect(self._delete_selected); row.addWidget(self.del_btn)
        sv.addLayout(row)
        self.redo_btn = QPushButton('Find this sheet again'); self.redo_btn.setToolTip('Throw away this sheet\'s boxes and find them again')
        self.redo_btn.clicked.connect(self._refind_sheet); sv.addWidget(self.redo_btn)
        sp.setSizes([220, 1000, 340])
        bot = QHBoxLayout()
        self.status = QLabel(''); self.status.setStyleSheet('font-size:13px'); bot.addWidget(self.status, 1)
        self.close_btn = QPushButton('Back to manual mode'); self.close_btn.setToolTip('Everything here is kept: Auto mode opens where you left it')
        self.close_btn.clicked.connect(self.close); bot.addWidget(self.close_btn)
        self.clean_btn = QPushButton('Clean'); self.clean_btn.setProperty('kind', 'primary'); self.clean_btn.setMinimumHeight(38)
        self.clean_btn.clicked.connect(self._clean); bot.addWidget(self.clean_btn)
        v.addLayout(bot)
        self.resize(1500, 950)
        from PySide6.QtGui import QShortcut, QKeySequence
        QShortcut(QKeySequence.Delete, self, self._delete_selected); QShortcut(QKeySequence(Qt.Key_Backspace), self, self._delete_selected)

    # sheets list
    def _page_text(self, f, i):
        many = len(self.files) > 1
        name = f'{Path(f).stem} · Page {i + 1}' if many else f'Page {i + 1}'
        p = self.found.page(f, i)
        if p is None: return f'{name}   …'
        if p.get('cover') and not p['items']: return f'{name}   cover sheet'
        n = sum(1 for d in p['items'] if d['keep'])
        done = sum(1 for d in p['items'] if d.get('state') == 'added')
        return f'{name}   ' + (f'{n} to clean' if n else 'nothing to clean') + (f', {done} ✓' if done else '')

    def _fill_pages(self):
        keep = self.pages.currentRow()
        self.pages.blockSignals(True); self.pages.clear()
        for f, i in self.sheets: self.pages.addItem(QListWidgetItem(self._page_text(f, i)))
        self.pages.blockSignals(False)
        if keep >= 0: self.pages.setCurrentRow(keep)

    def _update_page_row(self, f, i):
        k = self.sheets.index((f, i)); self.pages.item(k).setText(self._page_text(f, i))

    # one sheet
    def _show_page(self, k):
        if k < 0: return
        f, i = self.sheets[k]; self.cur = (f, i)
        sh = PdfSheet(self.docs[f], i); self._sheet = sh
        self.view.scene_.clear(); self.boxes = []
        pm = self.view.scene_.addPixmap(sh.pixmap()); pm.setZValue(0)
        self.view.setSceneRect(pm.boundingRect()); self._turned = None
        self._draw_boxes()
        self.view.fit()

    def _rect_of(self, box):
        (ax, ay), (bx, by) = self._sheet.to_view(box[0], box[1]), self._sheet.to_view(box[2], box[3])
        return QRectF(min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay))

    def _draw_boxes(self):
        for b in self.boxes: self.view.scene_.removeItem(b)
        self.boxes = []
        f, i = self.cur; p = self.found.page(f, i)
        turn = (p or {}).get('turn', 0) or 0
        if turn != getattr(self, '_turned', None):          # a sheet drawn sideways: shown the way its words read
            self.view.resetTransform(); self.view.rotate(turn); self._turned = turn; self.view.fit()
        if p is not None:
            for d in p['items']:
                b = BoxItem(self._rect_of(d['box']), d, self._box_moved, self._box_picked); self.view.scene_.addItem(b); self.boxes.append(b)
                b.place_label()
        self._fill_side()

    def _fill_side(self, picked=None):
        while self.list_v.count() > 1:
            w = self.list_v.takeAt(0).widget()
            if w: w.deleteLater()
        f, i = self.cur; p = self.found.page(f, i)
        if p is None:
            self.sheet_lbl.setText('<i>Still reading this sheet…</i>'); return
        if p.get('cover'):
            self.sheet_lbl.setText('<b>Cover sheet</b>: nothing to clean.'); return
        n = len(p['items'])
        self.sheet_lbl.setText(f'<b>{n} drawing{"s" if n != 1 else ""}</b>' if n else
                               '<b>No drawings found.</b>')
        for b in self.boxes:
            d = b.d
            card = QFrame(); card.setFrameShape(QFrame.StyledPanel)
            sel = b.isSelected()
            card.setStyleSheet('QFrame{border:2px solid %s;border-radius:6px;background:%s}' %
                               ('#2f7fb0' if sel else '#d5dde3', '#f2f8fc' if sel else 'white'))
            cv = QVBoxLayout(card); cv.setContentsMargins(8, 6, 8, 6)
            t = QLabel(d.get('title') or '(no title)'); t.setWordWrap(True); t.setStyleSheet('border:none;font-weight:600')
            cv.addWidget(t)
            r = QHBoxLayout()
            if d.get('state') == 'added':
                lab = QLabel(f'✓ In the plan as {d["choice"]}'); lab.setStyleSheet('border:none;color:#2e7d4c'); r.addWidget(lab)
            else:
                cb = QCheckBox('Clean'); cb.setChecked(d['keep']); cb.setStyleSheet('border:none')
                cb.toggled.connect(lambda on, b=b: self._set_keep(b, on)); r.addWidget(cb)
                combo = QComboBox(); combo.addItems(list(CHOICES)); combo.setCurrentText(d['choice'])
                combo.currentTextChanged.connect(lambda c, b=b: self._set_choice(b, c)); r.addWidget(combo, 1)
            cv.addLayout(r)
            extra = []
            if d.get('state') == 'failed': extra.append('⚠ Cleaning it failed last time.')
            if not d['keep'] and d.get('state') != 'added' and not d.get('user'):
                extra.append(f'Read as a {d["kind"]}, so skipped.' if d.get('kind') not in (None, '', 'unknown', 'floor plan')
                             else 'Skipped: this set has electrical plans, and this sheet has none.')
            if extra:
                e = QLabel(' '.join(extra)); e.setWordWrap(True); e.setStyleSheet('border:none;color:#777;font-size:12px'); cv.addWidget(e)
            card.mousePressEvent = lambda ev, b=b: (self.view.scene_.clearSelection(), b.setSelected(True), self.view.centerOn(b))
            self.list_v.insertWidget(self.list_v.count() - 1, card)

    def _box_picked(self, b):
        QTimer.singleShot(0, self._fill_side)

    def _box_moved(self, b):
        b.d['box'] = [round(v, 2) for v in self._sheet.region_from_view(b.rect())]
        if b.d.get('state') == 'added': b.d['state'] = ''          # moved after cleaning: clean it again
        self._changed()

    def _set_keep(self, b, on):
        b.d['keep'] = on; b.d['user'] = True; b.restyle(); self._changed(); self._fill_side()

    def _set_choice(self, b, c):
        b.d['choice'] = c; b.d['keep'] = True; b.d['user'] = True; b.restyle(); self._changed(); self._fill_side()

    def _add_box(self, r):
        f, i = self.cur; p = self.found.page(f, i)
        if p is None: p = self.found.file(f)['pages'].setdefault(str(i), {'turn': 0, 'items': []})
        d = {'box': [round(v, 2) for v in self._sheet.region_from_view(r)], 'title': '', 'kind': 'unknown',
             'choice': 'Let it decide', 'keep': True, 'scale': 0, 'state': '', 'user': True}
        p['items'].append(d); self._changed(); self._draw_boxes()
        for b in self.boxes:
            if b.d is d: b.setSelected(True)

    def _delete_selected(self):
        sel = [b for b in self.boxes if b.isSelected()]
        if not sel or self.cur is None: return
        f, i = self.cur; p = self.found.page(f, i)
        for b in sel: p['items'].remove(b.d)
        self._changed(); self._draw_boxes()

    def _refind_sheet(self):
        if self.cur is None: return
        f, i = self.cur
        self.found.file(f)['pages'].pop(str(i), None); self.found.file(f)['done'] = False; self._changed(); self._draw_boxes()
        import hashlib            # read afresh, which way up included (not from the words kept from last time)
        (Path(self.plan.folder) / 'autofind_cache' / (hashlib.md5(f.encode()).hexdigest()[:8] + f'_{i}.pkl')).unlink(missing_ok=True)
        if self.job and not self.job.finished: self.job.cancel()
        self._start_finding(first=(f, i))

    def _changed(self):
        self.found.save()
        if self.cur: self._update_page_row(*self.cur)
        self._update_status()

    # finding
    def _start_finding(self, first=None):
        todo = []
        for f in self.files:
            missing = [i for i in range(len(self.docs[f])) if self.found.page(f, i) is None]
            if first and first[0] == f and first[1] in missing: missing.remove(first[1]); missing.insert(0, first[1])
            if missing: todo.append((f, missing))
        if not todo:
            self.job = None
            for f in self.files: self._settle_floor_plans(f)
            self.found.save(); self._update_status(); return
        self._t0 = time.time(); self._read0 = self._read_count()
        cache = str(Path(self.plan.folder) / 'autofind_cache')
        self.job = FindJob(todo, cache); self.job.start(); self._finding = 'Starting'
        self._update_status()

    def _tick(self):
        if self.job is not None and not self.job.finished:
            for kind, a, b, c in self.job.poll():
                if kind == 'page':
                    self.found.set_page(a, b, c); self.found.save(); self._update_page_row(a, b)
                    if self.cur == (a, b): self._draw_boxes()
                elif kind == 'progress': self._finding = a
                elif kind == 'file_done':
                    self.found.file(a)['done'] = True; self._settle_floor_plans(a); self.found.save()
                elif kind == 'failed':
                    QMessageBox.warning(self, 'Auto mode', 'Finding the drawings stopped:\n\n' + str(a)[-1500:])
            if self.job.finished:
                self.job = None
                if self._read_count() == len(self.sheets):
                    notify(self.main, 'Auto mode: sheets read', f'Every sheet of {self.plan.name} is read. Look over the boxes, then Clean.')
        self._update_status()

    def _settle_floor_plans(self, f):
        """A set with electrical plans: its floor plans are the same levels without the electrical, so they're skipped
        (options on them too: a blank option isn't needed). Except a floor plan drawn for one elevation ('1ST LEVEL
        FLOOR PLAN - 'B'') whose level has no electrical plan of its own for that elevation: it's cleaned as a blank
        plan and the level's electrical (drawn once for every elevation) is copied onto it.
        On an electrical sheet everything stays ticked, and anything you ticked yourself stays ticked."""
        pages = self.found.file(f)['pages']
        elec = {i for i, p in pages.items() if any(d['kind'] == 'electrical plan' for d in p['items'])}
        if not elec: return
        own, every = {}, {}                  # (level, elevation) -> its electrical plan; level -> one for every elevation
        for i, p in pages.items():
            for j, d in enumerate(p['items']):
                if d['choice'] != 'Electrical plan' or _names_option(d.get('title')): continue
                lv, ev = level_of(d.get('title')), elevation_of(d.get('title'))
                if not lv: continue
                if ev: own.setdefault((lv, ev), (i, j))
                else: every.setdefault(lv, (i, j))
        for i, p in pages.items():
            if i in elec: continue
            plans = any(d['choice'] in ('Floor plan', 'Option', 'Electrical plan', 'Blank plan') for d in p['items'])
            for d in p['items']:
                if d.get('user') or d.get('state') == 'added': continue
                lv, ev = level_of(d.get('title')), elevation_of(d.get('title'))
                if d['choice'] in ('Floor plan', 'Blank plan') and lv and ev and (lv, ev) not in own and lv in every:
                    d['choice'] = 'Blank plan'; d['keep'] = True; d['copy_from'] = list(every[lv]); continue
                # (cabinet elevations drawn beside the floor plans go with those plans' options)
                if d['choice'] in ('Floor plan', 'Blank plan', 'Option', 'Let it decide') or (plans and d['choice'] == 'Interior elevation'):
                    d['keep'] = False
        if self.cur and self.cur[0] == f: self._draw_boxes()
        self._fill_pages()

    def _todo(self):
        return [(f, i, d) for f, i, d in self.found.all_items() if f in self.files and d['keep'] and d.get('state') in ('', 'failed', None)]

    def _read_count(self):
        return sum(1 for f in self.files for i in range(len(self.docs[f])) if self.found.page(f, i) is not None)

    def _cancel_wait(self):
        cl = getattr(self.main, 'auto_cleaner', None)
        if cl is not None and cl.busy():
            if QMessageBox.question(self, 'Auto mode', 'Stop cleaning? The drawings already cleaned stay in the plan; '
                                    'the rest stay ticked, so Clean carries on with them later.') == QMessageBox.Yes:
                cl.cancel(); self._was_cleaning = False; self.close()      # straight to the plan, to look it over
        else:
            self.close()          # stops reading; Auto mode carries on from that sheet next time

    def _update_status(self):
        read = self._read_count()
        total = len(self.sheets); n = len(self._todo())
        finding = read < total and self.job is not None
        cl = getattr(self.main, 'auto_cleaner', None)
        cleaning = bool(cl and cl.busy())
        self.stack.setCurrentIndex(0 if (finding or cleaning) else 1)
        self.close_btn.setEnabled(not cleaning)
        from PySide6.QtWidgets import QToolBar
        for tb in self.main.findChildren(QToolBar): tb.setEnabled(not (cleaning or finding))     # nothing else to click meanwhile
        self.main.menuBar().setEnabled(not (cleaning or finding))
        if cleaning and not finding:
            a, b = cl.progress()
            filling = not (cl.queue or cl.running)
            self.wait_lbl.setText('<b>Filling in room names, ceiling heights and fixtures…</b>' if filling else '<b>Cleaning the drawings…</b>')
            self.bar.setRange(0, b); self.bar.setValue(a); self.bar.setFormat(f'{a} of {b} drawings')
            self.wait_sub.setText('You can leave this window open and do something else. You\'ll get a notification when it\'s done.' + (f' ({cl.failed} failed)' if cl.failed else ''))
            self.wait_cancel.setText('Stop cleaning'); self._was_cleaning = True
        elif getattr(self, '_was_cleaning', False) and not cleaning:
            self._was_cleaning = False; self._fill_pages()
            if self.cur: self._draw_boxes()
            if not cl.failed:          # all in the plan: straight to it (a failed one stays here, shown in red)
                from PySide6.QtCore import QTimer as _T; _T.singleShot(0, self.close); return
        if finding:
            self.wait_lbl.setText('<b>Finding the drawings on every sheet…</b>'); self.wait_cancel.setText('Cancel')
            self.bar.setRange(0, total); self.bar.setValue(read); self.bar.setFormat(f'{read} of {total} sheets')
            done_now = read - getattr(self, '_read0', 0); spent = time.time() - getattr(self, '_t0', time.time())
            left = ''
            if done_now >= 2:
                m = round(spent / done_now * (total - read) / 60)
                left = f'About {m} minute{"s" if m != 1 else ""} left. ' if m >= 1 else 'Almost done. '
            self.wait_sub.setText(left + 'You can leave this window open and do something else. You\'ll get a notification when it\'s done.')
            if not getattr(self, '_was_finding', False): self._was_finding = True
        elif getattr(self, '_was_finding', False):
            self._was_finding = False
            if self.cur: self._draw_boxes()
        busy = getattr(self.main, 'auto_cleaner', None)
        parts = []
        if finding: pass
        elif read < total: parts.append(f'{read} of {total} sheets read')
        else: pass
        if busy and busy.busy(): parts.append(busy.text())
        self.status.setText(' '.join(parts))
        self.clean_btn.setText(f'Clean {n} drawing{"s" if n != 1 else ""}' if n else 'Clean')
        self.clean_btn.setEnabled(n > 0 and not finding)

    def _clean(self):
        todo = self._todo()
        if not todo: return
        if self.job is not None and not self.job.finished:
            r = QMessageBox.question(self, 'Auto mode', 'Some sheets are still being read. Clean the drawings found so far now? '
                                     '(The rest can be cleaned when they\'re found: click Clean again.)')
            if r != QMessageBox.Yes: return
        moved = self.main._auto_rotate(self.found)
        if moved:                     # the plan now uses its turned copy of the PDF
            for old, new in moved.items():
                self.docs.pop(old, None); self.docs[new] = pymupdf.open(new)
                self.files = [new if x == old else x for x in self.files]
            self.sheets = [(f, i) for f in self.files for i in range(len(self.docs[f]))]
            self.cur = (moved.get(self.cur[0], self.cur[0]), self.cur[1]) if self.cur else None
            todo = self._todo()
            row = self.pages.currentRow(); self._fill_pages(); self.pages.setCurrentRow(max(0, row)); self._show_page(max(0, row))
        self.main.auto_clean([(f, i, d) for f, i, d in todo], self.found)
        self._draw_boxes(); self._fill_pages(); self._update_status()

    def reject(self):                 # (Esc) leaves Auto mode as the button does
        self.close()

    def closeEvent(self, e):
        # finding carries on only while Auto mode is open (it starts again where it stopped next time)
        if self.job is not None and not self.job.finished: self.job.cancel()
        self.timer.stop()
        self.found.open = getattr(self.main, '_closing', False)   # quitting the app in Auto mode: it opens in Auto mode next time
        self.found.save()
        super().closeEvent(e)
        self.main._auto_closed()


# ---------------------------------------------------------------- cleaning the ticked drawings, in the background

class AutoCleaner:
    """Cleans found drawings one after another (a couple at once on a fast computer) and adds each to the plan.
    Lives on the main window, so it carries on with the review window closed."""

    def __init__(self, main):
        self.main = main; self.queue = []; self.running = []; self.done = 0; self.failed = 0; self.total = 0
        self.extras = []; self.ex = None; self.ex_total = 0; self._blank_cache = {}; self._section_cache = {}
        self.pre_queue = []; self.pre_running = {}      # floor plans cleaned ahead for their fixtures, alongside
        self.timer = QTimer(main); self.timer.timeout.connect(self._tick)
        self.at_once = max(1, min(3, (os.cpu_count() or 2) // 3))

    def busy(self): return bool(self.queue or self.running or self.extras or self.ex is not None or self.pre_queue or self.pre_running)

    def text(self):
        if not self.busy(): return ''
        if not (self.queue or self.running):
            n = self.ex_total; k = n - len(self.extras)
            return f'Filling in room names, ceiling heights and fixtures: {k} of {n}.'
        return (f'Cleaning: {self.done + self.failed} of {self.total} done'
                + (f' ({self.failed} failed)' if self.failed else '') + '.')

    def progress(self):
        """(done, total) for the progress bar: cleaning, then filling in."""
        if self.queue or self.running: return self.done + self.failed, max(1, self.total)
        return self.ex_total - len(self.extras) - (1 if self.ex is not None else 0), max(1, self.ex_total)

    def add(self, tasks, found):
        self.found = found
        for t in tasks:
            t[2]['state'] = 'queued'; self.queue.append(t)
        found.save()
        if not self.running: self.done = self.failed = 0; self.total = 0
        self.total += len(tasks)
        self.timer.start(300); self._tick()

    def cancel(self):
        for job, f, i, d in self.running: job.cancel(); d['state'] = ''
        for f, i, d in self.queue: d['state'] = ''
        if self.ex is not None and self.ex.get('job') is not None: self.ex['job'].cancel()
        for job in self.pre_running.values(): job.cancel()
        self.pre_queue = []; self.pre_running = {}
        self.running = []; self.queue = []; self.extras = []; self.ex = None; self.timer.stop(); self.found.save(); self._show()
        self.main.statusBar().showMessage('Auto mode: cleaning stopped. What was already cleaned is in the plan.', 0)

    def _start_next(self):
        from planclean.jobs import CleanJob
        room = self.at_once - (1 if self.at_once > 1 and self.ex is not None and self.ex.get('job') is not None else 0)
        while self.pre_queue and len(self.running) + len(self.pre_running) < room:       # first: they hold up the filling in
            key, args = self.pre_queue.pop(0)
            try: job = CleanJob(*args, 'blank'); job.start(); self.pre_running[key] = job
            except Exception: pass
        while self.queue and len(self.running) + len(self.pre_running) < room:
            f, i, d = self.queue.pop(0)
            try:
                prof, mode = self.main._auto_clean_args(f, i, d)
                job = CleanJob(f, i, d['box'], prof, mode); job.start(); job.prof = prof
                d['state'] = 'cleaning'; self.running.append((job, f, i, d))
            except Exception:
                d['state'] = 'failed'; d['error'] = traceback.format_exc()[-800:]; self.failed += 1

    def _tick(self):
        from planclean.jobs import attach_to_page
        for key, job in list(self.pre_running.items()):
            for kind, payload in job.poll():
                if kind == 'done': self._blank_cache[key] = payload
            if job.finished: self.pre_running.pop(key, None)
        self._start_next()
        for entry in list(self.running):
            job, f, i, d = entry
            for kind, payload in job.poll():
                if kind == 'done':
                    try:
                        payload.stats['inches_per_pt'] = job.prof.inches_per_pt
                        res_ = attach_to_page(payload, job.prof, d['box'])
                        it = self.main._auto_add(f, i, d, res_)
                        if it is not None and res_kind(it) != 'elevation':
                            try: self._prefetch(d, res_, job.prof)
                            except Exception: pass
                        d['state'] = 'added'; self.done += 1
                        if it is not None: d['result_file'] = it.result_file
                        self._copy_electrical()
                        if it is not None and res_kind(it) != 'elevation': self.extras.append((f, i, d)); self.ex_total += 1
                    except Exception:
                        d['state'] = 'failed'; d['error'] = traceback.format_exc()[-800:]; self.failed += 1
                elif kind == 'failed':
                    d['state'] = 'failed'; d['error'] = str(payload)[-800:]; self.failed += 1
            if job.finished: self.running.remove(entry)
        self._start_next()
        self._extras_tick()           # room names, heights and fixtures filled in alongside the cleaning, a drawing at a time
        self.found.save()
        self._show()
        if not self.busy():
            self.timer.stop()
            msg = f'{self.done} drawing{"s" if self.done != 1 else ""} cleaned and added to the plan'
            msg += f', {self.failed} failed (shown in red in Auto mode).' if self.failed else '. Look them over, then Export DWGs.'
            self.main.statusBar().showMessage('Auto mode: ' + msg, 0)
            notify(self.main, 'Auto mode: cleaning done', msg)

    # ---- after cleaning: room names, ceiling heights and fixtures where a plan came out without them
    def _extras_tick(self):
        e = self.ex
        if e is None:
            # a blank plan waits for its electrical to be copied on first (the copy would undo what's filled in)
            ready = [t for t in self.extras if not (t[2].get('copy_from') and not t[2].get('copied'))
                     or not (self.queue or self.running)]
            if not ready: return
            f, i, d = ready[0]; self.extras.remove(ready[0])
            self.ex = e = {'d': d, 'fi': (f, i), 'steps': None, 'thread': None, 'job': None}
            try: self._extras_open(e)
            except Exception: self._extras_end(e, traceback.format_exc()); return
        try:
            if e.get('waiting'):
                if self.main.result is None and time.time() - e['t_open'] < 900: return
                e['waiting'] = False; self._extras_plan(e)
                if e.get('steps') is None: return
            if e.get('wait_key') is not None:            # its floor plan is being cleaned ahead: wait for that
                k_ = e['wait_key']
                if k_ in self._blank_cache: e['wait_key'] = None; e['then_job'](self._blank_cache[k_]); return
                if k_ in self.pre_running or any(q[0] == k_ for q in self.pre_queue): return
                e['wait_key'] = None; e['d'].setdefault('extras_log', []).append('fixtures: floor plan clean failed'); self._extras_next(e); return
            if e['thread'] is not None:
                if e['thread'].is_alive(): return
                r, e['thread'] = e['box'], None
                e['d'].setdefault('extras_log', []).append(f"{e.get('step')}: {'error ' + repr(r)[:200] if isinstance(r, BaseException) else ('none found' if r is None else 'found')}")
                if isinstance(r, BaseException) or r is None: self._extras_next(e); return
                e['then'](r); return
            if e['job'] is not None:
                for kind, payload in e['job'].poll():
                    if kind == 'done': job, e['job'] = e['job'], None; e['then_job'](payload); return
                    if kind == 'failed':
                        e['job'] = None; e['d'].setdefault('extras_log', []).append('blank clean failed: ' + str(payload)[-200:])
                        self._extras_next(e); return
                return
            self._extras_next(e)
        except Exception:
            self._extras_end(e, traceback.format_exc())

    def _extras_open(self, e):
        m = self.main; d = e['d']
        k = next((n for n, it in enumerate(m.plan.items) if it.result_file == d.get('result_file')), None)
        if k is None: raise RuntimeError('not in the plan')
        # the drawing set up as Redo would have it, without opening it on screen (that can clean it again)
        from planclean.plan import reattach
        it = m.plan.items[k]; si = m._sheet_index(it.file, it.page)
        if si < 0: raise RuntimeError('its sheet is not open')
        m.sheet = m.sheets[si]; m.region = tuple(it.region); m.editing = k
        m.result = reattach(m.plan.result(it), it.kind, m.profile, it.region)
        e['k'] = k; e['t_open'] = time.time()
        self._extras_plan(e)

    def _extras_plan(self, e):
        m = self.main; res = m.result
        if res is None or res.stats.get('kind') == 'elevation' or m.sheet is None or m.sheet.kind != 'pdf':
            raise RuntimeError(f"nothing to fill: result {res is not None}, kind {res and res.stats.get('kind')}, sheet {m.sheet and m.sheet.kind}")
        from planclean.heights import is_height
        steps = []
        if not any(t.kind == 'room' for t in res.texts): steps.append('rooms')
        if not any(t.kind == 'room' and any(is_height(l) for l in t.lines) for t in res.texts) and \
                not any(t.kind not in ('room', 'title') and any(is_height(l) for l in t.lines) for t in res.texts): steps.append('heights')
        steps.append('fixtures')
        e['steps'] = steps; e['added'] = False

    def _extras_next(self, e):
        if not e['steps']: self._extras_end(e); return
        step = e['steps'].pop(0); e['step'] = step; getattr(self, '_ex_' + step)(e)

    def _bg(self, e, fn, then):
        import threading
        def run():
            try: e['box'] = fn()
            except BaseException as x: e['box'] = x
        e['box'] = None; e['then'] = then
        e['thread'] = threading.Thread(target=run, daemon=True); e['thread'].start()

    def _others(self):
        m = self.main
        return [sh for sh in m.sheets if sh is not m.sheet and sh.kind == 'pdf']

    def _ex_rooms(self, e):
        from planclean import rooms
        from planclean.vec import in_region
        m = self.main; others = self._others(); page, reg = m.sheet.page, tuple(m.region)
        names = m.profile.room_names if m.profile else {}
        if not others: self._extras_next(e); return
        mate = self._floor_plan_for(e['d'])
        at = next((k for k, sh in enumerate(others) if mate and (sh.doc.name, sh.index) == (mate[0], mate[1])), None)
        def work():
            mine = [p for p in page.get_drawings() if in_region(p, reg)]
            if at is not None:          # its own floor plan, by title (townhome levels look alike: LEVEL 1 isn't LEVEL 2)
                r = rooms.find_rooms(mine, reg, [(at, others[at].page)], names, within=mate[2])
                if r is not None: return r
            return rooms.find_rooms(mine, reg, [(k, sh.page) for k, sh in enumerate(others)], names)
        def then(r):
            k, found, _ = r
            with quiet(m): m._add_rooms(found, others[k])
            e['added'] = True; self._extras_next(e)
        self._bg(e, work, then)

    def _ex_heights(self, e):
        from planclean import heights
        from planclean.vec import in_region
        m = self.main; others = self._others(); page, reg = m.sheet.page, tuple(m.region)
        if not others: self._extras_next(e); return
        def work():
            mine = [p for p in page.get_drawings() if in_region(p, reg)]
            return heights.find_heights(mine, reg, [(k, sh.page) for k, sh in enumerate(others)], page=page) or ('section',)
        def then(r):
            if r[0] == 'section': self._ex_section(e, others); return
            k, words, off, _ = r; sh = others[k]
            x0, y0, x1, y1 = reg; mg = 24.0
            found = [f for f in heights.transfer(words, [], m.profile.room_names if m.profile else {}, off)
                     if x0 + mg <= f[1] <= x1 - mg and y0 + mg <= f[2] <= y1 - mg]
            if found:
                with quiet(m): m._add_heights(found, sh, exact=True)
                e['added'] = True
            self._extras_next(e)
        self._bg(e, work, then)

    def _ex_section(self, e, others):
        """No heights printed on the plans (Koelbel): measured off the building section, when it's clear which level."""
        from planclean import sections
        from types import SimpleNamespace
        m = self.main; res = m.result
        rooms_ = [t for t in res.texts if t.kind == 'room' and t.lines]
        if not rooms_: self._extras_next(e); return
        K = m._pdf_clean_args()[0].inches_per_pt
        srcs = [(sh.doc.name, sh.index) for sh in others]
        title = ' '.join(' '.join(t.lines) for t in res.texts if t.kind == 'title')
        n = sections.story_number(title) or sections.story_number(e['d'].get('title') or '')
        ck = (frozenset(srcs + [(m.sheet.doc.name, m.sheet.index)]), K)
        def work():
            hit = self._section_cache.get(ck, False)         # the same building section for every plan of the set
            if hit is None: return None
            if hit and hit[0] in srcs: return srcs.index(hit[0]), hit[1]
            docs = {}; pages = []
            for k, (path, i) in enumerate(srcs):
                if path not in docs: docs[path] = pymupdf.open(path)
                pages.append((k, docs[path][i]))
            r = sections.find(pages, K)
            self._section_cache[ck] = (srcs[r[0]], r[1]) if r else None
            return r
        def then(r):
            k, stories = r; sh = others[k]
            hs = {s_: sections.as_height(c) for s_, c in stories}
            text = hs.get(n)
            if text is None and len(set(hs.values())) == 1: text = next(iter(hs.values()))
            if text is not None:
                found = [(text, *res.to_page(t.x, t.y), (t.lines[0], *res.to_page(t.x, t.y))) for t in rooms_]
                before = len(res.texts)
                with quiet(m): m._add_heights(found, SimpleNamespace(label=f'the building section on {sh.label}'), each=True)
                new = res.texts[before:]
                if new: new[0].review = new[0].review or f'Ceiling heights ({len(new)}) measured on the building section ({sh.label}): check them'
                e['added'] = True
            self._extras_next(e)
        self._bg(e, work, then)

    def _ex_fixtures(self, e):
        from planclean import fixtures
        from planclean.jobs import CleanJob
        m = self.main; res = m.result; others = self._others()
        if not others: self._extras_next(e); return
        walls = [[res.to_page(x, y) for x, y in pts] for role, pts, f_ in res.lines if role in ('wall', 'opening')]
        srcs = [(sh.doc.name, sh.index) for sh in others]
        mate = self._floor_plan_for(e['d'])
        def work():
            if mate is not None and (mate[0], mate[1]) in srcs:       # its own floor plan, by title: looked for there only
                k = srcs.index((mate[0], mate[1]))
                r = fixtures.find_in_box(pymupdf.open(mate[0])[mate[1]], walls, mate[2])
                if r is not None: return k, r[0], r[1], r[2]
            docs = {}; pages = []
            for k, (path, i) in enumerate(srcs):
                if path not in docs: docs[path] = pymupdf.open(path)
                pages.append((k, docs[path][i]))
            return fixtures.find_floor_plan(pages, walls)
        def then(r):
            k, dx, dy, _ = r; sh = others[k]
            x0, y0, x1, y1 = m.region
            try: prof = m._auto_clean_args(e['fi'][0], e['fi'][1], e['d'])[0]     # at the drawing's own scale, as it was cleaned
            except Exception: prof = getattr(m, '_clean_prof', None) or m.profile
            box = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
            key = (sh.doc.name, sh.index, tuple(round(v / 12) for v in box))
            def got(payload):
                self._blank_cache[key] = payload
                import copy as _c
                mine = _c.copy(m.result); mine.lines = [l for l in m.result.lines if not m._is_fixture(l)]
                lines = fixtures.fixture_lines(payload, mine)
                e['d'].setdefault('extras_log', []).append(f'fixtures: {len(lines)} lines')
                if lines:
                    with quiet(m): m._add_fixtures(lines, sh)
                    e['added'] = True
                self._extras_next(e)
            e['then_job'] = got
            if key in self._blank_cache: got(self._blank_cache[key]); return     # the same floor plan cleaned once for all its plans
            if key in self.pre_running or any(q[0] == key for q in self.pre_queue): e['wait_key'] = key; return
            e['job'] = CleanJob(sh.doc.name, sh.index, box, prof, 'blank'); e['job'].start()
        self._bg(e, work, then)

    def _prefetch(self, d, res, prof):
        """Just cleaned: its floor plan (by title) queued to be cleaned for its fixtures, with the other cleaning, so the
        filling in doesn't wait for it. The same box as _ex_fixtures will ask for."""
        from planclean import fixtures
        mate = self._floor_plan_for(d)
        if mate is None: return
        walls = [[res.to_page(x, y) for x, y in pts] for role, pts, f_ in res.lines if role in ('wall', 'opening')]
        r = fixtures.find_in_box(pymupdf.open(mate[0])[mate[1]], walls, mate[2])
        if r is None: return
        x0, y0, x1, y1 = d['box']; box = (x0 + r[0], y0 + r[1], x1 + r[0], y1 + r[1])
        key = (mate[0], mate[1], tuple(round(v / 12) for v in box))
        if key in self._blank_cache or key in self.pre_running or any(q[0] == key for q in self.pre_queue): return
        self.pre_queue.append((key, (mate[0], mate[1], box, prof)))

    def _floor_plan_for(self, d):
        """The floor plan drawn for the same level (and option) as this electrical plan or RCP, among the drawings
        Auto mode found: UNIT A - LEVEL 2 RCP -> UNIT A - LEVEL 2. (file, page, box) or None."""
        t = d.get('title') or ''; lv = level_of(t)
        if not lv: return None
        words = lambda s: set(re.findall(r'[A-Z]{3,}', s.upper())) - {'UNIT', 'LEVEL', 'RCP', 'FLOOR', 'PLAN', 'REFLECTED', 'CEILING',
                                                                    'ELECTRICAL', 'STANDARD', 'OPT', 'OPTION', 'OPTIONAL', 'THE', 'AND'}
        opt = bool(re.search(r'\bOPT', t.upper())); mine = words(t)
        best = None
        for f, i, x in self.found.all_items():
            if x is d or x.get('kind') != 'floor plan' or level_of(x.get('title') or '') != lv: continue
            xt = x.get('title') or ''
            theirs = words(xt)       # alike words (the sheet's text is read off the picture: ROOETOP is ROOFTOP)
            same = sum(1 for a in mine if any(difflib.SequenceMatcher(None, a, b).ratio() >= 0.8 for b in theirs))
            s_ = (same / max(1, len(mine | theirs) - same) if (mine or theirs) else 1.0) + 0.3 * (bool(re.search(r'\bOPT', xt.upper())) == opt)
            if best is None or s_ > best[0]: best = (s_, f, i, tuple(x['box']))
        return best[1:] if best else None

    def _extras_end(self, e, err=None):
        m = self.main; d = e['d']
        if err: d['extras_error'] = err[-600:]
        try:
            if e.get('added') and m.editing is not None and m.result is not None:
                m.plan.replace(m.editing, m.result, m.region); d['result_file'] = m.plan.items[m.editing].result_file
            m._dirty = False
        except Exception: d['extras_error'] = traceback.format_exc()[-600:]
        self.ex = None

    def _copy_electrical(self):
        """Blank plans whose electrical plan is in the plan too: the electrical copied onto them, as Copy Electrical
        From… does by hand."""
        from planclean.copyelec import copy_electrical
        plan = self.main.plan
        if plan is None: return
        by_file = {it.result_file: k for k, it in enumerate(plan.items)}
        for f, i, d in self.found.all_items():
            if d.get('choice') != 'Blank plan' or d.get('state') != 'added' or d.get('copied') or not d.get('copy_from'): continue
            if self.ex is not None and self.ex.get('d') is d: continue        # being filled in right now: copied after
            try: src = self.found.file(f)['pages'][str(d['copy_from'][0])]['items'][d['copy_from'][1]]
            except (KeyError, IndexError, TypeError):
                try: src = self.found.file(f)['pages'][d['copy_from'][0]]['items'][d['copy_from'][1]]
                except Exception: continue
            if src.get('state') != 'added': continue
            a, b = by_file.get(src.get('result_file')), by_file.get(d.get('result_file'))
            if a is None or b is None: continue
            try:
                res = plan.result(plan.items[b])
                r = copy_electrical(plan.result(plan.items[a]), res, src.get('title') or 'electrical plan')
                plan.replace(b, res); d['result_file'] = plan.items[b].result_file
                d['copied'] = {k: r.get(k) for k in ('symbols', 'wires', 'notes', 'check', 'fit')}
            except Exception:
                d['copied'] = {'error': traceback.format_exc()[-800:]}
        self.main.fill_items()

    def _show(self):
        m = self.main
        if self.busy(): m.statusBar().showMessage('Auto mode: ' + self.text() + ' You can keep working.')
        dlg = getattr(m, '_auto_dialog', None)
        if dlg is not None:
            try:
                for f, i in dlg.sheets: dlg._update_page_row(f, i)
                for b in dlg.boxes: b.restyle()
                dlg._update_status()
            except RuntimeError: pass
