"""Find the drawings on a sheet by themselves: a box round each floor plan, electrical plan, elevation and section,
with what it is read off its title. Cover sheets, details, notes, key plans, 3D views and the title block are found
too but marked to skip.

How it reads a sheet:
  1. The sheet is drawn upright as a picture (a sheet drawn sideways on its page is turned the way its words read).
  2. Its words are read (most builders' words are drawn as lines, so they're read from the picture).
  3. A drawing's title is the line (or two or three) of words sitting just above its scale (1/4" = 1'-0", SCALE: ...).
  4. The sheet's dividing lines (its border, the title block's edge, the lines between panels) split it into panels.
  5. In each panel the ink is split between the titles in it: by the widest clear gap between them, and where no
     clear gap splits them, each piece of ink goes to the title it sits over.
  6. A title's drawing is the ink over it, joined to it by gaps no wider than a dimension string's.

Coordinates returned are the page's own points (as a box drawn by hand in the app), so a found box can be cleaned
the same way as a drawn one.
"""
from __future__ import annotations
import re
import numpy as np, cv2

LONG_SIDE = 4000            # px: the sheet's picture for reading its words
GEOM_LONG = 2000            # px: the picture its drawings are found on

# ---------------------------------------------------------------- the sheet as a picture

def _render(page, long_side):
    import pymupdf
    z = long_side / max(page.rect.width, page.rect.height)
    pm = page.get_pixmap(matrix=pymupdf.Matrix(z, z), colorspace=pymupdf.csGRAY, alpha=False)
    return np.frombuffer(pm.samples, np.uint8).reshape(pm.h, pm.w).copy(), z

_TURN = {0: None, 90: cv2.ROTATE_90_CLOCKWISE, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}

def _turn(img, t):
    return img if _TURN[t] is None else cv2.rotate(img, _TURN[t])

def _unturn_pt(x, y, t, shape_before):
    """A point on the picture turned by t, back on the picture before turning (shape_before: (H, W))."""
    H, W = shape_before
    if t == 90: return y, H - 1 - x
    if t == 270: return W - 1 - y, x
    return x, y

# ---------------------------------------------------------------- words

def _ocr():
    from planclean import ocr
    return ocr.engine()

def _read(img, eng, tile=1600, step=1400):
    """Words on the picture: [(x0, y0, x1, y1, text, conf)] in its pixels, read in overlapping tiles."""
    out = []
    H, W = img.shape
    for y in range(0, max(1, H - 200), step):
        for x in range(0, max(1, W - 200), step):
            r, _ = eng(np.ascontiguousarray(img[y:y + tile, x:x + tile]))
            for b, t, c in (r or []):
                c = float(c)
                if c < 0.55: continue
                b = np.asarray(b, float)
                box = (x + b[:, 0].min(), y + b[:, 1].min(), x + b[:, 0].max(), y + b[:, 1].max())
                # the same words read again in the next tile's overlap
                if any(abs(box[0] - o[0]) < 8 and abs(box[1] - o[1]) < 8 and abs(box[2] - o[2]) < 30 for o in out): continue
                out.append((*box, t.strip(), c))
    return out

def _text_turn(page):
    """When the PDF has real text in it: which way most of its letters run, as the sheet is shown, and so the turn
    that makes them read left to right (None when there's too little text, or no clear way)."""
    import pymupdf
    try: d = page.get_text('dict')
    except Exception: return None
    m = page.rotation_matrix; m = pymupdf.Matrix(m.a, m.b, m.c, m.d, 0, 0)
    n = {0: 0, 90: 0, 270: 0, 180: 0}
    for b in d.get('blocks', []):
        for L in b.get('lines', []):
            c = sum(len(sp.get('text', '').strip()) for sp in L.get('spans', []))
            if not c: continue
            v = pymupdf.Point(L['dir']) * m
            if abs(v.x) > 0.9: n[0 if v.x > 0 else 180] += c
            elif abs(v.y) > 0.9: n[90 if v.y < 0 else 270] += c
    tot = sum(n.values()); t = max(n, key=n.get)
    if tot < 150 or n[t] < 0.7 * tot or t == 180: return None
    return t

def _pdf_words(page, z, t, shape):
    """The PDF's own text, as words on the picture turned by t (the same shape _read gives), or None when the
    sheet has too little real text to go by (its words are drawn as lines, or it's a scan)."""
    import pymupdf
    try: d = page.get_text('dict')
    except Exception: return None
    m = page.rotation_matrix; mv = pymupdf.Matrix(m.a, m.b, m.c, m.d, 0, 0)
    H, W = shape
    want = {0: (1, 0), 90: (0, -1), 270: (0, 1)}[t]
    out = []; n = 0
    for b in d.get('blocks', []):
        for L in b.get('lines', []):
            txt = ' '.join(sp.get('text', '') for sp in L.get('spans', [])).strip()
            txt = re.sub(r'\s+', ' ', txt)
            if not txt: continue
            n += len(txt)
            v = pymupdf.Point(L['dir']) * mv
            if abs(v.x - want[0]) > 0.1 or abs(v.y - want[1]) > 0.1: continue
            r = pymupdf.Rect(L['bbox']) * m
            x0, y0, x1, y1 = r.x0 * z, r.y0 * z, r.x1 * z, r.y1 * z
            if t == 90: x0, y0, x1, y1 = H - 1 - y1, x0, H - 1 - y0, x1
            elif t == 270: x0, y0, x1, y1 = y0, W - 1 - x1, y1, W - 1 - x0
            # a line's box is its letters' height plus some leading: trimmed to about the capitals' height
            sz = max(sp.get('size', 0) for sp in L.get('spans', [])) * z
            if sz and (y1 - y0) > 0.8 * sz:
                c = (y0 + y1) / 2 + 0.08 * sz; y0, y1 = c - 0.36 * sz, c + 0.36 * sz
            out.append((x0, y0, x1, y1, txt, 1.0))
    return out if n >= 400 and len(out) >= 20 else None

