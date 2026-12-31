"""Clean one PDF sheet: keep the base plan, find symbols, read text, decide what goes."""
from __future__ import annotations
import difflib, math, os, re
import numpy as np
from . import wiring, detect, ocr
from .vec import drop_layers, sample_lines_dir, polylines, pen_key, in_region, sample_lines, is_filled, page_text, text_anchors
from .profile import Profile, NOTE_WORDS
from .result import Result, Sym, Text, turn_sym
from .symbols import ORIENTED

def page_paths(page):
    return page.get_drawings()

def pens_in(paths):
    """Distinct pens with counts and total drawn length (for the pen-role setup screen)."""
    stats = {}
    for p in paths:
        k = pen_key(p); s = stats.setdefault(k, dict(count=0, length=0.0))
        s['count'] += 1
        for q in polylines(p):
            s['length'] += float(np.sum(np.linalg.norm(np.diff(q, axis=0), axis=1))) if len(q) > 1 else 0
    return stats

def guess_roles(paths, electrical_pens=()):
    """First guess at pen roles: heaviest black pen = walls, symbol pens = electrical."""
    st = pens_in(paths)
    roles = {}
    widths = {k: float(k.split()[0]) for k in st if not k.startswith('fill')}
    heavy = max(widths, key=lambda k: (widths[k], st[k]['length'])) if widths else None
    for k in st:
        if k.startswith('fill'): roles[k] = 'wall'
        elif k == heavy: roles[k] = 'wall'
        elif k in electrical_pens: roles[k] = 'electrical'
        else: roles[k] = 'misc'
    return roles

TITLE_H = 9.0          # inches: the sheet title's text height (Settings.text_height_title)

# a dimension or centre-line mark the builder typed (2'-6", (TYP.), CL): not a note
DIMENSION = re.compile(r"\d+' ?(-? ?\d+( \d/\d)?\"?)?|\d+\"|\(TYP\.?\)|C/?L")

def joined_on(building, rest, tol=0.35):
    """The strokes of rest that carry on from the building's own lines, end to end (a wall's jog, a window's side, a
    tub's edge), and what carries on from those. A wire runs from symbol to symbol: its ends are on no wall's end."""
    cell = lambda v: (int(math.floor(v[0] / tol)), int(math.floor(v[1] / tol)))
    def ends(p):
        out = []
        for q in polylines(p):
            if len(q) > 1: out += [q[0], q[-1]] if len(q) > 5 else list(q)
        return out
    at = {}; E = {id(p): ends(p) for p in rest}
    for p in building:
        for v in ends(p): at[cell(v)] = 1
    got = set(); grew = True
    while grew:
        grew = False
        for p in rest:
            if id(p) in got or not E[id(p)]: continue
            for v in (E[id(p)][0], E[id(p)][-1]):
                i, j = cell(v)
                if any((i + a, j + b) in at for a in (-1, 0, 1) for b in (-1, 0, 1)):
                    got.add(id(p)); grew = True
                    for v in E[id(p)]: at[cell(v)] = 1
                    break
    return got


def paired_walls(paths, K, thick=(3.0, 9.0), least=12.0):
    """ids of paths that are wall faces: straight, square to the sheet, with another such line a wall's thickness
    (3 to 9 inches) away running alongside it for at least a foot. K: inches per point."""
    tmin, tmax, lmin = thick[0] / K, thick[1] / K, least / K
    segs = {0: [], 1: []}               # 0: horizontal (y, x0, x1), 1: vertical (x, y0, y1)
    for pi, p in enumerate(paths):
        for q in polylines(p):
            for a, b in zip(q, q[1:]):
                dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
                if max(dx, dy) < lmin: continue
                if dy <= 0.03 * dx: segs[0].append(((a[1] + b[1]) / 2, min(a[0], b[0]), max(a[0], b[0]), pi))
                elif dx <= 0.03 * dy: segs[1].append(((a[0] + b[0]) / 2, min(a[1], b[1]), max(a[1], b[1]), pi))
    good, total = {}, {}
    for d in (0, 1):
        L = sorted(segs[d])
        for _, a0, a1, pi in L: total[pi] = total.get(pi, 0.0) + (a1 - a0)
        hit = [0.0] * len(L)
        for i in range(len(L)):
            c, a0, a1, _ = L[i]
            for j in range(i + 1, len(L)):
                c2, b0, b1, _ = L[j]
                if c2 - c > tmax: break
                if c2 - c < tmin: continue
                ov = min(a1, b1) - max(a0, b0)
                if ov >= lmin * 0.8:
                    hit[i] = max(hit[i], ov); hit[j] = max(hit[j], ov)
        for k, (_, a0, a1, pi) in enumerate(L):
            if hit[k]: good[pi] = good.get(pi, 0.0) + (a1 - a0)
    return {id(paths[pi]) for pi, g in good.items() if g >= 0.6 * total.get(pi, 1e9)}

def usable_examples(page, profile, full, kept):
    """Examples taught on something this builder's optional layers now leave off (a pendant taught before the
    option layer was known) would find more of what's left (the dashed lines it sat on): skip them. Checked on
    the sheet each was taught on, when that's in this file."""
    if len(kept) == len(full): return profile.symbols
    import os
    name = os.path.basename(getattr(page.parent, 'name', '') or '')
    sheets = {page.number: (full, {id(p) for p in kept})}
    def sheet(n):
        if n not in sheets:
            try:
                f = page.parent[n].get_drawings(); sheets[n] = (f, {id(p) for p in drop_layers(f, profile)})
            except Exception: sheets[n] = None
        return sheets[n]
    out = []
    for ex in profile.symbols:
        w = getattr(ex, 'where', None) or []
        # (a fan's blades are the same whether the fan is optional or standard: still worth finding)
        if ex.cls != 'fan' and len(w) >= 4 and os.path.basename(str(w[0])) == name and sheet(int(w[1])):
            f, kept_ids = sheet(int(w[1]))
            x, y, h = float(w[2]), float(w[3]), max(ex.half, 4.0)
            near = [p for p in f if abs((p['rect'].x0 + p['rect'].x1) / 2 - x) < h and abs((p['rect'].y0 + p['rect'].y1) / 2 - y) < h
                    and 'DIM' not in (p.get('layer') or '').upper()]      # (a dimension or centerline through it doesn't count)
            if near and sum(id(p) not in kept_ids for p in near) >= 0.4 * len(near): continue
        out.append(ex)
    return out


# a symbol's own label words (they describe the builder's symbol, which the clean one replaces)
SYMBOL_LABELS = {'GFCI', 'AFCI', 'GFI', 'WP', 'DISK', 'CLG', 'TYP', 'WPGFI', 'GFIWP', 'LED', 'RECEP', 'EXH', 'SD', 'COSD'}

# appliance and TV labels, alone or run together ('TV TD', 'GD DW +42', 'MICRO' read as 'MCRO')
APPLIANCES = re.compile(r'(?:TV|TD|GD|DW|MI?CRO|REF|HD|WD|\d{2})+')

def optional_fireplaces(page, full, kept):
    """An optional fireplace (and its wiring and switch) stays on the plan for every builder: it's where the TV goes.
    The left-off paths gathered around a 'F.P.' / 'FIREPLACE' note come back."""
    notes = [pymupdf_rect(w[:4]) for w in page.get_text('words') if re.fullmatch(r'F\.?P\.?|FIRE ?PLACES?\.?', w[4].upper())]
    if not notes: return []
    kept_ids = {id(p) for p in kept}
    gone = [p for p in full if id(p) not in kept_ids
            and 'DIM' not in (p.get('layer') or '').upper().split('|')[-1]]    # not the dimensions and centerlines by it
    def gap(a, b): return math.hypot(max(0.0, a[0] - b[2], b[0] - a[2]), max(0.0, a[1] - b[3], b[1] - a[3]))
    back = []
    for nb in notes:
        cluster = [p for p in gone if gap(tuple(p['rect']), nb) <= 30 and id(p) not in {id(q) for q in back}]
        grown = True
        while grown:
            grown = False
            for p in gone:
                if p in cluster or p in back: continue
                r = tuple(p['rect'])
                if gap(r, nb) > 150: continue
                if any(gap(r, tuple(q['rect'])) <= 6 for q in cluster): cluster.append(p); grown = True
        back += cluster
    return back


def ceiling_note(t):
    """A ceiling height ('9'-0" CLG.', 'VAULTED CLG.', 'TRAY CLG'), not a note that only mentions the ceiling
    ('ADD 5/8" GYP. BOARD CLG. PER R302.6')."""
    t = t.upper()
    if len(t) > 40 or re.search(r'GYP|BOARD|PER\b|R\d{3}', t): return False
    return bool((re.search(r"\d+ ?'", t) and re.search(r'C[L1I]G|CE[I1L]L|PLATE', t)) or re.search(r'VAULT|TRAY|COFFER|CATHEDRAL', t))


def blank_leaders_of(pl, boxes, role):
    """The leaders of notes taken off a blank plan: a stroke that starts at a removed note and slants away, or
    ends at an arrowhead; the arrowheads and dots at their tips; and the short level stub under a note that a
    slanted leader carries on from. Walls and dashed lines are never leaders."""
    def near(pt, b, d): return b[0] - d <= pt[0] <= b[2] + d and b[1] - d <= pt[1] <= b[3] + d
    def ends(p):
        it = p['items']; return [(it[0][1].x, it[0][1].y), (it[-1][-1].x, it[-1][-1].y)]
    def slanted(p):                       # a leader runs at an angle (dashes of a hatch or an X are short)
        for it in p['items']:
            a, b = it[1], it[2]; dx, dy = abs(b.x - a.x), abs(b.y - a.y)
            if math.hypot(dx, dy) >= 8 and dx > 1 and dy > 1 and 0.09 < dy / dx < 11: return True
        return False
    def head(p):                           # an arrowhead or dot: a small triangle or blob, filled or not (a wall is longer)
        size = max(p['rect'].width, p['rect'].height)
        return size < 10 or (is_filled(p) and size < 16 and len(p['items']) <= 4)
    heads = {k: (p['rect'].x0, p['rect'].y0, p['rect'].x1, p['rect'].y1) for k, p in enumerate(pl) if head(p)}
    lines_ = {k: p for k, p in enumerate(pl) if role(p) in ('misc', 'opening', 'electrical') and not is_filled(p)
              and 1 <= len(p['items']) <= 4 and all(i[0] == 'l' for i in p['items'])}
    out, tips = set(), []
    for k, p in lines_.items():
        e = ends(p)
        at = [pt for pt in e if any(near(pt, b, 8) for b in boxes)]
        if not at: continue
        far = [pt for pt in e if pt not in at] or e[1:]
        if not slanted(p): continue        # (a window's or wall's straight lines pass by notes too)
        out.add(k); tips += e
        out.update(h for h, b in heads.items() if any(near(pt, b, 4) for pt in far))      # its arrowhead or dot
    for k, p in lines_.items():               # the level stub between a note and its slanted leader
        if k in out or len(p['items']) != 1: continue
        r = p['rect']
        if max(r.width, r.height) < 30 and any(near(pt, b, 4) for pt in ends(p) for b in boxes) and \
           any(abs(pt[0] - q[0]) < 1.5 and abs(pt[1] - q[1]) < 1.5 for pt in ends(p) for q in tips): out.add(k)
    return out


SHEET_REF = re.compile(r'^[A-Z]{1,2}-?\d{1,2}(\.\d{1,2})?[A-Z]?$')


def drawn_letters(pl, most=20):
    """Letters drawn as filled outlines, one shape per letter (Koelbel's text): small filled shapes with many
    pieces, when there are enough of them to be lettering (a few dots or arrow heads aren't)."""
    g = [p for p in pl if is_filled(p) and p.get('fill') not in (None, (1.0, 1.0, 1.0))
         and max(p['rect'].width, p['rect'].height) <= most and len(p['items']) >= 4]      # (a dash or an apostrophe is 4 lines)
    # lettering has letters with holes (A, B, D, O, 0, 8...): a plan's dots and arrow heads don't
    from .vec import contours
    if sum(len(p['items']) >= 6 and len(contours(p)) >= 2 for p in g) < 10: return []
    # and an I is a plain bar: one as tall as the letter beside it, on the same line of lettering
    rows = {}
    for p in g:
        q = p['rect']
        for d, (a, b, c, e) in enumerate(((q.y0, q.y1, q.x0, q.x1), (q.x0, q.x1, q.y0, q.y1))):
            if b - a >= 3: rows.setdefault((d, round(a)), []).append((a, b, c, e))
    def is_i(p):
        if len(p['items']) != 1 or p['items'][0][0] != 're' or not is_filled(p) or not p.get('fill') or max(p['fill']) > 0.5: return False
        q = p['rect']; d = 0 if q.height > q.width else 1
        a, b, c, e = (q.y0, q.y1, q.x0, q.x1) if d == 0 else (q.x0, q.x1, q.y0, q.y1)
        h = b - a
        if not (3 <= h <= 20 and 0.05 * h <= e - c <= 0.2 * h): return False
        return any(abs(a - a2) <= 0.06 * h and abs(b - b2) <= 0.06 * h and max(c2 - e, c - e2) <= 0.6 * h and max(c2 - e, c - e2) > -0.01 * h
                   for n in (-1, 0, 1) for a2, b2, c2, e2 in rows.get((d, round(a) + n), ()))
    return g + [p for p in pl if is_i(p)]


def section_marks(pl, words):
    """The builder's section and elevation callouts: a circle holding a sheet number ('3' over 'A5.0B'), with its
    arrow head (outline and filled half) around it and its dashed cut line running off it. They point at other
    sheets, so they never belong on our plan."""
    refs = [(w['cx'], w['cy']) for w in words if SHEET_REF.match(re.sub(r'\s', '', w['n']))]
    if not refs: return set(), []
    out = set(); rings = []
    for k, p in enumerate(pl):
        it = p['items']; r = p['rect']
        if len(it) < 2 or any(i[0] != 'c' for i in it): continue
        if math.hypot(it[0][1].x - it[-1][-1].x, it[0][1].y - it[-1][-1].y) > 0.2: continue
        if not (14 <= r.width <= 60 and abs(r.width - r.height) < 0.15 * r.width): continue
        cx, cy, rad = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, r.width / 2
        if not any(math.hypot(x - cx, y - cy) < rad for x, y in refs): continue
        rings.append((cx, cy, rad))
        # the circle and everything drawn tight around it (its arrow head)
        z = (cx - 1.7 * rad, cy - 1.7 * rad, cx + 1.7 * rad, cy + 1.7 * rad)
        mine = [j for j, q in enumerate(pl) if z[0] <= q['rect'].x0 and q['rect'].x1 <= z[2] and z[1] <= q['rect'].y0 and q['rect'].y1 <= z[3]]
        out.update(mine)
        # its cut line: thin dashes on the circle's centre line, one after another, starting at the arrow head
        for horiz in (True, False):
            for sgn in (1, -1):
                at = (z[2] if sgn > 0 else z[0]) if horiz else (z[3] if sgn > 0 else z[1])
                fill = None
                while True:
                    nxt = None
                    for j, q in enumerate(pl):
                        if j in out: continue
                        b = q['rect']
                        if horiz:
                            if b.height > 4 or b.width > 80 or abs((b.y0 + b.y1) / 2 - cy) > 1.5: continue
                            gap = b.x0 - at if sgn > 0 else at - b.x1
                        else:
                            if b.width > 4 or b.height > 80 or abs((b.x0 + b.x1) / 2 - cx) > 1.5: continue
                            gap = b.y0 - at if sgn > 0 else at - b.y1
                        far = (b.x1 - at if sgn > 0 else at - b.x0) if horiz else (b.y1 - at if sgn > 0 else at - b.y0)
                        near_c = ((b.x0 - cx) * sgn if horiz else (b.y0 - cy) * sgn) if sgn > 0 else ((cx - b.x1) if horiz else (cy - b.y1))
                        if gap < -2 and not (far > 0 and near_c >= 0): continue          # one reaching out from under the arrow head
                        gap = max(gap, 0.0)
                        if gap < 14 and (fill is None or q.get('fill') == fill) and (nxt is None or gap < nxt[0]):
                            nxt = (gap, j)
                    if nxt is None: break
                    q = pl[nxt[1]]; out.add(nxt[1]); fill = q.get('fill') if fill is None else fill
                    b = q['rect']; at = (b.x1 if sgn > 0 else b.x0) if horiz else (b.y1 if sgn > 0 else b.y0)
    return out, rings


def pymupdf_rect(t):
    return (float(t[0]), float(t[1]), float(t[2]), float(t[3]))


