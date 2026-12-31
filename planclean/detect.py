"""Find builder symbols on a sheet by comparing against examples the user clicked once."""
from __future__ import annotations
import math, os
import numpy as np, cv2
from .vec import raster, polylines, draw_text

S = 6  # template resolution, px per point (matches Profile.TEMPLATE_SCALE)
SCAN_F = 3   # the whole-sheet search runs at 1/SCAN_F size first

def symbol_image(paths, region, texts=()):
    img = raster(paths, region, S)
    if texts: draw_text(img, region, S, texts)          # typed letters ('S' on a switch) count as part of the drawing
    img = img.astype(np.float32)
    return cv2.GaussianBlur(img, (0, 0), 1.2)

def symbol_paths(paths, role, tiny=frozenset()):
    """What a symbol can be drawn with: the electrical (and unsorted) pens, plus small solid dots whatever their
    pen (a pendant's black dot is often a fill the pens list calls a wall)."""
    from .vec import is_filled, pen_key, contours
    # a sheet lettered in filled outlines (Koelbel): its symbols' letters are fills too (a switch's S), whatever pen
    # the fill is listed as
    lettered = [p for p in paths if is_filled(p) and pen_key(p) != 'fill #ffffff' and len(p['items']) >= 6
                and 3 <= max(p['rect'].width, p['rect'].height) <= 12]
    if sum(len(contours(p)) >= 2 for p in lettered[:400]) < 5: lettered = []
    lettered = {id(p) for p in lettered}
    # tiny: ids of the tiny strokes a drawing is made of on a sheet drawn that way (Koelbel; hatch.drawn_in_strokes):
    # its letters (a switch's S) are symbols' too
    out = []
    for p in paths:
        r = p['rect']
        if is_filled(p) and (pen_key(p) == 'fill #ffffff' or max(r.width, r.height) > 20): continue   # a room's background or a wall's fill, never a symbol
        it = p['items']
        if len(it) == 1 and it[0][0] == 'l' and not is_filled(p) and not 1.5 <= abs(it[0][1] - it[0][2]) <= 24 \
                and id(p) not in tiny: continue   # a speck of a concrete or sand hatch, or a long line (a wall's edge): never a symbol
        if role(p) in ('electrical', 'misc', 'opening') or id(p) in lettered: out.append(p); continue
        if is_filled(p) and pen_key(p) != 'fill #ffffff' and 1.5 < r.width < 10 and abs(r.width - r.height) < 0.25 * r.width:
            out.append(p)
    return out

def _closed(p):
    it = p['items']
    if any(i[0] in ('re', 'qu') for i in it): return False      # a box in the path (a rectangle or quad): not a many-sided circle
    a, b = it[0][1], it[-1][-1]
    if not hasattr(a, 'x') or not hasattr(b, 'x'): return False
    return abs(a.x - b.x) + abs(a.y - b.y) < 0.2

def _ring_centre(p):
    """A many-sided circle stored in one line together with one of its tick marks (Pulte's disk light): its box
    isn't square. The centre is on the side where most corners sit one radius out; None if it isn't that."""
    r = p['rect']; d = min(r.width, r.height); R = d / 2
    V = np.array([(i[1].x, i[1].y) for i in p['items']] + [(p['items'][-1][2].x, p['items'][-1][2].y)], float)
    if r.width >= r.height: cands = [(r.x0 + R, (r.y0 + r.y1) / 2), (r.x1 - R, (r.y0 + r.y1) / 2)]
    else: cands = [((r.x0 + r.x1) / 2, r.y0 + R), ((r.x0 + r.x1) / 2, r.y1 - R)]
    best = None
    for cx, cy in cands:
        on = float((np.abs(np.hypot(V[:, 0] - cx, V[:, 1] - cy) - R) < max(0.4, 0.06 * R)).mean())
        if on >= 0.75 and (best is None or on > best[0]): best = (on, cx, cy)
    return None if best is None else (best[1], best[2])

def ring_centres(paths):
    """Centres of circles stored together with a tick mark (anchors() skips them: their box isn't square)."""
    out = []
    for p in paths:
        r = p['rect']; it = p['items']
        if sum(i[0] == 'l' for i in it) >= 16 and not any(i[0] == 'c' for i in it) and 3 < min(r.width, r.height) < 20 \
                and abs(r.width - r.height) >= 0.4 and max(r.width, r.height) < 1.8 * min(r.width, r.height):
            c = _ring_centre(p)
            if c is not None: out.append(c)
    return out

# drawn any way round on the sheet: an exhaust fan's shaded quarters (American Legend) sit either way across, so its
# picture is tried turned as well, whichever way round it was taught
TURN_FREE = ('exhaust_fan',)

def turns(ex, sheet_turned=False):
    """sheet_turned: on a sheet drawn sideways and turned upright (Koelbel) the lettering runs either way, and so do the
    letters on a detector."""
    return [0, 1, 2, 3] if ex.cls in TURN_FREE or (sheet_turned and ex.cls in ('smoke', 'co_smoke')) else ex.rotations

# a switch on a wall run at 45 degrees (a closet's cut corner) is drawn turned that way too: its S is tried on the
# slant as well, every 5 degrees (a fireplace's or a bay's angled wall needn't be at 45: Opt. Fireplace, 55).
# A slanted match must be a clear one, as a slanted picture fits more of a sheet's odd strokes.
DIAGONAL = ('switch', 'dimmer')
DIAGONAL_MIN = 0.8

SLANTS = [a for a in range(5, 360, 5) if a % 90]

def turn45(t, n):
    """The picture turned n x 45 degrees about its centre, the same size (its corners are blank paper anyway)."""
    h, w = t.shape
    R = cv2.getRotationMatrix2D(((w - 1) / 2, (h - 1) / 2), 45 * n, 1.0)
    return np.ascontiguousarray(cv2.warpAffine(t, R, (w, h), flags=cv2.INTER_LINEAR, borderValue=0))

