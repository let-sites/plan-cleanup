"""The architect's marks around lettering that the cleanup drops (Koelbel): the bubble, triangle, flag or cloud
drawn around a sheet reference, a grid letter, a keynote or a tag, with the leader or grid line running off it."""
from __future__ import annotations
import math
import numpy as np


def _ends(p):
    it = p['items']
    def pt(i, first):
        if i[0] == "re": q = i[1].tl
        elif i[0] == 'qu': q = i[1].ul
        else: q = i[1] if first else i[-1]
        return q.x, q.y
    return pt(it[0], True), pt(it[-1], False)


def _smooth_runs(pl, thin, R, E, cand, role, n_min=4, tol=0.3, turn=0.35):
    """Of cand (indexes into thin), those in a run of at least n_min short electrical straight pieces joined end to
    end, each turning only a little from the last: a wire drawn in pieces."""
    seg = [j for j in range(len(thin)) if role(pl[thin[j]]) == 'electrical' and len(pl[thin[j]]['items']) == 1
           and pl[thin[j]]['items'][0][0] == 'l' and max(R[j, 2] - R[j, 0], R[j, 3] - R[j, 1]) <= 25]
    if not seg: return set()
    grid = {}                    # the pieces' ends by 1-unit cell (tol is under one cell)
    for j in seg:
        for x, y in (E[j, :2], E[j, 2:]): grid.setdefault((math.floor(x), math.floor(y)), []).append((j, x, y))
    met = {}
    def nbrs(j, side):
        if (j, side) in met: return met[j, side]
        q = (float(E[j, 2 * side]), float(E[j, 2 * side + 1]))
        cx, cy = math.floor(q[0]), math.floor(q[1]); out = set()
        for i in (-1, 0, 1):
            for m in (-1, 0, 1):
                for k, x, y in grid.get((cx + i, cy + m), ()):
                    if k != j and math.hypot(x - q[0], y - q[1]) <= tol: out.add(k)
        met[j, side] = sorted(out)
        return met[j, side]
    D = E[:, 2:] - E[:, :2]; n_ = np.hypot(D[:, 0], D[:, 1]); D = (D / np.where(n_ > 0, n_, 1.0)[:, None]).tolist()
    segset = set(seg); out = set()
    for j in cand:
        if j not in segset: continue
        run = {j}; todo = [j]
        while todo and len(run) < n_min:
            k = todo.pop(); ux, uy = D[k]
            for side in (0, 1):
                for m in nbrs(k, side):
                    if m in run: continue
                    if abs(abs(ux * D[m][0] + uy * D[m][1]) - 1.0) > 1 - math.cos(turn): continue
                    run.add(m); todo.append(m)
        if len(run) >= n_min: out.add(j)
    return out


