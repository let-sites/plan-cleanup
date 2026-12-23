"""Fixtures from the floor plan: some builders leave toilets, sinks, counters, tubs, showers and stairs off their
electrical sheets. The same unit's floor plan in the set has them. Find it (the walls line up), clean it the same
way, and take over what it has inside the building that the electrical plan doesn't."""
import math
from collections import defaultdict

import numpy as np
import cv2


# ---------------------------------------------------------------- 1. which floor plan, and where

def _gray(page, dpi):
    import pymupdf
    rot = page.rotation
    page.set_rotation(0)                         # the sheet's own points (the paths are read in these)
    try: pix = page.get_pixmap(dpi=int(dpi), colorspace=pymupdf.csGRAY)
    finally: page.set_rotation(rot)
    return (255 - np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)).astype(np.float32)


def find_floor_plan(sheets, wall_lines, progress=lambda m: None, min_score=0.45):
    """wall_lines: the cleaned plan's walls and doors, in the sheet's own points. sheets: [(key, page)], the other
    sheets, searched for the same walls. Returns (key, dx, dy, score) for the best match, or None: (x + dx, y + dy)
    on that sheet is (x, y) on this one."""
    xs = [x for p in wall_lines for x, y in p]; ys = [y for p in wall_lines for x, y in p]
    if not xs: return None
    X0, Y0 = min(xs) - 5, min(ys) - 5
    W, H = int(max(xs) - X0 + 5), int(max(ys) - Y0 + 5)

    T = np.zeros((H + 1, W + 1), np.float32)
    for p in wall_lines:
        cv2.polylines(T, [np.array([(x - X0, y - Y0) for x, y in p], np.int32)], False, 255, 1)
    T = cv2.GaussianBlur(T, (9, 9), 0)
    found = []
    for n, (key, page) in enumerate(sheets):
        progress(f'Looking for the floor plan ({n + 1} of {len(sheets)} sheets)')
        B = _gray(page, 72)
        if B.shape[0] < T.shape[0] or B.shape[1] < T.shape[1]: continue
        m = cv2.matchTemplate(cv2.GaussianBlur(B, (9, 9), 0), T, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(m)
        found.append((mx, n, loc))
    if not found: return None
    found.sort(reverse=True)
    mx, i, loc = found[0]
    if mx < min_score or (len(found) > 1 and found[1][0] > mx - 0.08 and found[1][2] != loc):
        return None                              # nothing like it, or two different places just as like it
    lx, ly = loc                               # (to the last bit by the walls themselves, once cleaned: align())
    return sheets[i][0], lx - X0, ly - Y0, mx


def find_in_box(page, wall_lines, box, min_score=0.2):
    """As find_floor_plan, when it's known which drawing is the floor plan (Auto mode: the one titled for the same
    level): only looked for in box (sheet points), so a much weaker likeness is enough. Returns (dx, dy, score) or None."""
    xs = [x for p in wall_lines for x, y in p]; ys = [y for p in wall_lines for x, y in p]
    if not xs: return None
    X0, Y0 = min(xs) - 5, min(ys) - 5
    W, H = int(max(xs) - X0 + 5), int(max(ys) - Y0 + 5)
    T = np.zeros((H + 1, W + 1), np.float32)
    for p in wall_lines:
        cv2.polylines(T, [np.array([(x - X0, y - Y0) for x, y in p], np.int32)], False, 255, 1)
    T = cv2.GaussianBlur(T, (9, 9), 0)
    B = cv2.GaussianBlur(_gray(page, 72), (9, 9), 0)
    m = 30
    bx0, by0 = max(0, int(box[0]) - m), max(0, int(box[1]) - m)
    bx1, by1 = min(B.shape[1], int(box[2]) + m), min(B.shape[0], int(box[3]) + m)
    C = B[by0:by1, bx0:bx1]
    if C.shape[0] < T.shape[0] or C.shape[1] < T.shape[1]: return None
    _, mx, _, loc = cv2.minMaxLoc(cv2.matchTemplate(C, T, cv2.TM_CCOEFF_NORMED))
    if mx < min_score: return None
    return bx0 + loc[0] - X0, by0 + loc[1] - Y0, mx


# ---------------------------------------------------------------- 2. what to take from it

def _dense(pts, step=1.0):
    out = []
    for a, b in zip(pts, pts[1:]):
        n = max(1, int(math.dist(a, b) / step))
        out.extend((a[0] + (b[0] - a[0]) * t / n, a[1] + (b[1] - a[1]) * t / n) for t in range(n + 1))
    return out


def _cross(a, b, c, d):
    """a-b runs through c-d (not just touching at an end)."""
    if max(a[0], b[0]) < min(c[0], d[0]) or min(a[0], b[0]) > max(c[0], d[0]) or \
            max(a[1], b[1]) < min(c[1], d[1]) or min(a[1], b[1]) > max(c[1], d[1]): return False
    den = (b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0])
    if abs(den) < 1e-9: return False
    t = ((c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0])) / den
    u = ((c[0] - a[0]) * (b[1] - a[1]) - (c[1] - a[1]) * (b[0] - a[0])) / den
    la, lc = math.dist(a, b), math.dist(c, d)
    return 1.0 / la < t < 1 - 1.0 / la and 1.0 / lc < u < 1 - 1.0 / lc


