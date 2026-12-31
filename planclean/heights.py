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
    n = re.sub(r"(\d' ?- ?)[QqgO](?= ?(\d|[I1l|]/\d))", r'\g<1>9', n)       # 8'-Q I/2" CLG. -> 8'-9 I/2" CLG. (C426 Bath 4)
    n = re.sub(r"(?<=\d )[I|l](?=/\d)", '1', n)                          # 8'-9 I/2" -> 8'-9 1/2"
    return re.sub(r'\bYARIES\b', 'VARIES', n)

# Heights builders use again and again: a half-misread one snaps to the closest of these (or of the ones read
# cleanly on the same sheet), so a 9 read as Q or a dropped mark doesn't lose it.
COMMON = ["8'-0\" CLG.", "9'-0\" CLG.", "10'-0\" CLG.", "8'-1 1/8\" CLG.", "9'-1 1/8\" CLG.", "10'-1 1/8\" CLG.",
          "CLG. HGT. VARIES", "VAULTED CLG.", "TRAY CLG."]
LOOSE_CLG = re.compile(r"C[L1I|][GC6]")

def _squash(n):
    return re.sub(r'[^A-Z0-9/]', '', n.upper().replace('Q', '9'))

def _ones(n):
    """_squash, with an I, L, T or | among the figures (before the CLG.) read as the 1 it usually is."""
    n = _squash(n); k = n.find('C')
    return re.sub(r'[ILT|]', '1', n[:k] if k >= 0 else n) + (n[k:] if k >= 0 else '')

def snap_heights(words):
    """OCR words that look like a ceiling height but don't read as one: snap them to the closest known height."""
    clean = [w['n'] for w in words if is_height(w['n'].upper())]
    stds = list(dict.fromkeys(clean + COMMON))
    out = []
    for w in words:
        n = w['n'].upper()
        if not is_height(n) and LOOSE_CLG.search(n) and (re.search(r"\d|Q", n) or 'VAR' in n or 'YAR' in n):
            # (two as close: the one that matches when a 1 read as I, L or T is a 1, C407's 9'-T I/8" and 9'-L I/8")
            best = max(stds, key=lambda t: (difflib.SequenceMatcher(None, _squash(n), _squash(t)).ratio(),
                                            difflib.SequenceMatcher(None, _ones(n), _ones(t)).ratio()))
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
        text = re.sub(r'[\s()\[\]|]+$', '', text)          # a stray bracket read on the end ('CLG.)')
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

_SHEETS = {}

def _bezier(it, T):
    import numpy as np
    a, b, c, d = (np.array(v) for v in it[1:5])
    return (1 - T) ** 3 * a + 3 * (1 - T) ** 2 * T * b + 3 * (1 - T) * T ** 2 * c + T ** 3 * d

def _draw_sheet(page):
    """A sheet's longer lines drawn half a pixel a point (before the blur), and the boxes of its small drawn writing."""
    import cv2, numpy as np
    r = page.rect if page.rotation % 180 == 0 else page.mediabox
    img = np.zeros((int(r.height * 0.5) + 1, int(r.width * 0.5) + 1), np.uint8)
    T = np.linspace(0, 1, 10)[:, None]
    small = []
    # every piece's points go in one list, turned into pixels all at once (the same sums as piece by piece)
    pts, pieces, filled = [], [], []
    for p in page.get_cdrawings():
        x0, y0, x1, y1 = p['rect']
        fill = p['type'] in ('f', 'fs')
        if not fill and max(x1 - x0, y1 - y0) < 30: small.append((x0, y0, x1, y1))     # drawn letters (_letter_count)
        if max(x1 - x0, y1 - y0) <= 12: continue
        pcs = []
        for it in p['items']:
            c = it[0]
            if c == 'l': pcs.append((it[1], it[2]))
            elif c == 'c': pcs.append([tuple(v) for v in _bezier(it, T).tolist()])
            elif c == 're':
                a, b, cc, d = it[1]; pcs.append(((a, b), (cc, b), (cc, d), (a, d), (a, b)))
            elif c == 'qu':
                q = it[1]; pcs.append((q[0], q[1], q[3], q[2], q[0]))
        if fill and len(pcs) > 3:     # a solid drawn as triangles: their shared edges aren't lines (vec.polylines)
            keys = [tuple(sorted([(round(float(pc[0][0]), 2), round(float(pc[0][1]), 2)), (round(float(pc[-1][0]), 2), round(float(pc[-1][1]), 2))]))
                    if len(pc) == 2 else None for pc in pcs]
            seen = {}
            for kk in keys:
                if kk is not None: seen[kk] = seen.get(kk, 0) + 1
            pcs = [pc for pc, kk in zip(pcs, keys) if kk is None or seen[kk] == 1] or pcs
        for pc in pcs:
            pieces.append((len(pts), len(pts) + len(pc))); filled.append(fill and len(pc) > 2)
            pts.extend(pc)
    P = ((np.array(pts, np.float64).reshape(-1, 2) - [r.x0, r.y0]) * 8).round().astype(np.int32)     # half a pixel a point, in 16ths
    lines = [P[a:b] for a, b in pieces]
    for q, f in zip(lines, filled):
        if f: cv2.fillPoly(img, [q], 255, cv2.LINE_AA, shift=4)     # one by one: together, overlaps cancel out
    if lines: cv2.polylines(img, lines, False, 255, 1, cv2.LINE_AA, shift=4)
    return img, np.array(small, float).reshape(-1, 4), ocr.typed_words(page_text(page), page.rotation)