def frames_and_leaders(pl, role, spots, keep=(), wire_runs=False):
    """pl: the paths. spots: (x0, y0, x1, y1) boxes of the dropped lettering. keep: path indexes never taken
    (symbols). Returns the indexes of the paths that frame those spots and of the lines leading off the frames, and
    which spots were framed, and the frames' boxes."""
    thin = [k for k, p in enumerate(pl) if k not in keep and role(p) != 'wall' and p['items']
            and p['type'] == 's' and (max(p['rect'].width, p['rect'].height) <= 60 or len(p['items']) == 1)]
    if not thin or not spots: return set(), [], []
    R = np.array([[pl[k]['rect'].x0, pl[k]['rect'].y0, pl[k]['rect'].x1, pl[k]['rect'].y1] for k in thin])
    E = np.array([[c for e in _ends(pl[k]) for c in e] for k in thin])         # x0 y0 x1 y1 of each path's ends
    big = np.maximum(R[:, 2] - R[:, 0], R[:, 3] - R[:, 1]) >= 1.5               # (not a hatch's specks)
    small = np.maximum(R[:, 2] - R[:, 0], R[:, 3] - R[:, 1]) <= 60              # a frame's pieces (a leader can be long)
    if wire_runs:                 # wires drawn in short straight pieces never frame a label or lead from one
        big[list(_smooth_runs(pl, thin, R, E, range(len(thin)), role))] = False
    def touching(ks, tol=0.8):
        """Thin paths with an end on one of ks: at its ends, or on its line (a leader meeting a circle)."""
        ks = list(ks)
        bx = R[ks]; u = (bx[:, 0].min() - tol, bx[:, 1].min() - tol, bx[:, 2].max() + tol, bx[:, 3].max() + tol)
        sel = np.nonzero(big & (R[:, 0] <= u[2]) & (R[:, 2] >= u[0]) & (R[:, 1] <= u[3]) & (R[:, 3] >= u[1]))[0]
        if not len(sel): return set()
        pts = E[ks].reshape(-1, 2)
        out = set()
        for e in (E[sel, :2], E[sel, 2:]):
            d = np.hypot(e[:, None, 0] - pts[None, :, 0], e[:, None, 1] - pts[None, :, 1]).min(axis=1)
            out |= set(sel[d <= tol].tolist())
            inb = ((bx[None, :, 0] - tol <= e[:, None, 0]) & (e[:, None, 0] <= bx[None, :, 2] + tol) &
                   (bx[None, :, 1] - tol <= e[:, None, 1]) & (e[:, None, 1] <= bx[None, :, 3] + tol))
            for i in np.nonzero(inb.any(axis=1) & (d > tol))[0]:
                j = int(sel[i])
                if j not in out and _on_any(pl, [thin[ks[m]] for m in np.nonzero(inb[i])[0]], e[i, 0], e[i, 1], tol): out.add(j)
        return out - set(ks)
    gone = set(); found = []; boxes = []
    for n, (x0, y0, x1, y1) in enumerate(spots):
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2; h = max(2.0, min(x1 - x0, y1 - y0))
        m = max(4.0 * h, 16.0)
        sel = (big & small & (R[:, 0] <= x1 + 1.5 * h) & (R[:, 2] >= x0 - 1.5 * h) & (R[:, 1] <= y1 + 1.5 * h) & (R[:, 3] >= y0 - 1.5 * h)
               & ~((x0 - 0.5 <= R[:, 0]) & (R[:, 2] <= x1 + 0.5) & (y0 - 0.5 <= R[:, 1]) & (R[:, 3] <= y1 + 0.5)))
        near = {j for j in np.nonzero(sel)[0].tolist() if j not in gone}      # (all at once: a sheet has thousands of spots)
        best = None
        for s in near:              # each frame the spot is in: the pieces around it, joined end to end
            comp = {s}; grow = {s}
            while grow:
                # a frame hugs what it frames: its pieces stay close (not on along wires to the symbols they join)
                nxt = {j for j in touching(comp) if j not in comp and R[j, 2] - R[j, 0] <= 60 and R[j, 3] - R[j, 1] <= 60
                       and R[j, 0] >= x0 - m and R[j, 2] <= x1 + m and R[j, 1] >= y0 - m and R[j, 3] <= y1 + m}
                nxt = {j for j in nxt if max(R[list(comp | {j}), 2].max() - R[list(comp | {j}), 0].min(),
                                             R[list(comp | {j}), 3].max() - R[list(comp | {j}), 1].min()) <= 90}
                grow = nxt; comp |= nxt
            bx = (R[list(comp), 0].min(), R[list(comp), 1].min(), R[list(comp), 2].max(), R[list(comp), 3].max())
            if not (bx[0] - 0.5 <= cx <= bx[2] + 0.5 and bx[1] - 0.5 <= cy <= bx[3] + 0.5): continue
            if not _surrounds(pl, [thin[j] for j in comp], cx, cy): continue
            if best is None or len(comp) > len(best): best = comp
        if best:
            gone |= best; found.append(n)
            b = R[list(best)]; boxes.append((b[:, 0].min(), b[:, 1].min(), b[:, 2].max(), b[:, 3].max()))
    if not gone: return set(), found, boxes
    # the leaders: lines running off a frame, end to end, and a grid line's dashes on after them
    lead = set(); front = set(gone)
    for b in boxes:              # a cut line from the middle of a section bubble
        one = np.array([len(pl[k]['items']) == 1 and pl[k]['items'][0][0] == 'l' for k in thin])
        for e in (E[:, :2], E[:, 2:]):
            inside = one & (e[:, 0] > b[0] + 1) & (e[:, 0] < b[2] - 1) & (e[:, 1] > b[1] + 1) & (e[:, 1] < b[3] - 1)
            lead |= set(np.nonzero(inside)[0].tolist()) - gone
    front |= lead
    line = lambda j: len(pl[thin[j]]['items']) == 1 and pl[thin[j]]['items'][0][0] == 'l'
    first = {j for j in touching(front) if j not in gone and j not in lead and line(j)}
    lead |= first; front = first
    for _ in range(3):              # a leader bends a time or two (a grid line's jog): only where nothing else meets it
        nxt = set()
        for j in front:
            more = touching({j}) - gone - lead
            if len(more) == 1 and line(next(iter(more))): nxt |= more
        if not nxt: break
        lead |= nxt; front = nxt
    lead |= _dashes_on(pl, thin, R, gone | lead)
    out = {thin[j] for j in gone | lead}
    for k, p in enumerate(pl):    # a section's cut line (often the heavy pen) from the bubble's middle or its point
        it = p['items']
        if k in out or k in keep or len(it) != 1 or it[0][0] != 'l' or p['type'] != 's': continue
        for q in (it[0][1], it[0][2]):
            if any(b[0] - 0.5 <= q.x <= b[2] + 0.5 and b[1] - 0.5 <= q.y <= b[3] + 0.5 for b in boxes):
                out.add(k); break
    return out, found, boxes