def match_at_points(img, region, examples, points, threshold=0.8, search=2.0):
    """The best example match centred near each point (only matches of at least the threshold)."""
    out = []
    T = [(ex, np.ascontiguousarray(np.rot90(ex.image(), k))) for ex in distinct(examples) if float(ex.image().std()) >= 1.0
         for k in turns(ex)]
    for ax, ay in points:
        best = None
        for ex, t in T:
            m = max(ex.half, getattr(ex, 'half_y', 0) or ex.half) + search
            x0 = int(round((ax - m - region[0]) * S)); y0 = int(round((ay - m - region[1]) * S)); n = int(round(2 * m * S))
            if x0 < 0 or y0 < 0: continue
            win = img[y0:y0 + n, x0:x0 + n]
            if win.shape[0] < t.shape[0] or win.shape[1] < t.shape[1]: continue
            _, mx, _, loc = cv2.minMaxLoc(cv2.matchTemplate(win, t, cv2.TM_CCOEFF_NORMED))
            if mx >= max(threshold, ex.threshold) and (best is None or mx > best['score']):
                best = dict(cls=ex.cls, score=float(mx), x=region[0] + (x0 + loc[0] + t.shape[1] / 2) / S,
                            y=region[1] + (y0 + loc[1] + t.shape[0] / 2) / S, hw=t.shape[1] / 2 / S, hh=t.shape[0] / 2 / S, scores={})
        if best: out.append(best)
    return out

