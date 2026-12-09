"""Copy the electrical from one cleaned plan onto another of the same house (a blank plan of another elevation).

Both are in drawing inches at full size, so the two plans differ only by where their boxes were drawn:
a shift. The room names give a first guess, the walls settle it. Then the symbols, wires and electrical
notes come across; one whose wall isn't there on this plan (a different window, porch or garage) is
put in Review."""
from __future__ import annotations
import copy, math
import numpy as np
from .result import Result, Text
from .heights import is_height
from .symbols import ORIENTED

CELL = 1.0          # inches: the grid the walls are compared on


def _wall_points(res: Result, roles=('wall',), step=3.0):
    pts = []
    for role, q, _ in res.lines:
        if role not in roles: continue
        for (x0, y0), (x1, y1) in zip(q, q[1:]):
            n = max(1, int(math.hypot(x1 - x0, y1 - y0) / step))
            pts += [(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n) for k in range(n + 1)]
    return np.array(pts, float).reshape(-1, 2)


def _rooms(res: Result):
    out = {}
    for t in res.texts:
        if t.kind == 'room': out.setdefault(' '.join(t.lines).upper(), []).append((t.x, t.y))
    return out


def align(src: Result, dst: Result):
    """(dx, dy) that puts src on dst, and the share of src's walls that then sit on dst's walls (0..1)."""
    S, D = _wall_points(src), _wall_points(dst)
    if not len(S) or not len(D): return 0.0, 0.0, 0.0
    pad = 80.0                                  # inches of room around dst's walls for the search
    ox, oy = D[:, 0].min() - pad, D[:, 1].min() - pad
    Sg = S[:: max(1, len(S) // 3000)]
    def scorer(cell, grow):
        nx, ny = int((D[:, 0].max() + pad - ox) / cell) + 1, int((D[:, 1].max() + pad - oy) / cell) + 1
        grid = np.zeros((nx, ny), bool)
        ix, iy = ((D[:, 0] - ox) / cell).round().astype(int), ((D[:, 1] - oy) / cell).round().astype(int)
        for a in range(-grow, grow + 1):        # a wall within this many cells counts
            for b in range(-grow, grow + 1): grid[np.clip(ix + a, 0, nx - 1), np.clip(iy + b, 0, ny - 1)] = True
        def score(dx, dy):
            i = ((Sg[:, 0] + dx - ox) / cell).round().astype(int); j = ((Sg[:, 1] + dy - oy) / cell).round().astype(int)
            ok = (i >= 0) & (i < nx) & (j >= 0) & (j < ny)
            return float(grid[i[ok], j[ok]].sum()) / len(Sg)
        return score
    loose, tight = scorer(CELL, 1), scorer(0.25, 1)     # near a wall (to find it), then right on its lines
    # first guesses: the shift that lines up each room name both plans have, and the walls' corners
    a, b = _rooms(src), _rooms(dst)
    guesses = [(qb[0][0] - qa[0][0], qb[0][1] - qa[0][1]) for n, qa in a.items() for m, qb in b.items() if n == m and len(qa) == 1 and len(qb) == 1]
    guesses.append((D[:, 0].min() - S[:, 0].min(), D[:, 1].max() - S[:, 1].max()))
    guesses.append((D[:, 0].max() - S[:, 0].max(), D[:, 1].min() - S[:, 1].min()))
    if len(guesses) > 2:
        g = np.array(guesses[:-2]); guesses.insert(0, (float(np.median(g[:, 0])), float(np.median(g[:, 1]))))
    best = max(((loose(dx, dy), dx, dy) for dx, dy in guesses), key=lambda t: t[0])
    # then search around it: wide and coarse, then fine
    for reach, step in ((36.0, 3.0), (4.0, 0.5)):
        _, bx, by = best
        for i in np.arange(-reach, reach + 1e-6, step):
            for j in np.arange(-reach, reach + 1e-6, step):
                s_ = loose(bx + i, by + j)
                if s_ > best[0]: best = (s_, bx + i, by + j)
    fit = best[0]; _, bx, by = best; best = (tight(bx, by), bx, by)
    for i in np.arange(-2.0, 2.0 + 1e-6, 0.1):
        for j in np.arange(-2.0, 2.0 + 1e-6, 0.1):
            s_ = tight(bx + i, by + j)
            if s_ > best[0]: best = (s_, bx + i, by + j)
    best = (fit, best[1], best[2])
    return float(best[1]), float(best[2]), float(best[0])


def copy_electrical(src: Result, dst: Result, label=''):
    """Put src's symbols, wires and electrical notes on dst, lined up by its walls. Returns a summary dict."""
    dx, dy, fit = align(src, dst)
    D = _wall_points(dst, roles=('wall', 'opening', 'misc', 'casework'), step=1.0)
    W = _wall_points(dst, step=1.0)
    lo, hi = (D.min(axis=0), D.max(axis=0)) if len(D) else (np.zeros(2), np.zeros(2))
    def dist(P, x, y):
        return float(np.hypot(P[:, 0] - x, P[:, 1] - y).min()) if len(P) else 1e9
    tag = f'Copied from {label}' if label else 'Copied'
    n_sym = n_check = 0
    for s in src.symbols:
        s = copy.deepcopy(s); s.x += dx; s.y += dy; s.src = ()
        why = ''
        if not (lo[0] - 6 <= s.x <= hi[0] + 6 and lo[1] - 6 <= s.y <= hi[1] + 6):
            why = 'not on this plan'
        elif s.cls in ORIENTED and s.wall is not None and dist(W, s.x, s.y) > s.wall + 3.0 and dist(D, s.x, s.y) > s.wall + 3.0:
            why = 'its wall is different here'
        if why: s.review = f'{tag}: {why}'; n_check += 1
        dst.symbols.append(s); n_sym += 1
    n_wire = 0
    for role, q, f in src.lines:
        if role == 'wiring': dst.lines.append((role, [(x + dx, y + dy) for x, y in q], f)); n_wire += 1
    for role, cx, cy, r, a0, a1 in src.arcs:
        if role == 'wiring': dst.arcs.append((role, cx + dx, cy + dy, r, a0, a1)); n_wire += 1
    # its notes: the electrical ones (dst keeps its own ceiling heights, and the sheet's own scale and title)
    have = [(' '.join(t.lines), t.x, t.y) for t in dst.texts]
    n_note = 0
    for t in src.texts:
        n = ' '.join(t.lines)
        if t.kind != 'note' or is_height(n.upper()) or n.upper().startswith('SCALE'): continue
        x, y = t.x + dx, t.y + dy
        if any(h == n and math.hypot(hx - x, hy - y) < 24 for h, hx, hy in have): continue
        dst.texts.append(Text('note', list(t.lines), x, y, t.review)); n_note += 1
    return {'symbols': n_sym, 'check': n_check, 'wires': n_wire, 'notes': n_note, 'fit': fit, 'shift': (dx, dy)}
