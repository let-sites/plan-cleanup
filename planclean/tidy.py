"""Small leftovers on sheets drawn in tiny strokes (Koelbel): ceiling height markers, push buttons, window edges drawn in
the wiring pen, specks of hatch."""
import math
from .vec import is_filled

def _line(p): return len(p['items']) == 1 and p['items'][0][0] == 'l'

def height_markers(pl, role):
    """A ceiling height's marker: two opposite quarters of a ring filled, its crosshair, and its stem to the height."""
    out = set()
    quarters = [p['rect'] for p in pl if is_filled(p) and p.get('fill') and max(p['fill']) < 0.5 and len(p['items']) == 1
                and p['items'][0][0] == 're' and 3 <= p['rect'].width <= 14 and abs(p['rect'].width - p['rect'].height) <= 0.15 * p['rect'].width]
    for i, a in enumerate(quarters):
        for b in quarters[i + 1:]:
            c = next(((u, v) for u, u2, v, v2 in ((a.x1, b.x0, a.y1, b.y0), (a.x1, b.x0, a.y0, b.y1),
                                                  (a.x0, b.x1, a.y1, b.y0), (a.x0, b.x1, a.y0, b.y1))
                      if abs(u - u2) <= 0.8 and abs(v - v2) <= 0.8), None)
            if c is None: continue
            m = 1.4 * max(a.width, b.width) + 0.5
            for k, p in enumerate(pl):
                q = p['rect']; w, h = max(abs(q.x0 - c[0]), abs(q.x1 - c[0])), max(abs(q.y0 - c[1]), abs(q.y1 - c[1]))
                if max(w, h) > 10 * m: continue
                if max(w, h) <= m: out.add(k)
                elif min(w, h) <= 1.0 and _line(p) and role(p) != 'wall':
                    if min(abs(q.y0 - c[1]), abs(q.y1 - c[1])) <= m if h > w else min(abs(q.x0 - c[0]), abs(q.x1 - c[0])) <= m: out.add(k)
    return out

def push_buttons(pl, role, taken):
    """A push button (a garage door's): a small square on a stem to its wall, with a ring in it. There is no block for
    it, so it stays as drawn. taken: paths of found symbols."""
    out = set()
    pen = [k for k, p in enumerate(pl) if role(p) == 'electrical' and not taken[k] and max(p['rect'].width, p['rect'].height) <= 14]
    short = [(k, pl[k]['rect']) for k in pen if _line(pl[k]) and max(pl[k]['rect'].width, pl[k]['rect'].height) >= 4
             and min(pl[k]['rect'].width, pl[k]['rect'].height) < 0.3]
    flat = [(k, q) for k, q in short if q.width > q.height]; up = [(k, q) for k, q in short if q.width <= q.height]
    for k1, a in flat:
        for k2, b in flat:
            s = b.y0 - a.y0
            if s < 4 or abs(s - a.width) > 0.8 or abs(a.x0 - b.x0) > 0.5 or abs(a.x1 - b.x1) > 0.5: continue
            sides = [k for k, q in up if abs(q.y0 - a.y0) <= 0.6 and abs(q.y1 - b.y0) <= 0.6 and min(abs(q.x0 - a.x0), abs(q.x0 - a.x1)) <= 0.6]
            if len(sides) < 2: continue
            x, y = (a.x0 + a.x1) / 2, (a.y0 + b.y0) / 2
            stem = [k for k, q in flat if abs(q.y0 - y) <= 0.8 and min(abs(q.x1 - a.x0), abs(q.x0 - a.x1)) <= 0.6] + \
                   [k for k, q in up if abs(q.x0 - x) <= 0.8 and min(abs(q.y1 - a.y0), abs(q.y0 - b.y0)) <= 0.6]
            ring = [k for k in pen if max(abs(pl[k]['rect'].x0 - x), abs(pl[k]['rect'].x1 - x), abs(pl[k]['rect'].y0 - y), abs(pl[k]['rect'].y1 - y)) <= 0.25 * s]
            if stem and len(ring) >= 4: out |= {k1, k2, *sides, *stem, *ring}
    return out

