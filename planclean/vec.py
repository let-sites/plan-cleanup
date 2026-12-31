"""Vector paths from PDF pages: geometry helpers, pens and rasterising."""
from __future__ import annotations
import re
import numpy as np, cv2

def _bez(p0, p1, p2, p3, n=10):
    t = np.linspace(0, 1, n)[:, None]
    P = [np.array([p.x, p.y]) for p in (p0, p1, p2, p3)]
    return (1-t)**3*P[0] + 3*(1-t)**2*t*P[1] + 3*(1-t)*t**2*P[2] + t**3*P[3]

def polylines(path):
    """List of Nx2 arrays (page points) for one PyMuPDF drawing path."""
    out = []
    for it in path['items']:
        k = it[0]
        if k == 'l':
            out.append(np.array([[it[1].x, it[1].y], [it[2].x, it[2].y]]))
        elif k == 'c':
            out.append(_bez(it[1], it[2], it[3], it[4]))
        elif k == 'qu':
            q = it[1]
            out.append(np.array([[q.ul.x, q.ul.y], [q.ur.x, q.ur.y], [q.lr.x, q.lr.y], [q.ll.x, q.ll.y], [q.ul.x, q.ul.y]]))
        elif k == 're':
            r = it[1]
            out.append(np.array([[r.x0, r.y0], [r.x1, r.y0], [r.x1, r.y1], [r.x0, r.y1], [r.x0, r.y0]]))
    if path.get('type') in ('f', 'fs') and len(out) > 3:
        # a solid shape drawn as triangles (Pulte's rail posts): the edge two triangles share is a seam inside
        # the fill, not a line. Drawn as an outline it would show as an X or a diagonal.
        def key(q): return tuple(sorted((round(float(q[0][0]), 2), round(float(q[0][1]), 2), round(float(q[-1][0]), 2), round(float(q[-1][1]), 2))[i:i + 2] for i in (0, 2)))
        n = {}
        for q in out:
            if len(q) == 2: n[key(q)] = n.get(key(q), 0) + 1
        out = [q for q in out if len(q) != 2 or n[key(q)] == 1] or out
    return out

def contours(path, tol=0.05):
    """A filled path's outlines as closed rings: its pieces joined end to end (a letter's outside and its holes)."""
    rings, cur = [], []
    for q in polylines(path):
        if cur and np.abs(cur[-1][-1] - q[0]).max() <= tol: cur.append(q[1:])
        else:
            if cur: rings.append(np.vstack(cur))
            cur = [q]
    if cur: rings.append(np.vstack(cur))
    return [r for r in rings if len(r) > 2]

def pen_key(path) -> str:
    """Identify the 'pen' a path was drawn with (line weight + colour + fill)."""
    w = round(path.get('width') or 0, 2)
    c = path.get('color') or path.get('fill') or (0, 0, 0)
    c = tuple(int(round(v * 255)) for v in c[:3])
    filled = path['type'] in ('f', 'fs')
    if filled and w == 0:
        return f"fill #{c[0]:02x}{c[1]:02x}{c[2]:02x}"
    return f"{w:.2f} #{c[0]:02x}{c[1]:02x}{c[2]:02x}"

def layer_key(path) -> str:
    return path.get('layer') or ''

def layer_default(name):
    """A CAD layer named for options (Pulte's A-FP-OPTION) holds optional items: left off unless set to Keep."""
    n = name.upper()
    # dimension layers too: the cleaned plan has no dimensions (their numbers are left off already)
    return 'remove' if 'OPTION' in n or 'DIM' in n.split('|')[-1] else 'keep'

