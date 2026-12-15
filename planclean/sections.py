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
