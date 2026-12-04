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


def frames_and_leaders(pl, role, spots, keep=()):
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
        near = {j for j in range(len(thin)) if j not in gone and big[j] and small[j]
                and R[j, 0] <= x1 + 1.5 * h and R[j, 2] >= x0 - 1.5 * h and R[j, 1] <= y1 + 1.5 * h and R[j, 3] >= y0 - 1.5 * h
                and not (x0 - 0.5 <= R[j, 0] and R[j, 2] <= x1 + 0.5 and y0 - 0.5 <= R[j, 1] and R[j, 3] <= y1 + 0.5)}
        best = None
        for s in near:              # each frame the spot is in: the pieces around it, joined end to end
            comp = {s}; grow = {s}
            while grow:
                nxt = {j for j in touching(comp) if j not in comp and R[j, 2] - R[j, 0] <= 60 and R[j, 3] - R[j, 1] <= 60}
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
    out = set()
    for j in list(lead):
        w, h = R[j, 2] - R[j, 0], R[j, 3] - R[j, 1]
        if min(w, h) > 0.3: continue
        horiz = w > h
        for sgn in (1, -1):
            at = (R[j, 2] if sgn > 0 else R[j, 0]) if horiz else (R[j, 3] if sgn > 0 else R[j, 1])
            line = (R[j, 1] + R[j, 3]) / 2 if horiz else (R[j, 0] + R[j, 2]) / 2
            taken = np.zeros(len(thin), bool); taken[list(lead)] = True
            flat = (R[:, 3] - R[:, 1] <= 0.3) if horiz else (R[:, 2] - R[:, 0] <= 0.3)
            on = np.abs(((R[:, 1] + R[:, 3]) if horiz else (R[:, 0] + R[:, 2])) / 2 - line) <= 0.3
            ok = flat & on
            chain = []
            while True:
                gap = ((R[:, 0] - at) if sgn > 0 else (at - R[:, 2])) if horiz else ((R[:, 1] - at) if sgn > 0 else (at - R[:, 3]))
                cand = ok & ~taken & (gap >= -0.3) & (gap < 40)
                if not cand.any(): break
                i = int(np.where(cand, gap, 1e9).argmin()); taken[i] = True; chain.append(i)
                at = (R[i, 2] if sgn > 0 else R[i, 0]) if horiz else (R[i, 3] if sgn > 0 else R[i, 1])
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
