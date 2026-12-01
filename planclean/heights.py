"""Ceiling heights from another sheet (the floor plan shows them, the electrical plan often doesn't).

Read the room names and the height notes on the other sheet, line that sheet up with the cleaned plan by
the room names they share, and bring each height across to the same spot."""
from __future__ import annotations
import difflib, math, re
from . import ocr
from .vec import page_text, is_filled

CLG = r"(C[L1I][GC6]\.?|CEILING|CEIL\.?)"
HEIGHT = re.compile(r"\d+' ?-? ?\d*( \d/\d+)?\"? ?" + CLG + r"|\b\d{2,3} ?" + CLG +
                    r"|\bVAULT(ED)?\b|\bTRAY\b|\bCOFFER(ED)?\b|" + CLG + r" ?HG?T\.? ?VARIES")

def fix_reading(n):
    """Read off drawn letters: a 9 often comes back as Q (or g), V as Y. Only inside a ceiling height."""
    if not re.search(CLG, n.upper()): return n
    n = re.sub(r"(?<![A-Z0-9])[QqgO](?=' ?-)", '9', n)                 # Q'-1 1/8" CLG. -> 9'-1 1/8" CLG.
    n = re.sub(r"(?<=\d)[QqgO](?=' ?-)", '9', n)                       # 1Q'-0" -> 19'-0"
    return re.sub(r'\bYARIES\b', 'VARIES', n)

# Heights builders use again and again: a half-misread one snaps to the closest of these (or of the ones read
# cleanly on the same sheet), so a 9 read as Q or a dropped mark doesn't lose it.
COMMON = ["8'-0\" CLG.", "9'-0\" CLG.", "10'-0\" CLG.", "8'-1 1/8\" CLG.", "9'-1 1/8\" CLG.", "10'-1 1/8\" CLG.",
          "CLG. HGT. VARIES", "VAULTED CLG.", "TRAY CLG."]
LOOSE_CLG = re.compile(r"C[L1I|][GC6]")

def _squash(n):
    return re.sub(r'[^A-Z0-9/]', '', n.upper().replace('Q', '9'))

def snap_heights(words):
    """OCR words that look like a ceiling height but don't read as one: snap them to the closest known height."""
    clean = [w['n'] for w in words if is_height(w['n'].upper())]
    stds = list(dict.fromkeys(clean + COMMON))
    out = []
    for w in words:
        n = w['n'].upper()
        if not is_height(n) and LOOSE_CLG.search(n) and (re.search(r"\d|Q", n) or 'VAR' in n or 'YAR' in n):
            best = max(stds, key=lambda t: difflib.SequenceMatcher(None, _squash(n), _squash(t)).ratio())
            if difflib.SequenceMatcher(None, _squash(n), _squash(best)).ratio() >= 0.6: w = dict(w, n=best, snapped=True)
        out.append(w)
    return out

def is_height(n):
    return bool(HEIGHT.search(n))

def read_sheet(page, progress=lambda m: None):
    """Words on a whole sheet: typed text when it has some, otherwise read from the drawn letters."""
    words = ocr.typed_words(page_text(page), page.rotation)
    if len(words) < 20:
        progress('Reading the sheet (a minute or so)')
        letters = [p for p in page.get_drawings() if not is_filled(p) and max(p['rect'].width, p['rect'].height) < 30]
        r = page.rect if page.rotation % 180 == 0 else page.mediabox
        words += ocr.read_words(letters, (r.x0, r.y0, r.x1, r.y1), page.rotation)
    return words

def _room_key(n, names):
    n = re.sub(r'^OPT\.? +', '', n)
    m = difflib.get_close_matches(n, list(names), n=1, cutoff=0.8)
    return names[m[0]] if m else None

