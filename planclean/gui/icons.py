"""Small line icons drawn in code (no image files): the usual curved-arrow undo and rotate."""
import math
from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QIcon, QPixmap, QPainter, QPen, QPainterPath, QColor


def _arc_arrow(size, color, clockwise=True):
    """Most of a circle with an arrowhead at the top, pointing the way it turns (the usual rotate icon)."""
    px = QPixmap(size * 2, size * 2); px.fill(Qt.transparent); px.setDevicePixelRatio(2.0)
    p = QPainter(px); p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(color), max(1.6, size / 11), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    m = size * 0.18; r = QRectF(m, m, size - 2 * m, size - 2 * m)
    c = r.center(); rad = r.width() / 2
    end = 100.0 if clockwise else 80.0                  # the arrow's end, just past the top
    span = 290.0 if clockwise else -290.0               # drawn from the arrow's end the long way round: the gap is past the arrow
    start = end                                         # Qt angles: degrees counter-clockwise from 3 o'clock
    path = QPainterPath(); path.arcMoveTo(r, start); path.arcTo(r, start, span); p.drawPath(path)
    t = math.radians(end)
    tip = QPointF(c.x() + rad * math.cos(t), c.y() - rad * math.sin(t))
    dx, dy = (math.sin(t), math.cos(t)) if clockwise else (-math.sin(t), -math.cos(t))   # which way it travels there
    h = size * 0.2; nx, ny = -dy, dx
    head = QPainterPath()
    head.moveTo(tip.x() - dx * h + nx * h * 0.8, tip.y() - dy * h + ny * h * 0.8); head.lineTo(tip)
    head.lineTo(tip.x() - dx * h - nx * h * 0.8, tip.y() - dy * h - ny * h * 0.8)
    p.drawPath(head); p.end()
    return QIcon(px)


def undo_icon(size=20, color='#1f2a33'):
    """The usual undo arrow: points left, then curves round and down on the right."""
    px = QPixmap(size * 2, size * 2); px.fill(Qt.transparent); px.setDevicePixelRatio(2.0)
    p = QPainter(px); p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(color), max(1.6, size / 11), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    s = float(size); y = s * 0.38
    path = QPainterPath(); path.moveTo(s * 0.18, y); path.lineTo(s * 0.55, y)
    path.cubicTo(s * 0.95, y, s * 0.95, s * 0.82, s * 0.55, s * 0.82); path.lineTo(s * 0.4, s * 0.82)
    p.drawPath(path)
    h = s * 0.17
    head = QPainterPath(); head.moveTo(s * 0.18 + h, y - h); head.lineTo(s * 0.18, y); head.lineTo(s * 0.18 + h, y + h)
    p.drawPath(head); p.end()
    return QIcon(px)


def rotate_icon(size=20, color='#1f2a33'):
    return _arc_arrow(size, color, clockwise=True)