def _on_any(pl, ks, x, y, tol):
    from .vec import polylines
    for k in ks:
        for q in polylines(pl[k]):
            for a, b in zip(q[:-1], q[1:]):
                d = b - a; L2 = float(d @ d)
                t = 0.0 if L2 == 0 else max(0.0, min(1.0, float((np.array([x, y]) - a) @ d) / L2))
                if math.hypot(*(a + t * d - [x, y])) <= tol: return True
    return False


def _surrounds(pl, ks, cx, cy):
    """The pieces lie around the spot on (nearly) every side: rays from it left, right, up and down meet them."""
    from .vec import polylines
    segs = [(a, b) for k in ks for q in polylines(pl[k]) for a, b in zip(q[:-1], q[1:])]
    hits = 0
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        for a, b in segs:
            # does the ray from (cx, cy) along (dx, dy) cross segment ab?
            ex, ey = b[0] - a[0], b[1] - a[1]
            den = dx * ey - dy * ex
            if abs(den) < 1e-9: continue
            t = ((a[0] - cx) * ey - (a[1] - cy) * ex) / den
            u = ((a[0] - cx) * dy - (a[1] - cy) * dx) / den
            if t > 0 and 0 <= u <= 1: hits += 1; break
    return hits >= 3


def _dashes_on(pl, thin, R, lead):
    """A grid line goes on past its leader as long dashes, square to the sheet: follow them, exactly in line,
    while the gaps stay short (it can pass under a wall)."""
    out = set(); lead = set(lead)
    # the level (and the upright) strokes, in order of where their line lies: each lead looks only along its own
    lines = {}
    for horiz in (True, False):
        flat = np.nonzero((R[:, 3] - R[:, 1] <= 0.3) if horiz else (R[:, 2] - R[:, 0] <= 0.3))[0]
        mid = ((R[flat, 1] + R[flat, 3]) if horiz else (R[flat, 0] + R[flat, 2])) / 2
        o = np.argsort(mid, kind='stable'); lines[horiz] = (flat[o], mid[o])
    for j in list(lead):
        w, h = R[j, 2] - R[j, 0], R[j, 3] - R[j, 1]
        if min(w, h) > 0.3: continue
        horiz = bool(w > h); flat, mid = lines[horiz]
        line = (R[j, 1] + R[j, 3]) / 2 if horiz else (R[j, 0] + R[j, 2]) / 2
        near = np.sort(flat[np.searchsorted(mid, line - 0.31):np.searchsorted(mid, line + 0.31)])
        near = near[np.abs(((R[near, 1] + R[near, 3]) if horiz else (R[near, 0] + R[near, 2])) / 2 - line) <= 0.3]
        near = np.array([i for i in near.tolist() if i not in lead], int)
        if not len(near): continue
        lo, hi = (R[near, 0], R[near, 2]) if horiz else (R[near, 1], R[near, 3])
        for sgn in (1, -1):
            at = (R[j, 2] if sgn > 0 else R[j, 0]) if horiz else (R[j, 3] if sgn > 0 else R[j, 1])
            free = np.ones(len(near), bool); chain = []
            while True:
                gap = (lo - at) if sgn > 0 else (at - hi)
                cand = free & (gap >= -0.3) & (gap < 40)
                if not cand.any(): break
                i = int(np.where(cand, gap, 1e9).argmin()); free[i] = False; chain.append(int(near[i]))
                at = hi[i] if sgn > 0 else lo[i]
            # a grid line is dash-dot (long dashes with short ones or dots between); even dashes are the building's
            # hidden lines
            L = [max(R[i, 2] - R[i, 0], R[i, 3] - R[i, 1]) for i in chain]
            longs = [l for l in L if l >= 1.5]
            if chain and (sum(l < 1.5 for l in L) >= 0.25 * len(longs) or (len(longs) >= 3 and max(longs) >= 2.5 * min(longs))):
                out.update(chain)
    return out


