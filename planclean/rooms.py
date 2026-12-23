"""Room names from another sheet (a ceiling plan often has none; the floor plan always does).

Like the ceiling heights: find the part of another sheet whose walls match this area, read the room names there,
and bring each one across to the same spot. Townhome levels and their ceiling plans look much alike, so a few
of the best-matching spots are read, and the one with the most room names wins."""
from __future__ import annotations
import difflib, math, re
from . import ocr
from .vec import page_text, is_filled
from .heights import HEIGHT, _strokes, _blurred, _match, sheet_look

def _squash(n):
    return re.sub(r'[^A-Z0-9]', '', n.upper())

def room_name(n, names):
    """The builder's words -> our room name ('M.BEDROOM' -> 'MAIN BEDROOM'), or None when it isn't one."""
    n = HEIGHT.sub('', n.upper()).strip(' /')            # 'KITCHEN 9'-0" CLG.': just the room
    opt = re.match(r'OPT(ION(AL)?)?\.? +', n); rn = n[opt.end():] if opt else n
    if len(_squash(rn)) < 2 or len(re.findall(r'\d', rn)) > 1 or re.search(r"['\"/]", rn): return None   # dimensions, door sizes, tags
    keys = {_squash(k): k for k in names}
    m = difflib.get_close_matches(_squash(rn), list(keys), n=1, cutoff=0.8)
    if not m and len(_squash(rn)) >= 5:      # a misread ending is fine when the start is right ('BELROOM 2')
        m = [k for k in difflib.get_close_matches(_squash(rn), list(keys), n=1, cutoff=0.7) if k[:2] == _squash(rn)[:2]]
    if not m: return None
    return ('OPT. ' if opt else '') + names[keys[m[0]]]

def room_words(words, names):
    """[(name, cx, cy)] of the room names among words. A name on two lines ('COVERED' over 'PATIO') is one."""
    words = [w for w in words if w['n'].strip()]
    used, out = set(), []
    def along(w):           # reading direction: across, and the line below (vertical text reads bottom to top)
        return (w['cy'], w['cx']) if not w.get('vert') else (w['cx'], -w['cy'])
    for w in words:
        if id(w) in used: continue
        for v in words:
            if v is w or id(v) in used or bool(v.get('vert')) != bool(w.get('vert')): continue
            (a0, b0), (a1, b1) = along(w), along(v)
            if not (0 < a1 - a0 < 1.6 * max(w['size'], v['size']) and abs(b1 - b0) < 3 * max(w['size'], v['size'])): continue
            both = room_name(w['n'] + ' ' + v['n'], names)
            if both and not (room_name(w['n'], names) and room_name(v['n'], names)):
                used |= {id(w), id(v)}; out.append((both, (w['cx'] + v['cx']) / 2, (w['cy'] + v['cy']) / 2)); break
    for w in words:
        if id(w) in used: continue
        n = room_name(w['n'], names)
        if n: out.append((n, w['cx'], w['cy']))
    return out

def _read_area(page, paths, oreg, typed):
    """Words in one part of a sheet: typed text, or else its letters read from the drawing."""
    inside = lambda r: r.x0 >= oreg[0] and r.x1 <= oreg[2] and r.y0 >= oreg[1] and r.y1 <= oreg[3]
    got = [w for w in typed if oreg[0] <= w['cx'] <= oreg[2] and oreg[1] <= w['cy'] <= oreg[3]]
    if len(typed) >= 20: return got
    area = [p for p in paths if inside(p['rect'])]
    strokes = [p for p in area if not is_filled(p) and max(p['rect'].width, p['rect'].height) < 30]
    if strokes: got += ocr.read_words(strokes, oreg, page.rotation)
    from .engine import drawn_letters                # letters drawn as filled outlines (Koelbel)
    gl = drawn_letters(area)
    if gl: got += [w for w in ocr.read_words(gl, oreg, page.rotation, holes=True) if w['score'] >= 0.5]
    return got

def _peaks(o, e, k=3):
    """Up to k best spots for e in o, each a template's width apart."""
    import numpy as np
    out = []; o = o.copy()
    h, w = e.shape
    for _ in range(k):
        s, (x, y) = _match(o, e)
        if s <= 0: break
        out.append((s, (x, y)))
        o[y:y + h, x:x + w] = 0          # blank paper: skipped next time
    return out

