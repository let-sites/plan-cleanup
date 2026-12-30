"""Changing the wires of a cleaned plan by hand: bend one, move its end to another symbol, add one.
A wire is one arc, or two or three end to end where the builder's curve bends more at one end.
Drawing units throughout; a piece is ('a', index in result.arcs) or ('l', index in result.lines)."""
from __future__ import annotations
import math
from .wiring import arc_through, arc_points

NEAR = 0.5          # a wire's end this close to a symbol's centre is on it


def _ends(res, ref):
    if ref[0] == 'l':
        q = res.lines[ref[1]][1]; return tuple(q[0]), tuple(q[-1])
    _, cx, cy, r, a0, a1 = res.arcs[ref[1]]
    return tuple((cx + r * math.cos(math.radians(a)), cy + r * math.sin(math.radians(a))) for a in (a0, a1))


def _points(res, ref):
    if ref[0] == 'l': return [tuple(p) for p in res.lines[ref[1]][1]]
    return [tuple(p) for p in arc_points(*res.arcs[ref[1]][1:])]


def symbol_at(res, p, reach=NEAR):
    best = min(res.symbols, key=lambda s: math.hypot(s.x - p[0], s.y - p[1]), default=None)
    return best if best is not None and math.hypot(best.x - p[0], best.y - p[1]) <= reach else None


def pieces(res):
    return [('a', i) for i, a in enumerate(res.arcs) if a[0] == 'wiring'] + \
           [('l', i) for i, l in enumerate(res.lines) if l[0] == 'wiring' and not l[2] and len(l[1]) >= 2]


def whole(res, ref):
    """The pieces of the wire this piece belongs to, in order from one end to the other, and the points along it.
    None if it isn't a wire (a plain line, an arrowhead)."""
    ps = pieces(res)
    if ref not in ps: return None
    ends = {r: _ends(res, r) for r in ps}
    def nxt(p, seen):
        """The one other piece starting at this end, unless a symbol sits there."""
        if symbol_at(res, p): return None
        at = [r for r in ps if r not in seen and any(math.hypot(e[0] - p[0], e[1] - p[1]) < 0.05 for e in ends[r])]
        return at[0] if len(at) == 1 else None
    chain = [ref]; pts = _points(res, ref)
    for _ in range(2):
        while True:
            r = nxt(pts[-1], chain)
            if r is None: break
            q = _points(res, r)
            if math.hypot(q[0][0] - pts[-1][0], q[0][1] - pts[-1][1]) > 0.05: q = q[::-1]
            chain.append(r); pts += q[1:]
        chain.reverse(); pts.reverse()
    return chain, pts


def middle(pts):
    """The point halfway along."""
    s = [0.0]
    for a, b in zip(pts, pts[1:]): s.append(s[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    for (a, b), s0, s1 in zip(zip(pts, pts[1:]), s, s[1:]):
        if s1 >= s[-1] / 2:
            t = (s[-1] / 2 - s0) / ((s1 - s0) or 1.0); return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
    return pts[-1]


def through(a, m, b):
    """The arc (or straight line) from a to b through m, as points to show."""
    f = arc_through(a, m, b)
    return [tuple(p) for p in arc_points(*f[1:])] if f[0] == 'arc' else [tuple(a), tuple(b)]


def moved(pts, k, to):
    """The points of a wire whose end k (0 or -1) goes to a new place: one arc, bowing the same way and as much."""
    a, b = pts[0], pts[-1]; m = middle(pts); L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
    bow = ((m[0] - a[0]) * -uy + (m[1] - a[1]) * ux) / L
    return between(to, b, bow) if k == 0 else between(a, to, bow)


def between(a, b, bow=0.18):
    """A clean arc from a to b, bowing out by this share of its length (+ to the left)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    return through(a, ((a[0] + b[0]) / 2 - dy * bow, (a[1] + b[1]) / 2 + dx * bow), b)


def remove(res, chain):
    for kind, i in sorted(chain, key=lambda r: -r[1]): (res.lines if kind == 'l' else res.arcs).pop(i)


def put(res, a, m, b):
    """Draw a wire from a to b through m. The piece it is."""
    f = arc_through(a, m, b)
    if f[0] == 'arc':
        res.arcs.append(('wiring',) + tuple(float(v) for v in f[1:])); return ('a', len(res.arcs) - 1)
    res.lines.append(('wiring', [tuple(a), tuple(b)], False)); return ('l', len(res.lines) - 1)


def follow_symbol(res, old, new):
    """A symbol went from old to new: the wires that end on it go along."""
    go, new_pts = [], []
    for ref in pieces(res):
        if ref in go: continue
        chain, pts = whole(res, ref)
        k = next((k for k in (0, -1) if math.hypot(pts[k][0] - old[0], pts[k][1] - old[1]) <= NEAR), None)
        if k is not None: go += chain; new_pts.append(moved(pts, k, new))
    remove(res, go)
    for q in new_pts: put(res, q[0], middle(q), q[-1])
    return len(new_pts)


def carry(res, old, new):
    """A symbol was set a little aside, from old to new: the wires that end on it keep the builder's curve, eased
    over to its new place along their length (follow_symbol draws one plain arc instead)."""
    go, add = [], []
    for ref in pieces(res):
        if ref in go: continue
        chain, pts = whole(res, ref)
        k = next((k for k in (0, -1) if math.hypot(pts[k][0] - old[0], pts[k][1] - old[1]) <= NEAR), None)
        if k is None: continue
        run = [_points(res, r) for r in chain]
        size = [sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(q, q[1:])) for q in run]
        total = sum(size) or 1.0; done = 0.0; at = pts[0]
        def eased(q, f):
            f = (f if k else total - f) / total
            return (q[0] + (new[0] - old[0]) * f, q[1] + (new[1] - old[1]) * f)
        for q, L in zip(run, size):
            if math.hypot(q[0][0] - at[0], q[0][1] - at[1]) > math.hypot(q[-1][0] - at[0], q[-1][1] - at[1]): q = q[::-1]
            add.append((eased(q[0], done), eased(middle(q), done + L / 2), eased(q[-1], done + L)))
            done += L; at = q[-1]
        go += chain
    remove(res, go)
    for a, m, b in add: put(res, a, m, b)
    return len(go)