def clouds(pl, role, keep=()):
    """Clouds: a closed ring of small arcs, one after another (around a revision or a chase). Indexes of their pieces."""
    from collections import defaultdict
    arcs = [k for k, p in enumerate(pl) if k not in keep and p['type'] == 's' and role(p) != 'wall' and p['items']
            and all(i[0] == 'c' or (i[0] == 'l' and math.hypot(i[1].x - i[2].x, i[1].y - i[2].y) < 0.5) for i in p['items'])
            and any(i[0] == 'c' for i in p['items']) and 2 <= max(p['rect'].width, p['rect'].height) <= 40]
    key = lambda q: (round(q[0] * 2), round(q[1] * 2))
    at = defaultdict(list)
    for k in arcs:
        for q in _ends(pl[k]): at[key(q)].append(k)
    seen, out = set(), set()
    for k in arcs:
        if k in seen: continue
        comp, todo = {k}, [k]
        while todo:
            j = todo.pop()
            for q in _ends(pl[j]):
                for i in at[key(q)]:
                    if i not in comp: comp.add(i); todo.append(i)
        seen |= comp
        if len(comp) < 6: continue
        ends = defaultdict(int)
        for j in comp:
            for q in _ends(pl[j]): ends[key(q)] += 1
        if sum(v != 2 for v in ends.values()) > 2: continue            # a ring (allowing one break)
        xs = [pl[j]['rect'].x0 for j in comp] + [pl[j]['rect'].x1 for j in comp]
        ys = [pl[j]['rect'].y0 for j in comp] + [pl[j]['rect'].y1 for j in comp]
        if max(max(xs) - min(xs), max(ys) - min(ys)) < 20: continue    # a symbol's circle
        out |= comp
    return out