def _keep(k, drawn):
    import cv2, numpy as np
    img, small, typed = drawn
    _SHEETS[k] = (cv2.GaussianBlur(img.astype(np.float32), (0, 0), 1.5), typed)
    _SMALL[k] = small

def sheet_look(page):
    """A sheet's longer lines as a small blurred picture (half a pixel a point, in the sheet's own points: the same
    picture _blurred(_strokes(...)) makes) and its typed words. Drawn straight from the PDF's own list of lines,
    a few times quicker than reading each one in, and the same sheets are searched again for every box, so each
    is kept once made."""
    k = (page.parent.name, page.number, page.rotation)
    if k not in _SHEETS: _keep(k, _draw_sheet(page))
    return _SHEETS[k]

def _draw_pages(path, count, pages):
    """In a helper process: the sheets [(number, rotation)] of one file, drawn as _draw_sheet does."""
    import pymupdf
    doc = pymupdf.open(path); out = []
    if len(doc) != count: return out      # the file changed on disk since it was opened: drawn from the open copy
    for n, rot in pages:
        pg = doc[n]
        if pg.rotation != rot: pg.set_rotation(rot)
        out.append((n, rot, _draw_sheet(pg)))
    return out

def read_sheets(pages, progress=lambda m: None, workers=None):
    """Draw the sheets not kept yet, several at once in helper processes (each sheet takes a good part of a
    second, and a plan with three elevations' files has a hundred of them). The pictures are the very same
    sheet_look makes; a sheet whose file can't be opened again from disk is drawn here."""
    import os
    todo, by_file, counts = [], {}, {}
    for pg in pages:
        k = (pg.parent.name, pg.number, pg.rotation)
        if k in _SHEETS or k in todo: continue
        todo.append(k)
        if pg.parent.name and os.path.isfile(pg.parent.name):
            by_file.setdefault(pg.parent.name, []).append(k); counts[pg.parent.name] = pg.parent.page_count
    workers = workers or min(8, max((os.cpu_count() or 2) - 1, 1))
    if sum(len(v) for v in by_file.values()) < 6 or workers < 2: return
    chunks = []         # each file in a few runs of pages: a helper opens its file once for the lot
    per = max(2, -(-sum(len(v) for v in by_file.values()) // (2 * workers)))
    for path, ks in by_file.items():
        for i in range(0, len(ks), per): chunks.append((path, [(n, rot) for _, n, rot in ks[i:i + per]]))
    try:
        import multiprocessing as mp
        from concurrent.futures import ProcessPoolExecutor, as_completed
        done, total = 0, sum(len(c[1]) for c in chunks)
        with ProcessPoolExecutor(min(workers, len(chunks)), mp_context=mp.get_context('spawn')) as ex:
            futs = {ex.submit(_draw_pages, path, counts[path], pgs): path for path, pgs in chunks}
            for f in as_completed(futs):
                for n, rot, drawn in f.result():
                    _keep((futs[f], n, rot), drawn); done += 1
                progress(f'Reading the sheets ({done} of {total})')
    except Exception:
        pass            # no helper processes here: what's left is drawn one by one as it's looked at

_SMALL = {}

def _letter_count(page, reg):
    """How much small drawn writing (letters drawn as lines) the sheet has in reg. From the list sheet_look kept:
    the sheet's lines aren't read again for each place it's asked about."""
    sheet_look(page)
    a = _SMALL[(page.parent.name, page.number, page.rotation)]
    return int(((a[:, 0] >= reg[0]) & (a[:, 2] <= reg[2]) & (a[:, 1] >= reg[1]) & (a[:, 3] <= reg[3])).sum())

def _letters(paths, reg):
    return [p for p in paths if not is_filled(p) and max(p['rect'].width, p['rect'].height) < 30
            and p['rect'].x0 >= reg[0] and p['rect'].x1 <= reg[2] and p['rect'].y0 >= reg[1] and p['rect'].y1 <= reg[3]]

def _read_heights(letters, oreg, rotation, turns):
    return snap_heights([dict(w, n=fix_reading(w['n'])) for w in ocr.read_words(letters, oreg, rotation, scale=3, turns=turns)])

_PLANS = {}

def _in_plan(page, plan, region, e, min_score=0.6):
    """Where this option sits in the plan beside it on its own sheet (the same CAD, the same symbols): (ox, oy)
    moving the option onto that spot, and the score; or None. The spot may stick out of the plan's box (a deck
    off the back) but sits mostly in it."""
    o, _ = sheet_look(page)
    r = page.rect if page.rotation % 180 == 0 else page.mediabox
    w, h = region[2] - region[0], region[3] - region[1]
    px = lambda v, a: max(int((v - a) * 0.5), 0)        # past the far edge is fine: a slice stops there
    x0, y0, x1, y1 = px(plan[0] - w, r.x0), px(plan[1] - h, r.y0), px(plan[2] + w, r.x0) + 1, px(plan[3] + h, r.y0) + 1
    o = o[y0:y1, x0:x1].copy()
    o[max(px(region[1], r.y0) - y0, 0):max(px(region[3], r.y0) + 1 - y0, 0),
      max(px(region[0], r.x0) - x0, 0):max(px(region[2], r.x0) + 1 - x0, 0)] = 0        # not the option itself
    s, loc = _match(o, e)
    if s < min_score: return None
    ox, oy = r.x0 + (x0 + loc[0]) / 0.5 - region[0], r.y0 + (y0 + loc[1]) / 0.5 - region[1]
    iw = min(region[2] + ox, plan[2]) - max(region[0] + ox, plan[0]); ih = min(region[3] + oy, plan[3]) - max(region[1] + oy, plan[1])
    if iw <= 0 or ih <= 0 or iw * ih < 0.5 * w * h: return None        # another option beside the plan, not in it
    return (ox, oy), s

def _plan_match(page, plan, sheets, progress, min_score, inset):
    """The plan's own match to the floor plan (kept: every option beside it asks again)."""
    k = (page.parent.name, page.number, tuple(plan), tuple(id(pg) for _, pg in sheets))
    if k not in _PLANS:
        from .vec import in_region
        _PLANS[k] = _find_direct([p for p in page.get_drawings() if in_region(p, plan)], tuple(plan), sheets, progress, min_score, inset)
    return _PLANS[k]

def _auto_plan(page, region, e):
    """No plan box saved on the option's sheet: where the option sits in the drawing beside it on the same sheet
    (anywhere on it but the option itself), and that drawing's own extent (its lines, closed up across the gaps
    between rooms; the legends and notes around it stand apart)."""
    import cv2, numpy as np
    r = page.rect if page.rotation % 180 == 0 else page.mediabox
    got = _in_plan(page, (r.x0, r.y0, r.x1, r.y1), region, e)
    if not got: return None
    (ox, oy), _ = got
    o, _ = sheet_look(page)
    ink = (o > 20).astype(np.uint8)
    ink = cv2.dilate(ink, cv2.getStructuringElement(cv2.MORPH_RECT, (13, 13)))      # 6 points each way
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    x0, y0 = int((region[0] + ox - r.x0) * 0.5), int((region[1] + oy - r.y0) * 0.5)
    x1, y1 = int((region[2] + ox - r.x0) * 0.5), int((region[3] + oy - r.y0) * 0.5)
    ids, cnt = np.unique(lab[max(y0, 0):y1 + 1, max(x0, 0):x1 + 1], return_counts=True)
    cnt = cnt[ids > 0]; ids = ids[ids > 0]
    if not len(ids): return None
    k = ids[np.argmax(cnt)]; bx, by, bw, bh, _ = st[k]
    box = (float(r.x0 + bx / 0.5), float(r.y0 + by / 0.5), float(r.x0 + (bx + bw) / 0.5), float(r.y0 + (by + bh) / 0.5))
    if (box[2] - box[0]) * (box[3] - box[1]) > 0.6 * r.width * r.height: return None        # the border: it all ran together
    return box

def _option_heights(area_paths, page, plans, region, sheets, progress, min_score, inset):
    """An option is a small piece of a floor: alone it matches many places (often another floor's), and the floor
    plan's own drawing of the option seldom carries a height (that's on the plan). So it's found in the plan drawn
    beside it on its own sheet, that plan is matched to the floor plan as a whole, and the heights are carried
    over to the option. Not found in the plan (a deck the plan doesn't draw): it's looked for on that floor plan
    only. Returns as find_heights, or None when there's no plan to go by."""
    plans = [tuple(p) for p in plans if not (p[0] <= region[0] and p[1] <= region[1] and p[2] >= region[2] and p[3] >= region[3])]
    mine = _strokes(area_paths)
    if len(mine) < 5: return None
    e = _blurred(mine, region, 0.5)
    if not plans:       # the plan beside it isn't cleaned up yet: found on the sheet by the option's own drawing
        plans = [p for p in [_auto_plan(page, region, e)] if p]
        if not plans: return None
    spots = sorted(((got, plan) for plan in plans for got in [_in_plan(page, plan, region, e)] if got), key=lambda g: -g[0][1])
    for ((ox, oy), _), plan in spots:
        m = _plan_match(page, plan, sheets, progress, min_score, inset)
        if m is None: continue
        key, words, (dx, dy), s = m
        dx, dy = dx - ox, dy - oy           # the floor plan onto the option
        hs = [w for w in words if is_height(w['n'].upper())]
        if not any(region[0] + inset <= w['cx'] + dx <= region[2] - inset and region[1] + inset <= w['cy'] + dy <= region[3] - inset for w in hs):
            # the option shows only part of its room (a fireplace, a door): the height printed just past its edge is its room's
            g = 60.0
            cx, cy = (region[0] + region[2]) / 2, (region[1] + region[3]) / 2
            near = [w for w in hs if region[0] - g <= w['cx'] + dx <= region[2] + g and region[1] - g <= w['cy'] + dy <= region[3] + g]
            if near:
                w = min(near, key=lambda w: math.hypot(w['cx'] + dx - cx, w['cy'] + dy - cy))
                k = inset + 6
                words = words + [dict(w, cx=min(max(w['cx'] + dx, region[0] + k), region[2] - k) - dx,
                                      cy=min(max(w['cy'] + dy, region[1] + k), region[3] - k) - dy, near=True)]
            else:       # none on the plan there: the floor plan's own drawing of the option may print one (a wet bar)
                got = _find_direct(area_paths, region, [sp for sp in sheets if sp[0] == key], progress, min_score, inset)
                if got is not None: return got
        return key, words, (dx, dy), s
    for plan in plans:          # not in the plan: on that plan's floor plan only, never another floor's
        m = _plan_match(page, plan, sheets, progress, min_score, inset)
        if m is None: continue
        got = _find_direct(area_paths, region, [sp for sp in sheets if sp[0] == m[0]], progress, min_score, inset)
        return got or (m[0], [], (0.0, 0.0), 0.0)
    return None

def find_heights(area_paths, region, sheets, progress=lambda m: None, min_score=0.45, inset=24.0, page=None, plans=None):
    """Look through the other sheets for the one whose drawing matches this area and that has ceiling heights
    there. sheets: [(key, page)]. Returns (key, words, (dx, dy), score) or None. dx, dy move that sheet onto
    this one. An option: page is its own sheet and plans the boxes of the plans on it, [] when none are saved yet
    (see _option_heights)."""
    if page is not None and plans is not None:
        got = _option_heights(area_paths, page, plans, region, sheets, progress, min_score, inset)
        if got is not None: return got
    return _find_direct(area_paths, region, sheets, progress, min_score, inset)

def _find_direct(area_paths, region, sheets, progress=lambda m: None, min_score=0.45, inset=24.0):
    mine = _strokes(area_paths)
    if len(mine) < 5: return None
    e = _blurred(mine, region, 0.5)
    matches = []
    seen = set()        # the same page added twice (the same file in the plan again): searched and read once
    sheets = [sp for sp in sheets if (sp[1].parent.name, sp[1].number) not in seen and not seen.add((sp[1].parent.name, sp[1].number))]
    read_sheets([pg for _, pg in sheets], progress)
    for n, (key, pg) in enumerate(sheets):
        progress(f'Looking for the floor plan ({n + 1} of {len(sheets)} sheets)')
        o, typed = sheet_look(pg)
        if len(typed) >= 20 and not any(is_height(w['n'].upper()) for w in typed): continue   # typed, and no heights on it
        s, loc = _match(o, e)
        if s >= min_score:
            r = pg.rect if pg.rotation % 180 == 0 else pg.mediabox
            matches.append([s, key, pg, typed, (region[0] - (r.x0 + loc[0] / 0.5), region[1] - (r.y0 + loc[1] / 0.5))])
    matches.sort(key=lambda m: -m[0])
    if not matches: return None
    # Only those near the best. But not the best if it's this very sheet again (the same electrical plan in the B and
    # C files: the same drawing, the same writing, a score near 1): that would push the floor plan (0.6 or so, under
    # its dimensions and notes) out, as it isn't with the A file alone.
    mine_letters = len(_letters(area_paths, region))
    def copy(m):
        s, key, pg, typed, (dx, dy) = m
        return s >= 0.9 and len(typed) < 20 and abs(_letter_count(pg, (region[0] - dx, region[1] - dy, region[2] - dx, region[3] - dy)) - mine_letters) <= 0.05 * mine_letters
    top = next((m[0] for m in matches if not copy(m)), matches[0][0])
    near_top = [m for m in matches if m[0] >= top - 0.3][:24]
    # a twin of this sheet that isn't a copy (the A file's basement electrical with less writing, C426-C) can set
    # the top: when nothing near it is written like a floor plan, the floor plans further down still count
    written = lambda m: _letter_count(m[2], (region[0] - m[4][0], region[1] - m[4][1], region[2] - m[4][0], region[3] - m[4][1])) >= 1.3 * mine_letters
    if not any(len(m[3]) >= 20 or written(m) for m in near_top):
        near_top = (near_top + [m for m in matches if m[0] < top - 0.3 and len(m[3]) < 20 and written(m)])[:24]
    matches = near_top
    # Heights are words: a sheet of typed words says at once whether it has some there. Drawn letters have to be
    # read (seconds each), so the likeliest sheet goes first: the floor plan carries far more writing in the area
    # (dimensions, notes, the heights) than this sheet or its twins (the other electrical and plumbing sheets).
    # Those twins match the walls best (the same drawing, the same symbols): with the other elevations' files in
    # the plan there are many, so they aren't allowed to crowd the floor plan out, and the most written go first.
    def inside(words, dx, dy):
        return [w for w in words if is_height(w['n'].upper()) and region[0] + inset <= w['cx'] + dx <= region[2] - inset
                and region[1] + inset <= w['cy'] + dy <= region[3] - inset]
    typed_hit, drawn = [], []
    for m in matches:
        s, key, pg, typed, (dx, dy) = m
        if len(typed) >= 20:
            if inside(typed, dx, dy): typed_hit.append(m)
            continue
        oreg = (region[0] - dx, region[1] - dy, region[2] - dx, region[3] - dy)
        n = _letter_count(pg, oreg)
        drawn.append((n >= 1.3 * mine_letters, n, s, m))
    best = None
    if typed_hit:
        s, key, pg, typed, (dx, dy) = typed_hit[0]
        best = (key, typed, (dx, dy), s, pg.get_drawings())
    else:
        top = max((d[1] for d in drawn), default=0)       # the floor plans: dimensions everywhere, ten times the twins' writing
        drawn.sort(key=lambda d: (not d[0], d[1] < 0.5 * top, -d[2]))
        for more, _, s, (_, key, pg, typed, (dx, dy)) in drawn[:4]:
            progress('Reading the ceiling heights')
            oreg = (region[0] - dx, region[1] - dy, region[2] - dx, region[3] - dy)
            paths = pg.get_drawings(); lt = _letters(paths, oreg)
            got = _read_heights(lt, oreg, pg.rotation, (0,))      # the level text first: it says if this is the sheet
            if not inside(got, dx, dy): continue
            got += _read_heights(lt, oreg, pg.rotation, (1,))     # then what's written up the page (a narrow room)
            best = (key, typed + got, (dx, dy), s, paths)
            break
    if best is None: return None
    key, words, (dx, dy), s, paths = best
    # then to the point: the same match at full size, just around that spot
    reach = 6
    oreg = (region[0] - dx - reach, region[1] - dy - reach, region[2] - dx + reach, region[3] - dy + reach)
    near = _strokes([p for p in paths if p['rect'].x1 >= oreg[0] and p['rect'].x0 <= oreg[2] and p['rect'].y1 >= oreg[1] and p['rect'].y0 <= oreg[3]])
    s2, loc = _match(_blurred(near, oreg, 1.0), _blurred(mine, region, 1.0))
    if s2 > 0.3: dx, dy = region[0] - (oreg[0] + loc[0]), region[1] - (oreg[1] + loc[1])
    return key, words, (dx, dy), s
