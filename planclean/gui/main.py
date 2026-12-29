"""Plan Cleanup main window."""
from __future__ import annotations
import os, re, sys, json, math, time, traceback, tempfile
from pathlib import Path
import pymupdf
from PySide6.QtCore import Qt, QThread, Signal, QObject, QPointF, QRectF, QTimer, QSize, QEvent
from PySide6.QtGui import QFont, QAction, QColor, QPixmap, QImage, QIcon, QKeySequence, QTransform
from PySide6.QtWidgets import (QApplication, QMainWindow, QFileDialog, QListWidget, QListWidgetItem, QDockWidget,
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QComboBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QHeaderView, QMessageBox, QInputDialog, QProgressDialog, QCheckBox, QToolBar, QLineEdit, QFormLayout, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QAbstractItemView, QSplitter, QSizePolicy, QListView, QProgressBar, QToolButton, QToolTip, QMenu, QGridLayout, QFrame)

from planclean import __version__
from planclean.profile import Profile, Settings, safe_name
from planclean.symbols import SYMBOL_TYPES, PEN_ROLES, ORIENTED, label as sym_label
from planclean.engine import clean_pdf, pens_in, guess_roles
from planclean.teach import Teacher
from planclean.vec import in_region, pen_key
from planclean import oda, dxfout, dwgin, wires
from planclean.result import Result, Text, turned, turn_sym
from planclean.jobs import CleanJob, attach_to_page
from planclean.plan import Plan, combine, reattach, find_board, on_board, LEVELS, level_rank, level_name, is_option
from planclean.preview import BlockShapes
from .view import SheetView, CLASS_COLORS

MAX_HALF = 60.0      # biggest taught-symbol box, half its width in sheet points (a fan with blades fits)
TEACH_HELP = ('<b>Teaching symbols</b><br>'
              '• Click a symbol on the plan, then pick what it is. One of each kind is enough.<br>'
              '• Green boxes are symbols you\'ve taught. Drag one to centre it, drag its edge to resize it, '
              'or click it and press Delete.<br>'
              '• Click a symbol in the list to find it on the plan.<br>'
              '• Click a line type to highlight it on the plan, and set what it is.<br>'
              '• Esc lets go of a selection.')

def shown_version():
    """The number to show. On the admin's own copy (run from git) the code's number is never bumped (publishing
    numbers only the copy sent out), so show the last published one, marked as this Mac's newer copy."""
    try:
        import pc_update
        if pc_update.from_source():
            last = (pc_update.latest() or {}).get('version', '')
            if last: return f'{max(__version__, last, key=pc_update._vt)}+'
    except Exception: pass
    return __version__


def _trash_icon():
    from PySide6.QtGui import QPainter, QPen
    pm = QPixmap(36, 36); pm.fill(Qt.transparent); p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor('#6b7a86'), 2.4); pen.setCapStyle(Qt.RoundCap); p.setPen(pen)
    p.drawLine(8, 10, 28, 10); p.drawLine(15, 10, 15, 6); p.drawLine(15, 6, 21, 6); p.drawLine(21, 6, 21, 10)
    p.drawLine(10, 10, 12, 30); p.drawLine(12, 30, 24, 30); p.drawLine(24, 30, 26, 10)
    p.drawLine(15, 14, 15.5, 26); p.drawLine(21, 14, 20.5, 26); p.end()
    return QIcon(pm)
from .sources import PdfSheet, DwgSheet, PX_PER_PT
from .start import StartDialog, _big, DropOverlay, _plan_url, _plan_urls, BuilderSettingsDialog, OpenPlanDialog, BuildersPage, edit_builder_settings
THUMB_W = 200
AREA_TYPES = ['Electrical plan', 'Option', 'Exterior elevation', 'Interior elevation', 'Building section']
is_elev = lambda t: 'elevation' in t or 'section' in t      # a section is cleaned and exported like an elevation

def area_name(it, elev=True):
    """How an area is named in the In this plan list and on its green box: Pg. 46 - Main, Pg. 46 - Option,
    Pg. 12 - Exterior elevation (Modern)."""
    import re
    if getattr(it, 'name', ''): return it.name          # renamed by the user
    where = re.sub(r'\bPage (\d+)', r'Pg. \1', it.label or '')
    what = (it.level or 'Electrical plan') if it.area_type == 'Electrical plan' else it.area_type
    if it.area_type == 'Option' and getattr(it, 'title', None): what = it.title       # its own name from the sheet
    if it.elevation and elev: what += f' ({it.elevation})'          # (left off in a list grouped by elevation)
    return f'{where} - {what}' if where else what

def _scale_k(text):
    """'SCALE: 1/4" = 1'-0"' -> 48 (building inches per paper inch), or 0."""
    m = re.search(r'SCALE:?\s*(\d+)/(\d+)', text.upper())
    if not m or not int(m.group(1)): return 0
    k = round(12 * int(m.group(2)) / int(m.group(1)))
    return k if k in [v for _, v in SCALES] else 0

def _parse_length(text):
    """'12\'-0"', "12' 6", '150"', '12.5\'', '12' (feet) -> inches, or 0."""
    t = text.strip().replace('’', "'").replace('”', '"').replace("''", '"')
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)\s*'\s*-?\s*)?(?:(\d+(?:\.\d+)?)\s*(?:(\d+)/(\d+))?\s*\"?)?", t)
    if not t or not m: return 0
    ft, inch, a, b = m.groups()
    if ft is None and inch is not None and not t.endswith('"'): return float(inch) * 12      # a bare number: feet
    v = float(ft or 0) * 12 + float(inch or 0) + (int(a) / int(b) if a and int(b) else 0)
    return v

def _scale_name(k):
    """48 -> '1/4" = 1'-0"'; 157 -> '1" = 13'-1"'."""
    n = next((n for n, x in SCALES if x == k), None)
    if n: return n
    ft, inch = divmod(round(k), 12)
    return f'1" = {ft}\'-{inch}"'

SCALES = [('1/4" = 1\'-0"', 48), ('1/8" = 1\'-0"', 96), ('3/16" = 1\'-0"', 64), ('3/8" = 1\'-0"', 32), ('1/2" = 1\'-0"', 24)]


ALL_ELEVATIONS = 'All Elevations'     # an option that goes with every elevation (asked once, not at every save)


def with_elevation(res, elev):
    """A copy of an option whose sheet title ends with its elevation: 'OPT. BED 4 W/ BATH 3 (MODERN)'."""
    import copy as _copy
    out = _copy.copy(res); out.texts = [_copy.copy(t) for t in res.texts]
    tag = f'({elev.strip().upper()})'
    titles = [t for t in out.texts if t.kind == 'title']
    if titles:
        t = titles[0]; t.lines = list(t.lines)
        if t.lines and not t.lines[-1].upper().endswith(tag): t.lines[-1] = f'{t.lines[-1]} {tag}'
    else:
        pts = [v for _, q, _ in res.lines for v in q]
        if pts: out.texts.append(Text('title', [f'OPTION {tag}'], sum(v[0] for v in pts) / len(pts), min(v[1] for v in pts)))
    return out


def upright(res, item):
    """An elevation on a sideways sheet comes out of the cleanup sideways: turn it the way it reads on screen."""
    if item.kind != 'pdf' or res.stats.get('sheet_map'): return res     # cleaned from the sheet turned upright already
    try:
        with pymupdf.open(item.file) as d: rot = d[item.page].rotation
    except Exception: return res
    return turned(res, -rot)