def dimension_lines(pl, role, boxes, keep=()):
    """The dimension line under (or through) each dropped dimension figure (boxes), with its ticks and the short
    extension lines at its ends and joints. Indexes of their paths."""
    def straight(p):
        it = p['items']
        return p['type'] == 's' and it and all(i[0] == 'l' for i in it) and role(p) != 'wall'
    segs = {}
    for k, p in enumerate(pl):
        if k in keep or not straight(p): continue
        a, b = p['items'][0][1], p['items'][-1][2]
        segs[k] = (a.x, a.y, b.x, b.y)
    out = set()
    for x0, y0, x1, y1 in boxes:
        horiz = (x1 - x0) >= (y1 - y0)
        h = max(1.0, min(x1 - x0, y1 - y0)); L = max(x1 - x0, y1 - y0)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        u = (lambda s: (s[0], s[1], s[2], s[3])) if horiz else (lambda s: (s[1], s[0], s[3], s[2]))   # along, across
        c_al, c_ac = (cx, cy) if horiz else (cy, cx)
        flat = {k: u(s) for k, s in segs.items() if abs(u(s)[1] - u(s)[3]) <= 0.3 and abs(u(s)[0] - u(s)[2]) > 0.5}
        near = [k for k, (a0, a1, b0, b1) in flat.items() if min(a0, b0) - 0.5 <= c_al <= max(a0, b0) + 0.5
                and abs(a1 - c_ac) <= 1.6 * h]
        if not near: continue
        k0 = min(near, key=lambda k: abs(flat[k][1] - c_ac))
        line = flat[k0][1]
        lo, hi = min(flat[k0][0], flat[k0][2]), max(flat[k0][0], flat[k0][2])
        chain = {k0}
        grew = True
        while grew:                    # the line's pieces, end to end, between its ticks
            grew = False
            for k, (a0, a1, b0, b1) in flat.items():
                if k in chain or abs(a1 - line) > 0.3: continue
                l, r = min(a0, b0), max(a0, b0)
                if l <= hi + 1.0 and r >= lo - 1.0: chain.add(k); lo, hi = min(lo, l), max(hi, r); grew = True
        if hi - lo < 0.8 * L: continue
        joints = sorted({round(v, 1) for k in chain for v in (flat[k][0], flat[k][2])})
        for k, s in segs.items():
            if k in chain: continue
            a0, a1, b0, b1 = u(s)
            n = math.hypot(b0 - a0, b1 - a1)
            # a tick: short, crossing the line at a joint
            mid = ((a0 + b0) / 2, (a1 + b1) / 2)
            if n <= 2.5 * h and abs(mid[1] - line) <= 1.0 and any(abs(mid[0] - j) <= 1.0 for j in joints):
                chain.add(k); continue
            # an extension line: square to it at a joint, reaching to (or a little past) it
            if abs(a0 - b0) <= 0.3 and n <= 12 * h and any(abs(a0 - j) <= 0.5 for j in joints) \
                    and min(a1, b1) - 1.0 <= line <= max(a1, b1) + 1.0 + 0 * n:
                chain.add(k)
        out |= chain
    return out


