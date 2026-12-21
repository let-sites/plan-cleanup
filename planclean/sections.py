"""Ceiling heights measured off a building section, for builders whose plans don't print them (Koelbel).

A section shows each floor as a level line: a dashed line run the whole width of the drawing, out to its name
(LEVEL 1, LEVEL 2, ROOF BEARING). The floor above a story is drawn as a band of solid lines just under its level
line (the joists and the ceiling under them). So a story's ceiling height is the distance from its level line up
to the bottom of the next floor's band, at the drawing's scale. The top story goes up to its plate (ROOF BEARING):
that line is the ceiling."""
from __future__ import annotations
import re
from collections import defaultdict

MIN_STORY, MAX_STORY = 84.0, 192.0      # inches: a story is 7' to 16' tall (a landing or a parapet step is not)


def _rows(page, transpose=False):
    """Straight pieces across the sheet (as it's shown), by their height: y -> [(x0, x1)]."""
    M = page.rotation_matrix
    rows = defaultdict(list)
    for d in page.get_drawings():
        for it in d['items']:
            if it[0] != 'l': continue
            a, b = it[1] * M, it[2] * M
            if transpose: a, b = type(a)(a.y, a.x), type(b)(b.y, b.x)
            if abs(a.y - b.y) < 0.05 and abs(a.x - b.x) > 0.5:
                rows[round((a.y + b.y) / 4, 1) * 2].append((min(a.x, b.x), max(a.x, b.x)))
    return rows


def _cover(segs):
    """How much of its own length a row of pieces covers (1: solid, less: dashed)."""
    segs = sorted(segs); tot = 0.0; cur = None
    for a, b in segs:
        if cur is None or a > cur[1]: tot += (cur[1] - cur[0]) if cur else 0; cur = [a, b]
        else: cur[1] = max(cur[1], b)
    tot += (cur[1] - cur[0]) if cur else 0
    lo, hi = segs[0][0], max(b for _, b in segs)
    return tot / max(hi - lo, 1e-6)