def window_edges(lines, spots):
    """A wire is always a curve here, with a symbol at its end: a short straight line square to the sheet with none is a
    window's or a door's edge, drawn in the same pen. spots: [(centre, reach)] of the symbols. Drawing units."""
    faces = [l[1] for l in lines if l[0] == 'wall' and len(l[1]) >= 2]
    def on_wall(x, y):
        for q in faces:
            for (ax, ay), (bx, by) in zip(q, q[1:]):
                if min(ax, bx) - 1 <= x <= max(ax, bx) + 1 and min(ay, by) - 1 <= y <= max(ay, by) + 1:
                    d = math.hypot(bx - ax, by - ay)
                    if d > 3 and abs((x - ax) * (by - ay) - (y - ay) * (bx - ax)) / d <= 1: return True
        return False
    out = []
    for l in lines:
        q = l[1]
        if l[0] == 'wiring' and len(q) == 2:
            w, h = abs(q[0][0] - q[1][0]), abs(q[0][1] - q[1][1])
            if min(w, h) <= 0.3 and max(w, h) <= 40:
                if all(on_wall(*v) for v in q): l = ('opening', q, *l[2:])
                elif not any(math.hypot(v[0] - c[0], v[1] - c[1]) <= r for v in q for c, r in spots): l = ('misc', q, *l[2:])
        out.append(l)
    return out