def section_bars(pl, role, keep=()):
    """A wall section's cut mark: a short solid black bar outside the plan with the cut line running square off it
    (Koelbel). Indexes of the bar, its outline and its cut line."""
    bars = []
    for k, p in enumerate(pl):
        r = p['rect']; it = p['items']; f = p.get('fill')
        if k in keep or p['type'] not in ('f', 'fs') or f is None or max(f[:3]) > 0.1 or not it: continue
        if not all(i[0] in ('l', 're') for i in it) or len(it) > 6: continue
        lo, hi = min(r.width, r.height), max(r.width, r.height)
        if 3 <= lo <= 12 and 15 <= hi <= 45 and hi >= 2.5 * lo: bars.append(k)
    if not bars: return set()
    lines = {}
    for k, p in enumerate(pl):
        it = p['items']
        if k in keep or p['type'] != 's' or len(it) != 1 or it[0][0] != 'l' or role(p) == 'wall': continue
        lines[k] = (it[0][1].x, it[0][1].y, it[0][2].x, it[0][2].y)
    out = set()
    for b in bars:
        r = pl[b]['rect']; out.add(b); along_x = r.width >= r.height
        for k, (x0, y0, x1, y1) in lines.items():
            if min(x0, x1) >= r.x0 - 0.6 and max(x0, x1) <= r.x1 + 0.6 and min(y0, y1) >= r.y0 - 0.6 and max(y0, y1) <= r.y1 + 0.6:
                out.add(k); continue                                     # its outline
            sq = abs(x0 - x1) <= 0.3 if along_x else abs(y0 - y1) <= 0.3     # square to the bar
            if not sq or math.hypot(x1 - x0, y1 - y0) < 20: continue
            if any(r.x0 - 1.5 <= x <= r.x1 + 1.5 and r.y0 - 1.5 <= y <= r.y1 + 1.5 for x, y in ((x0, y0), (x1, y1))):
                # the cut line, and on past a gap or two in line with it
                chain = {k}; at = (x0 + x1) / 2 if along_x else (y0 + y1) / 2
                lo_, hi_ = (min(y0, y1), max(y0, y1)) if along_x else (min(x0, x1), max(x0, x1))
                grew = True
                while grew:
                    grew = False
                    for j, (a0, b0, a1, b1) in lines.items():
                        if j in chain: continue
                        if along_x:
                            if abs(a0 - a1) > 0.3 or abs((a0 + a1) / 2 - at) > 0.3: continue
                            l, h = min(b0, b1), max(b0, b1)
                        else:
                            if abs(b0 - b1) > 0.3 or abs((b0 + b1) / 2 - at) > 0.3: continue
                            l, h = min(a0, a1), max(a0, a1)
                        if l <= hi_ + 2.0 and h >= lo_ - 2.0: chain.add(j); lo_, hi_ = min(lo_, l), max(hi_, h); grew = True
                out |= chain
    return out


def vanity_bars(pl, role):
    """Koelbel's vanity lights: a thin white bar set against a wall face, its back along a wall line the whole way and
    its front out in the room, with a wire leaving its front (a window or a door's panel has no wire; it has wall on
    neither side, or on both). (cx, cy, hw, hh, ux, uy): ux, uy point from the wall into the room."""
    from .vec import polylines, pen_key
    H, V = [], []                                  # wall lines: (fixed, lo, hi)
    for p in pl:
        if p['type'] != 's' or role(p) != 'wall': continue
        for ln in polylines(p):
            for a, b in zip(ln, ln[1:]):
                if abs(a[0] - b[0]) <= 0.3: V.append((a[0], min(a[1], b[1]), max(a[1], b[1])))
                elif abs(a[1] - b[1]) <= 0.3: H.append((a[1], min(a[0], b[0]), max(a[0], b[0])))
    def cover(lines, pos, lo, hi, side):
        tot = sum(max(0.0, min(hi, h) - max(lo, l)) for f, l, h in lines if -0.3 <= (f - pos) * side <= 1.8)
        return tot / max(hi - lo, 1e-6)
    # stroke ends (lines and curves of a real pen, not the hatch's hairline dots): where wires start
    ends = []
    for p in pl:
        if p['type'] != 's' or (p.get('width') or 0) < 0.3: continue
        it = [i for i in p['items'] if i[0] in ('l', 'c')]
        if not it: continue
        a, b = it[0][1], it[-1][-1]
        ends.append((a.x, a.y, b.x, b.y)); ends.append((b.x, b.y, a.x, a.y))
    def through(x, y, vertical, out):
        """A wire drawn in pieces carries on over the bar from here (a light's wire across a window): not its start."""
        return any(abs(x2 - x) <= 0.3 and abs(y2 - y) <= 0.3 and ((ox2 - x) if vertical else (oy2 - y)) * out < 0
                   for x2, y2, ox2, oy2 in ends)
    def wired(r, vertical, front, out):
        """A stroke starting on the bar's front face and heading out into the room."""
        for x, y, ox, oy in ends:
            if vertical:
                if abs(x - front) <= 1.0 and r.y0 + 1 <= y <= r.y1 - 1 and (ox - x) * out >= 1.0 and not through(x, y, vertical, out): return True
            elif abs(y - front) <= 1.0 and r.x0 + 1 <= x <= r.x1 - 1 and (oy - y) * out >= 1.0 and not through(x, y, vertical, out): return True
        return False
    out = []
    for p in pl:
        if p['type'] != 'f' or pen_key(p) != 'fill #ffffff': continue
        # one fill can hold two bars (a double vanity's lights, one path): each of its rectangles alone
        rects, cur = [], []
        for i in p['items']:
            if i[0] == 're':                       # (a rectangle in one piece)
                q = i[1]
                rects += [cur, [('l', q.tl, q.tr), ('l', q.tr, q.br), ('l', q.br, q.bl)]]; cur = []; continue
            if i[0] != 'l': cur = []; continue
            if cur and (abs(cur[-1][2].x - i[1].x) > 0.2 or abs(cur[-1][2].y - i[1].y) > 0.2):
                rects.append(cur); cur = []
            cur.append(i)
        rects.append(cur)
        for seg in rects:
            if len(seg) < 3: continue
            xs = [q.x for i in seg for q in (i[1], i[2])]; ys = [q.y for i in seg for q in (i[1], i[2])]
            import pymupdf
            r = pymupdf.Rect(min(xs), min(ys), max(xs), max(ys))
            a, b = sorted((r.width, r.height))
            if not (3 <= a <= 12 and 20 <= b <= 140 and b >= 3 * a): continue
            vertical = r.height > r.width
            if vertical: c = (cover(V, r.x0, r.y0, r.y1, -1), cover(V, r.x1, r.y0, r.y1, 1))
            else: c = (cover(H, r.y0, r.x0, r.x1, -1), cover(H, r.y1, r.x0, r.x1, 1))
            if not (max(c) >= 0.9 and min(c) <= 0.1): continue
            back_low = c[0] >= c[1]                 # the wall is on the low side (left or top): the room on the high side
            o = 1 if back_low else -1
            front = (r.x1 if back_low else r.x0) if vertical else (r.y1 if back_low else r.y0)
            if not wired(r, vertical, front, o): continue
            ux, uy = (o, 0) if vertical else (0, o)
            out.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, r.width / 2, r.height / 2, ux, uy))
    return out


