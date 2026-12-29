"""Rebuild the builder's dashed wiring as solid lines and arcs.

Builders plot wiring as dashes: each dash is a separate short path. Here the dashes are
chained back together (end to start, continuing in the same direction) and each chain is
fitted with a straight line or a circular arc, which is how wiring is drawn in CAD.
"""
from __future__ import annotations
import math
import numpy as np


def pieces_of(polys, tol=0.05):
    """Join a path's consecutive segments into connected polylines."""
    out = []
    for q in polys:
        q = np.asarray(q, float)
        if len(q) < 2: continue
        if out and np.hypot(*(out[-1][-1] - q[0])) <= tol:
            out[-1] = np.vstack([out[-1], q[1:]])
        else:
            out.append(q)
    return out


def _length(p):
    return float(np.sum(np.hypot(*np.diff(p, axis=0).T))) if len(p) > 1 else 0.0


def _dir(p, at_end):
    """Unit direction leaving the piece at one end (pointing outward)."""
    if at_end:
        a, b = p[max(0, len(p) - 3)], p[-1]
    else:
        a, b = p[min(len(p) - 1, 2)], p[0]
    v = b - a; n = math.hypot(*v)
    return v / n if n > 1e-9 else np.array([0.0, 0.0])


def chain(pieces, gap=7.5, max_turn=40.0):
    """Group pieces into ordered chains. Returns lists of oriented polylines.
    The dots of dash-dot lines are skipped so the dashes on either side join up."""
    pieces = [p for p in pieces if _length(p) >= 1.2]
    n = len(pieces)
    if n == 0: return []
    ends = []                                   # (piece, is_end, point, outward dir)
    for i, p in enumerate(pieces):
        ends.append((i, False, p[0], _dir(p, False)))
        ends.append((i, True, p[-1], _dir(p, True)))
    pts = np.array([e[2] for e in ends])
    cos_max = math.cos(math.radians(max_turn))
    cands = []
    for a in range(len(ends)):
        d = np.hypot(pts[:, 0] - pts[a, 0], pts[:, 1] - pts[a, 1])
        for b in np.nonzero(d <= gap)[0]:
            if b <= a or ends[b][0] == ends[a][0]: continue
            da, db = ends[a][3], ends[b][3]
            if np.dot(da, -db) < cos_max: continue              # must keep going the same way
            g = pts[b] - pts[a]; gl = math.hypot(*g)
            if gl > 0.3 and np.dot(g / gl, da) < cos_max: continue   # the gap must lie along the line
            cands.append((d[b] + 2.0 * (1 - np.dot(da, -db)), a, b))
    cands.sort()
    link = {}
    for _, a, b in cands:
        if a in link or b in link: continue
        link[a] = b; link[b] = a
    # endpoint id e = 2*piece + (1 for its last point, 0 for its first)
    seen = set(); chains = []
    order = sorted(range(n), key=lambda i: ((2 * i) in link) + ((2 * i + 1) in link))   # chain ends first
    for i in order:
        if i in seen: continue
        # enter piece i through a free endpoint if it has one
        enter = 2 * i if (2 * i) not in link else 2 * i + 1
        seq = []; p, e_in = i, enter
        while p not in seen:
            seen.add(p)
            seq.append(pieces[p] if e_in % 2 == 0 else pieces[p][::-1])
            e_out = e_in ^ 1
            if e_out not in link: break
            nxt = link[e_out]; p, e_in = nxt // 2, nxt
        chains.append(seq)
    return chains


def fit(points):
    """('line', p0, p1) | ('arc', cx, cy, r, a0, a1) with a0->a1 counter-clockwise | ('poly', pts)."""
    P = np.asarray(points, float)
    if len(P) < 2: return None
    p0, p1 = P[0], P[-1]
    chord = p1 - p0; L = math.hypot(*chord)
    if L > 1e-6:
        nrm = np.array([-chord[1], chord[0]]) / L
        dev = np.abs((P - p0) @ nrm)
        if dev.max() <= max(0.5, 0.008 * L):
            return ('line', tuple(p0), tuple(p1))
    # algebraic circle fit
    x, y = P[:, 0], P[:, 1]
    A = np.c_[2 * x, 2 * y, np.ones(len(P))]
    try:
        c, *_ = np.linalg.lstsq(A, x * x + y * y, rcond=None)
    except np.linalg.LinAlgError:
        return ('poly', P)
    cx, cy = c[0], c[1]; r = math.sqrt(max(c[2] + cx * cx + cy * cy, 0))
    rms = float(np.sqrt(np.mean((np.hypot(x - cx, y - cy) - r) ** 2)))
    if r <= 0 or r > 50 * max(L, 1) or rms > max(0.6, 0.012 * r):
        return ('poly', P)
    ang = np.unwrap(np.arctan2(y - cy, x - cx))
    sweep = ang[-1] - ang[0]
    if abs(sweep) > math.radians(340): return ('poly', P)
    a0, a1 = math.degrees(ang[0]), math.degrees(ang[-1])
    if sweep < 0: a0, a1 = a1, a0
    return ('arc', cx, cy, r, a0 % 360, a1 % 360)