def anchors(paths, tiny=frozenset(), boxes=None):
    """Candidate symbol centres: small circles, and compact glyph-like stroke groups. boxes: stroke_glyph_boxes, where
    they're known already."""
    out = []
    for p in paths:
        r = p['rect']
        ncurve = sum(i[0] == 'c' for i in p['items'])
        # a circle: four or more curves, or (in some CAD exports) a many-sided polygon
        nline = sum(i[0] == 'l' for i in p['items'])
        roundish = ncurve >= 4 or (nline >= 12 and _closed(p))
        if roundish and 3 < r.width < 20 and abs(r.width - r.height) < 0.4:
            out.append(('circle', (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))
        elif roundish and p.get('fill') is not None and 1.5 < r.width <= 3 and abs(r.width - r.height) < 0.4:
            out.append(('circle', (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))     # a small solid dot (a pendant)
        elif len(p['items']) >= 4 and max(r.width, r.height) < 8 and min(r.width, r.height) > 2.5:
            out.append(('glyph', (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))
    # a sheet drawn in tiny strokes (Koelbel): a switch's S, a can's circle is a run of them joined end to end
    if boxes is None: boxes = stroke_glyph_boxes(paths, tiny)
    out += [('glyph', (x0 + x1) / 2, (y0 + y1) / 2) for x0, y0, x1, y1 in boxes]
    return out

def on_strokes(anc, paths, least=8, reach=5.0):
    """On a sheet drawn in tiny strokes: the candidates that sit on a run of strokes joined end to end, as every symbol
    there does (an outlet's ring is 13 or more). The hatch's dots are a few strokes each: a clump of them is no
    symbol, and on a hatched floor they are most of the candidates."""
    from .hatch import speck_groups
    sp = [p for p in paths if p['type'] == 's' and len(p['items']) == 1 and p['items'][0][0] == 'l'
          and max(p['rect'].width, p['rect'].height) < 4]
    R = np.array([(min(sp[i]['rect'].x0 for i in g), min(sp[i]['rect'].y0 for i in g), max(sp[i]['rect'].x1 for i in g),
                   max(sp[i]['rect'].y1 for i in g)) for g in (speck_groups(sp) if sp else []) if len(g) >= least], float).reshape(-1, 4)
    return [a for a in anc if a[0] == 'circle' or ((R[:, 0] <= a[1] + reach) & (R[:, 2] >= a[1] - reach)
                                                   & (R[:, 1] <= a[2] + reach) & (R[:, 3] >= a[2] - reach)).any()]

def stroke_glyphs(paths, tiny):
    """On a sheet drawn in tiny strokes: each letter-sized run of them (a switch's S, a can's circle), as
    (centre x, centre y, half its size)."""
    return [((x0 + x1) / 2, (y0 + y1) / 2, max(x1 - x0, y1 - y0) / 2) for x0, y0, x1, y1 in stroke_glyph_boxes(paths, tiny)]

def stroke_runs(paths, tiny):
    """Each run of tiny strokes joined end to end, as a box (x0, y0, x1, y1), when it's 8 strokes or more."""
    from .hatch import speck_groups
    sp = [p for p in paths if id(p) in tiny]
    return [(min(sp[i]['rect'].x0 for i in g), min(sp[i]['rect'].y0 for i in g), max(sp[i]['rect'].x1 for i in g),
             max(sp[i]['rect'].y1 for i in g)) for g in (speck_groups(sp) if sp else []) if len(g) >= 8]

def letter_runs(boxes, G=4.0, most=12):
    """A letter's strokes come in runs that don't meet (an S's two bowls, a few points apart): runs [x0, y0, x1, y1,
    strokes] stacked that close are one, while it stays letter-sized. Top to bottom, each with the first of the 40 before
    it that it goes with, over and over until none do."""
    def one(a, b):
        """The two as one run, or None. (min and max written out: a hatched sheet has tens of thousands of runs)"""
        a0, a1, a2, a3, an = a; b0, b1, b2, b3, bn = b; aw = a2 - a0; ah = a3 - a1; bw = b2 - b0; bh = b3 - b1
        # (two runs each a whole letter already, an S beside an S in a gang, stay two)
        if (bw if bw > bh else bh) >= 7.5 and (aw if aw > ah else ah) >= 7.5: return None
        lo = a0 if a0 > b0 else b0; hi = a2 if a2 < b2 else b2; ov = hi - lo      # stacked one over the other
        lo = a1 if a1 > b1 else b1; hi = a3 if a3 < b3 else b3; oh = hi - lo      # or side by side
        if not ((ov >= 0.5 * (aw if aw < bw else bw) and a1 - G <= b3 and b1 - G <= a3) or
                (oh >= 0.5 * (ah if ah < bh else bh) and a0 - G <= b2 and b0 - G <= a2)): return None
        u = [a0 if a0 < b0 else b0, a1 if a1 < b1 else b1, a2 if a2 > b2 else b2, a3 if a3 > b3 else b3, an + bn]
        return u if max(u[2] - u[0], u[3] - u[1]) < most else None
    def pairs(X, reach):
        """Those that might go together, no more than reach places apart: {place: places before it}."""
        out = {}; w, h = X[:, 2] - X[:, 0], X[:, 3] - X[:, 1]; left = X[:, 0]
        for s in range(1, min(reach, len(X) - 1) + 1):
            i = np.flatnonzero(np.abs(left[s:] - left[:-s]) < most); j = i + s
            o = np.minimum(X[i, 2:4], X[j, 2:4]) - np.maximum(X[i, :2], X[j, :2]) + 1e-6
            ok = ((o[:, 0] >= 0.5 * np.minimum(w[i], w[j])) & (o[:, 1] >= -G)) | ((o[:, 1] >= 0.5 * np.minimum(h[i], h[j])) & (o[:, 0] >= -G))
            for u, v in zip(i[ok].tolist(), j[ok].tolist()): out.setdefault(v, []).append(u)
        return out
    boxes = sorted(boxes, key=lambda b: b[1]); done = len(boxes) < 2
    while not done:
        done = True; out = []; came = []; at = {}; grown = []; reach = 100
        mates = pairs(np.array(boxes, float), reach)
        for r, b in enumerate(boxes):
            late = max(0, len(out) - 40)
            if grown: grown = [n for n in grown if n >= late]
            if out and r - came[late] > reach: look = range(late, len(out))
            elif r in mates: look = sorted({n for n in (at.get(u, -1) for u in mates[r]) if n >= late} | set(grown))
            else: look = sorted(set(grown)) if grown else ()
            for n in look:
                u = one(out[n], b)
                if u is not None: out[n][:] = u; grown.append(n); done = False; break
            else: at[r] = len(out); came.append(r); out.append(b)
        boxes = sorted(out, key=lambda b: b[1])
    return boxes

def stroke_glyph_boxes(paths, tiny):
    """The same runs as boxes (x0, y0, x1, y1): a switch's S lies along its stem, square to its wall."""
    from .hatch import speck_groups
    sp = [p for p in paths if id(p) in tiny]
    boxes = []
    for g in speck_groups(sp) if sp else []:
        boxes.append([min(sp[i]['rect'].x0 for i in g), min(sp[i]['rect'].y0 for i in g),
                      max(sp[i]['rect'].x1 for i in g), max(sp[i]['rect'].y1 for i in g), len(g)])
    return [(x0, y0, x1, y1) for x0, y0, x1, y1, n in letter_runs(boxes)
            if n >= 4 and 2.5 < max(x1 - x0, y1 - y0) < 12.5]      # (an exhaust fan's inner curve: just over 12)

def nearest_anchor(anc, x, y, maxd=8):
    best = None
    for k, ax, ay in anc:
        d = np.hypot(ax - x, ay - y)
        if d < maxd and (best is None or d < best[0]): best = (d, k, ax, ay)
    return best

def cut_template(img, region, cx, cy, half, half_y=None):
    hy = half_y or half
    x0 = int(round((cx - half - region[0]) * S)); y0 = int(round((cy - hy - region[1]) * S))
    n = int(round(2 * half * S)); ny = int(round(2 * hy * S))
    out = np.zeros((ny, n), dtype=img.dtype)         # stays the full size and centred, even at the edge of the box
    sx0, sy0 = max(0, x0), max(0, y0); sx1, sy1 = min(img.shape[1], x0 + n), min(img.shape[0], y0 + ny)
    if sx1 > sx0 and sy1 > sy0: out[sy0 - y0:sy1 - y0, sx0 - x0:sx1 - x0] = img[sy0:sy1, sx0:sx1]
    return out

def similar(a, b):
    """How alike two symbol pictures are (-1..1), whatever their sizes."""
    if a.shape != b.shape: a = cv2.resize(a, (b.shape[1], b.shape[0]), interpolation=cv2.INTER_AREA)
    a = a.astype(np.float32).ravel(); b = b.astype(np.float32).ravel()
    a = a - a.mean(); b = b - b.mean(); d = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(a @ b) / d if d > 0 else 0.0

def distinct(examples, same=0.92):
    """The examples less near-copies of one another (the review learns many alike: matching each again is
    slow and finds nothing new). Taught ones are kept over learned ones."""
    keep = []
    for ex in sorted(examples, key=lambda e: bool(getattr(e, 'learned', False))):
        try: im = ex.image()
        except Exception: keep.append((ex, None)); continue
        dup = False
        for k, kim in keep:
            if kim is not None and k.cls == ex.cls and k.kind == ex.kind and set(ex.rotations) <= set(k.rotations) and \
                    abs(k.threshold - ex.threshold) < 0.05 and similar(im, kim) >= same:
                dup = True; break
        if not dup: keep.append((ex, im))
    return [e for e, _ in keep]

def score_at(img, region, examples, cls, x, y, search=0.6, scan=False, turned=False):
    """The best match of a type's examples right at a spot (barely moved): (score, x, y, hw, hh) or None."""
    best = None
    for ex in distinct([e for e in examples if e.cls == cls and (scan or e.kind != 'scan')]):
        t0 = ex.image()
        if float(t0.std()) < 1.0: continue
        for k in ((0, 1, 2, 3) if turned else turns(ex)):       # (turned: on a sheet saved on its side they lie that way too)
            t = np.ascontiguousarray(np.rot90(t0, k))
            hx, hy = t.shape[1] / 2 / S, t.shape[0] / 2 / S
            x0 = int(round((x - hx - search - region[0]) * S)); y0 = int(round((y - hy - search - region[1]) * S))
            if x0 < 0 or y0 < 0: continue
            win = img[y0:y0 + t.shape[0] + int(2 * search * S) + 1, x0:x0 + t.shape[1] + int(2 * search * S) + 1]
            if win.shape[0] < t.shape[0] or win.shape[1] < t.shape[1]: continue
            _, mx, _, loc = cv2.minMaxLoc(cv2.matchTemplate(win, t, cv2.TM_CCOEFF_NORMED))
            if best is None or mx > best[0]:
                best = (float(mx), region[0] + (x0 + loc[0]) / S + hx, region[1] + (y0 + loc[1]) / S + hy, hx, hy)
    return best

def gang_ends(img, region, examples, anc, hits, floor=0.3):
    """A gang of switches (S's side by side a few points apart, each on its own stem) whose end S is crossed by
    other lines (a revision triangle, a wire) matches less well and its match slides onto the S beside it: look
    for it right where the gang's spacing puts it, on a letter found there."""
    sw = [h for h in hits if h['cls'] in ('switch', 'dimmer')]
    glyphs = [(x, y) for k, x, y in anc if k == 'glyph']
    add = []
    for a in sw:
        for b in sw:
            if b is a: continue
            dx, dy = b['x'] - a['x'], b['y'] - a['y']; d = math.hypot(dx, dy)
            if not (4.0 <= d <= 11.0) or min(abs(dx), abs(dy)) > 1.0: continue       # side by side, square to the sheet
            px, py = a['x'] - dx, a['y'] - dy                                      # the next one past a, away from b
            if any(math.hypot(h['x'] - px, h['y'] - py) < 0.6 * d for h in hits + add): continue
            g = [(gx, gy) for gx, gy in glyphs if math.hypot(gx - px, gy - py) <= 0.45 * d]
            if not g: continue
            px, py = min(g, key=lambda q: math.hypot(q[0] - px, q[1] - py))         # (a gang's spacing isn't exact)
            if math.hypot(px - a['x'], py - a['y']) < 4.0: continue
            if abs((px - a['x']) * dy - (py - a['y']) * dx) / d > 1.2: continue      # in line with the gang
            m = score_at(img, region, examples, a['cls'], px, py)
            if m and m[0] >= floor and math.hypot(m[1] - px, m[2] - py) <= 1.0:
                add.append(dict(cls=a['cls'], score=m[0], x=m[1], y=m[2], hw=m[3], hh=m[4], scores={a['cls']: round(m[0], 3)}))
    return add

def segment_rings(paths, tiny=frozenset(), z=1.0):
    """Circles drawn as a ring of short straight strokes end to end (Koelbel's lights and outlets: each side its
    own path): (x, y, r) of each. z: the sizes looked for, times this."""
    from collections import defaultdict
    segs = []
    for p in paths:
        it = p['items']
        if p['type'] != 's' or len(it) != 1 or it[0][0] != 'l' or id(p) in tiny: continue
        a, b = it[0][1], it[0][2]
        if 0.6 * z <= math.hypot(b.x - a.x, b.y - a.y) <= 4.5 * z: segs.append(((a.x, a.y), (b.x, b.y)))
    key = lambda q: (round(q[0] * 4), round(q[1] * 4))
    at = defaultdict(list)
    for k, (a, b) in enumerate(segs):
        at[key(a)].append(k); at[key(b)].append(k)
    seen, out = set(), []
    for k in range(len(segs)):
        if k in seen: continue
        comp, todo = {k}, [k]
        while todo and len(comp) <= 160:
            j = todo.pop()
            for q in segs[j]:
                for i in at[key(q)]:
                    if i not in comp: comp.add(i); todo.append(i)
        seen |= comp
        whole = set(comp)
        # (a light's ticks stick out of its ring: trim strokes with a loose end until only the loop is left)
        cut = set()
        while True:
            deg = defaultdict(int)
            for j in comp:
                for q in segs[j]: deg[key(q)] += 1
            spur = {j for j in comp if any(deg[key(q)] == 1 for q in segs[j])}
            if not spur: break
            comp -= spur; cut |= spur
        found = None
        if 8 <= len(comp) <= 32 and all(v == 2 for v in deg.values()):    # a closed loop, nothing branching off
            xs = [q[0] for j in comp for q in segs[j]]; ys = [q[1] for j in comp for q in segs[j]]
            w, h = max(xs) - min(xs), max(ys) - min(ys)
            if 5 * z <= w <= 16 * z and abs(w - h) <= 0.12 * w: found = ((max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2, w / 2)
        if not found and 8 <= len(whole) <= 160:
            # a ring with more drawn onto it (a wall pack's bar, hatched, meets it at the bottom): the strokes that
            # are chords of one circle, going all the way round
            found = _chord_ring([segs[j] for j in whole])
            if found:
                cx, cy, r = found
                cut = {j for j in whole if not all(abs(math.hypot(q[0] - cx, q[1] - cy) - r) <= 0.4 for q in segs[j])}
        if found:
            cx, cy, r = found
            # its ticks: strokes straight out from the ring, pointing at its centre
            ticks = 0
            for j in cut:
                (ax, ay), (bx, by) = segs[j]
                da, db = math.hypot(ax - cx, ay - cy), math.hypot(bx - cx, by - cy)
                (nx, ny), (fx, fy) = ((ax, ay), (bx, by)) if da < db else ((bx, by), (ax, ay))
                L = math.hypot(fx - nx, fy - ny)
                if abs(min(da, db) - r) <= 1.0 and L > 0 and ((fx - nx) * (nx - cx) + (fy - ny) * (ny - cy)) / (L * min(da, db)) > 0.94: ticks += 1
            out.append((cx, cy, r, ticks))
    return out

def _chord_ring(segs):
    """(x, y, r) of a circle eight or more of these strokes are chords of, all the way round, or None."""
    from collections import Counter
    bis = []
    for (ax, ay), (bx, by) in segs:
        L = math.hypot(bx - ax, by - ay)
        if L >= 0.8: bis.append(((ax + bx) / 2, (ay + by) / 2, -(by - ay) / L, (bx - ax) / L))
    votes = Counter()
    for i in range(len(bis)):
        mx, my, ux, uy = bis[i]
        for j in range(i + 1, len(bis)):
            nx, ny, vx, vy = bis[j]
            d = ux * vy - uy * vx
            if abs(d) < 0.3: continue
            t = ((nx - mx) * vy - (ny - my) * vx) / d
            votes[(round(mx + t * ux), round(my + t * uy))] += 1
    near = Counter({(gx, gy): sum(votes.get((gx + i, gy + j), 0) for i in (-1, 0, 1) for j in (-1, 0, 1)) for gx, gy in votes})
    for (gx, gy), n in near.most_common(12):
        if n < 20: break
        cx, cy = float(gx), float(gy)
        ds = sorted(math.hypot(q[0] - cx, q[1] - cy) for sg in segs for q in sg)
        best = None
        for r in ds:
            if not 2.5 <= r <= 8: continue
            on = [sg for sg in segs if all(abs(math.hypot(q[0] - cx, q[1] - cy) - r) <= 0.5 for q in sg)]
            if best is None or len(on) > len(best[1]): best = (r, on)
        if not best or len(best[1]) < 8: continue
        on, r = best[1], best[0]
        # fit the circle to its points, then keep the strokes on it (not a bar's strokes along one side) and fit again
        for tol in (0.7, 0.45):
            pts = list({(round(q[0], 1), round(q[1], 1)) for sg in on for q in sg})
            if len(pts) < 8: break
            A = np.array([[x, y, 1.0] for x, y in pts]); bb = np.array([-(x * x + y * y) for x, y in pts])
            D, E, F = np.linalg.lstsq(A, bb, rcond=None)[0]
            cx, cy = -D / 2, -E / 2; r = math.sqrt(max(cx * cx + cy * cy - F, 0))
            on = [sg for sg in segs if all(abs(math.hypot(q[0] - cx, q[1] - cy) - r) <= tol for q in sg)]
        if len(on) < 8: continue
        pts = [q for sg in on for q in sg]
        bins = {int((math.degrees(math.atan2(q[1] - cy, q[0] - cx)) + 360) % 360 // 30) for q in pts}
        if len(bins) >= 11 and 2.5 <= r <= 8: return float(cx), float(cy), float(r)
    return None

def dashed_rings(paths):
    """Circles drawn dashed, each dash its own short bent stroke (American Legend's outlets under a counter: the
    disposal's and the dishwasher's in the sink cabinet): (x, y, r) of each."""
    arcs = []
    for p in paths:
        it = p['items']
        if p['type'] != 's' or len(it) < 3 or any(i[0] != 'l' for i in it): continue
        r_ = p['rect']
        if max(r_.width, r_.height) > 6.5: continue
        pts = [it[0][1]] + [i[2] for i in it]
        (ax, ay), (bx, by), (cx_, cy_) = [(q.x, q.y) for q in (pts[0], pts[len(pts) // 2], pts[-1])]
        d = 2 * (ax * (by - cy_) + bx * (cy_ - ay) + cx_ * (ay - by))
        if abs(d) < 1e-6: continue
        ux = ((ax * ax + ay * ay) * (by - cy_) + (bx * bx + by * by) * (cy_ - ay) + (cx_ * cx_ + cy_ * cy_) * (ay - by)) / d
        uy = ((ax * ax + ay * ay) * (cx_ - bx) + (bx * bx + by * by) * (ax - cx_) + (cx_ * cx_ + cy_ * cy_) * (bx - ax)) / d
        r = math.hypot(ax - ux, ay - uy)
        if 3.5 <= r <= 7.0 and all(abs(math.hypot(q.x - ux, q.y - uy) - r) <= 0.4 for q in pts): arcs.append((ux, uy, r))
    out = []
    for x, y, r in arcs:
        near = [(u, v, w) for u, v, w in arcs if math.hypot(u - x, v - y) <= 1.0 and abs(w - r) <= 0.5]
        if len(near) >= 4 and not any(math.hypot(o[0] - x, o[1] - y) <= 2 for o in out):
            out.append((sum(n[0] for n in near) / len(near), sum(n[1] for n in near) / len(near), sum(n[2] for n in near) / len(near)))
    return out

def ring_symbols(img, region, examples, rings, hits, classes):
    """At a drawn ring nothing was found at, the best of these types that still matches well enough there."""
    add = []
    for x, y, r, ticks in rings:
        if ticks >= 4:      # a switch's S found on a ticked light's ring (the wall pack's tick and edge read as an S): the light
            on = [h for h in hits if h['cls'] in ('switch', 'dimmer') and math.hypot(h['x'] - x, h['y'] - y) < r + 2]
            if on and len(on) == len([h for h in hits if math.hypot(h['x'] - x, h['y'] - y) < r + 2]):
                hits[:] = [h for h in hits if not any(h is o for o in on)]
        if any(math.hypot(h['x'] - x, h['y'] - y) < r + 2 for h in hits + add): continue
        if ticks >= 4:          # a ring with four ticks round it is a light (on a wall, a wall light), whatever its size
            add.append(dict(cls='ceiling_light', score=0.8, x=x, y=y, hw=r + 3, hh=r + 3, scores={})); continue
        best = None
        for c in classes:
            thr = min([e.threshold for e in examples if e.cls == c] or [1.0])
            m = score_at(img, region, examples, c, x, y, search=1.5, scan=True)
            if m and m[0] >= thr and math.hypot(m[1] - x, m[2] - y) <= 2.5 and (best is None or m[0] > best[0]): best = m + (c,)
        if best:
            add.append(dict(cls=best[5], score=best[0], x=x, y=y, hw=best[3], hh=best[4], scores={best[5]: round(best[0], 3)}))
    return add

def look_alike(exs, floor=0.5):
    """The pictures of one type that look like one taught for it. A picture saved from the review is often a poor
    cut (the tail of an S, an arrowhead, the 3 beside it) that a loose look matches to any curve; where the type has
    taught pictures, a saved one counts only if its middle is found in one of them."""
    taught = [e.image() for e in exs if not e.learned]
    if not taught: return exs
    out = []
    for e in exs:
        if not e.learned: out.append(e); continue
        k = _alike.get(e.id)
        if k is None:
            t = e.image(); h, w = t.shape; c = t[h // 8:h - h // 8, w // 8:w - w // 8]
            k = 0.0
            for u in taught:
                if u.shape[0] < c.shape[0] or u.shape[1] < c.shape[1]: continue
                if float(c.std()) < 1.0 or float(u.std()) < 1.0: continue
                k = max(k, cv2.minMaxLoc(cv2.matchTemplate(u, c, cv2.TM_CCOEFF_NORMED))[1])
            _alike[e.id] = k
        if k >= floor: out.append(e)
    return out
_alike = {}

def wired_letters(img, region, examples, anc, hits, paths, floor=0.44):
    """A switch's S crossed by a wire or a label matches less well. One that a wire runs right up to (a solid wire's
    loose end at the letter) is a switch when it still looks like one."""
    from collections import Counter
    sw = look_alike([e for e in examples if e.cls == 'switch'])
    if not sw: return []
    ends = Counter()
    for p in paths:
        if p['type'] != 's' or (p.get('width') or 0) < 0.3: continue
        it = [i for i in p['items'] if i[0] in ('l', 'c')]
        if not it: continue
        for q in (it[0][1], it[-1][-1]): ends[(round(q.x, 1), round(q.y, 1))] += 1
    free = [k for k, n in ends.items() if n == 1]
    if not free: return []
    F = np.array(free)
    add = []
    for k, x, y in anc:
        if k != 'glyph' or any(math.hypot(h['x'] - x, h['y'] - y) < 6 for h in hits + add): continue
        if not (np.hypot(F[:, 0] - x, F[:, 1] - y) <= 6.5).any(): continue
        m = score_at(img, region, sw, "switch", x, y, search=2.5)
        if m and m[0] >= floor:
            add.append(dict(cls='switch', score=m[0], x=m[1], y=m[2], hw=m[3], hh=m[4], scores={'switch': round(m[0], 3)}))
    return add

def classify(img, region, examples, anc, search=2.0, wall_bias=('wall_light', 'ceiling_light', 0.06), weak=0.0, weak_cls=(), glyph_reach=0.0):
    """Return detections: dicts with cls, score, x, y (page pts), per-class scores.
    weak: at a circle or glyph, a weak_cls match this far under its threshold is returned too, marked 'weak'
    (a cluttered outlet: its GFI label can vouch for it)."""
    T = []; taught = {e.cls for e in examples if not e.learned}
    for ex in distinct(examples):
        t = ex.image()
        if float(t.std()) < 1.0: continue               # a blank picture (taught where nothing was drawn): it would match anything
        for k in turns(ex, bool(glyph_reach)):
            T.append((ex, k, np.ascontiguousarray(np.rot90(t, k))))
        # (at a slant, only the pictures taught for it: each is tried at every few degrees, and one saved from the
        # review, square to its wall, adds nothing there but time)
        if ex.kind == 'glyph' and ex.cls in DIAGONAL and not (ex.learned and ex.cls in taught):
            for a in SLANTS: T.append((ex, a / 90, turn45(t, a / 45)))
    # each picture at half and quarter size too: a quick look first, and the full one only where it might fit. (Only
    # scores over 0.4 count for anything. On three builders' plans, every picture over 0.4 at full size was over 0.36
    # at half size and 0.31 at quarter size.)
    def less(t, f):
        if min(t.shape) < 4 * f: return None
        h = cv2.resize(t, (t.shape[1] // f, t.shape[0] // f), interpolation=cv2.INTER_AREA)
        return h if float(h.std()) >= 0.5 else None
    def margin_of(ex):
        m = max(ex.half, getattr(ex, 'half_y', 0) or ex.half) + search      # turned, a tall box is a wide one
        return m + (glyph_reach if ex.kind == 'glyph' else 0.0)     # a letter of tiny strokes is often found by one of its parts (an S's bowl)
    TH = [less(t, 2) for _, _, t in T]; TM = [margin_of(ex) for ex, _, _ in T]
    # a letter looked for well around its anchor (glyph_reach) has many places to try: at quarter size all the pictures
    # of one size go together, every place in the window against every picture in one multiplication of two small tables
    banks = {}; small = set()
    for i, (ex, k, t) in enumerate(T):
        q = less(t, 4) if ex.kind == 'glyph' and glyph_reach and TH[i] is not None else None
        if q is not None: banks.setdefault((ex.kind, TM[i], q.shape), []).append((i, q)); small.add(i)
    for key, qs in banks.items():
        B = np.stack([q.astype(np.float32).ravel() for _, q in qs], axis=1); B -= B.mean(axis=0)
        banks[key] = ([i for i, _ in qs], B / np.linalg.norm(B, axis=0))
    def quick():
        """For each anchor: the pictures that might fit there, and where in its window (quarter size: y0, y1, x0, x1).
        The anchors go together too, some at a time."""
        out = [{} for _ in anc]; seen = {}
        for (kd, m, (h_, w_)), (ids, B) in banks.items():
            groups = {}
            for n_a, (kind, ax, ay) in enumerate(a[:3] for a in anc):
                if kd != kind: continue
                q = seen.get((n_a, m))
                if q is None:
                    x0 = int(round((ax - m - region[0]) * S)); y0 = int(round((ay - m - region[1]) * S)); n = int(round(2 * m * S))
                    win = img[y0:y0 + n, x0:x0 + n] if x0 >= 0 and y0 >= 0 else img[:0]
                    q = seen[(n_a, m)] = cv2.resize(win, (win.shape[1] // 4, win.shape[0] // 4), interpolation=cv2.INTER_AREA).astype(np.float32) \
                        if min(win.shape) >= 16 else win
                if min(q.shape) < 4: continue
                if q.shape[0] < h_ or q.shape[1] < w_: out[n_a].update((i, None) for i in ids); continue
                groups.setdefault(q.shape, []).append((n_a, q))
            for (H, W), qs in groups.items():
                ny, nx = H - h_ + 1, W - w_ + 1; step = max(1, 4_000_000 // (ny * nx * h_ * w_))
                for s in range(0, len(qs), step):
                    some = qs[s:s + step]; c = len(some)
                    P = np.lib.stride_tricks.sliding_window_view(np.stack([q for _, q in some]), (h_, w_), axis=(1, 2)).reshape(c * ny * nx, h_ * w_)
                    d = np.sqrt(np.maximum(np.einsum('ij,ij->i', P, P) - P.sum(axis=1) ** 2 / (h_ * w_), 0))
                    on = d > 0.5 * math.sqrt(h_ * w_)                    # (not blank paper)
                    R = (P @ B) * np.where(on, 1 / np.maximum(d, 1e-6), 0).astype(np.float32)[:, None]     # (B's columns add up to nothing: no need to take P's mean off)
                    R = R.reshape(c, ny * nx, -1); top = R.max(axis=1)
                    ci, ji = np.nonzero(top >= 0.27)
                    if not len(ci): continue
                    near = (R.transpose(0, 2, 1)[ci, ji] >= top[ci, ji][:, None] - 0.12).reshape(len(ci), ny, nx)
                    rows, cols = near.any(axis=2), near.any(axis=1)
                    box = np.stack([rows.argmax(1), ny - 1 - rows[:, ::-1].argmax(1), cols.argmax(1), nx - 1 - cols[:, ::-1].argmax(1)], axis=1).tolist()
                    for u, j, b in zip(ci.tolist(), ji.tolist(), box): out[some[u][0]][ids[j]] = tuple(b)
        return out
    def part_of(win, t, box, f):
        """The part of a window a picture was seen in at the size before (f times smaller), and its corner."""
        a, b = max(0, f * box[0] - f), max(0, f * box[2] - f)
        w = win[a:f * box[1] + 2 * f + t.shape[0], b:f * box[3] + 2 * f + t.shape[1]]
        return (w, a, b) if w.shape[0] >= t.shape[0] and w.shape[1] >= t.shape[1] else (win, 0, 0)
    found = []; gang_slant = []
    def match_at(ax, ay, kind, might):
        best = None; per = {}; soft = None; slant = None; halves = {}
        for i, (ex, k, t) in enumerate(T):
            if ex.kind != kind or (i in small and i not in might): continue
            m = TM[i]; th = TH[i]
            x0 = int(round((ax - m - region[0]) * S)); y0 = int(round((ay - m - region[1]) * S)); n = int(round(2 * m * S))
            if x0 < 0 or y0 < 0: continue
            win = img[y0:y0 + n, x0:x0 + n]
            if win.shape[0] < t.shape[0] or win.shape[1] < t.shape[1]: continue
            if th is not None:
                wh = halves.get((x0, y0, n))
                if wh is None: wh = halves[(x0, y0, n)] = cv2.resize(win, (win.shape[1] // 2, win.shape[0] // 2), interpolation=cv2.INTER_AREA)
                if wh.shape[0] >= th.shape[0] and wh.shape[1] >= th.shape[1]:
                    a = b = 0
                    if might.get(i): wh, a, b = part_of(wh, th, might[i], 2)
                    r_ = cv2.matchTemplate(wh, th, cv2.TM_CCOEFF_NORMED); top = float(r_.max())
                    if top < 0.33: continue
                    if top <= 1.0:            # (over 1: blank paper, where the score is noise)
                        yy, xx = np.nonzero(r_ >= top - 0.12)
                        win, a, b = part_of(win, t, (a + int(yy.min()), a + int(yy.max()), b + int(xx.min()), b + int(xx.max())), 2)
                        x0 += b; y0 += a
            res = cv2.matchTemplate(win, t, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            if isinstance(k, float) and mx < max(ex.threshold, DIAGONAL_MIN):
                if mx >= ex.threshold and (slant is None or mx > slant['score']):     # (unless an S beside it fits clearly at that turn)
                    slant = dict(cls=ex.cls, score=float(mx), x=region[0] + (x0 + loc[0] + t.shape[1] / 2) / S,
                                 y=region[1] + (y0 + loc[1] + t.shape[0] / 2) / S, hw=t.shape[1] / 2 / S, hh=t.shape[0] / 2 / S, turn=k)
                mx = min(mx, ex.threshold - 0.01)   # (a loose slanted fit counts as no fit)
            per[ex.cls] = max(per.get(ex.cls, 0), mx)
            if weak and ex.cls in weak_cls and ex.threshold - weak <= mx < ex.threshold and (soft is None or mx > soft['score']):
                soft = dict(cls=ex.cls, score=float(mx), x=region[0] + (x0 + loc[0] + t.shape[1] / 2) / S,
                            y=region[1] + (y0 + loc[1] + t.shape[0] / 2) / S, hw=t.shape[1] / 2 / S, hh=t.shape[0] / 2 / S, weak=True)
            if mx >= ex.threshold and (best is None or mx > best['score']):
                best = dict(cls=ex.cls, score=float(mx), x=region[0] + (x0 + loc[0] + t.shape[1] / 2) / S,
                            y=region[1] + (y0 + loc[1] + t.shape[0] / 2) / S, hw=t.shape[1] / 2 / S, hh=t.shape[0] / 2 / S, turn=k)
        if best:
            a, b, margin = wall_bias
            if best['cls'] == a and per.get(b, 0) >= best['score'] - margin:
                best['cls'] = b
            best['scores'] = {k: round(float(v), 3) for k, v in per.items() if v > 0.4}
        elif soft:
            best = soft; best['scores'] = {k: round(float(v), 3) for k, v in per.items() if v > 0.4}
        if slant and (best is None or best.get('weak')):
            slant['scores'] = {k: round(float(v), 3) for k, v in per.items() if v > 0.4}
        else: slant = None
        return best, slant
    # each anchor on its own: spread over the cores (OpenCV lets go of Python's lock while it matches), results in order
    from concurrent.futures import ThreadPoolExecutor
    # (one OpenCV thread each: its own threads on top of these, on a small window, only fight over the cores)
    nt = cv2.getNumThreads(); cv2.setNumThreads(1)
    try:
        with ThreadPoolExecutor(max(1, min(16, os.cpu_count() or 1))) as pool:
            for h, sl in pool.map(lambda a: match_at(a[0][1], a[0][2], a[0][0], a[1]), list(zip(anc, quick() if banks else [{}] * len(anc))), chunksize=8):
                if h: found.append(h)
                if sl: gang_slant.append(sl)
    finally:
        cv2.setNumThreads(nt)
    # an S of a slanted gang that fits less clearly (a wire or the next S crossing it) counts when an S beside it
    # (a gang's spacing away) fits clearly at the same turn: Opt. Fireplace's '3 S S 3'
    clear = [h for h in found if isinstance(h.get('turn'), float) and h['cls'] in DIAGONAL and not h.get('weak')]
    for g in gang_slant:
        if any(math.hypot(g['x'] - c['x'], g['y'] - c['y']) <= 12.0 and abs(g['turn'] - c['turn']) <= 1 / 18 + 1e-9 for c in clear):
            found = [h for h in found if not (h.get('weak') and math.hypot(h['x'] - g['x'], h['y'] - g['y']) < 4)]
            found.append(g)
    # examples marked 'scan' have no anchor shape: search the whole sheet. First at a third of the size (fast,
    # light), then each likely spot again at full size. Only the best hit per spot: a loose example used to
    # give millions of hits, gigabytes of memory and minutes of sorting.
    F = SCAN_F
    small = None
    for ex, k, t in T:
        if ex.kind != 'scan': continue
        if float(t.std()) < 1.0: continue                    # nothing drawn in it: it would match everywhere
        if small is None:
            small = cv2.resize(img, (img.shape[1] // F, img.shape[0] // F), interpolation=cv2.INTER_AREA)
            I1, I2 = cv2.integral2(small)                    # window sums, to tell blank paper from drawing
        ts = cv2.resize(t, (max(3, t.shape[1] // F), max(3, t.shape[0] // F)), interpolation=cv2.INTER_AREA)
        if ts.shape[0] > small.shape[0] or ts.shape[1] > small.shape[1] or float(ts.std()) < 0.5: continue
        thr = max(ex.threshold, 0.75)
        res = cv2.matchTemplate(small, ts, cv2.TM_CCOEFF_NORMED)
        # over blank paper the score is noise (it divides by almost nothing, and can read 1.0): only where
        # something is drawn
        h_, w_ = ts.shape
        win_var = (I2[h_:h_ + res.shape[0], w_:w_ + res.shape[1]] - I2[:res.shape[0], w_:w_ + res.shape[1]]
                   - I2[h_:h_ + res.shape[0], :res.shape[1]] + I2[:res.shape[0], :res.shape[1]]) / (h_ * w_)
        win_mean = (I1[h_:h_ + res.shape[0], w_:w_ + res.shape[1]] - I1[:res.shape[0], w_:w_ + res.shape[1]]
                    - I1[h_:h_ + res.shape[0], :res.shape[1]] + I1[:res.shape[0], :res.shape[1]]) / (h_ * w_)
        res[(win_var - win_mean ** 2) < 4.0] = 0; res[~np.isfinite(res)] = 0; del win_var, win_mean
        r = max(2, int(min(ts.shape) * 0.5))
        peak = (res >= thr - 0.12) & (res >= cv2.dilate(res, np.ones((2 * r + 1, 2 * r + 1), np.uint8)))
        ys, xs = np.nonzero(peak); del peak
        if len(ys) > 400:                                    # far too many to be real symbols: keep the best
            o = np.argsort(-res[ys, xs])[:400]; ys, xs = ys[o], xs[o]
        del res
        pad = 2 * F
        for yy, xx in zip(ys, xs):
            X0, Y0 = max(0, xx * F - pad), max(0, yy * F - pad)
            win = img[Y0:Y0 + t.shape[0] + 2 * pad, X0:X0 + t.shape[1] + 2 * pad]
            if win.shape[0] < t.shape[0] or win.shape[1] < t.shape[1]: continue
            rr = cv2.matchTemplate(win, t, cv2.TM_CCOEFF_NORMED); _, mx, _, loc = cv2.minMaxLoc(rr)
            if mx < thr: continue
            found.append(dict(cls=ex.cls, score=float(mx), x=region[0] + (X0 + loc[0] + t.shape[1] / 2) / S,
                              y=region[1] + (Y0 + loc[1] + t.shape[0] / 2) / S, scores={}, hw=t.shape[1] / 2 / S, hh=t.shape[0] / 2 / S,
                              scan=True))
    found.sort(key=lambda h: -h['score'])
    keep = []
    for h in found:
        # (and one symbol found again from another of its anchors: a yin-yang's two halves, inside the first's box)
        if all((h['x'] - k['x']) ** 2 + (h['y'] - k['y']) ** 2 > 16 and not (
                h['cls'] == k['cls'] and abs(h['x'] - k['x']) < k.get('hw', 0) and abs(h['y'] - k['y']) < k.get('hh', 0))
               for k in keep): keep.append(h)
    for h in keep: h.pop('turn', None)
    return keep

GAUGE_CLS = ('outlet', 'outlet_240', 'switched_outlet', 'ceiling_light', 'wall_light', 'recessed_can', 'disk_light', 'pendant',
             'smoke', 'co_smoke', 'ceiling_outlet', 'floor_outlet', 'exhaust_fan', 'switch')

def loops(paths):
    """Every round thing drawn on the sheet, whatever its size: (x, y, radius)."""
    out = []
    for p in paths:
        r = p['rect']; it = p['items']
        if not 3 < r.width < 34 or abs(r.width - r.height) > 0.08 * r.width: continue
        if sum(i[0] == 'c' for i in it) >= 4 or (sum(i[0] == 'l' for i in it) >= 10 and _closed(p)):
            out.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, (r.width + r.height) / 4))
    one = [p for p in paths if p['type'] == 's' and len(p['items']) == 1 and p['items'][0][0] == 'l']
    for z in (0.55, 1.0, 1.7):
        for x, y, r, _ in segment_rings(one, z=z):
            if not any(abs(x - u) < 1 and abs(y - v) < 1 for u, v, _ in out): out.append((x, y, r))
    return out

def gauge(ls, paths, examples, sizes):
    """How well the builder's pictures fit the round things on the sheet, if its symbols were drawn at each of these
    sizes: {size: [best fit at each]}."""
    T = {}
    for e in distinct([e for e in examples if e.cls in GAUGE_CLS and not e.learned]):
        t = e.image()
        if float(t.std()) < 1: continue
        for k in range(4):
            q = np.ascontiguousarray(np.rot90(t, k)); T.setdefault(q.shape, []).append(cv2.resize(q, (q.shape[1] // 2, q.shape[0] // 2), interpolation=cv2.INTER_AREA))
    out = {}
    X = np.array([(p['rect'].x0, p['rect'].y0, p['rect'].x1, p['rect'].y1) for p in paths]).reshape(-1, 4)
    for f in sizes:
        best = []
        for x, y, r in ls:
            top = 0.0
            m = 24 * f; box = (x - m, y - m, x + m, y + m)
            near = np.flatnonzero((X[:, 0] < box[2]) & (X[:, 2] > box[0]) & (X[:, 1] < box[3]) & (X[:, 3] > box[1]))
            im = cv2.GaussianBlur(raster([paths[i] for i in near], box, S / f).astype(np.float32), (0, 0), 1.2)
            im = cv2.resize(im, (im.shape[1] // 2, im.shape[0] // 2), interpolation=cv2.INTER_AREA); c = im.shape[0] / 2
            for (h, w), ts in T.items():
                a, b = h / 4 + 6, w / 4 + 6
                win = im[max(0, int(c - a)):int(c + a), max(0, int(c - b)):int(c + b)]
                for t in ts:
                    if win.shape[0] < t.shape[0] or win.shape[1] < t.shape[1]: continue
                    v = float(cv2.matchTemplate(win, t, cv2.TM_CCOEFF_NORMED).max())
                    if 1.0 >= v > top: top = v
            best.append(top)
        out[f] = best
    return out

def symbol_scale(paths, examples, most=40, off=0.08):
    """How big this sheet's symbols are drawn next to the builder's usual ones (0.7: a third smaller), told by trying
    the builder's pictures on the sheet's round things at every size: at the right one they fit, at any other hardly
    one does. 1.0: the usual size, or can't tell."""
    ls = loops(paths)
    if len(ls) < 4: return 1.0
    if len(ls) > most: ls = [ls[i] for i in np.linspace(0, len(ls) - 1, most).astype(int)]
    fits = lambda b: sum(v > 0.75 for v in b); sure = lambda b: sum(max(0.0, v - 0.6) for v in b)
    one = gauge(ls, paths, examples, [1.0])[1.0]
    if fits(one) >= 0.4 * len(ls): return 1.0
    G = gauge(ls, paths, examples, [round(1.065 ** k, 3) for k in range(-10, 8) if k])
    f = max(G, key=lambda q: sure(G[q]))
    for step in (0.032, 0.016): G.update(gauge(ls, paths, examples, [f * (1 - step), f * (1 + step)])); f = max(G, key=lambda q: sure(G[q]))
    if abs(f - 1) <= off or fits(G[f]) < max(4, 0.1 * len(ls)) or sure(G[f]) < 1.35 * sure(one): return 1.0
    return float(f)