def _which_way_up(img, eng, hint=None, only=None):
    """0, 90 or 270: how much to turn the picture so its words read left to right (a sheet drawn sideways).
    Returns (turn, sure). Words read sideways or upside down come out as fewer confident letters. When two ways
    read about as well, hint (the way the set's other sheets read) decides."""
    H, W = img.shape
    s = 1200
    spots = [(0.5, 0.5), (0.25, 0.75), (0.75, 0.25), (0.25, 0.25), (0.75, 0.75)]
    crops = [img[max(0, int(H * fy) - s // 2):int(H * fy) + s // 2, max(0, int(W * fx) - s // 2):int(W * fx) + s // 2] for fx, fy in spots]
    score = {}; text = {}
    for t in ((only,) if only is not None else (0, 90, 270)):
        n = 0; ws = []
        for c in crops:
            r, _ = eng(np.ascontiguousarray(_turn(c, t)))
            n += sum(len(x[1]) for x in (r or []) if float(x[2]) > 0.85)
            ws += [x[1] for x in (r or []) if float(x[2]) > 0.55]
        score[t] = n; text[t] = ws
    if only is not None: return only, True, text[only]
    order = sorted(score, key=score.get, reverse=True)
    sure = score[order[0]] >= 1.3 * max(1, score[order[1]])
    if not sure and hint is not None and score.get(hint, 0) >= 0.75 * score[order[0]]: return hint, False, text[hint]
    return order[0], sure, text[order[0]]


COVER_WORDS = re.compile(r'COVER\s*SHEET|TITLE\s*SHEET|SHEET\s*INDEX|DRAWING\s*INDEX|INDEX\s*OF\s*DRAWINGS|TABLE\s*OF\s*CONTENTS|'
                         r'GENERAL\s*NOTES|ABBREVIATIONS|CODE\s*(ANALYSIS|INFORMATION|SUMMARY)|PROJECT\s*(DATA|INFORMATION|TEAM|DIRECTORY)|'
                         r'VICINITY|SHEET\s*LIST|SCOPE\s*OF\s*WORK|DEFERRED\s*SUBMITTAL|\bCOVER\b')

def is_cover(texts):
    """A cover sheet (a table of contents, general notes, the project's details) rather than drawings: several of
    its headings, or a sheet index, and next to no drawing scales."""
    t = ' '.join(texts).upper()
    hits = {re.sub(r'\s+', ' ', m.group(0)) for m in COVER_WORDS.finditer(t)}
    scales = sum(1 for x in texts if _is_scale(x.upper()))
    index = any(re.search(r'INDEX|CONTENTS|SHEET LIST', h) for h in hits)
    return (len(hits) >= 3 and scales <= 3) or (index and scales <= 1)

def _lines(words):
    """Words joined into lines: [{'x0','y0','x1','y1','t','h'}], top to bottom."""
    # (words running up the sheet, read as a tall narrow box, aren't a title's)
    ws = sorted((w for w in words if (w[2] - w[0]) > 0.8 * (w[3] - w[1])), key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    lines = []
    for w in ws:
        h = w[3] - w[1]; c = (w[1] + w[3]) / 2
        for L in lines:
            if abs(c - L['c']) < 0.45 * max(h, L['h']) and max(w[0] - L['x1'], L['x0'] - w[2]) < 1.5 * max(h, L['h']) \
                    and 0.5 < h / max(1, L['h']) < 2:
                L['ws'].append(w); L['x0'] = min(L['x0'], w[0]); L['x1'] = max(L['x1'], w[2])
                L['y0'] = min(L['y0'], w[1]); L['y1'] = max(L['y1'], w[3]); L['h'] = max(L['h'], h)
                break
        else:
            lines.append({'x0': w[0], 'y0': w[1], 'x1': w[2], 'y1': w[3], 'c': c, 'h': h, 'ws': [w]})
    for L in lines:
        # readings that overlap (a tile's edge cut the words, the next tile read them whole) are joined into one
        parts = []
        for w in sorted(L['ws'], key=lambda w: w[0]):
            if parts and w[0] < parts[-1][1] - 0.3 * (w[2] - w[0]) and w[0] < parts[-1][1]:
                parts[-1] = (parts[-1][0], max(parts[-1][1], w[2]), _join(parts[-1][2], w[4].upper()))
            else: parts.append((w[0], w[2], w[4].upper()))
        L['t'] = ' '.join(p[2] for p in parts)
    return sorted(lines, key=lambda L: L['y0'])

def _join(a, b):
    """Two readings of overlapping words: 'UNIT A - LEVEL 1 - OP' and 'EVEL 1 - OPTIONAL BATH' make one."""
    if b in a: return a
    if a in b: return b
    for k in range(min(len(a), len(b)), 2, -1):
        if a.endswith(b[:k]): return a + b[k:]
    for k in range(min(len(a), len(b)) - 1, 3, -1):     # the cut-off end of a, misread: join on b's longest piece found in a
        i = a.rfind(b[:k])
        if i > 0: return a[:i] + b
    return a + ' ' + b

_SCALE = re.compile(r"""(SCALE\b.*\d|\b\d{1,2}\s*/\s*\d{1,2}\s*["'”″]*\s*=\s*\d|=\s*1\s*['’]\s*-?\s*0|NOT\s+TO\s+SCALE|\bN\.?T\.?S\b|AS\s+INDICATED)""")

def _is_scale(t):
    return bool(_SCALE.search(t)) and len(t) < 40 and not re.search(r'INDICATED|NOTED', t)

def _titles(lines):
    """A drawing's title: the line(s) of words just above a scale, starting about where the scale starts."""
    out = []
    used = set(); done = set()
    # first the usual titles (over their scale, starting where it starts), then big titles with their scale small at
    # their right end, from what's left (so one can't take a scale that's another title's)
    for wide, S in [(w_, S) for w_ in (False, True) for S in lines]:
        if not _is_scale(S['t']) or id(S) in done: continue
        if 'SCALE' in S['t'] and re.search(r'GRAPHIC|BAR', S['t']): continue
        # the scale may also be written on the title's own line ('FRONT ELEVATION  SCALE: 1/4"')
        cands = [L for L in lines if L is not S and id(L) not in used
                 and not _is_scale(L['t']) and len(re.sub(r'[^A-Z]', '', L['t'])) >= 3
                 and ((S['y0'] - 3.2 * max(S['h'], L['h']) < L['y1'] <= S['y0'] + 0.3 * S['h']
                       and L['x0'] < S['x1'] + 6 * S['h'] and L['x1'] > S['x0'] - 3 * S['h']
                       and abs(L['x0'] - S['x0']) < max(6 * S['h'], 0.5 * (L['x1'] - L['x0'])))
                      # or a big title with its scale small at its right end, just under its baseline
                      or (wide and L['h'] > 1.6 * S['h'] and L['y0'] < S['y0']
                          and (abs(L['x1'] - S['x1']) < 4.5 * L['h'] or L['x0'] < S['x0'] < L['x1'] + 7 * L['h'])
                          and S['y0'] - 1.5 * L['h'] < L['y1'] <= S['y1'] + 0.6 * S['h']))]
        if not cands: continue
        # the title's lines: the nearest above the scale, and up to two more over it, each close to the one below
        cands.sort(key=lambda L: -L['y1'])
        group = [cands[0]]
        L0 = cands[0]
        beside = not (S['y0'] - 3.2 * max(S['h'], L0['h']) < L0['y1'] <= S['y0'] + 0.3 * S['h'] and abs(L0['x0'] - S['x0']) < max(6 * S['h'], 0.5 * (L0['x1'] - L0['x0'])))
        # (a big title with its scale small at its right end: the lines over it needn't be near the scale)
        above = cands[1:] if not beside else sorted(
            (L for L in lines if L is not S and id(L) not in used and L is not L0 and not _is_scale(L['t'])
             and len(re.sub(r'[^A-Z]', '', L['t'])) >= 3 and L['y1'] <= L0['y0'] + 0.3 * L0['h']), key=lambda L: -L['y1'])
        for L in above:
            if group[-1]['y0'] - L['y1'] < 1.2 * max(L['h'], group[-1]['h']) and len(group) < 3 \
                    and abs(L['x0'] - group[-1]['x0']) < 3 * group[-1]['h'] and L['h'] > 0.6 * group[-1]['h']: group.append(L)
        group.reverse()
        for L in group: used.add(id(L))
        t = ' '.join(L['t'] for L in group)
        box = (min(L['x0'] for L in group + [S]), min(L['y0'] for L in group), max(L['x1'] for L in group + [S]), S['y1'])
        t = re.sub(r'^\d{1,2}\s+(?=\d(ST|ND|RD|TH)\b|[A-Z])', '', re.sub(r'\s+', ' ', t).strip())    # the drawing's number bubble
        done.add(id(S))
        out.append({'title': t, 'box': box, 'h': max(L['h'] for L in group), 'scale': S['t']})
    return out

# ---------------------------------------------------------------- what a title says the drawing is

KEEP = ('floor plan', 'electrical plan', 'elevation', 'interior elevation', 'section')

def kind_of(title):
    t = title.upper()
    if re.search(r'D[\'’]?TL\b|DETAIL|FLASHING|PARAPET|COPING|CANOPY|SILL|JAMB|HEADER|TRANSITION|TERMINATION|OVERHANG|CONN|LEDGER|SOFFIT|BLOCKING|BASE\s*OF\s*WALL|CHASE|SHELVING|RADON|'
                 r'\bTRIM\b|BRACKET|AWNING|KNEE\s*WALL|ASSEMBL|GUARDRAIL|FRAME-?OUT|THERMAL|ENVELOPE|DIAGRAM|EXTERIOR\s*LIGHT|'
                 r'GARAGE\s*DOOR\b(?!.*PLAN)|HEADER|GABLE\s*END|SHOWER|TUB\b|FURRED', t) \
            or re.search(r'WALL\s*SECT', t): return 'detail'
    if re.search(r'\b3D\b|AXON|PERSPECTIVE|ISOMETRIC|RENDER|\bVIEW\b|BIRD', t): return '3d view'
    if re.search(r'KEY\s*PLAN|SITE\s*PLAN|PLOT\s*PLAN|VICINITY', t): return 'key plan'
    if re.search(r'INTER[I1]OR\s*EL|CABINET|\bINT\.?\s+ELEV|VANITY', t) or \
            (re.search(r'FIREPLACE', t) and not re.search(r'PLAN', t)) or \
            re.search(r'(KITCHEN|BATH|PWDR|POWDER|LAUNDRY|MUD\s*ROOM|PANTRY|CLOSET|\bBAR)\b[\s\d.]*ELEV', t) or \
            (re.search(r'KITCHEN|ISLAND', t) and not re.search(r'PLAN|LEVEL|FLOOR', t)): return 'interior elevation'
    if re.search(r'SECT[I1][O0]N', t): return 'section'
    if re.search(r'EL[EA]?[VY]AT[I1L]?[O0]N|\bELEV\b|ELEVS\b', t): return 'elevation'
    if re.search(r'R[O0][O0][FT]\s*(FRAMING\s*)?PLAN', t): return 'roof plan'
    if re.search(r'PLUMB', t): return 'plumbing plan'
    if re.search(r'ELECTR|LIGHTING|POWER|\bRCP\b|REFLECTED|CEILING', t): return 'electrical plan'
    if re.search(r'FRAMING|FOUNDATION\s+PLAN|STRUCT', t): return 'framing plan'
    if re.search(r'PLAN\b|LEVEL\s*\d|\bLEVEL\b|FLOOR|BASEMENT|CRAWL|GARAGE|STORY|ROOFTOP', t): return 'floor plan'
    return 'unknown'

# ---------------------------------------------------------------- the sheet's dividing lines

def _dividers(ink):
    """The sheet's border, the title block's edge and the lines between panels: long straight lines that run from
    the border (or from another of these lines) to the border (or another). A plan's long walls stop at other walls."""
    H, W = ink.shape
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, W // 8), 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, H // 8)))
    hor = cv2.morphologyEx(ink, cv2.MORPH_OPEN, hk)
    ver = cv2.morphologyEx(ink, cv2.MORPH_OPEN, vk)
    segs = []
    for m, horiz in ((hor, True), (ver, False)):
        n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
        for k in range(1, n):
            x, y, w, h, a = st[k]
            segs.append({'h': horiz, 'x0': x, 'y0': y, 'x1': x + w - 1, 'y1': y + h - 1, 'len': w if horiz else h})
    if not segs: return np.zeros_like(ink), None
    # a line broken into pieces (a gap where something crosses it, or drawn in pieces) is one line
    gap = max(4, int(0.012 * max(H, W)))
    merged = True
    while merged:
        merged = False
        for a in segs:
            for b in segs:
                if a is b or a['h'] != b['h']: continue
                if a['h']:
                    same = abs((a['y0'] + a['y1']) / 2 - (b['y0'] + b['y1']) / 2) <= 3 and b['x0'] - a['x1'] <= gap and b['x1'] > a['x1']
                else:
                    same = abs((a['x0'] + a['x1']) / 2 - (b['x0'] + b['x1']) / 2) <= 3 and b['y0'] - a['y1'] <= gap and b['y1'] > a['y1']
                if same and (b['x0'] >= a['x0'] if a['h'] else b['y0'] >= a['y0']):
                    a['x0'], a['y0'] = min(a['x0'], b['x0']), min(a['y0'], b['y0'])
                    a['x1'], a['y1'] = max(a['x1'], b['x1']), max(a['y1'], b['y1'])
                    a['len'] = (a['x1'] - a['x0'] + 1) if a['h'] else (a['y1'] - a['y0'] + 1)
                    segs.remove(b); merged = True; break
            if merged: break
    # the border: the outermost long lines
    longh = [s for s in segs if s['h'] and s['len'] > 0.6 * W]; longv = [s for s in segs if not s['h'] and s['len'] > 0.6 * H]
    if len(longh) < 2 or len(longv) < 2:
        border = (0, 0, W - 1, H - 1); div = []
    else:
        top = min(longh, key=lambda s: s['y0']); bot = max(longh, key=lambda s: s['y1'])
        lef = min(longv, key=lambda s: s['x0']); rig = max(longv, key=lambda s: s['x1'])
        border = (lef['x0'], top['y0'], rig['x1'], bot['y1'])
        div = [top, bot, lef, rig]
    edge = list(div)
    def touches(p, s):          # point p lies on segment s (give or take; the border's inner edge can be a double line)
        tol = max(6, int((0.015 if any(s is e for e in edge) else 0.004) * max(H, W)))
        return s['x0'] - tol <= p[0] <= s['x1'] + tol and s['y0'] - tol <= p[1] <= s['y1'] + tol
    def ends(s):
        if s['h']: c = (s['y0'] + s['y1']) // 2; return (s['x0'], c), (s['x1'], c)
        c = (s['x0'] + s['x1']) // 2; return (c, s['y0']), (c, s['y1'])
    cand = [s for s in segs if s not in div and s['len'] > (0.12 * W if s['h'] else 0.12 * H)]
    grew = True
    while grew:
        grew = False
        for s in cand:
            if s in div: continue
            a, b = ends(s)
            if any(touches(a, d) for d in div if d['h'] != s['h']) and any(touches(b, d) for d in div if d['h'] != s['h']):
                div.append(s); grew = True
    m = np.zeros_like(ink)
    for s in div:
        cv2.rectangle(m, (int(s['x0']), int(s['y0'])), (int(s['x1']), int(s['y1'])), 255, -1)
    return m, border

# ---------------------------------------------------------------- splitting ink between titles

def _cut(ink, titles, box, depth=0):
    """Split box (x0, y0, x1, y1) between the titles in it, so each part has one title. A drawing's title sits under
    it, so the likeliest split across is a little way under a title; a split down is a clear gap between columns.
    Returns [(box, [titles])]."""
    if len(titles) <= 1 or depth > 12: return [(box, titles)]
    x0, y0, x1, y1 = box
    sub = ink[y0:y1, x0:x1] > 0
    h, w = sub.shape
    if h < 4 or w < 4: return [(box, titles)]
    rows = sub.sum(axis=1).astype(float); cols = sub.sum(axis=0).astype(float)
    win = max(3, int(0.004 * max(ink.shape)))
    rows_w = np.convolve(rows, np.ones(win), 'same') / win; cols_w = np.convolve(cols, np.ones(win), 'same') / win
    H = ink.shape[0]
    cands = []                                # (ink crossing as a share, axis, at)
    def ok(axis, c):
        if axis == 0:
            a = [t for t in titles if t['cy'] < c]; b = [t for t in titles if t['cy'] >= c]
            bad = any(t['box'][1] - 2 < c < t['box'][3] + 2 for t in titles) or \
                  any(c < t['box'][1] < c + max(5 * t['h'], 0.035 * H) for t in titles)     # the gap over a title is its own
        else:
            a = [t for t in titles if t['cx'] < c]; b = [t for t in titles if t['cx'] >= c]
            bad = any(t['box'][0] - 2 < c < t['box'][2] + 2 for t in titles)
        return a and b and not bad, a, b
    # across, a little way under each title
    for T in titles:
        lo = int(T['box'][3]) - y0 + 2; hi = min(h - 1, lo + int(0.05 * H))
        if hi <= lo: continue
        i = lo + int(np.argmin(rows_w[lo:hi])); c = i + y0
        good, a, b = ok(0, c)
        if good: cands.append((rows_w[i] / w, 0, c, a, b))
    # clear gaps, either way
    for axis, prof, n, base, span in ((0, rows_w, h, y0, w), (1, cols_w, w, x0, h)):
        clear = prof <= max(1.0, 0.004 * span)
        i = 0
        while i < n:
            if not clear[i]: i += 1; continue
            j = i
            while j < n and clear[j]: j += 1
            if 0 < i and j < n:
                c = base + i + (j - i) // 2
                good, a, b = ok(axis, c)
                if good: cands.append((prof[i:j].mean() / span - 0.001 * (j - i), axis, c, a, b))
            i = j
    cands = [c for c in cands if c[0] < 0.02]
    if not cands: return [(box, titles)]
    _, axis, c, a, b = min(cands, key=lambda c: c[0])
    if axis == 0: A, B = (x0, y0, x1, c), (x0, c, x1, y1)
    else: A, B = (x0, y0, c, y1), (c, y0, x1, y1)
    return _cut(ink, a, A, depth + 1) + _cut(ink, b, B, depth + 1)

def _assign(ink, ts, cell, H, W):
    """Each piece of ink in cell goes to the title it sits over: the nearest title below it that it overlaps side to
    side. A piece over no title (notes, a legend, the title block) goes to none. Returns {id(title): box}."""
    x0, y0, x1, y1 = cell
    sub = ink[y0:y1, x0:x1]
    out = {}
    if not sub.any(): return out
    g = max(3, int(0.008 * max(H, W)))       # about 0.3" on a 34" sheet: a dimension string's gap
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * g + 1, 2 * g + 1))
    blob = cv2.dilate(sub, k)
    n, lab, st, _ = cv2.connectedComponentsWithStats((blob > 0).astype(np.uint8), 8)
    reach = 0.2 * max(H, W); parts = {}
    for i in range(1, n):
        cx0, cy0, cw, ch, area = st[i]
        cx0 += x0; cy0 += y0; cx1, cy1 = cx0 + cw, cy0 + ch
        best = None
        for T in ts:
            tx0, ty0, tx1, ty1 = T['box']
            pad = 0.25 * (tx1 - tx0)
            if cx1 < tx0 - pad or cx0 > tx1 + pad: continue          # not over it
            if cy0 >= ty0: continue                                   # starts below the title's top: not over it
            if cy1 - ty1 > max(3 * g, 0.5 * (ty0 - cy0)): continue    # mostly below it: not its drawing
            d = max(0, ty0 - cy1)
            if d > reach: continue
            key = (d, abs(ty0 - (cy0 + cy1) / 2))
            if best is None or key < best[0]: best = (key, T)
        if best is None: continue
        T = best[1]
        # another drawing's title inside this piece (two drawings touching): split it just under that title
        inner = sorted((Tk for Tk in ts if Tk is not T and cy0 < Tk['box'][1] and Tk['box'][3] < T['box'][1]
                        and cx0 <= Tk['box'][0] and Tk['box'][2] <= cx1), key=lambda Tk: Tk['box'][3])
        if not inner:
            parts.setdefault(id(T), []).append((cx0 + g, cy0 + g, cx1 - g, cy1 - g, cw * ch)); continue
        m = lab[cy0 - y0:cy1 - y0, cx0 - x0:cx1 - x0] == i
        cuts = [cy0] + [int(Tk['box'][3]) + g for Tk in inner] + [cy1]
        # a title beside the drawing rather than over it (UNIT B - BACK OF PENTHOUSE left of ELEVATION 3, their
        # level lines touching): the drawing below isn't cut there. Only the ink off to that side is the other one's.
        side = {}
        for k_, Tk in enumerate(inner):
            low = m[max(0, cuts[k_ + 1] - cy0):].any(0)
            if not low.any(): continue
            lo = cv2.dilate(low.astype(np.uint8)[None, :], np.ones((1, 4 * g + 1), np.uint8))[0] > 0
            a_, b_ = max(0, int(Tk['box'][0]) - cx0), min(len(lo), int(Tk['box'][2]) - cx0)
            if b_ > a_ and lo[a_:b_].mean() < 0.2: side[id(Tk)] = ~lo
        if side:
            for k_, Tk in enumerate(inner):
                if id(Tk) not in side: continue
                seg = m[max(0, cuts[k_] - cy0):max(0, cuts[k_ + 1] - cy0)].copy()
                mine = seg & side[id(Tk)][None, :]
                ys, xs = np.nonzero(mine)
                if len(ys):
                    a = max(cuts[k_], cy0)
                    sx0, sx1 = cx0 + xs.min(), cx0 + xs.max() + 1; sy0, sy1 = a + ys.min(), a + ys.max() + 1
                    parts.setdefault(id(Tk), []).append((sx0 + g, sy0 + g, sx1 - g, sy1 - g, (sx1 - sx0) * (sy1 - sy0)))
                # the rest of that band stays with the drawing below
                m[max(0, cuts[k_] - cy0):max(0, cuts[k_ + 1] - cy0)] &= ~side[id(Tk)][None, :]
            keep_cuts = [cy0] + [int(Tk['box'][3]) + g for Tk in inner if id(Tk) not in side] + [cy1]
            inner = [Tk for Tk in inner if id(Tk) not in side]; cuts = keep_cuts
        for owner, a, b in zip(inner + [T], cuts[:-1], cuts[1:]):
            seg = m[max(0, a - cy0):max(0, b - cy0)]
            ys, xs = np.nonzero(seg)
            if not len(ys): continue
            sx0, sx1 = cx0 + xs.min(), cx0 + xs.max() + 1; sy0, sy1 = a + ys.min(), a + ys.max() + 1
            parts.setdefault(id(owner), []).append((sx0 + g, sy0 + g, sx1 - g, sy1 - g, (sx1 - sx0) * (sy1 - sy0)))
    # a drawing is its big pieces; small bits (a stray note, a tag, a leader) count only close to them
    L = max(H, W); near = 0.02 * L
    union = lambda bs: (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))
    for tid, ps in parts.items():
        big = [p for p in ps if p[4] >= (0.05 * L) ** 2] or [max(ps, key=lambda p: p[4])]
        m = union(big)
        keep = big + [p for p in ps if p not in big and p[0] >= m[0] - near and p[2] <= m[2] + near
                      and p[1] >= m[1] - near and p[3] <= m[3] + near]
        out[tid] = union(keep)
    for T in ts:
        b = out.get(id(T)); tb = T['box']
        out[id(T)] = tb if b is None else (min(b[0], tb[0]), min(b[1], tb[1]), max(b[2], tb[2]), max(b[3], tb[3]))
    return out

# ---------------------------------------------------------------- one sheet

def _text_blocks(lines, tb):
    """Notes columns: six or more lines of words stacked close, left edges lined up. Returns boxes (big picture px).
    A drawing's title and scale are never one."""
    ls = sorted((L for L in lines if len(L['t']) >= 8), key=lambda L: (L['y0'], L['x0']))
    used = set(); out = []
    for i, L in enumerate(ls):
        if i in used: continue
        group = [L]; used.add(i); last = L
        for j in range(i + 1, len(ls)):
            if j in used: continue
            M = ls[j]; h = max(last['h'], M['h'])
            if M['y0'] - last['y1'] > 2.5 * h: 
                if M['y0'] - last['y1'] > 6 * h: break
                continue
            if abs(M['x0'] - group[0]['x0']) < 2.5 * h and M['y0'] >= last['y0']:
                group.append(M); used.add(j); last = M
        if len(group) >= 6:
            out.append((min(g['x0'] for g in group), min(g['y0'] for g in group), max(g['x1'] for g in group), max(g['y1'] for g in group)))
    return [b for b in out if not any(t[0] < b[2] and t[2] > b[0] and t[1] < b[3] and t[3] > b[1] for t in tb)]

def _underlined(img, L):
    """A line of words with a rule drawn under it (as a drawing's title has)."""
    h = int(L['h']); x0, x1 = int(L['x0']), int(L['x1'])
    band = img[int(L['y1']) + 1:int(L['y1']) + 2 * h, max(0, x0 - h):x1 + h] < 160
    if not band.size: return False
    return band.sum(axis=1).max() >= 0.8 * (x1 - x0)

def _unscaled_titles(lines, titles, img):
    """Lines lettered as big as the sheet's drawing titles but with no scale under them: the name of a view that
    isn't drawn to scale (a 3D view). They claim the ink over them like a title does, so it can't join a real
    drawing's box, and are never kept."""
    if not titles: return []
    th = sorted(T['h'] for T in titles)[len(titles) // 2]
    out = []
    for L in lines:
        t = L['t']
        if L['h'] < 0.85 * th or L['h'] > 2.5 * th or len(re.sub(r'[^A-Z]', '', t)) < 6 or _is_scale(t): continue
        if L['x1'] - L['x0'] > 0.45 * img.shape[1] or not _underlined(img, L): continue
        if any(T['box'][0] - th < L['x1'] and T['box'][2] + th > L['x0'] and T['box'][1] - 2 * th < L['y1'] and T['box'][3] + 2 * th > L['y0']
               for T in titles): continue
        out.append({'title': t, 'box': (L['x0'], L['y0'], L['x1'], L['y1']), 'h': L['h'], 'scale': '', 'ghost': True})
    return out

def _sheet_title(lines, img):
    """A sheet with no scaled titles may have one name for the whole sheet across its top ('MAIN LEVEL -
    ELECTRICAL'): the biggest lettering near the top, saying what kind of drawing it is."""
    H, W = img.shape[:2]
    if not lines: return None
    hs = sorted(L['h'] for L in lines); med = hs[len(hs) // 2]
    best = None
    for L in lines:
        if L['y1'] > 0.15 * H or L['x0'] > 0.75 * W or L['h'] < 1.5 * med: continue
        if len(re.sub(r'[^A-Z]', '', L['t'])) < 5 or kind_of(L['t']) in ('unknown', 'detail', '3d view', 'key plan'): continue
        if best is None or L['h'] > best['h']: best = L
    if best is None: return None
    return {'title': best['t'], 'box': (best['x0'], best['y0'], best['x1'], best['y1']), 'h': best['h'], 'scale': '',
            'sheet': True}

def _shaded(img):
    """Where the sheet has shaded pictures (3D views, renderings, photos): big patches of many greys. A grey band
    of one even tone (a wall's poche, a concrete fill) isn't one."""
    H, W = img.shape; L = max(H, W)
    mid = ((img > 70) & (img < 225)).astype(np.float32)
    k = max(5, int(0.02 * L))
    m = cv2.morphologyEx((cv2.blur(mid, (k, k)) > 0.6).astype(np.uint8), cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = np.zeros((H, W), np.uint8)
    for j in range(1, n):
        if st[j][4] < (0.025 * L) ** 2: continue
        v = img[lab == j]; v = v[(v > 40) & (v < 235)]
        if len(v) and v.std() > 11: out[lab == j] = 1
    return out

def _slanted(ink, L):
    """Line work that is mostly on a slant (a 3D view), not level and plumb (a plan or an elevation)."""
    segs = cv2.HoughLinesP(ink, 1, np.pi / 180, threshold=30, minLineLength=max(12, int(0.012 * L)), maxLineGap=2)
    if segs is None: return False
    d = segs.reshape(-1, 4).astype(float)
    ln = np.hypot(d[:, 2] - d[:, 0], d[:, 3] - d[:, 1])
    ang = np.degrees(np.arctan2(np.abs(d[:, 3] - d[:, 1]), np.abs(d[:, 2] - d[:, 0])))
    slant = ln[(ang > 12) & (ang < 78)].sum(); total = ln.sum()
    return total > 0 and slant > 0.45 * total and slant > 0.15 * L

def find_on_page(page, eng=None, progress=None, hint=None, cache=None):
    """The drawings on a page: [{'box': (x0, y0, x1, y1) in the page's own points, 'title', 'kind', 'keep'}],
    and the sheet's picture and its found boxes in picture pixels for showing them ('img', 'pix')."""
    eng = eng or _ocr()
    big, z = _render(page, LONG_SIDE)
    import os, pickle
    cover = False
    if cache and os.path.exists(cache):
        t, sure, words = pickle.load(open(cache, 'rb'))
        cover = words is None or is_cover([w_[4] for w_ in words])
    elif _text_turn(page) is not None and _pdf_words(page, z, _text_turn(page), big.shape) is not None:
        # the PDF has its words in it: no need to read them off the picture
        t = _text_turn(page); sure = True
        words = _pdf_words(page, z, t, big.shape)
        cover = is_cover([w_[4] for w_ in words])
        if cache: pickle.dump((t, sure, None if cover else words), open(cache, 'wb'))
    else:
        t, sure, peek = _which_way_up(big, eng, hint, only=_text_turn(page))
        cover = is_cover(peek)          # read enough of it already to tell: no need to read the rest
        words = None
        if not cover:
            if progress: progress('Reading the sheet\'s words')
            words = _read(_turn(big, t), eng)
            cover = is_cover([w_[4] for w_ in words])
        if cache: pickle.dump((t, sure, None if cover else words), open(cache, 'wb'))
    if cover:
        return {'drawings': [], 'img': None, 'border': None, 'turn': t, 'sure': sure, 'dividers': None, 'cells': [],
                'titles': [], 'cover': True}
    up = _turn(big, t)
    lines = _lines(words)
    titles = _titles(lines)
    titles += _unscaled_titles(lines, titles, up)
    sheet_t = None
    if not titles:
        sheet_t = _sheet_title(lines, up)
        if sheet_t: titles = [sheet_t]
    # the geometry, on a smaller picture
    f = GEOM_LONG / max(up.shape)
    small = cv2.resize(up, (int(up.shape[1] * f), int(up.shape[0] * f)), interpolation=cv2.INTER_AREA)
    # ink found on the big picture, then shrunk (a fine line shrunk first would fade to nothing)
    fine = (cv2.resize(((up < 200) * 255).astype(np.uint8), small.shape[::-1], interpolation=cv2.INTER_AREA) > 40).astype(np.uint8) * 255
    ink = (small < 200).astype(np.uint8) * 255
    H, W = ink.shape
    div, border = _dividers(fine)
    for T in titles:
        b = T['box']; T['box'] = tuple(int(round(v * f)) for v in b)
        T['cx'] = (T['box'][0] + T['box'][2]) / 2; T['cy'] = (T['box'][1] + T['box'][3]) / 2
    work = ink.copy(); work[div > 0] = 0
    # the title block down the sheet's right side: behind a line right down the sheet, near its right edge
    cov = cv2.dilate(fine, np.ones((3, 3), np.uint8)).astype(bool).mean(0)
    tbx = next((x for x in range(int(0.8 * W), int(0.99 * W)) if cov[x] >= 0.93), None)
    if tbx is not None: work[:, max(0, tbx - 2):] = 0
    # notes columns go whole (their flag symbols and the bits of small print the reader missed too). A title read
    # together with a note beside it ('... BATH 3 6.10 2X10 WOOD PLATFORM') stops where the notes start.
    for b in _text_blocks(lines, []):
        bx0, by0, bx1, by1 = [int(round(v * f)) for v in b]
        inside = False
        for T in titles:
            tx0, ty0, tx1, ty1 = T['box']
            if tx0 < bx1 and tx1 > bx0 and ty0 < by1 and ty1 > by0:
                if tx0 < bx0 - 3:
                    T['box'] = (tx0, ty0, bx0 - 3, ty1); T['cx'] = (tx0 + bx0) / 2
                    # and its words: only those left of the notes
                    ws = sorted((w_ for L in lines for w_ in L['ws'] if w_[2] * f <= bx0 + 2 and w_[0] * f >= tx0 - 2
                                 and ty0 - 2 <= (w_[1] + w_[3]) / 2 * f <= ty0 + 1.2 * T['h'] * f and (w_[3] - w_[1]) >= 0.6 * T['h']),
                                key=lambda w_: (round((w_[1] + w_[3]) / 2 / max(1, T['h'])), w_[0]))
                    if ws:
                        t_ = ''
                        for w_ in ws: t_ = _join(t_, w_[4].upper()) if t_ else w_[4].upper()
                        T['title'] = re.sub(r'\s+', ' ', t_).strip()
                else: inside = True
        if not inside: work[max(0, by0 - 3):by1 + 4, max(0, bx0 - 3):bx1 + 4] = 0
    # words are left out of the drawings' shapes (a notes column beside a drawing would join it); titles are added back
    wmask = np.zeros_like(work)
    for w_ in words:
        x0_, y0_, x1_, y1_ = [int(round(v * f)) for v in w_[:4]]
        work[max(0, y0_ - 1):y1_ + 2, max(0, x0_ - 1):x1_ + 2] = 0; wmask[max(0, y0_):y1_ + 1, max(0, x0_):x1_ + 1] = 1
    # long level lines and dashed datum lines run from one elevation to the next: they don't join drawings
    lk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, W // 6), 1))
    work[cv2.morphologyEx(work, cv2.MORPH_OPEN, lk) > 0] = 0
    dk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, W // 6), 1))
    dashed = cv2.morphologyEx(cv2.morphologyEx(work, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 1))), cv2.MORPH_OPEN, dk)
    work[dashed > 0] = 0
    # and so are letters the reader missed: small specks on their own
    n_, lab_, st_, _ = cv2.connectedComponentsWithStats(work, 8)
    small_ = np.where(np.maximum(st_[:, 2], st_[:, 3]) < max(4, int(0.006 * max(H, W))))[0]
    if len(small_): work[np.isin(lab_, small_)] = 0
    # 3D views (shaded renderings) are never wanted: their ink goes, so it can't join a drawing's box
    shade = _shaded(small)
    if shade.any():
        g = max(2, int(0.006 * max(H, W)))
        # the whole picture, round its shaded faces (its outlines and white faces too), even where it touches a drawing
        zone = cv2.morphologyEx(shade, cv2.MORPH_CLOSE, np.ones((8 * g, 8 * g), np.uint8))
        nz, _lz, stz, _ = cv2.connectedComponentsWithStats(zone, 8)
        for j in range(1, nz):
            x, y, w_, h_, _a = stz[j]
            work[max(0, y - 2 * g):y + h_ + 2 * g, max(0, x - 2 * g):x + w_ + 2 * g] = 0
        n_, lab_, st_, _ = cv2.connectedComponentsWithStats(cv2.dilate(work, np.ones((g, g), np.uint8)), 8)
        inside = np.bincount(lab_[shade > 0], minlength=n_); total = np.bincount(lab_.ravel(), minlength=n_)
        drop = np.where(inside >= 0.25 * np.maximum(1, total))[0]; drop = drop[drop > 0]
        if len(drop): work[np.isin(lab_, drop)] = 0
    # ... and so are 3D views drawn in lines: most of their long lines run on a slant
    g = max(2, int(0.006 * max(H, W)))
    n_, lab_, st_, _ = cv2.connectedComponentsWithStats(cv2.dilate(work, np.ones((g, g), np.uint8)), 8)
    for j in range(1, n_):
        x, y, w_, h_, _a = st_[j]
        if max(w_, h_) < 0.06 * max(H, W): continue
        if _slanted(work[y:y + h_, x:x + w_] * (lab_[y:y + h_, x:x + w_] == j), max(H, W)):
            work[y:y + h_, x:x + w_][lab_[y:y + h_, x:x + w_] == j] = 0
    # ... and the solid dark faces of a shaded 3D view left beside its grey ones: pieces that are mostly solid fill
    if shade.any():
        n_, lab_, st_, _ = cv2.connectedComponentsWithStats(cv2.dilate(work, np.ones((g, g), np.uint8)), 8)
        solid = cv2.morphologyEx(work, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)) > 0
        cnt = np.bincount(lab_[work > 0], minlength=n_); sol = np.bincount(lab_[solid], minlength=n_)
        by = cv2.dilate(shade, np.ones((8 * g, 8 * g), np.uint8)) > 0        # (only right beside the shading)
        nearby = np.bincount(lab_[by], minlength=n_)
        for j in range(1, n_):
            if cnt[j] and nearby[j] and sol[j] >= 0.4 * cnt[j] and max(st_[j][2], st_[j][3]) >= 0.03 * max(H, W):
                work[(lab_ == j) & (work > 0)] = 0
    # ... and so are tables (a notes column's frame, a wall legend): once their words are gone, little but the long
    # straight lines of their frame and rows is left
    n_, lab_, st_, _ = cv2.connectedComponentsWithStats(cv2.dilate(work, np.ones((g, g), np.uint8)), 8)
    for j in range(1, n_):
        x, y, w_, h_, _a = st_[j]
        if max(w_, h_) < 0.05 * max(H, W): continue
        part = (work[y:y + h_, x:x + w_] > 0) & (lab_[y:y + h_, x:x + w_] == j)
        u8 = part.astype(np.uint8)
        long_ = cv2.morphologyEx(u8, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(10, int(0.3 * w_)), 1))) | \
                cv2.morphologyEx(u8, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(10, int(0.3 * h_)))))
        if not long_.sum() or (part & (long_ == 0)).sum() >= 0.35 * part.sum(): continue
        if wmask[y:y + h_, x:x + w_].mean() < 0.1: continue        # a table is full of words; a drawing's walls aren't
        # a closed frame: a long line along each of its four sides (part of a plan drawn in a few long walls isn't)
        e = g + 3                # (the parts were found dilated: their box is a little bigger than their lines)
        sides = [long_[:e].any(0).mean(), long_[-e:].any(0).mean(), long_[:, :e].any(1).mean(), long_[:, -e:].any(1).mean()]
        if min(sides) > 0.4 and sum(sides) > 2.8:
            work[y:y + h_, x:x + w_][part] = 0
    # panels: the sheet split by its dividing lines
    free = ((div == 0)).astype(np.uint8)
    if border is not None:                   # outside the border isn't a panel (it would join them all round the edge)
        bx0, by0, bx1, by1 = [int(v) for v in border]
        outside = np.ones_like(free); outside[by0:by1 + 1, bx0:bx1 + 1] = 0; free[outside > 0] = 0
    free = cv2.erode(free, np.ones((3, 3), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(free, 4)
    found = []; cells = []; pend = []
    by_panel = {}
    for T in titles:
        cx, cy = int(T['cx']), int(T['cy'])
        p = lab[min(H - 1, cy), min(W - 1, cx)]
        by_panel.setdefault(p, []).append(T)
    for p, ts in ([] if sheet_t else by_panel.items()):
        if p == 0: cell = (0, 0, W, H)
        else:
            x, y, w, h, _ = st[p]; cell = (int(x), int(y), int(x + w), int(y + h))
        # the panel's own ink only (another panel's ink inside its bounding box is left out)
        pw = work.copy()
        if p: pw[lab != p] = 0
        for box, group in _cut(pw, ts, cell):
            cells.append((box, len(group)))
            boxes = _assign(pw, group, box, H, W)
            for T in group:
                if T.get('ghost'): continue
                if boxes.get(id(T)) is None: continue
                pend.append((T, boxes[id(T)], len(group) > 1))
    # a little room round each box: the found edge sits right on the drawing's outermost line (a parapet, a roof
    # line), and words read a little differently can move it a few pixels in. Never into another drawing's box.
    pad = int(round(0.012 * max(H, W))); right = (tbx - 3) if tbx is not None else W - 1
    bxs = [b for _, b, _ in pend]
    for k_, (T, b, shared) in enumerate(pend):
        x0_, y0_, x1_, y1_ = b
        others = [o for j_, o in enumerate(bxs) if j_ != k_]
        lim = lambda v, w: v if w is None else w
        top = max([y0_ - pad] + [o[3] + 1 for o in others if o[0] < x1_ and o[2] > x0_ and o[3] <= y0_])
        bot = min([y1_ + pad] + [o[1] - 1 for o in others if o[0] < x1_ and o[2] > x0_ and o[1] >= y1_])
        lft = max([x0_ - pad] + [o[2] + 1 for o in others if o[1] < y1_ and o[3] > y0_ and o[2] <= x0_])
        rgt = min([x1_ + pad] + [o[0] - 1 for o in others if o[1] < y1_ and o[3] > y0_ and o[0] >= x1_])
        b = (max(0, min(x0_, lft)), max(0, min(y0_, top)), min(right, max(x1_, rgt)), min(H - 1, max(y1_, bot)))
        found.append(_mk(T, b, f, up.shape, t, big.shape, z, page, shared=shared))
    if sheet_t:
        # one name for the sheet: each panel with a drawing in it (the sheet's one big panel, or an options sheet's
        # boxes) is a drawing of that kind. Panels too thin to hold one (the title's strip, the title block) aren't.
        found = []; L_ = max(H, W); k = 0
        # a PDF with real text: the title as written, rather than as read off the picture
        try:
            import pymupdf
            tr = pymupdf.Rect(_mk(sheet_t, sheet_t['box'], f, up.shape, t, big.shape, z, page)['box'])
            txt = re.sub(r'\s+', ' ', page.get_textbox(tr + (-2, -2, 2, 2)) or '').strip().upper()
            if len(re.sub(r'[^A-Z]', '', txt)) >= 5: sheet_t['title'] = txt
        except Exception: pass
        def _split(x, y, w, h, p, axis):
            # light lines between boxes that the sheet's dividers missed: lines right across the panel
            fp = (fine[y:y + h, x:x + w] > 0) | (div[y:y + h, x:x + w] > 0)
            cov = cv2.dilate(fp.astype(np.uint8), np.ones((3, 3), np.uint8)).mean(axis)
            m = int(0.06 * L_); cuts = [i for i in range(m, len(cov) - m) if cov[i] > 0.8]
            out = []; a = 0
            for c_ in cuts + [len(cov)]:
                if c_ - a > m: out.append((a, c_))
                a = c_ + 1
            return out if len(out) > 1 else [(0, len(cov))]
        parts = []
        for p in range(1, n):
            x, y, w, h, _ = st[p]
            if w < 0.12 * L_ or h < 0.12 * L_: continue
            for (a, b_) in _split(x, y, w, h, p, 1):          # rows
                for (c_, d_) in _split(x, y + a, w, b_ - a, p, 0):   # then columns
                    parts.append((x + c_, y + a, d_ - c_, b_ - a, p))
        for (x, y, w, h, p) in sorted(parts, key=lambda q: (q[1] // max(1, int(0.05 * L_)), q[0])):
            pw = work[y:y + h, x:x + w] * (lab[y:y + h, x:x + w] == p)
            ys, xs = np.nonzero(pw)
            if len(xs) < 50 or xs.max() - xs.min() < 0.06 * L_ or ys.max() - ys.min() < 0.06 * L_: continue
            k += 1
            T = dict(sheet_t, title=sheet_t['title'] if k == 1 else f"{sheet_t['title']} ({k})")
            b = (int(x + xs.min()), int(y + ys.min()), int(x + xs.max()) + 1, int(y + ys.max()) + 1)
            cells.append((b, 1)); found.append(_mk(T, b, f, up.shape, t, big.shape, z, page))
    return {'drawings': found, 'img': small, 'border': border, 'turn': t, 'sure': sure, 'dividers': div, 'cells': cells, 'titles': titles}

def _mk(T, b, f, up_shape, t, big_shape, z, page, shared=False):
    import pymupdf
    kind = kind_of(T['title'])
    # picture pixels -> the turned-back picture -> the page as shown -> the page's own points
    pts = []
    for (x, y) in ((b[0], b[1]), (b[2], b[1]), (b[0], b[3]), (b[2], b[3])):
        X, Y = _unturn_pt(x / f, y / f, t, big_shape)
        pts.append(pymupdf.Point(X / z, Y / z) * page.derotation_matrix)
    r = pymupdf.Rect(min(p.x for p in pts), min(p.y for p in pts), max(p.x for p in pts), max(p.y for p in pts))
    return {'box': tuple(r), 'pix': tuple(int(v) for v in b), 'title': T['title'], 'kind': kind,
            'keep': kind in KEEP or kind == 'unknown', 'shared': shared, 'scale': scale_k(T.get('scale', ''))}


def scale_k(text):
    """A scale as read off the sheet ('1/4" = 1'-0"', 'SCALE: 3/16"=1'-0"') -> building inches per paper inch (48),
    or 0 when it isn't one of the usual architectural scales."""
    m = re.search(r'(\d+)\s*/\s*(\d+)\s*["\'”]*\s*=\s*1', (text or '').upper().replace('I/', '1/'))
    if not m or not int(m.group(1)): return 0
    k = round(12 * int(m.group(2)) / int(m.group(1)))
    return k if k in (24, 32, 48, 64, 96, 128, 192) else 0


def find_in_pdf(path, pages=None, progress=None, cache_dir=None):
    import pymupdf
    doc = pymupdf.open(path); eng = _ocr(); hint = None
    for i in (pages if pages is not None else range(len(doc))):
        if progress: progress(f'Sheet {i + 1} of {len(doc)}')
        c = None
        if cache_dir:
            import os, hashlib; os.makedirs(cache_dir, exist_ok=True)
            c = os.path.join(cache_dir, hashlib.md5(path.encode()).hexdigest()[:8] + f'_{i}.pkl')
        r = find_on_page(doc[i], eng, hint=hint, cache=c); r['page'] = i
        if r['sure']: hint = r['turn']
        yield r