def align(fp, plan, reach=4.0, step=0.25):
    """The last bit of lining up, in the plans' own units: the shift that puts the most of fp's walls on plan's."""
    def pts(res):
        return np.array([q for role, p, f in res.lines if role == 'wall' for q in _dense(p, 2.0)], float)
    A, B = pts(plan), pts(fp)
    if len(A) < 20 or len(B) < 20: return 0.0, 0.0
    G = 1.0
    cells = defaultdict(list)
    for x, y in A: cells[(int(x // G), int(y // G))].append((x, y))
    def score(ox, oy):
        n = 0
        for x, y in B[::3]:
            x += ox; y += oy; gx, gy = int(x // G), int(y // G)
            if any((px - x) ** 2 + (py - y) ** 2 < 0.36 for i in (-1, 0, 1) for j in (-1, 0, 1) for px, py in cells.get((gx + i, gy + j), ())):
                n += 1
        return n
    best = max(((score(ox, oy), -abs(ox) - abs(oy), ox, oy) for ox in np.arange(-reach, reach + 1e-9, step * 4)
                for oy in np.arange(-reach, reach + 1e-9, step * 4)))
    _, _, bx, by = best
    best = max(((score(ox, oy), -abs(ox) - abs(oy), ox, oy) for ox in np.arange(bx - 1, bx + 1 + 1e-9, step)
                for oy in np.arange(by - 1, by + 1 + 1e-9, step)))
    return float(best[2]), float(best[3])


def _chain(polys, tol=0.05):
    """Join pieces that meet end to end (and nothing else meets there) into one line: some plans draw a
    curve (a tub's end) as dozens of short strokes, and each alone looks like a bit of lettering."""
    key = lambda q: (round(q[0] / tol), round(q[1] / tol))
    ends = defaultdict(list)
    for i, p in enumerate(polys):
        ends[key(p[0])].append(i); ends[key(p[-1])].append(i)
    used = [False] * len(polys); out = []
    for i, p in enumerate(polys):
        if used[i]: continue
        used[i] = True; line = list(p)
        for fwd in (True, False):
            while True:
                k = key(line[-1] if fwd else line[0])
                js = [j for j in ends[k] if not used[j]]
                if len(ends[k]) != 2 or len(js) != 1: break
                j = js[0]; used[j] = True; q = list(polys[j])
                if key(q[0]) != k: q.reverse()
                if fwd: line += q[1:]
                else: line = q[::-1][:-1] + line
        out.append(line)
    return out


def fixture_lines(fp, plan, debug=None):
    """fp: the floor plan cleaned as a blank plan, its box moved so it lines up with plan (the electrical one).
    Returns the polylines (plan's units) of the fixtures plan doesn't have."""
    ox, oy = align(fp, plan)
    if ox or oy:
        import copy
        fp = copy.copy(fp)
        fp.lines = [(r, [(x + ox, y + oy) for x, y in p], f) for r, p, f in fp.lines]
        fp.original = [[(x + ox, y + oy) for x, y in p] for p in (getattr(fp, 'original', None) or [])]
        fp.texts = [type(t)(t.kind, t.lines, t.x + ox, t.y + oy) for t in fp.texts]
    have = [pts for role, pts, f in plan.lines if role != 'poche']
    G = 2.0
    grid = defaultdict(list)
    for pts in have:
        for x, y in _dense(pts): grid[(int(x // G), int(y // G))].append((x, y))

    def near(x, y, r=1.5):
        gx, gy = int(x // G), int(y // G)
        return any(math.hypot(px - x, py - y) < r for i in (-1, 0, 1) for j in (-1, 0, 1)
                   for px, py in grid.get((gx + i, gy + j), ()))
    P = [p for role, pts, f in plan.lines if role == 'poche' for p in pts]
    if not P: return []
    bx0, bx1 = min(p[0] for p in P), max(p[0] for p in P)
    by0, by1 = min(p[1] for p in P), max(p[1] for p in P)
    walls = [(a, b) for role, pts, f in plan.lines if role in ('wall', 'opening')
             for a, b in zip(pts, pts[1:]) if math.dist(a, b) >= 8]

    def size(pts):
        xs = [x for x, y in pts]; ys = [y for x, y in pts]
        return max(xs) - min(xs), max(ys) - min(ys)
    def usable(pts, small_ok=True):
        if not all(bx0 <= x <= bx1 and by0 <= y <= by1 for x, y in pts): return False   # inside the building
        if not small_ok and max(size(pts)) < 7: return False                            # letters, arrows, ticks
        if any(_cross(a, b, c, d) for a, b in zip(pts, pts[1:]) if math.dist(a, b) >= 1 for c, d in walls):
            return False                                                                # dimensions, leaders
        d = _dense(pts)
        return sum(1 for x, y in d if not near(x, y)) >= 0.7 * len(d)                   # not on the plan already
    kept_lines = [pts for role, pts, f in fp.lines if role not in ('wall', 'poche', 'wiring')]
    tier_a = [p for p in kept_lines if usable(p)]
    raw = [p for p in getattr(fp, 'original', []) or [] if len(p) >= 2]
    tiny = [p for p in raw if max(size(p)) < 7]                     # the floor plan's lettering
    orig = _chain(raw)
    tier_b = [p for p in orig if usable(p, small_ok=False)]
    # what's left of the notation in it: a tag's circle or a name's box (letters inside), a dimension line
    # (loose at both ends, past its extension lines)
    bgrid = defaultdict(list)
    for k, p in enumerate(tier_b):
        for q in _dense(p, 1.0): bgrid[(int(q[0] // G), int(q[1] // G))].append((q, k))
    def loose(q, k):
        gx, gy = int(q[0] // G), int(q[1] // G)
        return not near(q[0], q[1], 1.0) and not any(j != k and math.dist(q, r) < 1.0 for i in (-1, 0, 1) for m in (-1, 0, 1)
                                                     for r, j in bgrid.get((gx + i, gy + m), ()))
    names = [(t.x, t.y) for t in getattr(fp, 'texts', []) if t.kind == 'room']
    def small_arc(p):          # a piece of a tag's circle
        if len(p) < 3: return False
        a, b, c = p[0], p[len(p) // 3], p[2 * len(p) // 3]        # (a whole circle, too: it starts and ends at one spot)
        d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
        if abs(d) < 1e-9: return False
        ux = ((a[0] ** 2 + a[1] ** 2) * (b[1] - c[1]) + (b[0] ** 2 + b[1] ** 2) * (c[1] - a[1]) + (c[0] ** 2 + c[1] ** 2) * (a[1] - b[1])) / d
        uy = ((a[0] ** 2 + a[1] ** 2) * (c[0] - b[0]) + (b[0] ** 2 + b[1] ** 2) * (a[0] - c[0]) + (c[0] ** 2 + c[1] ** 2) * (b[0] - a[0])) / d
        rs = [math.hypot(x - ux, y - uy) for x, y in p]; r = sum(rs) / len(rs)
        return (ux, uy, r) if r <= 10 and max(rs) - min(rs) < 0.1 * r else False
    def tag_circle(p):         # a tag's circle with its letters inside (the cleaned floor plan can keep those)
        c = small_arc(p)
        return bool(c) and sum(1 for t in tiny if all(math.hypot(x - c[0], y - c[1]) < c[2] for x, y in t)) > 2
    tier_a = [p for p in tier_a if not tag_circle(p)]
    def notation(k, p):
        w, h = size(p)
        if small_arc(p): return True
        if any(all(abs(x - nx) <= 25 and abs(y - ny) <= 8 for x, y in p) for nx, ny in names):
            return True                                                                  # a room name's box
        if len(p) == 2 and math.dist(*p) >= 12 and loose(p[0], k) and loose(p[1], k): return True
        if math.dist(p[0], p[-1]) < 0.6 and min(w, h) < 14:
            xs = [x for x, y in p]; ys = [y for x, y in p]
            if max(w, h) <= 14 or sum(1 for t in tiny if all(min(xs) <= x <= max(xs) and min(ys) <= y <= max(ys) for x, y in t)) > 2:
                return True
        return False
    tier_b = [p for k, p in enumerate(tier_b) if not notation(k, p)]

    def clusters(cand):
        n = len(cand); par = list(range(n))
        def find(a):
            while par[a] != a: par[a] = par[par[a]]; a = par[a]
            return a
        cg = defaultdict(list)
        for i, pts in enumerate(cand):
            for x, y in _dense(pts, 2.0): cg[(int(x // 2), int(y // 2))].append(i)
        for k, ids in cg.items():
            for i in (-1, 0, 1):
                for j in (-1, 0, 1):
                    for b in cg.get((k[0] + i, k[1] + j), ()): par[find(ids[0])] = find(b)
        cl = defaultdict(list)
        for i in range(n): cl[find(i)].append(cand[i])
        return list(cl.values())

    def encloses(ps, zz=2.0):
        """It closes a space of its own, alone or against the walls (a toilet, a counter, a shower)."""
        xs = [x for p in ps for x, y in p]; ys = [y for p in ps for x, y in p]
        X0, Y0 = min(xs) - 3, min(ys) - 3; W = int((max(xs) - X0 + 3) * zz) + 1; H = int((max(ys) - Y0 + 3) * zz) + 1
        near_el = [p for p in have if any(X0 <= x <= X0 + W / zz and Y0 <= y <= Y0 + H / zz for x, y in p)]
        es = [(a, b) for p in near_el for a, b in zip(p, p[1:]) if math.dist(a, b) >= 8]
        if any(_cross(a, b, c, d) for p in ps for a, b in zip(p, p[1:]) if math.dist(a, b) > 0 for c, d in es):
            return False
        def ras(lines):
            im = np.zeros((H + 2, W + 2), np.uint8)
            for p in lines:
                cv2.polylines(im, [np.array([((x - X0) * zz + 1, (y - Y0) * zz + 1) for x, y in p], np.int32)], False, 255, 1)
            cv2.rectangle(im, (0, 0), (W + 1, H + 1), 0, 1)
            m = np.zeros((H + 4, W + 4), np.uint8); cv2.floodFill(im, m, (0, 0), 128)
            return im == 0
        new = ras(near_el + ps) & ~ras(near_el)
        n, lab, st, _ = cv2.connectedComponentsWithStats(new.astype(np.uint8), connectivity=4)
        return any(25 <= st[i, cv2.CC_STAT_AREA] / zz / zz <= 4000 for i in range(1, n))

    def fixture(ps):
        """The cluster's fixture (without the dimension and leader lines hanging off it), or None."""
        # straight lines hanging loose at an end are notation (a dimension's, a leader); a fixture's lines all
        # meet each other or the walls. Off they come, until none is left hanging.
        ps = list(ps)
        while True:
            pts_all = [(q, k) for k, p in enumerate(ps) for q in _dense(p, 1.0)]
            def free(q, k):
                return not near(q[0], q[1], 1.0) and not any(j != k and math.dist(q, r) < 1.0 for r, j in pts_all)
            hang = [k for k, p in enumerate(ps) if len(p) == 2 and math.dist(*p) >= 4 and (free(p[0], k) or free(p[1], k))]
            if not hang: break
            ps = [p for k, p in enumerate(ps) if k not in hang]
            if not ps: return None
        xs = [x for p in ps for x, y in p]; ys = [y for p in ps for x, y in p]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        segs = [(a, b) for p in ps for a, b in zip(p, p[1:])]
        if len(segs) > 20 and sum(math.dist(a, b) for a, b in segs) / len(segs) < 1.5: return None    # hatching
        if w * h >= 4500 or max(w, h) > 96 or max(w, h) < 8: return None                            # beds; marks
        # a revision triangle (and its cloud): three straight sides, the rest curves
        straight = [(a, b) for a, b in segs if math.dist(a, b) >= 3]
        if len(straight) == 3 and max(w, h) < 30:
            ends = [q for a, b in straight for q in (a, b)]
            if all(sum(1 for r in ends if math.dist(q, r) < 1.0) >= 2 for q in ends): return None
        return ps if encloses(ps) else None
    out = []
    for ps in clusters(tier_a + tier_b):
        xs = [x for p in ps for x, y in p]; ys = [y for p in ps for x, y in p]
        b = (min(xs), min(ys), max(xs), max(ys))
        if min(b[2] - b[0], b[3] - b[1]) < 10: continue                                 # a tag's or a label's box
        if min(b[2] - b[0], b[3] - b[1]) < 16 and \
                sum(1 for p in tiny if all(b[0] - 2 <= x <= b[2] + 2 and b[1] - 2 <= y <= b[3] + 2 for x, y in p)) > 2:
            continue                                                                    # a name in a box
        ok = fixture(ps)
        if debug is not None: debug.append((b, len(ps), ok is not None))
        if ok: out.append(ok)
    lines = [p for ps in out for p in ps]
    # stairs: three or more parallel treads, about as long, evenly spaced
    treads = defaultdict(list)
    for p in tier_a + tier_b:
        if len(p) != 2 or math.dist(*p) < 20: continue
        (ax, ay), (bx, by) = p
        if abs(ay - by) < 0.3: treads['h'].append((ay, min(ax, bx), max(ax, bx), p))
        elif abs(ax - bx) < 0.3: treads['v'].append((ax, min(ay, by), max(ay, by), p))
    taken = {id(p) for p in lines}
    for g in treads.values():
        g.sort(key=lambda t: t[:3])
        for i in range(len(g)):
            run = [g[i]]
            for o in g[i + 1:]:
                l = run[-1]; gap = o[0] - l[0]
                if gap < 6: continue
                if gap > 16: break
                if abs((o[2] - o[1]) - (l[2] - l[1])) < 0.2 * (l[2] - l[1]) and abs(o[1] - l[1]) < 4: run.append(o)
            gaps = [b[0] - a[0] for a, b in zip(run, run[1:])]
            if len(run) >= 3 and max(gaps) - min(gaps) <= 0.3 * max(gaps):
                for r in run:
                    if id(r[3]) not in taken: taken.add(id(r[3])); lines.append(r[3])
    return lines