def specks(lines, small=3.0):
    """Lines left of a floor's or concrete's hatch: scraps under 4 inches across, with nothing longer touching them."""
    def size(q): return max(max(v[0] for v in q) - min(v[0] for v in q), max(v[1] for v in q) - min(v[1] for v in q))
    scrap = {n for n, l in enumerate(lines) if l[0] in ('misc', 'wall', 'opening') and not l[2] and size(l[1]) < small}
    up = {n: n for n in scrap}; ends = {}
    def top(n):
        while up[n] != n: up[n] = up[up[n]]; n = up[n]
        return n
    def cell(v): return int(v[0] // 2), int(v[1] // 2)
    for n in scrap:
        for v in lines[n][1]: ends.setdefault(cell(v), []).append((v, n))
    def by(v):
        x, y = cell(v); return [e for i in (-1, 0, 1) for j in (-1, 0, 1) for e in ends.get((x + i, y + j), ())]
    for n in scrap:
        for v in lines[n][1]:
            for w, o in by(v):
                if math.hypot(v[0] - w[0], v[1] - w[1]) <= 0.5: up[top(n)] = top(o)
    held = set()
    for n, l in enumerate(lines):
        if n in scrap or l[0] == 'poche': continue
        for (ax, ay), (bx, by_) in zip(l[1], l[1][1:]):
            d = math.hypot(bx - ax, by_ - ay); st = max(1, int(d / 1.5))
            for i in range(st + 1):
                v = (ax + (bx - ax) * i / st, ay + (by_ - ay) * i / st)
                for w, o in by(v):
                    if d and abs((w[0] - ax) * (by_ - ay) - (w[1] - ay) * (bx - ax)) / d <= 0.6 and math.hypot(w[0] - v[0], w[1] - v[1]) <= 1.6: held.add(o)
    held = {top(o) for o in held}; whole = {}
    for n in scrap: whole.setdefault(top(n), []).extend(lines[n][1])
    return [l for n, l in enumerate(lines) if not (n in scrap and top(n) not in held and size(whole[top(n)]) < 4.0)]


# half a light's block with its ticks, in inches; a ceiling outlet's block stands on its insert point, its ring above it
LIGHT_HALF = {'ceiling_light': 6.5, 'pendant': 6.5, 'disk_light': 6.5, 'recessed_can': 5.0}
OUTLET_BOX = (-5.0, -1.0, 5.0, 13.0)

def outlets_beside_lights(res, gap=2.0):
    """A ceiling outlet (a garage door opener's) goes next to its light, never on it: a builder draws the two as small
    as a few inches apart, closer than their blocks are wide. It goes to the side its wire comes from, its wire with it."""
    from . import wires
    def on(x, y, s, room=0.0):
        r = LIGHT_HALF.get(s.cls, 6.0) + room
        return x + OUTLET_BOX[0] < s.x + r and x + OUTLET_BOX[2] > s.x - r and y + OUTLET_BOX[1] < s.y + r and y + OUTLET_BOX[3] > s.y - r
    moved = 0
    for o in res.symbols:
        if o.cls != 'ceiling_outlet': continue
        lights = [s for s in res.symbols if s.cls in LIGHT_HALF and on(o.x, o.y, s)]
        if not lights: continue
        l = min(lights, key=lambda s: math.hypot(s.x - o.x, s.y - o.y))
        far = o.x
        for ref in wires.pieces(res):
            pts = wires.whole(res, ref)[1]
            for q in (pts, pts[::-1]):
                if math.hypot(q[0][0] - o.x, q[0][1] - o.y) <= wires.NEAR:      # (where it is two feet before its end)
                    far = next((v[0] for v in q if math.hypot(v[0] - o.x, v[1] - o.y) >= 24.0), q[-1][0])
        side = 1 if (far if abs(far - l.x) > 1 else o.x) >= l.x else -1
        step = LIGHT_HALF[l.cls] + OUTLET_BOX[2] + gap; y = l.y - (OUTLET_BOX[1] + OUTLET_BOX[3]) / 2
        spots = [(l.x + sg * step, y) for sg in (side, -side)]
        x, y = next((q for q in spots if not any(on(*q, s) for s in res.symbols if s is not o)), spots[0])
        old = (o.x, o.y); o.x, o.y = x, y; moved += 1
        wires.carry(res, old, (x, y))
    return moved


def loose_bits(res, box, longest=15.0):
    """Out past the building: a bit of drawing no longer than this that touches nothing (one side of a downspout, a
    speck of a slab's hatch), what is left of something that went. A dashed line's dashes stay. How many went."""
    x0, y0, x1, y1 = box
    out = lambda q: q[0] < x0 - 1 or q[0] > x1 + 1 or q[1] < y0 - 1 or q[1] > y1 + 1
    bits, rest = [], []
    for i, (role, pts, filled) in enumerate(res.lines):
        xs, ys = [q[0] for q in pts], [q[1] for q in pts]
        b = (min(xs), min(ys), max(xs), max(ys))
        (bits if role in ('misc', 'electrical') and max(b[2] - b[0], b[3] - b[1]) <= longest and all(out(q) for q in pts) else rest).append((i, pts, b))
    def close(a, b, tol=0.6):
        """Any end of one on the other."""
        if a[2][0] - tol > b[2][2] or a[2][2] + tol < b[2][0] or a[2][1] - tol > b[2][3] or a[2][3] + tol < b[2][1]: return False
        for p, q in ((a[1], b[1]), (b[1], a[1])):
            for e in (p[0], p[-1]):
                for (ax, ay), (bx, by) in zip(q, q[1:]):
                    L2 = (bx - ax) ** 2 + (by - ay) ** 2
                    f = 0.0 if L2 == 0 else max(0.0, min(1.0, ((e[0] - ax) * (bx - ax) + (e[1] - ay) * (by - ay)) / L2))
                    if math.hypot(ax + f * (bx - ax) - e[0], ay + f * (by - ay) - e[1]) <= tol: return True
        return False
    left = list(bits); gone = set()
    while left:
        comp = [left.pop()]; n = 0
        while n < len(comp):
            more = [b for b in left if close(comp[n], b)]; left = [b for b in left if b not in more]; comp += more; n += 1
        b = (min(c[2][0] for c in comp), min(c[2][1] for c in comp), max(c[2][2] for c in comp), max(c[2][3] for c in comp))
        if max(b[2] - b[0], b[3] - b[1]) > longest or any(close(c, r) for c in comp for r in rest): continue
        mine = {c[0] for c in comp}
        k = 1 if b[3] - b[1] < 0.3 else 0 if b[2] - b[0] < 0.3 else None
        if k is not None and any(c[0] not in mine and c[2][k + 2] - c[2][k] < 0.3 and abs(c[2][k] - b[k]) < 0.3
                                 and c[2][3 - k] - c[2][1 - k] >= 1 for c in bits + rest): continue      # (one of a row of dashes)
        gone |= mine
    if gone: res.lines[:] = [l for i, l in enumerate(res.lines) if i not in gone]
    return len(gone)