def _context_png(page, x, y, half, around=7.0, zoom=3.0):
    """A small picture of the sheet around a symbol (page points), its box outlined, as base64 PNG."""
    import cv2, numpy as np
    from planclean.profile import img_to_b64
    r = max(18.0, half * around)
    clip = pymupdf.Rect(x - r, y - r, x + r, y + r) * page.rotation_matrix; clip.normalize()
    pm = page.get_pixmap(clip=clip, matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
    img = np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width).copy()
    c = (pm.width // 2, pm.height // 2); hh = int(half * zoom)
    cv2.rectangle(img, (c[0] - hh, c[1] - hh), (c[0] + hh, c[1] + hh), 120, 2)
    return img_to_b64(img)

LAYER_ROLES = {"keep": "Keep", "remove": "Leave off"}

class LineSel:
    """Lines and arcs picked on the cleaned plan: ('l', index in result.lines) or ('a', index in result.arcs)."""
    def __init__(self, refs): self.refs = set(refs)


class Grip:
    """A round handle on the selected wire: 0 and -1 its ends, 'mid' its middle."""
    def __init__(self, grip): self.grip = grip


class Worker(QObject):
    done = Signal(object); failed = Signal(str); progress = Signal(str)
    def __init__(self, fn): super().__init__(); self.fn = fn
    def run(self):
        try: self.done.emit(self.fn(self.progress.emit))
        except Exception: self.failed.emit(traceback.format_exc())

def run_in_thread(parent, fn, on_done, title):
    dlg = QProgressDialog(title, 'Cancel', 0, 0, parent); dlg.setWindowModality(Qt.WindowModal); dlg.setMinimumDuration(0); dlg.show()
    th = QThread(parent); w = Worker(fn); w.moveToThread(th)
    th.started.connect(w.run)
    w.progress.connect(dlg.setLabelText)
    gone = {'v': False}
    def cancel():     # the work can't be stopped half way, but its answer is thrown away and you can carry on
        gone['v'] = True; dlg.close()
        if hasattr(parent, 'statusBar'): parent.statusBar().showMessage('Cancelled.', 4000)
    dlg.canceled.connect(cancel)
    def shut():
        g = gone['v']
        try: dlg.canceled.disconnect(cancel)        # closing the dialog itself counts as Cancel otherwise
        except Exception: pass
        dlg.close(); th.quit(); return g
    def fin(res):
        if shut(): return
        try: on_done(res)
        except Exception: QMessageBox.critical(parent, 'Something went wrong', traceback.format_exc()[-2000:])   # never fail silently
    def err(msg):
        if not shut(): QMessageBox.critical(parent, 'Something went wrong', msg[-2000:])
    # A plain function connected to a signal runs on the thread that sends it, here the worker. Closing the
    # dialog from there locked the app up. Hand the answer to the window's own thread instead.
    w.done.connect(lambda res: QTimer.singleShot(0, dlg, lambda: fin(res)))
    w.failed.connect(lambda msg: QTimer.singleShot(0, dlg, lambda: err(msg)))
    parent._threads = getattr(parent, '_threads', []) + [(th, w)]
    th.start()

class UpdateNotes:
    """The What's new box of Publish Update, one draft for Stable and one for Everything. Claude keeps a running
    list in update_notes.json (in the code); the admin's edits are kept on this Mac, and once a line is published
    it isn't offered again. Every publish is kept in the history too."""
    def __init__(self):
        from planclean.profile import config_dir
        self.f = config_dir() / 'update_notes.json'
        try: self.d = json.loads(self.f.read_text())
        except Exception: self.d = {}
        try: self.repo = json.loads((Path(__file__).resolve().parents[2] / 'update_notes.json').read_text())
        except Exception: self.repo = {}

    def text(self, track):
        mine = self.d.get('drafts', {}).get(track, '')
        have = {l.strip().lstrip('-•* ').strip() for l in mine.splitlines()}
        done = set(self.d.get('published', {}).get(track, [])) | set(self.d.get('offered', {}).get(track, []))
        new = [l for l in self.repo.get(track, []) if l not in have and l not in done]
        if new:          # offered once: deleting a line from the box keeps it gone
            self.d.setdefault('offered', {}).setdefault(track, []).extend(new)
            mine = (mine.rstrip() + '\n' if mine.strip() else '') + '\n'.join(f'- {l}' for l in new)
            self.keep(track, mine)
        return mine

    def keep(self, track, txt):
        self.d.setdefault('drafts', {})[track] = txt; self._save()

    def published(self, track, txt, version):
        import time
        lines = [l.strip().lstrip('-•* ').strip() for l in txt.splitlines() if l.strip()]
        # what went out went out on both tracks (Everything includes Stable's fixes): neither offers it again
        for t in ('stable', 'everything'):
            self.d.setdefault('published', {}).setdefault(t, []).extend(lines)
            if t != track:
                left = [l for l in self.d.get('drafts', {}).get(t, '').splitlines() if l.strip().lstrip('-•* ').strip() not in lines]
                self.d.setdefault('drafts', {})[t] = '\n'.join(left)
        self.d.setdefault('history', []).append({'version': version, 'track': track, 'when': time.strftime('%Y-%m-%d %H:%M'), 'notes': txt})
        self.d['drafts'][track] = ''; self._save()

    def _save(self):
        try: self.f.parent.mkdir(parents=True, exist_ok=True); self.f.write_text(json.dumps(self.d, indent=1))
        except Exception: pass


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent); self.setWindowTitle('Settings'); self.s = settings
        outer = QVBoxLayout(self); outer.setContentsMargins(20, 16, 20, 14)
        tabs = QTabWidget(); tabs.setObjectName('pilltabs'); outer.addWidget(tabs, 1)

        # -- General
        g = QWidget(); f = QFormLayout(g); f.setContentsMargins(16, 16, 16, 16); f.setVerticalSpacing(14); f.setHorizontalSpacing(14)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter); f.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        self.tpl = QLineEdit(settings.master_template); b4 = QPushButton('Choose…'); b4.clicked.connect(lambda: self._file(self.tpl, 'Drawings (*.dwg *.dxf)'))
        self.lib = QLineEdit(settings.block_library); b2 = QPushButton('Choose…'); b2.clicked.connect(lambda: self._file(self.lib, 'Drawings (*.dwg *.dxf)'))
        self.prof = QLineEdit(settings.profiles_folder); b1 = QPushButton('Choose…'); b1.clicked.connect(lambda: self._dir(self.prof))
        self.oda = QLineEdit(settings.oda_path or (oda.find_converter() or '')); b3 = QPushButton('Choose…'); b3.clicked.connect(lambda: self._file(self.oda, 'Programs (*)'))
        self.team = QLineEdit(settings.team_folder); b0 = QPushButton('Choose…'); b0.clicked.connect(lambda: self._dir(self.team))
        admin = settings.is_admin(); self._team_rows = []
        for lab, ed, b, tip in [('Team folder', self.team, b0, 'The shared OneDrive folder everyone at LET syncs. Builders, updates and bug reports live there.'),('Master template', self.tpl, b4, 'Your MASTER FILE TEMPLATE (DWG). Plans and options are placed on it when you export. Empty: a blank drawing.'),
                                ('Block library', self.lib, b2, 'A drawing (DWG or DXF) that holds your standard blocks, e.g. one of your plan files.'),
                                ('Builders folder', self.prof, b1, 'Put this in a shared folder (OneDrive, Dropbox) so everyone uses the same builder setups.'),
                                ('ODA File Converter', self.oda, b3, 'Free from opendesign.com. Needed to read and write DWG.')]:
            ed.setMinimumWidth(480); ed.setMinimumHeight(30); ed.setToolTip(tip); ed.setCursorPosition(0)
            ed.textChanged.connect(lambda t, e=ed: e.setToolTip(t))
            row = QHBoxLayout(); row.setContentsMargins(0, 0, 0, 0); row.addWidget(ed, 1); row.addWidget(b)
            w = QWidget(); w.setLayout(row)
            col = QVBoxLayout(); col.setContentsMargins(0, 0, 0, 0); col.setSpacing(2); col.addWidget(w)
            hint = QLabel(tip); hint.setProperty('kind', 'muted'); hint.setWordWrap(True); col.addWidget(hint)
            box = QWidget(); box.setLayout(col)
            l = QLabel(f'<b>{lab}</b>'); f.addRow(l, box)
            if ed in (self.tpl, self.lib): self._team_rows.append(box)
            if ed is self.prof and settings.team_folder: l.hide(); box.hide()          # builders live in the team folder
        self.th_room = QDoubleSpinBox(); self.th_room.setValue(settings.text_height_room); self.th_room.setSuffix(' in'); self.th_room.setMaximumWidth(120)
        self.th_note = QDoubleSpinBox(); self.th_note.setValue(settings.text_height_note); self.th_note.setSuffix(' in'); self.th_note.setMaximumWidth(120)
        f.addRow(QLabel('<b>Room name text height</b>'), self.th_room); f.addRow(QLabel('<b>Note text height</b>'), self.th_note)
        if not admin:            # the admin sets these once for everyone
            for w_ in self._team_rows + [self.th_room, self.th_note]: w_.setEnabled(False)
            note = QLabel('Template, block library, blocks and text sizes are set by the admin for the whole team.')
            note.setProperty('kind', 'muted'); note.setWordWrap(True); f.addRow(note)
        tabs.addTab(g, 'General')

        # -- Blocks
        bl = QWidget(); bv = QVBoxLayout(bl); bv.setContentsMargins(16, 12, 16, 12)
        bv.addWidget(QLabel('Which of your blocks is used for each symbol type:'))
        self.table = QTableWidget(len(SYMBOL_TYPES) - 1, 2); self.table.setHorizontalHeaderLabels(['Symbol type', 'Your block'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch); self.table.verticalHeader().hide()
        blocks = parent.library_blocks() if parent else []
        self.combos = {}
        for i, (k, (lab, default, _)) in enumerate([kv for kv in SYMBOL_TYPES.items() if kv[0] != 'remove']):
            self.table.setItem(i, 0, QTableWidgetItem(lab))
            cb = QComboBox(); cb.setEditable(True); cb.addItems(sorted(set(blocks + [settings.block_for(k)])))
            cb.setCurrentText(settings.block_for(k)); self.table.setCellWidget(i, 1, cb); self.combos[k] = cb
        bv.addWidget(self.table, 1)
        if not admin: self.table.setEnabled(False)
        tabs.addTab(bl, 'Blocks')
        # -- Builders
        self.builders = BuildersPage(settings, self, read_only=not admin, on_change=(parent.builders_changed if parent is not None else None))
        bw = QWidget(); bv = QVBoxLayout(bw); bv.setContentsMargins(16, 12, 16, 12); bv.addWidget(self.builders)
        tabs.addTab(bw, 'Builders')

        if parent is not None and getattr(parent, '_settings_tab', None) is not None: tabs.setCurrentIndex(parent._settings_tab)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel); bb.accepted.connect(self.accept); bb.rejected.connect(self.reject)
        bb.button(QDialogButtonBox.Save).setProperty('kind', 'primary')
        outer.addWidget(bb)
        self.resize(1040, 660)
    def _dir(self, ed):
        d = QFileDialog.getExistingDirectory(self, 'Choose folder', ed.text())
        if d: ed.setText(d)
    def _file(self, ed, flt):
        f, _ = QFileDialog.getOpenFileName(self, 'Choose file', ed.text(), flt)
        if f: ed.setText(f)
    def apply(self):
        s = self.s
        new_team = self.team.text().strip()
        if new_team != s.team_folder:
            if not self.join_team(new_team): return
        s.profiles_folder = self.prof.text(); s.block_library = self.lib.text(); s.oda_path = self.oda.text()
        s.text_height_room = self.th_room.value(); s.text_height_note = self.th_note.value(); s.master_template = self.tpl.text()
        s.block_map = {k: cb.currentText() for k, cb in self.combos.items() if cb.currentText() != SYMBOL_TYPES[k][1]}
        s.save()
        s.load_team()

    def join_team(self, folder):
        """Point this computer at the team folder. The first computer to set it up becomes the admin."""
        s = self.s
        if not folder: s.team_folder = ''; return True
        d = Path(folder)
        if not d.is_dir(): QMessageBox.warning(self, 'Team folder', 'That folder doesn\'t exist.'); return False
        first = not (d / 'Team Settings.json').exists()
        if first:
            if QMessageBox.question(self, 'Team folder', 'This folder isn\'t set up yet.\n\nSet it up with this computer as the admin? '
                                    'Your builders are copied into it, and only this computer can teach builders and publish updates.') != QMessageBox.Yes:
                return False
            import shutil
            old = s.profiles_dir(); s.team_folder = folder; Settings.make_admin()
            new = s.profiles_dir()
            for f in old.glob('*.json'):
                if not (new / f.name).exists(): shutil.copy2(f, new / f.name)
            for sub in ('Updates', 'Reports'): s.team_sub(sub)
            s.save_team()
        else:
            s.team_folder = folder; s.load_team()
            for sub in ('Updates', 'Reports'): s.team_sub(sub)
        return True

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f'Plan Cleanup {shown_version()}')
        self.settings = Settings.load()
        self.sheet = None; self.sheets = []; self.region = None; self.profile = None
        self.teacher = None; self.result: Result | None = None; self.dwg_doc = None; self._lib = None
        self.view = SheetView(); self.setCentralWidget(self.view)
        QApplication.instance().installEventFilter(self)          # Space to move around works from anywhere in the window
        self.view.regionDrawn.connect(self.on_region); self.view.clicked.connect(self.on_teach_click); self.view.itemPicked.connect(self.on_pick)
        self.view.noteSelected.connect(lambda o: self.on_pick(o, ask=False)); self.view.noteEdit.connect(lambda o: (self.on_pick(o, ask=False), self.edit_note(o)))
        self.view.emptyClicked.connect(self.on_line_click); self.view.rotateRequested.connect(self.ask_rotate)
        self.view.doneClicked.connect(lambda n: self.plan and n < len(self.plan.items) and self.open_item(n))
        self.view.exampleMoved.connect(self.example_moved); self.view.examplePicked.connect(self.example_picked)
        self.view.symbolMoved.connect(self.move_symbol); self.view.gripMoved.connect(self.move_grip); self.view.arrowKey.connect(self._arrow); self.view.exampleResized.connect(self.example_resized); self.view.exampleSized.connect(self.example_sized)
        for keys, step in (([QKeySequence('+'), QKeySequence('='), QKeySequence(Qt.Key_Plus)], 1), ([QKeySequence('-'), QKeySequence(Qt.Key_Minus)], -1)):
            a = QAction(self); a.setShortcuts(keys); a.setShortcutContext(Qt.WindowShortcut)
            a.triggered.connect(lambda _=False, st=step: getattr(self, '_picked_ex', None) and self.tabs.currentIndex() == 1 and self.example_resized(self._picked_ex, st))
            self.addAction(a)
        self._toolbar(); self._docks(); self._menus()
        # big on/off switch for the builder's original drawing, pinned to the corner of the plan
        self.orig_btn = QPushButton('Show original'); self.orig_btn.setCheckable(True); self.orig_btn.setObjectName('origbtn')
        self.orig_btn.setToolTip('Flip the builder\'s original drawing on and off underneath the cleaned plan (key: O)')
        self.orig_btn.setCursor(Qt.PointingHandCursor)
        self.orig_btn.setStyleSheet('#origbtn{background:white;border:1px solid #c9d3db;border-radius:8px;padding:8px 16px;'
                                    'font-size:14px;font-weight:600;color:#1f2a33}'
                                    '#origbtn:hover{background:#edf3f7}'
                                    '#origbtn:checked{background:#4a90b8;border-color:#4a90b8;color:white}')
        self.orig_btn.toggled.connect(self._orig_toggled)
        from .icons import undo_icon
        self.undo_btn = QPushButton(); self.undo_btn.setObjectName('undobtn'); self.undo_btn.setToolTip('Undo  (⌘Z)')
        ic = undo_icon(22); ic.addPixmap(undo_icon(22, '#b8c2ca').pixmap(22, 22), QIcon.Disabled)
        self.undo_btn.setIcon(ic); self.undo_btn.setIconSize(QSize(22, 22))
        self.undo_btn.setCursor(Qt.PointingHandCursor); self.undo_btn.clicked.connect(self.undo)
        self.undo_btn.setStyleSheet('#undobtn{background:white;border:1px solid #c9d3db;border-radius:8px;padding:2px 12px}'
                                    '#undobtn:hover{background:#edf3f7}')
        corner = QWidget(); ch = QHBoxLayout(corner); ch.setContentsMargins(0, 0, 0, 0); ch.setSpacing(8)
        ch.addWidget(self.undo_btn); ch.addWidget(self.orig_btn); self._corner = corner
        self.undo_btn.setFixedHeight(self.orig_btn.sizeHint().height())
        self.view.set_corner_widget(corner); self.orig_btn.hide(); self.undo_btn.hide()
        a = QAction(self); a.setShortcut(QKeySequence('O')); a.triggered.connect(lambda: self.orig_btn.isVisible() and self.orig_btn.toggle())
        self.addAction(a)
        self.setAcceptDrops(True); self._overlay = DropOverlay(self)
        self.resize(1500, 950)
        self._undo = []
        self.file_name = ''; self.plan: Plan | None = None; self.editing = None   # editing: index of the plan area being redone
        from .auto import AutoCleaner
        self.auto_cleaner = AutoCleaner(self); self._auto_dialog = None
        self.statusBar().showMessage('Click New plan to start.')

    # ---------- layout
    def _toolbar(self):
        tb = QToolBar('Main'); tb.setMovable(False); self.addToolBar(tb)
        # only before a plan is open; once in a plan they're in the File menu
        self.new_btn = _big('New plan…', primary=True); self.new_btn.clicked.connect(lambda: self.new_cleanup()); self.new_act_tb = tb.addWidget(self.new_btn)
        self.open_btn = _big('Open plan…'); self.open_btn.clicked.connect(self.open_plan_dialog); self.open_act_tb = tb.addWidget(self.open_btn)
        # Auto mode: the whole PDF at once (manual mode, a box at a time, stays as it is)
        self.auto_btn = _big('Auto mode…'); self.auto_btn.clicked.connect(self.open_auto)
        self.auto_btn.setToolTip('Find every plan, elevation and section in the PDF by itself; you look the boxes over, then they\'re all cleaned')
        tb.addWidget(self.auto_btn)
        self.info = QLabel(''); self.info.setStyleSheet('font-size:14px;padding-left:12px'); tb.addWidget(self.info)
        self.names_btn = QPushButton('Plan Names'); self.names_btn.setCursor(Qt.PointingHandCursor)
        self.names_btn.setToolTip('Plan name, community and elevation names (they fill the template\'s labels)')
        self.names_btn.setStyleSheet('QPushButton{border:1px solid #c9d3db;border-radius:12px;padding:3px 12px;background:white;font-size:13px}'
                                     'QPushButton:hover{background:#edf3f7}')
        self.names_btn.clicked.connect(self.edit_names); self.names_act_tb = tb.addWidget(self.names_btn); self.names_act_tb.setVisible(False)
        spacer = QWidget(); spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred); tb.addWidget(spacer)
        self.save_btn = _big('Export DWGs', primary=True); self.save_btn.clicked.connect(self.save_plan_dwg); self.save_btn.setEnabled(False)
        self.save_btn.setToolTip('The last step: plans and options go on your master template, elevations in their own drawing')
        tb.addWidget(self.save_btn)
        from .style import asset
        g = asset('gear.svg')
        b = _big('' if g else '\u2699\ufe0e'); b.setToolTip('Settings  (⌘,)')
        if g: b.setIcon(QIcon(str(g))); b.setIconSize(QSize(24, 24))
        side = self.save_btn.sizeHint().height()                     # a square, as tall as Export DWGs
        b.setStyleSheet('QPushButton{font-size:24px;font-weight:400;padding:0px}'); b.setFixedSize(side, side)
        b.clicked.connect(self.open_settings); tb.addWidget(b)

    def _menus(self):
        """A normal menu bar (on a Mac it sits at the top of the screen)."""
        mb = self.menuBar()
        def act(menu, text, fn, key=None, role=None, tip=''):
            a = QAction(text, self); a.triggered.connect(lambda *_: fn())
            if key: a.setShortcut(QKeySequence(key))
            if role is not None: a.setMenuRole(role)
            if tip: a.setStatusTip(tip)
            menu.addAction(a); return a
        m = mb.addMenu('File')
        act(m, 'New plan…', self.new_cleanup, QKeySequence.New)
        act(m, 'Open plan…', self.open_plan_dialog, QKeySequence.Open)
        self.recent_menu = m.addMenu('Open recent'); self.recent_menu.aboutToShow.connect(self._fill_recent)
        m.addSeparator()
        act(m, 'Add files to this plan…', self.add_files)
        act(m, 'Auto mode…', self.open_auto, tip='Find and clean every drawing in the plan\'s PDFs')
        act(m, 'Plan names…', self.edit_names)
        m.addSeparator()
        self.save_act = act(m, 'Export DWGs', self.save_plan_dwg, QKeySequence.Save, tip='Last step: write the plan into your drawings')
        m.addSeparator()
        self.publish_act = act(m, 'Publish Update…', self.publish_update, tip='Send this version to everyone on the team')
        m.addSeparator()
        act(m, 'Settings…', self.open_settings, QKeySequence.Preferences, QAction.NoRole)     # stays in File, also on a Mac
        act(m, 'Settings…', self.open_settings, None, QAction.PreferencesRole)                # the Mac's app menu (moved there, so not shown twice)
        act(m, 'Quit', self.quit_app, QKeySequence.Quit, QAction.QuitRole)
        m = mb.addMenu('Edit')
        act(m, 'Undo', self.undo, QKeySequence.Undo, tip='Undo the last change in the review (Looks right, a symbol type, a delete)')
        m = mb.addMenu('View')
        act(m, 'Fit to window', self.view.fit, 'F')
        act(m, 'Zoom in', lambda: self.view.zoom(1.25), QKeySequence.ZoomIn)
        act(m, 'Zoom out', lambda: self.view.zoom(0.8), QKeySequence.ZoomOut)
        act(m, 'Show original on/off', lambda: self.orig_btn.isVisible() and self.orig_btn.toggle())
        m = mb.addMenu('Builders')
        act(m, 'Builder Settings…', self.manage_builders, tip='See every builder; change what to show, rename, archive or delete')
        self.teach_act = act(m, 'Teach this Builder…', self.open_teach, QKeySequence('Ctrl+T'), tip='All of this builder\'s taught symbols, to check, change or delete')
        m = mb.addMenu('Help')
        act(m, 'Tutorial', self.start_tour, tip='A step-by-step tour of Plan Cleanup')
        act(m, 'Report a Problem…', self.report_problem, tip='Send the admin what went wrong, with a picture of the screen and the sheet')
        self.reports_act = act(m, 'Open Reports Folder', self.open_reports, tip='Problems your team reported')
        act(m, 'About Plan Cleanup', self.about, None, QAction.AboutRole)
        self.apply_role()

    def _fill_recent(self):
        self.recent_menu.clear()
        saved = Plan.list_saved()[:10]
        if not saved: a = self.recent_menu.addAction('(no saved plans yet)'); a.setEnabled(False); return
        for name, folder, _, builder in saved:
            a = self.recent_menu.addAction(f'{name}  ({builder})' if builder else name); a.triggered.connect(lambda *_, f=folder: self.open_plan(f))

    def quit_app(self):
        """Quit, even with a window like New plan open: close it first, then the app."""
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QTimer
        for w in QApplication.topLevelWidgets():
            if isinstance(w, QDialog) and w.isVisible(): w.reject()
        def _close():
            if self.close(): QApplication.instance().quit()     # (a window's own wait loop could hold the app open)
        QTimer.singleShot(0, _close)

    def manage_builders(self):
        self._settings_tab = 2
        try: self.open_settings()
        finally: self._settings_tab = None

    def builders_changed(self, name=None, old=None):
        """A builder was edited, renamed, archived or deleted in Settings."""
        if not self.profile: return
        cur = safe_name(self.profile.name)
        if old and old == cur:
            self.set_builder(name if name else None)
            if self.plan: self.plan.builder = name or ''; self.plan.save()
        elif name and name == cur: self.set_builder(name)

    def current_builder_settings(self):
        if not self.admin(): self.manage_builders(); return
        if not self.profile:
            QMessageBox.information(self, 'Builder settings', 'No builder is chosen yet. Start or open a plan first, or use Builders ▸ Manage builders….'); return
        edit_builder_settings(self.settings, self.profile.name, self)
        self.set_builder(self.profile.name)

    def update_info(self):
        parts = []
        if self.profile: parts.append(f'<b>Builder:</b> {self.profile.name}')
        if self.plan: parts.append(f'<b>Plan:</b> {self.plan.name}')
        if self.sheet: parts.append(f'<b>Sheet:</b> {getattr(self.sheet, "label", self.sheet.title)}')
        self.info.setText('&nbsp;&nbsp;&nbsp;'.join(parts))

    def _docks(self):
        from .grouped import SheetList
        self.pages = SheetList(); self.pages.setObjectName('sheets'); self.pages.setFixedWidth(190)
        self.pages.setContextMenuPolicy(Qt.CustomContextMenu); self.pages.customContextMenuRequested.connect(self._pages_menu)
        self.pages.sheetChanged.connect(self.on_page)
        # clicking the sheet you're on (in the review, say) goes back to that sheet, ready for the next box
        self.pages.itemClicked.connect(lambda it: (self.result is not None or self.editing is not None or self.tabs.currentIndex() != 0)
                                       and self.pages.row(it) >= 0 and self.on_page(self.pages.row(it)))
        side = QWidget(); sv = QVBoxLayout(side); sv.setContentsMargins(10, 10, 6, 10)
        hdr = QLabel('<b>Sheets</b>'); hdr.setStyleSheet('font-size:15px')
        xb = QToolButton(); xb.setText('✕'); xb.setFixedSize(22, 22); self.remove_pdf_btn = xb
        xb.setToolTip('Remove the selected sheet\'s file from this plan (added by mistake). Areas already cleaned from it stay.')
        xb.setStyleSheet('QToolButton{border:1px solid #c9d3db;border-radius:11px;background:white;color:#b5541c;font-weight:700;font-size:11px}'
                         'QToolButton:hover{background:#fbeee6}')
        xb.clicked.connect(lambda: self.remove_file_of(self.pages.currentRow()))
        hr = QHBoxLayout(); hr.setContentsMargins(0, 0, 0, 0); hr.addWidget(hdr); hr.addStretch(1); hr.addWidget(xb); sv.addLayout(hr)
        sv.addWidget(self.pages, 3)
        hdr = QLabel('<b>Cleaned Up Plans</b>'); hdr.setStyleSheet('font-size:15px;margin-top:8px'); sv.addWidget(hdr)
        self.items = QListWidget(); self.items.setObjectName('planitems')
        self._items_folded = set()
        self.items.itemClicked.connect(self._fold_items)
        self.items.itemClicked.connect(lambda it: it.data(Qt.UserRole) is not None and it.data(Qt.UserRole) != self.editing
                                       and self.open_item(it.data(Qt.UserRole)))
        self.items.setContextMenuPolicy(Qt.CustomContextMenu); self.items.customContextMenuRequested.connect(self._items_menu)
        self.items.itemDoubleClicked.connect(lambda it: it.data(Qt.UserRole) is not None and self.rename_item(it.data(Qt.UserRole)))
        sv.addWidget(self.items, 2)
        from PySide6.QtWidgets import QAbstractItemView
        self.items.setDragDropMode(QAbstractItemView.InternalMove)        # drag an area up or down to reorder
        self.items.model().rowsMoved.connect(lambda _p, a, _e, _d, row: QTimer.singleShot(0, lambda: self._item_dragged(a, row)))
        row = QHBoxLayout(); row.setSpacing(4)
        for txt, fn, tipx in [('Remove', self.remove_item, 'Take this area out of the plan')]:
            b = QPushButton(txt); b.setToolTip(tipx); b.clicked.connect(fn); b.setProperty('round', True); row.addWidget(b)
        b = QPushButton('Add Files…'); b.setProperty('round', True); b.setToolTip('Add more of the builder\'s PDFs or DWGs to this plan'); b.clicked.connect(self.add_files); row.addWidget(b)
        sv.addLayout(row)
        self.saved_lbl = QLabel(''); self.tpl_lbl = QLabel('')       # not shown: the panel stays uncluttered
        self.pages.setFixedWidth(QWIDTH := 200); side.setFixedWidth(QWIDTH + 16)        # narrow: the plan gets the room
        d = QDockWidget('', self); d.setTitleBarWidget(QWidget()); d.setWidget(side); d.setFeatures(QDockWidget.NoDockWidgetFeatures)
        self.addDockWidget(Qt.LeftDockWidgetArea, d); self.sheet_dock = d
        self._thumb_queue = []; self._thumb_timer = QTimer(self); self._thumb_timer.timeout.connect(self._next_thumb)
        self.tabs = QTabWidget(); self.tabs.setMinimumWidth(430); self.tabs.tabBar().hide()
        self.tabs.addTab(self._tab_area(), 'Plan area')
        self.tabs.addTab(self._tab_setup(), 'Builder setup')
        self.tabs.addTab(self._tab_review(), 'Review')
        self.tabs.currentChanged.connect(self._fit_panel)
        self.tabs.currentChanged.connect(lambda i: i == 1 and getattr(self, '_setup_stale', False) and self._fill_setup_now())
        self.tabs.currentChanged.connect(lambda i: i == 1 and self._can_teach() and self.view.mode != 'teach' and (self.view.set_mode('teach'), self.show_ex_markers()))
        d = QDockWidget('', self); d.setTitleBarWidget(QWidget()); d.setWidget(self.tabs); d.setFeatures(QDockWidget.NoDockWidgetFeatures)
        self.addDockWidget(Qt.RightDockWidgetArea, d); self.right_dock = d; self._fit_panel(self.tabs.currentIndex())

    def _fit_panel(self, i):
        """Step 1 needs little room, so the plan gets it; the review and Teach pages need their buttons."""
        w = 300 if i in (0, 2) else 430
        self.tabs.setMinimumWidth(w); self.tabs.setMaximumWidth(w if i in (0, 2) else 16777215)
        if getattr(self, 'right_dock', None) is not None: self.resizeDocks([self.right_dock], [w], Qt.Horizontal)

    def _step(self, n, title, text):
        l = QLabel(f'<div style="font-size:12px;color:#4a90b8;font-weight:700;letter-spacing:1px">STEP {n} OF 2</div>' if n else '<div></div>'
                   f'<div style="font-size:18px;font-weight:700;margin:2px 0 6px 0">{title}</div>'
                   f'<div style="color:#444">{text}</div>')
        l.setWordWrap(True); return l

    def _tab_area(self):
        w = QWidget(); v = QVBoxLayout(w)
        v.addWidget(self._step(1, 'Draw a box around the plan',
                               'Drag a box around the floor plan you want to clean. Leave out the legend, notes, '
                               'title block and option plans. Not right? Just drag a new box.<br><br>'
                               'Pinch or use the mouse wheel to zoom. Scroll with two fingers, hold the space bar, or use the middle mouse button to move around.'))
        self.area_lbl = QLabel(''); self.area_lbl.setWordWrap(True); v.addWidget(self.area_lbl)
        grid = QGridLayout(); grid.setColumnStretch(1, 1); grid.setHorizontalSpacing(8)     # both dropdowns the same width
        grid.addWidget(QLabel('This is'), 0, 0)
        self.mode_cb = QComboBox(); self.mode_cb.addItem('Found automatically', 'auto')
        self.mode_cb.addItem('An electrical plan', 'plan'); self.mode_cb.addItem('An option', 'option')
        self.mode_cb.addItem('A blank plan (no electrical)', 'blank'); self.mode_cb.addItem('An elevation', 'elevation')
        self.mode_cb.addItem('A building section', 'section')
        self.mode_cb.setToolTip('An elevation is recognised by its title (FRONT ELEVATION...). Pick it yourself if the title isn\'t in your box.')
        grid.addWidget(self.mode_cb, 0, 1)
        grid.addWidget(QLabel('Scale'), 1, 0)
        self.scale_area = QComboBox(); self.scale_area.addItem('From the sheet', 0)
        for n, k in SCALES: self.scale_area.addItem(n, k)
        self.scale_area.addItem('Measure from a dimension…', -1)        # always last: starts Measure the Scale
        self._scale_prev = 0
        self.scale_area.activated.connect(self._scale_picked)
        self.scale_area.setToolTip('Read from the SCALE note inside your box. With no note there, the builder\'s usual scale is used. '
                                   'Pick one to set it for this area yourself.')
        grid.addWidget(self.scale_area, 1, 1)
        self.measure_btn = QPushButton('Measure the Scale…'); self.measure_btn.setStyleSheet('font-size:12px')
        self.measure_btn.setToolTip('For sheets printed smaller than their scale says: click both ends of a dimension '
                                    'on the plan and type its length, and the true scale is worked out.')
        self.measure_btn.clicked.connect(self.start_measure); grid.addWidget(self.measure_btn, 2, 1, Qt.AlignLeft)
        self.measure_btn.hide()                                          # shown with the printed-small warning; else in the Scale list
        self.shrunk_lbl = QLabel(''); self.shrunk_lbl.setWordWrap(True); self.shrunk_lbl.hide()
        self.shrunk_lbl.setStyleSheet('color:#b5541c;font-size:12px'); grid.addWidget(self.shrunk_lbl, 3, 0, 1, 2); v.addLayout(grid)
        self.mode_cb.currentIndexChanged.connect(lambda _: self._check_shrunk())
        self.mode_cb.currentIndexChanged.connect(lambda _: QTimer.singleShot(0, self._prestart))
        self._mode_picked = False                 # This is picked by you (not guessed from the title)
        self.mode_cb.activated.connect(lambda _: setattr(self, '_mode_picked', True))
        self.scale_area.currentIndexChanged.connect(lambda _: self._check_shrunk())
        for cb in (self.mode_cb, self.scale_area): cb.setStyleSheet('QComboBox{font-size:12px;padding:5px 22px 5px 8px}')
        self.clean_btn = _big('Clean up this area', primary=True); self.clean_btn.setEnabled(False)
        self.clean_btn.clicked.connect(self.clean_clicked); v.addWidget(self.clean_btn)
        self.prog = QWidget(); pv = QVBoxLayout(self.prog); pv.setContentsMargins(0, 8, 0, 0)
        self.prog_lbl = QLabel(''); pv.addWidget(self.prog_lbl)
        self.prog_bar = QProgressBar(); self.prog_bar.setRange(0, 0); self.prog_bar.setTextVisible(False); self.prog_bar.setFixedHeight(8); pv.addWidget(self.prog_bar)
        self.prog_cancel = QPushButton('Cancel'); pv.addWidget(self.prog_cancel, 0, Qt.AlignLeft)
        self.prog.hide(); v.addWidget(self.prog)
        v.addStretch(); return w

    def clean_clicked(self):
        if self.profile is not None and not (self.profile.symbols or self.profile.dwg_block_map) and self.admin():
            self.open_teach(); return           # new builder: teach symbols first
        self.run_clean()

    def _tab_setup(self):
        w = QWidget(); v = QVBoxLayout(w)
        row = QHBoxLayout(); back = QPushButton('← Back'); back.setToolTip('Leave teaching and go back to where you were')
        back.setStyleSheet('QPushButton{border:1px solid #c9d3db;border-radius:10px;padding:2px 10px;background:white;font-size:12px;color:#4b5a66}'
                           'QPushButton:hover{background:#eef4f8}')
        back.clicked.connect(self.close_teach); row.addWidget(back); row.addStretch()
        helpb = QToolButton(); helpb.setText('?'); helpb.setFixedSize(22, 22); helpb.setToolTip(TEACH_HELP)
        helpb.setStyleSheet('QToolButton{border:1px solid #c9d3db;border-radius:11px;background:white;color:#4a90b8;font-weight:700;font-size:12px}'
                            'QToolButton:hover{background:#eef4f8}')
        helpb.clicked.connect(lambda: QToolTip.showText(helpb.mapToGlobal(helpb.rect().bottomLeft()), TEACH_HELP, helpb))
        row.addWidget(helpb); v.addLayout(row)
        t = QLabel('Teach this Builder'); t.setStyleSheet('font-size:18px;font-weight:700;margin:2px 0 4px 0'); v.addWidget(t)
        row = QHBoxLayout(); row.addWidget(QLabel('Drawing scale')); self.scale_cb = QComboBox(); self.scale_cb.addItems([s[0] for s in SCALES])
        self.scale_cb.currentIndexChanged.connect(self.on_scale); row.addWidget(self.scale_cb); v.addLayout(row)
        self.teach_tabs = QTabWidget(); self.teach_tabs.setObjectName('pilltabs')
        sym_w = QWidget(); sv = QVBoxLayout(sym_w); sv.setContentsMargins(0, 8, 0, 0)
        role_w = QWidget(); rv = QVBoxLayout(role_w); rv.setContentsMargins(0, 8, 0, 0)
        self.roles_lbl = QLabel('Line types on this plan'); rv.addWidget(self.roles_lbl)
        self.roles = QTableWidget(0, 3); self.roles.setHorizontalHeaderLabels(['Line type', 'Count', 'What it is'])
        self.roles.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch); self.roles.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents); self.roles.horizontalHeader().setSectionResizeMode(2, QHeaderView.Fixed); self.roles.setColumnWidth(2, 175); self.roles.verticalHeader().hide()
        self.roles.itemSelectionChanged.connect(self.on_role_select); self.roles.cellClicked.connect(self._role_clicked)
        self.roles.setSelectionBehavior(QTableWidget.SelectRows); self.roles.setSelectionMode(QTableWidget.SingleSelection)
        rv.addWidget(self.roles, 1)
        self.sym_lbl = QLabel('Symbol examples'); sv.addWidget(self.sym_lbl)
        # a checklist while setting up a builder: every symbol type on the list not taught yet
        # walks through the symbol list one type at a time: 'Click a Switch on the plan', or Not Used / Skip
        self.guide = QFrame(); self.guide.setObjectName('guide')
        self.guide.setStyleSheet('#guide{background:#fff7e6;border:1px solid #f0d9a8;border-radius:8px}QLabel{background:transparent;color:#5c4a12}')
        gv = QVBoxLayout(self.guide); gv.setContentsMargins(10, 8, 10, 8); gv.setSpacing(6)
        self.todo_lbl = QLabel(''); self.todo_lbl.setWordWrap(True); gv.addWidget(self.todo_lbl)
        grow = QHBoxLayout(); grow.setSpacing(6)
        self.guide_no = QPushButton('Not Used by This Builder'); self.guide_no.setProperty('round', True)
        self.guide_no.setToolTip('This builder never draws this symbol: don\'t ask again'); self.guide_no.clicked.connect(self.guide_not_used)
        self.guide_skip = QPushButton('Skip for Now'); self.guide_skip.setProperty('round', True); self.guide_skip.clicked.connect(self.guide_skip_one)
        for b in (self.guide_no, self.guide_skip): b.setCursor(Qt.PointingHandCursor); grow.addWidget(b)
        grow.addStretch(); gv.addLayout(grow)
        sv.addWidget(self.guide)
        self.examples = QTableWidget(0, 3); self.examples.setHorizontalHeaderLabels(['Builder symbol', 'Is a…', ''])
        self.examples.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch); self.examples.verticalHeader().hide()
        self.examples.setSelectionBehavior(QTableWidget.SelectRows)
        self.examples.setIconSize(QPixmap(56, 56).size()); sv.addWidget(self.examples, 1)
        self.teach_tabs.addTab(sym_w, 'Symbols'); self.teach_tabs.addTab(role_w, 'Lines && Layers')
        self.teach_tabs.currentChanged.connect(lambda i: i == 0 and self.roles.clearSelection())
        self.teach_tabs.currentChanged.connect(lambda i: i == 1 and getattr(self, '_roles_stale', False) and self._fill_roles_now())   # leaving line types: stop highlighting
        v.addWidget(self.teach_tabs, 1)
        self.examples.cellClicked.connect(self.goto_example)
        self.examples.itemSelectionChanged.connect(lambda: self.view.select_ex_marker(
            self.examples.item(self.examples.currentRow(), 0).data(Qt.UserRole) if self.examples.currentRow() >= 0 and self.examples.item(self.examples.currentRow(), 0) else None))
        a = QAction(self.examples); a.setShortcuts([QKeySequence.Delete, QKeySequence(Qt.Key_Backspace)])
        a.setShortcutContext(Qt.WidgetShortcut); a.triggered.connect(self.remove_example); self.examples.addAction(a)
        self.teach_btn = QPushButton('Click a symbol to teach it'); self.teach_btn.clicked.connect(self.start_teach); self.teach_btn.hide()
        self.teach_done = _big('Done', primary=True); self.teach_done.clicked.connect(self.save_and_clean); v.addWidget(self.teach_done)
        return w

    def admin(self):
        return self.settings.is_admin()

    def apply_role(self):
        """Employees use the builders as the admin set them up: no teaching, no builder changes."""
        if hasattr(self, 'teach_act'): self.teach_act.setVisible(self.admin())
        if hasattr(self, 'reports_act'): self.reports_act.setVisible(self.admin() and bool(self.settings.team_dir()))
        if hasattr(self, 'publish_act'):
            import pc_update
            self.publish_act.setVisible(self.admin() and bool(self.settings.team_dir()) and pc_update.from_source())

    def build_info(self):
        try:
            import pc_update
            b = pc_update.installed()
            return 'your own copy' if pc_update.from_source() else (f'build {b["stamp"]}' if b.get('stamp') else 'first download')
        except Exception: return ''

    def about(self):
        team = self.settings.team_dir()
        QMessageBox.about(self, 'About Plan Cleanup',
                          f'<b>Plan Cleanup {shown_version()}</b> ({self.build_info()})<br><br>'
                          f'{"Admin: teaches builders and publishes updates." if self.admin() else "Builders are set up by the admin."}<br>'
                          f'Team folder: {team if team else "not set (Settings ▸ General)"}<br><br>'
                          f'Last update check: {self._last_check()}<br><br>'
                          f'<span style="color:#6b7a86;font-size:11px">{self._libs()}</span>')

    def _libs(self):
        """The versions that change results (the text reader most of all), so two computers can be compared."""
        import platform
        from importlib import metadata
        out = [f'Python {platform.python_version()} {platform.machine()}']
        for n in ('numpy', 'opencv-python-headless', 'opencv-python', 'onnxruntime', 'rapidocr-onnxruntime', 'rapidocr',
                  'pymupdf', 'PySide6', 'shapely', 'pyclipper', 'ezdxf'):
            try: out.append(f'{n} {metadata.version(n)}')
            except Exception: pass
        return ', '.join(out)

    def _last_check(self):
        try:
            import pc_update
            return pc_update.last_check() or 'none yet'
        except Exception: return 'unknown'

    def first_run_checks(self):
        """An employee's first launch: join the team folder by itself, and point them to the ODA converter if it's missing."""
        try:
            import pc_update
            if not self.settings.team_folder and not pc_update.from_source():
                f = Settings.find_team_folder()
                if f:
                    self.settings.team_folder = f; self.settings.load_team(); self.settings.save(); self.apply_role()
                    self.statusBar().showMessage(f'Connected to the team folder: {f}', 8000)
        except Exception: pass
        if not (self.settings.oda_path or oda.find_converter()):
            from planclean.profile import config_dir
            flag = config_dir() / 'oda_asked'
            if not flag.exists():
                try: flag.write_text('1')
                except Exception: pass
                box = QMessageBox(QMessageBox.Information, 'One more thing to install',
                                  'Plan Cleanup uses the free ODA File Converter to read and write DWG files.\n\n'
                                  'Install it once, then reopen Plan Cleanup.', parent=self)
                get = box.addButton('Download ODA File Converter', QMessageBox.AcceptRole); box.addButton('Later', QMessageBox.RejectRole)
                box.exec()
                if box.clickedButton() is get:
                    from PySide6.QtGui import QDesktopServices
                    from PySide6.QtCore import QUrl
                    QDesktopServices.openUrl(QUrl('https://www.opendesign.com/guestfiles/oda_file_converter'))

    def start_tour(self, then=None):
        from .tour import Tour
        self._tour = Tour(self, on_done=then)

    def report_problem(self):
        """A folder in the team's Reports: what they wrote, a picture of the window, and the sheet with their box."""
        shot = self.grab()                            # before the dialog covers anything
        d = QDialog(self); d.setWindowTitle('Report a Problem'); v = QVBoxLayout(d)
        from PySide6.QtWidgets import QPlainTextEdit
        v.addWidget(QLabel('<b>What went wrong?</b>'))
        what = QPlainTextEdit(); what.setPlaceholderText('e.g. The switch wire in the bedroom went to the outlet instead of the wall light.'); v.addWidget(what)
        v.addWidget(QLabel('What did you expect? (optional)'))
        exp = QPlainTextEdit(); exp.setMaximumHeight(70); v.addWidget(exp)
        inc = QCheckBox('Include the sheet and the box I drew, so the admin can see it exactly'); inc.setChecked(self.sheet is not None)
        inc.setEnabled(self.sheet is not None); v.addWidget(inc)
        hint = QLabel('A picture of the window is included too.'); hint.setProperty('kind', 'muted'); v.addWidget(hint)
        bb = QDialogButtonBox(); go = bb.addButton('Send', QDialogButtonBox.AcceptRole); go.setProperty('kind', 'primary')
        bb.addButton(QDialogButtonBox.Cancel); bb.accepted.connect(d.accept); bb.rejected.connect(d.reject); v.addWidget(bb)
        d.resize(560, 420)
        if d.exec() != QDialog.Accepted or not what.toPlainText().strip(): return
        import time, platform, json as _json
        from planclean.profile import config_dir
        who = os.environ.get('USERNAME') or os.environ.get('USER') or 'someone'
        base = self.settings.team_sub('Reports') or (config_dir() / 'Reports')
        words = re.sub(r'[^A-Za-z0-9 ]+', '', what.toPlainText().strip().split('\n')[0])[:40].strip()
        folder = base / f'{time.strftime("%Y-%m-%d %H%M")} {who} - {words}'.strip(' -'); folder.mkdir(parents=True, exist_ok=True)
        info = {'what': what.toPlainText().strip(), 'expected': exp.toPlainText().strip(), 'from': who,
                'when': time.strftime('%Y-%m-%d %H:%M'), 'version': shown_version(), 'build': self.build_info(),
                'computer': f'{platform.system()} {platform.release()}', 'processor': _cpu_name(), 'cores': os.cpu_count(),
                'memory_gb': _memory_gb(), 'admin': self.admin(), 'libraries': self._libs(),
                'builder': self.profile.name if self.profile else '', 'plan': self.plan.name if self.plan else '',
                'sheet': getattr(self.sheet, 'title', '') if self.sheet else '', 'box': list(self.region) if self.region else None}
        if self.result is not None:
            from collections import Counter
            info['symbols'] = dict(Counter(sym.cls for sym in self.result.symbols))
            info['needs_a_look'] = [f'{sym_label(sym.cls)}: {sym.review}' for sym in self.result.symbols if sym.review][:200]
            info['notes'] = [' / '.join(t.lines) for t in self.result.texts if t.kind == 'note'][:100]
        if self.profile is not None:
            # the builder exactly as this window was using it (an unsaved change shows up here, not in Builders)
            try:
                self.profile.save(folder / 'builder.json'); info['builder_file'] = 'builder.json'
                on_disk = Profile.load(self.settings.profile_path(self.profile.name))
                ids = {e.id for e in on_disk.symbols}
                info['examples_not_saved'] = [f'{e.cls} ({e.kind})' for e in self.profile.symbols if e.id not in ids]
            except Exception as e: info['builder_error'] = str(e)
        try: shot.save(str(folder / 'screen.png'))
        except Exception: pass
        if inc.isChecked() and self.sheet is not None:
            try:
                if getattr(self.sheet, 'kind', '') == 'pdf':
                    out = pymupdf.open(); out.insert_pdf(self.sheet.doc, from_page=self.sheet.index, to_page=self.sheet.index)
                    out.save(str(folder / 'sheet.pdf')); info['sheet_file'] = 'sheet.pdf (page 1 = ' + info['sheet'] + ')'
                info['source_file'] = Path(getattr(self.sheet.doc, 'name', '') or '').name
            except Exception as e: info['sheet_error'] = str(e)
        try:
            crash = config_dir() / 'crash.log'
            if crash.exists() and crash.stat().st_size: (folder / 'crash.log').write_text(crash.read_text(errors='replace')[-20000:])
        except Exception: pass
        lines = [f'{k}: {v}' for k, v in info.items() if k not in ('what', 'expected')]
        (folder / 'report.txt').write_text(f'WHAT WENT WRONG\n{info["what"]}\n\nEXPECTED\n{info["expected"] or "-"}\n\n' + '\n'.join(lines) + '\n')
        (folder / 'report.json').write_text(_json.dumps(info, indent=1))
        where = 'the team\'s Reports folder' if self.settings.team_dir() else str(folder)
        QMessageBox.information(self, 'Report a Problem', f'Thanks! Your report was saved to {where}.')

    def open_reports(self):
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        d = self.settings.team_sub('Reports')
        if d: QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def publish_update(self):
        import pc_update
        if not (self.admin() and self.settings.team_dir()): return
        try: head = (Path(__file__).resolve().parents[2] / '.git' / 'HEAD').read_text().strip()
        except OSError: head = ''
        if head.endswith('/auto-find-drawings'):        # the Auto mode test copy never goes out to the team
            QMessageBox.information(self, 'Publish Update', 'This is the Auto mode test version (the auto-find-drawings branch), '
                                    'so it can\'t be sent to the team.\n\nSwitch back to main to publish an update.'); return
        d = QDialog(self); d.setWindowTitle('Publish Update'); v = QVBoxLayout(d)
        v.addWidget(QLabel(f'<b>Send Plan Cleanup {pc_update.next_version()} to everyone on the team</b>'))
        from PySide6.QtWidgets import QRadioButton
        stable_rb = QRadioButton('Stable: what everyone has now, plus fixes only'); stable_rb.setChecked(True)
        all_rb = QRadioButton('Everything on this Mac, new features included')
        for b in (stable_rb, all_rb): v.addWidget(b)
        v.addWidget(QLabel('What\'s new (everyone sees this the next time they open the app). Kept for next time as you edit it:'))
        from PySide6.QtWidgets import QPlainTextEdit
        notes = QPlainTextEdit(); notes.setPlaceholderText('e.g. Wires that run under a room name now reach their light.'); v.addWidget(notes)
        drafts = UpdateNotes()
        track = lambda: 'stable' if stable_rb.isChecked() else 'everything'
        shown = {'t': track()}; notes.setPlainText(drafts.text(shown['t']))
        def swap():
            drafts.keep(shown['t'], notes.toPlainText()); shown['t'] = track(); notes.setPlainText(drafts.text(shown['t']))
        stable_rb.toggled.connect(lambda _on: swap())
        notes.textChanged.connect(lambda: drafts.keep(shown['t'], notes.toPlainText()))
        bb = QDialogButtonBox(); go = bb.addButton('Publish', QDialogButtonBox.AcceptRole); go.setProperty('kind', 'primary')
        bb.addButton(QDialogButtonBox.Cancel); bb.accepted.connect(d.accept); bb.rejected.connect(d.reject); v.addWidget(bb)
        d.resize(520, 300)
        if d.exec() != QDialog.Accepted: return
        try: info = pc_update.publish(notes.toPlainText(), stable=stable_rb.isChecked())
        except Exception as e: QMessageBox.critical(self, 'Publish Update', f'Could not publish:\n{e}'); return
        drafts.published(track(), notes.toPlainText(), info.get('version', ''))
        QMessageBox.information(self, 'Publish Update', f'Published {info["version"]} ({"stable: fixes only" if stable_rb.isChecked() else "everything on this Mac"}).\n\n'
                                'Once OneDrive has synced, anyone with Plan Cleanup open sees a bar saying an update is ready, and everyone else gets it the next time they open it.')

    def watch_updates(self):
        """Check the team folder every few minutes, so an open app tells its user when an update is waiting."""
        self._update_seen = ''
        self._update_timer = QTimer(self); self._update_timer.timeout.connect(self.check_update); self._update_timer.start(5 * 60 * 1000)
        QTimer.singleShot(60 * 1000, self.check_update)
        # the admin's computer tries the review's suggestions on exported plans, in the background (learning.py)
        self._learn_job = None
        self._learn_timer = QTimer(self); self._learn_timer.timeout.connect(self._learning_check); self._learn_timer.start(60 * 1000)
        self._learn_next = time.time() + 3 * 60

    def _learning_check(self):
        """Start the check now and then (every half hour, and soon after a plan is exported); pick up what it decided."""
        try:
            j = self._learn_job
            if j is not None:
                for k, v in j.poll():
                    if k == 'changed': self._fresh_profile()     # (its builder file changed)
                if not j.alive(): self._learn_job = None
                return
            if not self.admin() or time.time() < self._learn_next or getattr(self, '_job', None) is not None: return
            self._learn_next = time.time() + 30 * 60
            from planclean import learning
            self._learn_job = learning.CheckJob(self.settings.team_dir(), self.settings.profiles_dir()); self._learn_job.start()
        except Exception: self._learn_job = None

    def _learning_pause(self):
        """You're cleaning: the check stops and picks up later (at most one of its cleans is done again)."""
        j = getattr(self, '_learn_job', None)
        if j is None: return
        try: j.cancel()
        except Exception: pass
        self._learn_job = None; self._learn_next = time.time() + 5 * 60

    def _record_finished(self):
        """The plan was exported: what was fixed on it in the review is what the check tries suggestions on."""
        if not (self.plan and self.plan.builder): return
        from planclean import learning
        for it in self.plan.items:
            try: learning.record_finished(self.settings.team_dir(), self.plan.builder, it, self.plan.result(it))
            except Exception: pass
        self._learn_next = min(getattr(self, '_learn_next', 0), time.time() + 60)

    def check_update(self):
        try:
            import pc_update
            n = pc_update.waiting()
        except Exception: n = None
        if not n or n.get('stamp') == self._update_seen: return
        self._update_seen = n.get('stamp')
        if getattr(self, 'update_bar', None) is None:
            from PySide6.QtWidgets import QToolBar
            bar = self.update_bar = QToolBar('Update'); bar.setMovable(False); bar.setObjectName('updatebar')
            bar.setStyleSheet('#updatebar{background:#fff4d6;border:none;border-bottom:1px solid #e6cf8f;padding:4px 10px}')
            self.update_lbl = QLabel(''); self.update_lbl.setStyleSheet('font-size:14px;color:#5c4a12;background:transparent')
            bar.addWidget(self.update_lbl)
            sp = QWidget(); sp.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred); bar.addWidget(sp)
            self.update_go = QPushButton('Reopen Now'); self.update_go.setProperty('kind', 'primary'); self.update_go.setProperty('round', True)
            self.update_go.setStyleSheet('QPushButton{background:#4a90b8;color:white;border:none;border-radius:14px;padding:6px 16px;font-weight:600}QPushButton:hover{background:#3d7ba0}')
            self.update_go.setCursor(Qt.PointingHandCursor); self.update_go.clicked.connect(self.reopen_for_update); bar.addWidget(self.update_go)
            later = QPushButton('Later'); later.setFlat(True); later.setCursor(Qt.PointingHandCursor)
            later.setStyleSheet('QPushButton{border:none;background:transparent;color:#5c4a12;padding:4px 10px}')
            later.clicked.connect(lambda: bar.setVisible(False)); bar.addWidget(later)
            self.addToolBarBreak(Qt.TopToolBarArea); self.addToolBar(Qt.TopToolBarArea, bar)
        what = f' What\'s new: {n["notes"]}' if n.get('notes') else ''
        if n['kind'] == 'download':
            self.update_lbl.setText(f'Version {n.get("version", "")} is out, but it needs the new installer. Ask the admin for it.')
            self.update_go.setVisible(False)
        else:
            self.update_lbl.setText(f'<b>An update is ready</b> (version {n.get("version", "")}). Reopen Plan Cleanup to get it.{what}')
            self.update_go.setVisible(True)
        self.update_bar.setVisible(True)

    def reopen_for_update(self):
        if self.result is not None:
            if QMessageBox.question(self, 'Reopen Now', 'The area you\'re reviewing hasn\'t been added to the plan yet, so it will be lost.\n\n'
                                    'Reopen anyway?') != QMessageBox.Yes: return
        from PySide6.QtCore import QProcess
        QProcess.startDetached(sys.executable, [os.path.abspath(sys.argv[0])] + sys.argv[1:])
        QApplication.instance().quit()

    def show_update_note(self):
        try:
            import pc_update
            n = pc_update.take_note()
        except Exception: n = None
        if not n: return
        if n.get('kind') == 'updated':
            QMessageBox.information(self, 'Plan Cleanup was updated', f'You\'re now on version {n.get("version", "")}.' +
                                    (f'\n\nWhat\'s new:\n{n["notes"]}' if n.get('notes') else ''))
        elif n.get('kind') == 'download':
            QMessageBox.information(self, 'New version needs a download', f'Version {n.get("version", "")} needs the new full download, '
                                    'so this one wasn\'t updated. Ask the admin for the new download link.')

    def open_teach(self):
        if not self.admin():
            QMessageBox.information(self, 'Teach this Builder', 'Teaching builders is done by the admin, so everyone\'s plans stay the same.\n\n'
                                    'If a symbol keeps coming out wrong, send it with Help ▸ Report a Problem.'); return
        if not self.profile: QMessageBox.information(self, 'Teach symbols', 'Start or open a plan first.'); return
        self._teach_from = self.tabs.currentIndex() if self.tabs.currentIndex() != 1 else 0
        self._setup_stale = True; self.tabs.setCurrentIndex(1)
        if self._setup_stale: self._fill_setup_now()                # the builder's whole list, fresh
        # from the review: Done goes back to it, your fixes kept (Redo clean cleans again with what you taught)
        # no box needed: teaching reads the drawing around each click
        if self._can_teach(): self.view.clear_overlay(); self.view.page_item and self.view.page_item.setOpacity(1.0); self.view.set_mode('teach')
        self.show_ex_markers()
        self.statusBar().showMessage('Click the centre of a builder symbol to teach it. Green boxes are ones already taught.')
        QTimer.singleShot(0, self._offer_measure_first)

    def _offer_measure_first(self):
        """Teaching a builder whose sheets look printed small (a 24x36 sheet on letter paper): measure the true scale
        first, so the symbols are learned at full size. Asked once per PDF."""
        if not (self._can_teach() and self.profile) or self._print_factor() != 1.0: return
        asked = self.__dict__.setdefault('_asked_shrunk', set())
        if self.sheet.path in asked: return
        r = self.sheet.page.rect
        from planclean.vec import printed_small
        try: found = printed_small(self.sheet.page)
        except Exception: found = None
        if found is None and max(r.width, r.height) / 72 * self.profile.inches_per_pt * 72 / 12 >= 50: return    # big enough for a house at its scale
        asked.add(self.sheet.path)
        W, H = sorted((r.width / 72, r.height / 72))
        if found:                    # the sheet's own border has a standard sheet's shape: how much it was shrunk is known
            f, (a, c) = found
            b = QMessageBox(QMessageBox.Question, 'Sheets Printed Small',
                            f'{self.profile.name}\'s sheets are {a}" × {c}" drawings shrunk onto {W:.1f}" × {H:.1f}" paper '
                            f'({100 / f:.0f}% of full size), so the scale printed on them isn\'t true.\n\n'
                            f'Scale them back up to {a}" × {c}" so symbols and sizes come out right?', parent=self)
            use = b.addButton(f'Scale Up to {a}" × {c}"', QMessageBox.AcceptRole); go = b.addButton('Measure a Dimension', QMessageBox.ActionRole)
            b.addButton('Not Now', QMessageBox.RejectRole); b.setDefaultButton(use); b.exec()
            if b.clickedButton() is use:
                self.profile.print_factor = round(f, 4); self.save_profile(); self.teacher = None
                self._show_sheet_scale(); self._check_shrunk()
                self.statusBar().showMessage(f'{self.profile.name}\'s sheets are read at full size ({100 / f:.0f}% prints).', 8000)
            elif b.clickedButton() is go: self._measure_keep_default = True; self.start_measure()
            return
        f = 1 / min(W / 24, H / 36)                                   # a 24x36 (ARCH D) sheet shrunk to fit this paper
        b = QMessageBox(QMessageBox.Question, 'Sheets Printed Small',
                        f'These sheets look printed smaller than full size, perhaps a 24" × 36" sheet shrunk onto {W:.1f}" × {H:.1f}" paper '
                        f'(to {100 / f:.0f}%).\n\nBefore teaching symbols, measure one dimension so the app reads {self.profile.name}\'s sheets '
                        'at their true size. Short dimensions are fine: your clicks snap to its tick marks.', parent=self)
        go = b.addButton('Measure a Dimension', QMessageBox.AcceptRole); arch = b.addButton('Guess 24" × 36"', QMessageBox.ActionRole)
        b.addButton('Not Now', QMessageBox.RejectRole); b.setDefaultButton(go)
        b.exec()
        if b.clickedButton() is arch:
            self.profile.print_factor = round(f, 3); self.save_profile(); self.teacher = None
            self._show_sheet_scale(); self._check_shrunk()
            self.statusBar().showMessage(f'{self.profile.name}\'s sheets are read at full size ({100 / f:.0f}% prints). Change it any time with Measure the Scale.', 8000)
        elif b.clickedButton() is go: self._measure_keep_default = True; self.start_measure()

    def _can_teach(self):
        return bool(self.sheet is not None and getattr(self.sheet, 'kind', '') == 'pdf' and getattr(self.sheet, 'page', None) is not None)

    def close_teach(self):
        self.roles.clearSelection(); self.view.remove_ex_marker(); self._picked_ex = None
        if self.view.mode == 'teach': self.view.set_mode('review' if self.result else 'box')
        self.tabs.setCurrentIndex(2 if self.result else getattr(self, '_teach_from', 0) or 0)
        if self.result: self.draw_result()

    def builder_settings(self):
        if not self.profile: QMessageBox.information(self, 'Builder', 'Choose or create a builder first.'); return
        if BuilderSettingsDialog(self.profile, self).exec() == QDialog.Accepted:
            self.save_profile()
            if self.sheet: self.run_clean()

    def save_and_clean(self):
        """Done on the Teach page: save what was taught and go back. Nothing is cleaned (there may be no box yet)."""
        self.save_profile()
        self.view.remove_ex_marker(); self._picked_ex = None
        self.close_teach()
        if self.result: msg = 'Saved. Click Redo Clean to clean this area again with the symbols you taught.'
        elif self.region: msg = 'Saved. Click Clean up this plan when you\'re ready.'
        else: msg = 'Saved.'
        self.statusBar().showMessage(msg, 8000)

    def _tab_review(self):
        w = QWidget(); v = QVBoxLayout(w); w.setObjectName('reviewtab'); w.setStyleSheet('#reviewtab QPushButton{padding:7px 8px}')
        v.addWidget(self._step(2, 'Check it and add it to the plan', 'Anything the app wasn\'t sure about is in <span style="color:#d00000">red</span> and listed below. '
                               'Click an item to jump to it, then change its type, delete it, or mark it as right. '
                               'To get rid of an extra line or arrow, click it on the plan and press Delete.'))
        # what the area is, on one line: Electrical plan · Main (· which elevation, when the plan has more than one)
        row = QHBoxLayout()
        self.area_type = QComboBox(); self.area_type.addItems(AREA_TYPES[:1] + ['Blank plan'] + AREA_TYPES[1:]); self.area_type.setToolTip('What this area is on the master template'); row.addWidget(self.area_type, 3)
        for cb in (self.area_type,):
            cb.setStyleSheet('QComboBox{font-size:12px;padding:5px 22px 5px 8px}')
        self.area_type.activated.connect(self.area_type_changed)
        self.level_lbl = QLabel('')                  # kept for older code paths; the level combo speaks for itself
        self.level_cb = QComboBox(); [self.level_cb.addItem(n, n) for n in LEVELS]
        self.level_cb.setToolTip('Which floor. Floors of one plan go side by side on the template, left to right: upper, main, lower. '
                                 'It\'s read from the sheet title (2ND FLOOR, BASEMENT...); change it if it\'s wrong.')
        row.addWidget(self.level_cb, 2)
        for cb in (self.level_cb, self.elev_cb if hasattr(self, 'elev_cb') else None):
            if cb is not None: cb.setStyleSheet('QComboBox{font-size:12px;padding:5px 22px 5px 8px}')
        self.for_lbl = QLabel('')
        self.elev_cb = QComboBox(); self.elev_cb.setToolTip('Which elevation it goes with on the master template. It\'s set from the PDF\'s '
                     'elevation (right-click a sheet: Set Elevation of This PDF), or from an elevation name inside your box. '
                     'Not set: a plan goes in the first empty elevation box.')
        v.addLayout(row); v.addWidget(self.elev_cb)
        self.elev_cb.setStyleSheet('QComboBox{font-size:12px;padding:5px 22px 5px 8px}')
        self.area_type.currentTextChanged.connect(lambda t: self.level_cb.setVisible(t in ('Electrical plan', 'Blank plan')))
        self.area_type.currentTextChanged.connect(lambda t: hasattr(self, 'copy_btn') and self.copy_btn.setVisible(t == 'Blank plan'))
        self.summary = QLabel(''); self.summary.setWordWrap(True); v.addWidget(self.summary)
        self.summary.setProperty('kind', 'muted')
        self.show_removed = QCheckBox('Show what was removed (faded red)'); self.show_removed.toggled.connect(self.draw_result); self.show_removed.hide()   # state only: View ▸ Show what was removed (X)
        self.show_orig = QCheckBox('Show the builder\'s whole sheet underneath'); self.show_orig.setChecked(False); self.show_orig.toggled.connect(lambda on: self.orig_btn.setChecked(on) if self.orig_btn.isChecked() != on else self.draw_result()); self.show_orig.hide()   # state only: the Show original (O) button is the control
        self.review_tabs = QTabWidget(); self.review_tabs.setObjectName('pilltabs')
        self.review = QListWidget(); self.review.itemClicked.connect(self.on_review_item); self.review.setWordWrap(True)
        self.flags = QListWidget(); self.flags.setWordWrap(True); self.flags.itemClicked.connect(lambda it: self.on_pick(it.data(Qt.UserRole), zoom=True, ask=False))
        self.flags.setToolTip('Things to fix by hand later. They go in the CHECK list in the DWG (never prints). Click one on the plan to change or delete it.')
        self.review_tabs.addTab(self.review, 'Needs a look'); self.review_tabs.addTab(self.flags, 'Flags')
        v.addWidget(self.review_tabs, 3)
        # what to do with the selected symbol: only shown while one is selected
        self.sel_box = QWidget(); sv = QVBoxLayout(self.sel_box); sv.setContentsMargins(0, 0, 0, 0)
        self.edit_type = QComboBox(); self.edit_type.addItems([v_[0] for v_ in SYMBOL_TYPES.values()])
        self.edit_type.setToolTip('What the selected symbol is'); self.edit_type.activated.connect(self.change_type); sv.addWidget(self.edit_type)
        row = QHBoxLayout(); b = QPushButton('Delete'); b.setToolTip('Delete the selected symbol (Delete key)'); b.clicked.connect(self.delete_sel); row.addWidget(b)
        b = QPushButton('⟳ Rotate'); b.setToolTip('Turn the selected symbol 90° (R; Shift+R turns it the other way)')
        b.clicked.connect(lambda: self.rotate_sel(1)); row.addWidget(b)
        b = QPushButton('Looks right'); b.clicked.connect(self.ok_sel); row.addWidget(b); sv.addLayout(row)
        self.sel_box.hide(); v.addWidget(self.sel_box)
        from PySide6.QtWidgets import QGridLayout
        grid = QGridLayout(); grid.setSpacing(6)
        self.sym_btn = QPushButton('Add Symbol'); self.sym_btn.setToolTip('For one it missed: click it on the plan, then pick what it is (it learns it, too)')
        self.sym_btn.clicked.connect(self.start_place_symbol); grid.addWidget(self.sym_btn, 0, 0)
        self.note_btn = QPushButton('Add Note'); self.note_btn.setToolTip('Click on the plan where it goes, then type it (a ceiling height, say)')
        self.note_btn.clicked.connect(self.start_place_note); grid.addWidget(self.note_btn, 1, 0)
        self.arc_btn = QPushButton('Add Arc'); self.arc_btn.setToolTip('Click one symbol, then the other. To change an arc, click it and drag its handles')
        self.arc_btn.clicked.connect(self.start_place_arc); grid.addWidget(self.arc_btn, 0, 1)
        self.flag_btn = QPushButton('⚑ Flag'); self.flag_btn.setToolTip('Mark something to fix later in CAD (F): click the spot, then type what. '
                                                                       'It goes in the numbered CHECK list in the DWG, which never prints')
        self.flag_btn.clicked.connect(self.start_place_flag); grid.addWidget(self.flag_btn, 1, 1)
        self.heights_btn = QPushButton('Ceiling Heights'); self.heights_btn.clicked.connect(self.heights_from_sheet)
        self.heights_btn.setToolTip('Finds the floor plan sheet that matches this area and copies its ceiling heights across')
        grid.addWidget(self.heights_btn, 2, 0)
        self.rooms_btn = QPushButton('Room Names'); self.rooms_btn.clicked.connect(lambda: self.rooms_from_sheet())
        self.rooms_btn.setToolTip('Finds the floor plan sheet that matches this area and copies its room names across '
                                  '(for a ceiling plan, which has none)')
        grid.addWidget(self.rooms_btn, 2, 1)
        self.fixtures_btn = QPushButton('Fixtures'); self.fixtures_btn.clicked.connect(self.fixtures_from_sheet)
        self.fixtures_btn.setToolTip('Finds the floor plan sheet that matches this area and copies its toilets, sinks, counters, tubs, '
                                     'showers and stairs across (for a sheet that leaves them off)')
        grid.addWidget(self.fixtures_btn, 3, 0)
        for b in (self.rooms_btn, self.fixtures_btn): b.setVisible(self.admin())    # Koelbel's, still being taught: the admin's only for now
        self.copy_btn = QPushButton('Copy Electrical From…'); self.copy_btn.clicked.connect(self.copy_electrical_from); self.copy_btn.hide()
        self.copy_btn.setToolTip('For a blank plan: copies the symbols, wires and notes from a cleaned plan of the same house and level '
                                 '(another elevation), lined up by the walls')
        grid.addWidget(self.copy_btn, 4, 0, 1, 2)
        for b in (self.sym_btn, self.arc_btn, self.note_btn, self.flag_btn): b.setCheckable(True)
        for b in (self.sym_btn, self.arc_btn, self.note_btn, self.flag_btn, self.heights_btn, self.rooms_btn, self.fixtures_btn, self.copy_btn): b.setProperty('round', True)
        self.view.modeChanged.connect(lambda m: [b.setChecked(m == 'place' and getattr(self, '_placing', '') == k)
                                                 for k, b in (('symbol', self.sym_btn), ('arc', self.arc_btn), ('note', self.note_btn), ('flag', self.flag_btn))])
        self.view.modeChanged.connect(lambda m: m != 'place' and self.view.set_hint(None))
        v.addLayout(grid)
        v.addSpacing(6)
        self.add_btn = _big('Add to Plan', primary=True); self.add_btn.clicked.connect(self.add_to_plan); v.addWidget(self.add_btn)
        self.add_hint = QLabel('Then box the next area. When you\'re done, click <b>Export DWGs</b> at the top right.'); self.add_hint.setProperty('kind', 'muted')
        self.add_hint.setWordWrap(True); self.add_hint.hide()      # kept for older code paths: the buttons say enough
        # starting this area over: less often, so smaller, under the main button
        row = QHBoxLayout(); row.setSpacing(8)
        for txt, fn, tip in (('Redo Clean', self.start_over, 'Run the cleanup again on the same box (after an update, say). Your changes to this area are lost.'),
                             ('Redraw Box', self.redraw_box, 'Box this area again: it keeps its spot in the plan and its name')):
            b = QPushButton(txt); b.setToolTip(tip); b.clicked.connect(fn); b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet('QPushButton{border:1px solid #c9d3db;border-radius:12px;padding:3px 12px;background:white;font-size:13px}'
                            'QPushButton:hover{background:#edf3f7}')     # like Plan Names
            row.addWidget(b)
        row.insertStretch(0, 1); row.addStretch(1); v.addLayout(row)
        return w

    def start_over(self):
        if QMessageBox.question(self, 'Redo Clean', 'Run the cleanup again on the same box?\n\nAny changes you made in the review will be lost.') == QMessageBox.Yes:
            self.run_clean()

    def redraw_box(self):
        self.result = None; self._hide_orig_btn(); self.view.clear_overlay(); self.view.focus_region(False); self.tabs.setCurrentIndex(0); self.view.set_mode('box')
        self.clean_btn.setEnabled(self.region is not None)

    def _help(self, text):
        l = QLabel(text); l.setWordWrap(True); l.setStyleSheet('color:#4b5a66;background:#f1f6f9;padding:10px;border-radius:6px'); return l

    # ---------- builders
    def set_builder(self, name):
        self.profile = Profile.load(self.settings.profile_path(name)) if name else None
        self._profile_mtime = self._profile_file_time()
        self.after_profile_change(); self.update_info()

    def after_profile_change(self):
        if self.profile:
            k = round(self.profile.inches_per_pt * 72)
            for i, (_, v) in enumerate(SCALES):
                if v == k: self.scale_cb.setCurrentIndex(i)
        self.fill_setup()

    def _profile_file_time(self):
        try: return Path(self.settings.profile_path(self.profile.name)).stat().st_mtime if self.profile else 0
        except Exception: return 0

    def _fresh_profile(self):
        """Builder settings changed from another window (or by the admin, through OneDrive): clean with the new ones."""
        t = self._profile_file_time()
        if self.profile and t > getattr(self, '_profile_mtime', 0) + 0.5:
            try: self.profile = Profile.load(self.settings.profile_path(self.profile.name)); self._profile_mtime = t
            except Exception: pass

    def save_profile(self):
        if not self.profile: QMessageBox.information(self, 'Builder', 'Choose or create a builder first.'); return
        if not self.admin(): return
        self.profile.save(self.settings.profile_path(self.profile.name)); self._profile_mtime = self._profile_file_time()
        self.statusBar().showMessage(f'Saved builder setup "{self.profile.name}".', 5000)

    def on_scale(self, i):
        if self.profile: self.profile.inches_per_pt = SCALES[i][1] / 72

    # ---------- files
    def new_cleanup(self, files=()):
        self._leave_auto()
        d = StartDialog(self.settings, self, open_settings=lambda parent: self.open_settings(parent))
        for f in files: d.set_file(f)
        if self.profile and d.builder.findText(self.profile.name) > 0: d.builder.setCurrentIndex(d.builder.findText(self.profile.name))
        if d.exec() != QDialog.Accepted: return
        if d.open_folder: self.open_plan(d.open_folder); return
        self.plan = Plan.create(d.plan_name.text().strip(), d.builder_name(), d.paths)
        self.plan.project = d.project.text().strip(); self.plan.elevations = [e.strip() for e in d.elevations.text().split(',') if e.strip()]
        from planclean.plan import elevation_name
        for f, e in d.file_elevations().items():         # set beside each PDF in the New Plan window
            e = elevation_name(e, self.plan.elevations)
            if not e: continue
            if e not in self.plan.elevations: self.plan.elevations.append(e)
            self.plan.file_elevations[f] = e
        self.plan.save()
        self.set_builder(d.builder_name())
        self.load(d.paths, d.sheet_index); self.fill_items()
        if getattr(d, 'auto', False): QTimer.singleShot(0, self.open_auto); return
        if self.profile is not None and not (self.profile.symbols or self.profile.dwg_block_map) and self.admin() and self._can_teach():
            QTimer.singleShot(0, self.open_teach)             # a new builder: straight into teaching its symbols

    def open_plan_dialog(self):
        d = OpenPlanDialog(self)
        if d.exec() == QDialog.Accepted and d.folder: self.open_plan(d.folder)

    def open_plan(self, folder):
        self._leave_auto()
        try: plan = Plan.load(folder)
        except Exception as e: QMessageBox.warning(self, 'Open plan', f'Could not open that plan:\n{e}'); return
        missing = [f for f in plan.files if not Path(f).exists()]
        if missing: self._find_moved(plan, missing)
        self.plan = plan
        if plan.builder and plan.builder in self.settings.list_profiles(): self.set_builder(plan.builder)
        self.load([f for f in plan.files if Path(f).exists()]); self.fill_items()
        try:
            import json as _json
            if _json.loads((Path(folder) / 'auto_found.json').read_text()).get('open'): QTimer.singleShot(0, self.open_auto)
        except Exception: pass

    def _find_moved(self, plan, missing):
        """A builder's PDF was moved or renamed: let the user point to where it is now. Other missing files
        that sit in that same new folder under their old names are found with it."""
        moved = {}
        for f in missing:
            if f in moved: continue
            box = QDialog(self); box.setWindowTitle('File Moved'); v = QVBoxLayout(box)
            msg = QLabel(f'<b>This file isn\'t where it was:</b><br>{Path(f).name}<br><span style="color:#777">{Path(f).parent}</span>'
                         '<br><br>The areas you already cleaned are still in the plan. Find the file to show its sheets again.')
            msg.setWordWrap(True); msg.setMinimumWidth(460); msg.setTextInteractionFlags(Qt.TextSelectableByMouse); v.addWidget(msg)
            bb = QDialogButtonBox(); find = bb.addButton('Find File…', QDialogButtonBox.AcceptRole); find.setProperty('kind', 'primary')
            bb.addButton('Skip', QDialogButtonBox.RejectRole); bb.accepted.connect(box.accept); bb.rejected.connect(box.reject); v.addWidget(bb)
            if box.exec() != QDialog.Accepted: continue
            ext = Path(f).suffix.lower() or '.pdf'
            new, _ = QFileDialog.getOpenFileName(self, f'Where is {Path(f).name} now?', '', f'Plans (*{ext} *.pdf *.dwg)')
            if not new: continue
            moved[f] = new
            for g in missing:                       # the rest of the plan's files often moved with it
                cand = Path(new).parent / Path(g).name
                if g not in moved and cand.exists(): moved[g] = str(cand)
        if not moved: return
        plan.files = [moved.get(f, f) for f in plan.files]
        for it in plan.items:
            if it.file in moved: it.file = moved[it.file]
        plan.file_elevations = {moved.get(f, f): e for f, e in plan.file_elevations.items()}
        try: plan.save()
        except Exception: pass

    def add_files(self):
        if not self.plan: self.new_cleanup(); return
        fs, _ = QFileDialog.getOpenFileNames(self, 'Add the builder\'s files', '', 'Plans (*.pdf *.dwg)')
        self._add_files(fs)

    def _add_files(self, fs):
        fs = [f for f in fs if f not in self.plan.files]
        if not fs: return
        self.plan.add_files(fs); keep = self.pages.currentRow()
        self.load([f for f in self.plan.files if Path(f).exists()], max(keep, 0))
        if len(self.plan.files) > 1: self.ask_file_elevations([f for f in fs if f in self.plan.files])

    def edit_names(self):
        if not self.plan: return
        dlg = QDialog(self); dlg.setWindowTitle('Plan names'); f = QFormLayout(dlg)
        n = QLineEdit(self.plan.name); p = QLineEdit(self.plan.project); e = QLineEdit(', '.join(self.plan.elevations))
        e.setPlaceholderText('e.g. Modern, Traditional, Farmhouse')
        p.setPlaceholderText('Fills PROJECT NAME on the template'); f.addRow('Plan name', n); f.addRow('Community', p); f.addRow('Elevation names', e)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel); bb.accepted.connect(dlg.accept); bb.rejected.connect(dlg.reject); f.addRow(bb)
        dlg.resize(460, 160)
        if dlg.exec() != QDialog.Accepted: return
        self.plan.name = n.text().strip() or self.plan.name; self.plan.project = p.text().strip()
        self.plan.elevations = [x.strip() for x in e.text().split(',') if x.strip()]; self.plan.save(); self.fill_items()

    # ---------- the plan's areas
    def fill_items(self):
        self.items.clear()
        if not self.plan: self.save_btn.setEnabled(self.result is not None); return
        named = False
        for it in self.plan.items:            # areas added before options were named from their titles
            if it.area_type == 'Option' and getattr(it, 'title', None) is None:
                from planclean.plan import title_name
                try: it.title = title_name(self.plan.result(it))
                except Exception: it.title = ''
                named = True
        if named: self.plan.save()
        # grouped by elevation (each folds away), then plans, options and elevations in each
        # (each area keeps its place in the plan in UserRole)
        from .grouped import make_header, fold_rows
        by = {}
        for i, it in enumerate(self.plan.items):
            by.setdefault(it.elevation or self.plan.file_elevations.get(it.file, '') or '', []).append(i)
        groups = self._elev_order(by); heads = len(groups) > 1
        for g, idx in groups:
            if heads: self.items.addItem(make_header(g, g in self._items_folded))
            for head, keep in (('Plans', lambda t: t == 'Electrical plan'), ('Options', lambda t: t == 'Option'),
                               ('Elevations', lambda t: t not in ('Electrical plan', 'Option'))):
                rows = [(i, self.plan.items[i]) for i in idx if keep(self.plan.items[i].area_type)]
                if not rows: continue
                self.items.addItem(make_header(head, False, sub=True))
                for i, it in rows:
                    nm = area_name(it, elev=not heads)
                    w = QListWidgetItem(nm); w.setSizeHint(QSize(160, 30)); w.setData(Qt.UserRole, i); w.setToolTip(nm)
                    w.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled); self.items.addItem(w)
        fold_rows(self.items, self._items_folded if heads else set())
        self.saved_lbl.setText('✓ Saved automatically; reopen it with File ▸ Open plan.<br><b>Done adding areas?</b> Click <b>Export DWGs</b> at the top right.'
                               if self.plan.items else '')
        self.saved_lbl.setTextFormat(Qt.RichText)
        self.new_act_tb.setVisible(False); self.open_act_tb.setVisible(False); self.names_act_tb.setVisible(True)
        self.show_done_boxes()
        t = self.settings.master_template
        self.tpl_lbl.setText(f'Template: {Path(t).name} (change it in Settings)' if t else 'Template: none, set one in Settings')
        self.save_btn.setEnabled(True); self._mark_where()
        self.setWindowTitle(f'Plan Cleanup {shown_version()} — {self.plan.name}'); self.update_info()

    def _sheet_index(self, file, page):
        for i, sh in enumerate(self.sheets):
            if getattr(sh, 'path', None) == file and (sh.kind != 'pdf' or sh.index == page): return i
        return -1

    def add_to_plan(self):
        if not (self.result and self.sheet): return
        self._dirty = False
        if not self.plan:
            self.plan = Plan.create(Path(self.file_name).stem or 'Plan', self.profile.name if self.profile else '',
                                    sorted({sh.path for sh in self.sheets}))
        if self.editing is None:
            # the same box cleaned again (to fix it up, say) replaces the area already in the plan: two copies of it
            # would both go in the drawing, the first with its labels where they started
            def overlap(a, b):
                w = min(a[2], b[2]) - max(a[0], b[0]); h = min(a[3], b[3]) - max(a[1], b[1])
                if w <= 0 or h <= 0: return 0.0
                return w * h / max(1e-6, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))
            same = [k for k, it in enumerate(self.plan.items) if it.file == self.sheet.path and it.kind == self.sheet.kind
                    and it.page == getattr(self.sheet, 'index', 0) and self.region and overlap(tuple(it.region), tuple(self.region)) >= 0.7]
            if same:
                k = same[-1]
                r = QMessageBox.question(self, 'Add to plan', f'Area {k + 1} ({area_name(self.plan.items[k])}) is this same box, already in the plan.\n\n'
                                         'Replace it with this one? (No adds this as another area: both go in the drawing.)',
                                         QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
                if r == QMessageBox.Cancel: self._dirty = True; return
                if r == QMessageBox.Yes: self.editing = k
        if self.editing is not None and self.editing < len(self.plan.items):
            self.plan.replace(self.editing, self.result, self.region); n = self.editing
            self.plan.items[n].area_type = self._area_type(); self.plan.items[n].elevation = self.elev_cb.currentData() or ''
            self.plan.items[n].level = self.level_cb.currentData() or ''; self.plan.save()
            msg = f'Updated area {n + 1} in the plan.'
        else:
            if self.profile and self.result.stats.get('kind') != 'elevation':
                self.profile.learn_turns(self.result.symbols); self._save_quietly()   # the turns you fixed: next time it knows
            lab = getattr(self.sheet, 'label', self.sheet.title)
            self.plan.add(self.result, self.sheet.path, getattr(self.sheet, 'index', 0), self.sheet.kind, self.region, lab, self._area_type(),
                          self.elev_cb.currentData() or '', self.level_cb.currentData() if not is_elev(self.area_type.currentText()) else '')
            msg = f'Added to the plan ({len(self.plan.items)} area{"s" if len(self.plan.items) != 1 else ""}). Box the next area, or Export DWGs when you\'re done.'
        self.editing = None; self.fill_items(); self.redraw_box(); self.statusBar().showMessage(msg, 8000)
        QTimer.singleShot(0, self.view.fit)            # back out to the whole page for the next box

    def open_item(self, i):
        self._keep_changes()
        it = self.plan.items[i]; si = self._sheet_index(it.file, it.page)
        if it.kind == 'pdf' and not self.profile: QMessageBox.information(self, 'Redo area', 'Choose the builder first (New plan).'); return
        if si < 0:
            if not Path(it.file).exists():
                self._find_moved(self.plan, [it.file]); keep = self.pages.currentRow()
                self.load([f for f in self.plan.files if Path(f).exists()], max(keep, 0)); self.fill_items()
                it = self.plan.items[i]; si = self._sheet_index(it.file, it.page)
            if si < 0:
                QMessageBox.information(self, 'Redo area', f'The file this area came from isn\'t in the plan any more:\n{it.file}\n\nUse Add files… to add it again.'); return
        self.pages.setCurrentRow(si); self.on_page(si)
        self.region = tuple(it.region); self.editing = i
        self.view.show_done([])                 # just this cleaned area, fit to the window: no boxes
        (ax, ay), (bx, by) = self.sheet.to_view(it.region[0], it.region[1]), self.sheet.to_view(it.region[2], it.region[3])
        self.view.show_region(QRectF(min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay)), visible=False)
        res = reattach(self.plan.result(it), it.kind, self.profile, it.region)
        self.view.focus_region(True)
        self.on_cleaned(res)
        self._mark_where()
        self.statusBar().showMessage(f'Redoing area {i + 1}. Fix it up, then click Update in Plan. Redraw Box to clean it again.')

    def eventFilter(self, obj, e):
        """Hold Space to move the sheet around, wherever the keyboard is (the sheet list, a button), not just over the plan."""
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox
        if e.type() in (QEvent.KeyPress, QEvent.KeyRelease) and e.key() == Qt.Key_Space and not e.isAutoRepeat() \
                and obj is not self.view and self.isActiveWindow():
            fw = QApplication.focusWidget()
            if fw is not None and fw is not self.view and not isinstance(fw, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)) \
                    and fw.window() is self:
                (self.view.keyPressEvent if e.type() == QEvent.KeyPress else self.view.keyReleaseEvent)(e); return True
        return super().eventFilter(obj, e)

    def _mark_where(self):
        """One place highlighted at a time: the area you're redoing, or else the sheet you're on."""
        ed = self.editing is not None
        if bool(self.pages.property('dim')) != ed:
            self.pages.setProperty('dim', ed); self.pages.style().unpolish(self.pages); self.pages.style().polish(self.pages); self.pages.viewport().update()
        self.items.blockSignals(True)
        if ed: self._select_area(self.editing)
        else: self.items.clearSelection(); self.items.setCurrentRow(-1)
        self.items.blockSignals(False)

    def _cur_area(self):
        it = self.items.currentItem()
        return it.data(Qt.UserRole) if it is not None and it.data(Qt.UserRole) is not None else -1

    def _select_area(self, i):
        for r in range(self.items.count()):
            if self.items.item(r).data(Qt.UserRole) == i:
                if self.items.isRowHidden(r):                  # in a folded group: open it
                    from .grouped import HEAD_ROLE, fold_rows
                    for k in range(r - 1, -1, -1):
                        g = self.items.item(k).data(HEAD_ROLE)
                        if g is not None: self._items_folded.discard(g); fold_rows(self.items, self._items_folded); break
                self.items.setCurrentRow(r); return

    def _fold_items(self, it):
        from .grouped import HEAD_ROLE, fold_rows
        g = it.data(HEAD_ROLE)
        if g is None: return
        self._items_folded ^= {g}; fold_rows(self.items, self._items_folded)

    def remove_item(self):
        i = self._cur_area()
        if not self.plan or i < 0: return
        if QMessageBox.question(self, 'Remove area', f'Take "{area_name(self.plan.items[i])}" out of the plan?') != QMessageBox.Yes: return
        self.plan.remove(i)
        if self.editing is not None: self.editing = None if self.editing == i else self.editing - (self.editing > i)
        self.fill_items()

    def _item_dragged(self, _i, _row):
        """An area dragged up or down: the plan takes the list's new order (it snaps back into its own group)."""
        if not self.plan: return
        order = [self.items.item(r).data(Qt.UserRole) for r in range(self.items.count())]
        order = [o for o in order if o is not None]
        if sorted(order) != list(range(len(self.plan.items))) or order == sorted(order): self.fill_items(); return
        objs = list(self.plan.items); ed = objs[self.editing] if self.editing is not None and self.editing < len(objs) else None
        for k, o in enumerate(order):                       # move each area to its new place, one at a time
            cur = self.plan.items.index(objs[o])
            if cur != k: self.plan.move(cur, k)
        if ed is not None: self.editing = self.plan.items.index(ed)
        self.fill_items()

    def move_item(self, d):
        i = self._cur_area()
        if not self.plan or i < 0 or not 0 <= i + d < len(self.plan.items): return
        self.plan.move(i, i + d)
        if self.editing in (i, i + d): self.editing = i + d if self.editing == i else i
        self.fill_items(); self._select_area(i + d)

    def _next_thumb(self):
        if not self._thumb_queue: self._thumb_timer.stop(); return
        i = self._thumb_queue.pop(0)
        if i >= len(self.sheets) or self.sheets[i].kind != 'pdf': return
        page = self.sheets[i].page; z = THUMB_W / max(page.rect.width, page.rect.height)
        pm = page.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False)
        img = QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888).copy()
        it = self.pages.item(i)
        if it: it.setIcon(QIcon(QPixmap.fromImage(img)))

    def load(self, files, index=0):
        """Show every sheet of the plan's files in the sheet list (several files: grouped by file)."""
        if isinstance(files, (str, Path)): files = [str(files)]
        self._stop_pre()
        self.result = None; self.region = None; self.sheets = []; self.sheet = None; self.editing = None
        self.pages.blockSignals(True); self.pages.clear(); self._thumb_queue = []
        many = len(files) > 1
        for f in files:
            ext = Path(f).suffix.lower()
            try:
                with open(f, 'rb') as fh: is_pdf = fh.read(5) == b'%PDF-'
            except OSError: is_pdf = ext == '.pdf'
            if is_pdf:
                try: doc = pymupdf.open(f)
                except Exception as e: QMessageBox.warning(self, 'Can\'t open PDF', f'{Path(f).name}\n{e}'); continue
                for i in range(len(doc)):
                    sh = PdfSheet(doc, i); sh.path = f
                    sh.label = f'{Path(f).stem} · Page {i + 1}' if many and len(doc) > 1 else (Path(f).stem if many else f'Page {i + 1}')
                    self.sheets.append(sh)
            else:
                exe = oda.find_converter(self.settings.oda_path)
                try: dxf = oda.to_dxf(f, exe)
                except Exception as e: QMessageBox.warning(self, 'Can\'t open DWG', f'{Path(f).name}\n{e}'); continue
                self.dwg_doc = dwgin.open_drawing(dxf)
                sh = DwgSheet(self.dwg_doc, Path(f).name); sh.path = f; sh.label = Path(f).stem; self.sheets.append(sh)
        self.file_name = Path(files[0]).name if files else ''
        self.setWindowTitle(f'Plan Cleanup {shown_version()} — {self.plan.name if self.plan else self.file_name}')
        self.pages._rows = []; self.pages._last = -1          # new files: no thumbnails to keep, no sheet chosen yet
        self._label_sheets()
        self.pages.blockSignals(False)
        if self.sheets: self.pages.setCurrentRow(min(index, len(self.sheets) - 1)); self.pages.setFocus()
        else: self.view.clear_overlay(); self.update_info()

    def _label_sheets(self):
        """Each sheet by its own name, grouped under its elevation (several elevations: each group folds away)."""
        keep = self.pages.currentRow()
        groups = {}
        for i, sh in enumerate(self.sheets): groups.setdefault(self.page_elevation(sh) or '', []).append(i)
        self.pages.fill([sh.label for sh in self.sheets], self._elev_order(groups))
        if keep >= 0:
            self.pages.blockSignals(True); self.pages.setCurrentRow(keep); self.pages.blockSignals(False)

    def _elev_order(self, groups):
        """{elevation: rows} -> [(header, rows)]: the plan's elevations in its order, then any others, then the rest."""
        known = [e for e in (self.plan.elevations if self.plan else []) if e in groups]
        rest = sorted(e for e in groups if e and e not in known)
        out = [(e, groups[e]) for e in known + rest]
        if '' in groups: out.append(('No elevation' if out else '', groups['']))
        return out

    def _items_menu(self, pos):
        w = self.items.itemAt(pos)
        if not w or w.data(Qt.UserRole) is None or not self.plan: return
        i = w.data(Qt.UserRole); m = QMenu(self)
        m.addAction('Rename…', lambda: self.rename_item(i))
        if getattr(self.plan.items[i], 'name', ''):
            m.addAction('Use Original Name', lambda: self._set_item_name(i, ''))
        m.exec(self.items.mapToGlobal(pos))

    def rename_item(self, i):
        """Give an area your own name in the Cleaned Up Plans list (just for organizing; exports are unchanged)."""
        from PySide6.QtWidgets import QInputDialog
        it = self.plan.items[i]
        txt, ok = QInputDialog.getText(self, 'Rename', 'Name in the list (leave empty for the original name):', text=area_name(it))
        if ok: self._set_item_name(i, txt.strip())

    def _set_item_name(self, i, txt):
        it = self.plan.items[i]
        it.name = ''
        it.name = '' if txt == area_name(it) else txt
        self.plan.save(); self.fill_items()

    def _pages_menu(self, pos):
        row = self.pages.sheet_at(pos)
        if row < 0 or row >= len(self.sheets) or self.sheets[row].kind != 'pdf': return
        m = QMenu(self)
        m.addAction('Rotate This Page', lambda: self.rotate_pages([row]))
        same = [i for i, sh in enumerate(self.sheets) if getattr(sh, 'path', None) == self.sheets[row].path]
        m.addAction('Rotate All Pages', lambda: self.rotate_pages(same))
        if self.plan:
            if len(self.plan.files) > 1:
                m.addSeparator(); m.addAction('Set Elevation of This PDF…', lambda: self.ask_file_elevations([self.sheets[row].path]))
        m.addSeparator(); m.addAction('Remove This PDF from the Plan…', lambda: self.remove_file_of(row))
        m.exec(self.pages.mapToGlobal(pos))

    def remove_file_of(self, row):
        """Take the file a sheet came from out of the plan: a PDF added by mistake. Its sheets leave the list; areas
        already cleaned from it stay in Cleaned Up Plans (exports don't need the file)."""
        if row < 0 or row >= len(self.sheets): QMessageBox.information(self, 'Remove file', 'Click a sheet of the file to remove first.'); return
        f = getattr(self.sheets[row], 'path', None)
        if not f: return
        files = self.plan.files if self.plan else list(dict.fromkeys(getattr(sh, 'path', '') for sh in self.sheets))
        n = sum(1 for it in self.plan.items if it.file == f) if self.plan else 0
        msg = f'Remove {Path(f).name} from this plan?\n\nIts sheets leave the list. The file itself isn\'t deleted, and you can add it again with Add Files.'
        if n: msg += f'\n\nThe {n} area{"s" if n != 1 else ""} already cleaned from it stay{"" if n != 1 else "s"} in Cleaned Up Plans.'
        if self.result is not None and self.editing is None: msg += '\n\nThe area you just cleaned isn\'t in the plan yet: it will be cleared.'
        if QMessageBox.question(self, 'Remove file', msg, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes: return
        keep_sheet = self.sheet if self.sheet is not None and getattr(self.sheet, 'path', None) != f else None
        if self.plan: self.plan.remove_file(f)
        rest = [x for x in files if x != f and Path(x).exists()]
        self.load(rest, 0)
        if keep_sheet is not None:
            i = self._sheet_index(keep_sheet.path, getattr(keep_sheet, 'index', 0))
            if i >= 0: self.pages.setCurrentRow(i)
        if self.plan: self.fill_items()
        self.statusBar().showMessage(f'Removed {Path(f).name} from the plan.', 6000)

    def _guess_file_elevation(self, f):
        return ''          # never guessed from the file name

    def _page_key(self, sh):
        return f'{getattr(sh, "path", "")}#{getattr(sh, "index", 0)}'

    def page_elevation(self, sh):
        """The elevation a sheet is for: set on the page, else on its PDF, else read from the sheet's title ('' = none)."""
        if not self.plan or sh is None: return ''
        fe = self.plan.file_elevations
        e = fe.get(self._page_key(sh)) or fe.get(getattr(sh, 'path', ''), '')
        if e or sh.kind != 'pdf': return e if e != '-' else ''
        from planclean.plan import guess_page_elevation
        try: return guess_page_elevation(sh.page.get_text(), self.plan.elevations)
        except Exception: return ''

    def ask_file_elevations(self, files=None):
        """Which elevation each of the plan's PDFs is for: every area cleaned from it (options too) goes with that elevation."""
        if not self.plan: return
        files = [f for f in (files or self.plan.files) if Path(f).suffix.lower() != '.dwg']
        if not files: return
        d = QDialog(self); d.setWindowTitle('Elevation of Each PDF'); v = QVBoxLayout(d)
        v.addWidget(QLabel('<b>Which elevation is each PDF for?</b><br>Everything you clean from a PDF, options too, goes with its '
                           'elevation on the DWG. Pick one, type a new name, or leave it blank if a PDF has every elevation.'))
        v.itemAt(v.count() - 1).widget().setWordWrap(True); d.setMinimumWidth(480)
        from PySide6.QtWidgets import QFormLayout
        form = QFormLayout(); combos = {}
        for f in files:
            cb = QComboBox(); cb.setEditable(True); cb.addItem('')
            for n in self.plan.elevations: cb.addItem(n)
            cur = self.plan.file_elevations.get(f) or self._guess_file_elevation(f)
            cb.setCurrentText(cur); cb.setMinimumWidth(200); combos[f] = cb
            form.addRow(Path(f).name, cb)
        v.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel); bb.accepted.connect(d.accept); bb.rejected.connect(d.reject); v.addWidget(bb)
        if d.exec() != QDialog.Accepted: return
        import re
        for f, cb in combos.items():
            was = self.plan.file_elevations.get(f) or self._guess_file_elevation(f) or ''
            n = cb.currentText().strip()
            from planclean.plan import elevation_name
            n = elevation_name(n, self.plan.elevations)            # 'A' is saved as Elevation A
            if n and n.upper() not in [e.upper() for e in self.plan.elevations]: self.plan.elevations.append(n)
            n = next((e for e in self.plan.elevations if e.upper() == n.upper()), n)
            if n: self.plan.file_elevations[f] = n
            else: self.plan.file_elevations.pop(f, None)
            for it in self.plan.items:                     # areas already cleaned from it go with it too
                if it.file != f: continue
                # an exterior elevation took its letter from the PDF unless its own title named another one
                if not is_elev(it.area_type) or (it.elevation or '').upper() in ('', was.upper()): it.elevation = n
        self.plan.save(); keep = self.pages.currentRow()
        if self.result is None: self.load([f for f in self.plan.files if Path(f).exists()], max(keep, 0))
        else: self._label_sheets()
        self.fill_items()

    def ask_rotate(self):
        """The rotate button: this page or every page of its PDF, and which way."""
        row = self.pages.currentRow()
        if not (0 <= row < len(self.sheets)) or self.sheets[row].kind != 'pdf': return
        from PySide6.QtWidgets import QRadioButton
        d = QDialog(self); d.setWindowTitle('Rotate'); v = QVBoxLayout(d)
        v.addWidget(QLabel('<b>Turn the sheet the right way up</b>'))
        one = QRadioButton('This page'); one.setChecked(True)
        same = [i for i, sh in enumerate(self.sheets) if getattr(sh, 'path', None) == self.sheets[row].path]
        every = QRadioButton(f'All {len(same)} pages of this PDF'); v.addWidget(one); v.addWidget(every)
        every.setVisible(len(same) > 1)
        h = QHBoxLayout(); pick = {}
        for txt, q in (('↺ Left', 270), ('↻ Right', 90), ('Upside Down', 180)):
            b = QPushButton(txt); b.setProperty('round', True); b.clicked.connect(lambda _=False, q=q: (pick.update(q=q), d.accept())); h.addWidget(b)
        v.addLayout(h)
        bb = QDialogButtonBox(QDialogButtonBox.Cancel); bb.rejected.connect(d.reject); v.addWidget(bb)
        if d.exec() != QDialog.Accepted or 'q' not in pick: return
        self.rotate_pages(same if every.isChecked() else [row], pick['q'])

    def rotate_pages(self, rows, quarter=90):
        """Turn sideways pages the right way up. The builder's own file isn't touched: the plan keeps a turned copy
        (rotating doesn't move anything on the page, so areas already cleaned stay where they are)."""
        rows = [r for r in rows if 0 <= r < len(self.sheets) and self.sheets[r].kind == 'pdf']
        if not rows: return
        if self.result is not None and self.editing is None and QMessageBox.question(
                self, 'Rotate', 'The area you\'re reviewing hasn\'t been added to the plan yet. Rotate anyway?') != QMessageBox.Yes: return
        from planclean.profile import config_dir
        src = self.sheets[rows[0]].path; keep = self.pages.currentRow()
        folder = Path(self.plan.folder) if self.plan else config_dir() / 'Rotated'; folder.mkdir(parents=True, exist_ok=True)
        dest = Path(src) if Path(src).parent == folder else folder / f'{Path(src).stem} (rotated).pdf'
        try:
            d = pymupdf.open(src)
            for r in rows:
                pg = d[self.sheets[r].index]; pg.set_rotation((pg.rotation + quarter) % 360)
            data = d.tobytes(garbage=0); d.close()
            for dd in (self.__dict__.pop('_ex_docs', None) or {}).values():     # the Teach list's pictures too
                try: dd and dd.close()
                except Exception: pass
            for sh in self.sheets:                       # let go of the open file before it's replaced
                if getattr(sh, 'path', None) in (src, str(dest)):
                    try: sh.doc.close()
                    except Exception: pass
            tmp = dest.with_suffix('.part'); tmp.write_bytes(data); tmp.replace(dest)
        except Exception as e:
            QMessageBox.warning(self, 'Rotate', f'Could not rotate the page:\n{e}'); self.load([sh for sh in dict.fromkeys(s.path for s in self.sheets)], keep); return
        files = [str(dest) if f == src else f for f in dict.fromkeys(sh.path for sh in self.sheets)]
        if self.plan:
            self.plan.files = [str(dest) if f == src else f for f in self.plan.files]
            for it in self.plan.items:
                if it.file == src: it.file = str(dest)
            if src in self.plan.file_elevations: self.plan.file_elevations[str(dest)] = self.plan.file_elevations.pop(src)
            self.plan.save()
        self.load(files, keep); self.fill_items()
        self.statusBar().showMessage('Rotated. The builder\'s original file is unchanged.', 5000)

    def _keep_changes(self):
        """Moving on from an area: what you changed in it (a room name or height moved, a symbol fixed) isn't lost.
        One reopened from the plan is updated there; a new one not yet added is offered to the plan."""
        if self.result is None or not getattr(self, '_dirty', False): return
        self._dirty = False
        if self.editing is not None and self.plan and self.editing < len(self.plan.items):
            self.plan.replace(self.editing, self.result, self.region)
            self.statusBar().showMessage(f'Your changes to area {self.editing + 1} were saved in the plan.', 6000)
        elif self.editing is None and QMessageBox.question(
                self, 'Add to plan', 'The area you were reviewing isn\'t in the plan yet. Add it to the plan now, with your changes?',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) == QMessageBox.Yes:
            self.add_to_plan()

    def on_page(self, i):
        if i < 0 or i >= len(self.sheets): return
        self._keep_changes()
        self._stop_pre()
        self.sheet = self.sheets[i]; self.region = None; self.result = None; self.teacher = None; self.editing = None
        self._hide_orig_btn(); self.view.detail_renderer = getattr(self.sheet, 'render_clip', None); self.view.set_sheet(self.sheet.pixmap()); self.view.set_mode('box')
        teaching = self.tabs.currentIndex() == 1
        self.area_lbl.setText(''); self.clean_btn.setEnabled(False)
        if not teaching: self.tabs.setCurrentIndex(0)
        self.fill_setup(); self.update_info(); self._show_sheet_scale()
        QTimer.singleShot(700, lambda i=i: self.pages.currentRow() == i and self._draw_ahead(i))   # once it's on screen
        self.show_done_boxes(); self._mark_where()
        if teaching and self._can_teach():          # flipping sheets while teaching: stay on the Teach page, ready to click
            self.view.set_mode('teach'); self.show_ex_markers()
            self.statusBar().showMessage('Click the centre of a builder symbol to teach it. Green boxes are ones already taught.'); return
        self.statusBar().showMessage('Find the electrical sheet (↑ ↓), then drag a box around the floor plan. To move around: two-finger scroll, or hold Space and drag.')

    def _draw_ahead(self, i):
        """Draw the sheets just after and before this one beside the window, so flipping to them is instant."""
        import threading
        todo = [self.sheets[j] for j in (i + 1, i + 2, i - 1) if 0 <= j < len(self.sheets)
                and self.sheets[j].kind == 'pdf' and self.sheets[j]._pix is None and getattr(self.sheets[j], '_ahead', None) is None]
        if not todo or getattr(self, '_ahead_busy', False): return
        self._ahead_busy = True
        def work():
            try:
                docs = {}
                for sh in todo:
                    d = docs.get(sh.path) or docs.setdefault(sh.path, pymupdf.open(sh.path))
                    if sh._pix is None: sh._ahead = sh.render(d[sh.index])
                for d in docs.values(): d.close()
            except Exception: pass
            finally: self._ahead_busy = False
        threading.Thread(target=work, daemon=True).start()

    def show_done_boxes(self):
        """Areas already in the plan stay outlined on their sheet (green), so nothing is boxed twice."""
        if not (self.plan and self.sheet): return
        boxes = []
        for n, it in enumerate(self.plan.items):
            if n == self.editing or it.file != self.sheet.path or (it.kind == 'pdf' and it.page != getattr(self.sheet, 'index', 0)): continue
            (ax, ay), (bx, by) = self.sheet.to_view(it.region[0], it.region[1]), self.sheet.to_view(it.region[2], it.region[3])
            boxes.append((QRectF(min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay)), area_name(it), n))
        self.view.show_done(boxes)

    def _guess_mode(self):
        """Step 1's This is, filled in as soon as a box is drawn (from the typed sheet title), so a wrong guess
        can be put right before cleaning. With no typed title to go by it stays on found automatically."""
        if not (self.sheet and self.sheet.kind == 'pdf' and self.region): return
        from planclean import elevation
        from planclean.jobs import looks_blank
        try:
            reg = self._title_region()
            e = elevation.looks_like_elevation(self.sheet.page, reg, quick=True)
            mode = 'elevation' if e else 'option' if self._title_says_option(reg) else \
                'blank' if looks_blank(self.sheet.page, reg) else 'plan' if e is False else 'auto'
        except Exception: mode = 'auto'
        self.mode_cb.setItemText(0, 'Found automatically')
        self.mode_cb.setCurrentIndex(max(0, self.mode_cb.findData(mode)))
        if mode == 'auto': self._read_drawn_title()

    def _read_drawn_title(self):
        """No typed title to go by: read the drawn one with OCR beside the window (a second or two), then fill
        in This is, unless you've picked one yourself by then."""
        import threading
        from planclean.jobs import read_title, kind_from_title
        key = (getattr(self.sheet, 'index', 0), tuple(self.region)); path = self.sheet.doc.name
        out = {}
        def work():
            try: out['t'] = read_title(path, key[0], key[1])
            except Exception: out['t'] = ''
        th = threading.Thread(target=work, daemon=True); th.start()
        self.mode_cb.setItemText(0, 'Reading the title…')
        timer = QTimer(self)
        def check():
            if th.is_alive(): return
            timer.stop(); timer.deleteLater()
            here = self.sheet is not None and (getattr(self.sheet, 'index', 0), tuple(self.region or ())) == key
            self.mode_cb.setItemText(0, 'Found automatically')
            if here and self.mode_cb.currentIndex() == 0:
                k = kind_from_title(out.get('t', ''))
                if k: self.mode_cb.setCurrentIndex(max(0, self.mode_cb.findData(k)))
            if here and self.scale_area.currentIndex() == 0:          # its drawn SCALE line too (I/4" is 1/4")
                t = re.sub(r'(SCALE:?\s*)[IL|](?=/)', r'\g<1>1', out.get('t', ''))
                sk = _scale_k(re.sub(r'(?<![A-Z0-9])[IL|](?=/)', '1', t))
                if sk: self._scale_seen = (key, sk); self._show_sheet_scale()
            if here: QTimer.singleShot(0, self._prestart)                # (whether or not the title said what it is)
        timer.timeout.connect(check); timer.start(150)

    def _title_region(self):
        """The box and a strip under it: the title (and its SCALE line) often sits just under the drawing, and a
        box drawn tight around the plan leaves it out."""
        x0, y0, x1, y1 = self.region; h = y1 - y0
        return (x0, y0, x1, min(y1 + max(0.2 * h, 60), self.sheet.page.rect.y1))

    def _title_says_option(self, reg=None):
        """The biggest typed words in the box (its title) call it an option: OPT. CHEF'S KITCHEN. A room named
        OPT. DEN inside a plan isn't its title."""
        from planclean.vec import page_text
        ls = page_text(self.sheet.page, reg or self.region)
        if not ls: return False
        big = max(l.get('size', 0) for l in ls)
        title = ' '.join(l['text'] for l in ls if l.get('size', 0) >= 0.8 * big and big >= 16).upper()
        return bool(re.search(r"\bOPT(\.|ION|IONAL)?\b", title))

    def on_region(self, rect: QRectF):
        self._stop_pre()                       # a new box: the one cleaning early for the old box stops
        self.region = self.sheet.region_from_view(rect); self.view.set_mode('pan'); self.teacher = None
        if hasattr(self, 'scale_area'): self.scale_area.setCurrentIndex(0)      # a new box: its scale from the sheet again
        mk = getattr(self, '_measured', {}).get(getattr(self.sheet, 'path', None))
        if mk: self._set_measured(mk[0], quiet=True)                               # ... or the one measured on this PDF
        self._show_sheet_scale()

        if self.profile and self.sheet.kind == 'pdf': self._guess_pens([p for p in self.sheet.page.get_drawings() if in_region(p, self.region)])
        self.fill_setup()
        if self.profile is None:
            QMessageBox.information(self, 'Builder', 'Choose a builder with New cleanup first.'); return
        self.view.set_mode('box')              # dragging again replaces the box
        self._mode_picked = False
        self._guess_mode()
        self.clean_btn.setEnabled(True)
        QTimer.singleShot(0, self._prestart)
        self.area_lbl.setText('Box drawn. Click <b>Clean up this plan</b>, or drag a new box if it\'s not right.')
        self.statusBar().showMessage('Box drawn. Click Clean up this plan.')

    # ---------- setup tab
    def fill_setup(self):
        """The Teach page's lists. Building them reads every line on the sheet, so it waits until the Teach page
        is shown: flipping through sheets stays quick."""
        self._setup_stale = True
        if self.tabs.currentIndex() == 1: self._fill_setup_now()

    def _fill_setup_now(self):
        self._setup_stale = False
        self.roles.setRowCount(0); self.examples.setRowCount(0)
        if not self.profile or not self.sheet: return
        if self.sheet.kind == 'pdf':
            self.roles_lbl.setText('Click a line type or layer to see it highlighted on the plan.'); self.teach_tabs.setTabText(1, 'Lines && Layers')
            self.sym_lbl.setText('Click one of each kind of symbol on the plan.'); self.teach_tabs.setTabText(0, 'Symbols')
            for ex in self.profile.symbols: self._example_row(ex)          # all of the builder's, box or no box
            self._update_todo()
            self.teach_btn.setEnabled(True)
            self._roles_stale = True
            if self.teach_tabs.currentIndex() == 1: self._fill_roles_now()
        else:
            layers, blocks = dwgin.inventory(self.sheet.doc)
            self.roles_lbl.setText('Layers in this drawing'); self.teach_tabs.setTabText(1, 'Layers')
            for k, n in layers.most_common(): self._role_row(k, n, self.profile.dwg_layer_roles, PEN_ROLES, default='misc')
            self.sym_lbl.setText('Builder blocks: choose what each one is (leave blank to keep as lines)'); self.teach_tabs.setTabText(0, 'Blocks')
            for k, n in blocks.most_common(): self._block_row(k, n)
            self.teach_btn.setEnabled(False)

    def _fill_roles_now(self):
        """The Lines & Layers list of a PDF sheet: it reads every line on the sheet, so it's built only when shown."""
        self._roles_stale = False
        if not (self.profile and self.sheet and self.sheet.kind == 'pdf'): return
        self.roles.setRowCount(0)
        if True:
            area = self.region or tuple(self.sheet.page.rect)        # no box yet: the whole sheet
            paths = [p for p in self.sheet.page.get_drawings() if in_region(p, area)]
            st = sorted(pens_in(paths).items(), key=lambda kv: -kv[1]['count'])
            for k, s in st:
                self.profile.pen_roles.setdefault(k, 'misc')
                self._role_row(k, s['count'], self.profile.pen_roles, PEN_ROLES)
            # the builder's CAD layers, when the PDF kept them: a whole layer can be left off (optional items)
            from collections import Counter
            from planclean.vec import layer_key, layer_default
            lay = Counter(layer_key(p) for p in paths if layer_key(p))
            if lay:
                r = self.roles.rowCount(); self.roles.insertRow(r)
                h = QTableWidgetItem('Drawing layers'); h.setFlags(Qt.ItemIsEnabled); f = h.font(); f.setBold(True); h.setFont(f)
                self.roles.setItem(r, 0, h); self.roles.setSpan(r, 0, 1, 3)
                from planclean.vec import option_wire_layers
                wires = option_wire_layers(self.sheet.page.get_drawings())     # the options' own wiring: left off too
                for k, n in lay.most_common(): self._role_row(k, n, self.profile.pdf_layer_roles, LAYER_ROLES,
                                                              default='remove' if k in wires else layer_default(k), layer=True)

    def _role_row(self, key, count, store, roles, default='misc', layer=False):
        r = self.roles.rowCount(); self.roles.insertRow(r)
        it = QTableWidgetItem((key.split('|')[-1] + ('  (' + key.split('|')[0].split(' - ')[0].strip() + ')' if '|' in key else '')) if layer else key)   # 'A-FP-OPTION  (Plan 1)'
        it.setData(Qt.UserRole, ('layer:' + key) if layer else key)
        it.setToolTip(key); self.roles.setItem(r, 0, it)
        self.roles.setItem(r, 1, QTableWidgetItem(str(count)))
        cb = QComboBox(); cb.addItems(list(roles.values()))
        cb.setCurrentIndex(list(roles).index(store.get(key, default)))
        cb.currentIndexChanged.connect(lambda i, k=key: (store.__setitem__(k, list(roles)[i]), self.profile and self.save_profile()))   # saved straight away
        self.roles.setCellWidget(r, 2, cb)

    def _block_row(self, name, count):
        r = self.examples.rowCount(); self.examples.insertRow(r)
        self.examples.setItem(r, 0, QTableWidgetItem(f'{name}  ({count})'))
        cb = QComboBox(); keys = [''] + [k for k in SYMBOL_TYPES]; cb.addItems(['(keep as lines)'] + [SYMBOL_TYPES[k][0] for k in keys[1:]])
        cur = self.profile.dwg_block_map.get(name, ''); cb.setCurrentIndex(keys.index(cur) if cur in keys else 0)
        def set_(i, n=name):
            if keys[i]: self.profile.dwg_block_map[n] = keys[i]
            else: self.profile.dwg_block_map.pop(n, None)
        cb.currentIndexChanged.connect(set_); self.examples.setCellWidget(r, 1, cb)

    def _example_row(self, ex):
        r = self.examples.rowCount(); self.examples.insertRow(r)
        it = QTableWidgetItem(); it.setIcon(self._example_icon(ex)); it.setData(Qt.UserRole, ex.id); self.examples.setItem(r, 0, it)
        w = getattr(ex, 'where', None) or []
        it.setToolTip(f'{"Learned" if getattr(ex, "learned", False) else "Taught"} on {Path(w[0]).stem}, page {int(w[1]) + 1}. Click to see it.'
                      if len(w) >= 4 else 'Click to see it')
        self.examples.setRowHeight(r, 60)
        btns = QWidget(); h = QHBoxLayout(btns); h.setContentsMargins(2, 2, 2, 2); h.setSpacing(4)
        x = QToolButton(); x.setIcon(_trash_icon()); x.setIconSize(QSize(18, 18)); x.setAutoRaise(True); x.setToolTip('Delete this example'); x.clicked.connect(lambda _=False, e=ex: self.remove_example(e)); h.addWidget(x)
        self.examples.setCellWidget(r, 2, btns); self.examples.resizeColumnToContents(2)
        cb = QComboBox(); keys = list(SYMBOL_TYPES); cb.addItems([SYMBOL_TYPES[k][0] for k in keys]); cb.setCurrentIndex(keys.index(ex.cls) if ex.cls in keys else 0)
        cb.currentIndexChanged.connect(lambda i, e=ex: (setattr(e, 'cls', keys[i]), self._save_quietly())); self.examples.setCellWidget(r, 1, cb)

    def on_role_select(self):
        if not self.sheet or self.sheet.kind != 'pdf': return
        area = self.region or tuple(self.sheet.page.rect)
        rows = {i.row() for i in self.roles.selectedItems()}
        if not rows: self._clear_role_highlight(); return
        key = self.roles.item(min(rows), 0).data(Qt.UserRole)
        if not key: self._clear_role_highlight(); return
        self.view.clear_overlay()
        polys = []
        from planclean.vec import polylines, layer_key
        lay = key[6:] if key.startswith('layer:') else None
        for p in self.sheet.page.get_drawings():
            if (layer_key(p) == lay if lay is not None else pen_key(p) == key) and in_region(p, area):
                for q in polylines(p): polys.append([self.sheet.to_view(*v) for v in q])
        self.view.add_paths(polys, '#ff2d55', 2); self.view.page_item.setOpacity(0.35)

    def _clear_role_highlight(self):
        self.view.clear_overlay()
        if self.result and self.tabs.currentIndex() != 1: self.draw_result()
        elif self.view.page_item: self.view.page_item.setOpacity(1.0)

    def _role_clicked(self, row, _col):
        # clicking the highlighted line type again turns the highlight off
        if getattr(self, '_role_last', None) == row and self.roles.selectionModel().isRowSelected(row):
            self.roles.clearSelection(); self._role_last = None
        else: self._role_last = row

    def start_teach(self):
        if not self.profile: QMessageBox.information(self, 'Builder', 'Choose or create a builder first.'); return
        if not self._can_teach(): QMessageBox.information(self, 'Teach', 'Pick a PDF sheet first.'); return
        self.view.clear_overlay(); self.view.set_mode('teach'); self.show_ex_markers()
        self.statusBar().showMessage('Click the centre of a builder symbol. Green boxes are ones already taught: drag to centre them.')

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus, Qt.Key_Underscore) and getattr(self, '_picked_ex', None) and self.tabs.currentIndex() == 1:
            self.example_resized(self._picked_ex, 1 if e.key() in (Qt.Key_Plus, Qt.Key_Equal) else -1); return
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and getattr(self, '_picked_ex', None) and self.tabs.currentIndex() == 1:
            ex = self._example(self._picked_ex); self._picked_ex = None
            if ex: self.remove_example(ex)
            return
        if e.key() == Qt.Key_F and not e.modifiers() and self.tabs.currentIndex() == 2 and self.result:
            self.start_place_flag(); return
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.tabs.currentIndex() == 2 and self.result and getattr(self, '_sel', None) is not None:
            self.delete_sel(); return
        if e.key() == Qt.Key_R and self.tabs.currentIndex() == 2 and hasattr(getattr(self, '_sel', None), 'cls'):
            self.rotate_sel(-1 if e.modifiers() & Qt.ShiftModifier else 1); return
        if e.key() == Qt.Key_Escape:
            if self.roles.selectedItems(): self.roles.clearSelection(); return
            if getattr(self, '_picked_ex', None): self._picked_ex = None; self.view.select_ex_marker(None); self.examples.clearSelection(); return
            if isinstance(getattr(self, '_sel', None), LineSel): self._sel = None; self._clear_line_hl(); self.statusBar().clearMessage(); return
            self._recentre = None
            self.view.set_mode('review' if self.result else 'pan'); self.statusBar().clearMessage()
        else: super().keyPressEvent(e)

    def on_teach_click(self, p: QPointF):
        if self.view.mode == 'place':
            {'symbol': self.place_symbol, 'arc': self.place_arc, 'flag': self.place_flag, 'measure': self.measure_click}.get(getattr(self, '_placing', 'note'), self.place_note)(p); return
        x, y = self.sheet.from_view(p.x(), p.y())
        self._teacher_at(x, y)
        old = getattr(self, '_recentre', None)
        if old is not None:                      # fixing an off-centre example: same type, new picture
            self._recentre = None
            ex, (cx, cy) = self.teacher.example_at(x, y, old.cls)
            ex.learned = getattr(old, 'learned', False); self._stamp(ex, cx, cy)
            i = next((k for k, e in enumerate(self.profile.symbols) if e.id == old.id), None)
            if i is None: self.profile.symbols.append(ex)
            else: self.profile.symbols[i] = ex
            r = self._example_rowof(old.id)
            if r >= 0: self.examples.removeRow(r)
            self._example_row(ex); self._save_quietly()
            vx, vy = self.sheet.to_view(cx, cy); self.view.add_marker(vx, vy, CLASS_COLORS.get(ex.cls, '#000'), 'fixed')
            self.view.set_mode('review' if self.result else 'pan')
            self.statusBar().showMessage('Example re-centred and saved.', 5000); return
        cls = getattr(self, '_guide_cls', None)            # the guide asked for this one: no need to ask again
        if not cls:
            labels = [v[0] for v in SYMBOL_TYPES.values()]
            choice, ok = QInputDialog.getItem(self, 'What is this symbol?', 'This builder symbol is a:', labels, 0, False)
            if not ok: return
            cls = list(SYMBOL_TYPES)[labels.index(choice)]
        if self.sheet.kind == 'pdf': self._guess_pens(self.teacher.paths)     # teaching before any box: sort the pens first
        # the pens under a taught symbol are electrical
        for k in self.teacher.pens_near(x, y, 4):
            if self.profile.pen_roles.get(k) in (None, 'misc') and not k.startswith('fill'): self.profile.pen_roles[k] = 'electrical'
        self.teacher.refresh()
        ex, (cx, cy) = self.teacher.example_at(x, y, cls)
        if float(ex.image().std()) < 1.0:
            QMessageBox.information(self, 'Teach', 'There\'s no drawing there to learn from. Click right on the centre of the builder\'s symbol.'); return
        self._stamp(ex, cx, cy)
        self.profile.symbols.append(ex); self._example_row(ex); self._save_quietly(); self._ex_marker(ex)
        if cls in (getattr(self.profile, 'not_used', None) or []): self.profile.not_used.remove(cls)
        self._update_todo()                                 # on to the next type

    def _example_icon(self, ex):
        """The taught symbol, drawn sharp from the builder's sheet where it was taught (the learned picture when that
        file is gone), with a red cross on the centre it learned."""
        from PySide6.QtGui import QPainter, QPen
        N = 112                                                   # drawn at twice the 56 shown, for sharp screens
        pm = self._example_from_sheet(ex, N)
        if pm is None:
            img = 255 - ex.image().clip(0, 255).astype('uint8')
            q = QImage(img.data, img.shape[1], img.shape[0], img.strides[0], QImage.Format_Grayscale8).copy()
            pm = QPixmap.fromImage(q).scaled(N, N, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing); p.setPen(QPen(QColor(220, 40, 60), 2)); c = pm.width() // 2; m = pm.height() // 2
        p.drawLine(c - 10, m, c + 10, m); p.drawLine(c, m - 10, c, m + 10); p.end()
        pm.setDevicePixelRatio(2)
        return QIcon(pm)

    def _example_from_sheet(self, ex, n):
        """The area an example covers, cut fresh from the PDF it was taught on, n pixels across; None if that can't be done."""
        w = getattr(ex, 'where', None) or []
        if len(w) < 4 or not str(w[0]).lower().endswith('.pdf'): return None
        try:
            docs = self.__dict__.setdefault('_ex_docs', {})
            if w[0] not in docs:
                if not Path(w[0]).exists(): docs[w[0]] = None
                else: docs[w[0]] = pymupdf.open(w[0])
            d = docs[w[0]]
            if d is None or int(w[1]) >= len(d): return None
            page = d[int(w[1])]; x, y = float(w[2]), float(w[3])
            h = max(ex.half, getattr(ex, 'half_y', 0) or 0) / (getattr(ex, 'shrink', 1.0) or 1.0) * 1.15
            clip = pymupdf.Rect(x - h, y - h, x + h, y + h) * page.rotation_matrix; clip.normalize()
            z = n / clip.width
            pix = page.get_pixmap(clip=clip, matrix=pymupdf.Matrix(z, z), colorspace=pymupdf.csGRAY, alpha=False)
            q = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_Grayscale8).copy()
            return QPixmap.fromImage(q).scaled(n, n, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        except Exception:
            return None

    def _example_rowof(self, eid):
        for r in range(self.examples.rowCount()):
            if self.examples.item(r, 0) and self.examples.item(r, 0).data(Qt.UserRole) == eid: return r
        return -1

    def _stamp(self, ex, x, y):
        """Remember where an example came from, and a picture of the sheet around it."""
        ex.where = [self.sheet.path, getattr(self.sheet, 'index', 0), x, y]
        try: ex.context = _context_png(self.sheet.page, x, y, max(ex.half, getattr(ex, 'half_y', 0) or 0) / (getattr(ex, 'shrink', 1.0) or 1.0))
        except Exception: ex.context = ''

    def _example_ref(self, ex):
        """An example taught on another sheet: what it was, where, and a way back to it."""
        w = getattr(ex, 'where', None) or []
        if not getattr(ex, 'context', '') and len(w) >= 4 and Path(w[0]).exists():
            try:
                d = pymupdf.open(w[0]); ex.context = _context_png(d[int(w[1])], w[2], w[3], max(ex.half, getattr(ex, 'half_y', 0) or 0))
                self._save_quietly()
            except Exception: pass
        dlg = QDialog(self); dlg.setWindowTitle(sym_label(ex.cls).split(' (')[0]); v = QVBoxLayout(dlg)
        where = f'{Path(w[0]).stem}, page {int(w[1]) + 1}' if len(w) >= 4 else 'a plan from before the app kept track'
        v.addWidget(QLabel(f'<b>{sym_label(ex.cls)}</b><br>{"Learned from your review" if getattr(ex, "learned", False) else "Taught"} on {where}.'))
        if getattr(ex, 'context', ''):
            from planclean.profile import b64_to_img
            img = b64_to_img(ex.context); qi = QImage(img.data, img.shape[1], img.shape[0], img.strides[0], QImage.Format_Grayscale8).copy()
            pic = QLabel(); pic.setPixmap(QPixmap.fromImage(qi)); pic.setAlignment(Qt.AlignCenter); v.addWidget(pic)
            v.addWidget(QLabel('The box is what it learned from.'))
        else:
            v.addWidget(QLabel('No picture saved for this one, and its PDF isn\'t where it was.'))
        bb = QDialogButtonBox(); i = self._sheet_index(w[0], int(w[1])) if len(w) >= 4 else -1
        go = bb.addButton('Go to it', QDialogButtonBox.AcceptRole) if i >= 0 else None
        dele = bb.addButton('Delete example', QDialogButtonBox.DestructiveRole); bb.addButton('Close', QDialogButtonBox.RejectRole)
        if i < 0 and len(w) >= 4: v.addWidget(QLabel('<span style="color:#6b7780">To adjust it, add that PDF to a plan and open its page.</span>'))
        choice = {}
        if go: go.clicked.connect(lambda: (choice.setdefault('a', 'go'), dlg.accept()))
        dele.clicked.connect(lambda: (choice.setdefault('a', 'del'), dlg.accept())); bb.rejected.connect(dlg.reject); v.addWidget(bb)
        if not dlg.exec(): return
        if choice.get('a') == 'del':
            if QMessageBox.question(self, 'Delete example', 'Delete this example from the builder?') == QMessageBox.Yes: self.remove_example(ex)
        elif choice.get('a') == 'go':
            self.pages.setCurrentRow(i)
            if not self.region:            # a small box around it, so it can be re-centred or resized right there
                x, y = float(w[2]), float(w[3]); self.region = (x - 80, y - 80, x + 80, y + 80); self.teacher = None
            self.open_teach()
            m = self.view.ex_markers.get(ex.id)
            if m is not None:
                h = max(m.rect().width() / 2, 4.0); c = m.pos()
                self.view.fitInView(QRectF(c.x() - 10 * h, c.y() - 7 * h, 20 * h, 14 * h), Qt.KeepAspectRatio)
                self.view.select_ex_marker(ex.id); self._picked_ex = ex.id

    def goto_example(self, row, _col=None):
        """Clicking a taught symbol in the list: show it on the plan and select it, ready to adjust."""
        it = self.examples.item(row, 0)
        ex = self._example(it.data(Qt.UserRole)) if it else None
        if ex is None: return
        m = self.view.ex_markers.get(ex.id)
        if m is None: self._example_ref(ex); return
        h = max(m.rect().width() / 2, 4.0); c = m.pos()
        self.view.fitInView(QRectF(c.x() - 10 * h, c.y() - 7 * h, 20 * h, 14 * h), Qt.KeepAspectRatio)
        self.view.select_ex_marker(ex.id); self._picked_ex = ex.id
        self.statusBar().showMessage('Selected. Drag it to centre it, drag its edge to resize, Delete to remove it, Esc to let go.')

    def remove_example(self, ex=None):
        if not self.profile: return
        ids = [ex.id] if ex is not None and hasattr(ex, 'id') else [self.examples.item(r, 0).data(Qt.UserRole)
                                                                    for r in {i.row() for i in self.examples.selectedIndexes()}]
        if not ids: return
        for eid in ids:
            self.profile.symbols = [e for e in self.profile.symbols if e.id != eid]
            r = self._example_rowof(eid)
            if r >= 0: self.examples.removeRow(r)
        for eid in ids: self.view.remove_ex_marker(eid)
        self._save_quietly(); self.statusBar().showMessage('Example deleted.', 4000)

    def _ex_marker(self, ex):
        """Show a taught symbol on the plan (when it was taught on this sheet), sized to what it captured."""
        w = getattr(ex, 'where', None) or []
        if len(w) < 4 or not self.sheet or w[0] != self.sheet.path or w[1] != getattr(self.sheet, 'index', 0): return
        per, swap = self._view_axes(w[2], w[3])
        per = per / (getattr(ex, 'shrink', 1.0) or 1.0)           # its size is at full size (a sheet printed small)
        hx, hy = ex.half * per, (getattr(ex, 'half_y', 0.0) or ex.half) * per
        if swap: hx, hy = hy, hx
        vx, vy = self.sheet.to_view(w[2], w[3])
        self.view.add_ex_marker(ex.id, vx, vy, '#2e9e5b', sym_label(ex.cls).split(' (')[0], hx, hy)

    def _view_axes(self, x, y):
        """View units per page point, and whether the page's x runs up and down on screen (a turned sheet)."""
        (vx, vy), (vx2, vy2) = self.sheet.to_view(x, y), self.sheet.to_view(x + 1, y)
        return (math.hypot(vx2 - vx, vy2 - vy) or 1.0), abs(vy2 - vy) > abs(vx2 - vx)

    def show_ex_markers(self):
        self.view.remove_ex_marker()
        if self.profile and self.sheet and self.sheet.kind == 'pdf':
            for ex in self.profile.symbols: self._ex_marker(ex)

    def _guess_pens(self, paths):
        """A builder whose pens were never sorted (no walls known, say when teaching started before any box was
        drawn): fill in the app's guess for each pen not set yet. What's already set stays."""
        if not self.profile or 'wall' in self.profile.pen_roles.values() or not paths: return
        for k, v in guess_roles(paths).items(): self.profile.pen_roles.setdefault(k, v)

    def _teacher_at(self, x, y):
        """What teaching reads the builder's drawing from: the boxed area when the click is well inside it,
        else the drawing around the click (teaching with no box, or outside it, used to learn a blank picture)."""
        r = self.region; M = 30.0
        f = self._print_factor() if self.sheet.kind == 'pdf' else 1.0
        if self.teacher is not None and (getattr(self.teacher, 'f', 1.0) != f or self.teacher.page is not self.sheet.page
                                         or (self.teacher.M is None) != (self._work_page(f) is None)): self.teacher = None
        if r and r[0] + M <= x <= r[2] - M and r[1] + M <= y <= r[3] - M:
            if self.teacher is None or tuple(self.teacher.region) != tuple(r): self.teacher = Teacher(self.sheet.page, r, self.profile, f, self._work_page(f))
            return self.teacher
        t = self.teacher
        if t is not None and t.region[0] + M <= x <= t.region[2] - M and t.region[1] + M <= y <= t.region[3] - M: return t
        self.teacher = Teacher(self.sheet.page, (x - 150.0, y - 150.0, x + 150.0, y + 150.0), self.profile, f, self._work_page(f))
        return self.teacher

    def _work_page(self, f):
        """(page, M): this sheet as the cleanup reads it (turned upright, f times bigger when printed small), or None
        when that's the sheet itself."""
        if self.sheet is None or self.sheet.kind != 'pdf': return None
        key = (self.sheet.path, self.sheet.index, f, self.sheet.page.rotation)
        if getattr(self, '_big', (None,))[0] != key:
            from planclean.vec import working_page
            w = working_page(self.sheet.path, self.sheet.index, f); self._big = (key, w)
        w = self._big[1]
        return None if w is None else (w[0], w[1])

    def _replace_example(self, old, x, y, half=None, half_y=None):
        self._teacher_at(x, y)
        ex, (cx, cy) = self.teacher.example_at(x, y, old.cls, half=half or old.half, snap=False,
                                               half_y=getattr(old, 'half_y', 0.0) if half_y is None else half_y)
        ex.id = old.id; ex.learned = getattr(old, 'learned', False); ex.rotations = old.rotations; ex.threshold = old.threshold
        self._stamp(ex, cx, cy)
        i = next((k for k, e in enumerate(self.profile.symbols) if e.id == old.id), None)
        if i is not None: self.profile.symbols[i] = ex
        r = self._example_rowof(old.id)
        if r >= 0: self.examples.item(r, 0).setIcon(self._example_icon(ex)); self.examples.selectRow(r)
        self._save_quietly(); self._ex_marker(ex); self.view.select_ex_marker(ex.id)
        return ex

    def _example(self, eid):
        return next((e for e in (self.profile.symbols if self.profile else []) if e.id == eid), None)

    def example_moved(self, eid, pos):
        old = self._example(eid)
        if old is None: return
        x, y = self.sheet.from_view(pos.x(), pos.y())
        self._replace_example(old, x, y); self.statusBar().showMessage('Centred and saved.', 4000)

    def example_resized(self, eid, step):
        old = self._example(eid)
        if old is None or len(getattr(old, 'where', []) or []) < 4: return
        half = min(MAX_HALF, max(3.0, old.half + 0.75 * step)); hy = getattr(old, 'half_y', 0.0)
        if hy: hy = min(MAX_HALF, max(3.0, hy * half / old.half))         # a skinny box keeps its shape
        self._replace_example(old, old.where[2], old.where[3], half, hy)
        self.statusBar().showMessage(f'Box {"bigger" if step > 0 else "smaller"}, saved.', 3000)

    def example_sized(self, eid, hw_view, hh_view):
        old = self._example(eid)
        if old is None or len(getattr(old, 'where', []) or []) < 4: return
        x, y = old.where[2], old.where[3]
        per, swap = self._view_axes(x, y); per = per / (getattr(old, 'shrink', 1.0) or 1.0)
        if swap: hw_view, hh_view = hh_view, hw_view
        half = min(MAX_HALF, max(3.0, hw_view / per)); hy = min(MAX_HALF, max(3.0, hh_view / per))
        self._replace_example(old, x, y, half, 0.0 if abs(hy - half) < 0.3 else hy); self.view.select_ex_marker(eid); self._picked_ex = eid
        self.statusBar().showMessage('Box resized and saved.', 3000)

    def example_picked(self, eid):
        r = self._example_rowof(eid)
        if r >= 0: self.examples.selectRow(r); self.examples.scrollToItem(self.examples.item(r, 0))
        self.view.select_ex_marker(eid); self._picked_ex = eid
        self.statusBar().showMessage('Selected. Drag it to centre it, + / − to resize its box, Delete to remove it, Esc to let go.')

    def recentre_example(self, ex):
        if not self.region: QMessageBox.information(self, 'Re-centre', 'Draw a box around the plan first.'); return
        self._recentre = ex; self.view.set_mode('teach')
        self.statusBar().showMessage(f'Click the centre of a {sym_label(ex.cls).split(" (")[0].lower()} on the plan. Esc to cancel.')

    # ---------- clean + review
    CUT = 1      # bump when teaching cuts pictures differently: examples taught on the open sheet are re-cut from their spots

    def _recut_examples(self):
        """Examples taught on this sheet before the cutting changed (Koelbel's S drawn in tiny strokes was being cut
        with its wires and letters, or without the S): their pictures are made again from the same spots, the same
        box sizes, so nobody has to teach them again. Only where tiny-stroke drawing is found: other builders' stay."""
        if not (self.profile and self.sheet and self.sheet.kind == 'pdf'): return
        here = [e for e in self.profile.symbols if getattr(e, 'cut', 0) < self.CUT and len(getattr(e, 'where', None) or []) >= 4
                and Path(str(e.where[0])).name == Path(str(self.sheet.path)).name and int(e.where[1]) == getattr(self.sheet, 'index', 0)]
        if not here: return
        changed = False
        for old in here:
            try:
                t = self._teacher_at(old.where[2], old.where[3])
                if getattr(t, 'stroke_glyphs', None):
                    new_half = None if old.cls in ('switch', 'dimmer') else old.half       # the S alone, at its own size
                    ex, (cx, cy) = t.example_at(old.where[2], old.where[3], old.cls, half=new_half, half_y=getattr(old, 'half_y', 0.0))
                    ex.id = old.id; ex.learned = getattr(old, 'learned', False); ex.where = list(old.where)
                    ex.context = getattr(old, 'context', ''); ex.cut = self.CUT
                    i = next(k for k, e in enumerate(self.profile.symbols) if e.id == old.id); self.profile.symbols[i] = ex
                else: old.cut = self.CUT
                changed = True
            except Exception: pass
        if changed: self._save_quietly()

    def run_clean(self, mode=None):
        self._fresh_profile()
        self._recut_examples()
        if not (self.sheet and self.region and self.profile):
            missing = ('a plan (click New cleanup)' if not self.sheet else 'a builder (click New cleanup)' if not self.profile
                       else 'a box around the plan (drag one on the sheet)')
            QMessageBox.information(self, 'Not ready', f'Still needed: {missing}.'); return
        prof = self.profile
        self.view.focus_region(True)
        if self.sheet.kind == 'pdf':
            prof, mode, self._want_option = self._pdf_clean_args(mode)
            if not prof.symbols and mode not in ('elevation', 'section', 'blank', 'blank?'): QMessageBox.information(self, 'Builder setup', 'Teach this builder at least one symbol first (Teach symbols…).'); return
            self.run_pdf_job(self.sheet.doc.name, self.sheet.index, self.region, prof, mode); return
        else:
            doc, region = self.sheet.doc, self.region
            fn = lambda prog: dwgin.clean_dwg(doc, region, prof, progress=prog)
        run_in_thread(self, fn, self.on_cleaned, 'Cleaning the plan…')

    def _pdf_clean_args(self, mode=None):
        """The builder (at this area's scale) and the mode a PDF area is cleaned with, and whether it's an option."""
        prof = self.profile
        k = self._area_scale(); f = self._print_factor()
        if not k and f != 1.0: k = prof.inches_per_pt * 72 * f            # printed small: the true scale
        import copy as _copy
        if k and round(prof.inches_per_pt * 72) != round(k):      # this area's own scale: the builder's setting stays as it is
            prof = _copy.copy(prof); prof.inches_per_pt = k / 72
        if f != getattr(prof, 'print_factor', 1.0):                    # read at full size (measured on this PDF)
            prof = _copy.copy(prof) if prof is self.profile else prof; prof.print_factor = f
        if not mode:
            mode = self.mode_cb.currentData()
            # guessed blank from its title: switches, outlets and lights on it still make it an electrical plan
            if mode == 'blank' and not self._mode_picked: mode = 'blank?'
        if mode == 'elevation' and self.area_type.currentText() == 'Building section': mode = 'section'   # its notation goes too
        option = mode == 'option'
        if mode == 'option':            # cleaned like a plan (a blank one on a floor plan sheet), then placed as an option
            from planclean.jobs import looks_blank
            mode = 'blank?' if looks_blank(self.sheet.page, self.region) else 'plan'
        return prof, mode, option

    def _job_key(self, path, index, region, prof, mode):
        import pickle
        try: return (path, index, tuple(region), mode, pickle.dumps(prof))
        except Exception: return None

    def _prestart(self):
        """Start cleaning the box as soon as it's drawn, while the mode is picked and Clean is clicked: most of a
        clean is reading the sheet's text, so most of the wait is over by then. Clean with the same box, builder
        and mode picks this up; anything else changed starts afresh (and this one is stopped)."""
        try:
            if not (self.sheet and self.sheet.kind == 'pdf' and self.region and self.profile) or getattr(self, '_job', None): return
            if self.mode_cb.currentData() == 'auto' and self.mode_cb.itemText(0).startswith('Reading'): return   # the title's still being read
            prof, mode, _ = self._pdf_clean_args()
            if not prof.symbols and mode not in ('elevation', 'section', 'blank', 'blank?'): return
            key = self._job_key(self.sheet.doc.name, self.sheet.index, self.region, prof, mode)
            pre = getattr(self, '_pre', None)
            if pre and pre[0] == key and key is not None: return
            self._stop_pre()
            if key is None: return
            self._learning_pause()
            job = CleanJob(self.sheet.doc.name, self.sheet.index, self.region, prof, mode); job.start()
            self._pre = (key, job)
        except Exception: self._pre = None

    def _stop_pre(self):
        pre = getattr(self, '_pre', None); self._pre = None
        if pre and not pre[1].finished:
            try: pre[1].cancel()
            except Exception: pass

    def run_pdf_job(self, path, index, region, prof, mode='auto'):
        self._learning_pause()
        self._clean_prof = prof                  # (the floor plan for Fixtures is cleaned the same way)
        pre = getattr(self, '_pre', None); self._pre = None
        if pre and pre[0] is not None and pre[0] == self._job_key(path, index, region, prof, mode): job = pre[1]   # already under way
        else:
            if pre and not pre[1].finished: pre[1].cancel()
            job = CleanJob(path, index, region, prof, mode)
        self.tabs.setCurrentIndex(0); self.clean_btn.setEnabled(False); self.prog.show()
        state = {'step': 'Starting'}
        timer = QTimer(self)
        def stop():
            timer.stop(); self.prog.hide(); self.clean_btn.setEnabled(True); self._job = None
            try: self.prog_cancel.clicked.disconnect()
            except Exception: pass
        def tick():
            for kind, payload in job.poll():
                if kind == 'progress': state['step'] = payload
                elif kind == 'done':
                    stop(); payload.stats['inches_per_pt'] = prof.inches_per_pt      # the scale it was cleaned at, kept with it
                    self.on_cleaned(attach_to_page(payload, prof, region)); return
                elif kind == 'failed': stop(); self.view.focus_region(False); QMessageBox.critical(self, 'Something went wrong', str(payload)[-2000:]); return
            self.prog_lbl.setText(f"<b>Cleaning…</b> {state['step']} ({int(job.elapsed())} s)")
            self.statusBar().showMessage(f"Cleaning: {state['step']}")
        def cancel():
            if job.finished: return
            job.cancel(); stop(); self.view.focus_region(False); self.statusBar().showMessage('Cleaning cancelled.')
        self.prog_cancel.clicked.connect(cancel)
        timer.timeout.connect(tick)
        self._job = job
        if job.proc is None: job.start()
        tick(); timer.start(200)

    def on_cleaned(self, res: Result):
        self.view.remove_ex_marker(); self._picked_ex = None          # taught-symbol boxes belong to the Teach page
        self.result = res; self._dirty = False; self.tabs.setCurrentIndex(2); self.view.set_mode('review'); self.statusBar().clearMessage()
        from collections import Counter
        c = Counter(s.cls for s in res.symbols)
        parts = ', '.join(f'{n} {sym_label(k).split(" (")[0].lower()}' for k, n in c.most_common())
        self.summary.setText(f'{len(res.symbols)} symbols, {sum(1 for t in res.texts if t.kind == "room")} room names, '
                             f'{sum(1 for t in res.texts if t.kind == "note")} notes')
        if res.stats.get('blank_found') == 'symbols' and self.mode_cb.currentData() == 'blank':
            self.mode_cb.setCurrentIndex(max(0, self.mode_cb.findData('plan')))   # titled a floor plan, but it has electrical
        if res.stats.get('blank'):
            self.summary.setText(f'Cleaned as a blank plan: {sum(1 for t in res.texts if t.kind == "room")} room names, '
                                 f'{sum(1 for t in res.texts if t.kind == "note")} ceiling heights')
        self.summary.setToolTip(f'{parts}.\n{len(res.dropped_labels)} builder labels removed.')
        self.draw_result(); self.fill_review(); self._show_corner(True)
        self.save_btn.setEnabled(True)
        self._update_heights_btn()
        QTimer.singleShot(300, lambda r=res: self.check_scale(r))
        QTimer.singleShot(0, self.view.fit)            # zoom to the box you drew
        self.add_btn.setText('Update in Plan' if self.editing is not None else 'Add to Plan')
        elev = res.stats.get('kind') == 'elevation'
        if self.editing is not None and self.plan and is_elev(self.plan.items[self.editing].area_type) == elev: guess = self.plan.items[self.editing].area_type
        elif elev:
            cur = self.area_type.currentText()
            title = ' '.join(' '.join(t.lines) for t in res.texts if t.kind == 'title').upper()
            guess = ('Building section' if 'SECTION' in title or cur == 'Building section' or res.stats.get('section') else
                     'Interior elevation' if is_elev(cur) and 'Interior' in cur else 'Exterior elevation')
        else: guess = 'Option' if (getattr(self, '_want_option', False) or is_option(res)) else 'Electrical plan'
        if guess == 'Electrical plan' and res.stats.get('blank'): guess = 'Blank plan'     # same place on the template
        if self.area_type.findText(guess) >= 0: self.area_type.setCurrentText(guess)
        self.elev_cb.setVisible(bool(self.plan and len(self.plan.elevations) > 1))     # (an elevation's too: a wrong letter can be fixed)
        if elev:
            self.summary.setText(f'{"Building section" if res.stats.get("section") else "Elevation"}: {res.stats.get("removed", 0)} notes, dimensions and leaders taken off. Click Show original to compare.')
        self.elev_cb.clear(); self.elev_cb.addItem('Elevation: not set', '')
        for n in (self.plan.elevations if self.plan else []): self.elev_cb.addItem(n if n.upper().startswith('ELEV') else f'Elevation: {n}', n)
        if self.plan and len(self.plan.elevations) > 1 and not elev: self.elev_cb.addItem('All Elevations (an option for every one)', ALL_ELEVATIONS)
        if self.editing is not None and self.plan: ev = self.plan.items[self.editing].elevation
        else:
            ev = self.guess_elevation(res) or self.page_elevation(self.sheet)
            if ev and self.plan and ev not in self.plan.elevations:     # read off the sheet: a new elevation for this plan
                self.plan.elevations.append(ev); self.plan.save(); self.elev_cb.insertItem(self.elev_cb.count() - (1 if len(self.plan.elevations) > 2 else 0), ev, ev)
        i = self.elev_cb.findData(ev); self.elev_cb.setCurrentIndex(max(i, 0))
        lv = self.plan.items[self.editing].level if (self.editing is not None and self.plan) else ''
        if lv and self.level_cb.findData(lv) < 0: self.level_cb.addItem(lv, lv)      # named from its title: Level 2, Second...
        self.level_cb.setCurrentIndex(self.level_cb.findData(lv) if lv and self.level_cb.findData(lv) >= 0 else level_rank(res))
        show = self.area_type.currentText() in ('Electrical plan', 'Blank plan'); self.level_cb.setVisible(show)
        self.copy_btn.setVisible(self.area_type.currentText() == 'Blank plan')     # only a blank plan gets its electrical copied

    def _K(self):
        """Building inches per page point for the area on screen (the scale it was cleaned at)."""
        return (self.result.stats.get('inches_per_pt') if self.result is not None else None) or self.profile.inches_per_pt

    def _show_sheet_scale(self):
        """Step 1's Scale, filled in as soon as a box is drawn: the SCALE note found in it, or the builder's usual
        scale when there's none, so a wrong one can be picked over before cleaning."""
        if not hasattr(self, 'scale_area'): return
        k = 0
        if self.sheet is not None and self.sheet.kind == 'pdf' and self.region:
            try: k = self._area_scale()
            except Exception: k = 0
        name = _scale_name
        f = self._print_factor() if self.profile else 1.0
        if k and f != 1.0: txt = f'{name(round(k, 1))} (printed at {100 / f:.0f}%)'
        elif k: txt = f'{name(k)} (from the sheet)'
        elif self.profile and self.region and f != 1.0: txt = f'{name(round(self.profile.inches_per_pt * 72 * f, 1))} (printed at {100 / f:.0f}%)'
        elif self.profile and self.region: txt = f'{name(round(self.profile.inches_per_pt * 72))} (builder\'s usual)'
        else: txt = 'From the sheet'
        self.scale_area.setItemText(0, txt)
        self._check_shrunk()

    def _check_shrunk(self):
        """Warn when a sheet looks printed smaller than its scale (a big sheet shrunk onto letter paper, say):
        at that scale the whole page, or a plan or elevation box, would be too small for a house."""
        lbl = getattr(self, 'shrunk_lbl', None)
        if lbl is None: return
        why = ''
        try:
            if (self.sheet is not None and self.sheet.kind == 'pdf' and self.region and self.profile
                    and not self.scale_area.currentData() and self._print_factor() == 1.0):                       # a scale you picked or measured: trusted
                k = self._area_scale() or self.profile.inches_per_pt * 72
                r = self.sheet.page.rect
                page_ft = max(r.width, r.height) / 72 * k / 12
                x0, y0, x1, y1 = self.region
                box_ft = max(x1 - x0, y1 - y0) / 72 * k / 12
                at = _scale_name(round(k, 1))
                if page_ft < 50:
                    why = 'This sheet looks printed smaller than its scale says, so sizes would come out wrong.'
                elif self.mode_cb.currentData() in ('plan', 'blank', 'elevation', 'section') and box_ft < 22:
                    why = 'This sheet looks printed smaller than its scale says, so sizes would come out wrong.'
        except Exception: why = ''
        lbl.setText(f'⚠ {why} Click Measure the Scale… and click both ends of a dimension.' if why else '')
        lbl.setVisible(bool(why)); self.measure_btn.setVisible(bool(why))

    def start_measure(self):
        """Step 1's Measure: two clicks on the ends of a dimension, then its length, give the sheet's true scale
        (for builders whose sheets are printed shrunk, so the SCALE note on them is wrong)."""
        if self.sheet is None or self.sheet.kind != 'pdf': return
        if self.view.mode == 'place' and getattr(self, '_placing', '') == 'measure':     # clicked again: cancel
            self._end_measure(); return
        self._measure_back = self.view.mode if self.view.mode != 'place' else 'box'
        self._measure_pts = []; self._placing = 'measure'; self.view.set_mode('place', self.view.red_cross_cursor())
        self.view.set_hint('Click one end of a dimension')
        if not getattr(self, '_measure_hooked', False):
            self._measure_hooked = True
            self.view.modeChanged.connect(lambda m: m != 'place' and (self._clear_measure_marks(), self.view.set_hint(None)))
        self.statusBar().showMessage('Measure: zoom in and click one end of a dimension (the longer the better). Clicks snap to the nearest line end. Esc to cancel.')

    def _clear_measure_marks(self):
        for it in getattr(self, '_measure_marks', []):
            try: self.view.scene_.removeItem(it)
            except Exception: pass
        self._measure_marks = []

    def _end_measure(self):
        self.view.set_mode(getattr(self, '_measure_back', 'box')); self.statusBar().clearMessage()

    def measure_click(self, p):
        from PySide6.QtGui import QPen
        pen = QPen(QColor('#e0457b')); pen.setCosmetic(True); pen.setWidth(2)
        self._measure_marks = getattr(self, '_measure_marks', [])
        x, y = self._snap_end(*self.sheet.from_view(p.x(), p.y()))        # onto the nearest line end (a dimension's tick)
        p = QPointF(*self.sheet.to_view(x, y))
        self._measure_pts.append((x, y))
        r = 4 / max(self.view.transform().m11(), 1e-6)
        for a, b in (((-r, 0), (r, 0)), ((0, -r), (0, r))):
            self._measure_marks.append(self.view.scene_.addLine(p.x() + a[0], p.y() + a[1], p.x() + b[0], p.y() + b[1], pen))
        if len(self._measure_pts) < 2:
            self._measure_first = p; self.view.set_hint('Now click the other end', start=p)
            self.statusBar().showMessage('Measure: now click the other end. Esc to cancel.'); return
        self.view.set_hint(None)
        q = self._measure_first
        self._measure_marks.append(self.view.scene_.addLine(q.x(), q.y(), p.x(), p.y(), pen))
        (x0, y0), (x1, y1) = self._measure_pts
        dx, dy = abs(x1 - x0), abs(y1 - y0)
        if min(dx, dy) <= 0.15 * max(dx, dy): dist = max(dx, dy)      # a level or plumb dimension: just its length that way
        else: dist = (dx ** 2 + dy ** 2) ** 0.5
        if dist < 5:
            self._measure_pts = []; self._clear_measure_marks(); self.view.set_hint('Same spot: click one end of a dimension')
            self.statusBar().showMessage('Those were the same spot. Click one end of a dimension. Esc to cancel.'); return
        self._ask_measured(dist)

    def _snap_end(self, x, y):
        """The line end on the sheet nearest (x, y), within a few screen pixels, else (x, y) itself."""
        import numpy as np
        sh = self.sheet
        if getattr(sh, '_ends', None) is None:
            pts = []
            try:
                for d in sh.page.get_cdrawings():
                    for it in d.get('items', ()):
                        if it[0] == 'l': pts += [tuple(it[1]), tuple(it[2])]
                        elif it[0] == 'c': pts += [tuple(it[1]), tuple(it[4])]
                        elif it[0] == 're': r = it[1]; pts += [(r[0], r[1]), (r[2], r[1]), (r[0], r[3]), (r[2], r[3])]
            except Exception: pts = []
            sh._ends = np.array(pts, float).reshape(-1, 2)
        e = sh._ends
        if not len(e): return x, y
        reach = 10 / max(self.view.transform().m11() * PX_PER_PT, 1e-6)       # 10 screen pixels, in page points
        d = np.hypot(e[:, 0] - x, e[:, 1] - y); i = int(d.argmin())
        return (float(e[i, 0]), float(e[i, 1])) if d[i] <= reach else (x, y)

    def _ask_measured(self, dist):
        d = QDialog(self); d.setWindowTitle('Measure'); v = QVBoxLayout(d)
        v.addWidget(QLabel('<b>How long is that dimension?</b>'))
        v.addWidget(QLabel('As written on the plan, e.g. 12\'-0", 12\' 6" or 150"'))
        ed = QLineEdit(getattr(self, '_last_measure', '')); v.addWidget(ed)
        keep = QCheckBox(f'Also save it as {self.profile.name}\'s scale for future plans' if self.profile else '')
        keep.setVisible(bool(self.profile) and self.admin()); v.addWidget(keep)
        keep.setChecked(bool(self.__dict__.pop('_measure_keep_default', False)))
        msg = QLabel(''); msg.setStyleSheet('color:#c0392b'); v.addWidget(msg)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel); v.addWidget(bb); bb.rejected.connect(d.reject)
        got = {}
        def ok():
            inches = _parse_length(ed.text())
            if not inches: msg.setText('Type a length like 12\'-0"'); return
            got['k'] = inches / (dist / 72); d.accept()
        bb.accepted.connect(ok)
        res = d.exec(); self._end_measure()
        if res != QDialog.Accepted or 'k' not in got: return
        self._last_measure = ed.text().strip()
        k = got['k']
        near = next((x for _, x in SCALES if abs(k - x) / x < 0.03), None)     # a printed-to-scale sheet: its usual scale
        k = near or round(k, 1)
        # the scale the sheet says it's at: measured bigger means it was printed that many times smaller than full size
        cur = self.scale_area.currentData()
        said = cur if cur and not self.scale_area.currentText().startswith('Measured') else (self._sheet_scale() or round(self.profile.inches_per_pt * 72))
        f = k / said if said else 1.0
        if abs(f - 1) < 0.05: f = 1.0
        self._measured = getattr(self, '_measured', {}); self._measured[self.sheet.path] = (k, f)
        self._set_measured(k); self.teacher = None; self._check_shrunk()
        if keep.isChecked() and self.profile:
            if f != 1.0: self.profile.print_factor = round(f, 3)
            else: self.profile.inches_per_pt = k / 72
            self.save_profile()
            self.statusBar().showMessage(f'Scale set to {_scale_name(k)} for this PDF and for {self.profile.name} from now on.', 8000)

    def _scale_picked(self, i):
        if self.scale_area.itemData(i) == -1:                            # Measure from a dimension…: back to what it was, then measure
            self.scale_area.setCurrentIndex(self._scale_prev if self._scale_prev < self.scale_area.count() - 1 else 0)
            if self.sheet is not None and self.sheet.kind == 'pdf': self.start_measure()
        else: self._scale_prev = i

    def _set_measured(self, k, quiet=False):
        """Pick the measured scale in Step 1's Scale (a standard one when it's that, else a Measured item)."""
        i = self.scale_area.findData(k)
        if i <= 0:
            for j in range(self.scale_area.count()):
                if self.scale_area.itemText(j).startswith('Measured'): self.scale_area.removeItem(j); break
            i = self.scale_area.count() - 1                                  # just above Measure from a dimension…
            self.scale_area.insertItem(i, f'Measured: {_scale_name(k)}', k)
        self.scale_area.setCurrentIndex(i)
        if not quiet: self.statusBar().showMessage(f'Scale set to {_scale_name(k)} for this PDF (measured).', 8000)

    def _area_scale(self):
        """The scale to clean this area at (building inches per paper inch, 48 for 1/4"), or 0 for the builder's own.
        From the sheet: the SCALE note in the box when it's typed text (a note drawn as lines is read during the clean)."""
        k = self.scale_area.currentData() if hasattr(self, 'scale_area') else 0
        if k: return k
        return self._sheet_scale() * (self._print_factor() if self.profile else 1.0)

    def _print_factor(self):
        """How many times smaller than full size this sheet is printed: measured on this PDF, else the builder's."""
        m = getattr(self, '_measured', {}).get(getattr(self.sheet, 'path', None))
        if m: return m[1]
        return float(getattr(self.profile, 'print_factor', 1.0) or 1.0) if self.profile else 1.0

    def _sheet_scale(self):
        """The SCALE note in the box (as printed), or 0."""
        k = 0
        if getattr(self, '_scale_seen', None) and self._scale_seen[0] == (getattr(self.sheet, 'index', 0), tuple(self.region or ())):
            return self._scale_seen[1]
        try:
            from planclean.vec import page_text
            x0, y0, x1, y1 = self._title_region()
            for l in page_text(self.sheet.page):
                b = l['bbox']
                if x0 <= (b[0] + b[2]) / 2 <= x1 and y0 <= (b[1] + b[3]) / 2 <= y1:
                    k = _scale_k(l['text'])
                    if k: return k
        except Exception: pass
        return 0

    def check_scale(self, res):
        """From the sheet: a SCALE note read off the drawn letters that differs from the scale it was cleaned at
        cleans it again at the sheet's scale (once). The builder's own setting isn't changed."""
        if not (self.profile and res is self.result) or self.sheet is None or self.sheet.kind != 'pdf': return
        if hasattr(self, 'scale_area') and self.scale_area.currentData(): return          # you picked the scale
        if self._print_factor() != 1.0: return                                             # printed small: the note's scale isn't the true one
        used = round(res.stats.get('inches_per_pt', self.profile.inches_per_pt) * 72)
        for t in res.texts:
            k = _scale_k(' '.join(t.lines))
            if not k: continue
            key = (getattr(self.sheet, 'index', 0), tuple(self.region or ()))
            if k != used and getattr(self, '_scale_seen', None) != (key, k):
                self._scale_seen = (key, k)
                self._show_sheet_scale()
                name = next(n for n, v in SCALES if v == k)
                self.statusBar().showMessage(f'This sheet says {name}: cleaning it again at that scale…', 8000)
                self.run_clean(); return
            return

    def _area_type(self):
        """What the area is on the template: a blank plan takes an electrical plan's place (its electrical goes on later)."""
        t = self.area_type.currentText()
        return 'Electrical plan' if t == 'Blank plan' else t

    def area_type_changed(self, _=None):
        """Switching between a plan, a blank plan and an elevation cleans the box again that way."""
        if not self.result or not (self.sheet and self.sheet.kind == 'pdf'): return
        t = self.area_type.currentText()
        want = 'section' if t == 'Building section' else 'elevation' if is_elev(t) else 'blank' if t == 'Blank plan' else 'option' if t == 'Option' else 'plan'
        was = ('section' if self.result.stats.get('section') else 'elevation') if self.result.stats.get('kind') == 'elevation' \
            else 'blank' if self.result.stats.get('blank') else 'plan'
        if want != was and not (want == 'option' and was in ('plan', 'blank')): self.run_clean(want)

    def guess_elevation(self, res):
        """An elevation name written inside the box (e.g. 'ELEVATION B - MODERN') picks the elevation."""
        if not self.plan: return ''
        from planclean.plan import guess_page_elevation
        e = guess_page_elevation(' '.join(' '.join(t.lines) for t in res.texts), self.plan.elevations)   # the area's own title: "PLAN - 'A'"
        if e: return e
        words = ' ' + ' '.join(' '.join(t.lines) for t in res.texts).upper() + ' '
        import re, difflib
        for n in self.plan.elevations:
            if re.search(r'\b' + re.escape(n.upper()) + r'\b', words): return n
        toks = re.findall(r'[A-Z]{4,}', words)
        for n in self.plan.elevations:
            if any(difflib.SequenceMatcher(None, n.upper(), t).ratio() >= 0.8 for t in toks): return n
        # a name you haven't typed yet: 'ELEVATION A - MODERN' adds Modern to the plan's elevations
        m = None
        for ln in (l.upper().strip() for t in res.texts for l in t.lines):
            m = re.search(r'ELEV(?:ATION)?\.?\s+[A-Z0-9]?\s*[-–:]\s*([A-Z][A-Z ]{2,})$', ln)
            if m: break
        if m and len(self.plan.elevations) < 3:
            n = m.group(1).strip().title()
            if n.upper() not in ('PLAN', 'ELECTRICAL', 'ELECTRICAL PLAN'):
                self.plan.elevations.append(n); self.plan.save(); self.elev_cb.addItem(n, n); return n
        return ''

    def _show_corner(self, on):
        """The Undo and Show original buttons over the cleaned plan."""
        self.orig_btn.setVisible(on); self.undo_btn.setVisible(on); self._update_undo_btn()
        c = self._corner; c.adjustSize(); c.move(self.view.viewport().width() - c.width() - 14, 14); c.raise_()

    def _update_undo_btn(self):
        self.undo_btn.setEnabled(any(u[0] is self.result for u in getattr(self, '_undo', [])))

    def _hide_orig_btn(self):
        self.orig_btn.blockSignals(True); self.orig_btn.setChecked(False); self.orig_btn.setText('Show original')
        self.orig_btn.blockSignals(False); self._show_corner(False)
        self.show_orig.blockSignals(True); self.show_orig.setChecked(False); self.show_orig.blockSignals(False)
        if self.view.page_item is not None: self.view.page_item.setOpacity(1.0)

    def _orig_toggled(self, on):
        self.orig_btn.setText('Hide original' if on else 'Show original')
        if self.show_orig.isChecked() != on: self.show_orig.setChecked(on)   # redraws
        else: self.draw_result()

    def _view_pt(self, X, Y):
        return self.sheet.to_view(*self.result.to_page(X, Y))

    def _magenta_sheet(self):
        pm = self.view.page_item.pixmap(); key = pm.cacheKey()
        if getattr(self, '_mag', (None, None))[0] != key:
            from PySide6.QtGui import QPainter, QPixmap
            out = QPixmap(pm); p = QPainter(out)
            p.setCompositionMode(QPainter.CompositionMode_Screen); p.fillRect(out.rect(), QColor('#ff00ff')); p.end()  # black lines -> magenta, white stays
            self._mag = (key, out)
        return self._mag[1]

    def draw_result(self):
        if hasattr(self, 'sel_box'): self.sel_box.setVisible(hasattr(getattr(self, '_sel', None), 'cls') and self.result is not None and getattr(self, '_sel', None) in self.result.symbols)
        if not self.result: return
        self._line_idx = None; self._line_hl = []
        self.view.clear_overlay()
        self.view.page_item.setOpacity(0.0)
        bg = self.view.scene_.addRect(self.view.sceneRect(), Qt.NoPen, QColor('white')); bg.setZValue(-1); self.view.overlay.append(bg)
        if self.show_orig.isChecked():
            # the builder's original in magenta under the cleaned plan, easy to tell apart when comparing
            om = self.view.scene_.addPixmap(self._magenta_sheet()); om.setPos(self.view.page_item.pos())
            om.setTransform(self.view.page_item.transform()); om.setZValue(-0.5); om.setOpacity(0.55)
            self.view.overlay.append(om)
        polys = {}
        shapes = self.block_shapes()
        # wires end where your block's POINT says (e.g. the centre of a wall light's circle)
        wire_lines, wire_arcs = dxfout.retarget_wires(self.result, lambda s: shapes.block(self.settings.block_for(s.cls)))
        solids, greys = [], {}
        for role, pts, f in wire_lines:
            if role == 'poche':           # the builder's grey wall fill, each fill on its own (two that overlap don't cancel out)
                if len(pts) > 2: greys.setdefault(f, []).append([self._view_pt(*p) for p in pts])
                continue
            polys.setdefault(role, []).append([self._view_pt(*p) for p in pts])
            if f and len(pts) > 2: solids.append([self._view_pt(*p) for p in pts])
        for grp in greys.values():
            g = self.view.add_paths(grp, '#c4c4c4', 0, fill=True); g.setZValue(5.5)      # under the wall lines
        if solids: self.view.add_paths(solids, '#111', 0, fill=True)
        from planclean.wiring import arc_points
        if self.show_removed.isChecked() and getattr(self.result, 'original', None):
            it = self.view.add_paths([[self._view_pt(*p) for p in pts] for pts in self.result.original], '#f08c8c', 0)
            it.setOpacity(0.7); it.setZValue(5)
        for role, cx, cy, r, a0, a1 in wire_arcs:
            polys.setdefault(role, []).append([self._view_pt(*p) for p in arc_points(cx, cy, r, a0, a1)])
        # a wall's weight as on a full-size sheet: on one printed small (Koelbel's at 31%) the same weight shrinks with it
        sm = (self.result.stats or {}).get('sheet_map')
        shrink = math.hypot(sm[0], sm[1]) if sm else 1.0
        for role, ps in polys.items():
            self.view.add_paths(ps, {'wall': '#111', 'wiring': '#555'}.get(role, '#888'), 1.5 * min(1.0, shrink) if role == 'wall' else 0)
        shapes = self.block_shapes()
        for s in self.result.symbols:
            if s.cls == 'remove': continue
            x, y = self._view_pt(s.x, s.y)
            polys = [[self._view_pt(*p) for p in pts] for pts in shapes.placed(s, self.settings.block_for(s.cls))]
            col = '#d00000' if s.review else '#000000'
            it = self.view.add_paths(polys, col, 0); it.setZValue(8); it.setData(0, s)
            fills = [[self._view_pt(*p) for p in pts] for pts in shapes.placed(s, self.settings.block_for(s.cls), filled=True)]
            if fills:
                fi = self.view.add_paths(fills, col, 0, fill=True); fi.setZValue(8); fi.setData(0, s)
            for tx_, ty_, th, trot, ttxt in shapes.placed_texts(s, self.settings.block_for(s.cls)):
                # text insert is its baseline-left corner; draw it the same way
                # the sheet can be turned relative to the drawing, so map the text's own frame
                # (its baseline direction and its up direction) through the same transform as the lines
                ppi = self.view_px_per_inch()
                vx, vy = self._view_pt(tx_, ty_); f = QFont('Arial'); f.setPixelSize(max(2, int(round(th * ppi * 1.35))))
                ti = self.view.scene_.addSimpleText(ttxt, f); ti.setBrush(QColor(col))
                asc = ti.boundingRect().height() * 0.78
                c_, s_ = math.cos(math.radians(trot)), math.sin(math.radians(trot))
                ax, ay = self._view_pt(tx_ + c_, ty_ + s_); ux, uy = self._view_pt(tx_ - s_, ty_ + c_)
                X = ((ax - vx) / ppi, (ay - vy) / ppi); Y = ((ux - vx) / ppi, (uy - vy) / ppi)
                ti.setTransform(QTransform(X[0], X[1], -Y[0], -Y[1], vx + asc * Y[0], vy + asc * Y[1]))
                ti.setZValue(8); ti.setData(0, s); self.view.overlay.append(ti)
            # an invisible, clickable area over the symbol; review items get a red ring
            hit = self.view.add_marker(x, y, '#d00000' if s.review else '#00000000', payload=s, ring=bool(s.review), r=11)
            hit.setBrush(QColor(0, 0, 0, 1))
        px_per_in = self.view_px_per_inch()
        for t in self.result.texts:
            x, y = self._view_pt(t.x, t.y)
            h_in = {'room': self.settings.text_height_room, 'title': self.settings.text_height_title}.get(t.kind, self.settings.text_height_note)
            f = QFont('Arial'); f.setPixelSize(max(2, int(round(h_in * px_per_in / 0.72))))
            it = self.view.scene_.addSimpleText(('⚑ ' if t.kind == 'flag' else '') + '\n'.join(t.lines), f)
            it.setBrush(QColor('#e07000' if t.kind == 'flag' else '#d00000' if t.review else '#000000'))
            br = it.boundingRect(); it.setPos(x - br.width() / 2, y - br.height() / 2)
            it.setZValue(9); it.setData(0, t); self.view.overlay.append(it)

    def view_px_per_inch(self):
        a = self._view_pt(0, 0); b = self._view_pt(12, 0)
        return math.hypot(b[0] - a[0], b[1] - a[1]) / 12

    def block_shapes(self):
        if getattr(self, '_shapes', None) is None or self._shapes.doc is not self.library():
            self._shapes = BlockShapes(self.library())
        return self._shapes

    def fill_review(self):
        self.review.clear(); self.flags.clear()
        for s in self.result.symbols:
            if s.review:
                it = QListWidgetItem(f'{sym_label(s.cls).split(" (")[0]}: {s.review}'); it.setData(Qt.UserRole, s); self.review.addItem(it)
        for t in self.result.texts:
            if t.kind == 'flag':
                it = QListWidgetItem(f'⚑ {" ".join(t.lines)}'); it.setData(Qt.UserRole, t); self.flags.addItem(it)
            elif t.review:
                it = QListWidgetItem(f'Note "{" ".join(t.lines)}": {t.review}'); it.setData(Qt.UserRole, t); self.review.addItem(it)
        self.review_tabs.setTabText(0, f'Needs a look ({self.review.count()})' if self.review.count() else 'Needs a look')
        self.review_tabs.setTabText(1, f'Flags ({self.flags.count()})' if self.flags.count() else 'Flags')
        self._sel = None

    # ---------- picking lines and arcs on the cleaned plan (an extra leader, an arrow, a stray line) to delete them
    def _line_polys(self, ref):
        from planclean.wiring import arc_points
        if ref[0] == 'l': return [self.result.lines[ref[1]][1]]
        _, cx, cy, r, a0, a1 = self.result.arcs[ref[1]]
        return [arc_points(cx, cy, r, a0, a1)]

    def _line_index(self):
        """Every segment of the result's lines and arcs, in view coordinates, with what it belongs to."""
        if getattr(self, '_line_idx', None) is not None: return self._line_idx
        import numpy as np
        A, B, own, refs = [], [], [], []
        for kind, n in (('l', len(self.result.lines)), ('a', len(self.result.arcs))):
            for i in range(n):
                ref = (kind, i); k = len(refs); refs.append(ref)
                for pts in self._line_polys(ref):
                    v = [self._view_pt(*p) for p in pts]
                    if kind == 'l' and self.result.lines[i][2] and len(v) > 2: v = v + [v[0]]     # a filled shape (an arrowhead): its closing edge too
                    for p, q in zip(v, v[1:]): A.append(p); B.append(q); own.append(k)
        self._line_idx = (np.array(A, float).reshape(-1, 2), np.array(B, float).reshape(-1, 2), np.array(own, int), refs)
        return self._line_idx

    def _seg_dist(self, P):
        import numpy as np
        A, B, own, refs = self._line_index()
        if len(A) == 0: return A, own, refs, np.zeros(0)
        d = B - A; L2 = (d ** 2).sum(1); L2[L2 == 0] = 1e-12
        t = np.clip(((P - A) * d).sum(1) / L2, 0, 1)
        return A, own, refs, np.hypot(*(A + d * t[:, None] - P).T)

    def _arrow_partners(self, ref, near=None):
        """A leader and its arrowhead go together. The arrowhead is a small closed shape: one closed or filled
        outline, or a few short strokes joined end to end (how Pulte draws it). Clicking either picks both.
        Drawing units (inches on the drawing)."""
        import numpy as np
        L = self.result.lines
        if ref[0] != 'l': return set()
        V = [np.asarray(q, float) for _, q, _ in L]
        HEAD = 18.0
        size = lambda i: float(np.ptp(V[i], axis=0).max()) if len(V[i]) else 0.0
        def seg_d(P, i):
            v = V[i]; A, B = v[:-1], v[1:]; d = B - A; l2 = (d ** 2).sum(1); l2[l2 == 0] = 1e-12
            t = np.clip(((P - A) * d).sum(1) / l2, 0, 1); return float(np.hypot(*(A + d * t[:, None] - P).T).min())
        def closed_one(i):
            n = len(V[i]); shut = n >= 2 and float(np.hypot(*(V[i][0] - V[i][-1]))) < 0.5
            return size(i) <= HEAD and ((n == 4 and shut) or (n == 3 and L[i][2]))     # a triangle
        def shape_from(i):
            """The small closed shape piece i belongs to, or None."""
            if L[i][0] == 'wiring': return None
            if closed_one(i): return {i}
            if len(V[i]) != 2 or size(i) > HEAD: return None
            got = {i}; frontier = [i]
            while frontier:
                k = frontier.pop()
                for e in (V[k][0], V[k][-1]):
                    for j in range(len(L)):
                        if j in got or len(V[j]) != 2 or L[j][0] == 'wiring' or size(j) > HEAD: continue
                        if min(float(np.hypot(*(e - V[j][0]))), float(np.hypot(*(e - V[j][-1])))) < 0.1:      # drawn as one: corners meet exactly
                            got.add(j); frontier.append(j)
                if len(got) > 3: return None
            if len(got) != 3: return None            # a triangle
            E = np.vstack([V[k][[0, -1]] for k in got])
            for e in E:                                   # closed: every corner is shared
                if int((np.hypot(*(E - e).T) < 0.1).sum()) < 2: return None
            if float(np.ptp(E, axis=0).max()) > HEAD: return None
            return got
        def bends(j, shape):
            """The rest of a leader past its bends (the short landing line under the note): lines joined end to end."""
            got = {j}; frontier = [j]
            while frontier and len(got) < 4:
                k = frontier.pop()
                for e in (V[k][0], V[k][-1]):
                    if any(seg_d(e, h) <= 0.75 for h in shape): continue        # the arrow end
                    for m in range(len(L)):
                        if m in got or m in shape or L[m][0] in ('wall', 'wiring') or len(V[m]) < 2: continue
                        if min(float(np.hypot(*(e - V[m][0]))), float(np.hypot(*(e - V[m][-1])))) < 0.1:
                            got.add(m); frontier.append(m)
            return got if len(got) < 4 else {j}
        me = ref[1]
        shape = shape_from(me)
        if shape is not None:
            # the leader: a longer line (not part of the shape) that starts on the shape
            big = 1.5 * max(size(k) for k in shape)
            cands = [j for j in range(len(L)) if j not in shape and L[j][0] != 'wiring' and len(V[j]) >= 2 and size(j) > big
                     and min(seg_d(e, k) for e in (V[j][0], V[j][-1]) for k in shape) <= 0.75]
            keep = (shape - {me}) | (bends(cands[0], shape) if len(cands) == 1 else set())
            return {('l', k) for k in keep}
        if L[me][0] in ('wall', 'wiring'): return set()
        out = set()
        for e in (V[me][0], V[me][-1]):
            near = [j for j in range(len(L)) if j != me and L[j][0] != 'wiring' and size(j) <= HEAD and seg_d(e, j) <= 0.75]
            for j in near:
                sh = shape_from(j)
                if sh is not None and me not in sh: out |= {('l', k) for k in sh | bends(me, sh)} - {ref}; break
        return out

    def on_line_click(self, p, shift):
        """A click on the cleaned plan away from symbols and notes: pick the line or arc under it (Shift adds more)."""
        if not self.result or self.tabs.currentIndex() != 2: return
        import numpy as np
        t = self.view.transform(); px = 1.0 / max(math.sqrt(abs(t.m11() * t.m22() - t.m12() * t.m21())), 1e-9)   # view units per screen pixel
        A, own, refs, dist = self._seg_dist(np.array([p.x(), p.y()]))
        cur = self._sel if isinstance(getattr(self, '_sel', None), LineSel) else None
        if len(dist) == 0 or float(dist.min()) > 7 * px:
            if cur is not None and not shift: self._sel = None; self._clear_line_hl(); self.statusBar().clearMessage()
            return
        ref = refs[int(own[int(dist.argmin())])]
        w = wires.whole(self.result, ref)
        group = set(w[0]) if w else {ref} | self._arrow_partners(ref)
        if shift and cur is not None:
            refs_ = cur.refs - group if ref in cur.refs else cur.refs | group
        else:
            refs_ = group
        self._clear_line_hl(); self.sel_box.hide()
        if not refs_: self._sel = None; self.statusBar().clearMessage(); return
        self._sel = LineSel(refs_); self._show_line_sel()
        if refs_ == set(w[0] if w else ()):
            self.statusBar().showMessage('Selected an arc. Drag its middle to bend it, or an end to another symbol. Delete removes it (⌘Z undoes).'); return
        n = len(refs_)
        self.statusBar().showMessage(f'Selected {"a line" if n == 1 else f"{n} lines"}. Delete removes {"it" if n == 1 else "them"} '
                                     f'(⌘Z undoes). Shift-click to pick more, Esc to let go.')

    def _clear_line_hl(self):
        for it in getattr(self, '_line_hl', []) or []:
            if it.scene() is not None: self.view.scene_.removeItem(it)
        self._line_hl = []

    def _show_line_sel(self):
        s = self._sel
        polys = [[self._view_pt(*q) for q in pts] for ref in s.refs for pts in self._line_polys(ref)]
        it = self.view.add_paths(polys, '#2f7fb0', 0)
        pen = it.pen(); pen.setWidthF(5); pen.setCosmetic(True); it.setPen(pen); it.setOpacity(0.55); it.setZValue(7)
        self._line_hl = [it]
        first = next(iter(s.refs)); w = wires.whole(self.result, first)
        if w is None or set(w[0]) != s.refs: return
        self._grip_wire = w
        for k, p in ((0, w[1][0]), (-1, w[1][-1]), ('mid', wires.middle(w[1]))):
            g = self.view.add_marker(0, 0, '#2f7fb0', payload=Grip(k), ring=True, r=6)
            g.setFlag(g.GraphicsItemFlag.ItemIgnoresTransformations); g.setPos(*self._view_pt(*p))     # (the same size at any zoom)
            g.setBrush(QColor('white')); g.setZValue(12); self._line_hl.append(g)

    def move_grip(self, g, p, done):
        """A selected wire's handle dragged: its middle bends it, an end goes to another symbol."""
        w = getattr(self, '_grip_wire', None)
        if not self.result or w is None or not isinstance(getattr(self, '_sel', None), LineSel): return
        chain, pts = w; to = self._to_drawing(*self.sheet.from_view(p.x(), p.y()))
        if g.grip == 'mid': new = wires.through(pts[0], to, pts[-1])
        else:
            s = wires.symbol_at(self.result, to, 12.0)
            new = wires.moved(pts, g.grip, (s.x, s.y) if s is not None else to)
        for it in self._line_hl:
            if it.scene() is not None: self.view.scene_.removeItem(it)
        if not done:
            it = self.view.add_paths([[self._view_pt(*q) for q in new]], '#2f7fb0', 0)
            pen = it.pen(); pen.setWidthF(3); pen.setCosmetic(True); it.setPen(pen); it.setZValue(12); self._line_hl = [it]; return
        self._snap(); wires.remove(self.result, chain)
        self._pick_wire(wires.put(self.result, new[0], wires.middle(new), new[-1]))
        self.statusBar().showMessage('Changed. ⌘Z to undo.', 4000)

    def _pick_wire(self, ref):
        self._sel = LineSel(wires.whole(self.result, ref)[0]); sel = self._sel
        self.draw_result(); self.fill_review(); self._sel = sel; self._show_line_sel(); self._show_corner(True)

    def start_place_arc(self):
        if not self.result: return
        if self.view.mode == 'place' and getattr(self, '_placing', '') == 'arc':     # clicked again: cancel
            self.view.set_mode('review'); self.statusBar().clearMessage(); return
        self._placing = 'arc'; self._arc_from = None; self.view.set_mode('place', Qt.CrossCursor)
        self.statusBar().showMessage('Adding an arc: click one symbol, then the other. Esc to cancel.')

    def place_arc(self, p):
        to = self._to_drawing(*self.sheet.from_view(p.x(), p.y())); s = wires.symbol_at(self.result, to, 14.0)
        at = (s.x, s.y) if s is not None else to
        if self._arc_from is None:
            self._arc_from = at; self.view.set_hint('Now the other end', QPointF(*self._view_pt(*at))); return
        a = self._arc_from; self._arc_from = None; self.view.set_hint(None); self.view.set_mode('review')
        if math.hypot(at[0] - a[0], at[1] - a[1]) < 2: self.statusBar().clearMessage(); return
        self._snap(); q = wires.between(a, at)
        self._pick_wire(wires.put(self.result, q[0], wires.middle(q), q[-1]))
        self.statusBar().showMessage('Added. Drag its middle to bend it. ⌘Z to undo.', 6000)

    def delete_lines(self, s):
        self._snap()
        res = self.result; gone = []
        for kind, i in sorted(s.refs, key=lambda r: -r[1]):
            gone += self._line_polys((kind, i))
            (res.lines if kind == 'l' else res.arcs).pop(i)
        res.original = list(res.original or []) + [list(map(tuple, g)) for g in gone]   # Show what was removed shows it
        self._sel = None; self.draw_result(); self.fill_review(); self._show_corner(True)
        n = len(s.refs)
        self.statusBar().showMessage(f'Deleted {"the line" if n == 1 else f"{n} lines"}. ⌘Z to undo.', 5000)

    def on_review_item(self, it):
        self.on_pick(it.data(Qt.UserRole), zoom=True)

    def highlight(self, x, y, zoom=True):
        """Draw a box around the item being looked at and zoom to it."""
        old = getattr(self, '_hl', None)
        if old is not None and old.scene() is not None: self.view.scene_.removeItem(old)
        r = 22 * max(1.0, self.view_px_per_inch() * 8 / 22)
        from PySide6.QtGui import QPen, QBrush
        self._hl = self.view.scene_.addRect(QRectF(x - r, y - r, 2 * r, 2 * r), QPen(QColor('#4a90b8'), 0), QBrush(QColor(142, 197, 222, 90)))
        self._hl.setPen(QPen(QColor('#4a90b8'), 3)); self._hl.pen().setCosmetic(True)
        p = self._hl.pen(); p.setCosmetic(True); self._hl.setPen(p)
        self._hl.setZValue(20); self.view.overlay.append(self._hl)
        if zoom: self.view.fitInView(QRectF(x - 8 * r, y - 5 * r, 16 * r, 10 * r), Qt.KeepAspectRatio)

    def on_pick(self, obj, zoom=False, ask=True):
        self._clear_line_hl()
        self._sel = obj; self.sel_box.setVisible(hasattr(obj, 'cls'))
        if hasattr(obj, 'cls'):
            self.edit_type.setCurrentIndex(list(SYMBOL_TYPES).index(obj.cls))
            x, y = self._view_pt(obj.x, obj.y); self.highlight(x, y, zoom)
            self.statusBar().showMessage(f'Selected: {sym_label(obj.cls)} (match {obj.score:.2f}) {" ".join(obj.mods)}')
        else:
            x, y = self._view_pt(obj.x, obj.y); self.highlight(x, y, zoom)
            self.statusBar().showMessage(f'Selected {"flag" if obj.kind == "flag" else "note"}: {" ".join(obj.lines)}. Drag to move it, double-click to edit or delete it.')
            if ask: self.edit_note(obj)

    def edit_note(self, obj):
        """Change a note's words, or delete it."""
        d = QDialog(self); d.setWindowTitle('Flag' if obj.kind == 'flag' else 'Note'); v = QVBoxLayout(d)
        v.addWidget(QLabel('Text (use / for a new line):'))
        ed = QLineEdit(' / '.join(obj.lines)); ed.setMinimumWidth(420); v.addWidget(ed)
        always = QCheckBox(f'When deleting: also leave this wording off future {self.profile.name if self.profile else "builder"} plans')
        always.setVisible(obj.kind == 'note' and len(obj.lines) == 1); v.addWidget(always)
        bb = QDialogButtonBox(); save = bb.addButton('Save', QDialogButtonBox.AcceptRole)
        dele = bb.addButton('Delete flag' if obj.kind == 'flag' else 'Delete note', QDialogButtonBox.DestructiveRole); bb.addButton('Cancel', QDialogButtonBox.RejectRole)
        choice = {}
        save.clicked.connect(lambda: (choice.setdefault('a', 'save'), d.accept()))
        dele.clicked.connect(lambda: (choice.setdefault('a', 'delete'), d.accept()))
        bb.rejected.connect(d.reject); v.addWidget(bb)
        if not d.exec(): return
        self._snap()
        if choice.get('a') == 'delete' or not ed.text().strip(('/ ')):
            if obj in self.result.texts: self.result.texts.remove(obj)
            if always.isChecked() and obj.kind == 'note': self._learn_drop(obj)
            self._sel = None
        else:
            obj.lines = [l.strip() for l in ed.text().split('/') if l.strip()]; obj.review = ''
        self._after_review_change(); self._show_corner(True)

    def _snap(self):
        """Remember the review as it is now, so the next change can be undone."""
        if not self.result: return
        self._dirty = True               # an area reopened from the plan keeps this change when you move on (_keep_changes)
        import copy as _copy
        prof = (list(self.profile.symbols), list(self.profile.drop_labels)) if self.profile else None
        geo = (list(self.result.lines), list(self.result.arcs), list(self.result.original or []))
        self._undo.append((self.result, _copy.deepcopy((self.result.symbols, self.result.texts)), prof, geo))
        del self._undo[:-50]; self._update_undo_btn()

    def undo(self):
        while self._undo and self._undo[-1][0] is not self.result: self._undo.pop()   # from another area
        if not self._undo: self.statusBar().showMessage('Nothing to undo.', 3000); return
        _, (syms, texts), prof, geo = self._undo.pop()
        self.result.symbols, self.result.texts = syms, texts
        self.result.lines, self.result.arcs, self.result.original = list(geo[0]), list(geo[1]), list(geo[2])
        if prof and self.profile:
            changed = (len(prof[0]) != len(self.profile.symbols) or prof[1] != self.profile.drop_labels)
            self.profile.symbols, self.profile.drop_labels = list(prof[0]), list(prof[1])
            if changed: self._save_quietly(); self.fill_setup()
        self._sel = None; self.draw_result(); self.fill_review(); self._update_heights_btn(); self._update_undo_btn(); self.statusBar().showMessage('Undone.', 3000)

    def change_type(self, i):
        s = getattr(self, '_sel', None)
        if s is None or not hasattr(s, 'cls'): return
        self._snap()
        s.cls = list(SYMBOL_TYPES)[i]; self._learn_symbol(s, by_user=True)
        if s.review: s.review = f'Changed to {sym_label(s.cls).split(" (")[0].lower()}: check it, then Looks right'
        self._stay_on(s)           # stay on it to check its turn; Looks right moves on

    def delete_sel(self):
        s = getattr(self, '_sel', None)
        if s is None: return
        if isinstance(s, LineSel): self.delete_lines(s); return
        self._snap()
        if hasattr(s, 'cls'): self.result.symbols.remove(s)
        elif s in self.result.texts:
            self.result.texts.remove(s)          # just from this plan (the note's own window can leave it off for good)
        self._sel = None; self._after_review_change()

    def _to_drawing(self, x, y):
        """Page point -> drawing units of the cleaned plan (the inverse of result.to_page)."""
        f = self.result.to_page; o = f(0, 0); a = f(1, 0); b = f(0, 1)
        m = ((a[0] - o[0], b[0] - o[0]), (a[1] - o[1], b[1] - o[1])); det = m[0][0] * m[1][1] - m[0][1] * m[1][0]
        u, v = x - o[0], y - o[1]
        return ((m[1][1] * u - m[0][1] * v) / det, (-m[1][0] * u + m[0][0] * v) / det)

    def start_place_symbol(self):
        if not self.result: return
        if self.view.mode == 'place' and getattr(self, '_placing', '') == 'symbol':     # clicked again: cancel
            self.view.set_mode('review'); self.statusBar().clearMessage(); return
        self._placing = 'symbol'; self.view.set_mode('place', Qt.CrossCursor)
        self.statusBar().showMessage('Adding a symbol: click the centre of the one it missed. Esc to cancel.')

    def place_symbol(self, p):
        self.view.set_mode('review')
        labels = [v[0] for v in SYMBOL_TYPES.values()]
        last = getattr(self, '_last_sym', 0)
        choice, ok = QInputDialog.getItem(self, 'Add a symbol', 'This symbol is a:', labels, last, False)
        if not ok: self.statusBar().clearMessage(); return
        self._last_sym = labels.index(choice); cls = list(SYMBOL_TYPES)[self._last_sym]
        x, y = self.sheet.from_view(p.x(), p.y()); ex = None
        self._snap()
        if self.sheet.kind == 'pdf' and self.region and self.profile:
            try:                      # centre it on the builder's drawing, and learn it so next time it's found
                ex, (x, y) = self._teacher_at(x, y).example_at(x, y, cls); ex.learned = True
                self._stamp(ex, x, y)
            except Exception: ex = None
            # a fix is only a suggestion: it goes into the builder once other plans' fixes show it helps (learning.py)
            self._not_learned = ''
            if ex is not None and not self._worth_learning(ex): ex = None
        X, Y = self._to_drawing(x, y)
        from planclean.result import Sym
        s = Sym(cls=cls, x=X, y=Y, src=(x, y), review='Added by hand: check its turn, then Looks right', added=True)
        fw = self._face_wall(x, y)
        if fw:                                   # sit it on the nearest wall, facing into the room
            d, (ux, uy) = fw; s.dx, s.dy = ux, -uy; s.wall = d * self._K()
        self.result.symbols.append(s)
        if ex is not None: self._suggest(ex)
        self._stay_on(s)
        self.statusBar().showMessage('Added. R turns it, arrows or drag move it, ⌘Z undoes it.'
                                     + (f' ({self._not_learned})' if getattr(self, '_not_learned', '') else ''), 10000)

    def _face_wall(self, x, y, reach_in=18.0):
        """The nearest wall straight up, down, left or right of a page point: (distance, direction away from it)."""
        if not (self.profile and self.sheet and self.sheet.kind == 'pdf' and self.region): return None
        from planclean.vec import pen_key, polylines, in_region, is_filled
        from planclean.engine import paired_walls
        K = self._K(); reach = reach_in / K
        box = (x - reach, y - reach, x + reach, y + reach)
        near = [p for p in self.sheet.page.get_drawings() if p['rect'].x1 >= box[0] and p['rect'].x0 <= box[2]
                and p['rect'].y1 >= box[1] and p['rect'].y0 <= box[3] and not is_filled(p)]
        roles = self.profile.pen_roles
        walls = [p for p in near if roles.get(pen_key(p)) == 'wall']
        if len(walls) < 2:                       # one pen for everything: walls by shape
            elec = [p for p in self.sheet.page.get_drawings() if roles.get(pen_key(p)) == 'electrical' and in_region(p, self.region)]
            ids = paired_walls([p for p in elec if all(i[0] in ('l', 're', 'qu') for i in p['items'])], K)
            walls = [p for p in near if id(p) in ids] or walls
        best = None
        for p in walls:
            for q in polylines(p):
                for a, b in zip(q, q[1:]):
                    if abs(a[1] - b[1]) < 0.05 * abs(a[0] - b[0]) and min(a[0], b[0]) <= x <= max(a[0], b[0]):
                        d = abs((a[1] + b[1]) / 2 - y); u = (0.0, 1.0 if y > (a[1] + b[1]) / 2 else -1.0)
                    elif abs(a[0] - b[0]) < 0.05 * abs(a[1] - b[1]) and min(a[1], b[1]) <= y <= max(a[1], b[1]):
                        d = abs((a[0] + b[0]) / 2 - x); u = (1.0 if x > (a[0] + b[0]) / 2 else -1.0, 0.0)
                    else: continue
                    if 1.0 < d < reach and (best is None or d < best[0]): best = (d, u)
        return best

    def start_place_note(self):
        if not self.result: return
        if self.view.mode == 'place' and getattr(self, '_placing', '') == 'note':     # clicked again: cancel
            self.view.set_mode('review'); self.statusBar().clearMessage(); return
        self._placing = 'note'; self.view.set_mode('place', Qt.IBeamCursor); self.statusBar().showMessage('Adding a note: click on the plan where it goes. Esc to cancel.')

    def place_note(self, p):
        self.view.set_mode('review')
        text, ok = QInputDialog.getText(self, 'Add a note', 'Note (use / for a new line):', text=getattr(self, '_last_note', ''))
        if not ok or not text.strip(' /'): self.statusBar().clearMessage(); return
        self._last_note = text
        self._snap()
        X, Y = self._to_drawing(*self.sheet.from_view(p.x(), p.y()))
        self.result.texts.append(Text('note', [l.strip() for l in text.split('/') if l.strip()], X, Y))
        self.draw_result(); self.statusBar().showMessage('Note added. ⌘Z to undo.', 4000)

    def start_place_flag(self):
        if not self.result: return
        if self.view.mode == 'place' and getattr(self, '_placing', '') == 'flag':     # clicked again: cancel
            self.view.set_mode('review'); self.statusBar().clearMessage(); return
        self._placing = 'flag'; self.view.set_mode('place', self.view.flag_cursor()); self.statusBar().showMessage('Adding a flag: click the spot on the plan. Esc to cancel.')

    def place_flag(self, p):
        """A flag: something to fix by hand in CAD later. It isn't drawn on the plan; it goes in the CHECK list."""
        self.view.set_mode('review')
        text, ok = QInputDialog.getText(self, 'Flag', 'What needs fixing here? (e.g. draw the arc to the fan)')
        if not ok or not text.strip(): self.statusBar().clearMessage(); return
        self._snap()
        X, Y = self._to_drawing(*self.sheet.from_view(p.x(), p.y()))
        self.result.texts.append(Text('flag', [text.strip()], X, Y))
        self.draw_result(); self.fill_review(); self.review_tabs.setCurrentIndex(1); self.flags.setCurrentRow(self.flags.count() - 1)
        self.view.set_mode('place', self.view.flag_cursor())          # keep flagging until Esc
        self.statusBar().showMessage('Flagged. Click the next spot to flag, or Esc when you\'re done. ⌘Z to undo.')

    def heights_from_sheet(self):
        """Find the floor plan by its drawing: the sheet whose walls match this area and that has ceiling heights there."""
        if not self.result or self.result.stats.get('kind') == 'elevation' or not self.region: return
        others = [sh for sh in self.sheets if sh is not self.sheet and sh.kind == 'pdf']
        if not others: QMessageBox.information(self, 'Ceiling heights', 'Add the floor plan to this plan first (File ▸ Add files to this plan…).'); return
        from planclean import heights
        from planclean.vec import in_region
        page, reg = self.sheet.page, tuple(self.region)
        plans = None    # an option is found in the plan beside it on its sheet, and gets that plan's heights
        option = self._area_type() == 'Option' or is_option(self.result)
        if option:      # [] when that plan isn't saved yet: found on the sheet instead
            same = lambda f: os.path.normcase(os.path.abspath(f or '')) == os.path.normcase(os.path.abspath(self.sheet.path or ''))
            plans = [tuple(it.region) for it in (self.plan.items if getattr(self, 'plan', None) else [])
                     if it.area_type == 'Electrical plan' and same(it.file) and it.kind == self.sheet.kind
                     and it.page == getattr(self.sheet, 'index', 0) and tuple(it.region) != reg]
        def work(prog):
            mine = [p for p in page.get_drawings() if in_region(p, reg)]
            return heights.find_heights(mine, reg, [(k, sh.page) for k, sh in enumerate(others)], prog, page=page, plans=plans)
        def done(r):
            if r is None:
                if option:      # an option has no room names of its own to measure a section's height under
                    QMessageBox.information(self, 'Ceiling heights', 'Couldn\'t find this option on the floor plans. '
                                            'Use Add Note to type its ceiling height in.'); return
                self._heights_from_section(others)    # none on the plans (Koelbel): measured off the building section
                return
            k, words, off, _ = r; sh = others[k]
            near = any(w.get('near') for w in words)
            x0, y0, x1, y1 = reg; m = 24.0      # a height near the edge of the box belongs to a room cut off by it
            res = self.result
            # by the walls only: each height lands where it sits on the floor plan (under the room name when there's one right there)
            found = [f for f in heights.transfer(words, [], self.profile.room_names if self.profile else {}, off)
                     if x0 + m <= f[1] <= x1 - m and y0 + m <= f[2] <= y1 - m]
            before = len(res.texts)
            self._add_heights(found, sh, exact=True)
            if near and len(res.texts) > before:     # the option shows only part of its room: its room's height, from just past its edge
                res.texts[before].review = res.texts[before].review or f'Ceiling height for this option is its room\'s on {sh.label}: check it'
                self.fill_review()
        run_in_thread(self, work, done, 'Looking for the ceiling heights…')

    def _heights_from_section(self, others):
        """No heights printed on the plans: measure this floor's ceiling off the building section (level line to the
        floor framing above it) and put it under every room name, marked APPROX. and in Review to check."""
        res = self.result
        rooms = [t for t in res.texts if t.kind == 'room' and t.lines]
        if not rooms:
            QMessageBox.information(self, 'Ceiling heights', 'No ceiling heights found, and this plan has no room names to put them under.'); return
        from planclean import sections
        K = self._pdf_clean_args()[0].inches_per_pt
        srcs = [(sh.doc.name, sh.index) for sh in others]
        title = ' '.join(' '.join(t.lines) for t in res.texts if t.kind == 'title')
        n = sections.story_number(title)      # Main/Upper on the dropdown can't say which of 3 or 4 levels it is: asked instead
        def work(prog):
            import pymupdf
            docs = {}; pages = []
            for k, (path, i) in enumerate(srcs):        # its own copy: the pages on screen aren't touched from here
                if path not in docs: docs[path] = pymupdf.open(path)
                pages.append((k, docs[path][i]))
            return sections.find(pages, K, prog)
        def done(r):
            if r is None:
                QMessageBox.information(self, 'Ceiling heights', 'Couldn\'t find ceiling heights for this area. (Porches and patios often don\'t have one.)\n\n'
                                        'If the plans show no heights, add the sheet with the building section and try again.'); return
            k, stories = r; sh = others[k]
            heights = {m: sections.as_height(c) for m, c in stories}
            text = heights.get(n)
            if text is None and len(set(heights.values())) == 1: text = next(iter(heights.values()))
            if text is None:        # the title doesn't say (Koelbel's is drawn as lines): one click to pick the level
                items = [f'Level {m}: {h}' for m, h in heights.items()]
                last = getattr(self, '_section_level', None)
                choice, ok = QInputDialog.getItem(self, 'Ceiling heights', f'Measured on {sh.label}. Which level is this plan?', items,
                                                  items.index(last) if last in items else 0, False)
                if not ok: return
                self._section_level = choice; text = heights[list(heights)[items.index(choice)]]
            found = [(text, *res.to_page(t.x, t.y), (t.lines[0], *res.to_page(t.x, t.y))) for t in rooms]
            before = len(res.texts)
            self._add_heights(found, SimpleNamespace(label=f'the building section on {sh.label}'), each=True)
            new = res.texts[before:]
            if new:     # one line in Needs a look for all of them, not one per room
                new[0].review = new[0].review or f'Ceiling heights ({len(new)}) measured on the building section ({sh.label}): check them'
            self.fill_review()
        from types import SimpleNamespace
        run_in_thread(self, work, done, 'Measuring the ceiling height on the building section…')

    def _heights_pick(self, others):
        """The old way: you say which sheet, and they're lined up by the room names both sheets share."""
        labels = [sh.label for sh in others]
        last = getattr(self, '_heights_sheet', None)
        choice, ok = QInputDialog.getItem(self, 'Ceiling heights', 'Which sheet shows the ceiling heights for this floor?', labels,
                                          labels.index(last) if last in labels else 0, False)
        if not ok: return
        self._heights_sheet = choice; sh = others[labels.index(choice)]
        from planclean import heights
        run_in_thread(self, lambda prog: heights.read_sheet(sh.page, prog), lambda words, sh=sh: self._place_heights(words, sh), 'Reading the ceiling heights…')

    def _place_heights(self, words, sh):
        from planclean import heights
        from planclean.vec import pen_key, in_region
        res = self.result
        rooms = [(t.lines[0], *res.to_page(t.x, t.y)) for t in res.texts if t.kind == 'room' and t.lines]
        if not rooms:
            QMessageBox.information(self, 'Ceiling heights', 'This plan has no room names to line the sheets up by. Use Add a note to type them in.'); return
        names = self.profile.room_names if self.profile else {}
        est = heights.estimate(words, rooms, names)
        if est is None:
            QMessageBox.information(self, 'Ceiling heights', f'Couldn\'t line up {sh.label} with this plan: not enough of the same room names on both. '
                                    'Check it\'s the same floor, or use Add Note to type them in.'); return
        walls = {k for k, v in (self.profile.pen_roles if self.profile else {}).items() if v == 'wall'}
        mine = [p for p in self.sheet.page.get_drawings() if pen_key(p) in walls and in_region(p, self.region)]
        off = heights.refine(mine, self.region, sh.page.get_drawings(), est, walls)
        x0, y0, x1, y1 = self.region
        found = [f for f in heights.transfer(words, rooms, names, off) if x0 <= f[1] <= x1 and y0 <= f[2] <= y1]
        self._add_heights(found, sh)

    def _add_heights(self, found, sh, exact=False, each=False):
        """found: [(text, x, y, room or None)] in page points. exact: the sheets were lined up by the drawing,
        so a height with no room name can stay right where it was."""
        from planclean.heights import is_height
        res = self.result
        if not found:
            QMessageBox.information(self, 'Ceiling heights', f'No ceiling heights on {sh.label} for this part of the plan.'); return
        self._snap()
        room_text = {}
        for t in res.texts:
            if t.kind == 'room' and t.lines: room_text[(t.lines[0], *res.to_page(t.x, t.y))] = t
        gap = (self.settings.text_height_room + self.settings.text_height_note) * 0.75 + 1.0
        o, a1 = res.to_page(0, 0), res.to_page(1, 0); su = math.hypot(a1[0] - o[0], a1[1] - o[1]) or 1.0   # page points per drawing unit
        def room_above(x, y):        # a room name just above the height (in the plan's own up and down, whatever the sheet's turn)
            X, Y = self._to_drawing(x, y)
            near = [k for k, t in room_text.items() if abs(t.x - X) * su < 70 and -12 < (t.y - Y) * su < 50]
            return min(near, key=lambda k: math.hypot(room_text[k].x - X, room_text[k].y - Y)) if near else None
        import numpy as np
        from planclean.heights import HEIGHT
        segs = [(res.to_page(*p), res.to_page(*q)) for role, pts, _ in res.lines if role == 'wall' for p, q in zip(pts, pts[1:])]
        A = np.array([s_[0] for s_ in segs] or np.zeros((0, 2)), float); B = np.array([s_[1] for s_ in segs] or np.zeros((0, 2)), float)
        def walled(p, q):            # a wall between two spots: they're in different rooms
            if not len(A): return False
            p, q = np.array(p, float), np.array(q, float)
            cr = lambda o, a, b: (a[..., 0] - o[..., 0]) * (b[..., 1] - o[..., 1]) - (a[..., 1] - o[..., 1]) * (b[..., 0] - o[..., 0])
            d1, d2 = cr(A, B, p), cr(A, B, q); d3, d4 = cr(p, q, A), cr(p, q, B)
            return bool(np.any((d1 * d2 < 0) & (d3 * d4 < 0)))
        segs_all = [(res.to_page(*p), res.to_page(*q)) for role, pts, _ in res.lines for p, q in zip(pts, pts[1:])]
        A2 = np.array([s_[0] for s_ in segs_all] or np.zeros((0, 2)), float); B2 = np.array([s_[1] for s_ in segs_all] or np.zeros((0, 2)), float)
        def enclosed(x, y, reach=500.0):     # some of this plan's drawing on all four sides: not off in a part this area doesn't show
            if not len(A2): return True
            cr = lambda o, a, b: (a[..., 0] - o[..., 0]) * (b[..., 1] - o[..., 1]) - (a[..., 1] - o[..., 1]) * (b[..., 0] - o[..., 0])
            p = np.array([x, y], float)
            for d in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                q = p + np.array(d) * reach
                if not np.any((cr(A2, B2, p) * cr(A2, B2, q) < 0) & (cr(p, q, A2) * cr(p, q, B2) < 0)): return False
            return True
        value = lambda n: re.sub(r'[^0-9]', '', HEIGHT.search(n.upper()).group(0)) if HEIGHT.search(n.upper()) else n
        def already(text, x, y, rt):
            """The same height in the same room (nothing but open floor between them), already on this plan
            (or just put there: the floor plan often shows a room's height twice, and it can be read twice)."""
            for t in (before if each else res.texts):     # each: one per room, even in rooms open to each other
                n = ' '.join(t.lines)
                if t.kind != 'note' or not is_height(n.upper()) or value(n) != value(text): continue
                px, py = res.to_page(t.x, t.y)
                if math.hypot(px - x, py - y) < 70 or (math.hypot(px - x, py - y) < 170 and not walled((px, py), (x, y))): return True
                if rt is not None and abs(t.x - rt.x) < 60 and 0 < rt.y - t.y < gap * 3: return True
            return False
        had = any(t.kind == 'note' and is_height(' '.join(t.lines).upper()) for t in res.texts)
        n = 0; placed = 0; under = {}
        if exact: found = [f for f in found if enclosed(f[1], f[2])]
        before = list(res.texts)
        for text, x, y, room in found:
            room = room if room in room_text else None if exact else room_above(x, y)   # lined up by the walls: right where it was
            rt = room_text.get(room) if room else None
            if already(text, x, y, rt): continue
            if rt is not None:
                k = under.get(id(rt), 0); under[id(rt)] = k + 1
                X, Y = rt.x, rt.y - gap - k * self.settings.text_height_note * 1.4; review = ''
            else:
                X, Y = self._to_drawing(x, y); placed += 1
                review = ('Ceiling height: check where it landed' if not exact else
                          'Ceiling height from the floor plan: delete it if this room already shows one' if had else '')
            res.texts.append(Text('note', [text], X, Y, review=review)); n += 1
        self.draw_result(); self.fill_review(); self._update_heights_btn()
        if n == 0:
            if self._undo: self._undo.pop(); self._update_undo_btn()     # nothing changed: nothing to undo
            QMessageBox.information(self, 'Ceiling heights', f'Found {len(found)} ceiling height{"s" if len(found) != 1 else ""} on {sh.label} '
                                    'for this area, but they\'re all here already. Nothing new to add.'); return
        msg = f'Added {n} ceiling height{"s" if n != 1 else ""} from {sh.label}.'
        if n - placed: msg += f'\n\n{n - placed} went under {"their room names" if n - placed > 1 else "its room name"}.'
        if placed: msg += ((f'\n\n{placed} {"are" if placed > 1 else "is"} right where {"they sit" if placed > 1 else "it sits"} on that sheet.') if exact else
                           f'\n\n{placed} had no room name here, so {"they sit" if placed > 1 else "it sits"} where {"they were" if placed > 1 else "it was"} on that sheet: check in Review.')
        if exact and had and placed: msg += ' The area already had some heights, so the new ones are in Review to check for repeats.'
        if len(found) > n: msg += f'\n\n{len(found) - n} {"were" if len(found) - n > 1 else "was"} already here.'
        QMessageBox.information(self, 'Ceiling heights', msg + '\n\n⌘Z undoes it.')

    def rooms_from_sheet(self, others=None):
        """Room names from the floor plan: the part of another sheet whose walls match this area (a ceiling plan has none)."""
        if not self.result or self.result.stats.get('kind') == 'elevation' or not self.region: return
        picked = others is not None
        others = others or [sh for sh in self.sheets if sh is not self.sheet and sh.kind == 'pdf']
        if not others: QMessageBox.information(self, 'Room names', 'Add the floor plan to this plan first (File ▸ Add files to this plan…).'); return
        from planclean import rooms
        from planclean.vec import in_region
        page, reg = self.sheet.page, tuple(self.region)
        names = self.profile.room_names if self.profile else {}
        def work(prog):
            mine = [p for p in page.get_drawings() if in_region(p, reg)]
            kw = dict(min_score=0.2, near_best=1.0) if picked else {}       # the sheet you picked: its best spot, however weak
            return rooms.find_rooms(mine, reg, [(k, sh.page) for k, sh in enumerate(others)], names, prog, **kw)
        def done(r):
            if r is None:
                if picked:
                    QMessageBox.information(self, 'Room names', f'Couldn\'t find room names on {others[0].label} for this area. Use Add Note to type them in.'); return
                all_ = [sh for sh in self.sheets if sh is not self.sheet and sh.kind == 'pdf']
                b = QMessageBox.question(self, 'Room names',
                    'Couldn\'t find room names for this area on the other sheets in this plan.\n\n'
                    'If the floor plan isn\'t in this plan yet, add it (File ▸ Add files to this plan…) and try again.\n\n'
                    'Pick the sheet yourself instead?', QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if b != QMessageBox.Yes: return
                labels = [sh.label for sh in all_]
                last = getattr(self, '_rooms_sheet', None)
                choice, ok = QInputDialog.getItem(self, 'Room names', 'Which sheet shows the room names for this floor?', labels,
                                                  labels.index(last) if last in labels else 0, False)
                if ok: self._rooms_sheet = choice; self.rooms_from_sheet([all_[labels.index(choice)]])
                return
            k, found, _ = r
            self._add_rooms(found, others[k])
        run_in_thread(self, work, done, 'Looking for the room names…')

    def _add_rooms(self, found, sh):
        """found: [(name, x, y)] in this sheet's page points, right where each sits on the floor plan."""
        res = self.result
        have = [(' '.join(t.lines).upper(), *res.to_page(t.x, t.y)) for t in res.texts if t.kind == 'room']
        new = []
        for name, x, y in found:
            if any(math.hypot(hx - x, hy - y) < (60 if n == name.upper() else 20) for n, hx, hy in have): continue   # already named here
            new.append((name, x, y)); have.append((name.upper(), x, y))
        if not new:
            QMessageBox.information(self, 'Room names', f'Found {len(found)} room name{"s" if len(found) != 1 else ""} on {sh.label} '
                                    'for this area, but they\'re all here already. Nothing new to add.'); return
        self._snap()
        for name, x, y in new:
            X, Y = self._to_drawing(x, y); res.texts.append(Text('room', [name], X, Y))
        self.draw_result(); self.fill_review()
        msg = f'Added {len(new)} room name{"s" if len(new) != 1 else ""} from {sh.label}, each where it sits on that sheet: ' + ', '.join(n for n, _, _ in new) + '.'
        if len(found) > len(new): msg += f'\n\n{len(found) - len(new)} {"were" if len(found) - len(new) > 1 else "was"} already here.'
        msg += '\n\nClick one to change it, or Delete it if it\'s wrong.'
        QMessageBox.information(self, 'Room names', msg + '\n\n⌘Z undoes it.')

    def fixtures_from_sheet(self):
        """Toilets, sinks, counters, tubs, showers and stairs from the floor plan: the part of another sheet whose
        walls match this area, cleaned as a blank plan, and what it has inside the building that this one doesn't."""
        res = self.result
        if not res or res.stats.get('kind') == 'elevation' or not self.region or self.sheet.kind != 'pdf': return
        others = [sh for sh in self.sheets if sh is not self.sheet and sh.kind == 'pdf']
        if not others: QMessageBox.information(self, 'Fixtures', 'Add the floor plan to this plan first (File ▸ Add files to this plan…).'); return
        from planclean import fixtures
        walls = [[res.to_page(x, y) for x, y in pts] for role, pts, f in res.lines if role in ('wall', 'opening')]
        srcs = [(sh.doc.name, sh.index) for sh in others]
        def work(prog):
            import pymupdf
            docs = {}
            pages = []
            for k, (path, i) in enumerate(srcs):       # its own copy: the pages on screen aren't touched from here
                if path not in docs: docs[path] = pymupdf.open(path)
                pages.append((k, docs[path][i]))
            return fixtures.find_floor_plan(pages, walls, prog)
        def found(r):
            if r is None:
                QMessageBox.information(self, 'Fixtures', 'Couldn\'t find the floor plan for this area on the other sheets in this plan.\n\n'
                                        'If it isn\'t in this plan yet, add it (File ▸ Add files to this plan…) and try again.'); return
            k, dx, dy, _ = r; sh = others[k]
            x0, y0, x1, y1 = self.region
            prof = getattr(self, '_clean_prof', None) or self.profile
            job = CleanJob(sh.doc.name, sh.index, (x0 + dx, y0 + dy, x1 + dx, y1 + dy), prof, 'blank')
            dlg = QProgressDialog(f'Cleaning {sh.label} for its fixtures…', 'Cancel', 0, 0, self)
            dlg.setWindowModality(Qt.WindowModal); dlg.setMinimumDuration(0); dlg.show()
            timer = QTimer(self)
            def tick():
                for kind, payload in job.poll():
                    if kind == 'progress': dlg.setLabelText(f'Cleaning {sh.label} for its fixtures: {payload}')
                    elif kind in ('done', 'failed'):
                        timer.stop()
                        try: dlg.canceled.disconnect(cancel)     # closing it would count as Cancel
                        except Exception: pass
                        dlg.close()
                        if kind == 'failed': QMessageBox.critical(self, 'Something went wrong', str(payload)[-2000:]); return
                        import copy as _c
                        mine = _c.copy(self.result); mine.lines = [l for l in self.result.lines if not self._is_fixture(l)]   # (the last Fixtures' don't count as already there)
                        self._add_fixtures(fixtures.fixture_lines(payload, mine), sh); return
            def cancel():
                timer.stop(); job.cancel(); self.statusBar().showMessage('Cancelled.', 4000)
            dlg.canceled.connect(cancel)
            timer.timeout.connect(tick); job.start(); timer.start(200)
        run_in_thread(self, work, found, 'Looking for the floor plan…')

    def _is_fixture(self, l):
        keys = self.result.stats.get('fixtures') or ()
        return l[0] == 'opening' and len(l[1]) >= 2 and (round(l[1][0][0], 2), round(l[1][0][1], 2), round(l[1][-1][0], 2), round(l[1][-1][1], 2)) in keys

    def _add_fixtures(self, lines, sh):
        if not lines:
            QMessageBox.information(self, 'Fixtures', f'Found the floor plan on {sh.label}, but it has no fixtures here that this plan doesn\'t.'); return
        self._snap()
        if self.result.stats.get('fixtures'):        # Fixtures again: these replace the ones it put here before
            keep = [l for l in self.result.lines if not self._is_fixture(l)]
            self.result.lines = keep
        self.result.lines += [('opening', p, False) for p in lines]
        self.result.stats['fixtures'] = {(round(p[0][0], 2), round(p[0][1], 2), round(p[-1][0], 2), round(p[-1][1], 2)) for p in lines}
        self.draw_result(); self.fill_review()
        QMessageBox.information(self, 'Fixtures', f'Added the toilets, sinks, counters, tubs, showers and stairs from {sh.label}, '
                                'lined up by the walls.\n\n⌘Z undoes it.')

    def copy_electrical_from(self):
        """Pick a cleaned plan of the same house and level (another elevation) and copy its electrical onto this one."""
        if not self.result or self.result.stats.get('kind') == 'elevation':
            QMessageBox.information(self, 'Copy Electrical', 'Clean the blank plan first, then copy the electrical onto it.'); return
        rows = []                                  # (shown name, plan, item)
        here = self.plan
        if here:
            for i, it in enumerate(here.items):
                if i != self.editing and not is_elev(it.area_type): rows.append((area_name(it), here, it))
        for name, folder, _, builder in Plan.list_saved():
            if here and Path(folder) == Path(here.folder): continue
            if self.profile and builder and builder != self.profile.name: continue
            try: p = Plan.load(folder)
            except Exception: continue
            rows += [(f'{name} ▸ {area_name(it)}', p, it) for it in p.items if not is_elev(it.area_type)]
        if not rows:
            QMessageBox.information(self, 'Copy Electrical', 'There are no cleaned-up plans to copy from yet. Clean and add the electrical plan first.'); return
        d = QDialog(self); d.setWindowTitle('Copy Electrical From'); v = QVBoxLayout(d)
        v.addWidget(QLabel('<b>Copy the electrical from which cleaned-up plan?</b><br>Pick the same level of the same house.'))
        lst = QListWidget()
        for name, _, _ in rows: lst.addItem(name)
        lst.setCurrentRow(0); lst.setMinimumWidth(460); lst.setMinimumHeight(240); v.addWidget(lst)
        lst.itemDoubleClicked.connect(lambda _: d.accept())
        bb = QDialogButtonBox(); go = bb.addButton('Copy', QDialogButtonBox.AcceptRole); go.setProperty('kind', 'primary')
        bb.addButton(QDialogButtonBox.Cancel); bb.accepted.connect(d.accept); bb.rejected.connect(d.reject); v.addWidget(bb)
        if d.exec() != QDialog.Accepted or lst.currentRow() < 0: return
        name, p, it = rows[lst.currentRow()]
        try: src = p.result(it)
        except Exception as e: QMessageBox.warning(self, 'Copy Electrical', f'Could not read that plan:\n{e}'); return
        from planclean.copyelec import copy_electrical
        self._snap()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try: r = copy_electrical(src, self.result, area_name(it))
        finally: QApplication.restoreOverrideCursor()
        res = self.result
        self.summary.setText(f'{len(res.symbols)} symbols, {sum(1 for t in res.texts if t.kind == "room")} room names, '
                             f'{sum(1 for t in res.texts if t.kind == "note")} notes')
        self.draw_result(); self.fill_review(); self._update_undo_btn()
        msg = f'Copied {r["symbols"]} symbols, {r["wires"]} wires and {r["notes"]} notes from {name}.'
        if r['check']: msg += f'\n\n{r["check"]} symbol{"s are" if r["check"] != 1 else " is"} in Needs a Look: {"their walls are" if r["check"] != 1 else "its wall is"} different on this plan.'
        if r['fit'] < 0.6: msg += f'\n\nOnly {int(r["fit"] * 100)}% of the walls lined up. Check that it\'s the same house and level.'
        QMessageBox.information(self, 'Copy Electrical', msg + '\n\n⌘Z undoes it.')

    def _update_heights_btn(self):
        """The builder's own sheet already has ceiling heights: nothing to copy."""
        from planclean.heights import is_height
        self.heights_btn.setEnabled(bool(self.result) and self.result.stats.get('kind') != 'elevation')   # repeats are skipped
        if hasattr(self, 'rooms_btn'): self.rooms_btn.setEnabled(bool(self.result) and self.result.stats.get('kind') != 'elevation')
        if hasattr(self, 'fixtures_btn'):
            self.fixtures_btn.setEnabled(bool(self.result) and self.result.stats.get('kind') != 'elevation' and bool(self.sheet)
                                         and self.sheet.kind == 'pdf')

    def rotate_sel(self, step=1):
        """Turn the selected symbol a quarter turn (step 1 clockwise, -1 the other way)."""
        s = getattr(self, '_sel', None)
        if s is None or not hasattr(s, 'cls'): self.statusBar().showMessage('Click a symbol first, then rotate it.', 3000); return
        self._snap()
        before = (round(s.dx, 3), round(s.dy, 3), getattr(s, 'turn', 0.0))
        turn_sym(s, 90 * step); s.user_turn = int((getattr(s, 'user_turn', 0) + 90 * step) % 360)
        try:      # kept so the automatic turning can be checked against what people fix
            from planclean.profile import config_dir
            import json as _json, time as _time
            with open(config_dir() / 'rotations.log', 'a') as f:
                f.write(_json.dumps({'t': _time.strftime('%Y-%m-%d %H:%M'), 'builder': self.profile.name if self.profile else '',
                                     'file': getattr(self.sheet, 'path', ''), 'page': getattr(self.sheet, 'index', 0), 'cls': s.cls,
                                     'src': list(s.src), 'before': before, 'after': (round(s.dx, 3), round(s.dy, 3), getattr(s, 'turn', 0.0))}) + '\n')
        except Exception: pass
        self._stay_on(s)
        self.statusBar().showMessage('Rotated. Press R again to keep turning, or ⌘Z to undo.', 4000)

    def move_symbol(self, s, d):
        """A symbol dragged (d: view units) or nudged: put it there, keep it selected."""
        if not self.result: return
        x0, y0 = self.sheet.from_view(0.0, 0.0); x1, y1 = self.sheet.from_view(d.x(), d.y())
        a = self._to_drawing(x0, y0); b = self._to_drawing(x1, y1)
        self._snap(); old = (s.x, s.y); s.x += b[0] - a[0]; s.y += b[1] - a[1]
        if hasattr(s, 'cls'): wires.follow_symbol(self.result, old, (s.x, s.y))          # its wires go along
        if hasattr(s, 'cls'): self._stay_on(s)
        else: self.draw_result(); self.fill_review(); self.on_pick(s, zoom=False, ask=False)   # a note: no dialog after a move
        self.statusBar().showMessage('Moved. ⌘Z to undo. Arrow keys nudge it (Shift: further).', 4000)

    def _arrow(self, key, shift):
        s = getattr(self, '_sel', None)
        if not (hasattr(s, 'cls') or hasattr(s, 'lines')): return
        kx, ky = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}[key]
        self.nudge_symbol(s, kx, ky, 6.0 if shift else 1.0)

    def nudge_symbol(self, s, kx, ky, inches):
        """Arrow keys: move the selected symbol on screen by a few inches of the drawing."""
        f = self._view_pt; o = f(0, 0); u = f(1, 0); per = math.hypot(u[0] - o[0], u[1] - o[1]) or 1.0
        self.move_symbol(s, QPointF(kx * inches * per, ky * inches * per))

    def _stay_on(self, s):
        """Redraw after a change but keep the same item selected (its row too, if it's still on the list)."""
        self.draw_result(); self.fill_review()
        for r in range(self.review.count()):
            if self.review.item(r).data(Qt.UserRole) is s:
                self.review.blockSignals(True); self.review.setCurrentRow(r); self.review.blockSignals(False); break
        self.on_pick(s, zoom=False, ask=False)

    def ok_sel(self):
        s = getattr(self, '_sel', None)
        if s is None: return
        if getattr(s, 'kind', '') == 'flag':
            self.statusBar().showMessage('A flag stays until you delete it (click it on the plan). It goes in the CHECK list in the DWG.', 5000); return
        self._snap()
        if hasattr(s, 'cls') and s.review: self._learn_symbol(s)     # it was unsure: now it knows
        s.review = ''; self._after_review_change()

    # ---------- learning from the review (saved to the builder; undo on the Teach tab / Builder settings)
    def _learn_symbol(self, s, by_user=False):
        """Save the builder's drawing under a reviewed symbol as an example of its (corrected) type."""
        shape = getattr(s, 'shape', '') or ''
        LIGHTS = {'ceiling_light', 'wall_light'}
        if shape and shape != s.cls and not {shape, s.cls} <= LIGHTS:
            # its type came from a note (CLG FAN, 220V, DISK), not its drawing: the drawing is still a <shape>.
            # Teaching it as the new type would make every such symbol that type.
            # (Correcting a symbol it simply misread, e.g. a 'fan' that is really a ceiling light, is still learned.)
            if not by_user or (s.cls in ('fan', 'outlet_240', 'disk_light') and s.score >= 0.85): return
        if not (self.profile and self.sheet and self.sheet.kind == 'pdf' and self.region and self.result and self.result.to_page):
            return
        try:
            x, y = self.result.to_page(s.x, s.y)
            ex, _ = self._teacher_at(x, y).example_at(x, y, s.cls)
            ex.learned = True; self._stamp(ex, x, y)
            if not self._worth_learning(ex): return     # (see place_symbol)
            from planclean.detect import distinct
            if ex not in distinct(self.profile.symbols + [ex]): return      # it already knows one just like it
            self._suggest(ex)
        except Exception:                              # learning is a bonus: never block the review
            pass

    def _suggest(self, ex):
        """A correction from the review, saved as a suggestion for the builder (tried on exported plans first)."""
        try:
            from planclean import learning
            learning.suggest(self.settings.team_dir(), self.profile.name, ex, source=list(getattr(ex, 'where', []) or []))
        except Exception: pass

    def _worth_learning(self, ex):
        """A picture worth keeping as an example: something drawn there (not a click on bare paper), and not one that
        would turn up all over this sheet. Tried on the boxed area first: if it finds many more of its type than the
        cleanup did (a label, a dimension tick or a line learned as an outlet), it isn't."""
        try:
            if float(ex.image().std()) < 1.0: return False
            t = self.teacher
            if t is None or self.result is None: return True
            from planclean.detect import classify
            found = sum(1 for h in classify(t.img, t.R, [ex], t.anchors) if h['cls'] == ex.cls)
            have = sum(1 for s in self.result.symbols if s.cls == ex.cls)
            # many more than were found: a label, a tick or a line learned as the symbol (Micha's rows of outlets).
            # Not even suggested (the check would turn it down, after a long check).
            if found > max(have * 1.5, have + 5): return False
            return True
        except Exception: return False

    def _learn_drop(self, t):
        """A deleted builder note: leave the same wording off this builder's future plans."""
        if not self.profile: return
        import re as _re
        # one-line notes only: a line of a longer note ('TO LIGHT' / 'ABOVE') is wording other notes share
        if len(t.lines) != 1 or len(_re.sub(r'[^A-Z0-9]', '', t.lines[0].upper())) < 2: return
        new = [p for p in [r'^' + _re.escape(t.lines[0].strip()) + r'$'] if p not in self.profile.drop_labels]
        if not new: return
        self.profile.drop_labels += new; self._save_quietly()
        self.statusBar().showMessage(f'Learned: "{" / ".join(t.lines)}" will be left off {self.profile.name} plans. '
                                     'Undo in Builder settings.', 8000)

    def _save_quietly(self):
        if not self.admin(): self._update_todo(); return        # an employee's fixes change their plan, not the builder
        try: self.profile.save(self.settings.profile_path(self.profile.name)); self._profile_mtime = self._profile_file_time()
        except Exception: pass
        self._update_todo()

    def _update_todo(self):
        """The guide on the Teach page: the next symbol type to click, until every type is taught or set aside."""
        lbl = getattr(self, 'todo_lbl', None)
        if lbl is None: return
        self._guide_cls = None
        if not self.profile or not self.sheet or self.sheet.kind != 'pdf' or not self.admin(): self.guide.hide(); return
        from planclean.symbols import label
        from .start import taught_counts
        skipped = getattr(self, '_guide_skipped', set())
        nope = set(getattr(self.profile, 'not_used', []) or [])
        left = [k for k, (n, _) in taught_counts(self.profile).items() if not n and k not in nope]
        ask = [k for k in left if k not in skipped]
        if ask:
            self._guide_cls = ask[0]
            lbl.setText(f'<span style="font-size:15px">Click a <b>{label(ask[0])}</b> on the plan.</span>'
                        f'<br>{len(left)} symbol type{"s" if len(left) != 1 else ""} left to teach.')
        elif left:
            lbl.setText(f'<b>Skipped for now:</b> {", ".join(label(k) for k in left)}. Click one on the plan to teach it any time.')
        else: lbl.setText('<b>✓ Every symbol type is taught.</b> Click any symbol to add another example.')
        self.guide_no.setVisible(bool(ask)); self.guide_skip.setVisible(bool(ask))
        self.guide.show()

    def guide_not_used(self):
        if not getattr(self, '_guide_cls', None): return
        nu = list(getattr(self.profile, 'not_used', []) or [])
        if self._guide_cls not in nu: nu.append(self._guide_cls)
        self.profile.not_used = nu; self._save_quietly(); self._update_todo()

    def guide_skip_one(self):
        if not getattr(self, '_guide_cls', None): return
        self._guide_skipped = getattr(self, '_guide_skipped', set()) | {self._guide_cls}; self._update_todo()

    def _after_review_change(self):
        """Redraw, then move straight on to the next item on the list."""
        row = max(self.review.currentRow(), 0)
        self.draw_result(); self.fill_review()
        if self.review.count():
            self.review.blockSignals(True); self.review.setCurrentRow(min(row, self.review.count() - 1)); self.review.blockSignals(False)
            self.on_pick(self.review.currentItem().data(Qt.UserRole), zoom=True, ask=False)

    # ---------- drag a plan onto the window
    def dragEnterEvent(self, e):
        if _plan_url(e.mimeData()): e.acceptProposedAction(); self._overlay.show_over()

    def dragLeaveEvent(self, e):
        self._overlay.hide()

    def dropEvent(self, e):
        self._overlay.hide()
        fs = _plan_urls(e.mimeData())
        if not fs: return
        if self.plan: self._add_files(fs)          # dropped onto an open plan: more of the builder's files
        else: self.new_cleanup(fs)

    # ---------- saving
    def library_blocks(self):
        lib = self.library()
        return sorted(b.name for b in lib.blocks if not b.name.startswith('*')) if lib else []

    def library(self):
        if self._lib is not None: return self._lib
        p = self.settings.block_library
        if not p or not Path(p).exists(): return None
        try:
            dxf = oda.to_dxf(p, oda.find_converter(self.settings.oda_path))
            self._lib = dxfout.load_library(dxf)
        except Exception as e:
            QMessageBox.warning(self, 'Block library', f'Could not read your block library:\n{e}'); return None
        return self._lib

    def open_settings(self, parent=None):
        d = SettingsDialog(self.settings, self)
        if d.exec():
            old = self.settings.block_library; d.apply(); self.apply_role()
            if self.settings.block_library != old: self._lib = None; self._shapes = None
            if self.plan: self.fill_items()

    def ask_missing_elevations(self):
        """A plan with several elevations: plans and options with none set are asked for before saving, so each
        goes in the right box (an option can be for every elevation). False: cancelled."""
        if len(self.plan.elevations) < 2: return True
        todo = [it for it in self.plan.items if not is_elev(it.area_type) and not it.elevation]
        if not todo: return True
        d = QDialog(self); d.setWindowTitle('Set Elevations'); v = QVBoxLayout(d); d.setMinimumWidth(520)
        lbl = QLabel(f'<b>{len(todo)} area{"s have" if len(todo) != 1 else " has"} no elevation set.</b><br>Pick which elevation each '
                     'goes with on the DWG. An option for every elevation can stay at All Elevations.')
        lbl.setWordWrap(True); v.addWidget(lbl)
        from PySide6.QtWidgets import QFormLayout
        form = QFormLayout(); combos = []
        for it in todo:
            cb = QComboBox(); cb.addItem('All Elevations', ALL_ELEVATIONS) if it.area_type == 'Option' else cb.addItem('Not Set', '')
            for n in self.plan.elevations: cb.addItem(n, n)
            fe = self.plan.file_elevations.get(it.file, '')
            if fe: cb.setCurrentIndex(max(0, cb.findData(fe)))
            cb.setMinimumWidth(200); form.addRow(area_name(it), cb); combos.append((it, cb))
        v.addLayout(form)
        bb = QDialogButtonBox(); go = bb.addButton('Save', QDialogButtonBox.AcceptRole); go.setProperty('kind', 'primary')
        bb.addButton(QDialogButtonBox.Cancel); bb.accepted.connect(d.accept); bb.rejected.connect(d.reject); v.addWidget(bb)
        if d.exec() != QDialog.Accepted: return False
        for it, cb in combos: it.elevation = cb.currentData() or ''
        self.plan.save(); self.fill_items()
        return True

    def ask_missing_rooms(self):
        """Before exporting: a plan area with no room names or no ceiling heights on it (Room Names and Ceiling
        Heights not used yet, or nothing found). True: go ahead."""
        from planclean.heights import is_height
        miss = []
        for k, it in enumerate(self.plan.items):
            if it.area_type not in ('Electrical plan', 'Option'): continue
            try: res = self.plan.result(it)
            except Exception: continue
            ts = [t for t in res.texts if t.kind not in ('flag', 'title')]
            no_rooms = not any(t.kind == 'room' and t.lines for t in ts)
            no_heights = not any(is_height(str(l).upper()) for t in ts for l in t.lines)
            if no_rooms or no_heights:
                what = ' and '.join(w for w, m in (('room names', no_rooms), ('ceiling heights', no_heights)) if m)
                miss.append(f'• {area_name(it)}: no {what}')
        if not miss: return True
        box = QMessageBox(QMessageBox.Warning, 'Export DWGs', 'Some plans or options are missing room names or ceiling heights:\n\n' + '\n'.join(miss) +
                          '\n\nOpen the area to add them, or export anyway if that plan doesn\'t have any.', QMessageBox.NoButton, self)
        back = box.addButton('Go Back', QMessageBox.RejectRole); go = box.addButton('Export Anyway', QMessageBox.AcceptRole)
        box.setDefaultButton(back); box.exec()
        return box.clickedButton() is go

    # ---------- Auto mode
    def open_auto(self):
        """Auto mode: every drawing in the plan's PDFs found by itself, looked over, then cleaned in the background."""
        if self._auto_dialog is not None:
            self._auto_dialog.raise_(); self._auto_dialog.activateWindow(); return
        if not self.plan:
            self.new_cleanup()
            if not self.plan: return
        if not self.profile:
            QMessageBox.information(self, 'Auto mode', 'Choose the builder first (New plan).'); return
        files = []
        for f in self.plan.files:
            try:
                with open(f, 'rb') as fh:
                    if fh.read(5) == b'%PDF-': files.append(f)
            except OSError: pass
        if not files:
            QMessageBox.information(self, 'Auto mode', 'Auto mode works on PDFs: this plan has none. Add one with File ▸ Add files to this plan.'); return
        from .auto import AutoReview
        from PySide6.QtWidgets import QStackedWidget
        # Auto mode fills the main window (in place of the sheet and its side panels), like manual mode does
        if not isinstance(self.centralWidget(), QStackedWidget):
            v = self.takeCentralWidget(); st = QStackedWidget(); st.addWidget(v); self.setCentralWidget(st)
        st = self.centralWidget()
        a = AutoReview(self, files); a.setWindowFlags(Qt.Widget); a.setAttribute(Qt.WA_DeleteOnClose)
        self._auto_dialog = a; st.addWidget(a); st.setCurrentWidget(a)
        self._auto_docks = [(d, d.isVisible()) for d in (getattr(self, 'sheet_dock', None), getattr(self, 'right_dock', None)) if d is not None]
        for d, _ in self._auto_docks: d.hide()
        a.show(); a.setFocus()

    def _auto_closed(self):
        """Back to manual mode: the sheet and its panels as they were."""
        self._auto_dialog = None
        st = self.centralWidget()
        if hasattr(st, 'setCurrentWidget'): st.setCurrentWidget(self.view)
        for d, was in getattr(self, '_auto_docks', []):
            if was: d.show()
        self._auto_docks = []

    def _leave_auto(self):
        if self._auto_dialog is not None: self._auto_dialog.close()

    def closeEvent(self, e):
        # quitting while in Auto mode: the plan opens in Auto mode next time
        self._closing = True
        try: self._leave_auto()
        finally: self._closing = False
        super().closeEvent(e)

    def auto_clean(self, tasks, found):
        """Clean the drawings Auto mode found (and you ticked), one after another, adding each to the plan."""
        self._fresh_profile()
        if not self.profile.symbols and any(d['choice'] in ('Electrical plan', 'Option', 'Let it decide') for _, _, d in tasks):
            QMessageBox.information(self, 'Auto mode', 'This builder has no symbols taught yet, so electrical plans will come out '
                                    'without their switches, outlets and lights. (Teach symbols… on the Builder setup tab.)')
        self.auto_cleaner.add(tasks, found)

    def _auto_rotate(self, found):
        """Sheets Auto mode read turned (their words run up the sheet): turned the right way up in the plan, as the
        Rotate button does, so the cleaned drawings come out upright. Returns {old file: new file}."""
        moved = {}
        for f in list(found.files):
            by_turn = {}
            for i, p in found.file(f)['pages'].items():
                t = int(p.get('turn') or 0)
                # every turned sheet, not only the ones being cleaned: room names, heights and fixtures are read off
                # the other sheets, and a sheet turned differently doesn't line up with the plan
                if t: by_turn.setdefault(t, []).append(int(i))
            cur = moved.get(f, f)
            for t, idx in by_turn.items():
                rows = [r for r, sh in enumerate(self.sheets) if getattr(sh, 'path', None) == cur and getattr(sh, 'index', -1) in idx]
                if not rows: continue
                keep_result, self.result = self.result, None          # (nothing on screen to ask about)
                try: self.rotate_pages(rows, t)
                finally: self.result = keep_result
                new = self.sheets[rows[0]].path
                if new != cur: moved[f] = new; cur = new
                for i in idx: found.file(f)['pages'][str(i)]['turn'] = 0
        for old, new in moved.items():
            if old != new: found.files[new] = found.files.pop(old)
        if moved: found.save()
        return moved

    def _auto_clean_args(self, f, i, d):
        """The builder (at the drawing's scale) and the mode a found drawing is cleaned with, as Clean up this area would."""
        import copy as _copy
        from .auto import CHOICES
        from planclean.jobs import looks_blank
        self._fresh_profile()
        prof = _copy.copy(self.profile)
        m = getattr(self, '_measured', {}).get(f)
        pf = m[1] if m else float(getattr(prof, 'print_factor', 1.0) or 1.0)
        k = (d.get('scale') or 0) * pf
        if not k and pf != 1.0: k = prof.inches_per_pt * 72 * pf
        if k: prof.inches_per_pt = k / 72
        prof.print_factor = pf
        mode = CHOICES.get(d['choice'], ('auto', ''))[0]
        if mode == 'option':
            page = pymupdf.open(f)[i]
            mode = 'blank?' if looks_blank(page, tuple(d['box'])) else 'plan'
        return prof, mode

    def _auto_add(self, f, i, d, res):
        """A drawing Auto mode cleaned, into the plan: what it is, its elevation and its level as Add to Plan would."""
        from types import SimpleNamespace
        si = self._sheet_index(f, i); sh = self.sheets[si] if si >= 0 else None
        many = len(self.plan.files) > 1
        lab = getattr(sh, 'label', None) or (f'{Path(f).stem} · Page {i + 1}' if many else f'Page {i + 1}')
        c = d['choice']; elev = res.stats.get('kind') == 'elevation'
        if c == 'Option' or (c in ('Floor plan', 'Electrical plan', 'Let it decide') and not elev and is_option(res)): at = 'Option'
        elif c in ('Exterior elevation', 'Interior elevation', 'Building section'):
            at = 'Building section' if (c == 'Building section' or (c == 'Exterior elevation' and res.stats.get('section'))) else c
        elif elev: at = 'Building section' if res.stats.get('section') else 'Exterior elevation'
        else: at = 'Electrical plan'
        ev = ''
        try: ev = self.guess_elevation(res) or (self.page_elevation(sh) if sh is not None else '')
        except Exception: pass
        if d.get('choice') == 'Blank plan' or not ev:          # drawn for one elevation: its title says which
            from .auto import elevation_of
            letter = elevation_of(d.get('title'))
            if letter:
                names = list(getattr(self.plan, 'elevations', None) or [])
                from planclean.plan import elevation_name
                ev = elevation_name(letter, names)
        if not ev and self.plan.elevations:
            from planclean.plan import guess_page_elevation
            try: ev = guess_page_elevation(d.get('title') or '', self.plan.elevations)
            except Exception: ev = ''
        if not ev:          # townhomes: each unit is its own group ('UNIT A - LEVEL 2 RCP' goes with Unit A)
            u = re.search(r'\bUNITS?\s+([A-Z0-9])\b', (d.get('title') or '').upper())
            if u:
                ev = next((n for n in self.plan.elevations if n.upper() == f'UNIT {u.group(1)}'), f'Unit {u.group(1)}')
        if ev and ev not in self.plan.elevations: self.plan.elevations.append(ev); self.plan.save()
        level = ''
        if not is_elev(at):
            t = ' '.join(' '.join(x.lines) for x in res.texts if x.kind == 'title') + ' ' + (d.get('title') or '')
            n = re.search(r'\bLEVEL\s*([1-9])\b', (d.get('title') or '').upper())        # townhomes: LEVEL 1, LEVEL 2...
            level = level_name(d.get('title') or '') or level_name(t) or LEVELS[level_rank(SimpleNamespace(texts=[SimpleNamespace(kind='title', lines=[t])]))]
        it = self.plan.add(res, f, i, 'pdf', tuple(d['box']), lab, at, ev or '', level)
        m = re.search(r'\bOPT(\.|ION|IONAL)?\b.*', (d.get('title') or '').upper())
        if at == 'Option' and m:                # its name from the title found on the sheet: OPTIONAL FLEX/BATH
            it.title = re.sub(r'\s+', ' ', m.group(0)).strip(' -:').title(); self.plan.save()
        self.fill_items()
        return it

    def save_plan_dwg(self):
        """Write every area in the plan into one drawing."""
        if self.result is not None:
            # the area on screen hasn't gone into the plan yet
            what = 'Update area %d in the plan with your changes' % (self.editing + 1) if self.editing is not None else 'Add the area you just cleaned to the plan'
            r = QMessageBox.question(self, 'Save drawing', what + ' before saving?', QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if r == QMessageBox.Cancel: return
            if r == QMessageBox.Yes: self.add_to_plan()
        if not (self.plan and self.plan.items):
            QMessageBox.information(self, 'Save drawing', 'Nothing in the plan yet. Clean an area and click Add to plan first.'); return
        if not self.ask_missing_elevations(): return
        if not self.ask_missing_rooms(): return
        n_plan = sum(1 for it in self.plan.items if it.area_type == 'Electrical plan')
        n_opt = sum(1 for it in self.plan.items if it.area_type == 'Option')
        n_el = sum(1 for it in self.plan.items if is_elev(it.area_type))
        tpl = self.settings.master_template
        parts = []
        if n_plan or n_opt:
            parts.append(f'{self.plan.name}.dwg: {n_plan} plan{"s" if n_plan != 1 else ""} and {n_opt} option{"s" if n_opt != 1 else ""}, '
                         + (f'on {Path(tpl).name}' if tpl else 'on a blank drawing (no master template in Settings)'))
        if n_el: parts.append(f'{self.plan.name} Elevations.dwg: {n_el} elevation{"s" if n_el != 1 else ""}')
        box = QMessageBox(QMessageBox.Question, 'Save drawing', 'This makes:\n\n' + '\n'.join('• ' + p for p in parts) +
                          '\n\nYou can keep adding to the plan afterwards and save again.', QMessageBox.Cancel, self)
        go = box.addButton('Save', QMessageBox.AcceptRole); box.setDefaultButton(go); box.exec()
        if box.clickedButton() is not go: return
        try: allres = [self.plan.result(it) for it in self.plan.items]
        except Exception as e: QMessageBox.critical(self, 'Save failed', f'Could not read a saved area:\n{e}'); return
        # plans and options go on the master template; elevations go in their own drawing
        items = [it for it in self.plan.items if not is_elev(it.area_type)]
        results = [r for r, it in zip(allres, self.plan.items) if not is_elev(it.area_type)]
        elevs = [upright(r, it) for r, it in zip(allres, self.plan.items) if is_elev(it.area_type)]
        base = None
        tpl = self.settings.master_template
        if tpl:
            if not Path(tpl).exists():
                if QMessageBox.question(self, 'Template not found', f'The master template isn\'t where Settings says:\n{tpl}\n\n'
                                        'Save on a blank drawing instead? (No: fix it in Settings first.)') != QMessageBox.Yes: return
            else:
                try: base = dxfout.open_template(tpl, oda.find_converter(self.settings.oda_path))
                except Exception as e: QMessageBox.critical(self, 'Template', f'Could not read the master template:\n{e}'); return
        fname = f'LET {self.plan.name}.dwg'
        default = str(Path(self.plan.files[0]).parent / fname) if self.plan.files else fname   # next to the builder's PDF
        if self.plan.dwg_path and Path(self.plan.dwg_path).stem == self.plan.name:      # saved before the LET name: same folder, new name
            self.plan.dwg_path = str(Path(self.plan.dwg_path).with_name(f'LET {self.plan.name}{Path(self.plan.dwg_path).suffix}'))
        res, clear = None, True
        if base is not None:
            board = find_board(base)
            if board:
                # an area left as a plan whose title says OPT. is an option all the same
                opt = [it.area_type == 'Option' or (not it.elevation and is_option(r)) for r, it in zip(results, items)]
                plans = [(r, it.elevation, it.level) for r, it, o in zip(results, items, opt) if not o]
                opts = [(r, it.elevation) for r, it, o in zip(results, items, opt) if o]
                if len(self.plan.elevations) > 1:
                    # options of several elevations share the Options box: grouped by elevation, each title saying which
                    order = [e.upper() for e in self.plan.elevations]
                    opts.sort(key=lambda p: order.index(p[1].upper()) if p[1] and p[1].upper() in order else len(order))
                    opts = [with_elevation(r, e) if e and e != ALL_ELEVATIONS else r for r, e in opts]
                else: opts = [r for r, _ in opts]
                res, spill = on_board(board, plans, opts, self.settings.text_height_title, self.plan.project, self.plan.name, self.plan.elevations)
                if spill:      # more plans than boxes: they go above the board
                    extra = dxfout._moved_clear_of(combine(spill, self.settings.text_height_title), base)
                    res.lines += extra.lines; res.arcs += extra.arcs; res.symbols += extra.symbols; res.texts += extra.texts
                clear = False
        saved, notes = [], []
        main_path = None
        if results:
            if res is None: res = combine(results, self.settings.text_height_title)
            out = self._write(res, self.plan.dwg_path or default, layout=False, base=base, clear=clear, quiet=True)
            if not out: return
            main_path, missing = out; saved.append(Path(main_path).name)
            self.plan.dwg_path = main_path; self.plan.save()
            if missing: notes.append('These blocks were not in your library, so placeholders were used: ' + ', '.join(missing))
        if elevs:
            # a blank drawing with the template's layers, text and dimension styles
            ebase = None
            if base is not None:     # read fresh: the plans drawing changed the one in memory
                ebase = dxfout.blank_like(dxfout.open_template(tpl, oda.find_converter(self.settings.oda_path)))
            stem = Path(main_path).with_suffix('') if main_path else Path(default).with_suffix('')
            epath = f'{stem} Elevations{Path(main_path or default).suffix}'
            out = self._write(combine(elevs, self.settings.text_height_title), epath, layout=False, base=ebase, clear=False,
                              quiet=True, path=epath if main_path else None)
            if not out: return
            saved.append(Path(out[0]).name)
        if saved:
            self._record_finished()
            exe = oda.find_converter(self.settings.oda_path)
            msg = 'Saved ' + ' and '.join(saved) + '.'
            if notes: msg += '\n\n' + '\n'.join(notes)
            if not exe: msg += '\n\nInstall the free ODA File Converter to save DWG directly.'
            QMessageBox.information(self, 'Saved', msg)

    def save_result(self):
        if not self.result: return
        self._write(self.result, f'LET {self.plan.name}.dwg' if getattr(self, 'plan', None) else 'cleaned plan.dwg')

    def _write(self, res, default_name, layout=True, base=None, clear=True, quiet=False, path=None):
        """Write one drawing. path: save there without asking. Returns (path, missing blocks), or None."""
        lib = self.library()
        if lib is None:
            if QMessageBox.question(self, 'Block library', 'Your block library is not set, so symbols will be placeholders. '
                                    'Set it now in Settings?') == QMessageBox.Yes:
                self.open_settings(); lib = self.library()
        exe = oda.find_converter(self.settings.oda_path)
        flt = 'AutoCAD drawing (*.dwg);;DXF (*.dxf)' if exe else 'DXF (*.dxf)'
        if not exe: default_name = str(Path(default_name).with_suffix('.dxf'))
        if path: f, chosen = (str(Path(path).with_suffix('.dxf')) if not exe else path), ('dwg' if exe else 'dxf')
        else: f, chosen = QFileDialog.getSaveFileName(self, 'Save drawing', default_name, flt)
        if not f: return None
        want_dwg = f.lower().endswith('.dwg') or (exe and 'dwg' in chosen and not f.lower().endswith('.dxf'))
        tmp = Path(tempfile.mkdtemp()) / 'cleaned.dxf'
        missing = dxfout.write_dxf(res, str(tmp), lib, self.settings.block_for,
                                   self.settings.text_height_room, self.settings.text_height_note,
                                   self.settings.text_layer, self.settings.symbol_layer, self.settings.text_style,
                                   self.settings.text_height_title, layout=layout, base=base, clear=clear)
        try:
            if want_dwg:
                if not f.lower().endswith('.dwg'): f += '.dwg'
                oda.convert(tmp, f, exe)
            else:
                import shutil; shutil.copy(tmp, f)
        except Exception as e:
            QMessageBox.critical(self, 'Save failed', str(e)); return None
        if quiet: return f, missing
        msg = f'Saved {Path(f).name}.'
        if missing: msg += '\n\nThese blocks were not in your library, so placeholders were used: ' + ', '.join(missing)
        if not exe: msg += '\n\nInstall the free ODA File Converter to save DWG directly.'
        QMessageBox.information(self, 'Saved', msg)

def main():
    # a hard crash (inside Qt) leaves no Python error; this writes where it happened to crash.log in the settings folder
    try:
        import faulthandler
        from planclean.profile import config_dir
        _crash = open(config_dir() / 'crash.log', 'a'); faulthandler.enable(_crash, all_threads=True)
        main._crash = _crash
    except Exception: pass
    app = QApplication(sys.argv); app.setApplicationName('Plan Cleanup')
    from . import style; style.apply(app)
    w = MainWindow(); w.showMaximized()          # fill the screen (not macOS full-screen mode)
    class _QuitWatch(QObject):
        """Quit from the Dock (or the Mac logging out) with a window like New plan open: close it, then quit."""
        def eventFilter(self, obj, ev):
            if obj is app and ev.type() == QEvent.Quit and any(isinstance(d, QDialog) and d.isVisible() for d in app.topLevelWidgets()):
                w.quit_app(); return True       # (the quit it ends with comes back here too, with nothing open: let it through)
            return False
    _qw = _QuitWatch(app); app.installEventFilter(_qw)
    if len(sys.argv) > 1: w.load(sys.argv[1:])
    else:
        from planclean.profile import config_dir
        seen = config_dir() / 'tutorial_seen'
        if not seen.exists():                       # first launch: the tour, then the New cleanup window
            try: seen.write_text('1')
            except Exception: pass
            QTimer.singleShot(400, lambda: w.start_tour(then=w.new_cleanup))
        else: QTimer.singleShot(200, w.new_cleanup)    # start with the New cleanup window
    QTimer.singleShot(100, w.show_update_note)     # 'updated to …: what's new', once
    QTimer.singleShot(150, w.first_run_checks)
    w.watch_updates()
    sys.exit(app.exec())

def _cpu_name():
    """The computer's processor, for a report (a slow clean is often just a slow computer)."""
    import platform, subprocess
    try:
        if sys.platform == 'darwin':
            return subprocess.run(['sysctl', '-n', 'machdep.cpu.brand_string'], capture_output=True, text=True, timeout=5).stdout.strip()
        if sys.platform.startswith('win'):
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'HARDWARE\DESCRIPTION\System\CentralProcessor\0')
            return winreg.QueryValueEx(k, 'ProcessorNameString')[0].strip()
    except Exception: pass
    return platform.processor()


def _memory_gb():
    try:
        if sys.platform.startswith('win'):
            import ctypes
            class MS(ctypes.Structure):
                _fields_ = [('l', ctypes.c_ulong), ('load', ctypes.c_ulong), ('total', ctypes.c_ulonglong), ('avail', ctypes.c_ulonglong),
                            ('tp', ctypes.c_ulonglong), ('ap', ctypes.c_ulonglong), ('tv', ctypes.c_ulonglong), ('av', ctypes.c_ulonglong), ('ae', ctypes.c_ulonglong)]
            m = MS(); m.l = ctypes.sizeof(MS); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return round(m.total / 2 ** 30, 1)
        return round(os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2 ** 30, 1)
    except Exception: return None


if __name__ == '__main__':
    main()