def estimate(words, plan_rooms, room_names, tol=45.0):
    """Rough offset (other sheet -> this plan's page) from the room names both sheets share.
    Room names sit in slightly different spots on each sheet, so it's only good to a few dozen points."""
    key = lambda n: re.sub(r'^OPT\.? +', '', n)
    other = [(_room_key(HEIGHT.sub('', w['n']).strip(' /'), room_names), w['cx'], w['cy']) for w in words]
    deltas = [(px - ox, py - oy) for name, px, py in plan_rooms for oname, ox, oy in other if oname and oname == key(name)]
    best = []
    for d in deltas:
        near = [e for e in deltas if abs(e[0] - d[0]) < tol and abs(e[1] - d[1]) < tol]
        if len(near) > len(best): best = near
    if len(best) < 2 and len(plan_rooms) > 1: return None              # one match alone could be the wrong floor
    if not best: return None
    xs = sorted(e[0] for e in best); ys = sorted(e[1] for e in best)
    return xs[len(xs) // 2], ys[len(ys) // 2], len(best)

def refine(plan_walls, region, other_paths, est, pens, reach=80.0):
    """Line the walls up exactly: the plan's walls slid over the other sheet's, near the rough offset."""
    import cv2, numpy as np
    from .vec import raster, pen_key
    dx, dy = est[0], est[1]
    oreg = (region[0] - dx - reach, region[1] - dy - reach, region[2] - dx + reach, region[3] - dy + reach)
    O = [p for p in other_paths if pen_key(p) in pens and p['rect'].x1 >= oreg[0] and p['rect'].x0 <= oreg[2]
         and p['rect'].y1 >= oreg[1] and p['rect'].y0 <= oreg[3]]
    if len(plan_walls) < 10 or len(O) < 10: return est
    e = cv2.GaussianBlur(raster(plan_walls, region, 1.0).astype(np.float32), (0, 0), 2)
    o = cv2.GaussianBlur(raster(O, oreg, 1.0).astype(np.float32), (0, 0), 2)
    if o.shape[0] < e.shape[0] or o.shape[1] < e.shape[1]: return est
    r = cv2.matchTemplate(o, e, cv2.TM_CCOEFF_NORMED); _, score, _, loc = cv2.minMaxLoc(r)
    if score < 0.2: return est
    return region[0] - (oreg[0] + loc[0]), region[1] - (oreg[1] + loc[1]), est[2]

def transfer(words, plan_rooms, room_names, offset):
    """Bring the other sheet's ceiling heights across. Each height goes with the room name just above it on
    that sheet, and then under the same room's name on this plan; a height with no room name (a toilet room)
    lands where it was. Returns [(text, x, y, plan_room_or_None)] in this plan's page points."""
    dx, dy = offset[0], offset[1]
    names = [(_room_key(HEIGHT.sub('', w['n']).strip(' /'), room_names), w) for w in words]
    names = [(k, w) for k, w in names if k]
    out = []
    for w in words:
        m = HEIGHT.search(w['n'])
        if not m: continue
        rest = HEIGHT.sub('', w['n']).strip(' /')
        # 'KITCHEN 9'-0 CLG.' on one line: just the height; 'BOX UP TO 8'-9 1/8 CLG.': all of it
        text = (w['n'][m.start():] if rest and _room_key(rest, room_names) else w['n']).strip()
        text = re.sub(r"(\d+' ?-? ?\d*( \d/\d+)?)\"? ?C[L1I][GC6]\.?", r'\1" CLG.', text)   # the inch mark the reading drops
        x, y = w['cx'] + dx, w['cy'] + dy
        own = [(k, v) for k, v in names if v is w or (abs(v['cx'] - w['cx']) < 40 and -8 <= w['cy'] - v['cy'] < 30)]
        room = None
        if own:
            k, v = min(own, key=lambda kv: abs(kv[1]['cy'] - w['cy']))
            same = [r for r in plan_rooms if re.sub(r'^OPT\.? +', '', r[0]) == k]
            if same:
                r = min(same, key=lambda r: math.hypot(r[1] - x, r[2] - y))
                if math.hypot(r[1] - x, r[2] - y) < 90: room = r
        out.append((text, x, y, room))
    return out


# ---- Finding the floor plan sheet by its drawing ------------------------------------------------------
# Room names alone can't line up a small option area (one room, or none). The walls can: the floor plan
# and the electrical plan are drawn from the same CAD, so the area's lines sit over the floor plan's own.

def _strokes(paths):
    return [p for p in paths if max(p['rect'].width, p['rect'].height) > 12]

def _blurred(paths, region, scale):
    import cv2, numpy as np
    from .vec import raster
    return cv2.GaussianBlur(raster(paths, region, scale).astype(np.float32), (0, 0), 1.5)

def _match(o, e):
    """Best place for e in o, skipping flat spots (blank paper matches anything)."""
    import cv2, numpy as np
    if o.shape[0] < e.shape[0] or o.shape[1] < e.shape[1] or e.std() < 1: return 0.0, (0, 0)
    r = cv2.matchTemplate(o, e, cv2.TM_CCOEFF_NORMED)
    h, w = e.shape
    box = lambda a: cv2.boxFilter(a, -1, (w, h), normalize=True, anchor=(0, 0), borderType=cv2.BORDER_CONSTANT)
    m1, m2 = box(o), box(o * o)
    sd = np.sqrt(np.maximum(m2 - m1 * m1, 0))[:r.shape[0], :r.shape[1]]
    r[(sd < 0.5 * e.std()) | ~np.isfinite(r)] = 0
    _, s, _, loc = cv2.minMaxLoc(r)
    return float(s), loc

def find_heights(area_paths, region, sheets, progress=lambda m: None, min_score=0.45, inset=24.0):
    """Look through the other sheets for the one whose drawing matches this area and that has ceiling heights
    there. sheets: [(key, page)]. Returns (key, words, (dx, dy), score) or None. dx, dy move that sheet onto
    this one."""
    from .vec import page_text
    mine = _strokes(area_paths)
    if len(mine) < 5: return None
    e = _blurred(mine, region, 0.5)
    matches = []
    for n, (key, page) in enumerate(sheets):
        progress(f'Looking for the floor plan ({n + 1} of {len(sheets)} sheets)')
        typed = ocr.typed_words(page_text(page), page.rotation)
        if len(typed) >= 20 and not any(is_height(w['n'].upper()) for w in typed): continue   # typed, and no heights on it
        r = page.rect if page.rotation % 180 == 0 else page.mediabox
        full = (r.x0, r.y0, r.x1, r.y1)
        paths = page.get_drawings()
        s, loc = _match(_blurred(_strokes(paths), full, 0.5), e)
        if s >= min_score:
            matches.append((s, key, page, paths, typed, (region[0] - (full[0] + loc[0] / 0.5), region[1] - (full[1] + loc[1] / 0.5))))
    matches.sort(key=lambda m: -m[0])
    best = None
    for s, key, page, paths, words, (dx, dy) in matches[:5]:
        if best is not None and s < best[3] - 0.01: break
        if len(words) < 20:            # letters drawn as lines: read just the matching part of that sheet
            progress('Reading the ceiling heights')
            oreg = (region[0] - dx, region[1] - dy, region[2] - dx, region[3] - dy)
            letters = [p for p in paths if not is_filled(p) and max(p['rect'].width, p['rect'].height) < 30
                       and p['rect'].x0 >= oreg[0] and p['rect'].x1 <= oreg[2] and p['rect'].y0 >= oreg[1] and p['rect'].y1 <= oreg[3]]
            got = snap_heights([dict(w, n=fix_reading(w['n'])) for w in ocr.read_words(letters, oreg, page.rotation)])
            # a second read at another size: small drawn letters the first one missed or misread often come through
            more = snap_heights([dict(w, n=fix_reading(w['n'])) for w in ocr.read_words(letters, oreg, page.rotation, scale=3)])
            hs = [w for w in got if is_height(w['n'].upper())]
            got += [w for w in more if is_height(w['n'].upper()) and not any(abs(w['cx'] - h['cx']) < 12 and abs(w['cy'] - h['cy']) < 12 for h in hs)]
            words = words + got
        inside = [w for w in words if is_height(w['n'].upper()) and region[0] + inset <= w['cx'] + dx <= region[2] - inset
                  and region[1] + inset <= w['cy'] + dy <= region[3] - inset]
        if not inside: continue
        if best is None or len(inside) > best[4]: best = (key, words, (dx, dy), s, len(inside), paths)
    if best is None: return None
    key, words, (dx, dy), s, _, paths = best
    # then to the point: the same match at full size, just around that spot
    reach = 6
    oreg = (region[0] - dx - reach, region[1] - dy - reach, region[2] - dx + reach, region[3] - dy + reach)
    near = _strokes([p for p in paths if p['rect'].x1 >= oreg[0] and p['rect'].x0 <= oreg[2] and p['rect'].y1 >= oreg[1] and p['rect'].y0 <= oreg[3]])
    s2, loc = _match(_blurred(near, oreg, 1.0), _blurred(mine, region, 1.0))
    if s2 > 0.3: dx, dy = region[0] - (oreg[0] + loc[0]), region[1] - (oreg[1] + loc[1])
    return key, words, (dx, dy), s