def _inner(region, share=0.2):
    w, h = region[2] - region[0], region[3] - region[1]
    return (region[0] + w * share, region[1] + h * share, region[2] - w * share, region[3] - h * share)

def _inside_fit(mine_inner, inner, paths, dx, dy, reach=8.0):
    """How well this area's inside walls sit on the other sheet's at that spot, and the exact shift there.
    The outside walls are left out: every level of a townhome has the same ones, its rooms are what differ."""
    oreg = (inner[0] - dx - reach, inner[1] - dy - reach, inner[2] - dx + reach, inner[3] - dy + reach)
    near = _strokes([p for p in paths if not is_filled(p) and p['rect'].x1 >= oreg[0] and p['rect'].x0 <= oreg[2]
                     and p['rect'].y1 >= oreg[1] and p['rect'].y0 <= oreg[3]])
    s, loc = _match(_blurred(near, oreg, 1.0), _blurred(mine_inner, inner, 1.0))
    return s, (inner[0] - (oreg[0] + loc[0]), inner[1] - (oreg[1] + loc[1]))

def find_rooms(area_paths, region, sheets, names, progress=lambda m: None, min_score=0.45, near_best=0.1, inset=12.0, within=None):
    """Look through the other sheets for the spot whose drawing matches this area and that has room names there.
    sheets: [(key, page)]. Returns (key, [(name, x, y)] in this sheet's page points, score) or None."""
    mine = _strokes(area_paths)
    if len(mine) < 5: return None
    e = _blurred(mine, region, 0.5)
    inner = _inner(region)
    mine_inner = _strokes([p for p in area_paths if not is_filled(p) and p['rect'].x0 >= inner[0] and p['rect'].x1 <= inner[2]
                           and p['rect'].y0 >= inner[1] and p['rect'].y1 <= inner[3]])
    cands = []
    for n, (key, page) in enumerate(sheets):
        progress(f'Looking for the floor plan ({n + 1} of {len(sheets)} sheets)')
        o, typed = sheet_look(page)             # a quick picture of the sheet: its lines are only read for the likely ones
        if within is not None:                  # it's known which drawing it is (Auto mode, by title): only there
            import numpy as np
            r_ = page.rect if page.rotation % 180 == 0 else page.mediabox
            X0, Y0 = max(0, int((within[0] - r_.x0 - 30) * 0.5)), max(0, int((within[1] - r_.y0 - 30) * 0.5))
            X1, Y1 = int((within[2] - r_.x0 + 30) * 0.5) + 1, int((within[3] - r_.y0 + 30) * 0.5) + 1
            o2 = np.zeros_like(o); o2[Y0:Y1, X0:X1] = o[Y0:Y1, X0:X1]; o = o2
        if len(typed) >= 20 and not room_words(typed, names): continue      # typed, and no room names on it
        for s, loc in _peaks(o, e):
            if s >= min_score:
                r = page.rect if page.rotation % 180 == 0 else page.mediabox
                cands.append([s, key, page, None, typed, (region[0] - (r.x0 + loc[0] / 0.5), region[1] - (r.y0 + loc[1] / 0.5))])
    if not cands: return None
    top = max(c[0] for c in cands)
    cands = [c for c in cands if c[0] >= top - near_best]
    drawn = {}
    for c in cands:
        if c[1] not in drawn: drawn[c[1]] = c[2].get_drawings()
        c[3] = drawn[c[1]]
    if len(mine_inner) >= 5:          # most alike inside first, and to the point
        for c in cands:
            fit, (dx, dy) = _inside_fit(mine_inner, inner, c[3], *c[5])
            c[0] = fit
            if fit > 0.3: c[5] = (dx, dy)
    cands.sort(key=lambda c: -c[0])
    for i, (s, key, page, paths, typed, (dx, dy)) in enumerate(cands[:3]):
        if i and s < cands[0][0] - 0.15: break        # clearly a different floor
        progress('Reading the room names')
        oreg = (region[0] - dx, region[1] - dy, region[2] - dx, region[3] - dy)
        found = [(nm, x + dx, y + dy) for nm, x, y in room_words(_read_area(page, paths, oreg, typed), names)]
        found = [f for f in found if region[0] + inset <= f[1] <= region[2] - inset and region[1] + inset <= f[2] <= region[3] - inset]
        if found: return key, found, s
    return None