def revision_clouds(pl):
    """A revision cloud on an elevation: runs of small scallops, end to end (broken where it crosses the
    drawing's lines), that together go round an area. Indexes of their pieces."""
    from collections import defaultdict
    def chord(p):
        (ax, ay), (bx, by) = _ends(p); return math.hypot(bx - ax, by - ay)
    arcs = [k for k, p in enumerate(pl) if p['type'] == 's' and 1 <= len(p['items']) <= 3
            and all(i[0] == 'c' for i in p['items']) and max(p['rect'].width, p['rect'].height) <= 52 and 5 <= chord(p) <= 50]   # (American Legend's big scallops: up to 48)
    # ends within a hair are one point (neighbouring scallops' ends can miss by 0.08 pt, across a half-point line)
    snap = {}; cells = defaultdict(list)
    for k in arcs:
        for q in _ends(pl[k]):
            qk = (round(q[0], 3), round(q[1], 3))
            if qk in snap: continue
            cx, cy = int(math.floor(q[0] * 2)), int(math.floor(q[1] * 2))
            near = [snap[o] for u in (-1, 0, 1) for v in (-1, 0, 1) for o in cells[(cx + u, cy + v)]
                    if math.hypot(o[0] - q[0], o[1] - q[1]) <= 0.3]
            snap[qk] = near[0] if near else (round(q[0] * 2), round(q[1] * 2))
            cells[(cx, cy)].append(qk)
    key = lambda q: snap.get((round(q[0], 3), round(q[1], 3)), (round(q[0] * 2), round(q[1] * 2)))
    at = defaultdict(list)
    for k in arcs:
        for q in _ends(pl[k]): at[key(q)].append(k)
    if any(len(v) > 2 for v in at.values()) and sum(len(v) > 2 for v in at.values()) > 0.1 * len(at): return set()   # a field of scales (shingles)
    seen, runs = set(), []
    for k in arcs:
        if k in seen: continue
        comp, todo = {k}, [k]
        while todo:
            j = todo.pop()
            for q in _ends(pl[j]):
                for i in at[key(q)]:
                    if i not in comp: comp.add(i); todo.append(i)
        seen |= comp
        deg = defaultdict(int)
        for j in comp:
            for q in _ends(pl[j]): deg[key(q)] += 1
        if len(comp) >= 3 and all(v <= 2 for v in deg.values()):
            runs.append((comp, [k2 for k2, v in deg.items() if v == 1]))
    # runs whose loose ends are near each other are one cloud
    par = list(range(len(runs)))
    def top(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    for a in range(len(runs)):
        for b in range(a + 1, len(runs)):
            if any(math.hypot(p[0] - q[0], p[1] - q[1]) <= 100 for p in runs[a][1] for q in runs[b][1]): par[top(b)] = top(a)   # (half-point keys)
    groups = defaultdict(set)
    for i, (comp, _) in enumerate(runs): groups[top(i)] |= comp
    out = set()
    for comp in groups.values():
        if len(comp) < 10: continue
        xs = [pl[j]['rect'].x0 for j in comp] + [pl[j]['rect'].x1 for j in comp]
        ys = [pl[j]['rect'].y0 for j in comp] + [pl[j]['rect'].y1 for j in comp]
        if min(max(xs) - min(xs), max(ys) - min(ys)) < 30: continue     # a row of scallops (a trim), not round an area
        # a cloud's scallops all bulge outward; insulation's loops (a wall section's batts) go both ways
        C = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2); outward = 0
        for j in comp:
            (ax, ay), (bx, by) = _ends(pl[j]); mx, my = (ax + bx) / 2, (ay + by) / 2
            pts = [q for it in pl[j]['items'] for q in it[1:]]
            vx = sum(q.x for q in pts) / len(pts) - mx; vy = sum(q.y for q in pts) / len(pts) - my
            outward += vx * (mx - C[0]) + vy * (my - C[1]) > 0
        if outward < 0.85 * len(comp): continue
        out |= comp
    # the cloud's odd scallops, alone or in twos between the lines it crosses: next to the cloud, the same size
    if out:
        lo, hi = min(chord(pl[j]) for j in out) * 0.8, max(chord(pl[j]) for j in out) * 1.2
        size = {}
        for k in arcs:                                   # how many arcs each arc's end-to-end run has
            if k in size: continue
            comp, todo = {k}, [k]
            while todo:
                j = todo.pop()
                for q in _ends(pl[j]):
                    for i in at[key(q)]:
                        if i not in comp: comp.add(i); todo.append(i)
            for j in comp: size[j] = len(comp)
        xs = [v for j in out for v in (pl[j]['rect'].x0, pl[j]['rect'].x1)]
        ys = [v for j in out for v in (pl[j]['rect'].y0, pl[j]['rect'].y1)]
        C = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
        def outward(j):
            (ax, ay), (bx, by) = _ends(pl[j]); mx, my = (ax + bx) / 2, (ay + by) / 2
            pts = [q for it in pl[j]['items'] for q in it[1:]]
            return (sum(q.x for q in pts) / len(pts) - mx) * (mx - C[0]) + (sum(q.y for q in pts) / len(pts) - my) * (my - C[1]) > 0
        while True:
            cnt = defaultdict(int)
            for j in out:
                for q in _ends(pl[j]): cnt[key(q)] += 1
            loose = [(q[0] / 2, q[1] / 2) for q, v in cnt.items() if v == 1]
            new = {k for k in arcs if k not in out and size[k] <= 2 and lo <= chord(pl[k]) <= hi and outward(k) and
                   any(math.hypot(q[0] - e[0], q[1] - e[1]) <= 20 for q in _ends(pl[k]) for e in loose)}
            if not new: break
            out |= new
    return out
