"""Cleaning an elevation (exterior or interior) from a builder's PDF.

Keeps the building. Takes off what's written on it and around it: dimensions and their
lines, roof pitch marks, material notes (STONE, SIDING, TRIM, VERIFY ...) and their leaders.
The sheet title (FRONT ELEVATION) and the scale line come back as clean text.
"""
from __future__ import annotations
import bisect, difflib, math, re
from collections import defaultdict
import numpy as np
import pymupdf

from . import ocr
from .vec import polylines, pen_key, in_region, is_filled
from .result import Result, Text

TITLE_VOCAB = ['FRONT', 'REAR', 'LEFT', 'RIGHT', 'SIDE', 'AND', 'DROP', 'GREATER', 'THAN', 'ELEVATION', 'OPTIONAL', 'CAR', 'GARAGE', 'CRAWL', 'SPACE',
               'BASEMENT', 'WALKOUT', 'GARDEN', 'LEVEL', 'PORCH', 'COVERED', 'PATIO', 'DECK', 'EXTENDED', 'TANDEM', 'FULL',
               'PARTIAL', 'FINISHED', 'UNFINISHED', 'INTERIOR', 'KITCHEN', 'BATH', 'MASTER', 'PRIMARY', 'FIREPLACE', 'STAIR',
               'ENHANCED', 'OUTDOOR', 'LIVING']
KEEP_WORDS = re.compile(r'ELEVATION|^SCALE')


def _split_words(tok):
    """Title words the reader ran together ('RDCARGARAGE' -> ['RD', 'CAR', 'GARAGE']), or None."""
    words = sorted(set(TITLE_VOCAB) | {'2ND', '3RD', '4TH', 'ND', 'RD', 'TH'}, key=len, reverse=True)
    def go(r):
        if not r: return []
        for w in words:
            if r.startswith(w):
                rest = go(r[len(w):])
                if rest is not None: return [w] + rest
        return None
    out = go(tok)
    return out if out and len(out) > 1 else None


def _drect(p, M):
    r = p['rect'] * M
    return (min(r.x0, r.x1), min(r.y0, r.y1), max(r.x0, r.x1), max(r.y0, r.y1))


def _grow(b, d):
    return (b[0] - d, b[1] - d, b[2] + d, b[3] + d)


def _inside_frac(r, b):
    iw = min(r[2], b[2]) - max(r[0], b[0]); ih = min(r[3], b[3]) - max(r[1], b[1])
    if iw < 0 or ih < 0: return 0.0
    a = max(1e-6, (r[2] - r[0])) * max(1e-6, (r[3] - r[1]))
    return max(iw, 1e-6) * max(ih, 1e-6) / a


def _seg_dist(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]; L = dx * dx + dy * dy
    t = 0 if L == 0 else max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _near(pt, b, d):
    return b[0] - d <= pt[0] <= b[2] + d and b[1] - d <= pt[1] <= b[3] + d