def detectors_by_letter(hits, paths, texts):
    """A small plain circle with a lone D, C or X typed in it is a smoke, CO or smoke/CO detector (Pulte's legend:
    D smoke, C carbon monoxide, X both). Not a disk light: that ring has a tail and ticks, so its path isn't round."""
    letters = [(c, (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2) for l in texts if len(l['text'].strip()) == 1
               for c, bb in l['chars'] if c.upper() in 'DCX']
    if not letters: return []
    rings = [p for p in paths if len(p['items']) >= 8 and all(i[0] in ('l', 'c') for i in p['items'])
             and 6.0 < p['rect'].width < 13.0 and abs(p['rect'].width - p['rect'].height) < 0.6]
    out = []
    for c, x, y in letters:
        for p in rings:
            r = p['rect']; cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
            if math.hypot(cx - x, cy - y) < 2.5:
                out.append(dict(cls='smoke' if c.upper() == 'D' else 'co_smoke', score=0.95, x=cx, y=cy,
                                hw=r.width / 2, hh=r.height / 2, scores={}))
                break
    if out:     # what the ring read as before (an outlet, say) is the detector
        hits[:] = [h for h in hits if not any(math.hypot(h['x'] - f['x'], h['y'] - f['y']) < 6 for f in out)]
    return out


def filled_outlets(paths, tiny):
    """Koelbel's switched outlets: an outlet's ring (drawn in tiny strokes) with half the ring filled black.
    (A band down the middle between its prongs, as by the sinks, is a plain outlet.) (x, y, hw, hh) of each ring's centre."""
    from .vec import is_filled, pen_key
    if not tiny: return []
    pts = []
    for p in paths:
        if id(p) not in tiny: continue
        it = p['items'][0]
        pts.append(((it[1].x + it[2].x) / 2, (it[1].y + it[2].y) / 2))
    if not pts: return []
    P = np.array(pts)
    out = []
    for f in paths:
        if not is_filled(f) or pen_key(f) != 'fill #000000': continue
        r = f['rect']; a, b = sorted((r.width, r.height))
        if not (2.0 <= a <= 4.6 and 6.0 <= b <= 9.5): continue
        cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
        # the ring's centre: the middle of the fill's long flat side (half the ring filled)
        cands = [(cx, r.y0), (cx, r.y1)] if r.width > r.height else [(r.x0, cy), (r.x1, cy)]
        best = None
        for x, y in cands:
            d = np.hypot(P[:, 0] - x, P[:, 1] - y); on = P[(d >= 3.0) & (d <= 4.9)]
            if len(on) < 8: continue
            ang = np.sort(np.degrees(np.arctan2(on[:, 1] - y, on[:, 0] - x)))
            gap = max(np.diff(np.concatenate([ang, [ang[0] + 360]])))
            if gap <= 100 and (best is None or len(on) > best[0]): best = (len(on), x, y)
        if best: out.append((best[1], best[2], 4.2, 4.2))
    return out


def detectors_filled(hits, paths, electrical):
    """American Legend's detectors: a ring with a solid black disk in it. The disk half the ring's size is a smoke
    detector (SD); filling the whole ring, a smoke/CO one (CO/SD). The fill is often many thin slices. The CO/SD's
    ring is drawn with a finer pen than the electrical one: a ring on another pen counts when a ring half its size
    sits at its centre (the CO/SD's inner ring), so a filled column is never one."""
    round_ = lambda p, lo, hi: (sum(i[0] == 'c' for i in p['items']) >= 4 and len(p['items']) <= 6 and
                                lo < p['rect'].width < hi and abs(p['rect'].width - p['rect'].height) < 0.6)
    small = [p for p in paths if round_(p, 4.0, 11.0)]
    def inner(R):
        cx, cy = (R.x0 + R.x1) / 2, (R.y0 + R.y1) / 2
        return any(abs((q['rect'].x0 + q['rect'].x1) / 2 - cx) < 0.6 and abs((q['rect'].y0 + q['rect'].y1) / 2 - cy) < 0.6
                   and 0.4 <= q['rect'].width / R.width <= 0.6 for q in small)
    rings = [p for p in paths if round_(p, 11.0, 19.0) and (electrical(p) or inner(p['rect']))]
    if not rings: return []
    cell = {}
    for p in paths:
        r = p['rect']
        if p['type'] in ('f', 'fs') and max(r.width, r.height) < 19.0 and (p.get('fill') or (1, 1, 1))[:3] == (0, 0, 0):
            cell.setdefault((int(r.x0 // 20), int(r.y0 // 20)), []).append(r)
    out = []
    for p in rings:
        R = p['rect']; cx, cy = (R.x0 + R.x1) / 2, (R.y0 + R.y1) / 2
        if any(math.hypot(h['x'] - cx, h['y'] - cy) < 4 and h['cls'] in ('smoke', 'co_smoke') for h in hits): continue
        fs = [r for i in (-1, 0, 1) for j in (-1, 0, 1) for r in cell.get((int(R.x0 // 20) + i, int(R.y0 // 20) + j), ())
              if r.x0 >= R.x0 - 0.5 and r.y0 >= R.y0 - 0.5 and r.x1 <= R.x1 + 0.5 and r.y1 <= R.y1 + 0.5]
        if len(fs) < 3: continue
        u = (min(r.x0 for r in fs), min(r.y0 for r in fs), max(r.x1 for r in fs), max(r.y1 for r in fs))
        w, h = u[2] - u[0], u[3] - u[1]
        if abs((u[0] + u[2]) / 2 - cx) > 1.0 or abs((u[1] + u[3]) / 2 - cy) > 1.0 or abs(w - h) > 1.0: continue
        area = sum(r.width * r.height for r in fs)
        if area < 0.5 * w * h * 0.785: continue                     # solid, not a few stray strokes
        f = w / R.width
        if f >= 0.85: cls = 'co_smoke'
        elif 0.35 <= f <= 0.65: cls = 'smoke'
        else: continue
        out.append(dict(cls=cls, score=0.95, x=cx, y=cy, hw=R.width / 2, hh=R.height / 2, scores={}))
    if out:     # what the ring read as before is the detector
        hits[:] = [h for h in hits if not any(math.hypot(h['x'] - f['x'], h['y'] - f['y']) < 6 for f in out)]
    return out


def same_drawing(hits, paths, texts=()):
    """A builder draws every copy of a symbol with the same stroke (Pulte: a 35-line ring with a tail for each disk
    light). A path drawn exactly like the one under a sure hit, where nothing was found, is that symbol too (the
    match missed it under cabinet lines or a wire). Only shapes that one kind of symbol uses."""
    def sig(p):
        return (len(p['items']), pen_key(p))
    def size(p):
        r = p['rect']; return sorted((r.width, r.height))
    def centre(p):
        pts = [p['items'][0][1]] + [i[-1] for i in p['items']]
        return sum(q.x for q in pts) / len(pts), sum(q.y for q in pts) / len(pts)
    lines1 = [p for p in paths if len(p['items']) == 1 and p['items'][0][0] == 'l']
    def slashed(cx, cy, rad):
        for q in lines1:
            a, b = q['items'][0][1], q['items'][0][2]; dx, dy = abs(b.x - a.x), abs(b.y - a.y); L = math.hypot(dx, dy)
            if L > 2 and min(dx, dy) > 0.3 * L and math.hypot((a.x + b.x) / 2 - cx, (a.y + b.y) / 2 - cy) < rad: return True
        return False
    cand = [p for p in paths if len(p['items']) >= 12 and all(i[0] in ('l', 'c') for i in p['items'])
            and 4 < max(p['rect'].width, p['rect'].height) < 32]
    ref = {}
    for h in hits:
        if h['score'] < 0.8 or h.get('typed') or h.get('weak'): continue
        for p in cand:
            cx, cy = centre(p); r = p['rect']
            if math.hypot(cx - h['x'], cy - h['y']) <= 3.0 and r.width <= 2 * h.get('hw', 8) + 2 and r.height <= 2 * h.get('hh', 8) + 2:
                ref.setdefault(sig(p), []).append((h, size(p)))
    out = []
    for p in cand:
        w_, h_ = size(p)
        hs = [h for h, (w2, h2) in ref.get(sig(p), []) if abs(w_ - w2) < 0.4 and abs(h_ - h2) < 0.4]
        if not hs: continue
        kinds = {h['cls'] for h in hs}
        if len(kinds) != 1:
            # one light drawn the same way on a wall and on a ceiling (Pulte's coach light and disk light):
            # away from walls it is the ceiling kind
            if not kinds <= {'wall_light', 'ceiling_light', 'disk_light'}: continue
            hs = [h for h in hs if h['cls'] != 'wall_light'] or hs
            if len({h['cls'] for h in hs}) != 1: continue
            shared = True
        else: shared = False
        cx, cy = centre(p)
        if any(math.hypot(h['x'] - cx, h['y'] - cy) < (4 if h['cls'] in ('switch', 'dimmer') else 8) for h in hits + out): continue
        rad = max(p['rect'].width, p['rect'].height) / 2
        if slashed(cx, cy, rad): continue        # a slashed circle is another symbol (DW)
        if any(math.hypot((bb[0] + bb[2]) / 2 - cx, (bb[1] + bb[3]) / 2 - cy) < rad
               for l in texts for c, bb in l['chars'] if c.strip()):
            continue                             # a letter inside (CHIME's B, a thermostat's T): another symbol
        h0 = hs[0]
        out.append(dict(cls=h0['cls'], score=0.8, x=cx, y=cy, hw=h0.get('hw', 8), hh=h0.get('hh', 8), scores={}, copied=True, wall_or_ceiling=shared))
    return out


def dashed_drawing(bb, paths, reach=50.0):
    """The biggest tight cluster of short strokes (dashes) within reach of a label's box, as a left-off hit
    covering it; None if there's no such drawing (at least 15 dashes)."""
    def gap(r, b): return math.hypot(max(0.0, b[0] - r[2], r[0] - b[2]), max(0.0, b[1] - r[3], r[1] - b[3]))
    small = [tuple(p['rect']) for p in paths if max(p['rect'].width, p['rect'].height) <= 6.0 and gap(tuple(p['rect']), bb) <= reach]
    best, seen = [], set()
    for k in range(len(small)):
        if k in seen: continue
        grp, todo = [k], [k]; seen.add(k)
        while todo:
            a = small[todo.pop()]
            for j in range(len(small)):
                if j not in seen and gap(small[j], a) <= 5.0: seen.add(j); grp.append(j); todo.append(j)
        if len(grp) > len(best): best = grp
    if len(best) < 15: return None
    x0 = min(small[j][0] for j in best); y0 = min(small[j][1] for j in best)
    x1 = max(small[j][2] for j in best); y1 = max(small[j][3] for j in best)
    return dict(cls='fan', score=0.0, x=(x0 + x1) / 2, y=(y0 + y1) / 2, hw=(x1 - x0) / 2 + 1, hh=(y1 - y0) / 2 + 1, scores={},
                blades=True, parts=set())


def fans_by_blades(hits, paths):
    """A ceiling fan drawn as a small hub with four or more blade outlines around it is a fan, whatever the
    builder's drawing looks like."""
    def ctr(r): return (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
    hubs = [p for p in paths if len(p['items']) >= 12 and all(i[0] in ('l', 'c') for i in p['items'])
            and 4 < p['rect'].width < 14 and abs(p['rect'].width - p['rect'].height) < 1.0]
    longs = [p for p in paths if len(p['items']) >= 8 and 12 < max(p['rect'].width, p['rect'].height) < 45
             and all(i[0] in ('l', 'c') for i in p['items'])]          # (a filled box's 're' items have no end points)
    out = []
    for hb in hubs:
        hx, hy = ctr(hb['rect']); rad = hb['rect'].width / 2
        blades, ext = [], 0.0
        for p in longs:
            if p is hb: continue
            r = p['rect']
            gap = math.hypot(max(0.0, r.x0 - hx, hx - r.x1), max(0.0, r.y0 - hy, hy - r.y1))
            far = max(math.hypot(x - hx, y - hy) for x in (r.x0, r.x1) for y in (r.y0, r.y1))
            # a blade starts by the hub and reaches well out, and is narrow across its length
            pts = [p['items'][0][1]] + [i[-1] for i in p['items']]
            near_pt = min(math.hypot(q.x - hx, q.y - hy) for q in pts)
            if gap <= rad + 4 and near_pt <= rad + 6 and far >= rad + 12:
                blades.append(p); ext = max(ext, far)
        if len(blades) >= 4 and not any(math.hypot(h['x'] - hx, h['y'] - hy) < 8 and h['cls'] == 'fan' for h in hits + out):
            out.append(dict(cls='fan', score=0.9, x=hx, y=hy, hw=min(ext, 45.0), hh=min(ext, 45.0), scores={}, blades=True,
                            parts={id(hb)} | {id(b) for b in blades}))
    # (American Legend) a fan drawn in loose pieces: a round hub of a few curves, each blade two straight sides
    # running out from it, side by side, and a rounded tip
    hubs2 = [p for p in paths if 4 <= len(p['items']) < 12 and all(i[0] == 'c' for i in p['items'])
             and 8 < p['rect'].width < 16 and abs(p['rect'].width - p['rect'].height) < 1.0]
    sides = [p for p in paths if len(p['items']) == 1 and p['items'][0][0] == 'l']
    for hb in hubs2:
        hx, hy = ctr(hb['rect']); rad = hb['rect'].width / 2
        if any(math.hypot(h['x'] - hx, h['y'] - hy) < 8 and h['cls'] == 'fan' for h in hits + out): continue
        got, ext, dirs = [], 0.0, []
        for p in sides:
            a, b = p['items'][0][1], p['items'][0][2]
            L = math.hypot(b.x - a.x, b.y - a.y)
            if not 8 <= L <= 30: continue
            da, db = math.hypot(a.x - hx, a.y - hy), math.hypot(b.x - hx, b.y - hy)
            if min(da, db) < rad - 1 or min(da, db) > rad + 10 or max(da, db) > rad + 40: continue
            mx, my = (a.x + b.x) / 2 - hx, (a.y + b.y) / 2 - hy; mr = math.hypot(mx, my) or 1.0
            if abs(((b.x - a.x) * mx + (b.y - a.y) * my) / (L * mr)) < 0.9: continue    # runs out from the hub
            got.append(p); ext = max(ext, da, db); dirs.append(math.degrees(math.atan2(my, mx)) % 360)
        # at least four blades: sides pointing four or more ways round the hub
        ways = sorted(dirs); n_ways = sum(1 for k in range(len(ways)) if k == 0 or ways[k] - ways[k - 1] > 30)
        if ways and ways[0] + 360 - ways[-1] <= 30 and n_ways > 1: n_ways -= 1
        if len(got) >= 6 and n_ways >= 4:
            # and everything drawn wholly within the blades' reach (the tips, a light kit, a second copy of it all)
            inner = [p for p in paths if max(math.hypot(x - hx, y - hy) for x in (p['rect'].x0, p['rect'].x1)
                                            for y in (p['rect'].y0, p['rect'].y1)) <= ext + 3]
            out.append(dict(cls='fan', score=0.9, x=hx, y=hy, hw=min(ext + 4, 45.0), hh=min(ext + 4, 45.0), scores={}, blades=True,
                            parts={id(hb)} | {id(b) for b in got} | {id(p) for p in inner}))
    if out:     # what read as something else on the hub or the blades is the fan
        hits[:] = [h for h in hits if not any(math.hypot(h['x'] - f['x'], h['y'] - f['y']) < f['hw'] * 0.6 and h['cls'] not in ('switch', 'dimmer') for f in out)]
    return out


def typed_switches(texts, hits, profile):
    """A builder who types their switches (Pulte's 'S', 'S' with a small 3): every lone typed S is a switch,
    however well its picture matched. Only for builders whose taught switches are typed letters."""
    if not any(ex.cls in ('switch', 'dimmer') and ex.kind == 'glyph' for ex in profile.symbols): return []
    out = []
    for l in texts:
        cs = l['chars']
        for i, (c, bb) in enumerate(cs):
            if c not in 'S$': continue
            prev = cs[i - 1][0] if i > 0 else ' '; nxt = cs[i + 1][0] if i + 1 < len(cs) else ' '
            if not (prev.isspace() or prev in 'S$') or not (nxt.isspace() or nxt in 'S$34'): continue   # a letter of a word
            x, y = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
            same = [h for h in hits + out if math.hypot(h['x'] - x, h['y'] - y) < 4 and h['cls'] in ('switch', 'dimmer')]
            if same:
                for h in same: h['score'] = max(h['score'], 0.9); h['tdir'] = tuple(l['dir'])   # the typed S says it is one
                continue
            out.append(dict(cls='switch', score=0.9, x=x, y=y, hw=5.0, hh=5.0, scores={}, typed=True, tdir=tuple(l['dir'])))
    return out


ELEC_KINDS = {'switch': 'switch', 'dimmer': 'switch', 'outlet': 'outlet', 'switched_outlet': 'outlet', 'outlet_240': 'outlet',
              'floor_outlet': 'outlet', 'ceiling_outlet': 'outlet', 'recessed_can': 'light', 'ceiling_light': 'light',
              'wall_light': 'light', 'pendant': 'light', 'disk_light': 'light', 'flood_light': 'light', 'fan': 'light',
              'exhaust_fan': 'light'}


def shows_electrical(hits):
    """Switches, outlets and lights on the drawing, whatever its title says: six good matches or more, two kinds at least
    twice each (a floor plan's door letters can pass for switches, but not for outlets or lights as well)."""
    good = [ELEC_KINDS[h['cls']] for h in hits if h['cls'] in ELEC_KINDS and h.get('score', 0) >= 0.8]
    from collections import Counter
    n = Counter(good)
    return len(good) >= 6 and sum(1 for v in n.values() if v >= 2) >= 2


def true_size(paths, role, zoom):
    """The same paths as they are on the sheet itself, for looking for its lettering's frames and marks by their size:
    (paths, their role)."""
    if zoom == 1.0: return paths, role
    import pymupdf
    m = pymupdf.Matrix(1 / zoom, 1 / zoom); of = {}
    out = [dict(p, rect=p['rect'] * m, items=[tuple(v * m if hasattr(v, 'transform') else v for v in i) for i in p['items']]) for p in paths]
    of = {id(q): p for q, p in zip(out, paths)}
    return out, lambda q: role(of[id(q)])

def clean_pdf(page, region, profile: Profile, exclude=(), progress=lambda msg: None, blank=False) -> Result:
    """blank: a floor plan with no electrical on it. Only the building, room names and ceiling heights are kept
    (no symbols or wiring, no other notes or their leaders), ready for electrical to go on later.
    blank='auto': its title says floor plan, but switches, outlets and lights on it make it an electrical plan."""
    K = profile.inches_per_pt
    zoom = getattr(profile, 'zoom', 1.0)     # (enlarged so its small symbols are the usual size: its lettering and marks are this much bigger)
    x0, y0 = region[0], region[1]
    def tx(x, y): return ((x - x0) * K, -(y - y0) * K)
    res = Result(); res.to_page = lambda X, Y: (X / K + x0, -Y / K + y0)
    blank_found = None
    progress('Reading the sheet')
    full = page_paths(page)
    allp = drop_layers(full, profile)
    if len(allp) < len(full):
        allp = allp + optional_fireplaces(page, full, allp)
        # the tick marks of a left-off dimension line (drawn on another layer) go with it
        kept_ids = {id(p) for p in allp}
        dim_pts = [(q.x, q.y) for p in full if id(p) not in kept_ids and 'DIM' in (p.get('layer') or '').upper()
                   for i in p['items'] if i[0] == 'l' for q in (i[1], i[2])]
        if dim_pts:
            D = np.array(dim_pts)
            def _tick(p):
                r = p['rect']
                if not is_filled(p) or max(r.width, r.height) > 8: return False
                cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
                return float(np.hypot(D[:, 0] - cx, D[:, 1] - cy).min()) <= 3.0
            allp = [p for p in allp if not _tick(p)]
    pl = [p for p in allp if in_region(p, region)]
    dropped_paths = []
    if len(allp) < len(full):           # optional layers left off: their 'OPT.' notes and leaders go too
        from .optional import notes_on_dropped
        kept_ids = {id(p) for p in allp}
        dropped_paths = [p for p in full if id(p) not in kept_ids and in_region(p, region)]
        gone, boxes = notes_on_dropped(page, region, pl, dropped_paths)
        if gone: pl = [p for p in pl if id(p) not in gone]
        exclude = list(exclude) + boxes
    for ex in exclude:
        pl = [p for p in pl if not in_region(p, ex)]
    roles = dict(profile.pen_roles)
    from .hatch import near_pen, sort_out
    pen_of = near_pen(roles)
    # a dot hatch, grey wall fills and the layer lines inside the walls go; the walls' faces are walls
    from .hatch import drawn_in_strokes, stroke_sheet
    sure = stroke_sheet(full)
    tiny = drawn_in_strokes(pl, sure=sure)
    hatch_gone, wall_faces, poche = sort_out(pl, sure=sure, drawn=tiny)
    if hatch_gone:
        removed_hatch = len(hatch_gone); pl = [p for p in pl if id(p) not in hatch_gone]
    else: removed_hatch = 0
    role = lambda p: 'wall' if id(p) in wall_faces else pen_of(p)
    elec = [p for p in pl if role(p) == 'electrical']
    symbolish = detect.symbol_paths(pl, role, tiny)

    # 1. symbols
    progress('Finding symbols')
    texts = page_text(page, region, exclude)            # typed text (some builders), not letters drawn as lines
    # only short typed text belongs to a symbol (the S of a switch, the D of a disk light): a note's letters
    # ('WALL LIGHT IS SELECTED') can line up like a symbol
    # (and an outlet's GFI or WP is a note beside it: printed over its ring, it would hide the outlet)
    sym_texts = [l for l in texts if len(l['text'].strip()) <= 3 and not re.fullmatch(r'GF[CI]I?|WP|CLG', l['text'].strip().upper())]
    img = detect.symbol_image(symbolish, region, sym_texts)
    s_runs = s_boxes = []
    if tiny: s_boxes = detect.stroke_glyph_boxes(symbolish, tiny)
    anc = detect.anchors(symbolish, tiny, s_boxes) + text_anchors(sym_texts)
    if tiny: anc = detect.on_strokes(anc, symbolish)
    OUTLET_CLS = ('outlet', 'switched_outlet', 'outlet_240', 'ceiling_outlet', 'floor_outlet')
    examples = usable_examples(page, profile, full, allp)
    hits = detect.classify(img, region, examples, anc, weak=0.12, weak_cls=OUTLET_CLS, glyph_reach=3.0 if tiny else 0.0)
    if tiny:
        hits += detect.gang_ends(img, region, examples, anc, hits)
        hits += detect.wired_letters(img, region, examples, anc, hits, [p for p in pl if role(p) == 'electrical'])
        # lights and outlets whose ring is drawn side by side in short strokes, crowded by a wall and the outlet beside
        rings = detect.segment_rings([p for p in pl if role(p) == 'electrical'])
        _rs = detect.ring_symbols(img, region, examples, rings, hits, ('ceiling_light', 'wall_light', 'pendant', 'outlet', 'recessed_can'))
        hits += _rs
        # a plain ring a little bigger than an outlet's with a wire running to it, that nothing matched: a light
        # (over the shower). Put in for a look.
        ends = [(q.x, q.y) for p in pl if role(p) == 'electrical' and (p.get('width') or 0) >= 0.3 and p['type'] == 's'
                for q in (p['items'][0][1], p['items'][-1][-1])]
        def outlet_lines(x, y, r):
            """Two strokes side by side straight out of the ring the same way: an outlet's lines."""
            out = []
            for p in elec:
                if p['type'] != 's' or len(p['items']) != 1 or p['items'][0][0] != 'l': continue
                a_, b_ = p['items'][0][1], p['items'][0][2]
                da, db = math.hypot(a_.x - x, a_.y - y), math.hypot(b_.x - x, b_.y - y)
                n, f = (a_, b_) if da < db else (b_, a_)
                L = math.hypot(f.x - n.x, f.y - n.y)
                if L >= 1.5 and abs(min(da, db) - r) <= 1.2 and max(da, db) <= r + 6: out.append(((f.x - n.x) / L, (f.y - n.y) / L, n))
            return any(u[0] * v[0] + u[1] * v[1] > 0.97 and 0.8 <= abs((u[2].x - v[2].x) * u[1] - (u[2].y - v[2].y) * u[0]) <= 5
                       for i, u in enumerate(out) for v in out[i + 1:])
        for x, y, r, ticks in rings:
            if ticks or not 4.1 <= r <= 5.0 or any(math.hypot(h['x'] - x, h['y'] - y) < r + 2 for h in hits): continue
            if any(math.hypot(ex - x, ey - y) <= r + 1.5 for ex, ey in ends):
                # (an outlet's ring, its two lines ending on it like wires, crowded by the outlet above it: an outlet)
                if outlet_lines(x, y, r):
                    hits.append(dict(cls='outlet', score=0.7, x=x, y=y, hw=r + 3, hh=r + 3, scores={})); continue
                hits.append(dict(cls='recessed_can', score=0.7, x=x, y=y, hw=r, hh=r, scores={}))
        # a switch drawn in strokes is an S: a run of strokes about twice as long as wide. A door jamb, a fan's
        # curl or a wire's bend that looked like one has none
        s_runs = detect.stroke_runs(symbolish, tiny)
        sb = s_runs + s_boxes
        def s_glyph(h):        # the S it is on (the closest-fitting one)
            bx = [tuple(b) for b in sb if b[0] - 1 <= h['x'] <= b[2] + 1 and b[1] - 1 <= h['y'] <= b[3] + 1
                  and max(b[2] - b[0], b[3] - b[1]) >= 9 and 4 <= min(b[2] - b[0], b[3] - b[1]) <= 7.6]
            return min(bx, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])) if bx else None
        on = {}
        for h in hits:
            if h['cls'] in ('switch', 'dimmer') and not h.get('tdir'): on[id(h)] = s_glyph(h)
        # two S's side by side, touching (a two-gang drawn tight): one box twice an S's width, found once between
        # them. Split it, the way round its halves each match an S
        for h in [h for h in hits if on.get(id(h), 0) is None]:
            for b in sb:
                w_, h_ = b[2] - b[0], b[3] - b[1]
                if not (b[0] <= h['x'] <= b[2] and b[1] <= h['y'] <= b[3] and 8 <= min(w_, h_) and max(w_, h_) <= 15
                        and max(w_, h_) <= 1.4 * min(w_, h_)): continue
                pairs = [((b[0], b[1], (b[0] + b[2]) / 2, b[3]), ((b[0] + b[2]) / 2, b[1], b[2], b[3])),
                         ((b[0], b[1], b[2], (b[1] + b[3]) / 2), (b[0], (b[1] + b[3]) / 2, b[2], b[3]))]
                sc = [min((m[0] if m else 0) for m in [detect.score_at(img, region, examples, h['cls'], (q[0] + q[2]) / 2,
                                                                      (q[1] + q[3]) / 2, search=1.5) for q in pr]) for pr in pairs]
                k = int(sc[1] > sc[0])
                best = (sc[k], pairs[k]) if sc[k] >= 0.55 and sc[k] >= sc[1 - k] + 0.1 else None
                if best and max(best[1][1][0] - best[1][0][0], best[1][1][1] - best[1][0][1]) < 5:
                    # (halves closer than two S's ever sit: both matched the one S, its box widened by a line across it)
                    h['score'] = max(h['score'], best[0]); on[id(h)] = b; break
                if best:
                    # (an S beside it found already: this box is where the two overlap, not two more S's)
                    if any(g is not h and g['cls'] in ('switch', 'dimmer') and on.get(id(g)) is not None and q[0] - 1 <= g['x'] <= q[2] + 1
                           and q[1] - 1 <= g['y'] <= q[3] + 1 for g in hits for q in best[1]):
                        on[id(h)] = None; break
                    for q in best[1]:
                        n = dict(h, x=(q[0] + q[2]) / 2, y=(q[1] + q[3]) / 2, score=best[0]); hits.append(n); on[id(n)] = q
                    on[id(h)] = None
                    break
        hits[:] = [h for h in hits if on.get(id(h), True) is not None]
        # one S found twice (a little apart, on the same S): the better one
        best = {}
        for h in hits:
            g = on.get(id(h))
            if g and (g not in best or h['score'] > best[g]['score']): best[g] = h
        hits[:] = [h for h in hits if not on.get(id(h)) or best[on[id(h)]] is h]
        # a letter (the Q of EQ, the P of WP: lettered in filled outlines) matched as a drawn symbol: a light or
        # outlet has strokes of its own there; a letter has none
        lb = [tuple(p['rect']) for p in pl if is_filled(p) and pen_key(p) != 'fill #ffffff' and len(p['items']) >= 6
              and 2 <= max(p['rect'].width, p['rect'].height) <= 12 and role(p) != 'electrical']
        def own_strokes(h):
            r = max(h.get('hw', 4), h.get('hh', 4))
            return sum(1 for p in elec if p['type'] == 's' and p['rect'].x0 >= h['x'] - r and p['rect'].x1 <= h['x'] + r
                       and p['rect'].y0 >= h['y'] - r and p['rect'].y1 <= h['y'] + r)
        hits[:] = [h for h in hits if h['cls'] in ('switch', 'dimmer') or own_strokes(h) >= 6
                   or not any(bb[0] - 0.5 <= h['x'] <= bb[2] + 0.5 and bb[1] - 0.5 <= h['y'] <= bb[3] + 0.5 for bb in lb)]
        # a switch matched this poorly (a wire's bend by a can) is one only in a row of S's (its S crowded by the
        # next one and a 3); and a can matched only fairly is one only on a ring of strokes (its square)
        hits[:] = [h for h in hits if not (h['cls'] in ('switch', 'dimmer') and h['score'] < 0.5 and not any(
            g is not h and g['cls'] in ('switch', 'dimmer') and g['score'] >= 0.6 and math.hypot(g['x'] - h['x'], g['y'] - h['y']) <= 12
            for g in hits))]
        def pen_strokes(h):     # (a can's square is drawn in the heavier pen; a detector's or a jack's circle isn't)
            return sum(1 for p in elec if p['type'] == 's' and (p.get('width') or 0) >= 0.3 and abs(p['rect'].x0 - h['x']) <= 3.5
                       and abs(p['rect'].x1 - h['x']) <= 3.5 and abs(p['rect'].y0 - h['y']) <= 3.5 and abs(p['rect'].y1 - h['y']) <= 3.5)
        hits[:] = [h for h in hits if not (h['cls'] == 'recessed_can' and h['score'] < 0.75 and pen_strokes(h) < 6
                                           and not any(math.hypot(x - h['x'], y - h['y']) <= 2.5 for x, y, _, _ in rings))]
    hits += typed_switches(texts, hits, profile)
    # an outlet drawn dashed (under a counter: the disposal's and the dishwasher's in the sink cabinet) has no
    # picture to match: a dashed ring of an outlet's size with nothing found on it is one
    for x, y, r in detect.dashed_rings([p for p in pl if role(p) == 'electrical']):
        if not any(math.hypot(h['x'] - x, h['y'] - y) < r + 2 for h in hits):
            hits.append(dict(cls='outlet', score=0.7, x=x, y=y, hw=r + 3, hh=r + 3, scores={}))
    # a circle with a lone B or T typed in it is a chime or a thermostat (low voltage): not on the electrical plan
    bt = [((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2) for l in texts if len(l['text'].strip()) == 1
          for c, bb in l['chars'] if c in 'BT']
    if bt: hits = [h for h in hits if not any(math.hypot(h['x'] - x, h['y'] - y) < 6 for x, y in bt)]
    hits += detectors_by_letter(hits, [p for p in symbolish if role(p) == 'electrical'], texts)
    hits += detectors_filled(hits, pl, lambda p: role(p) == 'electrical')
    # three or more detectors within two feet of one another are a cooktop's burners
    det = [h for h in hits if h['cls'] in ('smoke', 'co_smoke')]
    burner = {id(h) for h in det if sum(math.hypot(h['x'] - g['x'], h['y'] - g['y']) * K < 24 for g in det) >= 3}
    if burner: hits = [h for h in hits if id(h) not in burner]
    half = filled_outlets(pl, tiny)
    for x, y, hw, hh in half:
        # an outlet found there is this switched one
        hits[:] = [h for h in hits if not (h['cls'] in OUTLET_CLS and math.hypot(h['x'] - x, h['y'] - y) < 5.0)]
        hits.append(dict(cls='switched_outlet', score=0.9, x=x, y=y, hw=hw, hh=hh, scores={}))
    if tiny:        # (on these sheets a switched outlet is one half filled: any other is a plain one, black band or not)
        for h in hits:
            if h['cls'] == 'switched_outlet' and not any(math.hypot(h['x'] - x, h['y'] - y) < 5.0 for x, y, _, _ in half):
                h['cls'] = 'outlet'
    hits += same_drawing(hits, [p for p in symbolish if role(p) == 'electrical'], texts)
    hits += fans_by_blades(hits, [p for p in symbolish if role(p) == 'electrical'])
    # a light whose circle the builder stored in one line with one of its tick marks (Pulte's balcony disk lights):
    # its outline isn't round, so it was never tried as a circle. Where nothing was found at one, the builder's
    # taught lights are tried there, with the letters beside it (WP) left out of the picture. Lights only.
    LIGHT_CLS = ('disk_light', 'ceiling_light', 'wall_light', 'recessed_can', 'flood_light', 'pendant')
    ring_pts = detect.ring_centres([p for p in symbolish if role(p) == 'electrical'])
    rings = [c for c in ring_pts if not any(math.hypot(h['x'] - c[0], h['y'] - c[1]) < 10 for h in hits)]
    if rings:
        hits += detect.match_at_points(detect.symbol_image(symbolish, region), region,
                                       [e for e in examples if e.cls in LIGHT_CLS], rings, threshold=0.8)
    # a light found right on such a circle: the sheet-wide search's off-centre match of the same light (beside
    # it, on its WP label) goes
    on_ring = [h for h in hits if h['cls'] in LIGHT_CLS and any(math.hypot(h['x'] - c[0], h['y'] - c[1]) < 3 for c in ring_pts)]
    hits = [h for h in hits if not (h.get('scan') and h not in on_ring and any(
        n['cls'] == h['cls'] and math.hypot(h['x'] - n['x'], h['y'] - n['y']) > 6 and abs(h['x'] - n['x']) < h.get('hw', 0) + n.get('hw', 0)
        and abs(h['y'] - n['y']) < h.get('hh', 0) + n.get('hh', 0) for n in on_ring))]

    # Koelbel's vanity lights are white bars against the wall (the same white as the walls' own fill, so never in
    # the symbols' picture): found by their shape, where this builder has wall lights
    if tiny and any(e.cls == 'wall_light' for e in examples):
        from .marks import vanity_bars
        for cx, cy, hw, hh, ux, uy in vanity_bars(pl, role):
            hits[:] = [h for h in hits if not (h['cls'] == 'wall_light' and abs(h['x'] - cx) <= hw + 3 and abs(h['y'] - cy) <= hh + 3)]
            hits.append(dict(cls='wall_light', score=0.9, x=cx, y=cy, hw=hw, hh=hh, scores={}, bar=(ux, uy)))
    # a light bar out in the garage ceiling (two long lines a few points apart, wires running to it), with the
    # opener's ceiling outlet in a box beside it: a ceiling light, and the outlet the sheet-wide search passed over
    if tiny:
        L_ = []
        for p in elec:
            it = p['items']
            if p['type'] != 's' or len(it) != 1 or it[0][0] != 'l' or (p.get('width') or 0) < 0.3: continue
            a_, b_ = it[0][1], it[0][2]
            if abs(a_.x - b_.x) < 0.2 and 40 <= abs(a_.y - b_.y) <= 110: L_.append(('v', a_.x, min(a_.y, b_.y), max(a_.y, b_.y)))
            elif abs(a_.y - b_.y) < 0.2 and 40 <= abs(a_.x - b_.x) <= 110: L_.append(('h', a_.y, min(a_.x, b_.x), max(a_.x, b_.x)))
        ends_ = [(q.x, q.y) for p in elec if p['type'] == 's' and (p.get('width') or 0) >= 0.3
                 for q in (p['items'][0][1], p['items'][-1][-1])]
        for k, (o, f1, lo, hi) in enumerate(L_):
            for o2, f2, lo2, hi2 in L_[k + 1:]:
                if o2 != o or not 4 <= abs(f2 - f1) <= 9 or abs(lo - lo2) > 1 or abs(hi - hi2) > 1: continue
                f0, f9 = min(f1, f2), max(f1, f2)
                X0, Y0, X1, Y1 = (f0, lo, f9, hi) if o == 'v' else (lo, f0, hi, f9)
                corners = [(X0, Y0), (X0, Y1), (X1, Y0), (X1, Y1)]
                wires = sum(1 for x, y in ends_ if X0 - 1.5 <= x <= X1 + 1.5 and Y0 - 1.5 <= y <= Y1 + 1.5
                            and min(abs(x - X0), abs(x - X1), abs(y - Y0), abs(y - Y1)) <= 1.5
                            and all(math.hypot(x - u, y - v) > 2.0 for u, v in corners))
                cx, cy = (X0 + X1) / 2, (Y0 + Y1) / 2
                if wires < 1 or any(abs(h['x'] - cx) <= (X1 - X0) / 2 + 2 and abs(h['y'] - cy) <= (Y1 - Y0) / 2 + 2 for h in hits): continue
                hits.append(dict(cls='ceiling_light', score=0.8, x=cx, y=cy, hw=(X1 - X0) / 2, hh=(Y1 - Y0) / 2, scores={}, bar_light=True))
                # its outlet: in a box against the bar
                best = None
                for sx in ((X1 + 8, cy), (X0 - 8, cy)) if o == 'v' else ((cx, Y1 + 8), (cx, Y0 - 8)):
                    m = detect.score_at(img, region, examples, 'ceiling_outlet', sx[0], sx[1], search=6, scan=True)
                    if m and m[0] >= 0.6 and (best is None or m[0] > best[0]): best = m
                if best and not any(math.hypot(h['x'] - best[1], h['y'] - best[2]) < 6 for h in hits):
                    hits.append(dict(cls='ceiling_outlet', score=best[0], x=best[1], y=best[2], hw=best[3], hh=best[4], scores={}))
    # 2. text
    progress('Reading text')
    # the builder typed their text (Pulte): its words are all in the typed text. Reading the linework as well only
    # turned up cabinet lines read as 'NN' and 'UL' (dropped again), at most of the clean's time.
    # letters drawn as filled outlines (Koelbel): read them too. Their shapes go; what's kept of the words is
    # written back as clean text, the same as any other builder lettering. Both readings run side by side (the
    # reader leaves half the computer idle); each gives just what it gave on its own.
    glyph_ids = set()
    gl = drawn_letters(pl, 20 * zoom)
    lettering = None
    if gl:
        from concurrent.futures import ThreadPoolExecutor
        pool = ThreadPoolExecutor(1)
        lettering = pool.submit(ocr.read_words, gl, region, page.rotation, 4 / zoom, holes=True); pool.shutdown(wait=False)
    # (Koelbel letters everything in filled outlines: its wiring pen holds no words)
    words = ocr.read_words(elec, region, page.rotation, 4 / zoom) if len(texts) < 15 and not (tiny and gl) else []   # page-fixed tiles: the box drawn doesn't change a word
    if texts: words = ocr.merge_same_line(words + ocr.typed_words(texts, page.rotation), zoom)
    # (a lone letter or digit is left for the marks around it: a grid bubble's A, a keynote's 2)
    if gl:
        progress('Reading lettering')
        gw = [w for w in lettering.result() if w['score'] >= 0.5]
        for w in gw: w['drawn'] = True
        for p in pl:
            r = p['rect']
            if not is_filled(p) or max(r.width, r.height) > 20 * zoom: continue
            cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
            if any(w['bb'][0] - 1.5 <= cx <= w['bb'][2] + 1.5 and w['bb'][1] - 1.5 <= cy <= w['bb'][3] + 1.5 for w in gw):
                glyph_ids.add(id(p))
        words = ocr.merge_same_line(words + gw, zoom)
    # the builder's section callouts go, with the sheet numbers written in them
    marks, rings = section_marks(pl, words)
    if rings: words = [w for w in words if not any(math.hypot(w['cx'] - x, w['cy'] - y) < r for x, y, r in rings)]
    # an outlet that only half matched (a sink or a light drawn over it) counts when its GFI / WP label is beside it
    def _vouched(h):
        return any(re.search(r'GF|WP', w['n']) and math.hypot(w['cx'] - h['x'], w['cy'] - h['y']) < 16 for w in words)
    hits = [h for h in hits if not h.get('weak') or _vouched(h)]
    # Sheet titles ('ELECTRICAL PLAN - OPT. 4TH CAR GARAGE') are often lettered with the wall pen: read big
    # lettering from short open strokes of the other pens too, and turn it into a clean title.
    letters = [p for p in pl if role(p) in ('wall', 'misc', 'casework') and not is_filled(p)
               and max(p['rect'].width, p['rect'].height) < 30 * zoom]
    VOCAB = ({t for k in profile.room_names for t in k.split()} |
             {'ELECTRICAL', 'ELECTRIC', 'PLAN', 'OPT.', 'OPTIONAL', 'CAR', 'BAY', 'SCALE', 'FLOOR', 'FIRST', 'SECOND', 'LIGHTING',
              'SPACE', 'READY', 'SPRINKLER', 'ABOVE', 'BELOW', 'LIGHT', 'SWITCH', 'FUTURE', 'PRE-WIRE', 'APPLIANCES',
              'FIREPLACE', 'DOOR', 'WIRE', 'OUTLET', 'CEILING', 'FAN', 'GARAGE', 'DISCONNECT', 'FLR.', 'ALT.', 'LAYOUT'})
    def known(t): return t in VOCAB or (t[-1:] == 'S' and t[:-1] in VOCAB) or re.fullmatch(r'\d+(ST|ND|RD|TH)', t) is not None
    def split_words(tok):
        """'ELECTRICALPLAN-' -> 'ELECTRICAL PLAN -', '4THCARGARAGE' -> '4TH CAR GARAGE' (known words run together)."""
        core = tok.strip('-'); best = {0: []}
        for i in range(1, len(core) + 1):
            for j in range(max(0, i - 12), i):
                if j in best and known(core[j:i]) and (i not in best or len(best[j]) + 1 < len(best[i])): best[i] = best[j] + [core[j:i]]
        if len(core) in best and len(best[len(core)]) > 1: return ' '.join(best[len(core)]) + (' -' if tok.endswith('-') else '')
        return tok
    def fix_word(tok):
        if known(tok) or len(tok) < 4: return tok
        t2 = split_words(tok)
        if t2 != tok: return t2
        if not tok.isalpha(): return tok
        m = [k for k in difflib.get_close_matches(tok, list(VOCAB), n=3, cutoff=0.8) if len(k) == len(tok)]   # 'GARAGI' -> GARAGE, not SHALL -> HALL
        return m[0] if m else tok
    def title_text(n):
        n = re.sub(r'\bA(?=TH)', '4', n)                               # 'ATH' is 4TH
        n = re.sub(r'\bOP[T1I]?\.', 'OPT.', n)                         # 'OP.' is OPT.
        n = re.sub(r'(OPT\.)(?=\w)', r'\1 ', n)
        n = re.sub(r'(?<=\b[A-Z]{3}\.)(?=[A-Z])', ' ', n)               # 'FLR.ELECTRICAL', 'ALT.KITCHEN' (C426-C)
        n = re.sub(r'^ND\b', '2ND', n)                                  # and 'ND.FLR.' 2ND FLR. (its 2 dropped)
        n = re.sub(r'(?<=\b\d(?:ST|ND|RD|TH)\.)(?=[A-Z])', ' ', n)         # '2ND.FLR.'
        n = re.sub(r'\bIST\b', '1ST', n)                               # 'IST FLR.' is 1ST FLR.
        n = re.sub(r'(?<=ELECTRICAL )[A-Z]?LAN\b', 'PLAN', n)            # 'ELECTRICAL LAN', its P dropped
        return ' '.join(fix_word(t) for t in n.split())
    def title_quality(w):
        toks = re.sub(r'[^A-Z0-9. ]', ' ', title_text(w['n'])).split()
        return sum(len(t) for t in toks if known(t)) / max(1, len(w['n'].replace(' ', ''))) + w['score']
    titles = []
    if len(letters) >= 20 and not (tiny and gl):
        # big lettering reads best small (and whole: a title can be longer than a reading tile); read it at a few
        # sizes and keep, for each spot, the reading that makes the most sense
        cands = []
        for sc in (1.5, 2.0, 2.5):
            cands += [w for w in ocr.merge_same_line(ocr._read_area(letters, region, page.rotation, sc / zoom, turns=(0,), least=8.0 * zoom), zoom)
                      if w['size'] >= 12 * zoom and len(re.sub(r'[^A-Z0-9]', '', w['n'])) >= 6 and w['score'] >= 0.5]
        for w in sorted(cands, key=title_quality, reverse=True):
            if not any(ocr._overlap(w['bb'], t['bb']) > 0.4 for t in titles):
                titles.append(w)
        titles = [w for w in titles if title_quality(w) >= 1.2]          # mostly real words, read with some confidence
    # a typed sheet title ('1 1ST LEVEL ELECTRICAL PLAN'): exact already
    # Only the big lettering: 'REFER TO STANDARD / ELECTRICAL PLAN FOR / MORE INFORMATION' in a note box is a note.
    # The title's other big lines come with it ('OPT. CHEF'S KITCHEN' over 'ELECTRICAL PLAN').
    fs = lambda w: w.get('fsize') or w['size']
    seeds = [w for w in words if (w.get('typed') or w.get('drawn')) and re.search(r'ELEC|LIGHTING|POWER|LEVEL|FLOOR', w['n'])
             and (re.search(r'\bPLAN\b', w['n']) or (w.get('drawn') and re.search(r'\bRCP\b|CEILING', w['n'])))]
    if seeds:
        top = max(fs(w) for w in seeds); seeds = [w for w in seeds if fs(w) >= 0.8 * top]
        grew = True
        while grew:
            grew = False
            for w in words:
                if not (w.get('typed') or w.get('drawn')) or w in seeds or re.fullmatch(r'[\d ]+', w['n']) or w['n'].startswith('SCALE'): continue
                for t in seeds:
                    h = fs(t)
                    if 0.8 * h <= fs(w) <= 1.25 * h and abs(w['cy'] - t['cy']) < 2.2 * h and \
                            min(w['dbb'][2], t['dbb'][2]) - max(w['dbb'][0], t['dbb'][0]) > -2 * h:
                        seeds.append(w); grew = True; break
    for w in seeds:
        words.remove(w)
        if not any(ocr._overlap(w['bb'], t['bb']) > 0.4 for t in titles):
            w = dict(w); w['n'] = re.sub(r'^\d{1,2} +', '', w['n']); titles.append(w)     # less the detail number in front

    # 3. walls (for turning symbols and telling wall lights from ceiling lights)
    # Some builders (Pulte) draw walls with the same pen as the wiring: find them by shape instead,
    # two straight parallel lines a wall's thickness apart. From here on they count as walls.
    straight_ = lambda p: not is_filled(p) and all(i[0] in ('l', 're', 'qu') for i in p['items'])
    have = paired_walls([p for p in pl if role(p) == 'wall' and straight_(p)], K)
    paired = paired_walls([p for p in elec if straight_(p)], K)
    if len(paired) <= 2 * len(have) + 4: paired = set()        # the wall pen has the walls: these are a few wires side by side
    if paired or wall_faces:          # (walls known from their grey fill: the electrical pen draws the rest of the building too)
        pen_role = role
        # one pen for everything: its wires are the curves; long straight lines and closed outlines on it are the
        # building (exterior faces, fixtures, cabinets, stairs, dimensions), not wiring
        def _plain(p):
            if not straight_(p): return False
            if p.get('closePath') or any(i[0] in ('re', 'qu') for i in p['items']): return True
            r = p['rect']
            if max(r.width, r.height) * K < 18.0: return False
            # a curve the CAD flattened into many short lines bends: it is a wire, not a straight building line
            pts = [p['items'][0][1]] + [i[2] for i in p['items'] if i[0] == 'l']
            # on the file's electrical layer, a run of several short lines is a wire's dash, however straight
            if len(pts) >= 4 and (p.get('layer') or '').split('|')[-1].strip().upper().startswith('E-'): return False
            if len(pts) >= 4:
                a, b = pts[0], pts[-1]; L = math.hypot(b.x - a.x, b.y - a.y)
                if L > 1 and max(abs((q.x - a.x) * (b.y - a.y) - (q.y - a.y) * (b.x - a.x)) / L for q in pts) > max(1.5, 0.05 * L): return False
            return True
        plain = {id(p) for p in elec if id(p) not in paired and _plain(p)}
        role = lambda p: 'wall' if id(p) in paired else 'misc' if id(p) in plain else pen_role(p)
        # (no layers in the file to tell them by, below: the short bits that carry on from the building's lines are it too)
        if paired and not tiny and not any((p.get('layer') or '').split('|')[-1].strip().upper().startswith('E-') for p in pl):
            joined = joined_on([p for p in pl if id(p) in paired or id(p) in plain or pen_role(p) in ('wall', 'opening', 'casework')],
                               [p for p in elec if id(p) not in paired and id(p) not in plain])
            plain |= joined
    # CAD layers, where the file has them: the electrical pen on a building or dimension layer (a door swing,
    # a centerline) is the drawing, never a wire
    _lay = lambda p: (p.get('layer') or '').split('|')[-1].strip().upper()
    if any(_lay(p).startswith('E-') for p in pl):
        def _arch(p):
            n = _lay(p); return n.startswith(('A-', 'S-', 'L-', 'C-')) or 'DIM' in n
        layer_role = role
        role = lambda p: 'misc' if layer_role(p) == 'electrical' and _arch(p) else layer_role(p)
    def shows(p):
        """It prints: a white box behind a label (white fill, white or no outline) hides what's under it, it's no wall."""
        white = lambda c: c is None or min(c) >= 0.95
        return (p['type'] in ('s', 'fs') and not white(p.get('color'))) or (p['type'] in ('f', 'fs') and not white(p.get('fill')))
    walls = sample_lines([p for p in pl if role(p) == 'wall' and not is_filled(p) and shows(p)])
    faces = sample_lines([p for p in pl if role(p) in ('wall', 'opening', 'casework') and not is_filled(p) and shows(p)
                          and all(i[0] in ('l', 're', 'qu') for i in p['items'])])
    # (the white box behind a GFCI or 220V written beside a symbol is not the wall it sits on)
    anyline, anydir = sample_lines_dir([p for p in pl if role(p) not in ('electrical', 'remove') and shows(p)
                                        and all(i[0] in ('l', 're', 'qu') for i in p['items'])])
    RAYS = ((1, 0), (-1, 0), (0, 1), (0, -1))
    def wall_along(x, y, dx_, dy_, reach=18.0):
        """Distance to the nearest line straight out from (x, y) that crosses the ray square-on.
        Lines closer than 3 or running along the ray are the symbol's own tails, not a wall."""
        if not len(anyline): return None
        rel = anyline - (x, y)
        along = rel[:, 0] * dx_ + rel[:, 1] * dy_; perp = np.abs(rel[:, 0] * dy_ - rel[:, 1] * dx_)
        square = np.abs(anydir[:, 0] * dx_ + anydir[:, 1] * dy_) < 0.35
        m = (along > 3.0) & (along < reach) & (perp < 1.5) & square
        return float(along[m].min()) if m.any() else None
    def facing(x, y, reach=18.0, hint=(), rays=None):
        """Distance to the wall a symbol sits on and the unit direction pointing away from it (page coords).
        Walls are found straight up, down, left or right, so symbols always sit square to them.
        hint: ends of the builder's own stem/tails; a wall right at the end of one wins."""
        # hint is a flat list of stroke end pairs; the longest straight stroke (the stem) speaks first
        segs = sorted(((hint[i], hint[i + 1]) for i in range(0, len(hint) - 1, 2)),
                      key=lambda ab: -math.hypot(ab[1][0] - ab[0][0], ab[1][1] - ab[0][1]))
        for (ax_, ay_), (bx_, by_) in segs:
            sx, sy = bx_ - ax_, by_ - ay_
            if math.hypot(sx, sy) < 6 or min(abs(sx), abs(sy)) * 3 > max(abs(sx), abs(sy)): continue   # short or slanted
            for ex, ey in ((ax_, ay_), (bx_, by_)):
                vx, vy = ex - x, ey - y
                # look along the stem, toward this end of it
                dx_, dy_ = (math.copysign(1, vx or 1), 0) if abs(sx) >= abs(sy) else (0, math.copysign(1, vy or 1))
                dd = wall_along(x, y, dx_, dy_, reach)
                if dd is not None and abs(dd - abs(vx * dx_ + vy * dy_)) < 3.0: return dd, (-dx_, -dy_)
        best = None
        for dx_, dy_ in (rays or RAYS):
            dd = wall_along(x, y, dx_, dy_, reach)
            if dd is not None and (best is None or dd < best[0]): best = (dd, (-dx_, -dy_))
        if best: return best
        d, wp = nearest(faces, x, y)
        ux, uy = x - wp[0], y - wp[1]
        ux, uy = (math.copysign(1, ux), 0) if abs(ux) >= abs(uy) else (0, math.copysign(1, uy))
        return d, (ux, uy)
    def nearest(pts, x, y):
        if len(pts) == 0: return 1e9, (x, y + 1)
        d = np.hypot(pts[:, 0] - x, pts[:, 1] - y); i = int(d.argmin()); return float(d[i]), pts[i]

    used = set()
    RATING_PART = re.compile(r'2[24]0|\b\d{2} ?A\b|[GS]FC')        # bits of a circuit rating ('220V 40A GFCI')
    for h in hits:
        h['mods'] = []; h['shape'] = h['cls']          # what the drawing matched, before notes and walls change it
        for w in words:
            if math.hypot(w['cx'] - h['x'], w['cy'] - h['y']) < 16:
                for m in ('GFI', 'WP', 'DISK', '220', '240', 'CLG'):
                    if m in w['n'].replace(' ', ''):
                        h['mods'].append(m)
                        if not RATING_PART.search(w['n']): used.add(id(w))   # a circuit rating stays as a note
        if h['cls'] in ('ceiling_light', 'wall_light'):
            d, _ = nearest(walls, h['x'], h['y'])
            # a builder's own wall light (a coach light on its stem) reaches the wall a little further out
            lim = max(profile.wall_light_max_dist, h.get('hw', 0) + 3.0) if h['cls'] == 'wall_light' else profile.wall_light_max_dist
            h['cls'] = 'wall_light' if d < lim else 'ceiling_light'
        # a DISK note beside a light changes nothing: the symbol gets the block it was taught as
        # A wall symbol labelled 220V is a 220/240V outlet (its three lines can read as a wall light).
        if h['cls'] in ('outlet', 'wall_light', 'ceiling_light') and ('220' in h['mods'] or '240' in h['mods']):
            h['cls'] = 'outlet_240'
    # "EV READY", "EV OUTLET", "CAR CHARGER", "220V" near a symbol: it is a 220/240V outlet (car charger circuit).
    for w in words:
        t = re.sub(r'[^A-Z0-9 ]', ' ', w['text'].upper())
        ev = re.search(r'\bEV(\b|READY|OUTLET|CHARG)|CHARG', t); volts = re.search(r'\b2[24]0', t)
        if ev or volts:
            cands = [h for h in hits if h['cls'] in ('outlet', 'wall_light', 'ceiling_light', 'outlet_240') and 'GFI' not in h['mods']]
            if cands:
                h = min(cands, key=lambda h: math.hypot(h['x'] - w['cx'], h['y'] - w['cy']))
                if math.hypot(h['x'] - w['cx'], h['y'] - w['cy']) < (45 if ev else 30):
                    h['cls'] = 'outlet_240'
                    # the words stay on the plan as a note ('EV READY', '220V 40A GFCI')
    # "BLK & WIRE FOR CLG. FAN" -> the nearest ceiling light becomes a fan
    for w in words:
        # 'FAN' as the text reader may misread it ('EAN', 'F AN', 'FAM'); or a 'BLK & WIRE FOR CLG' note whose FAN wasn't read
        FANISH = r'\b[FEP] ?[A4] ?[NMH]\b|[FE]AN$'
        if (re.search(FANISH, w['n']) or re.search(r'CLG|CEIL', w['n'])) and id(w) not in used:      # 'BLOCK & WIRE' may be on the line above
            def gap(a, b):          # space between two word boxes (0 when they touch or overlap)
                return math.hypot(max(0.0, a[0] - b[2], b[0] - a[2]), max(0.0, a[1] - b[3], b[1] - a[3]))
            # the rest of the note ("BLK & WIRE"), however the text reader split it into words
            NOTE_WORD = re.compile(r'BLK|BLACK|BLOCK|BL[O0]CK|WIRE|W[I1]R|FOR|CLG|CEIL|FAN|' + FANISH + r'|^[&$+]$|^AND$|^T?BLK')
            group = [w]
            grown = True
            while grown:            # every line of the note, however the text reader split or misread it
                grown = False
                for v in words:
                    if v in group or id(v) in used: continue
                    near = min(gap(v['bb'], g['bb']) for g in group)
                    if near < 12 and (NOTE_WORD.search(v['n']) or len(v['n']) <= 3): group.append(v); grown = True
            alltext = ' '.join(g['n'] for g in group)
            if re.search(FANISH, alltext):
                if not re.search(r'CLG|CEIL|WIRE|W[I1]R|BLK|BL[O0]CK', alltext): continue      # a fan note says to block or wire for it
            elif not (re.search(r'BLK|BLACK|BL[O0]CK', alltext) and re.search(r'WIRE|W[I1]R', alltext)): continue   # no FAN read: it must say BLK & WIRE
            cands = [h for h in hits if h['cls'] in ('ceiling_light', 'disk_light', 'fan')]   # a fan already: its note still takes the wires
            if cands:
                h = min(cands, key=lambda h: math.hypot(h['x'] - w['cx'], h['y'] - w['cy']))
                near_note = math.hypot(h['x'] - w['cx'], h['y'] - w['cy']) < 60
                if not near_note:
                    # a tall note ('BLOCK & / WIRE FOR / FAN') read from its last line: the light is by its first line
                    off = lambda h: min(gap((h['x'], h['y'], h['x'], h['y']), g['bb']) for g in group)
                    ranked = sorted(cands, key=off); h = ranked[0]
                    # a little further off (C426-C bedroom 4: 31 points above the note) when it's plainly the note's
                    # light: the next one is more than twice as far
                    near_note = off(h) < 30 or (off(h) < 45 and (len(ranked) == 1 or off(ranked[1]) > 2 * off(h)))
                if near_note:
                    if h['cls'] != 'fan': h['review'] = 'Turned into a fan from the builder note'
                    h['cls'] = 'fan'; h['mods'].append('note: ' + ' '.join(g['text'] for g in group))
                    for g in group: h.setdefault('note_boxes', []).append(g['bb'])   # wires drawn to the note go to the fan
                    for g in group: used.add(id(g))

    if blank == 'auto':                   # titled a floor plan: it's an electrical plan if switches, outlets and lights are on it
        blank = not shows_electrical(hits)
        blank_found = 'title' if blank else 'symbols'
    if blank: hits = []                   # nothing on a blank plan is a symbol: whatever matched is drawn as it is
    # 4. words -> room names, kept notes, dropped labels
    drops = profile.compiled_drop()
    rooms, notes = [], []
    def rating_text(t):
        """Tidy a circuit rating however it was read: '220V4OAGFCI' -> '220V 40A GFCI'."""
        t = re.sub(r'(2[24]0) ?[VY]? ?(?=\d)', r'\1V ', t)            # '220V4 A' -> '220V 4 A'
        t = re.sub(r'\b(\d)[O0]A', r'\g<1>0A ', t)                     # '4OAGFCI' -> '40A GFCI'
        t = re.sub(r'\b(2[24]0)[VY]?\b', r'\1V', t)
        t = re.sub(r'\b(\d{2}) ?A ?', r'\1A ', t)
        t = re.sub(r'\b[AS]?[GS]FC[I1L]?\b', 'GFCI', re.sub(r'(\d)A([GS]FC)', r'\1A \2', t))
        t = re.sub(r'\b\d\b', '', t)                                 # a lone digit is a half-read amp rating: leave it out
        return re.sub(r'\s+', ' ', t).strip()
    # a room name written on two lines ('COVERED' over 'PATIO') is one name
    big = [w for w in words if id(w) not in used and w['size'] >= profile.room_text_min_size - 0.5 and not w.get('vert')]
    for w in big:
        for v in big:
            if v is w or id(v) in used or id(w) in used: continue
            # (a switch's S under it, read as '1&', is no second line: C426-C pantry)
            if re.fullmatch(r'[\dIl| ]*[&$S][&$S\dIl| ]*', v['n']): continue
            hgt = w['bb'][3] - w['bb'][1]; gap = v['bb'][1] - w['bb'][3]
            if not (-0.2 * hgt <= gap < 0.8 * hgt and abs(v['cx'] - w['cx']) < 0.5 * max(w['bb'][2] - w['bb'][0], v['bb'][2] - v['bb'][0])): continue
            both = w['n'] + ' ' + v['n']
            if difflib.get_close_matches(both, list(profile.room_names), n=1, cutoff=0.8):
                w['n'] = both; w['bb'] = (min(w['bb'][0], v['bb'][0]), w['bb'][1], max(w['bb'][2], v['bb'][2]), v['bb'][3])
                used.add(id(v))
    ratings = {}
    drawn_gone = []; dims = []
    for w in words:
        if id(w) in used: continue
        n = w['n']
        if w.get('drawn'):
            # drawn lettering (Koelbel) on its own is the architect's: sheet references (AA5.01), keynote and finish
            # tags (9.10), the drawing scale, dimensions, and short labels (EQ, HB, PC).
            core = re.sub(r'[^A-Z0-9]', '', n)
            # a feet-inch figure is a dimension, on a ceiling plan too: dropped with its dimension line
            m = re.fullmatch(r"(\d+) ?' ?- ?(\d+)( ?\d+/\d+)? ?\"?", n)
            if m: dims.append(w['bb'])
            if m or SHEET_REF.match(n.replace(' ', '')) or re.fullmatch(r'[\d. ]+', n) or re.match(r'\d+/\d+ ?"', n) \
                    or (len(core) <= 3 and core not in SYMBOL_LABELS) or APPLIANCES.fullmatch(core):
                res.dropped_labels.append(n)
                if SHEET_REF.match(n.replace(' ', '')) or re.fullmatch(r'[\d. ]+', n) or len(core) <= 1:
                    drawn_gone.append(w['bb'])   # its bubble or tag goes too (a lone letter: a grid bubble's)
                continue
        if RATING_PART.search(n):
            # the builder's circuit rating under a 220/240V outlet ('220V 40A GFCI') is kept as one note,
            # however the text reader split or garbled it
            near = [h for h in hits if h['cls'] == 'outlet_240' and math.hypot(h['x'] - w['cx'], h['y'] - w['cy']) < 45]
            if near:
                h = min(near, key=lambda h: math.hypot(h['x'] - w['cx'], h['y'] - w['cy']))
                # a GFCI written beside the next outlet along the counter (no volts or amps of its own) is that
                # outlet's label, not part of the 220/240V outlet's rating
                dh = math.hypot(h['x'] - w['cx'], h['y'] - w['cy'])
                if not re.search(r'2[24]0|\d ?A\b', n) and any(o['cls'] == 'outlet' and math.hypot(o['x'] - w['cx'], o['y'] - w['cy']) < dh for o in hits):
                    near = []
            if near:
                ratings.setdefault(id(h), []).append(w); continue
        if re.fullmatch(r"[&$S\d ]+", n) or DIMENSION.fullmatch(n) or any(p.match(n.replace(' ', '')) or p.match(n) for p in drops):
            res.dropped_labels.append(n); continue
        opt = re.match(r'OPT\.? +', n); rn = n[opt.end():] if opt else n      # 'OPT. DEN': an optional room
        m = difflib.get_close_matches(rn, list(profile.room_names), n=1, cutoff=0.7)
        if not m and len(rn) >= 4:       # a misread ending ('TANG' for TANDEM) is fine when the start is right
            m = [k for k in difflib.get_close_matches(rn, list(profile.room_names), n=1, cutoff=0.6) if k[:3] == rn[:3]]
        if m and w['size'] >= profile.room_text_min_size - 0.5:     # the text reader's box height wobbles a little
            name = profile.room_names[m[0]]
            dr, dm = re.findall(r'\d+', rn), re.findall(r'\d+', m[0])
            if len(dr) == 1 and dr != dm:     # its own number: 'Bath 4' is BATH 4, not the BATH 3 the builder has
                name = re.sub(r'\d+', dr[0], name, count=1) if re.search(r'\d', name) else f'{name} {dr[0]}'
            w['room'] = ('OPT. ' if opt else '') + name; rooms.append(w)
        else:
            # short labels next to a symbol (WP, GFI, GF, 220, Q, 3(T)...) describe the builder's symbol: drop them
            # (a real word or two, like PHOTO CELL by a coach light, is a note and stays)
            core = re.sub(r'[^A-Za-z0-9]', '', n)
            short = len(core) <= 3 or (len(core) <= 5 and (re.search(r'\d', core) or core.upper() in SYMBOL_LABELS))
            # or only symbol labels run together ('WP/GFCI', 'GFI & WP'): the outlet's own marks
            parts = [x for x in re.split(r'[^A-Za-z0-9]+', n.upper()) if x and x not in ('AND',)]
            short = short or (len(parts) >= 2 and all(x in SYMBOL_LABELS or x == 'GFCI' for x in parts))
            if short and any(math.hypot(h['x'] - w['cx'], h['y'] - w['cy']) < 26 for h in hits):
                res.dropped_labels.append(n); continue
            if len(re.sub(r'[^A-Za-z0-9]', '', n)) <= 1:
                res.dropped_labels.append(n); continue       # a lone letter is a stray mark, not a note
            notes.append(w)
    for group in ratings.values():
        group.sort(key=lambda w: (round(w['dbb'][1] / 6), w['dbb'][0]) if not w['vert'] else (round(w['dbb'][0] / 6), -w['dbb'][3]))
        t = rating_text(' '.join(w['n'] for w in group))
        if not re.search(r'2[24]0', t): continue                    # amps alone don't make a rating
        if re.fullmatch(r'2[24]0V?', t):                            # just the volts: the 220/240V outlet's own label
            res.dropped_labels.extend(w['n'] for w in group); continue
        w = dict(group[0]); w['n'] = w['text'] = re.sub(r'\s+', ' ', t).strip(); w.pop('lines', None)
        for v in group[1:]: ocr._absorb(w, v)
        notes.append(w)
    # more lines of a room name, as big as it, right above or under it ('BEDROOM 3' over '/ OPT. GUEST' over 'SUITE',
    # 'BALCONY /' over 'OPT. COVERED PORCH'): they belong to the name and are lettered like it
    for w in rooms:
        if w.get('vert'): continue
        stack = [w]; grown = True
        while grown:
            grown = False
            for v in list(notes):
                if v.get('vert') or v['size'] < 0.85 * w['size'] or v['size'] > 1.25 * w['size']: continue
                hgt = w['bb'][3] - w['bb'][1]
                top, bot = min(stack, key=lambda q: q['bb'][1]), max(stack, key=lambda q: q['bb'][3])
                wide = max(max(q['bb'][2] - q['bb'][0] for q in stack), v['bb'][2] - v['bb'][0])
                if abs(v['cx'] - w['cx']) > 0.6 * wide: continue
                below = -0.2 * hgt <= v['bb'][1] - bot['bb'][3] < 0.8 * hgt
                above = -0.2 * hgt <= top['bb'][1] - v['bb'][3] < 0.8 * hgt
                if below or above:
                    stack.append(v); notes.remove(v); grown = True
        if len(stack) > 1:
            stack.sort(key=lambda q: q['bb'][1])
            w['room_lines'] = [q['room'] if q is w else q['n'] for q in stack]
            w['room_c'] = ((min(q['bb'][0] for q in stack) + max(q['bb'][2] for q in stack)) / 2,
                           (stack[0]['bb'][1] + stack[-1]['bb'][3]) / 2)
    notes = ocr.stack_lines(notes, zoom)
    # a note the box cuts through (its letters run on past the box's edge: the room size and floor of the room
    # next door, a cut-off CO/SD) belongs to what's outside the box: it goes
    def _crosses(r):
        return max(r.width, r.height) < 14 and (r.x0 < region[0] < r.x1 or r.x0 < region[2] < r.x1 or r.y0 < region[1] < r.y1 or r.y0 < region[3] < r.y1)
    cut_bits = [p['rect'] for p in allp if _crosses(p['rect'])]
    if cut_bits:
        def _cut(w):
            b = w['bb']; g = (b[0] - 1.5, b[1] - 1.5, b[2] + 1.5, b[3] + 1.5)
            return sum(1 for r in cut_bits if r.x0 <= g[2] and r.x1 >= g[0] and r.y0 <= g[3] and r.y1 >= g[1]) >= 2
        for w in [w for w in notes if _cut(w) and not re.match(r'\s*SC', ' '.join(w.get('lines', [w['n']])))]:   # (the title's scale line stays)
            notes.remove(w); res.dropped_labels.append(' '.join(w.get('lines', [w['n']])))
    # a smoke/CO detector's 'CO/SD.' label misread or cut short ('COIS', 'CO/S'): the symbol says it already
    for w in [w for w in notes if re.fullmatch(r"C[O0] ?[/I1l|]? ?S ?[D0]?\.?", ' '.join(w.get('lines', [w['n']])).strip())]:
        notes.remove(w); res.dropped_labels.append(' '.join(w.get('lines', [w['n']])))
    # a room's size ('21'-6" X 21'-6"') isn't an electrical note
    ROOM_SIZE = re.compile(r"\d+ ?'? ?- ?\d+ ?\"? ?[X×] ?\d+ ?'? ?- ?\d+")
    for w in list(notes):
        ls = [ln for ln in w.get('lines', [w['n']]) if not ROOM_SIZE.search(ln)]
        if len(ls) == len(w.get('lines', [w['n']])): continue
        res.dropped_labels.append(' '.join(w.get('lines', [w['n']])))
        if ls and not all(re.fullmatch(r'CARPET|TILE|VINYL|LVP|WOOD|HARDWOOD|CONC\.?|CONCRETE', ln.strip()) for ls_ in [ls] for ln in ls_):
            w['lines'] = ls
        else: notes.remove(w)
    blank_gone = []
    if blank:                             # a blank plan keeps only its ceiling heights ('9'-0" CLG.', 'VAULTED CLG.')
        keep = [w for w in notes if ceiling_note(' '.join(w['lines']))]
        blank_gone = [w['bb'] for w in notes if not any(w is k for k in keep)]
        for w in notes:
            if not any(w is k for k in keep): res.dropped_labels.append(' '.join(w['lines']))
        notes = keep
    # a note about an outlet whose leader points at what reads as a light ('PRE WIRE FOR FUTURE OUTLET' at a J box):
    # the builder's own symbol stays as drawn, with its letter; only its wires are redrawn
    # Same for a note about junction boxes ('INSTALL SEPARATE JUNCTION BOXES...' with leaders to two J's): the J boxes
    # stay J boxes. A boxed note's leaders can start at its frame and bend once: follow them.
    LIGHTS = ('ceiling_light', 'disk_light', 'wall_light', 'pendant')
    segs = []
    for p in pl:
        it = p['items']
        if not 1 <= len(it) <= 3 or any(i[0] != 'l' for i in it) or is_filled(p): continue
        segs.append(((it[0][1].x, it[0][1].y), (it[-1][-1].x, it[-1][-1].y)))
    for w in notes:
        txt = ' '.join(w.get('lines', [w['n']]))
        jbox = bool(re.search(r'JUNCTION|J-?BOX', txt))
        if 'OUTLET' not in txt and not jbox: continue
        bb = w['bb']
        def to_box(q): return math.hypot(max(0.0, bb[0] - q[0], q[0] - bb[2]), max(0.0, bb[1] - q[1], q[1] - bb[3]))
        tips, starts = [], []
        for a, b in segs:
            for near_, far_ in ((a, b), (b, a)):
                if to_box(near_) <= (14 if jbox else 6):
                    if math.hypot(a[0] - b[0], a[1] - b[1]) >= 10: tips.append(far_)
                    if jbox: starts.append(far_)
        for st in starts:                       # one bend
            for a, b in segs:
                for near_, far_ in ((a, b), (b, a)):
                    if math.hypot(near_[0] - st[0], near_[1] - st[1]) <= 1.5 and math.hypot(a[0] - b[0], a[1] - b[1]) >= 10:
                        tips.append(far_)
        for far_ in tips:
            for h in hits:
                if (h['cls'] in LIGHTS or (jbox and h['cls'] not in ('switch', 'dimmer', 'smoke', 'co_smoke'))) \
                        and math.hypot(h['x'] - far_[0], h['y'] - far_[1]) <= h.get('hw', 8) + 12:   # (its arrowhead between)
                    h['as_drawn'] = True
    for h in hits:
        if h.get('as_drawn'):
            for v in words:
                if abs(v['cx'] - h['x']) <= h.get('hw', 8) and abs(v['cy'] - h['y']) <= h.get('hh', 8) and v not in notes:
                    v = dict(v); v['lines'] = [v['n']]; notes.append(v)

    # builder settings: symbol kinds LET leaves off this builder's plans (their wires go too)
    OUTSIDE_ROOMS = ('GARAGE', 'TANDEM', 'PATIO', 'PORCH', 'DECK')
    def outside_or_garage(h):
        if 'WP' in h['mods']: return True
        if not rooms: return False
        r = min(rooms, key=lambda w: math.hypot(w['cx'] - h['x'], w['cy'] - h['y']))
        return any(k in r['room'] for k in OUTSIDE_ROOMS)
    hidden = set()
    for i, h in enumerate(hits):
        c = h['cls']
        if c in ('outlet', 'switched_outlet', 'ceiling_outlet', 'floor_outlet'):
            if profile.outlets == 'none' or (profile.outlets == 'outside' and not outside_or_garage(h)): hidden.add(i)
        elif c in ('smoke', 'co_smoke') and not profile.detectors: hidden.add(i)
        elif c == 'exhaust_fan' and not profile.exhaust_fans: hidden.add(i)
    # a symbol with its own OPT. label ('OPT. PRE-WIRE' under a fan) is an option: leave it, its wires and the label off
    if not getattr(profile, 'optional_items', False) and hits:
        for w in list(notes):
            # just 'OPT.' or 'OPT. PRE-WIRE' (not an area note like 'OPT. 4TH GARAGE BAY')
            lab = ' '.join(t for t in w.get('lines', [w['n']]) if not DIMENSION.fullmatch(t.strip()))   # a dimension stacked under it isn't part of it
            if not re.fullmatch(r'OPT(ION(AL)?)?\.?( ?(PRE ?-? ?WIRE[D]?|ONLY))?', lab.strip()): continue
            bb = w['bb']
            def gap(h): return math.hypot(max(0.0, bb[0] - h['x'], h['x'] - bb[2]), max(0.0, bb[1] - h['y'], h['y'] - bb[3]))
            i = min(range(len(hits)), key=lambda i: gap(hits[i]))
            if gap(hits[i]) < max(36.0 if hits[i]['cls'] == 'fan' else 24.0, hits[i].get('hw', 0) + 12.0):   # under a fan's blades
                hidden.add(i); notes.remove(w); res.dropped_labels.append(w['n'])
            else:
                # nothing matched there: the option is drawn in dashes (Pulte's optional fan). The tight cluster of
                # short electrical strokes by the label is that drawing; leave it off with the label
                f = dashed_drawing(bb, [p for p in pl if role(p) == 'electrical'])
                if f:
                    hits.append(f); hidden.add(len(hits) - 1); notes.remove(w); res.dropped_labels.append(w['n'])
    # a switch whose only wires are on a left-off layer is the option's switch (the pendants' or a pre-wired fan's)
    if dropped_paths and not getattr(profile, 'optional_items', False):
        def _ends(p):
            it = [i for i in p['items'] if i[0] in ('l', 'c')]
            if not it: return []
            a, b = it[0][1], it[-1][-1]
            return [] if abs(a.x - b.x) + abs(a.y - b.y) < 0.2 else [(a.x, a.y), (b.x, b.y)]   # closed: a symbol
        dro = np.array([e for p in dropped_paths if 'DIM' not in (p.get('layer') or '').upper() for e in _ends(p)] or np.zeros((0, 2)))
        kep = np.array([e for p in pl if role(p) == 'electrical' for e in _ends(p)] or np.zeros((0, 2)))
        def _d(E, h): return float(np.hypot(E[:, 0] - h['x'], E[:, 1] - h['y']).min()) if len(E) else 1e9
        for i, h in enumerate(hits):
            # the left-off wire starts right at it, and nothing kept starts as close
            if h['cls'] in ('switch', 'dimmer') and i not in hidden and _d(dro, h) <= 8.0 * zoom and _d(dro, h) + 1.0 < _d(kep, h):
                hidden.add(i)

    # 5. which paths stay
    progress('Cleaning')
    # (settled from here on, and asked for the same paths many times over)
    _role, _roles = role, {}
    def role(p):
        r = _roles.get(id(p))
        if r is None: r = _roles[id(p)] = _role(p)
        return r
    radius = {'switch': 5.5, 'dimmer': 5.5, 'smoke': 9.5, 'co_smoke': 9.5}
    removed = {'symbol parts': 0, 'text strokes': 0, 'loose glyphs': 0, 'removed pens': 0,
               'symbols left off (builder settings)': len(hidden)}
    if removed_hatch: removed['hatching'] = removed_hatch
    # an S that is a letter of a word written in the room ('CO/SD.' by a detector), with no wall to sit on, is no switch
    def letter_at(w, x, y):
        """The letters of word w that lie at (x, y) (one either side too: a letter's place is read only roughly)."""
        (a0, a1), _ = ocr._axes(w); t = w['n'].replace(' ', '')
        if a1 - a0 < 1 or not t: return t
        dx_, dy_ = ocr._disp(x, y, page.rotation); along = -dy_ if w['vert'] else dx_
        k = int((along - a0) / (a1 - a0) * len(t))
        return t[max(0, k - 1):k + 2]
    for i, h in enumerate(hits):
        if h['cls'] not in ('switch', 'dimmer') or i in hidden: continue
        inw = [w for w in words if w['bb'][0] <= h['x'] <= w['bb'][2] and w['bb'][1] <= h['y'] <= w['bb'][3]
               and len(w['n']) >= 3 and re.search(r'[A-RT-Z]', w['n'])]
        # (on a wall, or right on the word's S: still a switch; another of its letters ('CO/SD.': its O) never is)
        if inw and (facing(h['x'], h['y'])[0] > 18 or any(not re.search(r'[S$5]', letter_at(w, h['x'], h['y'])) for w in inw)):
            hidden.add(i); removed['letters taken for switches'] = removed.get('letters taken for switches', 0) + 1
    # Containment tests done in bulk with numpy: a plan can have tens of thousands of
    # paths and thousands of symbol hits or words, and a Python double loop over them
    # takes minutes.
    R = np.array([[p['rect'].x0, p['rect'].y0, p['rect'].x1, p['rect'].y1] for p in pl], float).reshape(-1, 4)
    def contained(boxes):
        out = np.zeros(len(R), bool)
        if len(boxes) == 0 or len(R) == 0: return out
        B = np.asarray(boxes, float)
        for i in range(0, len(R), 2000):
            r = R[i:i + 2000, None, :]
            out[i:i + 2000] = ((r[..., 0] >= B[:, 0]) & (r[..., 2] <= B[:, 2]) &
                               (r[..., 1] >= B[:, 1]) & (r[..., 3] <= B[:, 3])).any(axis=1)
        return out
    not_it = set()               # (hits that no wire brings back, if left off)
    s_ink = 0.0                  # (how much of the builder's pen a switch's S has on this sheet, where that's known)
    if tiny and len(R):
        from planclean.hatch import light_fill
        # a symbol read off a few dots of the hatch, or off nothing (a triangle's corner): none of the builder's
        # electrical strokes is there
        pen = np.array([role(p) == 'electrical' or (is_filled(p) and pen_key(p) != 'fill #ffffff' and not light_fill(p)) for p in pl], bool)
        for i, h in enumerate(hits):
            if i in hidden or h.get('bar') or h.get('as_drawn') or h.get('tdir') or h.get('blades'): continue
            w, v = h.get('hw', 5) + 1.0, h.get('hh', 5) + 1.0
            if not (pen & (R[:, 0] >= h['x'] - w) & (R[:, 2] <= h['x'] + w) & (R[:, 1] >= h['y'] - v) & (R[:, 3] <= h['y'] + v)).any():
                hidden.add(i); removed['marks taken for symbols'] = removed.get('marks taken for symbols', 0) + 1
        # a stove's burner is a ring like a can's, without the can's square, and a wire's arrowhead a bit like a small
        # outlet: far less of the builder's pen than the sheet's own cans and outlets have
        def penned(h):
            w, v = h.get('hw', 5), h.get('hh', 5); tot = 0.0
            for k in np.nonzero((R[:, 0] <= h['x'] + w) & (R[:, 2] >= h['x'] - w) & (R[:, 1] <= h['y'] + v) & (R[:, 3] >= h['y'] - v))[0]:
                if role(pl[k]) != 'electrical' or pl[k]['type'] != 's': continue
                for q in polylines(pl[k]):
                    for a, b in zip(q, q[1:]):
                        if abs((a[0] + b[0]) / 2 - h['x']) <= w and abs((a[1] + b[1]) / 2 - h['y']) <= v: tot += math.hypot(a[0] - b[0], a[1] - b[1])
            return tot
        for kinds in (('recessed_can',), ('outlet', 'switched_outlet')):
            inked = [(i, penned(h)) for i, h in enumerate(hits) if h['cls'] in kinds and i not in hidden]
            usual = [v for i, v in inked if hits[i]['cls'] == kinds[0]]
            if len(usual) < 5: continue
            usual = float(np.median(usual))
            for i, v in inked:
                if v < 0.6 * usual and hits[i]['score'] < 0.95:
                    hidden.add(i); not_it.add(i); removed['marks taken for symbols'] = removed.get('marks taken for symbols', 0) + 1
        # a detector's letters are a word's too ('MICRO', 'GD'): a detector itself reads far better than those
        for i, h in enumerate(hits):
            if h['cls'] in ('smoke', 'co_smoke') and h['score'] < 0.75 and i not in hidden:
                hidden.add(i); not_it.add(i); removed['marks taken for symbols'] = removed.get('marks taken for symbols', 0) + 1
        # a switch right on its S (its picture's match can sit beside it), and each S once
        sb_ = [b for b in sb if 9 <= max(b[2] - b[0], b[3] - b[1]) <= 11.7 and 4.5 <= min(b[2] - b[0], b[3] - b[1]) <= 7.6]
        sw_ = [i for i, h in enumerate(hits) if h['cls'] in ('switch', 'dimmer') and i not in hidden and not h.get('tdir')]
        for i in sw_:
            h = hits[i]
            at = min(((max(abs((b[0] + b[2]) / 2 - h['x']), abs((b[1] + b[3]) / 2 - h['y'])), (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
                      for b in sb_), default=None)
            if at and at[0] <= 6.0 and (at[0] <= 3.0 or (detect.score_at(img, region, examples, 'switch', *at[1:], search=1.5) or (0,))[0] >= min(0.6, h['score'] - 0.05)):
                h['x'], h['y'] = at[1:]
            else:
                not_it.add(i)
                if h['score'] < 0.5: hidden.add(i)
        # (and nothing with less of the builder's pen on it than an S: a jamb, a 3, a grid line's end, a bit of hatch)
        inked = {i: penned(hits[i]) for i in sw_ if i not in hidden}
        usual = [v for i, v in inked.items() if hits[i]['score'] >= 0.75 and i not in not_it]
        if len(usual) >= 3:
            usual = s_ink = float(np.median(usual))
            for i, v in inked.items():
                if v < 0.82 * usual and hits[i]['score'] < 0.8:
                    hidden.add(i); not_it.add(i); removed['marks taken for symbols'] = removed.get('marks taken for symbols', 0) + 1
        for i in sorted(sw_, key=lambda i: -hits[i]['score']):
            if i not in hidden and any(j != i and j not in hidden and (hits[j]['score'], -j) > (hits[i]['score'], -i)
                                       and math.hypot(hits[j]['x'] - hits[i]['x'], hits[j]['y'] - hits[i]['y']) < 4.0 for j in sw_):
                hidden.add(i); not_it.add(i)
        # a light on a wall that reads as well as a wall light as it does as a pendant
        for h in hits:
            if h['cls'] == 'pendant' and h['score'] < 0.75 and facing(h['x'], h['y'])[0] <= 9:
                m = detect.score_at(img, region, examples, 'wall_light', h['x'], h['y'], search=2.5, scan=True)
                if m and m[0] >= max(0.6, h['score'] - 0.03): h.update(cls='wall_light', score=m[0])
        # an S in a gang whose match slid onto the S beside it
        mid = lambda b: ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        for b in sb_ * 2:          # (twice: along the gang from the ones found)
            x, y = mid(b)
            seen = [h for i, h in enumerate(hits) if h['cls'] in ('switch', 'dimmer') and i not in hidden]
            if any(math.hypot(h['x'] - x, h['y'] - y) < 5.0 for h in seen): continue
            if not any(math.hypot(h['x'] - x, h['y'] - y) <= 14 and min(abs(h['x'] - x), abs(h['y'] - y)) <= 1.5
                       and (abs(h['y'] - y) <= 1.5) == (b[2] - b[0] < b[3] - b[1]) for h in seen): continue
            m = detect.score_at(img, region, examples, 'switch', x, y, search=2.5)
            if m and m[0] >= 0.6:
                hits.append(dict(cls='switch', score=m[0], x=x, y=y, hw=m[3], hh=m[4], scores={}, mods=[], shape='switch'))
        # the ceiling fan's hub read as a light, or as less: its blades are there
        for i, h in enumerate(hits):
            if h['cls'] in ('ceiling_light', 'pendant', 'recessed_can', 'outlet') and not h.get('bar_light') and not h.get('as_drawn') \
                    and 'fan' not in (getattr(profile, 'not_used', None) or []):
                hub = h['cls'] in ('ceiling_light', 'pendant') and i not in hidden
                m = detect.score_at(img, region, examples, 'fan', h['x'], h['y'], search=2.5, scan=True)
                if m and m[0] >= (0.65 if hub else 0.7) and max(m[3], m[4]) >= 16 and max(m[3], m[4]) >= 1.5 * max(h.get('hw', 5), h.get('hh', 5)):
                    h.update(cls='fan', score=m[0], x=m[1], y=m[2], hw=m[3], hh=m[4]); hidden.discard(i)
        # an outlet in a square (in a floor or a counter), its small picture passed over by the sheet-wide search
        flat = [(min(a.x, b.x), max(a.x, b.x), a.y) for p in allp if p['type'] == 's' and len(p['items']) == 1 and p['items'][0][0] == 'l' and pen_of(p) == 'electrical'
                for a, b in [p['items'][0][1:3]] if abs(a.y - b.y) < 0.2 and 9 <= abs(a.x - b.x) <= 18 and in_region(p, region)]
        def ring_with_lines(cx, cy, r_):
            """A ring filling most of a square, and two level (or upright) lines across it, in the builder's pen."""
            on = set(); level, up = set(), set()
            for k in np.nonzero((R[:, 0] >= cx - r_ - 6) & (R[:, 2] <= cx + r_ + 6) & (R[:, 1] >= cy - r_ - 6) & (R[:, 3] <= cy + r_ + 6))[0]:
                if role(pl[k]) != 'electrical' or pl[k]['type'] != 's': continue
                for q in polylines(pl[k]):
                    for (ax, ay), (bx, by) in zip(q, q[1:]):
                        for s in (0.0, 0.25, 0.5, 0.75, 1.0):
                            x, y = ax + s * (bx - ax) - cx, ay + s * (by - ay) - cy
                            if 0.65 * r_ <= math.hypot(x, y) <= 0.95 * r_: on.add(int((math.atan2(y, x) + math.pi) / (2 * math.pi) * 16) % 16)
                        if abs(ay - by) < 0.2 and abs(ax - bx) >= r_ and abs(ay - cy) < 0.5 * r_: level.add(round(ay))
                        if abs(ax - bx) < 0.2 and abs(ay - by) >= r_ and abs(ax - cx) < 0.5 * r_: up.add(round(ax))
            return len(on) >= 14 and max(len(level), len(up)) >= 2
        for k, (l0, l1, t0) in enumerate(flat):      # (x0, y0 are the box's own corner: every place is measured from it)
            for u0, u1, t1 in flat[k + 1:]:
                if abs(u0 - l0) > 0.7 or abs(u1 - l1) > 0.7 or abs(abs(t1 - t0) - (l1 - l0)) > 1.0: continue
                cx, cy, r_ = (l0 + l1) / 2, (t0 + t1) / 2, (l1 - l0) / 2
                inside = [i for i, h in enumerate(hits) if i not in hidden and max(abs(h['x'] - cx), abs(h['y'] - cy)) <= r_]
                if any(hits[i]['cls'] != 'outlet' or hits[i]['score'] >= 0.75 for i in inside): continue
                m = {c: detect.score_at(img, region, examples, c, cx, cy, search=2.5, scan=True, turned=True) for c in ('floor_outlet', 'ceiling_outlet')}
                m = {c: v for c, v in m.items() if v}
                if not m: continue
                c = max(m, key=lambda c: m[c][0] + (0.05 if c == 'floor_outlet' else 0))
                if m[c][0] < 0.6:
                    # (a note's arrow drawn across it spoils the match: its ring and its two lines are there all the same)
                    if inside or not ring_with_lines(cx, cy, r_): continue
                    m[c] = (0.6, cx, cy) + tuple(m[c][3:])
                    hidden |= {i for i, h in enumerate(hits) if h['score'] < 0.7 and max(abs(h['x'] - cx), abs(h['y'] - cy)) <= r_ + 3}
                hidden |= set(inside)
                hits.append(dict(cls=c, score=m[c][0], x=cx, y=cy, hw=m[c][3], hh=m[c][4], scores={}, mods=[], shape=c))
    # wires drawn solid, each one curve of short strokes end to end (from the sheet as drawn: a stroke of a wire
    # crossing a wall can have gone with the lines inside the wall)
    curves = []
    def off_box(h, pt):
        """How far a point is outside a symbol's box."""
        return max(abs(h['x'] - pt[0]) - max(h.get('hw', 5), 4.0), abs(h['y'] - pt[1]) - max(h.get('hh', 5), 4.0))
    if tiny and not blank and len(R):
        here = {id(p) for p in pl} | set(hatch_gone)
        curves = wiring.drawn_curves([(id(p), (p['items'][0][1].x, p['items'][0][1].y), (p['items'][0][2].x, p['items'][0][2].y))
                                      for p in allp if id(p) in here and pen_of(p) == 'electrical' and len(p['items']) == 1 and p['items'][0][0] == 'l'])
        for p in allp:          # (a run out to an arrow is one smooth curve)
            if id(p) in here and p['type'] == 's' and any(i[0] == 'c' for i in p['items']) and pen_of(p) == 'electrical':
                qs = wiring.pieces_of(polylines(p))
                if len(qs) == 1 and wiring.open_curve(qs[0]): curves.append(([id(p)], qs[0]))
        # a vanity bar has its wire (a window's pane, as white and as thin, has none)
        ends = [e for _, P in curves if float(np.hypot(*np.diff(P, axis=0).T).sum()) >= 40 for e in (P[0], P[-1])]
        for i, h in enumerate(hits):
            if h.get('bar') and len(ends) and not any(off_box(h, e) <= 4.0 for e in ends): hidden.add(i)
        # a wire ending where nothing was found: a symbol the search passed over is there, if one matches well
        for _, P in curves:
            if float(np.hypot(*np.diff(P, axis=0).T).sum()) < 40: continue
            for e, q in ((P[0], P[2]), (P[-1], P[-3])):
                if any(i not in hidden and off_box(h, e) <= 4.5 for i, h in enumerate(hits)): continue
                L_ = math.hypot(e[0] - q[0], e[1] - q[1]) or 1.0
                c_ = (e[0] + 4 * (e[0] - q[0]) / L_, e[1] + 4 * (e[1] - q[1]) / L_)
                m = {c: detect.score_at(img, region, examples, c, *c_, search=5, scan=True) for c in {x.cls for x in examples} if c not in ('smoke', 'co_smoke')}
                m = {c: v for c, v in m.items() if v and v[0] >= 0.7}
                if not m: continue
                c = max(m, key=lambda c: m[c][0]); v = m[c]
                f = dict(cls=c, score=min(v[0], 0.74), x=v[1], y=v[2], hw=v[3], hh=v[4], scores={}, mods=[], shape=c)
                # (drawn there, not a bit of hatch or the wire's arrow: a switch has its S, the rest a good length of pen)
                if c in ('switch', 'dimmer'):
                    s_ = [b for b in sb_ if b[0] - 1 <= v[1] <= b[2] + 1 and b[1] - 1 <= v[2] <= b[3] + 1]
                    v = detect.score_at(img, region, examples, c, *mid(s_[0]), search=1.5) if s_ else None
                    if not v or v[0] < 0.7: continue
                    f['x'], f['y'] = mid(s_[0])
                elif penned(f) < 35: continue
                if any(i not in hidden and math.hypot(h['x'] - v[1], h['y'] - v[2]) < 6 for i, h in enumerate(hits)): continue
                hits.append(f)
    def reach(h, k):
        # the builder's symbol as big as the taught picture that matched it (a disk light with long spokes), else the usual size
        r = radius.get(h['cls'], 7.5)
        if h['cls'] == 'fan' and id(h) in hidden_ids: return max(r, min(h.get(k, 0), 30.0), 28.0)   # a left-off fan's blades reach far out
        if h.get('bar_light'): return h[k] + 1.5              # the long light's whole outline
        if h.get('blades'): return h[k] + 1.0                 # the fan's whole drawing, blades and all
        return max(r, min(h.get(k, 0) + 1.0, 16.0)) if h['cls'] not in ('switch', 'dimmer') else r   # +1: the match can sit a point off
    hidden_ids = {id(hits[i]) for i in hidden}
    fan_parts = set().union(*[h.get('parts', set()) for h in hits]) if hits else set()
    hit_boxes = [(h['x'] - reach(h, 'hw'), h['y'] - reach(h, 'hh'), h['x'] + reach(h, 'hw'), h['y'] + reach(h, 'hh'))
                 if not h.get('as_drawn') else (1e9, 1e9, 1e9, 1e9) for h in hits]
    room_ids = {id(w) for w in rooms}
    word_boxes, word_boxes_ext = [], []
    for w in words:
        pad = 4.0 if id(w) in room_ids else 0.8; b = w['bb']
        ex = ey = 0.0
        nch = len(re.sub(r'\s', '', w['text']))
        if nch >= 3:     # reach two letters past each end along the line of text: the reader can drop an end letter
            bw, bh = b[2] - b[0], b[3] - b[1]
            if bw >= bh: ex = 2 * bw / nch
            else: ey = 2 * bh / nch
        # a doubtful 2-3 letter read (switch '$$' as 'DS') erases nothing, nor a switch's own S and stem read as
        # letters ('1&', C426-C pantry, read off its light too: its wire runs through them)
        on_switch = len(w['n'].replace(' ', '')) <= 3 and re.fullmatch(r'[\dIl|&$S ]+', w['n']) and re.search(r'[&$S]', w['n']) \
            and any(h['cls'] in ('switch', 'dimmer') and b[0] <= h['x'] <= b[2] and b[1] <= h['y'] <= b[3] for h in hits)
        if ((nch <= 3 and w['score'] < 0.7) or on_switch) and id(w) not in room_ids:
            b, pad, ex, ey = (1e9, 1e9, 1e9, 1e9), 0.0, 0.0, 0.0
        word_boxes.append((b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad))
        word_boxes_ext.append((b[0] - pad - ex, b[1] - pad - ey, b[2] + pad + ex, b[3] + pad + ey))
    boxed = contained([b for h, b in zip(hits, hit_boxes) if tiny and h['cls'] in ('floor_outlet', 'ceiling_outlet')])   # (its square's sides)
    in_hit, in_word, in_word_ext = contained(hit_boxes), contained(word_boxes), contained(word_boxes_ext)
    arch = set(); as_mark = set()    # (as_mark: symbols left off because they read as the architect's marks)
    if gl:
        # the architect's marks around the lettering dropped (and around single letters and digits the reader
        # passes over: grid bubbles, keynote triangles): bubbles, flags, tags, clouds, with their leaders and grid lines
        from .marks import frames_and_leaders
        lone = [p for p in gl if id(p) not in glyph_ids and len(p['items']) >= 6 and max(p['rect'].width, p['rect'].height) <= 20 * zoom]
        mpl, mrole = true_size(pl, role, zoom); small = lambda bs: [tuple(v / zoom for v in b) for b in bs]
        arch, framed, fboxes = frames_and_leaders(mpl, mrole, small(drawn_gone + [tuple(p['rect']) for p in lone]),
                                          keep={k for k in range(len(pl)) if in_hit[k]}, wire_runs=bool(tiny))
        fboxes = [tuple(v * zoom for v in b) for b in fboxes]
        glyph_ids |= {id(lone[n - len(drawn_gone)]) for n in framed if n >= len(drawn_gone)}     # the bubble's letter goes with it
        for p in lone:                    # and the number over a sheet reference in its bubble
            c = ((p['rect'].x0 + p['rect'].x1) / 2, (p['rect'].y0 + p['rect'].y1) / 2)
            if any(b[0] <= c[0] <= b[2] and b[1] <= c[1] <= b[3] for b in fboxes): glyph_ids.add(id(p))
        from .marks import clouds, dimension_lines
        arch |= clouds(mpl, mrole, keep={k for k in range(len(pl)) if in_hit[k]})
        if dims: arch |= dimension_lines(mpl, mrole, small(dims), keep={k for k in range(len(pl)) if in_hit[k]})
        from .marks import section_bars
        arch |= section_bars(mpl, mrole, keep={k for k in range(len(pl)) if in_hit[k]})
        # a 'symbol' that is only the architect's marks (the end of a grid line, where a grid line crosses a leader,
        # a bubble) isn't one: left off, and its lines go with the marks
        if hits:
            # a glyph inside a found symbol (the S in a smoke detector's octagon, a can's filled square) is that
            # symbol's own: its outline isn't a bubble round a stray letter
            # and lettering read off the symbols themselves (a row of switch S's read as 'SSS') isn't either
            def in_symbol(r):
                cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
                return any((b[0] <= cx <= b[2] and b[1] <= cy <= b[3]) or (r[0] <= hits[i]['x'] <= r[2] and r[1] <= hits[i]['y'] <= r[3])
                           for i, b in enumerate(hit_boxes) if i not in hidden)
            free, _, _ = frames_and_leaders(mpl, mrole, small([r for r in drawn_gone + [tuple(p['rect']) for p in lone] if not in_symbol(r)]), wire_runs=bool(tiny))
            free |= clouds(mpl, mrole)
            for i, b in enumerate(hit_boxes):
                if i in hidden or hits[i].get('bar'): continue      # (a vanity bar is a white fill: no lines of its own)
                ink = [k for k, p in enumerate(pl) if b[0] <= p['rect'].x0 and p['rect'].x1 <= b[2] and b[1] <= p['rect'].y0
                       and p['rect'].y1 <= b[3] and not is_filled(p) and max(p['rect'].width, p['rect'].height) >= 1.0]
                near = [k for k, p in enumerate(pl) if k in free and p['rect'].x0 <= b[2] and p['rect'].x1 >= b[0]
                        and p['rect'].y0 <= b[3] and p['rect'].y1 >= b[1]]
                # (a switch in a gang, its S's a few points apart, is one of them even under a revision triangle)
                gang = hits[i]['cls'] in ('switch', 'dimmer') and any(
                    j != i and j not in hidden and hits[j]['cls'] in ('switch', 'dimmer') and
                    math.hypot(hits[j]['x'] - hits[i]['x'], hits[j]['y'] - hits[i]['y']) <= 12.0 for j in range(len(hits)))
                if near and not gang and sum(k in free for k in ink) >= 0.6 * max(1, len(ink)):
                    hidden.add(i); as_mark.add(i); removed['marks taken for symbols'] = removed.get('marks taken for symbols', 0) + 1
                    arch |= set(near)
                elif len(ink) <= 2 and all(len(pl[k]['items']) == 1 and pl[k]['items'][0][0] == 'l' for k in ink):
                    # nothing in it but a straight line or two (where grid lines end): no symbol there
                    hidden.add(i); as_mark.add(i); removed['marks taken for symbols'] = removed.get('marks taken for symbols', 0) + 1
        # a ceiling height's tag (a little square, two corners filled) beside its height
        for w in notes:
            if not w.get('ceiling'): continue
            b = w['bb']; h = b[3] - b[1]
            sq = [k for k, p in enumerate(pl) if is_filled(p) and len(p['items']) == 4 and max(p['rect'].width, p['rect'].height) <= 2 * h
                  and p['rect'].x0 < b[2] + 3 * h and p['rect'].x1 > b[0] - 3 * h and p['rect'].y0 < b[3] + 2 * h and p['rect'].y1 > b[1] - 2 * h
                  and not (b[0] <= p['rect'].x0 and p['rect'].x1 <= b[2] and b[1] <= p['rect'].y0 and p['rect'].y1 <= b[3])]
            if not sq: continue
            tb = (min(pl[k]['rect'].x0 for k in sq) - 1, min(pl[k]['rect'].y0 for k in sq) - 1,
                  max(pl[k]['rect'].x1 for k in sq) + 1, max(pl[k]['rect'].y1 for k in sq) + 1)
            arch |= {k for k, p in enumerate(pl) if tb[0] <= p['rect'].x0 and p['rect'].x1 <= tb[2] and tb[1] <= p['rect'].y0 and p['rect'].y1 <= tb[3]}
    if blank:                             # every word that isn't a room name or a ceiling height left: so do its leaders
        kept_bb = [w['bb'] for w in rooms] + [w['bb'] for w in notes]
        inside = lambda w, b: b[0] - 1 <= w['cx'] <= b[2] + 1 and b[1] - 1 <= w['cy'] <= b[3] + 1
        blank_gone = blank_gone + [w['bb'] for w in words if not any(inside(w, b) for b in kept_bb)]
    blank_leaders = blank_leaders_of(pl, blank_gone, role) if blank_gone else set()
    hxy = np.array([[h['x'], h['y']] for h in hits], float).reshape(-1, 2)
    def near_hit(pt, r):
        if len(hxy) == 0: return -1
        d = np.hypot(hxy[:, 0] - pt[0], hxy[:, 1] - pt[1]); i = int(d.argmin())
        return i if d[i] <= r else -1
    STEM_R = 15.0
    STEMMED = ('outlet', 'outlet_240', 'switched_outlet', 'switch', 'dimmer')
    def crosses(ax_, ay_, bx_, by_, h):
        """A straight piece running through a symbol's centre (an outlet's bar, a switch's stem drawn through its S)."""
        L = math.hypot(bx_ - ax_, by_ - ay_)
        if L < 1: return False
        t = ((h['x'] - ax_) * (bx_ - ax_) + (h['y'] - ay_) * (by_ - ay_)) / L ** 2
        return 0.1 < t < 0.9 and abs((bx_ - ax_) * (h['y'] - ay_) - (by_ - ay_) * (h['x'] - ax_)) / L <= 1.5
    def long_stem(a, b):
        """An outlet or switch's own straight stroke that the nearest-symbol test misses (American Legend): one running
        through its centre with both ends close (a GFI's bar, whose far end is nearer the light beside it), or one set
        out from its wall (a GFI on a vanity) reaching it on a longer stem, in line with its centre, out to a wall or
        counter face. The symbol's index, or -1."""
        if tiny: return -1
        L = math.hypot(b.x - a.x, b.y - a.y)
        for near_, far_ in ((a, b), (b, a)):
            i = near_hit((near_.x, near_.y), 9.0)
            if i < 0 or hits[i]['cls'] not in STEMMED: continue
            h = hits[i]
            if crosses(a.x, a.y, b.x, b.y, h) and max(math.hypot(a.x - h['x'], a.y - h['y']), math.hypot(b.x - h['x'], b.y - h['y'])) <= STEM_R:
                return i
            if not STEM_R <= L <= 40.0: continue
            ux, uy = (far_.x - near_.x) / L, (far_.y - near_.y) / L
            if abs(ux * (h['y'] - near_.y) - uy * (h['x'] - near_.x)) > 1.5: continue     # not in line with its centre
            if math.hypot(far_.x - h['x'], far_.y - h['y']) <= math.hypot(near_.x - h['x'], near_.y - h['y']): continue
            if nearest(faces, far_.x, far_.y)[0] <= 1.5: return i
        return -1
    LIGHTS_T = ('recessed_can', 'ceiling_light', 'pendant', 'disk_light')
    stems = []                       # (end point the wiring may attach to, hit index)
    hint_ends = {}                   # hit index -> ends of its stem / tail strokes (they point at the wall)
    def trim(piece):
        """Cut out the segments of a wire that belong to a symbol (stem, tails, crosshair)."""
        if len(hxy) == 0: return [piece]
        d = np.hypot(piece[:, None, 0] - hxy[None, :, 0], piece[:, None, 1] - hxy[None, :, 1])
        d[:, [i for i, h in enumerate(hits) if h['cls'] in ('smoke', 'co_smoke')]] = 1e9   # wires pass by detectors untouched
        idx = d.argmin(axis=1)
        # a switch's own strokes are tiny: a wire leaving it only passes close by (two switches stacked a few
        # points apart each start a wire right beside the other)
        # (on a sheet drawn in tiny strokes a light has no stem or tails: only what lies on it is its own, and a
        # wire to the next light can pass close by)
        rad = np.array([7.0 if hits[i]['cls'] in ('switch', 'dimmer') else
                        min(STEM_R, max(hits[i].get('hw', 5), hits[i].get('hh', 5)) + 3.0) if tiny and hits[i]['cls'] in LIGHTS_T else STEM_R
                        for i in idx])
        near = d[np.arange(len(piece)), idx] <= rad
        seg = np.hypot(*np.diff(piece, axis=0).T)
        # both ends at the same symbol; the bits of a curved wire that swing past a symbol are short: keep them
        drop = near[:-1] & near[1:] & (idx[:-1] == idx[1:]) & (seg >= 3.0)
        if not tiny:     # a piece running right through an outlet or switch, both ends close: its stem (the wire goes on from there)
            for i in range(len(seg)):
                if drop[i] or idx[i] != idx[i + 1]: continue
                h = hits[idx[i]]
                if h['cls'] in STEMMED and d[i, idx[i]] <= STEM_R and d[i + 1, idx[i]] <= STEM_R \
                        and crosses(piece[i][0], piece[i][1], piece[i + 1][0], piece[i + 1][1], h):
                    drop[i] = True
        if not drop.any(): return [piece]
        out, cur = [], [piece[0]]
        for i, dr in enumerate(drop):
            if dr:
                if len(cur) > 1: out.append(np.array(cur)); stems.append((tuple(cur[-1]), int(idx[i])))
                elif i > 0 and not drop[i - 1]: pass
                cur = [piece[i + 1]]
                if i + 1 < len(drop) and not drop[i + 1]: stems.append((tuple(piece[i + 1]), int(idx[i])))
            else:
                cur.append(piece[i + 1])
        if len(cur) > 1: out.append(np.array(cur))
        for i in np.nonzero(drop)[0]:
            hint_ends.setdefault(int(idx[i]), []).extend([tuple(piece[i]), tuple(piece[i + 1])])
        removed['symbol parts'] += int(drop.sum())
        return out
    def full_circle(p):
        """A closed path made only of curves: a burner or other round drawing, never a wire."""
        it = p['items']
        if len(it) < 2 or any(i[0] != 'c' for i in it): return False
        a, b = it[0][1], it[-1][-1]
        return math.hypot(a.x - b.x, a.y - b.y) < 0.2
    def smooth_dash(p):
        """A short dash of a curved wire: one open run of segments, end to end, bending gently.
        (Letter strokes left outside word boxes turn sharply or branch.)"""
        it = p['items']
        if any(i[0] != 'l' for i in it): return False
        pts = [it[0][1]]
        for i in it:
            if math.hypot(i[1].x - pts[-1].x, i[1].y - pts[-1].y) > 0.05: return False
            pts.append(i[2])
        if math.hypot(pts[0].x - pts[-1].x, pts[0].y - pts[-1].y) < 2.0: return False
        turn = 0.0
        for a, b, c in zip(pts, pts[1:], pts[2:]):
            u = math.atan2(b.y - a.y, b.x - a.x); v = math.atan2(c.y - b.y, c.x - b.x)
            t = abs((v - u + math.pi) % (2 * math.pi) - math.pi)
            if t > math.radians(30): return False
            turn += t
        return turn < math.radians(50)
    wire_pieces = []                 # connected polylines of the kept electrical paths
    kept_verbatim = set()
    def title_box(t):          # a letter's width past each end: a trailing dash, a dropped end letter
        b = t['bb']; e = 1.2 * t['size']
        return (b[0] - 2 - e, b[1] - 2, b[2] + 2 + e, b[3] + 2) if b[2] - b[0] >= b[3] - b[1] else (b[0] - 2, b[1] - 2 - e, b[2] + 2, b[3] + 2 + e)
    in_title = contained([title_box(t) for t in titles])
    def underline(r):
        """A long thin bar running along a title, just beside it."""
        for t in titles:
            b = t['bb']; tw, th = b[2] - b[0], b[3] - b[1]
            if tw >= th and r.height < 5 and r.width > 0.5 * tw and r.x0 < b[2] and r.x1 > b[0] and -14 < r.y0 - b[3] < 14 + th: return True
            if th > tw and r.width < 5 and r.height > 0.5 * th and r.y0 < b[3] and r.y1 > b[1] and -14 - tw < r.x0 - b[0] < 14 + tw: return True
        return False
    # the dashes of a long dashed line (a tray ceiling, a soffit) that runs past a symbol stay: they're part of
    # the line, not of the symbol
    dash_keep = set()
    _runs = {}
    for k, p in enumerate(pl):
        it = p['items']
        # (on a sheet drawn in tiny strokes the builder's cabinet dashes are in the wiring pen)
        if len(it) != 1 or it[0][0] != 'l' or role(p) not in (('misc', 'opening', 'electrical') if tiny else ('misc', 'opening')): continue
        a, b = it[0][1], it[0][2]
        e_ = 'e' if role(p) == 'electrical' else ''
        if abs(a.y - b.y) < 0.2 and 1.0 < abs(a.x - b.x) < 12: _runs.setdefault(('h' + e_, round(a.y * 2)), []).append((min(a.x, b.x), max(a.x, b.x), k))
        elif abs(a.x - b.x) < 0.2 and 1.0 < abs(a.y - b.y) < 12: _runs.setdefault(('v' + e_, round(a.x * 2)), []).append((min(a.y, b.y), max(a.y, b.y), k))
    for key_, segs in _runs.items():
        segs.sort(); grp = [segs[0]]
        for sg in segs[1:] + [None]:
            if sg is not None and sg[0] - grp[-1][1] < 10: grp.append(sg); continue
            if key_[0][-1] == 'e':
                # wiring pen: only true dashes (a straight wire in pieces runs end to end), even and evenly spaced
                L = [g[1] - g[0] for g in grp]; G = [b[0] - a[1] for a, b in zip(grp, grp[1:])]
                if len(grp) >= 5 and min(G) >= 1.0 and max(L) - min(L) <= 0.3 * max(L) and max(G) - min(G) <= 0.35 * max(G):
                    dash_keep.update(g[2] for g in grp)
            elif len(grp) >= 6 and grp[-1][1] - grp[0][0] > 50: dash_keep.update(g[2] for g in grp)
            elif len(grp) >= 5 and grp[-1][1] - grp[0][0] > 25:
                # a short dashed edge (an appliance's box by its outlet): five or more even dashes, evenly spaced
                L = [g[1] - g[0] for g in grp]; G = [b[0] - a[1] for a, b in zip(grp, grp[1:])]
                if max(L) - min(L) <= 0.15 * max(L) and min(G) > 0.3 and max(G) - min(G) <= 0.25 * max(G) + 0.2:
                    dash_keep.update(g[2] for g in grp)
            if sg is not None: grp = [sg]
    # what the builder drew on a wall, door, window or dashed-below layer is the building, never part of a symbol or a label
    # (a wall's end cap by a door is as short as a letter's stroke, and a switch sits right by it)
    for k, p in enumerate(pl):
        n = (p.get('layer') or '').upper().split('|')[-1]
        if n.startswith('A-') and any(t in n for t in ('WALL', 'DOOR', 'WINDOW', 'WDW', 'DASH')): dash_keep.add(k)
    # a taught fan's blades: each blade's two long straight sides point at the fan's centre, side by side.
    # (one long stroke by a symbol reads as a wire; these are the builder's fan, out to its taught size)
    blade_sides = set()
    taught_fans = [h for h in hits if h['cls'] == 'fan' and not h.get('blades') and not h.get('as_drawn') and h.get('hw', 0) > 16]
    if taught_fans:
        def radial(k):
            it = pl[k]['items']
            if len(it) != 1 or it[0][0] != 'l' or role(pl[k]) not in ('electrical', 'misc'): return None
            a, b = it[0][1], it[0][2]; L = math.hypot(b.x - a.x, b.y - a.y)
            if L < 6: return None
            for f in taught_fans:
                R = max(f['hw'], f.get('hh', 0)) + 2
                da, db = math.hypot(a.x - f['x'], a.y - f['y']), math.hypot(b.x - f['x'], b.y - f['y'])
                if max(da, db) > R or min(da, db) < 6: continue
                ux, uy = (b.x - a.x) / L, (b.y - a.y) / L
                off = (f['x'] - a.x) * uy - (f['y'] - a.y) * ux          # how far the stroke's line passes from the centre
                if abs(off) < 8: return (id(f), ux, uy, off, L)
            return None
        rad = {k: v for k in range(len(pl)) if k not in dash_keep for v in [radial(k)] if v}
        for k, (f, ux, uy, off, L) in rad.items():
            for j, (g, vx, vy, off2, L2) in rad.items():
                # its partner: the blade's other side, parallel, on the other side of the centre line, about as long
                if j != k and g == f and abs(ux * vy - uy * vx) < 0.17 and off * off2 * (ux * vx + uy * vy) < 0 \
                        and 2.0 < abs(off - off2 * (ux * vx + uy * vy)) < 14 and abs(L - L2) < 0.35 * max(L, L2):
                    blade_sides.add(k); break
        # and each blade's rounded end, which joins the outer ends of its two sides
        ends = [(q.x, q.y) for k in blade_sides for q in pl[k]['items'][0][1:3]]
        def at_end(q): return any(math.hypot(q.x - x, q.y - y) < 1.5 for x, y in ends)
        for k, p in enumerate(pl):
            it = p['items']
            if k in blade_sides or k in dash_keep or not ends or role(p) not in ('electrical', 'misc'): continue
            if max(p['rect'].width, p['rect'].height) > 20 or not (len(it) >= 2 or it[0][0] == 'c'): continue
            if at_end(it[0][1]) and at_end(it[-1][-1]): blade_sides.add(k)
    # outside the building there is only the architect's notation: grid lines (long dashes, out past the walls),
    # and leaders out to bubbles and notes. (drawn-in-strokes sheets: their notation is in the same thin pen as wires)
    outside = set(); grid = set()
    if tiny and poche:
        bx0 = min(p['rect'].x0 for p in poche); by0 = min(p['rect'].y0 for p in poche)
        bx1 = max(p['rect'].x1 for p in poche); by1 = max(p['rect'].y1 for p in poche)
        def out_by(q): return max(bx0 - q.x, q.x - bx1, by0 - q.y, q.y - by1)
        straight = {}
        for k, p in enumerate(pl):
            it = p['items']
            if len(it) != 1 or it[0][0] != 'l' or role(p) not in ('electrical', 'misc', 'wall'): continue
            a, b = it[0][1], it[0][2]
            if role(p) == 'wall' and max(out_by(a), out_by(b)) <= 8 * zoom: continue   # (a wall's face: only one far out past them)
            if math.hypot(b.x - a.x, b.y - a.y) >= 3 * zoom: straight[k] = (a, b)
        # grid lines: long dashes in a row (with short ones between), the row running out past the walls
        # (a slab's thinner edge along one isn't its dash)
        pw = lambda k: round(pl[k].get('width') or 0, 2)
        rows = {}
        for k, (a, b) in straight.items():
            if abs(a.y - b.y) < 0.2: rows.setdefault(('h', round(a.y * 2), pw(k)), []).append((min(a.x, b.x), max(a.x, b.x), k))
            elif abs(a.x - b.x) < 0.2: rows.setdefault(('v', round(a.x * 2), pw(k)), []).append((min(a.y, b.y), max(a.y, b.y), k))
        for segs in rows.values():
            longs = sorted(g for g in segs if g[1] - g[0] >= 10 * zoom)
            if len(longs) < 2: continue
            grp = [longs[0]]; spans = []
            for sg in longs[1:] + [None]:
                if sg is not None and sg[0] - grp[-1][1] < 30 * zoom: grp.append(sg); continue
                if len(grp) >= 2 and grp[-1][1] - grp[0][0] >= 40 * zoom and any(y[0] - x[1] >= zoom for x, y in zip(grp, grp[1:])) \
                        and any(out_by(q) > 2 * zoom for g in grp for q in straight[g[2]]):
                    spans.append((grp[0][0], max(g[1] for g in grp)))
                if sg is not None: grp = [sg]
            if spans:      # the same grid line across the building: its long dashes, and the short ones between them
                lo, hi = min(x for x, _ in spans), max(y for _, y in spans)
                grid.update(g[2] for g in segs if g[1] - g[0] >= 15 * zoom or (g[0] >= lo - 30 * zoom and g[1] <= hi + 30 * zoom))
        outside |= grid
        # leaders: a straight stroke out past the walls, not to a symbol and not turning into another line
        # (its bubble or note is gone), and the short stroke it bends from
        ends = [(q.x, q.y, k) for k, p in enumerate(pl) if p['items'] and p['items'][0][0] in ('l', 'c') and p['items'][-1][0] in ('l', 'c')
                for q in (p['items'][0][1], p['items'][-1][-1])]
        cells = {}
        for x, y, j in ends: cells.setdefault((int(x // 2), int(y // 2)), []).append((x, y, j))
        def no_corner(q, k):      # (an outline out past the walls, a deck or a stoop, turns a corner into another line)
            cx, cy = int(q.x // 2), int(q.y // 2)
            a, b = straight[k]; L = math.hypot(b.x - a.x, b.y - a.y)
            def turns(j):
                c, d = straight[j]; M = math.hypot(d.x - c.x, d.y - c.y)
                return abs((b.x - a.x) * (d.y - c.y) - (b.y - a.y) * (d.x - c.x)) > 0.2 * L * M
            return not any(j != k and j in straight and j not in outside and math.hypot(x - q.x, y - q.y) < 1.0 and turns(j)
                           for i in (-1, 0, 1) for m in (-1, 0, 1) for x, y, j in cells.get((cx + i, cy + m), ()))
        def carries_on(q, k):     # (a wire drawn in short straight pieces, out to a light past the walls, runs on from here)
            cx, cy = int(q.x // 2), int(q.y // 2)
            return tiny and any(j != k and math.hypot(x - q.x, y - q.y) < 0.3 for i in (-1, 0, 1) for m in (-1, 0, 1)
                                for x, y, j in cells.get((cx + i, cy + m), ()))
        for k, (a, b) in straight.items():
            if k in outside or k in dash_keep: continue
            for o, i in ((a, b), (b, a)):
                if out_by(o) > 3 * zoom and (out_by(i) > -45 * zoom or out_by(o) > 8 * zoom) and near_hit((o.x, o.y), 6) < 0 and no_corner(o, k) \
                        and not (carries_on(o, k) and carries_on(i, k) and math.hypot(o.x - i.x, o.y - i.y) < 12):
                    outside.add(k)
                    for j, (c, d) in straight.items():
                        if j in outside or j == k or j in dash_keep: continue
                        for e, f in ((c, d), (d, c)):
                            if math.hypot(e.x - i.x, e.y - i.y) < 1.0 and math.hypot(f.x - e.x, f.y - e.y) < 45 * zoom:
                                outside.add(j); break
                    break
        # a title's or a bubble's circle, out on its own past the building
        for k, p in enumerate(pl):
            r = p['rect']
            if max(r.width, r.height) <= 50 * zoom and any(i[0] == 'c' for i in p['items']) \
                    and max(bx0 - r.x1, r.x0 - bx1, by0 - r.y1, r.y0 - by1) > 5:
                outside.add(k)
    # an outline out past the walls (a slab, a deck): long straight lines that turn a corner into another line at
    # both ends, three or more of them joined, is drawing, not a leader (a note's arrow may end on it)
    outline = set()
    if tiny and (arch or outside):
        def seg(k, p):
            it = p['items']
            if role(p) not in ('misc', 'electrical') or k in grid or len(it) != 1 or it[0][0] != 'l': return None
            a, b = it[0][1], it[0][2]; L = math.hypot(b.x - a.x, b.y - a.y)
            return (a, b, L) if L >= 20 else None
        S_ = {k: g for k, p in enumerate(pl) if (g := seg(k, p))}
        cell = {}
        for k, (a, b, L) in S_.items():
            for q in (a, b): cell.setdefault((int(q.x // 4), int(q.y // 4)), []).append((k, q))
        def corner(k, q):
            a, b, L = S_[k]; out = []
            for i in (-1, 0, 1):
                for m in (-1, 0, 1):
                    for j, e in cell.get((int(q.x // 4) + i, int(q.y // 4) + m), ()):
                        if j == k or math.hypot(e.x - q.x, e.y - q.y) > 1.5: continue
                        c, d, M = S_[j]
                        if abs((b.x - a.x) * (d.y - c.y) - (b.y - a.y) * (d.x - c.x)) > 0.5 * L * M: out.append(j)
            return out
        both = {}
        for k in arch | outside:
            if k in S_ and S_[k][2] >= 60:
                ca, cb = corner(k, S_[k][0]), corner(k, S_[k][1])
                if ca and cb: both[k] = ca + cb
        adj = {}
        for k, js in both.items():
            for j in js: adj.setdefault(k, set()).add(j); adj.setdefault(j, set()).add(k)
        seen = set()
        for k in both:
            if k in seen: continue
            comp = {k}; todo = [k]
            while todo:
                for j in adj.get(todo.pop(), ()):
                    if j not in comp: comp.add(j); todo.append(j)
            seen |= comp
            if sum(S_[j][2] >= 60 for j in comp) >= 3: outline |= comp
        # and the rest of it: a line with a corner at one end that runs out by another of its lines at the other (a step
        # in the slab hides the last of it), and a short jog between it and a wall
        wl = [p['rect'] for p in pl if role(p) == 'wall' and len(p['items']) == 1 and p['items'][0][0] == 'l']
        on_wall = lambda q: any(r.x0 - 1 <= q.x <= r.x1 + 1 and r.y0 - 1 <= q.y <= r.y1 + 1 for r in wl)
        for _ in range(4):
            on_it = [S_[k] for k in outline if k in S_]
            if not on_it: break
            def by(q, tol, but=None):
                for a, b, L in on_it:
                    t_ = max(0.0, min(1.0, ((q.x - a.x) * (b.x - a.x) + (q.y - a.y) * (b.y - a.y)) / L ** 2))
                    if math.hypot(a.x + t_ * (b.x - a.x) - q.x, a.y + t_ * (b.y - a.y) - q.y) <= tol: return True
                return False
            level = lambda k: min(abs(S_[k][0].x - S_[k][1].x), abs(S_[k][0].y - S_[k][1].y)) < 0.3      # (a slanted one: a note's leader)
            more = {k for k in (arch | outside) - outline if k in S_ and S_[k][2] >= 20 and level(k)
                    and all(corner(k, q) or by(q, 4.0) or on_wall(q) for q in S_[k][:2]) and any(by(q, 4.0) for q in S_[k][:2])}
            if not more: break
            outline |= more
    # wires drawn solid, each one curve of short strokes end to end: read whole, before any stroke of one is taken for
    # a leader, a letter or a symbol's stem
    drawn_wires = []                 # (symbol or -1, symbol or -1, the builder's curve)
    drawn_k = set()
    if tiny and not blank and len(hxy):
        LIT_ = ('recessed_can', 'ceiling_light', 'pendant', 'disk_light', 'wall_light', 'fan', 'exhaust_fan')
        def wire_end(P_):
            """The symbol a drawn wire's end is at (a light or a switch before an outlet beside it), or -1."""
            pt, frm = P_[0], P_[len(P_) // 2]; best, bd = -1, 1e9
            for i, h in enumerate(hits):
                if h['cls'] in ('smoke', 'co_smoke') or h.get('as_drawn') or (i in hidden and i in not_it): continue
                # (right at its box: a builder's wire stops at the symbol's edge, or runs in to its middle)
                off = off_box(h, pt)
                if h.get('bar_light') and over_bar(h, pt, frm): continue
                if off > (5.5 if h['cls'] in ('switch', 'dimmer') else 2.5 if h['cls'] == 'recessed_can' else 4.0): continue
                d = math.hypot(h['x'] - pt[0], h['y'] - pt[1])
                d += (0.0 if h['cls'] in LIT_ + ('switch', 'dimmer') else 6.0) + (8.0 if i in as_mark else 0.0)
                if d < bd: best, bd = i, d
            if best < 0:                       # (stopping short of its switch, an arrowhead between)
                n = 3 if len(P_) > 3 else len(P_) - 1
                u = (pt[0] - P_[n][0], pt[1] - P_[n][1]); L_ = math.hypot(*u) or 1.0; u = (u[0] / L_, u[1] / L_)
                for i, h in enumerate(hits):
                    if h['cls'] not in ('switch', 'dimmer') or i in hidden: continue
                    v = (h['x'] - pt[0], h['y'] - pt[1]); t = v[0] * u[0] + v[1] * u[1]
                    if 0 < t <= 24 and abs(v[0] * u[1] - v[1] * u[0]) <= 6 and t < bd: best, bd = i, t
            return best
        def over_bar(h, pt, frm):
            """A wire running over a long light and out its other side, to the outlet there."""
            k, f = (0, 'x') if h['hw'] < h['hh'] else (1, 'y')
            if (pt[k] - h[f]) * (frm[k] - h[f]) >= 0 or abs(pt[k] - h[f]) < 0.6 * min(h['hw'], h['hh']): return False
            return any(g is not h and i not in hidden and off_box(g, pt) <= 2.5 for i, g in enumerate(hits))
        def door_swing(P):
            """A quarter circle whose middle and one end lie on a door's leaf."""
            f = wiring.fit(P)
            if not f or f[0] != 'arc' or not 75 <= (f[5] - f[4]) % 360 <= 105: return False
            c, r_ = f[1:3], f[3]
            for p in pl:
                b = p['rect']
                if min(b.width, b.height) > 5 or abs(max(b.width, b.height) - r_) > 0.15 * r_ + 2: continue
                on = lambda q: b.x0 - 4 <= q[0] <= b.x1 + 4 and b.y0 - 4 <= q[1] <= b.y1 + 4
                if on(c) and (on(P[0]) or on(P[-1])): return True
            return False
        def at_light(ks, P):
            """Cut where one wire ends at a light and the next starts there, drawn one after the other: the curve turns
            sharper at the light than anywhere along it."""
            V = np.diff(P, axis=0); a = np.arctan2(V[:, 1], V[:, 0]); turn = np.abs((np.diff(a) + np.pi) % (2 * np.pi) - np.pi)
            sharp = max(math.radians(12.0), 2.0 * float(np.median(turn)))
            if len(ks) != len(P) - 1: return [(ks, P)]        # (one smooth curve)
            for n in np.argsort(-turn):
                if turn[n] < sharp: break
                q = P[n + 1]
                if min(float(np.hypot(*(q - e))) for e in (P[0], P[-1])) < 12.0: continue
                if any(h['cls'] in LIT_ and math.hypot(h['x'] - q[0], h['y'] - q[1]) <= max(h.get('hw', 5), h.get('hh', 5)) + 2.0 for h in hits):
                    return at_light(ks[:n + 1], P[:n + 2]) + at_light(ks[n + 1:], P[n + 1:])
            return [(ks, P)]
        for ks, P in [c for ks_, P_ in curves for c in at_light(ks_, P_)]:
            ia, ib = wire_end(P), wire_end(P[::-1])
            if ia < 0 and ib < 0 or ia == ib or door_swing(P) or all(k in glyph_ids for k in ks): continue
            long_ = float(np.hypot(*np.diff(P, axis=0).T).sum())
            if long_ < 40 and (ia < 0 or ib < 0) and (long_ < 25 or hits[max(ia, ib)]['cls'] not in LIT_): continue
            if long_ < 40 and all(i >= 0 and hits[i]['cls'] in ('switch', 'dimmer') for i in (ia, ib)): continue     # (the S's own loop)
            drawn_wires.append((ia, ib, P)); drawn_k.update(ks)
            # the builder ran a wire to it: a symbol after all, not a mark
            for i, o in ((ia, ib), (ib, ia)):
                if i in as_mark and o >= 0 and o not in hidden and long_ >= 40 and i not in not_it: hidden.discard(i)
    buttons = set()
    if tiny:
        from . import tidy
        arch |= tidy.height_markers(pl, role); buttons = tidy.push_buttons(pl, role, in_hit)
    def at_edge(it):
        return any(min(abs(q.x - region[0]), abs(q.x - region[2]), abs(q.y - region[1]), abs(q.y - region[3])) <= 1.5 for q in it[1:3])
    for k, p in enumerate(pl):
        rl = role(p); r = p['rect']
        if id(p) in drawn_k: continue                            # drawn again as a wire below
        if k in buttons:
            for q in polylines(p): res.lines.append(('electrical', [tx(*v) for v in q], False))
            kept_verbatim.add(k); continue
        if k in blade_sides:
            removed['symbol parts'] += 1; continue
        if k in marks:
            removed['section marks'] = removed.get('section marks', 0) + 1; continue
        if id(p) in glyph_ids:
            removed['text strokes'] += 1; continue           # drawn lettering: what's kept of it is written as text
        if (k in arch or k in outside) and k not in outline:
            removed['architect marks'] = removed.get('architect marks', 0) + 1; continue
        if rl == 'remove': removed['removed pens'] += 1; continue
        if tiny and rl in ('electrical', 'misc') and len(p['items']) == 1 and p['items'][0][0] == 'l' \
                and max(r.width, r.height) >= 12 and min(r.width, r.height) < 1 and at_edge(p['items'][0]):
            # a grid line running in from its bubble outside the box (the bubble and the rest of the line are cut off)
            removed['architect marks'] = removed.get('architect marks', 0) + 1; continue
        if k in blank_leaders:
            removed['note leaders'] = removed.get('note leaders', 0) + 1; continue
        if blank and rl == 'electrical': rl = 'misc'      # no wiring on a blank plan: the builder's thin pen is just drawing
        if p.get('fill') in (None, (1.0, 1.0, 1.0)) and p.get('color') in (None, (1.0, 1.0, 1.0)):
            removed['removed pens'] += 1; continue           # white on white (a mask behind a label): invisible
        if titles and rl != 'electrical' and (in_title[k] or underline(r)):
            removed['text strokes'] += 1; continue           # the builder's sheet title: written as clean text
        if id(p) in fan_parts:
            removed['symbol parts'] += 1; continue           # a fan's hub and blades (one can read as a bit of wall)
        if in_hit[k] and k not in dash_keep and is_filled(p) and max(r.width, r.height) < 25:
            removed['symbol parts'] += 1; continue           # a filled symbol (smoke detector dot), whatever its pen
        if rl in ('electrical', 'misc', 'opening'):
            # long single strokes are wiring that just touches the symbol: keep them
            if in_hit[k] and k not in dash_keep and (boxed[k] or not (rl == 'electrical' and len(p['items']) == 1 and max(r.width, r.height) > 7)):
                removed['symbol parts'] += 1; continue
            # a short straight stroke with both ends at one symbol is part of it
            # (a switch's stem, a light's crosshair, an outlet's tails)
            if len(p['items']) == 1 and p['items'][0][0] == 'l' and len(hxy) and k not in dash_keep:
                a, b = p['items'][0][1], p['items'][0][2]
                ia, ib = near_hit((a.x, a.y), STEM_R), near_hit((b.x, b.y), STEM_R)
                if ia >= 0 and ia == ib and tiny and hits[ia]['cls'] in LIGHTS_T + ('switch', 'dimmer'):
                    # (no stem: only what lies on it. A switch's S has just a tick to its wall)
                    rr_ = 7.0 if hits[ia]['cls'] in ('switch', 'dimmer') else max(hits[ia].get('hw', 5), hits[ia].get('hh', 5)) + 3.0
                    if max(math.hypot(a.x - hits[ia]['x'], a.y - hits[ia]['y']), math.hypot(b.x - hits[ia]['x'], b.y - hits[ia]['y'])) > rr_: ia = -1
                if not (ia >= 0 and ia == ib):
                    ia = long_stem(a, b)
                    ib = ia
                if ia >= 0 and ia == ib:
                    h = hits[ia]
                    far = (a.x, a.y) if math.hypot(a.x - h['x'], a.y - h['y']) >= math.hypot(b.x - h['x'], b.y - h['y']) else (b.x, b.y)
                    hint_ends.setdefault(ia, []).extend([(a.x, a.y), (b.x, b.y)])
                    stems.append((far, ia)); removed['symbol parts'] += 1; continue
        if tiny and rl == 'electrical' and k in dash_keep:
            for q in polylines(p): res.lines.append(('misc', [tx(*v) for v in q], False))
            kept_verbatim.add(k); continue                   # a cabinet's dashed edge in the wiring pen (by its labels too)
        if rl == 'electrical':
            # just past a word's ends only letter shapes go (a dropped end letter), never a wire's dashes
            wire_bit = tiny and id(p) not in tiny and (p.get('width') or 0) >= 0.3 and len(p['items']) == 1 \
                and p['items'][0][0] == 'l' and max(r.width, r.height) >= 5   # (letters here are drawn in tiny strokes)
            if not wire_bit and (in_word[k] or (in_word_ext[k] and len(p['items']) >= 2 and not smooth_dash(p) and not full_circle(p))):
                removed['text strokes'] += 1; continue
            if len(p['items']) >= 2 and max(r.width, r.height) < 9 and not any(i[0] == 'c' for i in p['items']) \
                    and not smooth_dash(p):
                removed['loose glyphs'] += 1; continue
        if rl == 'electrical' and not full_circle(p):     # a circle that isn't a symbol (burner) is drawn as is
            for q in wiring.pieces_of(polylines(p)): wire_pieces += trim(q)
            continue
        if rl == 'misc' and k not in dash_keep and len(p['items']) == 1 and p['items'][0][0] == 'l' and max(r.width, r.height) < 6 \
                and near_hit(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2), 28) >= 0:
            removed['stray letters'] = removed.get('stray letters', 0) + 1; continue   # a stroke of a label by a symbol
        out_role = rl; kept_verbatim.add(k)
        for q in polylines(p):
            res.lines.append((out_role, [tx(*v) for v in q], is_filled(p) and len(q) > 2))

    # the builder's grey wall fill, kept as the walls' grey (it shows every wall, even where a face line is missing)
    from .vec import contours
    for n, p in enumerate(poche):         # (each fill numbered: its rings go together, a hole in it stays a hole)
        for q in contours(p): res.lines.append(('poche', [tx(*v) for v in q], n + 1))
    # what the builder had that is not in the result as-is (for the 'show what was removed' view)
    # (not a white mask: a fill with no outline that hides what's under it, like the box behind a tub, never shows on paper)
    _ink = {}
    def mask(p):
        if p.get('type') != 'f' or p.get('fill') is None or min(p['fill']) < 0.95 or page.rotation: return False
        if 'im' not in _ink:              # the sheet as printed, to see whether its edges show
            import pymupdf as _pm
            _ink['z'] = 4.0; _ink['o'] = (region[0], region[1])
            pix = page.get_pixmap(clip=_pm.Rect(*region), matrix=_pm.Matrix(4, 4), colorspace=_pm.csGRAY, alpha=False)
            _ink['im'] = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
        im, z, (ox, oy) = _ink['im'], _ink['z'], _ink['o']; r = p['rect']
        pts = [(r.x0 + (r.x1 - r.x0) * t / 20, y) for t in range(21) for y in (r.y0, r.y1)] + \
              [(x, r.y0 + (r.y1 - r.y0) * t / 20) for t in range(21) for x in (r.x0, r.x1)]
        dark = 0
        for x, y in pts:
            i, j = int((y - oy) * z), int((x - ox) * z)
            win = im[max(i - 2, 0):i + 3, max(j - 2, 0):j + 3]
            dark += bool(win.size) and int(win.min()) < 128
        return dark < 0.5 * len(pts)      # its edges don't show: it only hides what's under it
    res.original = [[tx(*v) for v in q] for k, p in enumerate(pl) if k not in kept_verbatim and not mask(p) for q in polylines(p)]

    # 5b. wiring: join the builder's dashes back together and redraw each wire as one clean
    #     arc (or line) that runs from the centre of one symbol to the centre of the other
    removed.setdefault('stray letters', 0)
    ATTACH = 25.0
    whole = len(drawn_wires) >= 3    # this builder's wires are each drawn as one whole curve
    def dash_dot(seq):
        """Wires are drawn dash-dot (long and short pieces); cabinet and soffit lines are even dashes."""
        if len(seq) < 3: return False
        L = sorted(float(np.sum(np.hypot(*np.diff(q, axis=0).T))) for q in seq)
        return L[len(L) // 4] < 0.45 * L[-1 - len(L) // 4]
    # long solid strokes (stair rails, boxes) are never dashes of a wire: keep them as drawn
    SOLID = 30.0
    plen = lambda q: float(np.sum(np.hypot(*np.diff(q, axis=0).T)))
    def straight(q):
        C = q[-1] - q[0]; Lc = float(np.hypot(*C))
        if Lc < 1: return False
        return float(np.abs((q - q[0]) @ (np.array([-C[1], C[0]]) / Lc)).max()) < max(1.0, 0.03 * Lc)
    # (long curved dashes are still wire: some builders draw wires with long dashes)
    solid = [plen(q) > SOLID and straight(q) for q in wire_pieces]
    # a long dash of a gently curving wire is near straight too: one that carries straight on from another wire
    # piece's end, and at its other end carries on again or reaches a symbol, is a dash of that wire (a solid
    # stroke doesn't line up end to end with the wire's dashes)
    def _carries_on(k, e, u):
        for m, r in enumerate(wire_pieces):
            if m == k or len(r) < 2 or solid[m]: continue     # (a straight dashed line's dashes line up with each other)
            for last in (False, True):
                f_ = r[-1] if last else r[0]; g = f_ - e; dg = float(np.hypot(*g))
                if dg > 16.0 or (dg > 1.0 and float(g @ u) / dg < 0.8): continue
                if float(wiring._dir(r, last) @ u) < -0.8: return True
        return False
    def _at_symbol(e):
        return bool(len(hxy)) and float(np.hypot(hxy[:, 0] - e[0], hxy[:, 1] - e[1]).min()) <= 25.0     # (a fan's wire stops at its blades)
    for k, q in enumerate(wire_pieces):
        if not solid[k] or plen(q) > 45.0: continue
        a_, b_ = (q[0], wiring._dir(q, False)), (q[-1], wiring._dir(q, True))
        ca, cb = _carries_on(k, *a_), _carries_on(k, *b_)
        if (ca and (cb or _at_symbol(b_[0]))) or (cb and _at_symbol(a_[0])): solid[k] = False
    for q, sd in zip(wire_pieces, solid):
        if sd: res.lines.append(('wiring', [tx(*v) for v in q], False))
    wire_pieces = [q for q, sd in zip(wire_pieces, solid) if not sd]
    NO_WIRES = ('smoke', 'co_smoke')                        # smoke / CO detectors never have wires
    wire_ok = np.array([h['cls'] not in NO_WIRES for h in hits], bool)
    def wire_hit(pt):
        """The symbol a wire end belongs to: a symbol within reach, or a fan whose builder note the wire runs to."""
        if len(hxy):
            d = np.hypot(hxy[:, 0] - pt[0], hxy[:, 1] - pt[1]); d[~wire_ok] = 1e9
            for j, h in enumerate(hits):          # a fan's blades were erased: its wires end where the blades began
                if h.get('blades') and d[j] <= h['hw'] + 14: d[j] = min(d[j], ATTACH)
                elif h['cls'] == 'fan' and h.get('hw', 0) > 16 and d[j] <= max(h['hw'], h.get('hh', 0)) + 4: d[j] = min(d[j], ATTACH)   # a taught fan's blades too (its longer side: a blade's tip)
            i = int(d.argmin())
            if d[i] <= ATTACH:
                # lights are wired to switches: a switch just beside an outlet takes the wire
                if hits[i]['cls'] in ('outlet', 'outlet_240'):
                    sw = [j for j in range(len(hits)) if hits[j]['cls'] in ('switch', 'dimmer') and d[j] <= min(d[i] + 10.0, ATTACH + 6)]
                    if sw: return min(sw, key=lambda j: d[j])
                    if tiny:       # (Koelbel) or a light just beside it: a plain outlet isn't switched
                        lt = [j for j in range(len(hits)) if hits[j]['cls'] in LIGHTS + ('recessed_can', 'fan', 'exhaust_fan') and d[j] <= min(d[i] + 10.0, ATTACH + 6)]
                        if lt: return min(lt, key=lambda j: d[j])
                return i
        for i, h in enumerate(hits):
            for b in h.get('note_boxes', ()):
                if b[0] - 16 <= pt[0] <= b[2] + 16 and b[1] - 16 <= pt[1] <= b[3] + 16: return i
        return -1
    def ahead_hit(pt, d, reach=45.0):
        """A loose wire end that points straight at a symbol a little way off ends at that symbol."""
        n = float(np.hypot(*d))
        if n < 1e-6 or not len(hxy): return -1
        d = d / n; best, bd = -1, reach
        for i, h in enumerate(hits):
            if not wire_ok[i]: continue
            v = np.array([h['x'] - pt[0], h['y'] - pt[1]]); L = float(np.hypot(*v))
            if L < bd and L > 1e-6 and float(v @ d) / L > 0.9: best, bd = i, L
        return best
    def to_note(i, pt):
        return i >= 0 and math.hypot(hits[i]['x'] - pt[0], hits[i]['y'] - pt[1]) > ATTACH
    def join_free_ends(chains, gap=16.0, max_turn=100.0):
        """Tight curves (a wire looping round to a light) bend more between dashes than chain() allows.
        Join two chains end to end where both ends are loose (at no symbol) and the wire carries on."""
        cos_max = math.cos(math.radians(max_turn))
        def loose(seq, last):
            """An end at no symbol, or at the same symbol the chain's other end starts from (it is just leaving it)."""
            pt = end(seq, last)[0]
            h = wire_hit(pt)
            if h < 0 or h == wire_hit(end(seq, not last)[0]): return True
            return math.hypot(hits[h]['x'] - pt[0], hits[h]['y'] - pt[1]) > 12.0   # near, but not at, a symbol
        def end(seq, last):
            q = seq[-1] if last else seq[0]
            return (q[-1], wiring._dir(q, True)) if last else (q[0], wiring._dir(q, False))
        def bent(seq):
            P = np.vstack(seq); C = P[-1] - P[0]; Lc = float(np.hypot(*C))
            if Lc < 1: return True
            return float(np.abs((P - P[0]) @ (np.array([-C[1], C[0]]) / Lc)).max()) >= max(1.5, 0.04 * Lc)
        def anchored(seq):
            """One end of the chain is at a switch or light (cabinet lines don't start at those)."""
            for last in (False, True):
                h = wire_hit(end(seq, last)[0])
                if h >= 0 and hits[h]['cls'] not in ('outlet', 'outlet_240', 'ceiling_outlet', 'floor_outlet'):
                    return True
            return False
        # what each chain's ends look like, worked out once (and again only for a chain that just grew)
        def info(seq):
            return (bent(seq), [end(seq, False), end(seq, True)], [loose(seq, False), loose(seq, True)])
        infos = [info(c) for c in chains]
        def passes_by(pa, da, pb, db, g, h):
            """A wire drawn on past the side of a symbol (its box blanks the wire out there): the two ends carry
            straight on across the gap, which is no wider than the symbol, along a line that misses its middle."""
            if g < 1.0 or g > 2 * max(hits[h].get('hw', 8), hits[h].get('hh', 8)) + 4: return False
            u = (pb - pa) / g; c15 = math.cos(math.radians(15.0))
            if float(da @ u) < c15 or float(-db @ u) < c15: return False      # (each end heads across the gap)
            d = hxy[h] - pa; off = abs(float(u[0] * d[1] - u[1] * d[0]))
            return off > 0.6 * max(hits[h].get('hw', 8), hits[h].get('hh', 8))
        reach = 3.5 * gap          # (across a word: a room name written over the wire, 'Tandem', is up to about 50 wide)
        while True:
            grid = {}
            for i, (_, ends_, lo) in enumerate(infos):
                for li in (0, 1):
                    if lo[li]:
                        pt = ends_[li][0]; grid.setdefault((int(pt[0] // reach), int(pt[1] // reach)), []).append((i, li))
            best = None
            for i, (bi, ends_i, lo_i) in enumerate(infos):
                for li in (0, 1):
                    if not lo_i[li]: continue
                    pa, da = ends_i[li]
                    gx, gy = int(pa[0] // reach), int(pa[1] // reach)
                    for cx in (gx - 1, gx, gx + 1):
                        for cy in (gy - 1, gy, gy + 1):
                            for j, lj in grid.get((cx, cy), ()):
                                if j <= i: continue
                                bj = infos[j][0]; pb, db = infos[j][1][lj]
                                g = float(np.hypot(*(pb - pa)))
                                if g > reach: continue
                                hm = near_hit(tuple((pa + pb) / 2), 20.0)
                                by = hm >= 0 and wire_ok[hm] and passes_by(pa, da, pb, db, g, hm)
                                if hm >= 0 and wire_ok[hm] and np.hypot(*((pa + pb) / 2 - hxy[hm])) <= at_sym(hm) + 1.0 and not by:
                                    continue                 # two wires that meet at a symbol stay two wires
                                if g > gap and not by:               # a longer gap only where a word (or a symbol's box) was over the wire
                                    m = (pa + pb) / 2
                                    if not any(b[0] <= m[0] <= b[2] and b[1] <= m[1] <= b[3] for b in word_boxes): continue
                                # close by, the wire may bend sharply; across a longer gap (where a word
                                # was drawn over the wire) it must carry straight on
                                if g <= gap and not (bi and bj):    # sharp bends only between curved runs; a straight run
                                    c25 = math.cos(math.radians(25.0))     # joins only what carries straight on
                                    if np.dot(da, -db) < c25 or (g > 0.3 and np.dot((pb - pa) / g, da) < c25): continue
                                cm = cos_max if g <= gap else math.cos(math.radians(25.0))
                                if g > gap and not (np.dot(da, -db) >= cm and np.dot((pb - pa) / g, da) >= cm):
                                    # a curved wire carries on round its curve under the word: it turns
                                    # the same way, by about the same angle, before and after the gap
                                    u = (pb - pa) / g
                                    t1 = math.degrees(math.atan2(da[0] * u[1] - da[1] * u[0], float(da @ u)))
                                    t2 = math.degrees(math.atan2(u[0] * -db[1] - u[1] * -db[0], float(u @ -db)))
                                    if not (bi or bj) or abs(t1) > 30 or abs(t2) > 30 or abs(t1 - t2) > 12: continue
                                    # and it runs from a symbol to a symbol: a bit of a letter past the word is no wire
                                    if wire_hit(ends_i[1 - li][0]) < 0 or wire_hit(infos[j][1][1 - lj][0]) < 0: continue
                                else:
                                    if np.dot(da, -db) < cm: continue
                                    if g > 0.3 and np.dot((pb - pa) / g, da) < cm: continue
                                if best is None or (g, i, li, j, lj) < best: best = (g, i, li, j, lj)
            if not best: break
            _, i, li, j, lj = best
            a = chains[i] if li else [q[::-1] for q in chains[i][::-1]]       # ends at the joint
            b = chains[j] if not lj else [q[::-1] for q in chains[j][::-1]]   # starts at the joint
            chains[i] = a + b; del chains[j]; del infos[j]; infos[i] = info(chains[i])
        return chains
    def split_at_symbols(chains, r=20.0):
        """A chain that runs on through a symbol is two wires that both end at it."""
        out = []
        for seq in chains:
            if straight(np.vstack(seq)):
                out.append(seq); continue                    # a straight dashed line (cabinet) stays whole
            # a wire drawn to just touch a symbol's tail on its way past (one curve through two lights): split
            # the stroke where it touches, so the cut below makes it two wires that both end at that symbol
            seq2 = []
            for q in seq:
                cut_at = None
                if len(q) >= 5 and len(hxy):
                    D = np.hypot(q[1:-1, None, 0] - hxy[None, :, 0], q[1:-1, None, 1] - hxy[None, :, 1])
                    j, i = np.unravel_index(int(D.argmin()), D.shape)
                    # (not a few points from the stroke's end: that end is already at the symbol it runs to)
                    if wire_ok[i] and D[j, i] <= at_sym(i) + 1.0 and 1 <= j + 1 <= len(q) - 2 \
                            and min(plen(q[:j + 2]), plen(q[j + 1:])) >= 6.0: cut_at = j + 1
                if cut_at: seq2 += [q[:cut_at + 1], q[cut_at:]]
                else: seq2.append(q)
            seq = seq2
            cur = [seq[0]]
            total = sum(plen(q) for q in seq); before = plen(seq[0])
            for q in seq[1:]:
                a, b = cur[-1][-1], q[0]
                mid = (a + b) / 2
                h = near_hit(tuple(mid), r)
                # only where the wire carries on well past the symbol on both sides
                # (through it: the break is at the symbol, not where the wire just passes by)
                cut = h >= 0 and wire_ok[h] and float(np.hypot(*(mid - hxy[h]))) <= at_sym(h) + 4.0 and (sum(plen(x) for x in cur) > 20 or straight(np.vstack(cur))) and total - before > 20
                if cut and float(np.hypot(*(mid - hxy[h]))) > 8.0 and len(cur[-1]) >= 2 and len(q) >= 2:
                    # just a dash gap of a wire running on past the symbol's side (it keeps its line across the
                    # gap), not two wires that both end at the symbol
                    u, v, g = cur[-1][-1] - cur[-1][-2], q[1] - q[0], b - a
                    def _c(x, y): return float(x @ y) / ((float(np.hypot(*x)) * float(np.hypot(*y))) or 1.0)
                    w_ = u / (float(np.hypot(*u)) or 1.0); _d = hxy[h] - mid; off = abs(float(w_[0] * _d[1] - w_[1] * _d[0]))   # how far off its line
                    if _c(u, v) > 0.85 and (float(np.hypot(*g)) < 0.5 or _c(u, g) > 0.85) and off > 8.0: cut = False
                if cut and tiny and len(cur[-1]) >= 2 and len(q) >= 2:
                    # a solid wire drawn in pieces, running on smoothly past the symbol's side (not through its
                    # middle): it only passes by (a wire to the next light along)
                    u, v = cur[-1][-1] - cur[-1][-2], q[1] - q[0]
                    nu, nv = float(np.hypot(*u)) or 1.0, float(np.hypot(*v)) or 1.0
                    w_ = u / nu; _d = hxy[h] - mid; off = abs(float(w_[0] * _d[1] - w_[1] * _d[0]))
                    if float(np.hypot(*(b - a))) < 0.5 and float(u @ v) / (nu * nv) > 0.9 \
                            and off > 0.6 * max(hits[h].get('hw', 4), hits[h].get('hh', 4)): cut = False
                before += plen(q)
                if cut:
                    out.append(cur); cur = [q]
                else:
                    cur.append(q)
            out.append(cur)
        return out
    sym_wires = []                   # (symbol, symbol, arc) for wires that run from one symbol to another
    def at_sym(i):
        """How far from a symbol's centre a wire end still touches it: past a big builder symbol's spokes."""
        return max(12.0, min(hits[i].get('hw', 0) + 1.0, 16.0))
    def emit(f):
        if f[0] == 'arc':
            cx, cy, r, a0, a1 = f[1:]
            # to drawing units (y is flipped, so the arc runs the other way round)
            X, Y = tx(cx, cy); res.arcs.append(('wiring', float(X), float(Y), float(r * K), float((-a1) % 360), float((-a0) % 360)))
        else: res.lines.append(('wiring', [tx(*f[1]), tx(*f[2])], False))
    wired = set()                    # symbols a wire was drawn to
    # a wire that reaches the end of a switch's stem ends there: the chain can run on into the letters beside a
    # gang (the D, T or 3 by an S) and down to the next switch's stem (American Legend: SSS at a patio door)
    # (both ends of a stem: on some sheets the stem runs through the S, the wire reaching it on the room side)
    sw_stem = np.array([pt for pt, i in stems if hits[i]['cls'] in ('switch', 'dimmer')]
                       + [pt for i, pts in hint_ends.items() if hits[i]['cls'] in ('switch', 'dimmer') for pt in pts], float).reshape(-1, 2)
    def at_stem(v): return bool(len(sw_stem)) and float(np.hypot(*(sw_stem - v).T).min()) <= 0.8
    def split_at_stems(chains):
        """Two wires that each end at a stem of a gang of switches (SS: a light's wire to one, the next wire on from the
        other) chain up across the gap between the stems: cut there, each a wire of its own."""
        out = []
        for seq in chains:
            cur = [seq[0]]
            for k in range(1, len(seq)):
                rest = sum(plen(q) for q in seq[k:])
                if (at_stem(seq[k - 1][-1]) or at_stem(seq[k][0])) and sum(plen(q) for q in cur) >= 12 and rest >= 12:
                    out.append(cur); cur = []
                cur.append(seq[k])
            out.append(cur)
        return out
    OUTLETS_ = ('outlet', 'outlet_240', 'ceiling_outlet', 'floor_outlet')
    def join_past_outlets(chains):
        """A light's wire drawn on past an outlet to its switch: the builder's dashes break off at the outlet and start
        again beyond it. One chain from a light and one to a switch, both ending at the same outlet and carrying
        on the same way across it, are that one wire."""
        def end(seq, last):
            q = seq[-1] if last else seq[0]
            return (q[-1], wiring._dir(q, True)) if last else (q[0], wiring._dir(q, False))
        LIT = LIGHTS + ('recessed_can', 'fan', 'exhaust_fan')
        while True:
            at = {}
            for c, seq in enumerate(chains):
                for last in (False, True):
                    h = wire_hit(end(seq, last)[0])
                    if h >= 0 and hits[h]['cls'] in OUTLETS_: at.setdefault(h, []).append((c, last))
            best = None
            for h, es in at.items():
                if len(es) != 2 or es[0][0] == es[1][0]: continue
                (ci, li), (cj, lj) = es
                oi, oj = wire_hit(end(chains[ci], not li)[0]), wire_hit(end(chains[cj], not lj)[0])
                if oi < 0 or oj < 0: continue
                ki, kj = hits[oi]['cls'], hits[oj]['cls']
                if ki in ('switch', 'dimmer') and kj in LIT: (ci, li, oi), (cj, lj, oj) = (cj, lj, oj), (ci, li, oi)
                elif not (ki in LIT and kj in ('switch', 'dimmer')): continue
                (pa, da), (pb, db) = end(chains[ci], li), end(chains[cj], lj)
                g = pb - pa; gl = float(np.hypot(*g))
                if gl > 2 * ATTACH or gl < 1.0: continue
                if float(da @ (g / gl)) < 0.3 or float(-db @ (g / gl)) < 0.3: continue      # it carries on across the outlet
                best = (ci, li, cj, lj); break
            if not best: return chains
            ci, li, cj, lj = best
            a = chains[ci] if li else [q[::-1] for q in chains[ci][::-1]]      # light ... -> the outlet
            b = chains[cj] if not lj else [q[::-1] for q in chains[cj][::-1]]  # the outlet -> ... switch
            chains = [c for k, c in enumerate(chains) if k not in (ci, cj)] + [a + b]
            past_outlet.append(a[0][0].copy())
    past_outlet = []                 # the light ends of wires joined up past an outlet
    _ch = join_past_outlets(split_at_stems(join_free_ends(split_at_symbols(wiring.chain(wire_pieces, gap=16.0)))))
    def stop_at_stem(seq):
        if not len(sw_stem) or len(seq) < 2: return seq
        for _ in range(2):
            for k in range(len(seq) - 1, 0, -1):
                if at_stem(seq[k - 1][-1]):
                    if sum(plen(q) for q in seq[k:]) < 12: seq = seq[:k]
                    break
            seq = [q[::-1] for q in seq[::-1]]           # then the other end
        return seq
    _ch = [stop_at_stem(seq) for seq in _ch]
    for seq in _ch:
        P = np.vstack([seq[0]] + [q[1:] if np.hypot(*(q[0] - seq[0][-1])) < 0.05 else q for q in seq[1:]])
        length = float(np.sum(np.hypot(*np.diff(P, axis=0).T)))
        ia, ib = wire_hit(P[0]), wire_hit(P[-1])
        if tiny and len(P) > 4:
            # a wire runs to a switch and stops: one that seems to run on through an S (joined up past it to a
            # stroke beyond) ends at that switch
            for j, h in enumerate(hits):
                if h['cls'] not in ('switch', 'dimmer') or j in (ia, ib): continue
                d = np.hypot(P[2:-2, 0] - h['x'], P[2:-2, 1] - h['y'])
                if len(d) and float(d.min()) <= 5.0:
                    m = int(d.argmin()) + 2
                    if ia >= 0 and hits[ia]['cls'] not in ('switch', 'dimmer'): P, ib = P[:m + 1], j
                    elif ib >= 0 and hits[ib]['cls'] not in ('switch', 'dimmer'): P, ia = P[m:], j
                    else: continue
                    seq = [P[i:i + 2] for i in range(len(P) - 1)]; length = float(np.sum(np.hypot(*np.diff(P, axis=0).T))); break
        if float((P.max(axis=0) - P.min(axis=0)).max()) < 8 and near_hit(P.mean(axis=0), 28) >= 0:
            removed['stray letters'] += 1; continue          # bits of GFI / WP / 220 labels
        def _tight(i, pt): return i >= 0 and math.hypot(hits[i]["x"] - pt[0], hits[i]["y"] - pt[1]) <= at_sym(i) + 4
        solid_wire = len(seq) == 1 and len(P) >= 6 and ia != ib and _tight(ia, P[0]) and _tight(ib, P[-1])
        if tiny and (ia >= 0) != (ib >= 0) and hits[max(ia, ib)]['cls'] == 'fan' and length < 30 and \
                float(np.hypot(*(P - [hits[max(ia, ib)]['x'], hits[max(ia, ib)]['y']]).T).max()) <= \
                max(hits[max(ia, ib)].get('hw', 0), hits[max(ia, ib)].get('hh', 0)) + 14:
            removed['symbol parts'] += 1; continue           # a fan's blade outline, left over: not a wire
        if tiny and len(seq) == 1 and length < 15 and (ia >= 0) != (ib >= 0) and not solid_wire:
            removed['symbol parts'] += 1; continue           # a short tail on a symbol (a wire's hook at a fan's hub)
        if len(seq) == 1 and not solid_wire:     # (a solid curve from one symbol right to another is a wire drawn solid)
            if length < 8 and ia < 0 and ib < 0:
                removed['stray letters'] += 1; continue      # a lone tick (a bit of a label over the wire, an '=' of a scale line cut by the box)
            res.lines.append(('wiring', [tx(*v) for v in P], False)); continue   # a solid stroke, not a dashed wire: leave it
        # curved or dash-dot runs are wires; straight plain dashes are cabinet or soffit lines: keep them
        C = P[-1] - P[0]; Lc = float(np.hypot(*C))
        bow = float(np.abs((P - P[0]) @ (np.array([-C[1], C[0]]) / Lc)).max()) if Lc > 1 else 0.0
        curved = bow >= max(1.5, 0.04 * Lc)
        closed = Lc < 0.3 * length                          # loops back on itself (range burners, circles)
        # a run of plain straight strokes (one or two segments each), touching no symbol, is linework such as
        # an appliance outline: a wire's dashes follow its curve with many small segments
        def _loose(i, pt): return i < 0 or math.hypot(hits[i]['x'] - pt[0], hits[i]['y'] - pt[1]) > at_sym(i)
        # (on a sheet drawn in tiny strokes the wires too are runs of short straight pieces: a curved run between two
        # symbols is a wire)
        if _loose(ia, P[0]) and _loose(ib, P[-1]) and all(len(q) <= 3 for q in seq) and max(plen(q) for q in seq) > 6 \
                and not (tiny and curved and ia >= 0 and ib >= 0 and ia != ib):
            # on a sheet whose wires are drawn solid (Koelbel), a long straight run of long and short dashes is a
            # grid line or a centre line crossing the rooms: not the house's own lines
            if tiny and not curved and dash_dot(seq) and Lc >= 40:
                removed['architect marks'] = removed.get('architect marks', 0) + len(seq); continue
            for q in seq: res.lines.append(('misc', [tx(*v) for v in q], False))
            continue
        # a straight dashed run from one symbol to another is still a wire (cabinet lines don't end at symbols)
        OUTLETS = ('outlet', 'outlet_240', 'ceiling_outlet', 'floor_outlet')
        links = (ia >= 0 and ib >= 0 and ia != ib and length < 50 and (len(seq) <= 2 or dash_dot(seq))
                 and hits[ia]['cls'] not in OUTLETS and hits[ib]['cls'] not in OUTLETS)
        # on a sheet drawn in tiny strokes a wire from a switch can run straight, in many short pieces
        if tiny and links and not curved and not (_tight(ia, P[0]) and _tight(ib, P[-1])): links = False   # (a straight line that only passes by)
        links = links or (tiny and ia >= 0 and ib >= 0 and ia != ib and len(seq) >= 2 and _tight(ia, P[0]) and _tight(ib, P[-1])
                          and ('switch' in (hits[ia]['cls'], hits[ib]['cls']) or 'dimmer' in (hits[ia]['cls'], hits[ib]['cls'])))
        if (not curved and not dash_dot(seq) and not links) or (closed and ia < 0 and ib < 0):
            removed['dashed lines kept'] = removed.get('dashed lines kept', 0) + 1
            for q in seq: res.lines.append(('misc' if not curved else 'wiring', [tx(*v) for v in q], False))
            continue
        # a wire end that stops short, pointing at a symbol, ends at that symbol
        if curved and (ia < 0) != (ib < 0):                   # one end at a symbol, the other stops short
            if ia < 0: ia = ahead_hit(P[0], P[0] - P[min(3, len(P) - 1)])
            else: ib = ahead_hit(P[-1], P[-1] - P[max(-4, -len(P))])
        if ia >= 0 and ia == ib:
            continue                                         # both ends at one symbol: part of it
        if whole:                                            # the wires were read whole above: this is some other drawing
            for q in seq: res.lines.append(('misc', [tx(*v) for v in q], False))
            continue
        SW = ('switch', 'dimmer')
        if ia >= 0 and ib >= 0 and hits[ia]['cls'] in SW and hits[ib]['cls'] in SW \
                and math.hypot(hits[ia]['x'] - hits[ib]['x'], hits[ia]['y'] - hits[ib]['y']) < 20:
            continue                                         # a stroke along a row of switches (their gang line), not a wire
        if ia in hidden or ib in hidden:
            continue                                         # wire to a symbol this builder's plans leave off
        def redraw(A, B):
            """One arc (or line) from A to B bowing like the builder's wire, or None if it would not follow it."""
            AB = B - A; L = float(np.hypot(*AB))
            if L < 1: return None
            nrm = np.array([-AB[1], AB[0]]) / L
            off = (P - A) @ nrm; k = int(np.abs(off).argmax())
            # every point of the builder's wire must lie close to the new curve
            # (the ends may bend in to the symbol centre, so only the middle of the run is checked)
            n = len(P); mid = P[int(n * 0.15):max(int(n * 0.85), int(n * 0.15) + 1)]
            probe = mid[::max(1, len(mid) // 40)]
            def through(m):
                f = wiring.arc_through(tuple(A), tuple(m), tuple(B)) if abs(float((m - A) @ nrm)) > 0.02 * L else ('line', tuple(A), tuple(B))
                curve = wiring.arc_points(*f[1:]) if f[0] == 'arc' else np.linspace(f[1], f[2], 40)
                return f, max(float(np.hypot(curve[:, 0] - x, curve[:, 1] - y).min()) for x, y in probe)
            f, dev = through(P[k])
            if dev > max(3.0, 0.03 * L):
                # the wire bends more one end than the other (an S-bend round a word): the arc through its furthest
                # point misses the rest of it. The arc that keeps closest to the whole run follows it best
                for m in P[int(n * 0.1):max(int(n * 0.9), int(n * 0.1) + 1)][::max(1, n // 30)]:
                    if abs(float((m - A) @ nrm)) <= 0.02 * L: continue
                    g, dg = through(m)
                    if g[0] == 'arc' and dg < dev - 0.5 and (g[5] - g[4]) % 360 <= 200: f, dev = g, dg
            return f if (dev <= max(5.0, 0.15 * L) or forced) else None
        forced = to_note(ia, P[0]) or to_note(ib, P[-1])
        # a run lying along a word the text reader only partly read ('RINKLE' for SPRINKLER) is its letters, not a wire
        inside = np.zeros(len(P), bool)
        for b, w in zip(word_boxes_ext, words):
            if w['n'].startswith('TO'): continue              # wires do run up to 'TO LIGHT ABOVE'
            inside |= (P[:, 0] >= b[0]) & (P[:, 0] <= b[2]) & (P[:, 1] >= b[1]) & (P[:, 1] <= b[3])
        sym_to_sym = curved and ia >= 0 and ib >= 0 and ia != ib and _tight(ia, P[0]) and _tight(ib, P[-1])
        if len(P) and inside.mean() >= 0.6 and not forced and not solid_wire and not sym_to_sym:     # (symbol right to symbol: a wire)
            removed['text strokes'] = removed.get('text strokes', 0) + len(seq)
            continue
        def _attached(i, pt, inward):
            """The end reaches the symbol: right at it, or within reach and heading straight for it."""
            if i < 0: return False
            v = np.array([hits[i]['x'] - pt[0], hits[i]['y'] - pt[1]]); dd = float(np.hypot(*v))
            if dd <= at_sym(i): return True
            out = -inward / (float(np.hypot(*inward)) or 1.0)
            return float(out @ v) / dd > 0.8
        if not _attached(ia, P[0], P[min(3, len(P) - 1)] - P[0]) and not _attached(ib, P[-1], P[max(-4, -len(P))] - P[-1]) \
                and not forced and length < 60:
            for q in seq: res.lines.append(('misc', [tx(*v) for v in q], False))
            continue                                         # a wire always runs to a symbol or a note
        hA = np.array([hits[ia]['x'], hits[ia]['y']]) if ia >= 0 else None
        hB = np.array([hits[ib]['x'], hits[ib]['y']]) if ib >= 0 else None
        f = None
        tries = ((hA, hB), (hA, None), (None, hB), (None, None))
        if hA is not None and hB is not None and np.hypot(*(P[0] - hA)) <= at_sym(ia) and np.hypot(*(P[-1] - hB)) <= at_sym(ib):
            tries = tries[:1]       # both ends right at a symbol: the wire runs symbol to symbol, never stops short
        elif hA is not None and hB is not None:
            tries = tries[:3]       # a wire between two symbols never keeps both its builder ends (an S-bend is one arc below)
            if tiny: tries = tries[:1]      # (a solid wire drawn in pieces ends where its symbol is: right to it)
            # (a light's wire run on past an outlet to its switch goes light to switch: it bends round the outlet)
            if any(float(np.hypot(*(e - v))) < 0.05 for v in past_outlet for e in (P[0], P[-1])): tries = tries[:1]
        for A, B in tries:
            f = redraw(A if A is not None else P[0], B if B is not None else P[-1])
            if f and f[0] == 'arc' and A is not None and B is not None and abs((f[5] - f[4]) % 360) > 200:
                f = None            # a loop round the symbols: drawn as at most a half circle below
            if f: break
        if f is None and hA is not None and hB is not None:
            # the builder looped or wiggled between two symbols: still one clean arc between them,
            # bowing to the same side as the builder's wire (at most a half circle)
            AB = hB - hA; L = float(np.hypot(*AB))
            if L >= 1:
                nrm = np.array([-AB[1], AB[0]]) / L
                off = (P - hA) @ nrm; k = int(np.abs(off).argmax())
                sag = float(np.clip(off[k], -0.5 * L, 0.5 * L))
                if abs(sag) > 0.02 * L:
                    f = wiring.arc_through(tuple(hA), tuple((hA + hB) / 2 + nrm * sag), tuple(hB))
                else:
                    f = ('line', tuple(hA), tuple(hB))
        if f is None:                                        # nothing fits: keep the builder's wire, joined up
            res.lines.append(('wiring', [tx(*v) for v in P], False)); continue
        wired.update(x for x in (ia, ib) if x >= 0)
        if f[0] == 'arc' and hA is not None and hB is not None:
            sym_wires.append((ia, ib, f)); continue          # drawn below, once wires that run together are matched up
        # the wire kept its own end by a symbol (its spoke or tail went with the builder's symbol): join it on
        for h, used_, pt in ((hA, A, P[0]), (hB, B, P[-1])):
            if h is not None and used_ is None and 0.5 < float(np.hypot(*(pt - h))) <= 24:
                emit(('line', tuple(h), tuple(pt)))
        emit(f)
    # the wires drawn solid: from symbol to symbol, following the builder's curve
    for ia, ib, P in drawn_wires:
        if ia in hidden or ib in hidden: continue
        A = hxy[ia] if ia >= 0 else P[0]; B = hxy[ib] if ib >= 0 else P[-1]
        for f in wiring.follow(P, A, B, at_sym(ia) if ia >= 0 else 0.0, at_sym(ib) if ib >= 0 else 0.0): emit(f)
        wired.update(i for i in (ia, ib) if i >= 0)
    # A switch right beside its light or fan (a toilet room): the builder's wire is a dash or two between them,
    # too short to read as a wire. The builder's pen between the two, clear of both symbols, is that wire.
    SWITCHED = ('ceiling_light', 'wall_light', 'disk_light', 'recessed_can', 'pendant', 'fan', 'exhaust_fan')
    elec = [k for k, p in enumerate(pl) if role(p) == 'electrical' and not in_word[k] and k not in blade_sides and id(p) not in fan_parts]
    def inside(pt, b): return b[0] <= pt[0] <= b[2] and b[1] <= pt[1] <= b[3]
    if whole: SWITCHED = ()          # (every wire the builder drew was read whole: none is missing)
    pairs = []                       # (switch, fixture, A, B, L, unit) close enough for a wire too short to read
    for i, h in enumerate(hits):
        if h['cls'] not in ('switch', 'dimmer') or i in wired: continue
        for j, g in enumerate(hits):
            if g['cls'] not in SWITCHED: continue
            A, B = np.array([h['x'], h['y']]), np.array([g['x'], g['y']]); L = float(np.hypot(*(B - A)))
            if 10.0 < L < 32.0: pairs.append((i, j, A, B, L, (B - A) / L))
    if pairs:
        def spoke(q):
            """A straight stroke that points at a symbol's centre beside it: that symbol's stem or crosshair, not a wire."""
            Q = np.array([v[:2] for v in q], float); C = Q[-1] - Q[0]; Lc = float(np.hypot(*C))
            if Lc < 1 or float(np.abs((Q - Q[0]) @ (np.array([-C[1], C[0]]) / Lc)).max()) > 0.3: return False
            u = C / Lc
            for h in hits:
                c = np.array([h['x'], h['y']]) - Q[0]
                if abs(float(u[0] * c[1] - u[1] * c[0])) < 1.5 and float(np.hypot(*(Q - c - Q[0]).T).min()) < h.get('hw', 8) + 6: return True
            return False
        pens = [np.array(v[:2], float) for k in elec for q in polylines(pl[k]) if not spoke(q) for v in q]
        pens = [v for v in pens if not any(inside(v, b) for b in hit_boxes)]       # clear of every symbol
        votes = {}
        for v in pens:
            # each bit of pen belongs to the one switch-to-fixture run it lies closest along
            best = None
            for n, (i, j, A, B, L, u) in enumerate(pairs):
                t = float((v - A) @ u) / L; off = float(u[0] * (v - A)[1] - u[1] * (v - A)[0])
                if 0.2 <= t <= 0.8 and abs(off) < 7.0 and (best is None or abs(off) < best[0]): best = (abs(off), n, off)
            if best: votes.setdefault(best[1], []).append(best[2])
        for i in sorted({p_[0] for p_ in pairs}):
            mine = [n for n in votes if pairs[n][0] == i]
            if not mine: continue
            n = max(mine, key=lambda n: (len(votes[n]), -pairs[n][4]))
            _, j, A, B, L, u = pairs[n]
            nrm = np.array([-u[1], u[0]])
            sag = (1 if np.mean(votes[n]) >= 0 else -1) * 0.25 * L       # a small bow, to the side the builder drew it
            sym_wires.append((i, j, wiring.arc_through(tuple(A), tuple((A + B) / 2 + nrm * sag), tuple(B)))); wired.add(i)
    if tiny and not whole:
        # a switch with no wire, right beside a light or fan with none (the builder's short wire between them went
        # with the symbols): that wire
        wired_any = {x for a_, b_, _ in sym_wires for x in (a_, b_)} | wired
        for i, h in enumerate(hits):
            if h['cls'] not in ('switch', 'dimmer') or i in wired_any or i in hidden: continue
            near_ = [(math.hypot(g['x'] - h['x'], g['y'] - h['y']), j) for j, g in enumerate(hits)
                     if g['cls'] in SWITCHED and j not in wired_any and j not in hidden]
            near_ = [t for t in near_ if 8.0 < t[0] < 45.0]
            if not near_: continue
            L, j = min(near_)
            A, B = np.array([h['x'], h['y']]), np.array([hits[j]['x'], hits[j]['y']])
            nrm = np.array([-(B - A)[1], (B - A)[0]]) / L
            sym_wires.append((i, j, wiring.arc_through(tuple(A), tuple((A + B) / 2 + nrm * 0.25 * L), tuple(B))))
            wired.update((i, j)); wired_any.update((i, j))
        # a light the builder left unwired, beside an exhaust fan a switch is wired to (a toilet room's can and
        # fan): the same switch runs it
        LIGHTS_ = ('recessed_can', 'ceiling_light', 'pendant', 'disk_light')
        wired_any = {x for a_, b_, _ in sym_wires for x in (a_, b_)} | wired
        for j, g in enumerate(hits):
            if g['cls'] not in LIGHTS_ or j in wired_any or j in hidden: continue
            for a_, b_, _ in list(sym_wires):
                k, i = (a_, b_) if hits[a_]['cls'] == 'exhaust_fan' else (b_, a_)
                if hits[k]['cls'] != 'exhaust_fan' or hits[i]['cls'] not in ('switch', 'dimmer'): continue
                if math.hypot(hits[k]['x'] - g['x'], hits[k]['y'] - g['y']) > 40: continue
                # (a free switch beside that one, in its gang, is the light's own: else the fan's switch runs both)
                mates = [m for m, hm in enumerate(hits) if hm['cls'] in ('switch', 'dimmer') and m != i and m not in wired_any
                         and m not in hidden and math.hypot(hm['x'] - hits[i]['x'], hm['y'] - hits[i]['y']) <= 15.0]
                if mates: i = min(mates, key=lambda m: math.hypot(hits[m]['x'] - g['x'], hits[m]['y'] - g['y']))
                A, B = np.array([hits[i]['x'], hits[i]['y']]), np.array([g['x'], g['y']]); L = float(np.hypot(*(B - A)))
                if L < 1: continue
                nrm = np.array([-(B - A)[1], (B - A)[0]]) / L
                sym_wires.append((i, j, wiring.arc_through(tuple(A), tuple((A + B) / 2 + nrm * 0.2 * L), tuple(B))))
                wired.update((i, j)); wired_any.update((i, j)); break
    # one wire between two symbols: a builder who copied a fan with its wires a little off (American Legend: the
    # loft fan drawn twice) gives each pair two near-identical runs
    seen = set(); kept = []
    for a, b, f in sym_wires:
        if frozenset((a, b)) in seen: continue
        seen.add(frozenset((a, b))); kept.append((a, b, f))
    sym_wires[:] = kept
    if tiny:
        # a bath fan wired only through a can that has a switch of its own and a light on another switch: the
        # builder's wire ran on under the can's square to the fan. The fan is that switch's, the can the light's
        SWC = ('switch', 'dimmer')
        def wires_of(i): return [(k, b_ if a_ == i else a_) for k, (a_, b_, _) in enumerate(sym_wires) if i in (a_, b_)]
        for fi, fh in enumerate(hits):
            if fh['cls'] != 'exhaust_fan': continue
            w = wires_of(fi)
            if len(w) != 1 or hits[w[0][1]]['cls'] != 'recessed_can': continue
            ci = w[0][1]; cw = [(k, o) for k, o in wires_of(ci) if o != fi]
            sws = [(k, o) for k, o in cw if hits[o]['cls'] in SWC]
            lit = [o for k, o in cw if hits[o]['cls'] in ('wall_light', 'ceiling_light', 'recessed_can', 'pendant')
                   and any(hits[x]['cls'] in SWC and x not in [q for _, q in sws] for _, x in wires_of(o))]
            if len(sws) != 1 or not lit: continue
            (ks, si) = sws[0]
            A, B = np.array([hits[si]['x'], hits[si]['y']]), np.array([fh['x'], fh['y']]); L = float(np.hypot(*(B - A)))
            if L < 1: continue
            nrm = np.array([-(B - A)[1], (B - A)[0]]) / L
            new = (si, fi, wiring.arc_through(tuple(A), tuple((A + B) / 2 + nrm * 0.2 * L), tuple(B)))
            sym_wires[:] = [t for k, t in enumerate(sym_wires) if k not in (ks, w[0][0])] + [new]
    # Wires from side-by-side symbols (a double switch) to one symbol bow the same way, as parallel arcs.
    groups = {}
    for k, (a, b, f) in enumerate(sym_wires):
        groups.setdefault(a, []).append(k); groups.setdefault(b, []).append(k)
    sag_of = {}
    def ends(k, shared):
        a, b, f = sym_wires[k]; other = b if a == shared else a
        return np.array([hits[shared]['x'], hits[shared]['y']]), np.array([hits[other]['x'], hits[other]['y']])
    def signed_sag(f, A, B):
        """Bulge of an arc from A to B: + to the left of A->B, - to the right, as a share of the chord."""
        cx, cy, r, a0, a1 = f[1:]
        L = float(np.hypot(*(B - A))); nrm = np.array([-(B - A)[1], (B - A)[0]]) / L
        mid = wiring.arc_points(cx, cy, r, a0, a1); m = mid[len(mid) // 2]
        return float((m - (A + B) / 2) @ nrm) / L
    for shared, ks in groups.items():
        if len(ks) < 2: continue
        others = [ends(k, shared)[1] for k in ks]
        # only wires whose far ends sit close together (a gang of switches), not every wire into a busy symbol
        close = [k for k, o in zip(ks, others) if all(np.hypot(*(o - o2)) < 20 for o2 in others)]
        if len(close) < 2: continue
        sags = [signed_sag(sym_wires[k][2], *ends(k, shared)) for k in close]
        ref = max(sags, key=abs)
        for k in close: sag_of.setdefault(k, (shared, ref))
    for k, (a, b, f) in enumerate(sym_wires):
        if k in sag_of:
            shared, ref = sag_of[k]
            A, B = ends(k, shared); L = float(np.hypot(*(B - A))); nrm = np.array([-(B - A)[1], (B - A)[0]]) / L
            f = wiring.arc_through(tuple(A), tuple((A + B) / 2 + nrm * ref * L), tuple(B))
        emit(f)

    # a fan the builder drew as an option to pre-wire (its blades dashed) that was matched as a fan: the dashes left of
    # its blades go (the fan block is drawn there instead)
    if tiny:
        # (a fan's blades reach about 2'-6" from its middle, past the part of it that was taught)
        fans = [(tx(h['x'], h['y']), max(h['hw'] * K, 30.0)) for i, h in enumerate(hits) if h['cls'] == 'fan' and i not in hidden and not h.get('as_drawn')]
        if fans:
            def in_fan(pts): return any(all(math.hypot(x - c[0], y - c[1]) <= r for x, y in pts) for c, r in fans)
            n0 = len(res.lines)
            res.lines = [l for l in res.lines if not (l[0] == 'misc' and in_fan(l[1]))]
            removed['architect marks'] = removed.get('architect marks', 0) + n0 - len(res.lines)
        res.lines = tidy.window_edges(res.lines, [(tx(h['x'], h['y']), max(h.get('hw', 5), h.get('hh', 5)) * K + 3.0)
                                                  for i, h in enumerate(hits) if i not in hidden])
        res.lines = tidy.specks(res.lines)
    # 6. symbols in drawing units, facing into the room
    # one outlet found twice by two passes, a little apart (closer than its box's half): the better one
    OUT_ = ('outlet', 'switched_outlet', 'outlet_240', 'ceiling_outlet', 'floor_outlet')
    for i, h in enumerate(hits):
        if i in hidden or h['cls'] not in OUT_: continue
        if any(j != i and j not in hidden and g['cls'] in OUT_ and (g['score'], -j) > (h['score'], -i)
               and math.hypot(g['x'] - h['x'], g['y'] - h['y']) < 0.9 * max(h.get('hw', 4), g.get('hw', 4))
               for j, g in enumerate(hits)):
            hidden.add(i)
    # a wire that ends at nothing ends on an S another line crosses (a grid line, a cabinet's edge), so it read too
    # poorly to be found by itself
    if s_ink:
        (ox, oy), (px, py) = tx(0.0, 0.0), tx(1.0, 1.0)
        ends = [((cx + r_ * math.cos(math.radians(t)) - ox) / (px - ox), (cy + r_ * math.sin(math.radians(t)) - oy) / (py - oy))
                for rl, cx, cy, r_, a0, a1 in res.arcs if rl == 'wiring' for t in (a0, a1)]
        # (and a poor match that is on no S of its own, with no wire, is no switch: bits of a label and an outlet, a
        # ceiling height's marker)
        for i, h in enumerate(hits):
            if h['cls'] in ('switch', 'dimmer') and i not in hidden and h['score'] < 0.7 and (i in not_it or penned(h) > 2 * s_ink) and not any(math.hypot(h['x'] - x, h['y'] - y) < 9 for x, y in ends):
                hidden.add(i); removed['marks taken for symbols'] = removed.get('marks taken for symbols', 0) + 1
        for x, y in ends:
            if any(i not in hidden and math.hypot(h['x'] - x, h['y'] - y) < max(h.get('hw', 5), h.get('hh', 5)) + 3 for i, h in enumerate(hits)): continue
            m = detect.score_at(img, region, examples, 'switch', x, y, search=2.5)
            if not m or m[0] < 0.6: continue
            s = dict(cls='switch', score=m[0], x=m[1], y=m[2], hw=m[3], hh=m[4], scores={}, mods=[], shape='switch')
            if penned(s) >= 0.82 * s_ink and facing(s['x'], s['y'])[0] <= 18: hits.append(s)
    for hi, h in enumerate(hits):
        if hi in hidden or h.get('as_drawn'): continue
        X, Y = tx(h['x'], h['y'])
        s = Sym(cls=h['cls'], x=X, y=Y, score=round(h['score'], 3), mods=h['mods'], review=h.get('review', ''), src=(h['x'], h['y']), shape=h.get('shape', ''))
        rays = None
        if h.get('tdir'):       # a typed S is written along its wall: the wall is above or below the letter as read
            tdx, tdy = h['tdir']; rays = [(0, 1), (0, -1)] if abs(tdx) >= abs(tdy) else [(1, 0), (-1, 0)]
            if all(wall_along(h['x'], h['y'], a, b, 18.0) is None for a, b in rays): rays = None
        elif tiny and h['cls'] in ('switch', 'dimmer'):
            # an S drawn in strokes (Koelbel) lies along its stem, square to its wall: its wall is off one of its ends
            # (not the door jamb just beside it)
            # (one run of strokes that is the whole S, else the S put together from its runs: a stroke of a door
            # or a wire touching it can square that up)
            for boxes in (s_runs, s_boxes):
                bx = [b for b in boxes if b[0] - 1 <= h['x'] <= b[2] + 1 and b[1] - 1 <= h['y'] <= b[3] + 1 and max(b[2] - b[0], b[3] - b[1]) >= 6]
                if not bx: continue
                b = min(bx, key=lambda b: math.hypot((b[0] + b[2]) / 2 - h['x'], (b[1] + b[3]) / 2 - h['y']))
                w_, h_ = b[2] - b[0], b[3] - b[1]
                rays = [(1, 0), (-1, 0)] if w_ >= 1.5 * h_ else [(0, 1), (0, -1)] if h_ >= 1.5 * w_ else None
                if rays: break
                if rays and all(wall_along(h['x'], h['y'], a, b_, 18.0) is None for a, b_ in rays): rays = None
        # (the S's own lie is surer than a nearby stroke: a wire or a door's swing passing its end)
        d, (ux, uy) = facing(h['x'], h['y'], hint=() if rays and not h.get('tdir') else hint_ends.get(hi, ()), rays=rays)
        if tiny and s.cls == 'wall_light' and not h.get('bar') and len(walls):
            # (on the wall itself, where one side of it has one and the other only a line: a soffit's, a porch's edge)
            def solid(a, b):
                rel = walls - (h['x'], h['y']); al = rel[:, 0] * a + rel[:, 1] * b; pe = np.abs(rel[:, 0] * b - rel[:, 1] * a)
                m = (al > 3.0) & (al < 18.0) & (pe < 1.5); return float(al[m].min()) if m.any() else None
            if solid(-ux, -uy) is None:
                back = solid(ux, uy)
                if back is not None: ux, uy, d = -ux, -uy, back
        if h.get('bar'):          # a vanity bar: its back is on the wall, its front (where its wire starts) in the room
            ux, uy = h['bar']; d = (h['hw'] if ux else h['hh'])
        elif s.cls == 'wall_light' and d <= 18:
            # a vanity light the builder drew on the mirror or backsplash line goes on the wall just behind it
            for _ in range(3):        # (the sink's edge, then the backsplash, then the wall)
                d2 = wall_along(h['x'] - ux * (d - 1.5), h['y'] - uy * (d - 1.5), -ux, -uy, 7.0)   # 1.5 to 5.5 behind it
                if d2 is None or d - 1.5 + d2 > 18: break
                d = d - 1.5 + d2
        if s.cls == 'outlet' and 'CLG' in h['mods'] and d > 18:
            s.cls = 'ceiling_outlet'      # an outlet marked CLG out in the room is on the ceiling (a garage door opener's)
        s.dx, s.dy = ux, -uy
        if d <= 18: s.wall = d * K      # the block's insert point goes on this wall line (kept for every type: its type can change in review)
        if not s.review and h['score'] < 0.75: s.review = f"Low match ({h['score']:.2f})"
        if not s.review and s.cls in ORIENTED and d > 18: s.review = 'No wall nearby to face'
        fix = profile.turn_fix(s.cls)
        if fix: turn_sym(s, fix); s.fix = fix              # this builder's plans: people kept turning this type
        res.symbols.append(s)
    # a gang of switches (SS, SSS side by side) is on one wall: the one all of them find, about as far from each
    # (one of a pair alone can take a wire or the other side of a hall for its wall)
    sw = [s for s in res.symbols if s.cls in ('switch', 'dimmer')] if tiny else []      # (Koelbel's S's for now)
    done = set()
    for a in sw:
        if id(a) in done: continue
        gang = [b for b in sw if math.hypot(a.src[0] - b.src[0], a.src[1] - b.src[1]) <= 12.0]
        if len(gang) < 2: continue
        done.update(id(b) for b in gang)
        best = None
        for rx, ry in RAYS:
            ds = [wall_along(b.src[0], b.src[1], rx, ry, 18.0) for b in gang]
            ds = [v for v in ds if v is not None]
            if len(ds) < len(gang) or max(ds) - min(ds) > 3.0: continue
            if best is None or sum(ds) < best[0]: best = (sum(ds), (rx, ry), ds)
        if best:
            (rx, ry), ds = best[1], best[2]
            for b, v in zip(gang, ds):
                b.dx, b.dy = -rx, ry; b.wall = v * K
        else:       # one of them finds no wall that way: they all face the way most of them do
            from collections import Counter
            (fx, fy), n = Counter((b.dx, b.dy) for b in gang).most_common(1)[0]
            if n * 2 > len(gang):
                for b in gang: b.dx, b.dy = fx, fy
        # in a row, evenly spaced (the S's are drawn only roughly so)
        if len(gang) >= 3:
            ax = 0 if max(b.x for b in gang) - min(b.x for b in gang) >= max(b.y for b in gang) - min(b.y for b in gang) else 1
            pos = lambda b: (b.x, b.y)[ax]
            row = sorted(gang, key=pos)
            cross = sorted((b.y, b.x)[ax] for b in row)[len(row) // 2]
            if max(abs((b.y, b.x)[ax] - cross) for b in row) <= 3.0:
                lo, hi = pos(row[0]), pos(row[-1])
                for k, b in enumerate(row):
                    v = lo + (hi - lo) * k / (len(row) - 1)
                    if ax == 0: b.x, b.y = v, cross
                    else: b.x, b.y = cross, v
    for w in rooms:
        X, Y = tx(*w.get('room_c', (w['cx'], w['cy']))); res.texts.append(Text('room', w.get('room_lines', [w['room']]), X, Y))
    for w in notes:
        X, Y = tx(w['cx'], w['cy'])
        lines = [' '.join(NOTE_WORDS.get(t, t) for t in re.sub(r'\b(\d{3}) ?Y\b', r'\1V', ln).split()) for ln in w['lines']]   # 220Y -> 220V
        def scale(ln):
            m = re.match(r"SCALE:? *([0-9IO]+)/([0-9IO]+)", ln)
            if not m: return ln
            a, b = (re.sub('[IO]', lambda c: '1' if c.group() == 'I' else '0', g) for g in m.groups())
            return f'SCALE: {a}/{b}" = 1\'-0"'                  # 'SCALE I/4 I-O' -> SCALE: 1/4" = 1'-0"
        lines = [scale(rating_text(ln) if re.search(r'2[24]0 ?[VY]', ln) else ln) for ln in lines]
        lines = [re.sub(r'\((I|L|l)\)', '(1)', ' '.join(fix_word(t) for t in ln.split())) for ln in lines]   # '(I)' is (1)
        lines = [ln for ln in lines if ln.strip()]
        if not lines: continue
        res.texts.append(Text('note', lines, X, Y, review='Builder note kept: check it' if w['score'] < 0.7 else ''))
    # a note written level over a symbol (a rating the builder wrote sideways along a wall): move it clear
    NOTE_H = 3.0                                             # inches, about the usual note height
    syms = [(s.x, s.y) for s in res.symbols]
    for t in res.texts:
        if t.kind != 'note': continue
        hw = 0.6 * NOTE_H * max(len(ln) for ln in t.lines) / 2; hh = 0.85 * NOTE_H * len(t.lines)
        hit = [(x, y) for x, y in syms if abs(x - t.x) < hw + 4 and abs(y - t.y) < hh + 4]
        if hit:
            x, y = min(hit, key=lambda q: abs(q[1] - t.y))
            t.y = y + (hh + 8) * (1 if t.y > y else -1)
    # (a speck read as a letter beside the title is no line of it)
    titles = [w for w in titles if len(re.sub(r'[^A-Z0-9]', '', title_text(w['n']))) > 1]
    if titles:
        titles.sort(key=lambda w: (w['dbb'][1], w['dbb'][0]))      # top line first, as the sheet reads
        lines = [title_text(w['n']) for w in titles]
        # the preview keeps it where the builder wrote it, like the room names;
        # sheet_layout() moves it (and the scale line) under the plan when the drawing is saved
        X, Y = tx(sum(w['cx'] for w in titles) / len(titles), sum(w['cy'] for w in titles) / len(titles))
        res.texts.append(Text('title', lines, X, Y))
    from .tidy import outlets_beside_lights
    outlets_beside_lights(res)
    if tiny and poche:
        from .tidy import loose_bits
        (xa, ya), (xb, yb) = tx(bx0, by0), tx(bx1, by1)
        n = loose_bits(res, (min(xa, xb), min(ya, yb), max(xa, xb), max(ya, yb)))
        if n: removed['loose bits'] = n
    if tiny:
        # a leader's arrowhead left on its own (its leader and its tag went): a small closed triangle with no wire
        # running into it (a home run's arrow stays, on the end of its wire)
        def tri(pts):
            if len(pts) != 4 or math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 0.05: return False
            return max(math.hypot(pts[i][0] - pts[i + 1][0], pts[i][1] - pts[i + 1][1]) for i in range(3)) <= 10.0
        ends_ = [q for role_, pts, _ in res.lines if not tri(pts) for q in (pts[0], pts[-1])]
        for a_ in res.arcs:
            _, cx, cy, r_, a0, a1 = a_
            ends_ += [(cx + r_ * math.cos(math.radians(t)), cy + r_ * math.sin(math.radians(t))) for t in (a0, a1)]
        E = np.array(ends_, float).reshape(-1, 2)
        def loose(pts):
            return not len(E) or float(min(np.hypot(E[:, 0] - x, E[:, 1] - y).min() for x, y in pts[:3])) > 1.0
        n0 = len(res.lines)
        res.lines[:] = [ln for ln in res.lines if not (ln[0] in ('wiring', 'misc') and tri(ln[1]) and loose(ln[1]))]
        if len(res.lines) < n0: removed['arrowheads'] = n0 - len(res.lines)
    res.stats = dict(removed=removed, words=len(words), symbols=len(hits), blank=bool(blank))
    if blank_found: res.stats['blank_found'] = blank_found
    return res
