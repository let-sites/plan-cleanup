"""A loaded sheet the window can show: a PDF page or a DWG/DXF drawing, with coordinate mapping."""
from __future__ import annotations
import numpy as np
import pymupdf
from PySide6.QtGui import QImage, QPixmap

PX_PER_PT = 2.0   # view resolution for PDF pages (at least: a small page is drawn finer, see PdfSheet.px)
LONG_SIDE_PX = 5200  # a page is drawn about this many pixels along its long side, so zooming in on a letter-size print stays sharp

class PdfSheet:
    kind = 'pdf'
    def __init__(self, doc, index):
        self.doc, self.index = doc, index
        self.page = doc[index]
        self.rot = self.page.rotation_matrix          # native -> display
        self.derot = self.page.derotation_matrix      # display -> native
        self._pix = None
        r = self.page.rect
        self.px = max(PX_PER_PT, LONG_SIDE_PX / max(r.width, r.height, 1))      # image pixels per page point

    @property
    def title(self):
        return f"Page {self.index + 1}"

    def render(self, page=None):
        """The page drawn as an image. page: the same page from another open copy of the file, so the next
        sheets can be drawn ahead, beside the window, without sharing this copy between threads."""
        pm = (page or self.page).get_pixmap(matrix=pymupdf.Matrix(self.px, self.px), alpha=False)
        return QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888).copy()

    def render_clip(self, rect, s):
        """The part of the page in view rect (view units), s device pixels per view unit: for sharp zoom."""
        clip = pymupdf.Rect(rect.left() / PX_PER_PT, rect.top() / PX_PER_PT, rect.right() / PX_PER_PT, rect.bottom() / PX_PER_PT)
        z = s * PX_PER_PT
        if clip.width * z * clip.height * z > 40e6: z = (40e6 / (clip.width * clip.height)) ** 0.5     # a huge window: keep it sane
        if getattr(self, '_dl', None) is None: self._dl = self.page.get_displaylist()     # read once: each redraw then takes milliseconds
        pm = self._dl.get_pixmap(matrix=pymupdf.Matrix(z, z), clip=clip, alpha=False)
        return QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888).copy()

    def pixmap(self):
        if self._pix is None:
            img = getattr(self, '_ahead', None) or self.render(); self._ahead = None
            self._pix = QPixmap.fromImage(img)
            # the view's units stay 2 per point: a finer image just carries more pixels in the same space
            self._pix.setDevicePixelRatio(self.px / PX_PER_PT)
        return self._pix

    # source coordinates are native page points
    def to_view(self, x, y):
        p = pymupdf.Point(x, y) * self.rot
        return p.x * PX_PER_PT, p.y * PX_PER_PT

    def from_view(self, vx, vy):
        p = pymupdf.Point(vx / PX_PER_PT, vy / PX_PER_PT) * self.derot
        return p.x, p.y

    def region_from_view(self, rect):
        a = self.from_view(rect.left(), rect.top()); b = self.from_view(rect.right(), rect.bottom())
        return (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))

class DwgSheet:
    kind = 'dwg'
    def __init__(self, doc, name):
        from planclean.dwgin import extents
        self.doc, self.name = doc, name
        self.ext = extents(doc)
        w = self.ext[2] - self.ext[0]; h = self.ext[3] - self.ext[1]
        self.scale = 2400.0 / max(w, h, 1)    # view px per drawing unit
        self._pix = None

    @property
    def title(self):
        return self.name

    def pixmap(self):
        if self._pix is None:
            import matplotlib; matplotlib.use('Agg')
            import matplotlib.pyplot as plt
            from ezdxf.addons.drawing import RenderContext, Frontend
            from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
            w = self.ext[2] - self.ext[0]; h = self.ext[3] - self.ext[1]
            W, H = w * self.scale, h * self.scale
            fig = plt.figure(figsize=(W / 100, H / 100), dpi=100)
            ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(self.ext[0], self.ext[2]); ax.set_ylim(self.ext[1], self.ext[3]); ax.axis('off')
            Frontend(RenderContext(self.doc), MatplotlibBackend(ax)).draw_layout(self.doc.modelspace(), finalize=False)
            ax.set_xlim(self.ext[0], self.ext[2]); ax.set_ylim(self.ext[1], self.ext[3])
            fig.canvas.draw()
            buf = np.asarray(fig.canvas.buffer_rgba())
            plt.close(fig)
            img = QImage(buf.data, buf.shape[1], buf.shape[0], buf.strides[0], QImage.Format_RGBA8888).copy()
            self._pix = QPixmap.fromImage(img)
        return self._pix

    def to_view(self, x, y):
        return (x - self.ext[0]) * self.scale, (self.ext[3] - y) * self.scale

    def from_view(self, vx, vy):
        return vx / self.scale + self.ext[0], self.ext[3] - vy / self.scale

    def region_from_view(self, rect):
        a = self.from_view(rect.left(), rect.top()); b = self.from_view(rect.right(), rect.bottom())
        return (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
