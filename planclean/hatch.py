"""Hatching and wall fill (Koelbel): a dot hatch strewn over the floor, and walls drawn as a grey fill with every
layer of the wall (board, studs, sheathing) as its own line inside it."""
from __future__ import annotations
from collections import defaultdict
import re


def near_pen(roles):
    """The builder's pen for a path, allowing for a grey a shade off ('#c1c1c1' taught as '#c2c2c2': the same pen,
    put through another program)."""
    from .vec import pen_key
    parsed = defaultdict(list)
    for k, r in roles.items():
        m = re.fullmatch(r'(fill|[\d.]+) #([0-9a-f]{6})', k)
        if m: parsed[m.group(1)].append((tuple(int(m.group(2)[i:i + 2], 16) for i in (0, 2, 4)), r))
    cache = {}
    def role(p, default='misc'):
        k = pen_key(p)
        if k in roles: return roles[k]
        if k not in cache:
            cache[k] = None
            m = re.fullmatch(r'(fill|[\d.]+) #([0-9a-f]{6})', k)
            if m:
                c = tuple(int(m.group(2)[i:i + 2], 16) for i in (0, 2, 4))
                for c2, r in parsed.get(m.group(1), []):
                    if max(abs(a - b) for a, b in zip(c, c2)) <= 3: cache[k] = r; break
                if cache[k] is None and m.group(1) != 'fill':       # a weight a little off a taught one (1.20 for 1.14): that pen
                    w = float(m.group(1))
                    near = [(abs(float(q) - w), r) for q, l in parsed.items() if q != 'fill' and abs(float(q) - w) <= 0.08 * w
                            for c2, r in l if max(abs(a - b) for a, b in zip(c, c2)) <= 3]
                    if near: cache[k] = min(near, key=lambda q: q[0])[1]
        return cache[k] if cache[k] is not None else default
    return role


def pen_weight(roles, paths):
    """How heavy this sheet's lines are drawn next to the builder's usual ones (1.6: the same pens, all plotted that
    much thicker): the one factor that turns the sheet's line weights into the taught ones. 1.0: the usual, or can't tell."""
    from .vec import pen_key
    known = {k for k in roles if not k.startswith('fill')}
    n = defaultdict(int)
    for p in paths:
        w = p.get('width') or 0
        if w > 0 and p['type'] == 's': n[round(w, 4), pen_key(p).split()[1]] += 1
    total = sum(n.values())
    if total < 50 or not known: return 1.0
    def share(g):
        """(the part of the sheet's lines, and how many of its pens, that are the builder's at this factor)"""
        hit = [(c, w) for w, c in n if any(abs(w / g - t) <= max(0.0051, 0.02 * t) for t, tc in taught if tc == c)]
        return sum(n[w, c] for c, w in hit) / total, len(hit)
    taught = [(float(k.split()[0]), k.split()[1]) for k in known]
    one = share(1.0)
    # (its pens can land on others of the builder's by chance, a thin one plotted heavy on the next one up: every pen
    # it's drawn with has to be the builder's, not just most of its lines)
    many = sum(1 for c in n.values() if c >= 5)
    if one[0] >= 0.9 and one[1] >= 0.6 * many: return 1.0
    top = [w for w, c in sorted(n, key=n.get, reverse=True)[:4]]
    tries = {round(w / t, 3) for w in top for t, _ in taught if t > 0.05 and 0.3 <= w / t <= 3.5}
    g = max(tries, key=lambda q: (*(round(s, 2) for s in share(q)), -abs(q - 1)), default=1.0)
    s = share(g)
    if s[0] >= 0.85 and s[0] >= one[0] + 0.15 and s[1] >= max(3, one[1] + 1): return g
    return g if s[0] >= 0.97 and s[1] >= max(4, one[1] + 2, 0.8 * many) else 1.0


def light_fill(p):
    f = p.get('fill')
    return p['type'] in ('f', 'fs') and f is not None and all(0.5 < c < 0.95 for c in f[:3])


def pairs_within(X, reach):
    """Every pair of points no more than reach apart, across and down: two lists of their numbers."""
    import numpy as np
    none = np.zeros(0, np.int64); n = len(X)
    if n < 2: return none, none
    # sorted into squares that wide: each square against itself and four of those round it, so every pair comes up once
    C = np.floor(X / reach).astype(np.int64); C -= C.min(axis=0) - 1
    wide = int(C[:, 1].max()) + 3; key = C[:, 0] * wide + C[:, 1]
    order = np.argsort(key, kind='stable'); ks = key[order]; X = X[order]; at = np.arange(n)
    A, B = [], []
    def look(lo, hi):
        for step in range(int((hi - lo).max())):
            i = at[lo + step < hi]; j = lo[i] + step
            ok = (np.abs(X[i] - X[j]) <= reach).all(axis=1); A.append(order[i[ok]]); B.append(order[j[ok]])
    look(at + 1, np.searchsorted(ks, ks, side='right'))
    for off in (1, wide - 1, wide, wide + 1): look(np.searchsorted(ks, ks + off), np.searchsorted(ks, ks + off, side='right'))
    return np.concatenate(A or [none]), np.concatenate(B or [none])