class _Grid:
    """Boxes bucketed by area, so 'is anything near this?' looks at the neighbours only, not every box on the sheet."""
    def __init__(self, boxes=(), cell=24.0):
        self.c = cell; self.b = defaultdict(list); self.all = []
        for q in boxes: self.add(q)
    def _keys(self, r):
        c = self.c
        for gx in range(int(r[0] // c), int(r[2] // c) + 1):
            for gy in range(int(r[1] // c), int(r[3] // c) + 1): yield gx, gy
    def _wide(self, r):
        return not all(math.isfinite(v) for v in r) or r[2] - r[0] > 40 * self.c or r[3] - r[1] > 40 * self.c
    def add(self, q):
        self.all.append(q)
        if self._wide(q): self.b['big'].append(q); return
        for k in self._keys(q): self.b[k].append(q)
    def near(self, r):
        """Every box that may overlap r (a superset; a box is listed at most once)."""
        if self._wide(r): return self.all
        seen = set(); out = []
        for k in list(self._keys(r)) + ['big']:
            for q in self.b.get(k, ()):
                if id(q) not in seen: seen.add(id(q)); out.append(q)
        return out


def outline_pen(paths, M, width):
    """The pen the building's outline is drawn with: the thickest stroke that runs across the box."""
    by = defaultdict(list)
    for p in paths:
        if not is_filled(p): by[pen_key(p)].append(p)
    best = None; other = None
    for k, ps in by.items():
        rs = [_drect(p, M) for p in ps]
        span = max(r[2] for r in rs) - min(r[0] for r in rs)
        w = ps[0].get('width') or 0
        # (a pen of nothing but short strokes is lettering, the title's: never the building)
        if sum(1 for r in rs if max(r[2] - r[0], r[3] - r[1]) > 40) < 2: continue
        if not (len(ps) >= 5 and span > 0.3 * width): continue
        if best is None or w > best[0]: best = (w, k)
        # (nor, when another pen runs across the box too, one that is nearly all letters with a few dimension lines:
        # C502-A's rear elevation of the 4th car garage, its notes and the building drawn in the same width)
        if len(ps) >= 50 and sum(1 for r in rs if max(r[2] - r[0], r[3] - r[1]) < 12) >= 0.9 * len(ps): continue
        if other is None or w > other[0]: other = (w, k)
    if best and other: best = other
    return best[1] if best else None


def clean_elevation(page, region, inches_per_pt, progress=lambda m: None) -> Result:
    K = inches_per_pt; x0, y0 = region[0], region[1]
    def tx(x, y): return ((x - x0) * K, -(y - y0) * K)
    res = Result(); res.to_page = lambda X, Y: (X / K + x0, -Y / K + y0)
    M = page.rotation_matrix
    progress('Reading the sheet')
    # a box drawn a hair tight (the drawing's edge a point or so past it) must not lose every siding course, roof
    # line and wall that reaches the edge: what overlaps the box and ends just past it is part of the drawing
    grown = (region[0] - 12, region[1] - 12, region[2] + 12, region[3] + 12)
    drawings = page.get_drawings()
    pl = [p for p in drawings if in_region(p, grown) and p['rect'].x1 >= region[0] and p['rect'].x0 <= region[2]
          and p['rect'].y1 >= region[1] and p['rect'].y0 <= region[3]]
    # lettering the box cuts through (a note just below it): the letters mostly outside go, and the
    # bits of them that poke in with them
    def bx(p, d=0.25): r = p['rect']; return (min(r.x0, r.x1) - d, min(r.y0, r.y1) - d, max(r.x0, r.x1) + d, max(r.y0, r.y1) + d)
    def area(r): return max(r[2] - r[0], 0) * max(r[3] - r[1], 0)
    def inside(r): return area((max(r[0], region[0]), max(r[1], region[1]), min(r[2], region[2]), min(r[3], region[3]))) / max(area(r), 1e-9)
    edge = [i for i, p in enumerate(pl) if max(p['rect'].width, p['rect'].height) < 12 and inside(bx(p, 12)) < 0.999]
    cl = []
    for i in edge:
        r = bx(pl[i]); hit = [c for c in cl if r[0] <= c[0][2] + 2 and c[0][0] <= r[2] + 2 and r[1] <= c[0][3] + 2 and c[0][1] <= r[3] + 2]
        for c in hit: cl.remove(c); r = (min(r[0], c[0][0]), min(r[1], c[0][1]), max(r[2], c[0][2]), max(r[3], c[0][3]))
        cl.append((r, [i] + [j for c in hit for j in c[1]]))
    cut = set()
    for r, ids in cl:
        if r[2] - r[0] > 80: continue            # a whole line of lettering (the title the box runs along): read as it is
        if len(ids) >= 3 and inside(r) < 0.5: cut.update(ids)
        cut |= {i for i in ids if inside(bx(pl[i])) < 0.5}    # and any small piece that's mostly outside the box
    if not pl: return res
    dregion = _drect({'rect': pymupdf.Rect(region)}, M)
    opk = outline_pen(pl, M, dregion[2] - dregion[0])
    walls = [p for p in pl if pen_key(p) == opk]
    wr = [_drect(p, M) for p in walls]
    Ybot = max(r[3] for r in wr) if wr else dregion[3]
    # the building's sides: from the outline's upright parts. The ground line can be drawn with the same pen
    # and run well past the house (Pulte), out under the dimensions and level marks.
    top = min(r[1] for r in wr) if wr else dregion[1]
    tall = [r for r in wr if (r[3] - r[1]) > 0.15 * (Ybot - top)] or wr
    X0, X1 = (min(r[0] for r in tall), max(r[2] for r in tall)) if wr else (dregion[0], dregion[2])

    progress('Reading the notes')
    # a note drawn twice, the copy a few points off (American Legend's RAILING): together they read as a smear.
    # The copy's strokes are the first's exactly, shifted the same way on and off both axes. The reader gets
    # one copy, and the word it reads is set over the other copy too.
    copies = []                                           # (shift, the first copy's strokes, the second's)
    sig = defaultdict(list)
    for i, p in enumerate(pl):
        r = p['rect']
        if pen_key(p) == opk or is_filled(p) or (p.get('width') or 0) < 0.1 or max(r.width, r.height) >= 20: continue   # (a stamp's filled slivers, fine dashes)
        sig[(pen_key(p), tuple(it[0] for it in p['items']))].append(i)
    prs = []                                              # (dx, dy, first, copy): same shape, same size within a hair
    for ids in sig.values():
        ids = sorted(ids, key=lambda k: pl[k]['rect'].x0)
        xs = [pl[k]['rect'].x0 for k in ids]
        for n, a_ in enumerate(ids):
            ra = pl[a_]['rect']
            for b_ in ids[bisect.bisect_left(xs, ra.x0 - 8): bisect.bisect_right(xs, ra.x0 + 8)]:
                if b_ == a_: continue
                rb = pl[b_]['rect']; dx = rb.x0 - ra.x0; dy = rb.y0 - ra.y0
                if not (0.5 <= abs(dx) <= 8 and 0.5 <= abs(dy) <= 8): continue
                if abs(rb.width - ra.width) > 0.15 or abs(rb.height - ra.height) > 0.15: continue
                if a_ < b_: prs.append((dx, dy, a_, b_))
    bins = defaultdict(int)
    for dx, dy, _, _ in prs: bins[(round(dx * 10), round(dy * 10))] += 1
    used = set()
    while prs:
        def around(k): return sum(bins.get((k[0] + u, k[1] + v), 0) for u in (-1, 0, 1) for v in (-1, 0, 1))
        best = max(bins, key=around, default=None)
        if best is None or around(best) < 8: break
        cx, cy = best[0] / 10, best[1] / 10
        take = [q for q in prs if abs(q[0] - cx) <= 0.2 and abs(q[1] - cy) <= 0.2]
        for q in take: bins[(round(q[0] * 10), round(q[1] * 10))] -= 1
        prs = [q for q in prs if not (abs(q[0] - cx) <= 0.2 and abs(q[1] - cy) <= 0.2)]
        # the pairs in one place (a note), one copy for each stroke
        groups_c = []
        for q in sorted(take, key=lambda q: (pl[q[2]]['rect'].x0, pl[q[2]]['rect'].y0)):
            r = pl[q[2]]['rect']
            g = next((g for g in groups_c if r.x0 <= g[0][2] + 10 and g[0][0] <= r.x1 + 10 and r.y0 <= g[0][3] + 10 and g[0][1] <= r.y1 + 10), None)
            if g is None: groups_c.append([[r.x0, r.y0, r.x1, r.y1], [q]])
            else: g[0] = [min(g[0][0], r.x0), min(g[0][1], r.y0), max(g[0][2], r.x1), max(g[0][3], r.y1)]; g[1].append(q)
        for box, qs in groups_c:
            A, B = {}, {}
            for q in qs:
                if q[2] in A or q[3] in B or q[2] in used or q[3] in used: continue
                A[q[2]] = q[3]; B[q[3]] = q[2]
            if len(A) < 8 or box[2] - box[0] > 150 or box[3] - box[1] > 60 or set(A) & set(B): continue
            # lettering has bent and slanted strokes (R, A, N, G); dashes of a dashed line drawn twice are all straight and square
            def lettery(k):
                it = pl[k]['items']
                if len(it) > 1 or it[0][0] != 'l': return True
                r = pl[k]['rect']; return r.width > 0.3 and r.height > 0.3
            if sum(1 for k in A if lettery(k)) < 3: continue
            used |= set(A) | set(B)
            copies.append(((cx, cy), set(A), set(B)))
    second = {b for _, _, B in copies for b in B}
    words = ocr.read_words([p for i, p in enumerate(pl) if pen_key(p) != opk and i not in second], region, page.rotation)
    for d, A, B in copies:
        ra = [pl[a]['rect'] for a in A]
        for w in list(words):
            wb = pymupdf.Rect(w['bb'])
            if sum(1 for r in ra if wb.contains(r.tl) or wb.intersects(r)) >= 3:
                w2 = dict(w); w2['bb'] = (wb.x0 + d[0], wb.y0 + d[1], wb.x1 + d[0], wb.y1 + d[1]); words.append(w2)
    from .vec import page_text
    typed = ocr.typed_words(page_text(page, region), page.rotation)     # typed notes and title (Pulte): exact already
    words = words + typed
    def dbox(w):
        b = w['bb']; r = (pymupdf.Rect(b) * M)
        return (min(r.x0, r.x1), min(r.y0, r.y1), max(r.x0, r.x1), max(r.y0, r.y1))
    # the sheet title (and its scale line) stays; every other word is a note to take off.
    # Title words: ELEVATION / SCALE, the big lettering under the building, and anything on their line.
    boxes = [(w['n'].upper().strip(), dbox(w)) for w in words]
    hs = sorted(b[3] - b[1] for _, b in boxes) or [0]
    med = hs[len(hs) // 2]
    def titleish(t, b):
        big = min(b[3] - b[1], b[2] - b[0]) >= 1.3 * med      # (a dimension written up the side is tall, its letters aren't: C502-A)
        # ELEVATION in a small note on the building ('ELEVATION OVER GARAGE') isn't the title
        if re.match(r'SCALE', t): return True
        if KEEP_WORDS.search(t) or re.search(r'ELEV|EVATION|[A-Z]EVAT[A-Z]?[O0][NM]\b', t):     # (a title at the top of the view, in a cloud, too)
            return (b[3] - b[1]) >= 1.2 * med or b[1] >= Ybot - 4 or b[3] <= dregion[1] + 0.15 * (Ybot - dregion[1])
        return b[1] >= Ybot - 2 and big
    keep = [titleish(t, b) for t, b in boxes]
    for _ in range(2):                                   # same line, same size as a title word
        for i, (t, b) in enumerate(boxes):
            if keep[i]: continue
            for j, (_, c) in enumerate(boxes):
                if not keep[j]: continue
                ov = min(b[3], c[3]) - max(b[1], c[1]); h = b[3] - b[1]; hc = c[3] - c[1]
                if ov > 0.5 * min(h, hc) and 0.6 < h / max(hc, 1e-6) < 1.6 and min(abs(b[0] - c[2]), abs(c[0] - b[2])) < 4 * hc:
                    keep[i] = True; break
    keep_w = [(t, _grow(b, 1.5)) for (t, b), k in zip(boxes, keep) if k]
    # the title and scale under the building become real text in the drawing (the builder's lettering goes)
    progress('Reading the title')
    text_lines, scale_ln = _typed_title_lines(typed, M, Ybot) if typed else ([], [])
    if not text_lines: text_lines, scale_ln = _title_lines(page, pl, M, dregion, Ybot)
    if not text_lines:
        # a title beside the low end of the building (under a walkout's slope, C426-C) rather than under all of it:
        # below the walls above it is enough. And the box drawn through it ('ENHANCED LEFT ELE|VATION'): its whole
        # line is read off the sheet, as long as the title starts in the box
        w = dregion[2] - dregion[0]
        text_lines, scale_ln = _title_lines(page, pl, M, dregion, Ybot, walls=wr)
        if not text_lines:
            text_lines, scale_ln = _title_lines(page, drawings, M, (dregion[0] - 0.5 * w, dregion[1], dregion[2] + 0.5 * w, dregion[3]), Ybot, within=dregion, walls=wr)
    text_boxes = [_grow(b, 1.5) for ln in text_lines for _, b, _ in ln]
    for ln in text_lines:            # the whole line, a little past its ends (a dash the reader skipped: 'ELEVATION -')
        bs = [b for _, b, _ in ln]; h = max(b[3] - b[1] for b in bs)
        text_boxes.append((min(b[0] for b in bs) - 1.5 * h, min(b[1] for b in bs) - 1, max(b[2] for b in bs) + 1.5 * h, max(b[3] for b in bs) + 1))
    drop_w = [(t, _grow(b, 1.5)) for (t, b), k in zip(boxes, keep) if not k]
    numeric = [b for t, b in drop_w if re.fullmatch(r'[0-9:/ ]+|[0-9: ]*PITCH', t)]
    drop_g = _Grid([b for _, b in drop_w])
    def in_note(r): return any(_inside_frac(r, b) > 0.6 for b in drop_g.near(r))
    def at_a_note(pt, d=4): return any(_near(pt, b, d) for b in drop_g.near((pt[0] - d, pt[1] - d, pt[0] + d, pt[1] + d)))

    progress('Taking off notes and dimensions')
    gone = set(); masks = []
    rects = [_drect(p, M) for p in pl]
    ends = []
    for i, p in enumerate(pl):
        qs = polylines(p)
        e = [tuple((pymupdf.Point(*q[0]) * M)) for q in qs] + [tuple((pymupdf.Point(*q[-1]) * M)) for q in qs]
        ends.append(e)
    # kept as drawn: the title's letters, the scale line and the title's underline
    below_title = {i for i, r in enumerate(rects) if any(_inside_frac(r, _grow(b, 1.5)) > 0.6 for _, b in keep_w)}
    below = below_title | {i for i, r in enumerate(rects) if
                           r[1] >= Ybot - 1 and r[0] >= X0 - 1.5 and r[2] <= X1 + 1.5 and (r[2] - r[0]) > 40 and (r[3] - r[1]) < 3}
    # parts of the building that stick out past its outline (porch posts and their bases) hang off it:
    # upright pieces touching the outline, and what touches those, stay
    def slanted1(p):
        if len(p['items']) != 1 or p['items'][0][0] != 'l': return False
        a, b = p['items'][0][1] * M, p['items'][0][2] * M
        dx, dy = abs(b.x - a.x), abs(b.y - a.y)
        return dx > 1 and dy > 1
    def touches(r, q, d=1.0): return r[0] <= q[2] + d and q[0] <= r[2] + d and r[1] <= q[3] + d and q[1] <= r[3] + d
    ticks = [rects[i] for i, p in enumerate(pl) if is_filled(p) and max(rects[i][2] - rects[i][0], rects[i][3] - rects[i][1]) < 8]
    tick_g = _Grid(ticks)
    def on_tick_pt(pt, d=1.5): return any(_near(pt, t, d) for t in tick_g.near((pt[0] - d, pt[1] - d, pt[0] + d, pt[1] + d)))
    def on_tick(i, d=1.5): return any(on_tick_pt(pt, d) for pt in ends[i])
    # a revision cloud round a corner of the house isn't part of it (a dimension it crosses, out past the walls, still goes)
    from .marks import revision_clouds
    clouds = revision_clouds(pl)
    _struct = {}
    def structural(i, p):
        if i not in _struct: _struct[i] = _structural(i, p)
        return _struct[i]
    def _structural(i, p):
        r = rects[i]
        if (p.get('width') or 0) < 0.1 and not is_filled(p): return False        # hairlines: level lines, hatching
        if i in clouds: return False
        if slanted1(p) or (is_filled(p) and max(r[2] - r[0], r[3] - r[1]) < 8): return False
        if in_note(r): return False
        if on_tick(i): return False  # a dimension line ends on a tick
        return True
    outside = lambda r: r[2] <= X0 + 1.5 or r[0] >= X1 - 1.5
    attached = set()
    ground = lambda r: (r[3] - r[1]) < 0.15 * (Ybot - top) and (r[0] < X0 - 8 or r[2] > X1 + 8)   # the ground line run out past the house
    anchor = [rects[i] for i, p in enumerate(pl) if (pen_key(p) == opk and not ground(rects[i])) or (not outside(rects[i]) and structural(i, p))]
    anchor_g = _Grid(anchor)
    for _ in range(8):
        new = []
        for i, p in enumerate(pl):
            if i in attached or pen_key(p) == opk: continue
            r = rects[i]
            if not outside(r) or not structural(i, p): continue
            if any(touches(r, q) for q in anchor_g.near(_grow(r, 1.0))): new.append(i)
        if not new: break
        attached |= set(new)
        for i in new: anchor_g.add(rects[i])
    # what's drawn inside an attached piece (the stone on a post's base) belongs to it
    groups = []                                           # attached pieces that touch, as boxes
    for i in attached:
        r = rects[i]; hit = [g for g in groups if touches(r, g)]
        for g in hit: groups.remove(g)
        for g in hit: r = (min(r[0], g[0]), min(r[1], g[1]), max(r[2], g[2]), max(r[3], g[3]))
        groups.append(r)
    boxes_att = [g for g in groups if (g[2] - g[0]) * (g[3] - g[1]) > 50]
    for i, p in enumerate(pl):
        r = rects[i]
        if i in attached or not outside(r) or in_note(r): continue
        if any(r[0] >= q[0] - 0.5 and r[2] <= q[2] + 0.5 and r[1] >= q[1] - 0.5 and r[3] <= q[3] + 0.5 for q in boxes_att): attached.add(i)
    # each note's own pen: what most of the strokes inside its box are drawn with. A fine hatch (stone, brick)
    # running under a note isn't the note's lettering, and stays.
    pens_in = defaultdict(lambda: defaultdict(int))
    for i, p in enumerate(pl):
        for b in drop_g.near(rects[i]):
            if _inside_frac(rects[i], b) > 0.6: pens_in[id(b)][pen_key(p)] += 1
    note_pen = {k: max(v, key=v.get) for k, v in pens_in.items()}
    def hatch(p): return (p.get('width') or 0) < 0.1 and not is_filled(p)
    def in_note_of(i, p):
        r = rects[i]
        return any(_inside_frac(r, b) > 0.6 and not (hatch(p) and note_pen.get(id(b)) != pen_key(p)) for b in drop_g.near(r))
    note_gone = set(); out_letters = []     # (little strokes off past the building's sides: a note's letters the reader may not have got)
    for i, p in enumerate(pl):
        if pen_key(p) == opk: continue
        r = rects[i]; size = max(r[2] - r[0], r[3] - r[1])
        if i in below: continue                                                   # under the building: the title and scale, kept as drawn
        long_bar = is_filled(p) and (r[2] - r[0]) > 0.3 * (X1 - X0)            # the ground line
        # 1. everything to the left or right of the building: dimensions, notes, leaders, level lines
        if not long_bar and i not in attached and (r[2] <= X0 + 1.5 or r[0] >= X1 - 1.5):
            gone.add(i)
            if size < 12 and not is_filled(p) and not hatch(p): out_letters.append(r)
            continue
        # 2. the letters of a note
        if in_note_of(i, p): gone.add(i); note_gone.add(i); continue
        # 3. pitch marks: small shapes next to the 5 / 12 / PITCH numbers
        if size < 22 and any(_inside_frac(r, _grow(b, 14)) > 0.5 for b in numeric): gone.add(i); note_gone.add(i); continue
        # 4. a small white patch is a label's background (the 12 and 5 of a pitch mark)
        if is_filled(p) and pen_key(p) == 'fill #ffffff' and size < 15: gone.add(i); note_gone.add(i); masks.append(_grow(r, 0.5)); continue
    # the label's figures sit on its patch; the little triangle beside it goes too
    for i, p in enumerate(pl):
        if i in gone or i in below or pen_key(p) == opk: continue
        r = rects[i]; size = max(r[2] - r[0], r[3] - r[1])
        if any(_inside_frac(r, m) > 0.6 for m in masks): gone.add(i); note_gone.add(i); continue
        if size < 32 and any(_inside_frac(r, _grow(m, 18)) > 0.9 for m in masks): gone.add(i); note_gone.add(i)
    # a word lettered on its own white patch (American Legend's FLOORLINE over a stair rail) that the reader
    # didn't get: a long low patch with a row of little strokes in one pen drawn on top of it, and nothing bigger
    for i, p in enumerate(pl):
        if i in gone or i in below or not is_filled(p) or pen_key(p) != 'fill #ffffff': continue
        r = rects[i]; w, h = r[2] - r[0], r[3] - r[1]
        if not (4 <= h <= 30 and 2.5 * h <= w <= 120): continue      # (two lines of a note too: C502-A's SIDING AS / SPEC'D)
        on = [k for k in range(i + 1, len(pl)) if _inside_frac(rects[k], _grow(r, 0.5)) > 0.8]
        if len(on) < 5 or any(k in below or pen_key(pl[k]) == opk or is_filled(pl[k])
                              or max(rects[k][2] - rects[k][0], rects[k][3] - rects[k][1]) >= 10 for k in on): continue
        if len({pen_key(pl[k]) for k in on}) != 1: continue
        if max(rects[k][2] for k in on) - min(rects[k][0] for k in on) < 0.6 * w: continue      # a row along it, not a mark in it
        gone.add(i); gone.update(on); note_gone.update(on)
    # revision marks: clouds, and the numbered triangles (deltas) whose number was just taken off
    # (a cloud drawn tight round the title, C502-A: its scallops sit in the title's word boxes, but aren't its letters)
    gone |= {i for i in clouds if i not in below or i in below_title}
    for i, p in enumerate(pl):
        if i in gone or i in below or pen_key(p) == opk: continue
        it = p['items']; r = rects[i]; size = max(r[2] - r[0], r[3] - r[1])
        if len(it) != 3 or any(t[0] != 'l' for t in it) or not 12 <= size <= 64: continue
        if abs(it[0][1].x - it[-1][2].x) > 0.5 or abs(it[0][1].y - it[-1][2].y) > 0.5: continue      # closed
        if any(_inside_frac(b, r) > 0.6 for b in drop_g.near(r)):
            # and the rest of its number, in its own pen (the 1 of a 19 read as only 9)
            gone.add(i); gone.update(k for k in range(len(pl)) if k != i and k not in below and pen_key(pl[k]) == pen_key(p)
                                    and max(rects[k][2] - rects[k][0], rects[k][3] - rects[k][1]) < 16 and _inside_frac(rects[k], r) > 0.9)
            continue
        # a delta whose number the reader didn't get: about as tall as wide, its sides about equal, and nothing
        # inside but a few little strokes in its own pen (the number)
        if not 20 <= size <= 64: continue
        pts = [it[0][1] * M, it[1][1] * M, it[2][1] * M]
        sides = [abs(pts[a] - pts[(a + 1) % 3]) for a in range(3)]
        if min(sides) < 0.75 * max(sides): continue
        if not any(abs(pts[a].y - pts[(a + 1) % 3].y) < 0.5 for a in range(3)): continue      # a level side
        inner = [k for k in range(len(pl)) if k != i and _inside_frac(rects[k], r) > 0.9]
        if not 1 <= len(inner) <= 12: continue
        if all(pen_key(pl[k]) == pen_key(p) and max(rects[k][2] - rects[k][0], rects[k][3] - rects[k][1]) < 16
               and k not in below for k in inner):
            gone.add(i); gone.update(inner)
    # a roof pitch mark whose figures the text reader missed (12 over the run, 8 by the rise): a small right
    # triangle, its run level and its rise upright, with little figures just outside both legs
    # (its figures may already be off as a note's: they still mark it)
    small = [k for k, q in enumerate(pl) if (k not in gone or k in note_gone) and k not in below and pen_key(q) != opk and not is_filled(q)
             and max(rects[k][2] - rects[k][0], rects[k][3] - rects[k][1]) <= 9]
    for i, p in enumerate(pl):
        if i in gone or i in below or pen_key(p) == opk or is_filled(p): continue
        it = p['items']; r = rects[i]
        if not 2 <= len(it) <= 3 or any(t[0] != 'l' for t in it) or not 10 <= max(r[2] - r[0], r[3] - r[1]) <= 40: continue
        segs = [(t[1] * M, t[2] * M) for t in it]
        level = [s_ for s_ in segs if abs(s_[0].y - s_[1].y) < 0.3 and abs(s_[0].x - s_[1].x) >= 8]
        upright = [s_ for s_ in segs if abs(s_[0].x - s_[1].x) < 0.3 and abs(s_[0].y - s_[1].y) >= 5]
        if len(level) != 1 or len(upright) != 1: continue
        lv, up = level[0], upright[0]
        if min(abs(a.x - b.x) + abs(a.y - b.y) for a in lv for b in up) > 0.5: continue      # the legs meet at the corner
        run_y = lv[0].y; rise_x = up[0].x
        rx0, rx1 = min(lv[0].x, lv[1].x), max(lv[0].x, lv[1].x)
        ry0, ry1 = min(up[0].y, up[1].y), max(up[0].y, up[1].y)
        out = 1 if abs(rise_x - rx1) < abs(rise_x - rx0) else -1                  # the rise's outer side
        above = 1 if abs(run_y - ry0) < abs(run_y - ry1) else -1                  # the run's outer side (up: -y)
        by_run = [k for k in small if rx0 - 2 <= (rects[k][0] + rects[k][2]) / 2 <= rx1 + 2
                  and 0 < above * (run_y - (rects[k][1] + rects[k][3]) / 2) <= 12]
        by_rise = [k for k in small if ry0 - 2 <= (rects[k][1] + rects[k][3]) / 2 <= ry1 + 2
                   and 0 < out * ((rects[k][0] + rects[k][2]) / 2 - rise_x) <= 12]
        if by_run and by_rise:
            gone.add(i); gone.update(by_run); gone.update(by_rise)
    # 4. leaders: strokes that start at a removed note and slant (or end in an arrowhead) toward the
    #    building, plus the arrowheads at their tips. A straight siding course or post that merely
    #    passes a note isn't one.
    heads = [rects[i] for i, p in enumerate(pl) if is_filled(p) and pen_key(p) != 'fill #ffffff' and max(rects[i][2] - rects[i][0], rects[i][3] - rects[i][1]) < 16]   # arrowheads: Pulte's are about 12 pt long
    def slanted(p):
        for it in p['items']:
            a, b = it[1] * M, it[2] * M
            dx, dy = abs(b.x - a.x), abs(b.y - a.y)
            if dx > 1 and dy > 1 and 0.09 < dy / dx < 11: return True
        return False
    leader = set(); out_g = _Grid(out_letters)
    for i, p in enumerate(pl):
        if i in gone or i in below or pen_key(p) == opk or is_filled(p): continue
        if len(p['items']) > 4 or any(it[0] != 'l' for it in p['items']): continue
        if hatch(p) and max(rects[i][2] - rects[i][0], rects[i][3] - rects[i][1]) < 6: continue    # a stone's hatch stroke at a note's edge, not a leader
        e = ends[i]
        # (or at lettering off past the building's sides that the reader didn't get: TRIM ——> on American Legend)
        at_note = [pt for pt in e if at_a_note(pt) or (not X0 - 2 <= pt[0] <= X1 + 2 and
                                                       any(_near(pt, q, 3) for q in out_g.near((pt[0] - 3, pt[1] - 3, pt[0] + 3, pt[1] + 3))))]
        if not at_note: continue
        far = [pt for pt in e if pt not in at_note]
        if slanted(p) or any(_near(pt, h, 2.5) for pt in far for h in heads): gone.add(i); leader.add(i)
    # the short level stub between a note and its slanted leader
    tipsL = [pt for i in leader for pt in ends[i]]
    for i, p in enumerate(pl):
        if i in gone or i in below or pen_key(p) == opk or is_filled(p) or len(p['items']) != 1 or p['items'][0][0] != 'l': continue
        r = rects[i]
        if hatch(p) and max(r[2] - r[0], r[3] - r[1]) < 6: continue
        if max(r[2] - r[0], r[3] - r[1]) < 30 and any(at_a_note(pt) for pt in ends[i]) and \
           any(abs(pt[0] - q[0]) < 1.5 and abs(pt[1] - q[1]) < 1.5 for pt in ends[i] for q in tipsL): gone.add(i)
    # leaders the box cuts: the note is out past the box's edge, its leader runs in to an arrowhead inside
    # (American Legend's TRIM / SIDING AS SPEC. at the sheet's left). The stroke can reach so far past the box that
    # it's left out of the drawing while its arrowhead is in: the arrowhead goes, and the stroke when it's in.
    def arrowhead(i):
        r = rects[i]; w, h = r[2] - r[0], r[3] - r[1]
        return 4 <= max(w, h) < 16 and min(w, h) <= 0.6 * max(w, h) and len(pl[i]['items']) == 3
    hd = [i for i, p in enumerate(pl) if i not in gone and i not in below and is_filled(p) and pen_key(p) != 'fill #ffffff' and arrowhead(i)]
    if hd:
        hd_g = _Grid([rects[i] for i in hd]); hd_of = {rects[i]: i for i in hd}
        in_pl = {id(p): i for i, p in enumerate(pl)}
        def past_edge(pt): return not (dregion[0] + 1 < pt[0] < dregion[2] - 1 and dregion[1] + 1 < pt[1] < dregion[3] - 1)
        for p in drawings:
            r = p['rect']
            if r.x1 < grown[0] or r.x0 > grown[2] or r.y1 < grown[1] or r.y0 > grown[3]: continue
            if is_filled(p) or hatch(p) or pen_key(p) == opk or len(p['items']) > 4 or any(it[0] != 'l' for it in p['items']): continue
            j = in_pl.get(id(p))
            if j is not None and (j in gone or j in below): continue
            segs = [(tuple(it[1] * M), tuple(it[2] * M)) for it in p['items']]
            e = (ends[j] if j is not None else
                 [tuple(pymupdf.Point(*q[0]) * M) for q in polylines(p)] + [tuple(pymupdf.Point(*q[-1]) * M) for q in polylines(p)])
            if not any(past_edge(pt) for pt in e): continue
            for a, b in segs:
                for s0, s1 in ((a, b), (b, a)):           # s1: the stroke's end inside the box, at an arrowhead's base
                    if past_edge(s1) or not any(abs(s1[0] - q[0]) < 0.3 and abs(s1[1] - q[1]) < 0.3 for q in e): continue
                    dx, dy = s1[0] - s0[0], s1[1] - s0[1]; L2 = dx * dx + dy * dy
                    if L2 < 1: continue
                    for hr in hd_g.near((s1[0] - 2, s1[1] - 2, s1[0] + 2, s1[1] + 2)):
                        if not _near(s1, hr, 1.5): continue
                        c = ((hr[0] + hr[2]) / 2, (hr[1] + hr[3]) / 2)
                        t = ((c[0] - s0[0]) * dx + (c[1] - s0[1]) * dy) / L2
                        off = abs((c[0] - s0[0]) * dy - (c[1] - s0[1]) * dx) / L2 ** 0.5
                        if t > 0.9 and off < 1.5:     # the arrowhead carries on along the stroke, past its end
                            gone.add(hd_of[hr])
                            if j is not None: gone.add(j); leader.add(j)
    def straight(p):
        if len(p['items']) != 1 or p['items'][0][0] != 'l': return None
        a, b = p['items'][0][1] * M, p['items'][0][2] * M
        if abs(a.y - b.y) < 0.5: return 'h'
        if abs(a.x - b.x) < 0.5: return 'v'
        return None
    # 5. dimension lines inside the building's width: a straight line ending on a tick, its ticks,
    #    and the little figures written along it
    dims = []; short_dims = set()
    for i, p in enumerate(pl):
        if i in gone or i in below or pen_key(p) == opk or not straight(p) or (p.get('width') or 0) < 0.1: continue
        r = rects[i]
        if max(r[2] - r[0], r[3] - r[1]) < 12:
            # a short piece is one only with a tick at both ends (a 9'-1 1/8" between two ticks close together)
            if max(r[2] - r[0], r[3] - r[1]) >= 5 and len(ends[i]) == 2:
                ta = [t for t in tick_g.near(_grow((*ends[i][0], *ends[i][0]), 1.5)) if _near(ends[i][0], t, 1.5)]
                tb = [t for t in tick_g.near(_grow((*ends[i][1], *ends[i][1]), 1.5)) if _near(ends[i][1], t, 1.5)]
                if ta and tb and not set(map(tuple, ta)) & set(map(tuple, tb)):
                    gone.add(i); dims.append((rects[i], pen_key(p))); short_dims.add(rects[i])
            continue
        if on_tick(i): gone.add(i); dims.append((rects[i], pen_key(p)))
    # a dimension line drawn in pieces (broken round its figures): the pieces in line with it, end to end
    grew = True
    while grew and dims:
        grew = False
        for i, p in enumerate(pl):
            if i in gone or i in below_title or pen_key(p) == opk or i in attached or not straight(p): continue   # (a line under the building in line with a dimension is its middle, not the title's underline)
            r = rects[i]; v = straight(p) == 'v'
            for d, pk in dims:
                if pk != pen_key(p) or (d[2] - d[0] < d[3] - d[1]) != v: continue
                if v and abs((r[0] + r[2]) / 2 - (d[0] + d[2]) / 2) < 0.5 and r[1] <= d[3] + 4 and d[1] <= r[3] + 4 \
                        or not v and abs((r[1] + r[3]) / 2 - (d[1] + d[3]) / 2) < 0.5 and r[0] <= d[2] + 4 and d[0] <= r[2] + 4:
                    gone.add(i); dims.append((r, pen_key(p))); grew = True; break
    # the figures written along a dimension line: little strokes in its pen, grouped into figures (strokes a
    # letter's gap apart). A figure goes whole when any of it is right by the line; one joined to something
    # bigger that stays (a lantern's knob by a tick) is part of the drawing and stays.
    big_keep = _Grid([rects[k] for k, q in enumerate(pl) if k not in gone and pen_key(q) != 'fill #ffffff'
                      and max(rects[k][2] - rects[k][0], rects[k][3] - rects[k][1]) >= 8])
    def holds_on(i): return any(touches(rects[i], q, 0.5) for q in big_keep.near(_grow(rects[i], 0.5)) if q != rects[i])
    dim_pens = {pk for _, pk in dims}
    old_dims = [(d, pk) for d, pk in dims if d not in short_dims]
    for i, p in enumerate(pl):                                # (a fine stroke right by the line, as always)
        if i in gone or i in below or i in attached or not hatch(p) or max(rects[i][2] - rects[i][0], rects[i][3] - rects[i][1]) >= 8: continue
        if any(pk == pen_key(p) and touches(rects[i], _grow(d, 4), 0) for d, pk in old_dims): gone.add(i)
    cand = [i for i, p in enumerate(pl) if i not in gone and i not in below and pen_key(p) in dim_pens and i not in attached
            and not hatch(p) and max(rects[i][2] - rects[i][0], rects[i][3] - rects[i][1]) < 8]
    parent = {i: i for i in cand}
    def find(i):
        while parent[i] != i: parent[i] = parent[parent[i]]; i = parent[i]
        return i
    cg = _Grid([rects[i] for i in cand]); at = defaultdict(list)
    for i in cand: at[rects[i]].append(i)
    for i in cand:
        for q in cg.near(_grow(rects[i], 2.5)):
            if touches(rects[i], q, 2.5):
                for k in at[q]:
                    if pen_key(pl[k]) == pen_key(pl[i]): parent[find(k)] = find(i)
    groups_f = defaultdict(list)
    for i in cand: groups_f[find(i)].append(i)
    for ids in groups_f.values():
        gb = (min(rects[i][0] for i in ids), min(rects[i][1] for i in ids), max(rects[i][2] for i in ids), max(rects[i][3] for i in ids))
        pk = pen_key(pl[ids[0]])
        near4 = [i for i in ids if any(q == pk and touches(rects[i], _grow(d, 4), 0) for d, q in old_dims)]
        gone.update(near4)                                    # as always: a stroke right by the line
        if max(gb[2] - gb[0], gb[3] - gb[1]) > 60: continue
        if any(holds_on(i) for i in ids): continue
        if any(q == pk and touches(rects[i], _grow(d, 6.5), 0) for i in ids for d, q in dims): gone.update(ids)
    # a dimension's label patch (white, any size beside its line) and the figures on it
    for i, p in enumerate(pl):
        if i in gone or i in below_title or not is_filled(p) or pen_key(p) != 'fill #ffffff': continue
        r = rects[i]
        if max(r[2] - r[0], r[3] - r[1]) < 40 and any(touches(r, _grow(d, 6.5), 0) for d, _ in dims) and \
                not any(k > i and k not in gone and pen_key(pl[k]) != opk and max(rects[k][2] - rects[k][0], rects[k][3] - rects[k][1]) >= 8
                        and touches(r, rects[k], 0.3) for k in range(len(pl))):
            gone.add(i); patch = _grow(r, 0.5)
            for k in range(i + 1, len(pl)):
                if k not in gone and k not in below_title and pen_key(pl[k]) != opk and _inside_frac(rects[k], patch) > 0.6: gone.add(k)
    # 6. a line that runs out past the building and stops in empty space (a level or extension line)
    keep_r = [rects[k] for k, q in enumerate(pl) if k not in gone and not (is_filled(q) and max(rects[k][2] - rects[k][0], rects[k][3] - rects[k][1]) < 8)]
    keep_g = _Grid(keep_r)
    for i, p in enumerate(pl):
        if i in gone or i in below or pen_key(p) == opk or straight(p) != 'h' or i in attached: continue
        r = rects[i]
        if r[0] < X0 - 8 or r[2] > X1 + 8:
            free = [pt for pt in ends[i] if (pt[0] < X0 - 8 or pt[0] > X1 + 8) and
                    not any(touches((pt[0], pt[1], pt[0], pt[1]), q, 1.0) for q in keep_g.near((pt[0] - 1, pt[1] - 1, pt[0] + 1, pt[1] + 1)) if q != r)]
            if free: gone.add(i)
    # 7. level lines: a row of fine dashes along a level's label (PLATELINE, FLOORLINE) that was taken off, its
    #    dashes out past the walls (American Legend: each dash its own stroke, so none runs out past the house).
    #    The basement's are its foundation, drawn the same way: they stay.
    # (a height written on the line, 13'-1 1/8" PL., is a plate line too: C502-A)
    lv = [b for t, b in drop_w if re.search(r'PLATE|FLOOR|LEVEL|["\'] ?PL\b', t) and 'BASE' not in t]
    # a label the box cuts ('TELINE', 'OORLINE') marks a row only with a long dash in it: by a stone's hatch at the
    # sheet's edge its little strokes line up too
    lv_cut = [b for t, b in drop_w if re.search(r'TELINE|ORLINE', t) and not re.search(r'PLATE|FLOOR|LEVEL|BASE', t)]
    lv = lv + lv_cut
    if lv:
        rows = defaultdict(list); taken = defaultdict(list)     # (the row's dashes past the walls, already off, still count)
        for i, p in enumerate(pl):
            if i in below or pen_key(p) == opk or straight(p) != 'h' or (p.get('width') or 0) >= 0.15: continue
            if i in attached and (p.get('width') or 0) < 0.1: continue
            r = rects[i]
            if 2 <= r[2] - r[0] <= 80: (taken if i in gone else rows)[round((r[1] + r[3]) / 2)].append(i)
        segs_g = None
        def segs():
            nonlocal segs_g
            if segs_g is None:                    # the strokes that stay, piece by piece
                segs_g = defaultdict(list)
                for k, q in enumerate(pl):
                    if k in gone: continue
                    for poly in polylines(q):
                        vs = [tuple(pymupdf.Point(*v) * M) for v in poly]
                        for a, b in zip(vs, vs[1:] or vs):
                            for cx in range(int(min(a[0], b[0]) // 24), int(max(a[0], b[0]) // 24) + 1):
                                for cy in range(int(min(a[1], b[1]) // 24), int(max(a[1], b[1]) // 24) + 1):
                                    segs_g[(cx, cy)].append((k, a, b))
            return segs_g
        def loose_end(i, pt, row=()):
            for k, a, b in segs().get((int(pt[0] // 24), int(pt[1] // 24)), ()):
                if k == i or k in row or abs(a[1] - b[1]) < 0.5: continue     # (a dash lying along a level eave or wall line)
                if _seg_dist(pt, a, b) <= 0.75: return False
            return True
        def loose(i, row): return all(loose_end(i, pt, row) for pt in ends[i])
        for y, ids in rows.items():
            ids = ids + [i for i in rows.get(y - 1, []) + rows.get(y + 1, []) if i not in ids]
            if len(ids) < 2: continue
            # a row drawn a little heavier (American Legend: 0.12) is a level line only with its long dashes (a
            # stone's hatch is short strokes of that pen)
            # and only dashes whose two ends touch nothing (a garage door's panel edges and trim, drawn with that
            # pen and lined up with a FLOORLINE, end on the drawing's other lines)
            if any((pl[i].get('width') or 0) >= 0.1 for i in ids):
                heavy = [i for i in ids if (pl[i].get('width') or 0) >= 0.1 and loose(i, ids)]
                # one taken for part of the building (it crosses a deck drawn in the outline's pen) goes only in a
                # run of the level line's own long-short dashes (American Legend: 45 and 9, 9 apart); a basement's
                # foundation, dashed evenly, stays
                if any(i in attached for i in heavy):
                    hs = sorted(heavy, key=lambda i: rects[i][0]); rhythm = set(); run = [hs[0]]
                    def lng(i): return rects[i][2] - rects[i][0]
                    for a_, b_ in zip(hs, hs[1:]):
                        if 4 <= rects[b_][0] - rects[a_][2] <= 14 and (lng(a_) >= 25) != (lng(b_) >= 25) and min(lng(a_), lng(b_)) <= 12:
                            run.append(b_)
                        else:
                            if len(run) >= 4: rhythm.update(run)
                            run = [b_]
                    if len(run) >= 4: rhythm.update(run)
                    heavy = [i for i in heavy if i not in attached or i in rhythm]
                ids = [i for i in ids if (pl[i].get('width') or 0) < 0.1 and i not in attached] + \
                      (heavy if any(rects[i][2] - rects[i][0] >= 30 for i in heavy) else [])
                if len(ids) < 2: continue
            xa = min(rects[i][0] for i in ids); xb = max(rects[i][2] for i in ids)
            for i in sorted(taken.get(y, []) + taken.get(y - 1, []) + taken.get(y + 1, []), key=lambda i: rects[i][0]):
                if xb < rects[i][0] <= xb + 20: xb = rects[i][2]        # the row carries on, dash by dash, to its label
            for i in sorted(taken.get(y, []) + taken.get(y - 1, []) + taken.get(y + 1, []), key=lambda i: -rects[i][2]):
                if xa - 20 <= rects[i][2] < xa: xa = rects[i][0]
            near = [b for b in lv if abs(y - (b[1] + b[3]) / 2) < 12 and xa - 40 <= b[2] and b[0] <= xb + 40]
            if near and (any(b not in lv_cut for b in near) or any(rects[i][2] - rects[i][0] >= 30 for i in ids)):
                gone.update(ids)
        # the last dash of a level line, alone by its label (the rest of the row already off, or none drawn): it
        # runs up to the label's side and its end there touches nothing
        full = [b for b in lv if b not in lv_cut]
        for y, ids in rows.items():
            for i in ids:
                if i in gone or i in attached: continue
                r = rects[i]
                if not 8 <= r[2] - r[0] <= 80: continue
                for b in full:
                    if abs(y - (b[1] + b[3]) / 2) > 8: continue
                    by = [pt for pt in ends[i] if b[0] - 12 <= pt[0] <= b[0] + 4 or b[2] - 4 <= pt[0] <= b[2] + 12]
                    if by and loose_end(i, by[0]): gone.add(i); break
    # a note's frame (NOTE: ... in a box): a closed box round a taken-off note, with nothing left inside it
    for i, p in enumerate(pl):
        if i in gone or i in below or pen_key(p) == opk or is_filled(p) or len(p['items']) != 1 or p['items'][0][0] not in ('re', 'qu'): continue
        r = rects[i]
        if min(r[2] - r[0], r[3] - r[1]) < 8 or not any(_inside_frac(b, _grow(r, 1)) > 0.6 for b in drop_g.near(r)): continue
        inner = [k for k in range(len(pl)) if k != i and _inside_frac(rects[k], _grow(r, 0.5)) > 0.9]
        if inner and all(k in gone for k in inner): gone.add(i)
    # a detail drawn in its own frame beside the elevation (C502-A: CORBEL BRACKET DETAIL 'A', N.T.S.): a closed box,
    # small next to the box drawn, holding a note taken off that says DETAIL or N.T.S., and none of the building's
    # outline running into it. All of it goes, its dimensions and its own bracket drawn in the outline's pen too.
    # (the frame can reach past the box drawn, so it's looked for on the whole sheet)
    darea = area(dregion)
    tags = [b for t, b in drop_w if re.search(r'DETAIL|N\.?T\.?S\b', t)]
    for p in (drawings if tags else ()):
        if is_filled(p) or len(p['items']) != 1 or p['items'][0][0] not in ('re', 'qu'): continue
        fr = _drect(p, M); fw, fh = fr[2] - fr[0], fr[3] - fr[1]
        if min(fw, fh) < 40 or fw * fh > 0.3 * darea or inside(bx(p, 0)) < 0.5: continue
        if not any(_inside_frac(b, _grow(fr, 1)) > 0.6 for b in tags): continue
        inn = _grow(fr, -1)
        def crosses(i):          # an outline stroke from outside that runs into the frame: the building, not a detail
            if _inside_frac(rects[i], _grow(fr, 0.5)) > 0.9 or not touches(rects[i], fr, 0): return False
            return any(inn[0] < x < inn[2] and inn[1] < y < inn[3]
                       for q in polylines(pl[i]) for x, y in (tuple(pymupdf.Point(*v) * M) for v in q))
        if any(i in below_title for i in range(len(pl)) if _inside_frac(rects[i], fr) > 0.5): continue
        if any(crosses(i) for i, q in enumerate(pl) if pen_key(q) == opk): continue
        gone.update(i for i in range(len(pl)) if i not in below and _inside_frac(rects[i], _grow(fr, 0.5)) > 0.9)
    tips = _Grid([(pt[0], pt[1], pt[0], pt[1]) for i in gone if not is_filled(pl[i]) for pt in ends[i]])
    for i, p in enumerate(pl):
        if i in gone or i in below or not is_filled(p): continue
        r = rects[i]
        if max(r[2] - r[0], r[3] - r[1]) < 16 and any(_near(pt, r, 2.5) for pt in tips.near(_grow(r, 2.5))): gone.add(i)

    # (after the ticks are off) an extension line's end: a short stroke in a dimension's pen through a tick taken off, past the tick on both sides
    def tickish(q): w, h = q[2] - q[0], q[3] - q[1]; return 4 <= max(w, h) < 8 and min(w, h) >= 0.6 * max(w, h)   # a slash tick, not an arrowhead
    gone_ticks = _Grid([rects[k] for k in gone if is_filled(pl[k]) and tickish(rects[k]) and len(pl[k]['items']) >= 4])   # (an arrowhead: three sides)
    for i, p in enumerate(pl):
        if i in gone or i in below or pen_key(p) not in dim_pens or hatch(p) or i in attached: continue
        r = rects[i]; st = straight(p)
        if not st or max(r[2] - r[0], r[3] - r[1]) >= 12: continue
        for t in gone_ticks.near(r):
            if not touches(r, t, 0.3): continue
            c = ((t[0] + t[2]) / 2, (t[1] + t[3]) / 2)
            if st == 'h' and r[0] + 1.5 < c[0] < r[2] - 1.5 or st == 'v' and r[1] + 1.5 < c[1] < r[3] - 1.5:
                gone.add(i); break
    if text_lines:
        lettering = set()
        for i, r in enumerate(rects):
            if i in gone or (r[2] - r[0]) > 40: continue     # the underline stays (no letter is that wide)
            if any(_inside_frac(r, b) > 0.6 for b in text_boxes): lettering.add(i)
        D = page.derotation_matrix
        def centre(lns):
            bs = [b for ln in lns for _, b, _ in ln]
            c = pymupdf.Point((min(b[0] for b in bs) + max(b[2] for b in bs)) / 2, (min(b[1] for b in bs) + max(b[3] for b in bs)) / 2) * D
            return tx(c.x, c.y)
        def tidy(t):
            t = re.sub(r'\bA(?=TH\b)', '4', t.upper()); t = re.sub(r'\bO[PD][T1I]?\.?(?=\s|$)', 'OPT.', t)
            t = re.sub(r'EL[A-Z]?[VY]?AT[I1L]ON\b|[A-Z]EVAT[A-Z]?[O0][NM]\b', ' ELEVATION', t)     # also glued on: 'RISHTELEVATION', 'FRONTEMEVATON'
            t = re.split(r'\s*\(?\bTYP\b', t)[0]                 # '(TYP.)' starts a builder note that ran into the title
            t = re.sub(r'\bO[PD][T1I]?\.(?=\S)', 'OPT. ', t)          # 'OPT.RDCARGARAGE', 'ODT.WRD'
            toks = []
            t = re.sub(r'\b([A-Z]{6,})(\d)', r'\1 \2', t)          # words glued to a number: 'DROPGREATERTHAN3'
            t = re.sub(r'\b(\d)(CAR)', r'\1 \2', t)                 # and a number to a word: '4CARGARAGE'
            t = re.sub(r'\b(\d(?:ND|RD|TH))(?=[A-Z]{3})', r'\1 ', t)     # '4THCARGARAGE'
            for tok in t.split():
                if tok not in TITLE_VOCAB and len(tok) >= 3 and tok.isalpha():
                    parts = _split_words(tok)
                    if parts: toks += parts; continue
                    m = difflib.get_close_matches(tok, TITLE_VOCAB, n=1, cutoff=0.75 if len(tok) >= 4 else 0.66)
                    if not m and toks and toks[-1] == 'CAR': m = difflib.get_close_matches(tok, ['GARAGE', 'TANDEM'], n=1, cutoff=0.5)
                    if m: tok = m[0]
                toks.append(tok)
            for i in range(len(toks) - 1):                           # 'RD CAR' -> '3RD CAR' (the 3 was lost)
                o = re.fullmatch(r'[A-Z0-9]?(ND|RD|TH)', toks[i])
                if o and toks[i + 1] == 'CAR': toks[i] = {'ND': '2ND', 'RD': '3RD', 'TH': '4TH'}[o.group(1)]
            return re.sub(r'\s*[-–—]\s*$', ' -', ' '.join(toks)).strip()
        tl = [ln for ln in text_lines if ln not in scale_ln]
        if tl:
            X, Y = centre(tl); res.texts.append(Text('title', [(' '.join(w['text'] for _, _, w in ln).upper() if ln[0][2].get('typed')
                                                               else tidy(' '.join(t for t, _, _ in ln))) for ln in tl], X, Y))
        if scale_ln:
            raw = ' '.join(t for t, _, _ in scale_ln[0]).upper()
            m = re.search(r'([0-9IOL]{1,2}) ?/ ?([0-9IOL]{1,2})', raw)
            fx = lambda g: re.sub('[IL]', '1', g).replace('O', '0')
            frac = f'{fx(m.group(1))}/{fx(m.group(2))}' if m else '1/4'
            X, Y = centre(scale_ln[:1]); res.texts.append(Text('note', [f'SCALE: {frac}" = 1\'-0"'], X, Y))
        elif tl:
            # a scale line too small to read (American Legend: tiny lettering just under the title's underline):
            # its strokes go and the builder's scale is written in their place
            bs = [b for ln in tl for _, b, _ in ln]; hb = (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))
            h = max(b[3] - b[1] for b in bs)
            sc = [i for i, r in enumerate(rects) if i not in gone and i not in lettering and pen_key(pl[i]) != opk
                  and (r[3] - r[1]) <= 0.8 * h and (r[2] - r[0]) <= 2 * h and r[1] >= hb[3] and r[3] <= hb[3] + 2.5 * h
                  and r[0] >= hb[0] - 2 * h and r[2] <= hb[2] + 6 * h]
            if len(sc) >= 4 and max(rects[i][3] for i in sc) - min(rects[i][1] for i in sc) <= 0.8 * h:
                lettering |= set(sc)
                from fractions import Fraction
                k = round(K * 72); f = Fraction(12, k) if k else Fraction(1, 4)
                c = pymupdf.Point((min(rects[i][0] for i in sc) + max(rects[i][2] for i in sc)) / 2,
                                  (min(rects[i][1] for i in sc) + max(rects[i][3] for i in sc)) / 2) * page.derotation_matrix
                X, Y = tx(c.x, c.y); res.texts.append(Text('note', [f'SCALE: {f.numerator}/{f.denominator}" = 1\'-0"' if f < 1 else f'SCALE: {f}" = 1\'-0"'], X, Y))
        gone |= lettering
    gone |= cut - below                  # the lettering the box cuts through (read first: it can be the title's)

    for i, p in enumerate(pl):
        if i in gone: continue
        role = 'wall' if pen_key(p) == opk else 'misc'
        polys = _fill_outline(p) if is_filled(p) and pen_key(p) != 'fill #ffffff' else None
        if polys:             # a solid shape (the bold ground line): keep it filled
            for poly in polys: res.lines.append((role, [tx(*v) for v in poly], True))
            continue
        for q in polylines(p):
            res.lines.append((role, [tx(*v) for v in q], is_filled(p) and pen_key(p) != 'fill #ffffff' and len(q) > 2))
    res.original = [[tx(*v) for v in q] for i in gone for q in polylines(pl[i])]

    res.stats = dict(removed=len(gone), words=len(words), kind='elevation')
    return res


def _typed_title_lines(typed, M, Ybot):
    """The same, from typed text: the big ELEVATION line under the building, the title's other big lines
    above or below it ('MODERN RANCH' over 'FRONT ELEVATION - 'A''), and the scale line."""
    def box(w):
        r = pymupdf.Rect(w['bb']) * M; r.normalize(); return (r.x0, r.y0, r.x1, r.y1)
    items = [(w['n'].upper().strip(), box(w), w) for w in typed if not w['vert']]
    fs = lambda it: it[2].get('fsize') or (it[1][3] - it[1][1])
    heads = [it for it in items if re.search(r'\bELEV', it[0])]       # the title's line (its underline can be the outline pen, so not 'under Ybot')
    if not heads: return [], []
    head = max(heads, key=lambda it: (fs(it), it[1][1])); h = fs(head)
    lines = [head]
    for it in sorted(items, key=lambda z: abs(z[1][1] - head[1][1])):
        if it in lines or re.search(r'SCALE', it[0]) or re.fullmatch(r'[\d ]+', it[0]): continue
        gap = min(max(it[1][1] - l[1][3], l[1][1] - it[1][3]) for l in lines)
        if 0.8 * h <= fs(it) <= 1.25 * h and gap < 1.2 * (head[1][3] - head[1][1]) \
                and it[1][0] < head[1][2] + 2 * h and it[1][2] > head[1][0] - 2 * h:
            lines.append(it)
        if len(lines) == 3: break
    lines = [[it] for it in sorted(lines, key=lambda z: z[1][1])]
    scale = [it for it in items if re.search(r'SCALE', it[0]) and it[1][1] >= head[1][1] - h]
    scale_lines = [[min(scale, key=lambda z: abs(z[1][1] - head[1][3]))]] if scale else []
    return lines + scale_lines, scale_lines

def _title_lines(page, pl, M, dregion, Ybot, within=None, walls=None):
    """The title's lines and the scale line under the building, each [(text, display box, word)], read from
    a picture of just that band (big lettering reads best on its own, at a small size). within: the box the title
    must start in, when the band reaches past it. walls (display boxes of the outline): the title need only be
    below those over it, not below the whole building."""
    band = pymupdf.Rect(dregion[0], max(Ybot - 120, dregion[1]), dregion[2], dregion[3]) * page.derotation_matrix   # some of the house too: a thin strip reads badly
    band.normalize(); b = (band.x0, band.y0, band.x1, band.y1)
    ps = [p for p in pl if in_region(p, b)]
    if not ps: return [], []
    best = None
    for sc in (1.5, 2.0, 2.5):
        try: ws = ocr.merge_same_line(ocr._read_area(ps, b, page.rotation, sc))
        except Exception: continue
        ws = [w for w in ws if not w['vert']]
        def box(w):
            r = pymupdf.Rect(w['bb']) * M; r.normalize(); return (r.x0, r.y0, r.x1, r.y1)
        items = [(w['n'].upper().strip(), box(w), w) for w in ws]
        def below(r):
            if walls is None: return r[1] >= Ybot - 4
            over = [q[3] for q in walls if q[0] < r[2] and q[2] > r[0] and q[1] < r[1]]
            return r[1] >= (max(over) if over else Ybot) - 4
        heads = [it for it in items if re.search(r'ELEV|EVATION|LEVAT|EL[EA]?[VY]?AT[I1L]ON|[A-Z]EVAT[A-Z]?[O0][NM]\b', it[0]) and below(it[1])]
        if within: heads = [it for it in heads if within[0] <= it[1][0] < within[2] and it[1][3] <= within[3] + 2]
        if not heads: continue
        head = max(heads, key=lambda it: it[2]['score'])
        h = head[1][3] - head[1][1]
        def same_line(it, ref):
            c = ref[1]; r = it[1]
            return (min(r[3], c[3]) - max(r[1], c[1])) > 0.5 * min(r[3] - r[1], c[3] - c[1]) and 0.6 < (r[3] - r[1]) / max(c[3] - c[1], 1e-6) < 1.6
        lines = [sorted([it for it in items if same_line(it, head) and min(abs(it[1][0] - head[1][2]), abs(head[1][0] - it[1][2]), 0 if it is head else 1e9) < 4 * h] or [head], key=lambda z: z[1][0])]
        # a second title line of the same size just under it ('OPT. 4TH CAR GARAGE')
        for it in sorted(items, key=lambda z: z[1][1]):
            if any(it in ln for ln in lines) or re.search(r'SCALE|SCALF|5CALE', it[0]): continue
            gy = it[1][1] - lines[-1][0][1][3]
            if 0 <= gy < 1.0 * h and 0.7 < (it[1][3] - it[1][1]) / max(h, 1e-6) < 1.4 and it[1][0] < head[1][2] + 2 * h and it[1][2] > head[1][0] - 2 * h:
                # (a title beside the building: the labels out along the same line, FLOORLINE @ BASEMENT, aren't its)
                ln = sorted([v for v in items if same_line(v, it)], key=lambda z: z[1][0])
                if walls is not None:       # only the words running on from it, a space or two apart
                    k = ln.index(it); a = b = k
                    while a > 0 and ln[a][1][0] - ln[a - 1][1][2] < 2 * h: a -= 1
                    while b < len(ln) - 1 and ln[b + 1][1][0] - ln[b][1][2] < 2 * h: b += 1
                    ln = ln[a:b + 1]
                lines.append(ln)
            if len(lines) == 3: break
        scale = [it for it in items if re.search(r'SCALE|SCALF|5CALE', it[0]) and it[1][1] >= head[1][1]]
        scale_lines = [sorted([v for v in items if same_line(v, scale[0])], key=lambda z: z[1][0])] if scale else []
        score = sum(it[2]['score'] for ln in lines for it in ln) + (0.5 if scale else 0)
        if best is None or score > best[0]: best = (score, lines + scale_lines, scale_lines)
    return (best[1], best[2]) if best else ([], [])


def _fill_outline(p):
    """A filled path drawn as straight pieces, as closed outlines (a solid is often drawn as two triangles). None if it isn't one."""
    items = p.get('items') or []
    if len(items) < 2 or any(it[0] != 'l' for it in items): return None
    polys, cur = [], None
    for it in items:
        a, b = (it[1].x, it[1].y), (it[2].x, it[2].y)
        if cur and abs(a[0] - cur[-1][0]) < 0.01 and abs(a[1] - cur[-1][1]) < 0.01: cur.append(b)
        else:
            if cur: polys.append(cur)
            cur = [a, b]
    polys.append(cur)
    polys = [q for q in polys if len(q) > 3]
    return polys or None


def _untx(v, K, x0, y0):
    return (v[0] / K + x0, -v[1] / K + y0)


def looks_like_elevation(page, region, quick=False):
    """A quick read of the box's lower part: an elevation's title says ELEVATION (and plans don't).
    quick: typed titles only, no reading of drawn letters; None when there is no typed title to go by."""
    if not quick:
        pl = [p for p in page.get_drawings() if in_region(p, region)]
        if not pl: return False
    M = page.rotation_matrix
    d = _drect({'rect': pymupdf.Rect(region)}, M)
    # the bottom third of the box as you see it, back in page points
    band = pymupdf.Rect(d[0], d[1] + (d[3] - d[1]) * 0.66, d[2], d[3]) * page.derotation_matrix
    band.normalize(); b = (band.x0, band.y0, band.x1, band.y1)
    from .vec import page_text
    typed = ' '.join(t['text'].upper() for t in page_text(page, b))      # typed titles (Pulte): no reading needed
    if re.search(r'\bELEVATION\b|\bELEV\b', typed) and not re.search(r'\b(ELECTRICAL|LIGHTING|FLOOR) PLAN\b', typed): return True
    if quick: return False if typed.strip() else None
    ps = [p for p in pl if in_region(p, b)]
    if not ps: return False
    for sc in (1.5, 2.5, 1.0):        # (big lettering, C502-A's FRONT ELEVATION, reads right only small)
        try: words = ocr._read_area(ps, b, page.rotation, sc)
        except Exception: return False
        txt = ' '.join(w['n'].upper() for w in words)
        if re.search(r'ELEVAT|ELEV\b|EL[A-Z]?[VY]?AT[I1L]?[O0]N|LEVATI[O0]N|[A-Z]EVAT[A-Z]?[O0][NM]\b|ELEV[A-Z]TI[O0]N', txt): return True     # misreads too: ELEYATION, FRONTEMEVATON, ELEVXTION
    return False