def option_wire_layers(paths):
    """Layers that only carry the optional items' wiring (Pulte's bare A-FP-DASH-BELOW): a layer whose dashed runs
    are all curved like wires, and which runs into the optional items' own layer."""
    from collections import defaultdict
    from . import wiring
    by = defaultdict(list)
    for p in paths: by[layer_key(p)].append(p)
    opt = [p for k, ps in by.items() if k and layer_default(k) == 'remove' for p in ps]
    if not opt: return set()
    pts = np.array([v for p in opt for q in polylines(p) for v in q], float).reshape(-1, 2)
    cell = {}
    for x, y in pts: cell.setdefault((int(x // 4), int(y // 4)), []).append((x, y))
    def touches(v):
        cx, cy = int(v[0] // 4), int(v[1] // 4)
        return any(abs(x - v[0]) < 3 and abs(y - v[1]) < 3 for i in (-1, 0, 1) for j in (-1, 0, 1) for x, y in cell.get((cx + i, cy + j), ()))
    out = set()
    for k, ps in by.items():
        n_ = k.upper().split('|')[-1]
        if not k or layer_default(k) == 'remove' or n_.startswith('E-'): continue
        if re.search(r'WALL|DOOR|WIN|WDW|STAIR', n_): continue     # the building itself, never wiring (a blank plan's curves)
        # a layer with symbols on it (outlets' and lights' circles) is the electrical plan itself, not bare wiring
        if sum(1 for p in ps if sum(i[0] == 'c' for i in p['items']) >= 4 and 4 < p['rect'].width < 16
               and abs(p['rect'].width - p['rect'].height) < 0.6) >= 3: continue
        pieces = [np.array(q, float) for p in ps for q in polylines(p) if len(q) >= 2]
        if not any(touches(q[0]) or touches(q[-1]) for q in pieces): continue
        n = c = 0
        for seq in wiring.chain(pieces, gap=5.0):
            P = np.vstack(seq); C = P[-1] - P[0]; Lc = float(np.hypot(*C)); length = float(np.sum(np.hypot(*np.diff(P, axis=0).T)))
            if length < 20 or len(seq) < 3: continue
            n += 1
            bow = float(np.abs((P - P[0]) @ (np.array([-C[1], C[0]]) / Lc)).max()) if Lc > 1 else length
            c += bow >= max(2.0, 0.08 * Lc)
        if n >= 3 and c >= 0.8 * n: out.add(k)
    return out

def drop_layers(paths, profile):
    """Leave out what's drawn on the builder PDF layers set to Leave off (optional items, say). Unless set,
    a layer named for options, and a layer carrying only the options' wiring, are left off."""
    roles = getattr(profile, 'pdf_layer_roles', None) or {}
    wires = option_wire_layers(paths) if any(layer_key(p) for p in paths[:2000]) else set()
    off = {}
    def is_off(k):
        if k not in off: off[k] = bool(k) and roles.get(k, 'remove' if k in wires else layer_default(k)) == 'remove'
        return off[k]
    return [p for p in paths if not is_off(layer_key(p))]

def is_filled(path):
    return path['type'] in ('f', 'fs')

def raster(paths, region, scale, thick=1, holes=False):
    """Draw paths (white on black) into a uint8 image covering region at scale px/pt.
    holes: a filled shape keeps its holes (letters drawn as filled outlines: an 8 stays an 8, not a blob)."""
    x0, y0, x1, y1 = region
    W = int((x1 - x0) * scale) + 1
    H = int((y1 - y0) * scale) + 1
    img = np.zeros((H, W), np.uint8)
    for p in paths:
        fill = is_filled(p)
        if fill and holes:
            rings = [((q - [x0, y0]) * scale * 16).round().astype(np.int32) for q in contours(p)]
            if rings:
                # drawn in a patch just the shape's size (a whole-sheet image per shape is minutes on a sheet of
                # thousands of filled letters)
                allq = np.concatenate(rings)
                bx0 = max(0, int(allq[:, 0].min()) // 16 - 2); by0 = max(0, int(allq[:, 1].min()) // 16 - 2)
                bx1 = min(img.shape[1], int(allq[:, 0].max()) // 16 + 3); by1 = min(img.shape[0], int(allq[:, 1].max()) // 16 + 3)
                if bx1 <= bx0 or by1 <= by0: continue
                off = np.array([bx0 * 16, by0 * 16], np.int32)
                m = np.zeros((by1 - by0, bx1 - bx0), np.uint8)
                for q in rings:                     # even-odd: each ring flips what it covers
                    one = np.zeros_like(m); cv2.fillPoly(one, [q - off], 255, cv2.LINE_AA, shift=4); m ^= (one > 127).astype(np.uint8) * 255
                img[by0:by1, bx0:bx1] |= m
                continue
        if fill:      # a solid shape: its pieces (a dot's four curves) make one outline, filled
            pcs = polylines(p)
            if pcs and len(pcs) > 1 and max(p['rect'].width, p['rect'].height) < 10:
                q = ((np.concatenate(pcs) - [x0, y0]) * scale * 16).round().astype(np.int32)
                cv2.fillPoly(img, [q], 255, cv2.LINE_AA, shift=4)
        for pl in polylines(p):
            q = ((pl - [x0, y0]) * scale * 16).round().astype(np.int32)
            if fill and len(q) > 2:
                cv2.fillPoly(img, [q], 255, cv2.LINE_AA, shift=4)
            cv2.polylines(img, [q], False, 255, thick, cv2.LINE_AA, shift=4)
    return img

# ---------- typed text (some builders' PDFs have real text, not letters drawn as lines)
def span_chars(spans):
    """The letters of a line's spans. A raised small 0 after a number is the builder's shorthand for feet
    (Pulte's 9 with a little 0 over it is 9'-0"): spell it out."""
    out = []
    for s in spans:
        cs = [(c['c'], tuple(c['bbox'])) for c in s['chars']]
        t = ''.join(c for c, _ in cs).strip()
        if (s.get('flags', 0) & 1) and t in ('0', 'o', 'O', '\u00ba', '\u00b0') and out and out[-1][0].isdigit():
            x0, y0, x1, y1 = cs[0][1]; w = (x1 - x0) / 4
            cs = [(c, (x0 + i * w, y0, x0 + (i + 1) * w, y1)) for i, c in enumerate("'-0\"")]
        out += cs
    return out

def page_text(page, region=None, exclude=()):
    """Typed text lines on a PDF page, in page points (the same space as the drawings):
    dicts with text, bbox, dir (reading direction), size and chars [(c, bbox)]."""
    out = []
    try: blocks = page.get_text('rawdict')['blocks']
    except Exception: return out
    for b in blocks:
        for l in b.get('lines', []):
            chars = span_chars(l['spans'])
            txt = ''.join(c for c, _ in chars).strip()
            if not txt: continue
            x0, y0, x1, y1 = l['bbox']; cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            if region is not None and not (region[0] <= cx <= region[2] and region[1] <= cy <= region[3]): continue
            if any(e[0] <= cx <= e[2] and e[1] <= cy <= e[3] for e in exclude): continue
            out.append(dict(text=txt, bbox=(x0, y0, x1, y1), dir=tuple(l['dir']), chars=chars,
                            size=max((s['size'] for s in l['spans']), default=0)))
    return out

_GLYPHS = {}
def _glyph(c):
    """A letter drawn upright, cropped to its ink (the same drawing every time, so taught and found symbols compare)."""
    g = _GLYPHS.get(c)
    if g is None:
        f = cv2.FONT_HERSHEY_SIMPLEX
        (tw, th), base = cv2.getTextSize(c, f, 1.0, 2)
        cv = np.zeros((th + base + 10, tw + 10), np.uint8); cv2.putText(cv, c, (5, th + 5), f, 1.0, 255, 2, cv2.LINE_AA)
        ys, xs = np.nonzero(cv)
        g = cv[ys.min():ys.max() + 1, xs.min():xs.max() + 1] if len(xs) else None
        _GLYPHS[c] = g
    return g

def draw_text(img, region, scale, lines):
    """Draw typed text into a raster made by raster(): each letter fills its own box, turned with its line."""
    x0r, y0r = region[0], region[1]; H, W = img.shape
    for l in lines:
        dx, dy = l['dir']; k = int(round(np.degrees(np.arctan2(dy, dx)) / 90.0)) % 4
        for c, (a, b, cc, d) in l['chars']:
            if c.isspace(): continue
            g = _glyph(c)
            if g is None: continue
            bw, bh = (cc - a) * scale, (d - b) * scale
            gw, gh = (bw, bh) if k % 2 == 0 else (bh, bw)          # the letter's own width (along the line) and height
            iw, ih = max(1, int(round(gw * 0.8))), max(1, int(round(gh * 0.62)))
            t = np.rot90(cv2.resize(g, (iw, ih), interpolation=cv2.INTER_AREA), -k)
            px = int(round(((a + cc) / 2 - x0r) * scale - t.shape[1] / 2)); py = int(round(((b + d) / 2 - y0r) * scale - t.shape[0] / 2))
            sx0, sy0 = max(0, px), max(0, py); sx1, sy1 = min(W, px + t.shape[1]), min(H, py + t.shape[0])
            if sx1 <= sx0 or sy1 <= sy0: continue
            img[sy0:sy1, sx0:sx1] = np.maximum(img[sy0:sy1, sx0:sx1], t[sy0 - py:sy1 - py, sx0 - px:sx1 - px])
    return img

def text_anchors(lines, most=3):
    """Short typed labels ('S', 'S3', '$', 'WP') are symbols, or parts of them: places to look for one."""
    out = []
    for l in lines:
        if len(l['text'].replace(' ', '')) <= most and (' ' not in l['text'].strip() or not l.get('chars')):
            out.append(('glyph', (l['bbox'][0] + l['bbox'][2]) / 2, (l['bbox'][1] + l['bbox'][3]) / 2)); continue
        # a line can hold several ('S3 S' for a pair of switches side by side): each short word on its own
        word = []
        for c, bb in list(l.get('chars') or []) + [(' ', None)]:
            if c.strip(): word.append(bb); continue
            if word and len(word) <= most:
                x0 = min(b[0] for b in word); y0 = min(b[1] for b in word); x1 = max(b[2] for b in word); y1 = max(b[3] for b in word)
                out.append(('glyph', (x0 + x1) / 2, (y0 + y1) / 2))
            word = []
    return out

def in_region(path, region):
    r = path['rect']; x0, y0, x1, y1 = region
    return r.x0 >= x0 and r.x1 <= x1 and r.y0 >= y0 and r.y1 <= y1

def sample_lines(paths, step=0.5):
    """Points sampled along straight paths (used for 'nearest wall')."""
    pts = []
    for p in paths:
        for q in polylines(p):
            for a, b in zip(q, q[1:]):
                n = max(2, int(np.linalg.norm(b - a) / step))
                pts.append(np.linspace(a, b, n))
    return np.vstack(pts) if pts else np.zeros((0, 2))


def sample_lines_dir(paths, step=0.5):
    """Like sample_lines, plus the unit direction of the segment each point lies on."""
    pts, dirs = [], []
    for p in paths:
        for q in polylines(p):
            for a, b in zip(q, q[1:]):
                L = float(np.linalg.norm(b - a))
                if L < 1e-6: continue
                n = max(2, int(L / step))
                pts.append(np.linspace(a, b, n)); dirs.append(np.repeat([(b - a) / L], n, axis=0))
    if not pts: return np.zeros((0, 2)), np.zeros((0, 2))
    return np.vstack(pts), np.vstack(dirs)


def working_page(path, index, f=1.0, pens=1.0, turn=0):
    """The page as it's read for cleaning and teaching: upright (a turned sheet turned the right way, so the drawing
    and its words come out the way they're read) and f times bigger (a sheet printed small, read at full size).
    pens: how heavy the sheet's lines are drawn next to the builder's usual ones; they're read as the usual weight.
    turn: quarter turns (degrees) to give it on top of the page's own, where its words read sideways.
    Returns (page, M, keep): M maps the sheet's own points to the working page's; hold on to keep while using page.
    None when the sheet is upright and full size already."""
    import pymupdf
    src = pymupdf.open(path); p = src[index]
    if turn: p.set_rotation((p.rotation + turn) % 360)
    rot = p.rotation
    if not rot and abs(f - 1.0) < 1e-6 and pens == 1.0: return None
    M = p.rotation_matrix * pymupdf.Matrix(f, f)
    W, H = p.rect.width * f, p.rect.height * f
    if rot: p.set_rotation(0)
    out = pymupdf.open(); n = out.new_page(width=W, height=H)
    # (this copy is never saved: squeezing its drawing small, seconds on a big sheet, is left out)
    squeeze = getattr(pymupdf, 'JM_compress_buffer', None)
    try:
        if squeeze: pymupdf.JM_compress_buffer = lambda b: pymupdf.mupdf.FzBuffer()
        n.show_pdf_page(n.rect, src, index, rotate=-rot)
    finally:
        if squeeze: pymupdf.JM_compress_buffer = squeeze
    return WorkingPage(n, f * pens), M, (src, out)


class WorkingPage:
    """The working page, with each line's pen weight as drawn on the sheet itself: enlarging the page thickens every
    line too, and the builder's pens (taught on the sheet) are known by their weight. f: how much heavier they come out."""
    def __init__(self, page, f):
        self._page, self._f, self._d = page, f, None
    def get_drawings(self, *a, **k):
        if a or k: return self._page.get_drawings(*a, **k)
        if self._d is None:
            self._d = self._page.get_drawings()
            if abs(self._f - 1.0) > 1e-6:
                for d in self._d:
                    if d.get('width'): d['width'] = round(d['width'] / self._f, 4)     # (float noise would tip 0.375 to 0.37)
        return [dict(d) for d in self._d]
    def __getattr__(self, name):
        return getattr(self._page, name)


def enlarged_page(path, index, f):
    w = working_page(path, index, f)
    return (w[0], w[2]) if w else (None, None)


SHEET_SIZES = [(24, 36), (22, 34), (30, 42), (18, 24), (36, 48), (11, 17)]     # architectural and engineering sheets, inches

def printed_small(page):
    """A full-size sheet printed smaller: the drawn sheet edge (its border lines, spanning the page) has the
    proportions of a standard sheet bigger than the paper. Returns (factor, (short, long) inches) or None."""
    import pymupdf
    M = page.rotation_matrix; W, H = page.rect.width, page.rect.height
    xs, ys = [], []
    for d in page.get_drawings():
        for it in d['items']:
            if it[0] not in ('l', 're'): continue
            r = (pymupdf.Rect(it[1], it[2]) if it[0] == 'l' else it[1]) * M; r.normalize()
            if r.width > 0.8 * W: ys += [r.y0, r.y1]
            if r.height > 0.8 * H: xs += [r.x0, r.x1]
    if not xs or not ys: return None
    bw, bh = max(xs) - min(xs), max(ys) - min(ys)
    if min(bw, bh) < 0.6 * min(W, H): return None
    lo, hi = sorted((bw, bh))
    for a, b in SHEET_SIZES:
        if abs(hi / lo - b / a) < 0.012 * b / a and b * 72 > hi * 1.15:
            return b * 72 / hi, (a, b)
    return None