def speck_groups(specks, tol=0.8):
    """The tiny strokes joined end to end (within tol: a letter's strokes don't quite meet), as lists of indexes
    into specks."""
    import numpy as np
    n = len(specks)
    if not n: return []
    P = np.empty((2 * n, 2))
    for i, p in enumerate(specks):
        _, a, b = p['items'][0][:3]; P[2 * i] = a.x, a.y; P[2 * i + 1] = b.x, b.y
    A, B = pairs_within(P, tol); d = P[A] - P[B]
    ok = (d[:, 0] ** 2 + d[:, 1] ** 2 <= tol * tol) & (A // 2 != B // 2); A, B = A[ok] // 2, B[ok] // 2
    # joined up: each takes the lowest number next to it until nothing changes
    top = np.arange(n)
    while len(A):
        a, b = top[A], top[B]; lo, hi = np.minimum(a, b), np.maximum(a, b); m = lo != hi
        if not m.any(): break
        np.minimum.at(top, hi[m], lo[m]); A, B = A[m], B[m]
        while True:
            t2 = top[top]
            if (t2 == top).all(): break
            top = t2
    order = np.argsort(top, kind='stable'); cut = np.flatnonzero(np.diff(top[order])) + 1
    ol = order.tolist(); cut = [0] + cut.tolist() + [n]
    return [ol[i:j] for i, j in zip(cut, cut[1:])]


def strokes(specks, g):
    """Specks joined end to end into something bigger are a drawing broken into tiny strokes (a can's circle, a
    switch's S). The hatch's dots are one or two strokes each."""
    if len(g) >= 3: return True
    x0 = min(specks[i]['rect'].x0 for i in g); x1 = max(specks[i]['rect'].x1 for i in g)
    y0 = min(specks[i]['rect'].y0 for i in g); y1 = max(specks[i]['rect'].y1 for i in g)
    return max(x1 - x0, y1 - y0) >= 2.5


def small_strokes(paths):
    return [p for p in paths if p['type'] == 's' and len(p['items']) == 1 and p['items'][0][0] == 'l'
            and max(p['rect'].width, p['rect'].height) < 1.5]


def stroke_sheet(paths):
    """The sheet is drawn the way Koelbel's are: a dot hatch over the floors, the walls filled in grey, and everything
    in short strokes. (Asked of the whole sheet: a small box on it may hold only a few grey walls.)"""
    return sum(1 for p in paths if light_fill(p)) >= 20 and len(small_strokes(paths)) >= 2000


def drawn_in_strokes(paths, near=4.0, sure=False):
    """ids of the tiny straight strokes that are part of a drawing (a letter, a symbol) rather than a hatch's dot:
    runs of them, and the bits within near of a run (an S's upper bowl is two or three strokes, a few points off
    its lower one). sure: the whole sheet is known to be drawn that way (stroke_sheet)."""
    specks = small_strokes(paths)
    if len(specks) < 2000 and not (sure and specks): return set()
    # only on a sheet drawn the way Koelbel's are, a dot hatch over the floors and walls in grey: elsewhere
    # (American Legend's lettering, drawn in strokes as fine) the sheet is left as it always was
    if not sure and sum(1 for p in paths if light_fill(p)) < 20: return set()
    groups = speck_groups(specks)
    box = lambda g: (min(specks[i]['rect'].x0 for i in g), min(specks[i]['rect'].y0 for i in g),
                     max(specks[i]['rect'].x1 for i in g), max(specks[i]['rect'].y1 for i in g))
    core = [g for g in groups if strokes(specks, g)]
    cell = defaultdict(list)
    for g in core:
        b = box(g)
        for cx in range(int((b[0] - near) // 10), int((b[2] + near) // 10) + 1):
            for cy in range(int((b[1] - near) // 10), int((b[3] + near) // 10) + 1): cell[(cx, cy)].append(b)
    out = {id(specks[i]) for g in core for i in g}
    for g in groups:
        if strokes(specks, g): continue
        b = box(g)
        if any(c[0] - near <= b[2] and b[0] <= c[2] + near and c[1] - near <= b[3] and b[1] <= c[3] + near
               for c in cell.get((int(b[0] // 10), int(b[1] // 10)), ())):
            out.update(id(specks[i]) for i in g)
    # a letter's strokes are mostly under 1.5, with the odd one a little longer between them (an S's run breaks
    # there): joined through those, a letter-sized run is a letter too. (A wire drawn the same way runs on: too big)
    links = [p for p in paths if p['type'] == 's' and len(p['items']) == 1 and p['items'][0][0] == 'l'
             and 1.5 <= max(p['rect'].width, p['rect'].height) < 2.0]
    if links:
        allsp = specks + links
        for g in speck_groups(allsp):
            if all(i < len(specks) for i in g) or len(g) < 6: continue
            x0 = min(allsp[i]['rect'].x0 for i in g); x1 = max(allsp[i]['rect'].x1 for i in g)
            y0 = min(allsp[i]['rect'].y0 for i in g); y1 = max(allsp[i]['rect'].y1 for i in g)
            if max(x1 - x0, y1 - y0) <= 12.5: out.update(id(allsp[i]) for i in g)
    return out


def sort_out(pl, sure=False, drawn=None):
    """(gone, walls, poche): ids of paths to leave off (the dot hatch, the grey fills, the layer lines inside a wall) and
    of lines that are wall faces (along a grey wall fill's edge), and the grey wall fills (kept as the walls' grey).
    Only on a sheet drawn that way. drawn: drawn_in_strokes(pl), where it's known already."""
    gone, walls = set(), set()
    # the dot hatch: thousands of specks, touching none of the drawing's other lines
    specks = [p for p in pl if p['type'] == 's' and len(p['items']) == 1 and p['items'][0][0] == 'l'
              and max(p['rect'].width, p['rect'].height) < 1.5]
    if len(specks) >= 2000 or sure:
        ends = defaultdict(int)
        sid = {id(p) for p in specks}
        for p in pl:                    # where the rest of the drawing's lines end (a speck there is part of it)
            if id(p) in sid: continue
            it = p['items']
            if not it or it[0][0] not in ('l', 'c') or it[-1][0] not in ('l', 'c'): continue
            for q in (it[0][1], it[-1][-1]): ends[(round(q.x * 2), round(q.y * 2))] += 1
        key = lambda q: (round(q.x * 2), round(q.y * 2))
        if drawn is None: drawn = drawn_in_strokes(pl, sure=sure)
        if drawn:
            for g in speck_groups(specks):
                if id(specks[g[0]]) in drawn: continue
                if any(ends[key(q)] for i in g for q in specks[i]['items'][0][1:3]): continue
                gone.update(id(specks[i]) for i in g)
        else:
            for p in specks:
                a, b = p['items'][0][1], p['items'][0][2]
                if not ends[key(a)] and not ends[key(b)]: gone.add(id(p))
    fills = [p for p in pl if light_fill(p)]
    if len(fills) < 20 and not sure: return gone, walls, []
    gone |= {id(p) for p in fills}                       # (their edges are drawn as lines too)
    # a wall: its grey strips side by side (the wall's layers) make one band; its two faces are the lines along
    # the band's outer edges, the lines inside it are its layers
    strips = [tuple(p['rect']) for p in fills if min(p['rect'].width, p['rect'].height) <= 20
              and max(p['rect'].width, p['rect'].height) >= 10]
    bands = []
    for horiz in (True, False):
        ss = sorted(((y0, y1, x0, x1) if horiz else (x0, x1, y0, y1)) for x0, y0, x1, y1 in strips
                    if ((x1 - x0) >= (y1 - y0)) == horiz)          # (across lo, across hi, along lo, along hi)
        merged = []
        for b in ss:
            for m in merged:
                ov = min(m[3], b[3]) - max(m[2], b[2])
                if b[0] - m[1] <= 6.0 and ov >= 0.5 * min(m[3] - m[2], b[3] - b[2]):
                    m[0], m[1] = min(m[0], b[0]), max(m[1], b[1]); m[2], m[3] = min(m[2], b[2]), max(m[3], b[3]); break
            else: merged.append(list(b))
        bands += [(horiz, m) for m in merged]
    for p in pl:
        it = p['items']
        if p['type'] != 's' or len(it) != 1 or it[0][0] != 'l': continue
        r = p['rect']
        if r.width > 0.3 and r.height > 0.3: continue                      # square to the sheet only
        horiz = r.width >= r.height
        pos = (r.y0 + r.y1) / 2 if horiz else (r.x0 + r.x1) / 2
        mid = (r.x0 + r.x1) / 2 if horiz else (r.y0 + r.y1) / 2
        for h, (lo, hi, a0, a1) in bands:
            if h != horiz or not (lo - 0.6 <= pos <= hi + 0.6 and a0 - 0.6 <= mid <= a1 + 0.6): continue
            if abs(pos - lo) <= 0.6 or abs(pos - hi) <= 0.6: walls.add(id(p))
            else: gone.add(id(p))
            break
    gone -= walls
    poche = [p for p in fills if min(p['rect'].width, p['rect'].height) <= 20]
    return gone, walls, poche