def arc_points(cx, cy, r, a0, a1, step_deg=3.0):
    sweep = (a1 - a0) % 360 or 360
    n = max(2, int(sweep / step_deg) + 1)
    t = np.radians(a0 + np.linspace(0, sweep, n))
    return np.c_[cx + r * np.cos(t), cy + r * np.sin(t)]


def merge_arcs(arcs, gap=10.0):
    """Join arcs that lie on the same circle and nearly touch. arcs: (role, cx, cy, r, a0, a1)."""
    arcs = list(arcs); changed = True
    def span(a): return (a[5] - a[4]) % 360 or 360
    while changed:
        changed = False
        for i in range(len(arcs)):
            for j in range(i + 1, len(arcs)):
                A, B = arcs[i], arcs[j]
                if A[0] != B[0]: continue
                r = (A[3] + B[3]) / 2
                if abs(A[3] - B[3]) > max(1.0, 0.03 * r) or math.hypot(A[1] - B[1], A[2] - B[2]) > max(1.5, 0.04 * r): continue
                g = math.degrees(gap / r)
                # B continues A (A end -> B start) or A continues B
                for X, Y in ((A, B), (B, A)):
                    d = (Y[4] - X[5]) % 360
                    if d <= g or d >= 360 - min(span(X), span(Y)):
                        new_span = (Y[5] - X[4]) % 360 or 360
                        if new_span >= span(X) and new_span >= span(Y) and new_span < 345:
                            arcs[i] = (A[0], (A[1] + B[1]) / 2, (A[2] + B[2]) / 2, r, X[4], Y[5]); arcs.pop(j)
                            changed = True; break
                if changed: break
            if changed: break
    return arcs


def extend_to_symbols(arcs, sym_xy, reach, stop):
    """Run each arc end on to a symbol that sits on the same circle just past the end.
    sym_xy: Nx2 symbol centres; reach: how far past the end to look; stop: gap left at the symbol."""
    if len(sym_xy) == 0: return arcs
    out = []
    for role, cx, cy, r, a0, a1 in arcs:
        ang = np.degrees(np.arctan2(sym_xy[:, 1] - cy, sym_xy[:, 0] - cx))
        on = np.abs(np.hypot(sym_xy[:, 0] - cx, sym_xy[:, 1] - cy) - r) <= max(stop * 1.5, 0.02 * r)
        lim = math.degrees(reach / r); gap = math.degrees(stop / r)
        span = (a1 - a0) % 360
        e1 = [((a - a1) % 360) for a, o in zip(ang, on) if o and 0 < (a - a1) % 360 <= lim]
        e0 = [((a0 - a) % 360) for a, o in zip(ang, on) if o and 0 < (a0 - a) % 360 <= lim]
        if e1 and min(e1) > gap: a1 = (a1 + min(e1) - gap) % 360
        if e0 and min(e0) > gap and span + min(e0) < 340: a0 = (a0 - min(e0) + gap) % 360
        out.append((role, cx, cy, r, a0, a1))
    return out


def arc_through(a, m, b):
    """Arc from a to b passing through m: ('arc', cx, cy, r, a0, a1) counter-clockwise, or ('line', a, b)."""
    (x1, y1), (x2, y2), (x3, y3) = a, m, b
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    chord = math.hypot(x3 - x1, y3 - y1)
    if abs(d) < 1e-9: return ('line', tuple(a), tuple(b))
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    # nearly straight: the bulge is tiny compared with the length
    sag = abs((x3 - x1) * (y1 - y2) - (x1 - x2) * (y3 - y1)) / max(chord, 1e-9)
    if r > 40 * max(chord, 1e-9) or sag < 0.012 * chord: return ('line', tuple(a), tuple(b))
    t1, t2, t3 = (math.degrees(math.atan2(y - uy, x - ux)) % 360 for x, y in (a, m, b))
    if (t2 - t1) % 360 <= (t3 - t1) % 360:
        return ('arc', ux, uy, r, t1, t3)       # a -> m -> b is counter-clockwise
    return ('arc', ux, uy, r, t3, t1)


