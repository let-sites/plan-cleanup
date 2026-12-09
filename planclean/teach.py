"""Teaching the tool a new builder: one click per symbol type."""
from __future__ import annotations
from . import detect
from .profile import Profile, SymbolExample, img_to_b64
from .symbols import ORIENTED
from .vec import in_region, pen_key, page_text, text_anchors

def _wire_like(p):
    """A loose stroke (a piece of wire or a leader), not part of a symbol's outline: one open line or curve."""
    it = p.get('items') or []
    return len(it) <= 2 and not p.get('fill') and all(i[0] in ('l', 'c') for i in it) and \
        max(p['rect'].width, p['rect'].height) > 6 and min(p['rect'].width, p['rect'].height) < 0.6 * max(p['rect'].width, p['rect'].height)


class Teacher:
    """Keeps the rendered symbol image for one sheet so clicks can be turned into examples."""
    def __init__(self, page, region, profile: Profile, f=1.0, work=None):
        """work: (page, M) the sheet as it's read for cleaning (turned upright, and f times bigger when printed small,
        see vec.working_page), so examples match what the cleanup sees. Clicks and results stay in the sheet's own
        points; sizes (half) are in the working page's."""
        import pymupdf
        self.page, self.region, self.profile, self.f = page, region, profile, f
        P, self.M = (work if work is not None else (page, None))
        if self.M is None: self.f = 1.0
        if self.M is not None:
            self.Mi = ~self.M; r = pymupdf.Rect(region) * self.M; r.normalize(); self.R = tuple(r)
        else: self.R = tuple(region)
        from .vec import drop_layers
        self.paths = [p for p in drop_layers(P.get_drawings(), profile) if in_region(p, self.R)]
        self.texts = page_text(P, self.R)
        self.refresh()

    def _w(self, x, y):
        if self.M is None: return x, y
        import pymupdf
        q = pymupdf.Point(x, y) * self.M; return q.x, q.y

    def _s(self, x, y):
        if self.M is None: return x, y
        import pymupdf
        q = pymupdf.Point(x, y) * self.Mi; return q.x, q.y

    def refresh(self):
        role = lambda p: self.profile.pen_roles.get(pen_key(p), 'misc')
        from .hatch import drawn_in_strokes
        tiny = drawn_in_strokes(self.paths)
        sym = detect.symbol_paths(self.paths, role, tiny)
        self.img = detect.symbol_image(sym, self.R, self.texts)
        self.anchors = detect.anchors(sym, tiny) + text_anchors(self.texts)
        self.stroke_glyphs = detect.stroke_glyphs(sym, tiny)

    def example_at(self, x, y, cls, half=None, snap=True, half_y=0.0):
        """Make an example from a click at page point (x, y). Snaps to the nearest symbol centre (snap=False: exactly there)."""
        ex, (cx, cy) = self._example_at(*self._w(x, y), cls, half, snap, half_y)
        ex.shrink = self.f
        return ex, self._s(cx, cy)

    def _example_at(self, x, y, cls, half=None, snap=True, half_y=0.0):
        a = detect.nearest_anchor(self.anchors, x, y) if snap else None
        if a:
            _, kind, cx, cy = a
        else:
            kind, cx, cy = 'scan', x, y
        if not snap:
            near = detect.nearest_anchor(self.anchors, x, y)
            if near: kind = near[1]                 # same kind of symbol, just centred where you put it
        g = [h for x_, y_, h in getattr(self, 'stroke_glyphs', ()) if abs(x_ - cx) < 0.05 and abs(y_ - cy) < 0.05]
        if half is None and g:
            half = max(3.5, g[0])              # a letter drawn in tiny strokes (Koelbel's S): just it, not the wires and letters beside it
        if half is None:
            half = max(5.0 if kind == 'glyph' else 8.0, self.symbol_half(cx, cy))   # the whole symbol, not just its middle
        t = detect.cut_template(self.img, self.R, cx, cy, half, half_y or None)
        rots = [0, 1, 2, 3] if (cls in ORIENTED or kind == 'glyph') else [0]
        ex = SymbolExample(cls=cls, kind=kind, half=half, half_y=half_y or 0.0, rotations=rots, template=img_to_b64(t),
                           threshold=0.6 if g or kind != 'glyph' else 0.7)     # (thin strokes: a near miss costs more)
        return ex, (cx, cy)

    def pens_near(self, x, y, r=6):
        (x, y), r = self._w(x, y), r * self.f
        return {pen_key(p) for p in self.paths
                if abs((p['rect'].x0 + p['rect'].x1) / 2 - x) < r and abs((p['rect'].y0 + p['rect'].y1) / 2 - y) < r}

    def symbol_half(self, cx, cy, reach=2.0, most=14.0):
        """Half the size of the symbol drawn around (cx, cy): the small electrical shapes that reach near it,
        grown through what touches them."""
        el = [p['rect'] for p in self.paths if self.profile.pen_roles.get(pen_key(p)) == 'electrical'
              and max(p['rect'].width, p['rect'].height) < 2 * most and not _wire_like(p)]
        box = None
        for r in el:
            if r.x0 - reach <= cx <= r.x1 + reach and r.y0 - reach <= cy <= r.y1 + reach:
                box = r if box is None else box | r
        if box is None: return 0.0
        grown = True
        for _ in range(3):
            if not grown: break
            grown = False
            for r in el:
                if not (box.contains(r)) and r.intersects(box + (-1, -1, 1, 1)):
                    nb = box | r
                    if max(nb.x1 - cx, cx - nb.x0, nb.y1 - cy, cy - nb.y0) <= most: box = nb; grown = True
        return min(most, max(box.x1 - cx, cx - box.x0, box.y1 - cy, cy - box.y0) + 1.5)
