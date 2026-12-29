"""Zoomable sheet view with three modes: pan, draw a box, click a symbol."""
from __future__ import annotations
from PySide6.QtCore import Qt, QRectF, Signal, QPointF
from PySide6.QtGui import QPen, QColor, QBrush, QPainterPath, QPainter, QFont, QPixmap
from PySide6.QtWidgets import QGraphicsView, QGraphicsScene, QGraphicsRectItem, QGraphicsPixmapItem

CLASS_COLORS = {
    'outlet': '#d62728', 'switched_outlet': '#e377c2', 'outlet_240': '#8c1c13', 'switch': '#1f77b4', 'dimmer': '#1f77b4', 'ceiling_light': '#9467bd', 'wall_light': '#ff7f0e',
    'recessed_can': '#2ca02c', 'disk_light': '#8c564b', 'fan': '#17becf', 'exhaust_fan': '#7f7f7f', 'smoke': '#bcbd22',
    'co_smoke': '#bcbd22', 'ceiling_outlet': '#e377c2', 'floor_outlet': '#e377c2', 'flood_light': '#ff7f0e',
}

class SheetView(QGraphicsView):
    rotateRequested = Signal()               # the rotate button by the zoom buttons
    regionDrawn = Signal(QRectF)
    clicked = Signal(QPointF)
    exampleMoved = Signal(str, QPointF)      # a taught symbol's marker dragged to a new centre
    examplePicked = Signal(str)              # a taught symbol's marker clicked
    exampleResized = Signal(str, int)        # +1 bigger, -1 smaller
    arrowKey = Signal(int, bool)
    noteSelected = Signal(object)            # a plain click on a note: select it (drag to move)
    noteEdit = Signal(object)                # a double-click on a note: edit it
    gripMoved = Signal(object, QPointF, bool)   # a selected wire's round handle dragged: where to; bool: let go there
    symbolMoved = Signal(object, QPointF)    # a symbol dragged in the review: how far, in view units
    exampleSized = Signal(str, float, float) # a taught symbol's box edge dragged: new half width and height, in view units
    itemPicked = Signal(object)
    emptyClicked = Signal(QPointF, bool)
    doneClicked = Signal(object)             # a plain click on a green box of an area already in the plan: its payload     # a plain click (no drag) on the cleaned plan away from any symbol or note; bool: Shift held
    modeChanged = Signal(str)

    def __init__(self):
        super().__init__()
        self.scene_ = QGraphicsScene(self); self.setScene(self.scene_)
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.mode = 'pan'; self._start = None; self._band = None
        self.page_item = None; self.region_item = None; self.overlay = []
        self.setBackgroundBrush(QColor('#e9e9e9'))
        self._zb = None; self._zoom_buttons()
        self.ex_markers = {}; self._drag = None; self.viewport().setMouseTracking(True)
        self.detail_renderer = None; self._detail = None      # (scene rect, device px per scene unit) -> QImage: the page drawn sharp where you've zoomed in
        from PySide6.QtCore import QTimer
        self._detail_timer = QTimer(self); self._detail_timer.setSingleShot(True); self._detail_timer.setInterval(180)
        self._detail_timer.timeout.connect(self._update_detail)

    def _detail_later(self):
        if getattr(self, 'detail_renderer', None) is not None: self._detail_timer.start()

    # every zoom and move goes through these: the sharp redraw follows shortly after
    def scale(self, sx, sy):
        super().scale(sx, sy); self._detail_later()

    def fitInView(self, *a):
        super().fitInView(*a); self._detail_later()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy); self._detail_later()

    def _update_detail(self):
        """Zoomed in past the page picture's own detail: draw the part on screen again at screen sharpness
        (like a PDF reader does), shortly after zooming or moving stops."""
        page = self.page_item
        if page is None or page.scene() is not self.scene_: self._detail = None; return
        s = self.transform().m11() * self.viewport().devicePixelRatioF()       # device pixels per scene unit
        base = page.pixmap().devicePixelRatio()                                  # the page picture's own
        old = self._detail if (self._detail is not None and self._detail.parentItem() is page) else None
        if s <= base * 1.15 or self.detail_renderer is None:
            if old is not None: old.setVisible(False)
            return
        vis = self.mapToScene(self.viewport().rect()).boundingRect().intersected(page.sceneBoundingRect())
        if vis.isEmpty(): return
        try: img = self.detail_renderer(vis, s)
        except Exception: img = None
        if img is None: return
        pm = QPixmap.fromImage(img); pm.setDevicePixelRatio(img.width() / max(vis.width(), 1e-6))
        if old is None:
            old = QGraphicsPixmapItem(page); old.setShapeMode(QGraphicsPixmapItem.BoundingRectShape)
            old.setTransformationMode(Qt.SmoothTransformation); self._detail = old
        old.setPixmap(pm); old.setPos(vis.topLeft()); old.setVisible(True)

    def set_sheet(self, pixmap):
        # Take every item out one by one rather than scene.clear(): clear() deletes the C++ items under
        # Python's feet, and dropping a stale reference later (the blue box) crashed the app.
        for it in self.scene_.items():
            if it.parentItem() is None: self.scene_.removeItem(it)
        self.overlay = []; self.region_item = None; self._band = None; self.page_item = None; self.done_items = []
        self.ex_markers = {}; self._drag = None; self._mask = None; self.focused = False
        self._detail = None                       # went with the old page
        self.page_item = self.scene_.addPixmap(pixmap)
        self.page_item.setShapeMode(QGraphicsPixmapItem.BoundingRectShape)   # Qt's own shape ignores a finer image's pixel ratio (Fit came out tiny)
        self.scene_.setSceneRect(QRectF(QPointF(0, 0), pixmap.deviceIndependentSize()))    # a finer image (small page) keeps the same size
        self.fitInView(self.page_item.sceneBoundingRect(), Qt.KeepAspectRatio)

    def set_mode(self, mode, cursor=None):
        """cursor: for 'place' (one click to drop a symbol, note or flag), shown everywhere straight away,
        not just over the plan, so it's clear what the next click does. Back to normal on the click or Esc."""
        from PySide6.QtWidgets import QApplication
        self.mode = mode
        # on the cleaned plan, dragging empty space moves the page; clicking a symbol selects it
        self.setDragMode(QGraphicsView.ScrollHandDrag if mode in ('pan', 'review') else QGraphicsView.NoDrag)
        cur = cursor if (mode == 'place' and cursor is not None) else (Qt.CrossCursor if mode in ('box', 'teach', 'place') else Qt.OpenHandCursor)
        self.viewport().setCursor(cur)
        if mode == 'place':
            if getattr(self, '_override', False): QApplication.changeOverrideCursor(cur)
            else: QApplication.setOverrideCursor(cur); self._override = True
        elif getattr(self, '_override', False):
            QApplication.restoreOverrideCursor(); self._override = False
        self.modeChanged.emit(mode)

    def _zoom_buttons(self):
        """Rotate, zoom out, zoom in and Fit in one bar in the plan's corner, with a thin line between each."""
        from PySide6.QtWidgets import QWidget, QHBoxLayout, QToolButton, QFrame
        from PySide6.QtCore import QSize
        w = QWidget(self); w.setObjectName('zoombar')
        w.setStyleSheet('#zoombar{background:white;border:1px solid #c9d3db;border-radius:8px}'
                        'QToolButton{border:none;min-width:34px;min-height:32px;padding:0 6px;font-size:18px;font-weight:600;color:#1f2a33}'
                        'QToolButton#fit{font-size:13px;padding:0 10px}'
                        'QToolButton#rot{font-size:22px;font-weight:400}'
                        'QToolButton:hover{background:#edf3f7;border-radius:6px}'
                        'QFrame#sep{color:#dfe3e7}')
        h = QHBoxLayout(w); h.setContentsMargins(3, 2, 3, 2); h.setSpacing(2)
        items = (('↻', 'Turn this page a quarter turn (right-click a page in Sheets to rotate them all)', self.rotateRequested.emit),
                 ('−', 'Zoom out', lambda: self.zoom(0.8)), ('+', 'Zoom in', lambda: self.zoom(1.25)),
                 ('Fit', 'Show the whole sheet', self.fit))
        for k, (text, tip, fn) in enumerate(items):
            if k:
                sep = QFrame(); sep.setObjectName('sep'); sep.setFrameShape(QFrame.VLine); sep.setFixedHeight(20); h.addWidget(sep)
            b = QToolButton(); b.setToolTip(tip); b.clicked.connect(fn); b.setCursor(Qt.PointingHandCursor)
            b.setText(text)
            if text == '↻': b.setObjectName('rot')
            if text == 'Fit': b.setObjectName('fit')
            h.addWidget(b)
        w.adjustSize(); self._zb = w

    def resizeEvent(self, e):
        super().resizeEvent(e); self._detail_later()
        if getattr(self, '_tr', None) is not None:
            self._tr.adjustSize(); self._tr.move(self.viewport().width() - self._tr.width() - 14, 14)
        if getattr(self, '_zb', None) is not None:
            self._zb.move(self.viewport().width() - self._zb.width() - 14, self.viewport().height() - self._zb.height() - 14)

    def set_corner_widget(self, w):
        """A widget pinned to the top-right corner of the drawing (the Original on/off button)."""
        w.setParent(self); self._tr = w; w.show()
        w.adjustSize(); w.move(self.viewport().width() - w.width() - 14, 14)

    def zoom(self, f, at=None):
        if at is not None:
            self.setTransformationAnchor(QGraphicsView.NoAnchor)
            old = self.mapToScene(at.toPoint()) if hasattr(at, 'toPoint') else self.mapToScene(at)
            self.scale(f, f); self.centerOn(old)
            self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        else:
            self.setTransformationAnchor(QGraphicsView.AnchorViewCenter); self.scale(f, f)
            self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)

    def focus_region(self, on):
        """Once the box is drawn (cleaning, review): just the boxed area. No tint over it, the other areas'
        green boxes hidden, the rest of the sheet blanked out. Off again when it's time to box the next area."""
        from PySide6.QtGui import QPainterPath
        if self._mask is not None and self._mask.scene() is self.scene_: self.scene_.removeItem(self._mask)
        self._mask = None
        on = bool(on and self.region_item is not None and self.region_item.scene() is self.scene_)
        self.focused = on
        for it in getattr(self, 'done_items', []): it.setVisible(not on)
        if self.region_item is not None and self.region_item.scene() is self.scene_:
            self.region_item.setVisible(not on)
        if on:
            r = self.region_item.rect(); path = QPainterPath(); path.addRect(self.sceneRect().adjusted(-5000, -5000, 5000, 5000))
            inner = QPainterPath(); inner.addRect(r); path = path.subtracted(inner)
            self._mask = self.scene_.addPath(path, QPen(Qt.NoPen), QBrush(self.backgroundBrush().color())); self._mask.setZValue(3)
            self.fitInView(r.adjusted(-r.width() * 0.03, -r.height() * 0.03, r.width() * 0.03, r.height() * 0.03), Qt.KeepAspectRatio)

    def fit(self):
        target = self.region_item if (self.region_item is not None and (self.mode == 'review' or getattr(self, 'focused', False))) else self.page_item
        if target is not None: self.fitInView(target.sceneBoundingRect(), Qt.KeepAspectRatio)

    def _obj_at(self, pos):
        """What's under the mouse that stands for something (a symbol or a note), skipping the selection outline."""
        for cand in self.items(pos):
            while cand is not None and cand.data(0) is None: cand = cand.parentItem()
            if cand is not None: return cand.data(0)
        return None

    def mouseDoubleClickEvent(self, e):
        # double-click zooms in on that spot (Shift + double-click zooms out)
        if self.mode == 'review' and e.button() == Qt.LeftButton:
            obj = self._obj_at(e.position().toPoint())
            if obj is not None and hasattr(obj, 'lines'): self.noteEdit.emit(obj); return     # double-click a note: edit it
        if self.mode in ('box', 'pan', 'review') and e.button() == Qt.LeftButton:
            self.zoom(0.5 if e.modifiers() & Qt.ShiftModifier else 2.0, e.position()); return
        super().mouseDoubleClickEvent(e)

    def wheelEvent(self, e):
        # trackpad two-finger scroll moves around; a mouse wheel (or Ctrl/Cmd + scroll) zooms
        if not e.pixelDelta().isNull() and not (e.modifiers() & (Qt.ControlModifier | Qt.MetaModifier)):
            d = e.pixelDelta()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - d.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - d.y()); return
        dy = e.angleDelta().y() or e.pixelDelta().y()
        if dy == 0: return
        f = 1.25 if dy > 0 else 0.8
        self.scale(f, f)

    def event(self, e):
        # trackpad pinch to zoom (macOS)
        if e.type() == e.Type.NativeGesture and e.gestureType() == Qt.ZoomNativeGesture:
            f = 1.0 + e.value(); self.scale(f, f); return True
        return super().event(e)

    def _start_pan(self, pos):
        self._pan = pos; self.viewport().setCursor(Qt.ClosedHandCursor)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._space = True; self.viewport().setCursor(Qt.OpenHandCursor); return
        if self.mode == 'review' and e.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            self.arrowKey.emit(e.key(), bool(e.modifiers() & Qt.ShiftModifier)); return      # nudge the selected symbol
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._space = False; self._pan = None; self.set_mode(self.mode); return
        super().keyReleaseEvent(e)

    def mousePressEvent(self, e):
        p = self.mapToScene(e.position().toPoint())
        if e.button() == Qt.MiddleButton or (getattr(self, '_space', False) and e.button() == Qt.LeftButton):
            self._start_pan(e.position()); return
        if self.mode == 'box' and e.button() == Qt.LeftButton:
            self._start = p
            pen = QPen(QColor('#2f7fb0'), 2.5, Qt.DashLine); pen.setCosmetic(True)
            self._band = self.scene_.addRect(QRectF(p, p), pen, QBrush(QColor(74, 144, 184, 35)))
            return
        if self.mode == 'teach' and e.button() == Qt.LeftButton:
            m, side = self._ex_edge(e.position().toPoint())
            if m is not None:                                    # grab a box edge (width or height) or a corner (both)
                self._drag = (m, p, m.pos(), 'size'); self._side = side; self.viewport().setCursor(self._side_cursor(side)); return
            m = self._ex_at(e.position().toPoint())
            if m is not None:                                    # grab a taught symbol
                self._drag = (m, p, m.pos(), False); self.viewport().setCursor(Qt.ClosedHandCursor); return
            self.clicked.emit(p); return
        if self.mode == 'place' and e.button() == Qt.LeftButton:
            self.clicked.emit(p); return
        if self.mode == 'review' and e.button() == Qt.LeftButton:
            obj = self._obj_at(e.position().toPoint())
            if hasattr(obj, 'grip'): self._gdrag = [obj, e.position(), False]; self.viewport().setCursor(Qt.ClosedHandCursor); return
            if obj is not None:
                if hasattr(obj, 'cls'): self._sdrag = [obj, p, None]          # a symbol: may be dragged somewhere else
                elif hasattr(obj, 'lines'): self._sdrag = [obj, p, None]; return   # a note: picked (to edit) on release, unless it's dragged
                self.itemPicked.emit(obj); return
            self._eclick = (e.position(), bool(e.modifiers() & Qt.ShiftModifier))   # a line, maybe: picked on release if it wasn't a drag
        super().mousePressEvent(e)

    @staticmethod
    def red_cross_cursor():
        """A thin red crosshair (with a white edge so it shows on black lines); the click point is its centre."""
        from PySide6.QtGui import QPainter, QCursor
        pm = QPixmap(41, 41); pm.fill(Qt.transparent); p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
        for col, w in (('white', 3.5), ('#e0263e', 1.5)):
            p.setPen(QPen(QColor(col), w)); p.drawLine(20, 2, 20, 16); p.drawLine(20, 24, 20, 38); p.drawLine(2, 20, 16, 20); p.drawLine(24, 20, 38, 20)
        p.end()
        return QCursor(pm, 20, 20)

    def set_hint(self, text, start=None):
        """A bubble that follows the mouse with what to do next (None: gone). start: a scene point to draw a
        line from, to the mouse (the first end of a measurement)."""
        from PySide6.QtWidgets import QLabel
        if getattr(self, '_hint', None) is None:
            self._hint = QLabel(self.viewport()); self._hint.setAttribute(Qt.WA_TransparentForMouseEvents)
            self._hint.setStyleSheet('QLabel{background:#e0263e;color:white;border-radius:8px;padding:5px 9px;font-size:13px;font-weight:600}')
        if getattr(self, '_hint_line', None) is not None:
            try: self.scene_.removeItem(self._hint_line)
            except Exception: pass
            self._hint_line = None
        self._hint_from = start
        if not text: self._hint.hide(); return
        self._hint.setText(text); self._hint.adjustSize()
        pos = self.viewport().mapFromGlobal(self.cursor().pos())
        self._hint.move(pos.x() + 22, pos.y() + 18); self._hint.show(); self._hint.raise_()

    def _follow_hint(self, e):
        h = getattr(self, '_hint', None)
        if h is None or not h.isVisible(): return
        pt = e.position().toPoint(); h.move(pt.x() + 22, pt.y() + 18)
        a = getattr(self, '_hint_from', None)
        if a is not None:
            b = self.mapToScene(pt)
            dx, dy = abs(b.x() - a.x()), abs(b.y() - a.y())
            if dy <= 0.15 * dx: b.setY(a.y())            # close to level or plumb: shown straight (and measured that way)
            elif dx <= 0.15 * dy: b.setX(a.x())
            if getattr(self, '_hint_line', None) is None or self._hint_line.scene() is not self.scene_:
                pen = QPen(QColor('#e0263e')); pen.setCosmetic(True); pen.setWidth(2); pen.setStyle(Qt.DashLine)
                self._hint_line = self.scene_.addLine(a.x(), a.y(), b.x(), b.y(), pen); self._hint_line.setZValue(10)
            else: self._hint_line.setLine(a.x(), a.y(), b.x(), b.y())

    def mouseMoveEvent(self, e):
        self._follow_hint(e)
        if getattr(self, '_pan', None) is not None:
            d = e.position() - self._pan; self._pan = e.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - d.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - d.y())); return
        if self._band is not None:
            self._band.setRect(QRectF(self._start, self.mapToScene(e.position().toPoint())).normalized()); return
        if getattr(self, '_gdrag', None) is not None:
            g = self._gdrag
            if g[2] or (e.position() - g[1]).manhattanLength() >= 4: g[2] = True; self.gripMoved.emit(g[0], self.mapToScene(e.position().toPoint()), False)
            return
        if getattr(self, '_sdrag', None) is not None:
            obj, start, items = self._sdrag; p = self.mapToScene(e.position().toPoint())
            if items is None:
                if (self.mapFromScene(p) - self.mapFromScene(start)).manhattanLength() < 4: return
                items = [(it, it.pos()) for it in self.scene_.items() if it.data(0) is obj]
                self._sdrag[2] = items; self.viewport().setCursor(Qt.ClosedHandCursor)
            for it, p0 in items: it.setPos(p0 + (p - start))
            return
        if self._drag is not None:
            m, start, pos0, how = self._drag; p = self.mapToScene(e.position().toPoint())
            if how == 'size' or how == 'sized':
                r = m.rect(); hw, hh = r.width() / 2, r.height() / 2
                if 'x' in self._side: hw = max(2.0, abs(p.x() - pos0.x()))
                if 'y' in self._side: hh = max(2.0, abs(p.y() - pos0.y()))
                m.setRect(-hw, -hh, 2 * hw, 2 * hh); self._drag = (m, start, pos0, 'sized'); return
            m.setPos(pos0 + (p - start)); self._drag = (m, start, pos0, True); return
        if self.mode == 'teach':
            pos = e.position().toPoint()
            m, side = self._ex_edge(pos)
            self.viewport().setCursor(self._side_cursor(side) if m is not None else
                                      Qt.OpenHandCursor if self._ex_at(pos) is not None else Qt.CrossCursor)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if getattr(self, '_gdrag', None) is not None:
            g = self._gdrag; self._gdrag = None; self.set_mode(self.mode)
            if g[2]: self.gripMoved.emit(g[0], self.mapToScene(e.position().toPoint()), True)
            return
        if getattr(self, '_sdrag', None) is not None:
            obj, start, items = self._sdrag; self._sdrag = None; self.set_mode(self.mode)
            if items is not None: self.symbolMoved.emit(obj, self.mapToScene(e.position().toPoint()) - start)
            elif not hasattr(obj, 'cls'): self.noteSelected.emit(obj)        # a plain click on a note: select it
            return
        if self._drag is not None:
            m, start, pos0, moved = self._drag; self._drag = None
            self.viewport().setCursor(Qt.OpenHandCursor)
            if moved == 'sized': self.exampleSized.emit(m.data(1), m.rect().width() / 2, m.rect().height() / 2); return
            if moved == 'size': self.examplePicked.emit(m.data(1)); return
            if moved is True and (m.pos() - pos0).manhattanLength() > 0.5: self.exampleMoved.emit(m.data(1), m.pos())
            else: self.examplePicked.emit(m.data(1))
            return
        if getattr(self, '_pan', None) is not None:
            self._pan = None; self.set_mode(self.mode); return
        ec = getattr(self, '_eclick', None); self._eclick = None
        if ec is not None and self.mode == 'review' and e.button() == Qt.LeftButton and (e.position() - ec[0]).manhattanLength() < 4:
            super().mouseReleaseEvent(e); self.set_mode(self.mode)
            self.emptyClicked.emit(self.mapToScene(e.position().toPoint()), ec[1]); return
        if self._band is not None:
            r = self._band.rect(); self.scene_.removeItem(self._band); self._band = None
            if r.width() > 20 and r.height() > 20:
                self.show_region(r); self.regionDrawn.emit(r)
            elif r.width() < 3 and r.height() < 3:
                hit = next((pl for rr, pl in getattr(self, 'done_hits', []) if rr.contains(r.center())), None)
                if hit is not None and not getattr(self, 'focused', False): self.doneClicked.emit(hit); return   # open that area
                self.zoom(2.0, e.position())        # a plain click zooms in on that spot
            return
        super().mouseReleaseEvent(e)

    def show_region(self, r, visible=True):
        """The box being cleaned. visible=False: it only sets what Fit zooms to (an area reopened from the plan)."""
        if self.region_item is not None and self.region_item.scene() is self.scene_:
            self.region_item.setRect(r); self.region_item.setVisible(visible); return
        pen = QPen(QColor('#2f7fb0'), 2.5); pen.setCosmetic(True)       # same weight at any zoom
        self.region_item = self.scene_.addRect(r, pen, QBrush(QColor(74, 144, 184, 18)))
        self.region_item.setZValue(5); self.region_item.setVisible(visible)

    def show_done(self, boxes):
        """Outline areas already added to the plan: (rect, label) pairs."""
        for it in getattr(self, 'done_items', []):
            if it.scene() is self.scene_: self.scene_.removeItem(it)
        self.done_items = []; self.done_hits = []
        pen = QPen(QColor('#3c9a5f'), 2); pen.setCosmetic(True)
        for b in boxes:
            r, label = b[0], b[1]
            if len(b) > 2: self.done_hits.append((r, b[2]))
            it = self.scene_.addRect(r, pen, QBrush(QColor(60, 154, 95, 28))); it.setZValue(4); self.done_items.append(it)
            t = self.scene_.addSimpleText('✓ ' + label, QFont('Arial', 11, QFont.Bold)); t.setBrush(QColor('#2e7d4c'))
            t.setFlag(t.GraphicsItemFlag.ItemIgnoresTransformations); t.setPos(r.left() + 4, r.top() + 4); t.setZValue(4)
            self.done_items.append(t)
        for it in self.done_items: it.setVisible(not getattr(self, 'focused', False))

    @staticmethod
    @staticmethod
    def flag_cursor():
        """A little orange flag; the click point is the foot of its pole."""
        from PySide6.QtGui import QPixmap, QPainter, QPen, QColor, QCursor, QPolygonF
        from PySide6.QtCore import QPointF
        pm = QPixmap(32, 32); pm.fill(Qt.transparent); p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
        for col, w in (('white', 4.5), ('#1f2a33', 2)):
            p.setPen(QPen(QColor(col), w, Qt.SolidLine, Qt.RoundCap)); p.drawLine(QPointF(4, 30), QPointF(4, 3))
        flag = QPolygonF([QPointF(5, 3), QPointF(25, 9), QPointF(5, 16)])
        p.setPen(QPen(QColor('white'), 1.5)); p.setBrush(QColor('#e07000')); p.drawPolygon(flag); p.end()
        return QCursor(pm, 4, 30)

    def _side_cursor(side):
        return {'x': Qt.SizeHorCursor, 'y': Qt.SizeVerCursor}.get(side, Qt.SizeFDiagCursor)

    def add_ex_marker(self, eid, x, y, color, label, r=9, ry=None):
        """A taught symbol on the plan: the box it captured. Hover shows a hand; drag it to re-centre it."""
        self.remove_ex_marker(eid)
        pen = QPen(QColor(color), 2); pen.setCosmetic(True)
        ry = r if ry is None else ry
        ring = self.scene_.addRect(-r, -ry, 2 * r, 2 * ry, pen, QBrush(QColor(46, 158, 91, 30)))
        cross = QPen(QColor(color), 1); cross.setCosmetic(True)
        c = max(3, r * 0.4)
        for a, b in (((-c, 0), (c, 0)), ((0, -c), (0, c))):
            l = self.scene_.addLine(a[0], a[1], b[0], b[1], cross); l.setParentItem(ring)
        t = self.scene_.addSimpleText(label, QFont('Arial', 7)); t.setBrush(QColor(color)); t.setPos(r + 1, -ry); t.setParentItem(ring)
        ring.setPos(x, y); ring.setZValue(12); ring.setData(1, eid); ring.setToolTip('Drag to re-centre this taught symbol')
        self.ex_markers[eid] = ring

    def remove_ex_marker(self, eid=None):
        for k in ([eid] if eid else list(self.ex_markers)):
            it = self.ex_markers.pop(k, None)
            if it is not None and it.scene() is self.scene_: self.scene_.removeItem(it)

    def select_ex_marker(self, eid):
        for k, it in self.ex_markers.items():
            p = it.pen(); p.setColor(QColor('#e0a100' if k == eid else '#2e9e5b')); p.setWidthF(3 if k == eid else 2); it.setPen(p)

    def _ex_edge(self, pos):
        """A taught symbol whose box edge is under the mouse (within a few screen pixels): grab it to resize.
        Returns (marker, 'x' | 'y' | 'xy'): a side edge changes the width, top or bottom the height, a corner both."""
        sp = self.mapToScene(pos); tol = 5 / max(abs(self.transform().m11()) + abs(self.transform().m12()), 1e-6)
        for it in self.ex_markers.values():
            r = it.rect(); c = it.pos(); hw, hh = r.width() / 2, r.height() / 2
            dx, dy = abs(sp.x() - c.x()), abs(sp.y() - c.y())
            if dx > hw + tol or dy > hh + tol: continue
            onx, ony = abs(dx - hw) <= tol, abs(dy - hh) <= tol
            if onx and ony: return it, 'xy'
            if onx: return it, 'x'
            if ony: return it, 'y'
        return None, ''

    def _ex_at(self, pos):
        for it in self.items(pos):
            while it is not None and it.data(1) is None: it = it.parentItem()
            if it is not None and it.data(1) in self.ex_markers: return it
        return None

    def clear_overlay(self):
        for it in self.overlay:
            if it.scene() is self.scene_: self.scene_.removeItem(it)
        self.overlay = []
        if self.page_item: self.page_item.setOpacity(1.0)

    def add_marker(self, x, y, color, text='', payload=None, ring=False, r=9):
        pen = QPen(QColor(color), 2 if ring else 1.5)
        it = self.scene_.addEllipse(x - r, y - r, 2 * r, 2 * r, pen, QBrush(Qt.NoBrush))
        it.setZValue(10); it.setData(0, payload); self.overlay.append(it)
        if text:
            t = self.scene_.addSimpleText(text, QFont('Arial', 7)); t.setBrush(QColor(color)); t.setPos(x + r + 1, y - r)
            t.setZValue(10); t.setData(0, payload); self.overlay.append(t)
        return it

    def add_paths(self, polys, color='#333333', width=0, fill=False):
        path = QPainterPath()
        for pts in polys:
            if len(pts) < 2: continue
            path.moveTo(*pts[0])
            for p in pts[1:]: path.lineTo(*p)
            if fill: path.closeSubpath()
        it = self.scene_.addPath(path, QPen(QColor(color), width), QBrush(QColor(color)) if fill else QBrush(Qt.NoBrush))
        it.setZValue(6); self.overlay.append(it)
        return it