def _dash(segs):
    ls = sorted(b - a for a, b in segs); return ls[len(ls) // 2]


def _run(segs, gap=6.0):
    """The longest stretch of a row whose pieces follow on with no gap over 6 pt (a level line, not the letters
    beside it): (x0, x1, pieces)."""
    segs = sorted(segs); best = None; cur = None
    for a, b in segs:
        if cur is None or a > cur[1] + gap: cur = [a, b, [(a, b)]]
        else: cur[1] = max(cur[1], b); cur[2].append((a, b))
        if best is None or cur[1] - cur[0] > best[1] - best[0]: best = (cur[0], cur[1], cur[2])
    return best


def levels(rows, K):
    """The level lines: dashed rows that all run the same full width. Returns (ys, x0, x1) or None."""
    cand = []
    for y, s in rows.items():
        if len(s) < 6: continue
        lo, hi, pcs = _run(s)
        if len(pcs) < 6 or (hi - lo) * K < 240 or _cover(pcs) < 0.3: continue      # 20' wide at least, in dashes
        cand.append((y, lo, hi, _dash(pcs)))
    # hatching (brick, siding) is rows of the same dash close together: not levels
    cand = [c for c in cand if sum(1 for d in cand if d is not c and abs(d[0] - c[0]) * K < 18 and abs(d[3] - c[3]) < 0.6) < 2]
    best = None
    for c in cand:                     # the biggest set of rows sharing both ends
        grp = [d for d in cand if abs(d[1] - c[1]) < 3 and abs(d[2] - c[2]) < 3]
        ys = sorted({round(d[0], 1) for d in grp})
        ys = [y for i, y in enumerate(ys) if i == 0 or y - ys[i - 1] > 1.5]
        if len(ys) >= 3 and (best is None or len(ys) > len(best[0])): best = (ys, c[1], c[2])
    return best


def _band(rows, y, x0, x1, K, side):
    """The floor drawn just under the level line at y (side: +1 down the sheet, -1 up): the furthest solid line
    across most of the building within 30", with open room under it for 3' (siding courses on an elevation
    go on and on: no floor there). The depth in pt, or None."""
    ds = []
    for yy, s in rows.items():
        d = (yy - y) * side
        if not (3 <= d * K <= 66): continue
        s = [(a, b) for a, b in s if b > x0 and a < x1]
        if not s: continue
        lo, hi = min(a for a, _ in s), max(b for _, b in s)
        if (hi - lo) < 0.4 * (x1 - x0) or _cover(s) < 0.8: continue
        ds.append(d)
    band = [d for d in ds if d * K <= 30]
    if not band: return None
    far = max(band)
    return None if any(far < d <= far + 36 / K for d in ds) else far


def story_heights(page, K):
    """[(story number from the bottom, ceiling height in inches, floor to floor in inches, floor framing found)], or []."""
    for transpose in (False, True):
        rows = _rows(page, transpose)
        lv = levels(rows, K)
        if not lv: continue
        ys, x0, x1 = lv
        # which way is down: the side the floors' bands are on
        votes = {s: sum(1 for y in ys if _band(rows, y, x0, x1, K, s)) for s in (1, -1)}
        down = 1 if votes[1] >= votes[-1] else -1
        ys = sorted(ys, key=lambda y: -y * down)            # bottom first
        out, n = [], 0
        for a, b in zip(ys, ys[1:]):
            ff = abs(b - a) * K
            if not MIN_STORY <= ff <= MAX_STORY: continue
            n += 1
            # the line at this story's top is a floor when the next line up is a story higher: then its framing comes
            # off. Otherwise it's the plate the roof sits on (ROOF BEARING, a landing just over it): the ceiling.
            up = [(b - c) * down * K for c in ys if (b - c) * down > 1]
            band = _band(rows, b, x0, x1, K, down) if up and min(up) >= MIN_STORY else None
            ceil = ff - (band * K if band else 0)
            out.append((n, ceil, ff, band is not None))
        if out: return out
    return []


def story_number(title):
    """The story a plan's title names: LEVEL 3, 2ND FLOOR, UPPER LEVEL (2), MAIN (1); 0 when it doesn't say."""
    t = title.upper()
    m = re.search(r'\bLEVEL\s*(\d)\b', t) or re.search(r'\b(\d)(?:ST|ND|RD|TH)\s+(?:FLOOR|LEVEL)\b', t)
    if m: return int(m.group(1))
    for w, n in (('FIRST', 1), ('SECOND', 2), ('THIRD', 3), ('MAIN', 1), ('UPPER', 2)):
        if re.search(r'\b' + w + r'\b', t): return n
    return 0


def find(pages, K, progress=lambda m: None):
    """Every story's ceiling height from the sheets that show the building cut through: [(key, page)] ->
    (key of a sheet it was measured on, [(story, inches)]) or None. Elevations show the same level lines but no
    floors; sections of the same house agree, so each story takes the height most sheets measured (the
    ones with the floor framing found first)."""
    from collections import Counter
    got = defaultdict(list); where = {}
    for i, (key, pg) in enumerate(pages):
        progress(f'Looking for the building section ({i + 1} of {len(pages)} sheets)')
        try: st = story_heights(pg, K)
        except Exception: continue
        for n, c, ff, framed in st:
            got[n].append((framed, round(c)))
            if framed: where.setdefault(n, key)
    if not got: return None
    out = []
    for n in sorted(got):
        vals = [c for f, c in got[n] if f] or [c for f, c in got[n]]
        c, k = Counter(vals).most_common(1)[0]
        if k >= 2 or len(vals) == 1: out.append((n, float(c)))
    if not out: return None
    key = next((where[n] for n, _ in out if n in where), None)
    return (key if key is not None else pages[0][0]), out


def as_height(inches):
    """110.6 -> APPROX. 9'-3" CLG."""
    n = int(round(inches)); return f'APPROX. {n // 12}\'-{n % 12}" CLG.'


# ---- Cleaning a building section ----------------------------------------------------------------------
# After the elevation clean, a section still carries the architect's notation drawn as plain lines: level
# and grid lines (rows of dashes running past the building), note frames whose words were taken off, detail
# bubbles (a half circle and its number) and the leaders from both to what they point at.

def _key(q, t=0.3):
    return (round(q[0] / t), round(q[1] / t))


def tidy(res, progress=lambda m: None):
    """Take that notation off res (an elevation clean of a section). Returns how many lines went."""
    import math
    lines = res.lines
    gone = set()
    seg = lambda p: len(p) == 2
    # A. level and grid lines: a row of dashes on one line, running far past any one room
    rows = defaultdict(list)
    for i, (role, p, f) in enumerate(lines):
        if f or not seg(p): continue
        (ax, ay), (bx, by) = p; L = math.dist(p[0], p[1])
        if L > 40 or L < 0.5: continue
        if abs(ay - by) < 0.05: rows['h'].append((ay, min(ax, bx), max(ax, bx), i))
        elif abs(ax - bx) < 0.05: rows['v'].append((ax, min(ay, by), max(ay, by), i))
    groups = []
    for d, r in rows.items():                    # one line: within a hair of the same height (or x)
        r.sort()
        g = [r[0]] if r else []
        for t in r[1:]:
            if t[0] - g[-1][0] <= 0.15: g.append(t)
            else: groups.append(g); g = [t]
        if g: groups.append(g)
    for g in groups:
        r = sorted(t[1:] for t in g)
        # follow the dashes: each to the next one starting a short gap after it (pieces of the drawing lying
        # along the same line, touching or overlapping, are stepped over, not taken)
        starts = [t[0] for t in r]
        import bisect
        nxt = {}
        for k, (a0, b0, i) in enumerate(r):
            j = bisect.bisect_left(starts, b0 + 1.0)
            if j < len(r) and r[j][0] <= b0 + 12: nxt[k] = j
        taken = set(nxt.values())
        for k0 in range(len(r)):
            if k0 in taken: continue
            run = [r[k0]]; k = k0
            while k in nxt: k = nxt[k]; run.append(r[k])
            if len(run) < 5: continue
            span = run[-1][1] - run[0][0]
            L = [b0 - a0 for a0, b0, _ in run]
            dashdot = sum(1 for x, y in zip(L, L[1:]) if max(x, y) >= 2.5 * min(x, y) and min(x, y) >= 0.5) >= 0.7 * (len(L) - 1)
            if (len(run) >= 8 and span >= 250) or (span >= 90 and dashdot):    # (long, short, long: a level line)
                gone.update(i for _, _, i in run)
    # the graph of the remaining loose lines (notation is drawn on the 'misc' pens)
    ends = defaultdict(list)
    for i, (role, p, f) in enumerate(lines):
        if i in gone or role != 'misc': continue
        ends[_key(p[0])].append(i); ends[_key(p[-1])].append(i)
    def chain(start_pts, limit=400):
        """A leader from these points: the lines joined end to end, through its bends, to its arrowhead."""
        out = set(); todo = list(start_pts)
        while todo and len(out) < limit:
            q = todo.pop(); k = _key(q)
            nb = [j for j in ends[k] if j not in out and j not in gone]
            if len(nb) > 2: continue               # a junction: the drawing itself
            for j in nb:
                out.add(j); p = lines[j][1]
                todo.append(p[-1] if _key(p[0]) == k else p[0])
        return out
    def touching(b, d=0.5):
        """The ends of loose lines that start on b's edge (where a leader leaves its frame or bubble)."""
        x0, y0, x1, y1 = b; out = []
        for i, (role, p, f) in enumerate(lines):
            if i in gone or role != 'misc': continue
            for q in (p[0], p[-1]):
                if x0 - d <= q[0] <= x1 + d and y0 - d <= q[1] <= y1 + d and \
                        min(abs(q[0] - x0), abs(q[0] - x1), abs(q[1] - y0), abs(q[1] - y1)) <= d:
                    out.append(q)
        return out
    def inside(b, pad=0.0):
        x0, y0, x1, y1 = b
        return [i for i, (role, p, f) in enumerate(lines) if i not in gone and role == 'misc'
                and all(x0 - pad <= x <= x1 + pad and y0 - pad <= y <= y1 + pad for x, y in p)]
    # B. note frames: an empty box made of four lines, its words already taken off, and its leader
    hseg = [(i, p) for i, (role, p, f) in enumerate(lines) if i not in gone and role == 'misc' and seg(p) and abs(p[0][1] - p[1][1]) < 0.05]
    vby = defaultdict(list)
    for i, (role, p, f) in enumerate(lines):
        if i not in gone and role == 'misc' and seg(p) and abs(p[0][0] - p[1][0]) < 0.05:
            vby[round(p[0][0], 1)].append((min(p[0][1], p[1][1]), max(p[0][1], p[1][1]), i))
    for i, p in hseg:
        x0, x1 = sorted((p[0][0], p[1][0])); y = p[0][1]
        if not 12 <= x1 - x0 <= 70: continue
        for side in (round(x0, 1), round(x1, 1)):
            for a, b, j in vby.get(side, ()):
                if abs(a - y) < 0.1 and 6 <= b - a <= 30: box = (x0, a, x1, b)
                elif abs(b - y) < 0.1 and 6 <= b - a <= 30: box = (x0, a, x1, b)
                else: continue
                inn = inside(box, 0.2)
                edge = [k for k in inn if all(abs(x - box[0]) < 0.2 or abs(x - box[2]) < 0.2 or abs(yy - box[1]) < 0.2 or abs(yy - box[3]) < 0.2
                                              for x, yy in lines[k][1])]
                on = lambda q: min(abs(q[0] - box[0]), abs(q[0] - box[2]), abs(q[1] - box[1]), abs(q[1] - box[3])) < 0.3
                loose = [k for k in inn if k not in edge and not (on(lines[k][1][0]) and on(lines[k][1][-1]))]
                if len(edge) < 4 or len(loose) > 2 or len(inn) - len(edge) > 6: continue   # words or a drawing inside: not an empty frame
                corners = [(box[0], box[1]), (box[2], box[1]), (box[0], box[3]), (box[2], box[3])]
                if any(len([m for m in ends[_key(c)] if m not in inn]) for c in corners): continue   # shares a corner: part of the drawing
                gone.update(inn)
                gone.update(chain(touching(box)))
                break
    # C. detail bubbles: a half circle (two quarter curves) with its number, sitting on its leader
    arcs = []
    for i, (role, p, f) in enumerate(lines):
        if i in gone or role != 'misc' or len(p) < 5 or f: continue
        a, b, c = p[0], p[len(p) // 2], p[-1]
        d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
        if abs(d) < 1e-6: continue
        ux = ((a[0] ** 2 + a[1] ** 2) * (b[1] - c[1]) + (b[0] ** 2 + b[1] ** 2) * (c[1] - a[1]) + (c[0] ** 2 + c[1] ** 2) * (a[1] - b[1])) / d
        uy = ((a[0] ** 2 + a[1] ** 2) * (c[0] - b[0]) + (b[0] ** 2 + b[1] ** 2) * (a[0] - c[0]) + (c[0] ** 2 + c[1] ** 2) * (b[0] - a[0])) / d
        rs = [math.hypot(x - ux, y - uy) for x, y in p]; r = sum(rs) / len(rs)
        if 6 <= r <= 20 and max(rs) - min(rs) < 0.08 * r: arcs.append((ux, uy, r, i))
    used = set()
    for ux, uy, r, i in arcs:
        if i in used: continue
        mates = [a for a in arcs if math.hypot(a[0] - ux, a[1] - uy) < 0.1 * r and abs(a[2] - r) < 0.1 * r]
        span = sum(math.dist(lines[a[3]][1][0], lines[a[3]][1][-1]) for a in mates)
        if span < 1.9 * r: continue                                       # less than a half circle
        used.update(a[3] for a in mates)
        box = (ux - r, uy - r, ux + r, uy + r)
        inn = [k for k in inside(box, 0.5) if max(abs(x - ux) for x, y in lines[k][1]) < r and max(abs(y - uy) for x, y in lines[k][1]) < r]
        gone.update(a[3] for a in mates); gone.update(inn)
        gone.update(chain(touching(box, 1.0)))
    # D. dimension lines: a straight line with a dimension mark near each end: a short slash and a short
    # stroke across the line meeting at one point (a window's mitred corner has a slash but long frame lines)
    slash, stub = defaultdict(list), defaultdict(list)
    for i, (role, p, f) in enumerate(lines):
        if i in gone or not seg(p) or role == 'poche': continue
        dx, dy = p[1][0] - p[0][0], p[1][1] - p[0][1]; L = math.hypot(dx, dy)
        if 0.8 <= L <= 4 and abs(abs(dx) - abs(dy)) < 0.25 * L:
            for q in p: slash[_key(q, 0.5)].append(i)
        elif 0.5 <= L <= 6 and (abs(dx) < 0.05 or abs(dy) < 0.05):
            for q in p: stub[_key(q, 0.5)].append((i, 'v' if abs(dx) < 0.05 else 'h'))
    marks = {}
    for k, ids in slash.items():
        if k in stub: marks[k] = (ids, stub[k])
    G = 4.0
    mgrid = defaultdict(list)
    for k in marks: mgrid[(int(k[0] * 0.5 // G), int(k[1] * 0.5 // G))].append(k)
    for i, (role, p, f) in enumerate(lines):
        if i in gone or not seg(p) or role == 'poche' or math.dist(*p) < 20: continue
        horiz = abs(p[0][1] - p[1][1]) < 0.05
        if not horiz and abs(p[0][0] - p[1][0]) >= 0.05: continue
        x0, x1 = sorted((p[0][0], p[1][0])); y0, y1 = sorted((p[0][1], p[1][1]))
        on = []
        for end in (p[0], p[1]):
            got = None
            for gx in range(int((end[0] - 8) // G), int((end[0] + 8) // G) + 1):
                for gy in range(int((end[1] - 8) // G), int((end[1] + 8) // G) + 1):
                    for k in mgrid.get((gx, gy), ()):
                        mx, my = k[0] * 0.5, k[1] * 0.5
                        if math.hypot(mx - end[0], my - end[1]) > 8: continue
                        if horiz and abs(my - p[0][1]) <= 0.4 and x0 - 0.5 <= mx <= x1 + 0.5 and any(o == 'v' for _, o in marks[k][1]): got = k
                        if not horiz and abs(mx - p[0][0]) <= 0.4 and y0 - 0.5 <= my <= y1 + 0.5 and any(o == 'h' for _, o in marks[k][1]): got = k
            on.append(got)
        if all(on):
            gone.add(i)
            for k in on: gone.update(marks[k][0]); gone.update(j for j, _ in marks[k][1])
    gone |= _loose_notation(lines, gone)
    res.lines = [l for i, l in enumerate(lines) if i not in gone]
    return len(gone)


class _Near:
    """Which lines pass within d of a point (lines already gone are left out)."""
    G = 3.0

    def __init__(self, lines, gone):
        self.lines, self.gone, self.segs, self.grid, self.memo = lines, gone, [], defaultdict(set), {}
        for i, (role, p, f) in enumerate(lines):
            if i in gone: continue
            for a, b in zip(p, p[1:]):
                k = len(self.segs); self.segs.append((a, b, i))
                for gx in range(int(min(a[0], b[0]) // self.G), int(max(a[0], b[0]) // self.G) + 1):
                    for gy in range(int(min(a[1], b[1]) // self.G), int(max(a[1], b[1]) // self.G) + 1):
                        self.grid[(gx, gy)].add(k)

    def __call__(self, q, d, skip=frozenset()):
        import math
        key = (round(q[0], 3), round(q[1], 3), d)
        out = self.memo.get(key)
        if out is None:
            out = set()
            for gx in range(int((q[0] - d) // self.G), int((q[0] + d) // self.G) + 1):
                for gy in range(int((q[1] - d) // self.G), int((q[1] + d) // self.G) + 1):
                    for k in self.grid.get((gx, gy), ()):
                        a, b, i = self.segs[k]
                        if i in out: continue
                        dx, dy = b[0] - a[0], b[1] - a[1]; l2 = dx * dx + dy * dy
                        t = 0 if l2 == 0 else max(0, min(1, ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / l2))
                        if math.hypot(q[0] - a[0] - t * dx, q[1] - a[1] - t * dy) <= d: out.add(i)
            self.memo[key] = out
        return out - skip


def _loose_notation(lines, gone):
    """What's left of the notation once its words, bubbles and frames are off: bits of lettering the words
    didn't take, dashed lines (detail outlines, stairs above), and lines that run out into empty space (grid
    and section-cut lines, leaders, dimension and extension lines)."""
    import math
    out = set()
    # G. lettering left behind: tiny filled shapes
    for i, (role, p, f) in enumerate(lines):
        if i in gone or not f or role == 'poche': continue
        xs = [q[0] for q in p]; ys = [q[1] for q in p]
        if max(max(xs) - min(xs), max(ys) - min(ys)) <= 6: out.add(i)
    # and bigger lettering (a title the words missed): filled shapes up to 14 tall standing in a row
    boxes = []
    for ax in (0, 1):
        rows = defaultdict(list)
        for i, (role, p, f) in enumerate(lines):
            if i in gone or i in out or not f or role == 'poche': continue
            xs = [q[0] for q in p]; ys = [q[1] for q in p]
            if max(max(xs) - min(xs), max(ys) - min(ys)) > 14: continue
            lo, hi = (min(ys), max(ys)) if ax == 0 else (min(xs), max(xs))
            a0, a1 = (min(xs), max(xs)) if ax == 0 else (min(ys), max(ys))
            if hi - lo < 4: continue
            rows[(round(lo), round(hi))].append((a0, a1, i))
        for r in rows.values():
            r.sort(); run = [r[0]]
            for t in r[1:] + [None]:
                if t is not None and t[0] - run[-1][1] <= 25: run.append(t); continue
                if len(run) >= 3:
                    out.update(i for _, _, i in run)
                    pts = [q for _, _, i in run for q in lines[i][1]]
                    ex, ey = (60, 2) if ax == 0 else (2, 60)    # along the row, to letters it lost
                    boxes.append((min(q[0] for q in pts) - ex, min(q[1] for q in pts) - ey, max(q[0] for q in pts) + ex, max(q[1] for q in pts) + ey))
                if t is not None: run = [t]
    for i, (role, p, f) in enumerate(lines):     # the strokes of the same letters
        if i in gone or i in out or role == 'poche': continue
        if math.dist(p[0], p[-1]) <= 14 and any(all(b[0] <= q[0] <= b[2] and b[1] <= q[1] <= b[3] for q in p) for b in boxes): out.add(i)
    near = _Near(lines, gone | out)
    # F. dashed lines: short strokes with nothing at their ends, each lined up with the next a short gap on
    K = lambda q: (round(q[0], 2), round(q[1], 2))
    ends = defaultdict(list)
    for i, (role, p, f) in enumerate(lines):
        if i in gone or i in out or f: continue
        ends[K(p[0])].append(i); ends[K(p[-1])].append(i)
    seen, dashes = set(), []
    for i, (role, p, f) in enumerate(lines):
        if i in seen or i in gone or i in out or f: continue
        st = [i]; seen.add(i); E = [p[0], p[-1]]
        for side in (0, 1):
            q = E[side]
            while len(ends[K(q)]) == 2 and len(st) < 60:
                nb = [j for j in ends[K(q)] if j not in st]
                if not nb or nb[0] in seen: break
                j = nb[0]; seen.add(j); st.append(j); pj = lines[j][1]
                q = pj[-1] if K(pj[0]) == K(q) else pj[0]
            E[side] = q
        a, b = E
        ln = sum(math.dist(u, v) for j in st for u, v in zip(lines[j][1], lines[j][1][1:]))
        if not 1.0 <= ln <= 12 or math.dist(a, b) < 0.5: continue
        if near(a, 0.1, set(st)) or near(b, 0.1, set(st)): continue
        tan = []
        for q in (a, b):
            for j in st:
                pj = lines[j][1]
                if K(pj[0]) == K(q): o = pj[1]; break
                if K(pj[-1]) == K(q): o = pj[-2]; break
            dx, dy = q[0] - o[0], q[1] - o[1]; l = math.hypot(dx, dy)
            tan.append((dx / l, dy / l) if l > 1e-6 else None)
        if None in tan: continue
        segs = [(u, v) for j in st for u, v in zip(lines[j][1], lines[j][1][1:]) if math.dist(u, v) > 0.05]
        if any(K(u1) == K(v0) and ((u1[0] - u0[0]) * (v1[0] - v0[0]) + (u1[1] - u0[1]) * (v1[1] - v0[1])) <
               0.5 * math.dist(u0, u1) * math.dist(v0, v1) for u0, u1 in segs for v0, v1 in segs):
            continue                                       # a sharp bend: not a dash
        dashes.append((st, (a, b), tan))
    eg = defaultdict(list)
    for k, (st, pe, tan) in enumerate(dashes):
        for e in (0, 1): eg[(int(pe[e][0] // 5), int(pe[e][1] // 5))].append((k, e))
    link = defaultdict(set)
    for k, (st, pe, tan) in enumerate(dashes):
        for e in (0, 1):
            q, t = pe[e], tan[e]
            for gx in range(int(q[0] // 5) - 2, int(q[0] // 5) + 3):
                for gy in range(int(q[1] // 5) - 2, int(q[1] // 5) + 3):
                    for m, e2 in eg.get((gx, gy), ()):
                        if m == k: continue
                        f2 = dashes[m][1][e2]; g = math.dist(q, f2)
                        if not 0.8 <= g <= 8: continue
                        u = ((f2[0] - q[0]) / g, (f2[1] - q[1]) / g); t2 = dashes[m][2][e2]
                        if u[0] * t[0] + u[1] * t[1] > 0.85 and -(u[0] * t2[0] + u[1] * t2[1]) > 0.85:
                            link[k].add(m); link[m].add(k)
    found, done = [], set()
    for k in list(link):
        if k in done: continue
        comp = {k}; todo = [k]
        while todo:
            for y in link[todo.pop()]:
                if y not in comp: comp.add(y); todo.append(y)
        done |= comp
        if len(comp) < 3: continue
        angs = set()
        for x in comp:
            st, (a, b), _ = dashes[x]
            if len(st) == 1:
                t = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180
                if min(t % 90, 90 - t % 90) > 5: angs.add(t)
        if angs and max(min(abs(u - v), 180 - abs(u - v)) for u in angs for v in angs) > 10: continue
        found.append((comp, angs, [q for x in comp for q in dashes[x][1]]))
    diag = [(n, next(iter(a)), pts) for n, (c, a, pts) in enumerate(found) if a]
    swing = set()
    for n1, t1, p1 in diag:
        for n2, t2, p2 in diag:
            if n2 <= n1 or min(abs(t1 - t2), 180 - abs(t1 - t2)) < 20: continue
            # two dashed lines that would meet just past their ends: the V of a door or window's swing
            (ax, ay), (bx, by) = p1[0], max(p1, key=lambda q: math.dist(q, p1[0]))
            (cx, cy), (dx, dy) = p2[0], max(p2, key=lambda q: math.dist(q, p2[0]))
            den = (bx - ax) * (dy - cy) - (by - ay) * (dx - cx)
            if abs(den) < 1e-9: continue
            t = ((cx - ax) * (dy - cy) - (cy - ay) * (dx - cx)) / den
            X = (ax + t * (bx - ax), ay + t * (by - ay))
            if min(math.dist(X, q) for q in p1) < 25 and min(math.dist(X, q) for q in p2) < 25: swing |= {n1, n2}
    for n, (comp, angs, pts) in enumerate(found):
        if n not in swing and (not angs or len(comp) >= 4):
            for x in comp: out.update(dashes[x][0])
    # E. lines running out into empty space: grid and section-cut lines, leaders, dimension and extension lines
    near = _Near(lines, gone | out)
    K = lambda q: (round(q[0], 1), round(q[1], 1))
    ends = defaultdict(list)
    for i, (role, p, f) in enumerate(lines):
        if i in gone or i in out or f or len(p) != 2: continue
        ends[K(p[0])].append(i); ends[K(p[1])].append(i)
    def dirn(p):
        dx, dy = p[1][0] - p[0][0], p[1][1] - p[0][1]; l = math.hypot(dx, dy) or 1
        return dx / l, dy / l
    par_ = lambda p, d: abs(abs(dirn(p)[0] * d[0] + dirn(p)[1] * d[1]) - 1) < 1e-3
    seen, runs = set(), []
    for i, (role, p, f) in enumerate(lines):
        if i in seen or i in gone or i in out or f or len(p) != 2 or math.dist(*p) < 0.3: continue
        d = dirn(p); run = [i]; seen.add(i)
        for q in (p[0], p[1]):
            while True:
                nb = [j for j in ends[K(q)] if j not in seen and math.dist(*lines[j][1]) >= 0.3 and par_(lines[j][1], d)]
                if len(nb) != 1: break
                j = nb[0]; seen.add(j); run.append(j); pj = lines[j][1]
                q = pj[1] if K(pj[0]) == K(q) else pj[0]
        pts = [q for j in run for q in lines[j][1]]
        t = lambda q: q[0] * d[0] + q[1] * d[1]
        runs.append((run, min(pts, key=t), max(pts, key=t), d))
    taken = set()
    for rnd in range(3):
        n0 = len(taken)
        for run, a, b, d in runs:
            ln = math.dist(a, b)
            if run[0] in taken or ln < 8: continue
            if ln < 18 and not (rnd and any(near(q, 1, set(run)) & taken for q in (a, b))): continue   # short: only the rest of a leader
            s = set(run) | taken
            s |= {i for q in (a, b) for i in near(q, 4, s) if len(lines[i][1]) == 2 and
                  all(abs((c[0] - a[0]) * d[1] - (c[1] - a[1]) * d[0]) < 0.1 for c in lines[i][1])}
            extra = set()
            def free(q):
                n = near(q, 4, s)
                if not n: return True
                if len(n) > 6: return False
                cl = set(n)                     # an arrowhead or tag left at the end, alone in the space around it
                for _ in range(4):
                    more = {j for i in cl for c in lines[i][1] for j in near(c, 1, s)}
                    if more <= cl or len(cl) > 25: break
                    cl |= more
                xs = [c[0] for i in cl for c in lines[i][1]]; ys = [c[1] for i in cl for c in lines[i][1]]
                if len(cl) <= 25 and max(xs) - min(xs) <= 12 and max(ys) - min(ys) <= 12 and \
                        not near(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2), 9, s | cl):
                    extra.update(cl); return True
                # a short bend or tick hanging off this end, itself ending in nothing
                if len(n) <= 2 and all(len(lines[i][1]) == 2 and math.dist(*lines[i][1]) < 14 and
                                       any(not (near(e, 4, s | {i}) - set(run)) for e in lines[i][1]) for i in n):
                    extra.update(n); return True
                return False
            if not (free(a) or free(b)): continue
            m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            if any(len(lines[i][1]) == 2 and 0.3 * ln < math.dist(*lines[i][1]) < 3 * ln and par_(lines[i][1], d)
                   for i in near(m, 6, s)):
                continue                                   # drawn double: a post or a wall
            taken |= set(run) | extra
        if len(taken) == n0: break
    # H. small marks standing alone: ticks and revision triangles (a small box alone is kept: an outlet or a vent)
    near = _Near(lines, gone | out | taken)
    seen = {j for d in dashes for j in d[0]}; small = set()    # a dash of a line kept (a door's swing) stays
    for i, (role, p, f) in enumerate(lines):
        if i in gone or i in out or i in taken or i in seen or f: continue
        cl = {i}; todo = [i]
        while todo and len(cl) <= 20:
            for c in lines[todo.pop()][1]:
                for j in near(c, 0.5):
                    if j not in cl and not lines[j][2]: cl.add(j); todo.append(j)
        seen |= cl
        xs = [c[0] for j in cl for c in lines[j][1]]; ys = [c[1] for j in cl for c in lines[j][1]]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if len(cl) > 20 or max(w, h) > 16: continue
        ctr = ((max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2)
        if near(ctr, math.hypot(w, h) / 2 + 10, cl): continue
        ori = set()
        for j in cl:
            for u, v in zip(lines[j][1], lines[j][1][1:]):
                if math.dist(u, v) < 0.2: continue
                ori.add('h' if abs(u[1] - v[1]) < 0.05 else 'v' if abs(u[0] - v[0]) < 0.05 else 'd')
        if ori == {'h', 'v'}: continue
        small |= cl
    return out | taken | small