def drawn_curves(strokes, least=12.0, corner=45.0):
    """Wires drawn solid, as one curve in many short straight strokes (Koelbel): each stroke starts exactly where the
    one before it ended, bending gently. strokes: (key, a, b) in the order they were drawn.
    Returns (keys, points) for each open curve."""
    runs, keys, pts = [], [], []
    def close():
        if len(keys) >= 4: runs.append((list(keys), np.array(pts, float)))
        keys.clear(); pts.clear()
    for k, a, b in strokes:
        if math.hypot(b[0] - a[0], b[1] - a[1]) < 1e-6: continue
        if pts:
            on = math.hypot(a[0] - pts[-1][0], a[1] - pts[-1][1]) <= 0.05
            if on:
                u = math.atan2(pts[-1][1] - pts[-2][1], pts[-1][0] - pts[-2][0]); v = math.atan2(b[1] - a[1], b[0] - a[0])
                on = abs((v - u + math.pi) % (2 * math.pi) - math.pi) <= math.radians(corner)
            if not on: close()
        if not pts: pts.append(tuple(a))
        pts.append(tuple(b)); keys.append(k)
    close()
    return [(ks, P) for ks, P in runs if open_curve(P, least)]


def open_curve(P, least=12.0):
    """Points that make one bending line long enough for a wire: not straight, not closed on itself (a round symbol)."""
    V = np.diff(P, axis=0); V = V[np.hypot(*V.T) > 1e-6]
    if len(V) < 3: return False
    L = float(np.hypot(*V.T).sum())
    if L < least or float(np.hypot(*(P[-1] - P[0]))) < 0.35 * L: return False
    return float(np.ptp(np.unwrap(np.arctan2(V[:, 1], V[:, 0])))) >= math.radians(8.0)


def follow(P, A, B, skip_a=0.0, skip_b=0.0, tol=1.5, most=3):
    """The builder's curve P redrawn from A to B as one arc, or as two or three end to end where one arc strays from
    it (a wire that bends more at one end). skip_a, skip_b: how far round each end is left out (inside the symbol)."""
    P = np.asarray(P, float); A = np.asarray(A, float); B = np.asarray(B, float)
    keep = (np.hypot(*(P - A).T) > skip_a) & (np.hypot(*(P - B).T) > skip_b)
    Q = P[keep] if keep.sum() >= 2 else P
    # points evenly along the curve
    s = np.r_[0, np.cumsum(np.hypot(*np.diff(Q, axis=0).T))]; n = int(np.clip(s[-1] / 4.0, 8, 60))
    t = np.linspace(0, s[-1], n); Q = np.c_[np.interp(t, s, Q[:, 0]), np.interp(t, s, Q[:, 1])]
    def best(a, q, b):
        """The arc from a to b keeping closest to the points q."""
        got = None; ab = b - a; L = float(np.hypot(*ab)) or 1.0
        if len(q) == 0: return 0.0, ('line', tuple(a), tuple(b))
        for m in list(q[::max(1, len(q) // 12)]) + [None]:
            f = arc_through(tuple(a), tuple(m), tuple(b)) if m is not None else ('line', tuple(a), tuple(b))
            if f[0] == 'arc':
                if (f[5] - f[4]) % 360 > 270: continue
                d = np.abs(np.hypot(q[:, 0] - f[1], q[:, 1] - f[2]) - f[3])
            else: d = np.abs((q - a) @ np.array([-ab[1], ab[0]]) / L)
            d = float(d.max())
            if got is None or d < got[0] - 1e-6: got = (d, f)
        return got if got else (1e9, ('line', tuple(a), tuple(b)))
    one = best(A, Q, B)
    if one[0] <= tol or most < 2: return [one[1]]
    def join(cuts):
        ends = [A] + [Q[c] for c in cuts] + [B]; idx = [0] + list(cuts) + [len(Q) - 1]
        fs = [best(ends[i], Q[idx[i]:idx[i + 1] + 1], ends[i + 1]) for i in range(len(ends) - 1)]
        return max(f[0] for f in fs), [f[1] for f in fs]
    two = min((join([c]) for c in range(2, len(Q) - 2)), key=lambda r: r[0])
    if two[0] <= tol or most < 3: return two[1] if two[0] < 0.7 * one[0] else [one[1]]
    st = max(1, len(Q) // 16)
    three = min((join([c, d]) for c in range(2, len(Q) - 4, st) for d in range(c + 2, len(Q) - 2, st)), key=lambda r: r[0])
    return three[1] if three[0] < 0.7 * two[0] else two[1]
