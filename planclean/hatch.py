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
        return cache[k] if cache[k] is not None else default
    return role


def light_fill(p):
    f = p.get('fill')
    return p['type'] in ('f', 'fs') and f is not None and all(0.5 < c < 0.95 for c in f[:3])


def sort_out(pl):
    """(gone, walls, poche): ids of paths to leave off (the dot hatch, the grey fills, the layer lines inside a wall) and
    of lines that are wall faces (along a grey wall fill's edge), and the grey wall fills (kept as the walls' grey).
    Only on a sheet drawn that way."""
    gone, walls = set(), set()
    # the dot hatch: thousands of specks, touching none of the drawing's other lines
    specks = [p for p in pl if p['type'] == 's' and len(p['items']) == 1 and p['items'][0][0] == 'l'
              and max(p['rect'].width, p['rect'].height) < 1.5]
    if len(specks) >= 2000:
        ends = defaultdict(int)
        sid = {id(p) for p in specks}
        for p in pl:                    # where the rest of the drawing's lines end (a speck there is part of it)
            if id(p) in sid: continue
            it = p['items']
            if not it or it[0][0] not in ('l', 'c') or it[-1][0] not in ('l', 'c'): continue
            for q in (it[0][1], it[-1][-1]): ends[(round(q.x * 2), round(q.y * 2))] += 1
        # specks joined end to end into something bigger are a drawing broken into tiny strokes (a can's circle,
        # a switch's S): kept. The hatch's dots are one or two strokes each.
        key = lambda q: (round(q.x * 2), round(q.y * 2))
        par = list(range(len(specks)))
        def top(i):
            while par[i] != i: par[i] = par[par[i]]; i = par[i]
            return i
        at = defaultdict(list)
        for i, p in enumerate(specks):
            for q in p['items'][0][1:3]: at[key(q)].append(i)
        for v in at.values():
            for j in v[1:]: par[top(j)] = top(v[0])
        groups = defaultdict(list)
        for i in range(len(specks)): groups[top(i)].append(i)
        for g in groups.values():
            if len(g) >= 3: continue
            x0 = min(specks[i]['rect'].x0 for i in g); x1 = max(specks[i]['rect'].x1 for i in g)
            y0 = min(specks[i]['rect'].y0 for i in g); y1 = max(specks[i]['rect'].y1 for i in g)
            if max(x1 - x0, y1 - y0) >= 2.5: continue
            if any(ends[key(q)] for i in g for q in specks[i]['items'][0][1:3]): continue
            gone.update(id(specks[i]) for i in g)
    fills = [p for p in pl if light_fill(p)]
    if len(fills) < 20: return gone, walls, []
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
