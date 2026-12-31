"""Read builder text that was plotted as line strokes (no real text in the PDF).

Text is read in the sheet's display orientation (PDF pages are often stored sideways),
so normal text reads left-to-right. Each word keeps its box in display coordinates
(dbb, used for joining words and lines) and in page coordinates (bb)."""
from __future__ import annotations
import math, re
import numpy as np, cv2
from .vec import raster

import threading
_local = threading.local()
_warm = None                     # a reader being loaded ahead (while the sheet is read): the first thread to need one takes it
_warm_lock = threading.Lock()

def _new_engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR()

def warm():
    """Start loading a text reader in the background (its models take seconds to load on a slow machine)."""
    global _warm
    with _warm_lock:
        if _warm is not None: return
        from concurrent.futures import Future
        f = _warm = Future()
    def run():
        try: f.set_result(_new_engine())
        except BaseException as ex: f.set_exception(ex)
    threading.Thread(target=run, daemon=True).start()

def engine():
    """The text reader, one per thread (two readings can run side by side; each keeps its own)."""
    global _warm
    e = getattr(_local, 'engine', None)
    if e is None:
        with _warm_lock:
            f, _warm = _warm, (False if _warm is not None else None)    # (taken: later threads load their own)
        if f:
            try: e = f.result()
            except Exception: e = None
        if e is None: e = _new_engine()
        _local.engine = e
    return e

def norm(t):
    t = re.sub(r'[^A-Z0-9/&.()\'" -]', '', t.upper().replace('$', '&')).strip()
    # an O among digits is a zero ('22OV 4OA' -> '220V 40A')
    return re.sub(r"\b(?=[0-9O]*[0-9])[0-9O]+[A-Z]?\b", lambda m: m.group().replace('O', '0'), t)

_ROT = {0: None, 90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}

def _unrotate_pts(b, rot, shape_before):
    """Map pixel coords in an image rotated by `rot` back to the image before rotation."""
    H, W = shape_before
    if rot is None: return b
    if rot == cv2.ROTATE_90_COUNTERCLOCKWISE: return np.c_[W - 1 - b[:, 1], b[:, 0]]
    if rot == cv2.ROTATE_90_CLOCKWISE: return np.c_[b[:, 1], H - 1 - b[:, 0]]
    if rot == cv2.ROTATE_180: return np.c_[W - 1 - b[:, 0], H - 1 - b[:, 1]]

def _find_text(e, im):
    """Where there is text in a grey picture: the picture at reading size, the boxes found in it, and the scale back.
    The reader's own steps (RapidOCR 1.4.4), done on the one grey channel instead of three alike."""
    from rapidocr_onnxruntime.utils import reduce_max_side, increase_min_side
    rh = rw = 1.0; det = e.text_det
    if max(im.shape) > e.max_side_len: im, rh, rw = reduce_max_side(im, e.max_side_len)
    if min(im.shape) < e.min_side_len: im, rh, rw = increase_min_side(im, e.min_side_len)
    top = 0; h, w = im.shape
    if h <= e.min_height or (e.width_height_ratio != -1 and w / h > e.width_height_ratio):
        top = e._get_padding_h(h, w); im = cv2.copyMakeBorder(im, top, top, 0, 0, cv2.BORDER_CONSTANT, value=0)
    op = det.get_preprocess(max(im.shape)); small = op.resize(im)
    if small is None: return im, [], rh, rw, top
    shade = ((np.arange(256, dtype='float32') * op.scale - op.mean[0]) / op.std[0]).astype(np.float32)
    x = shade[small]
    found, _ = det.postprocess_op(det.infer(np.broadcast_to(x, (1, 3) + x.shape).copy())[0], im.shape)
    found = det.filter_tag_det_res(found, im.shape)
    return im, (e.sorted_boxes(found) if found is not None and len(found) else []), rh, rw, top

def _read_image(im, wanted=lambda box: True):
    """Read a grey picture: [(box, text, score)]. Only the boxes wanted are read (finding them is one step, reading
    each the other)."""
    e = engine(); H, W = im.shape
    try: import rapidocr_onnxruntime.utils as u; ours = hasattr(u, 'reduce_max_side') and hasattr(e, 'text_rec')
    except ImportError: ours = False
    if not ours:               # another version of the reader (a computer not on requirements.txt): its own way, slower
        res, _ = e(cv2.cvtColor(im, cv2.COLOR_GRAY2BGR), use_cls=False)
        return [(np.array(b, np.float32), t, float(s)) for b, t, s in (res or []) if wanted(np.array(b, np.float32))]
    im, found, rh, rw, top = _find_text(e, im)
    if not len(found): return []
    b = np.array(found, np.float32); b[:, :, 1] -= top; b[:, :, 0] *= rw; b[:, :, 1] *= rh
    b = np.where(b < 0, 0, b); b[..., 0] = np.minimum(b[..., 0], W); b[..., 1] = np.minimum(b[..., 1], H)
    ks = [k for k in range(len(found)) if wanted(b[k])]
    if not ks: return []
    got = _read_boxes(e, e.get_crop_img_list(cv2.cvtColor(im, cv2.COLOR_GRAY2BGR), found), ks)
    return [(b[k], got[k][0], float(got[k][1])) for k in ks if float(got[k][1]) >= e.text_score]

def _read_boxes(e, crops, ks):
    """Read the boxes ks. The reader takes boxes six at a time, all padded to the longest, and the padding can change a
    letter: each is padded as if every box were read, so what is left out never changes what is read."""
    rec = e.text_rec; C, H, W = rec.rec_image_shape[:3]; n = rec.rec_batch_num; out = {}; ks = set(ks)
    ratio = [c.shape[1] / float(c.shape[0]) for c in crops]
    order = np.argsort(np.array(ratio))
    for i in range(0, len(order), n):
        six = [int(j) for j in order[i:i + n]]; mine = [j for j in six if j in ks]
        if not mine: continue
        widest = max([W / H] + [crops[j].shape[1] * 1.0 / crops[j].shape[0] for j in six])
        x = np.stack([rec.resize_norm_img(crops[j], widest) for j in mine]).astype(np.float32)
        res = rec.postprocess_op(rec.session(x)[0], False, wh_ratio_list=[ratio[j] for j in mine], max_wh_ratio=widest)
        out.update(zip(mine, res))
    return out

TILE, PAD = 512, 128      # points: page-fixed reading tiles, and how far past its edges each tile reads

def _disp(x, y, rot):
    """Page point -> display orientation (up to a shift, which nothing here depends on)."""
    return {90: (-y, x), 180: (-x, -y), 270: (y, -x)}.get(rot % 360, (x, y))

def read_words(paths, region, page_rotation=0, scale=4, holes=False, turns=(0, 1)):
    """Read the text in region. The text finder is sensitive to the image's edges and size, so the
    same word could read differently (or not at all) depending on how the plan box was drawn. So the
    sheet is read in fixed tiles measured from the page origin: away from the box's edges a word's
    reading doesn't depend on the box."""
    return merge_same_line(_read_tiles(paths, region, page_rotation, scale, 0, holes, turns))

def _read_tiles(paths, region, page_rotation, scale, shift, holes=False, turns=(0, 1)):
    words = []
    for tx in range(int(math.floor((region[0] - shift) / TILE) * TILE + shift), int(math.ceil(region[2])), TILE):
        for ty in range(int(math.floor((region[1] - shift) / TILE) * TILE + shift), int(math.ceil(region[3])), TILE):
            rect = (tx - PAD, ty - PAD, tx + TILE + PAD, ty + TILE + PAD)
            tp = [p for p in paths if p['rect'].x1 >= rect[0] and p['rect'].x0 <= rect[2]
                  and p['rect'].y1 >= rect[1] and p['rect'].y0 <= rect[3]]
            mine = lambda x, y: tx <= x < tx + TILE and ty <= y < ty + TILE and region[0] <= x <= region[2] and region[1] <= y <= region[3]
            # (nothing the size of a letter in the tile itself: no word has its middle there)
            if not any(max(p['rect'].width, p['rect'].height) <= 60 and p['rect'].x1 >= tx - 12 and p['rect'].x0 <= tx + TILE + 12
                       and p['rect'].y1 >= ty - 12 and p['rect'].y0 <= ty + TILE + 12 for p in tp): continue
            words += _read_area(tp, rect, page_rotation, scale, holes, turns, mine)
    return words

def _overlap(a, b):
    """Intersection over the smaller box."""
    iw = min(a[2], b[2]) - max(a[0], b[0]); ih = min(a[3], b[3]) - max(a[1], b[1])
    if iw <= 0 or ih <= 0: return 0.0
    return iw * ih / max(1e-6, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))

def _read_area(paths, region, page_rotation, scale, holes=False, turns=(0, 1), mine=None, least=0.0):
    """mine(x, y): only the words with their middle there (page points). least: and at least this tall."""
    W, H = round((region[2] - region[0]) * scale), round((region[3] - region[1]) * scale)
    native = 255 - raster(paths, region, scale, holes=holes)[:H, :W]
    r0 = _ROT.get(page_rotation % 360)
    disp = cv2.rotate(native, r0) if r0 is not None else native
    words = []
    # turns: 0 reads the horizontal text, 1 the vertical (reading bottom-to-top)
    for extra in [(None, cv2.ROTATE_90_CLOCKWISE)[t] for t in turns]:
        im = cv2.rotate(disp, extra) if extra is not None else disp
        # (we turn the picture ourselves; the reader's flip guesser only adds upside-down misreads)
        def place(box):
            d = _unrotate_pts(np.array(box, float), extra, disp.shape)      # display pixels
            ddb = (d[:, 0].min(), d[:, 1].min(), d[:, 0].max(), d[:, 1].max())
            vert = (ddb[3] - ddb[1]) > (ddb[2] - ddb[0])
            n = _unrotate_pts(d, r0, native.shape)                           # native pixels
            xs = n[:, 0] / scale + region[0]; ys = n[:, 1] / scale + region[1]
            bb = (xs.min(), ys.min(), xs.max(), ys.max())
            return bb, vert, (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        def wanted(box):          # (the other way round: the other turn reads it)
            bb, vert, cx, cy = place(box)
            return (extra is None) != vert and (mine is None or mine(cx, cy)) and min(bb[2] - bb[0], bb[3] - bb[1]) >= least
        for box, t, sc in _read_image(im, wanted):
            bb, vert, cx, cy = place(box)
            q = np.array([_disp(x, y, page_rotation) for x, y in ((bb[0], bb[1]), (bb[2], bb[3]))])
            dbb = (q[:, 0].min(), q[:, 1].min(), q[:, 0].max(), q[:, 1].max())   # display points, page-fixed
            dup = [w for w in words if abs(cx - w['cx']) < 3 and abs(cy - w['cy']) < 3]
            if dup:
                if float(sc) > dup[0]['score']: words.remove(dup[0])
                else: continue
            words.append(dict(text=t.strip(), n=norm(t), bb=bb, dbb=dbb, cx=cx, cy=cy, score=float(sc),
                              size=min(dbb[2] - dbb[0], dbb[3] - dbb[1]), vert=vert))
    return words

def sideways(page, region):
    """The turn (90 or 270 degrees) that puts this page's words upright, when nearly all of them read sideways: a
    sheet saved on its side. 0: they read across, as usual, or there are too few to say."""
    from .vec import in_region, page_text
    typed = [t for t in page_text(page, region) if len(t['text']) >= 4]
    if len(typed) >= 12:
        up = sum(abs(t['dir'][1]) > 0.9 for t in typed)
        if up < 0.8 * len(typed): return 0
        return 90 if sum(t['dir'][1] for t in typed) < 0 else 270
    # drawn letters: letter-sized strokes that run together into words, longer across or longer up the page
    ls = [p for p in page.get_drawings() if 2 <= max(p['rect'].width, p['rect'].height) <= 14 and in_region(p, region)]
    im = cv2.dilate((raster(ls, region, 1.0) > 40).astype(np.uint8), np.ones((3, 3), np.uint8))
    st = cv2.connectedComponentsWithStats(im, connectivity=8)[2][1:]; w, h = st[:, 2] - 2, st[:, 3] - 2
    across = (w >= 25) & (h >= 5) & (h <= 16) & (w >= 2.2 * h); up = (h >= 25) & (w >= 5) & (w <= 16) & (h >= 2.2 * w)
    if up.sum() < 12 or h[up].sum() < 4 * w[across].sum(): return 0
    # which way up: the longest few, read both ways
    score = {90: 0.0, 270: 0.0}
    for x, y, bw, bh, _ in st[up][np.argsort(-h[up])[:8]]:
        b = (region[0] + x - 10, region[1] + y - 10, region[0] + x + bw + 10, region[1] + y + bh + 10)
        near = [p for p in ls if in_region(p, b)]
        for t in score:
            score[t] += sum(q['score'] * len(q['n']) for q in _read_area(near, b, t, 4, turns=(0,)) if len(q['n']) >= 3 and q['score'] >= 0.6)
    t = max(score, key=score.get)
    return t if score[t] > 1.5 * score[360 - t] and score[t] >= 12 else 0

def typed_words(lines, page_rotation=0):
    """Typed PDF text as words, the same shape the text reader gives (exact, so no reading needed)."""
    out = []
    for l in lines:
        if not norm(l['text']): continue
        bb = l['bbox']
        q = np.array([_disp(x, y, page_rotation) for x, y in ((bb[0], bb[1]), (bb[2], bb[3]))])
        dbb = (q[:, 0].min(), q[:, 1].min(), q[:, 0].max(), q[:, 1].max())
        ddx, ddy = _disp(*l['dir'], page_rotation)
        out.append(dict(text=l['text'], n=norm(l['text']), bb=tuple(bb), dbb=dbb, cx=(bb[0] + bb[2]) / 2, cy=(bb[1] + bb[3]) / 2,
                        score=1.0, size=min(dbb[2] - dbb[0], dbb[3] - dbb[1]), vert=abs(ddy) > abs(ddx), typed=True,
                        fsize=l.get('size', 0)))
    return out

def _union(a, b):
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))

def _absorb(a, b):
    a['bb'] = _union(a['bb'], b['bb']); a['dbb'] = _union(a['dbb'], b['dbb'])
    a['cx'] = (a['bb'][0] + a['bb'][2]) / 2; a['cy'] = (a['bb'][1] + a['bb'][3]) / 2
    a['score'] = min(a['score'], b['score'])

def _axes(w):
    """(along-reading interval, across interval) in display coords; vertical text reads upward."""
    x0, y0, x1, y1 = w['dbb']
    return ((-y1, -y0), (x0, x1)) if w['vert'] else ((x0, x1), (y0, y1))

def merge_same_line(words, zoom=1.0, gap_max=6, size_tol=3.5):
    gap_max *= zoom; size_tol *= zoom       # (zoom: how much bigger than usual the sheet is being read)
    changed = True
    while changed:
        changed = False
        for a in words:
            for b in words:
                if a is b or a['vert'] != b['vert']: continue
                (aa, ap), (ba, bp) = _axes(a), _axes(b)
                ov = min(ap[1], bp[1]) - max(ap[0], bp[0]); perp = min(ap[1] - ap[0], bp[1] - bp[0])
                if aa[0] > ba[0]: continue          # a must come first along the line
                gap = ba[0] - aa[1]
                if ov > 0.6 * perp and -8 < gap < gap_max and abs(a['size'] - b['size']) < size_tol:
                    a['text'] = a['text'] + ' ' + b['text']; a['n'] = norm(a['text']); _absorb(a, b)
                    words.remove(b); changed = True; break
            if changed: break
    return words

def stack_lines(words, zoom=1.0):
    """Join stacked note lines (e.g. 'TO LIGHT' over 'ABV') into one multi-line note."""
    for w in words: w.setdefault('lines', [w['n']])
    merged = True
    while merged:
        merged = False
        for a in words:
            for b in words:
                if a is b or a['vert'] != b['vert']: continue
                (aa, ap), (ba, bp) = _axes(a), _axes(b)
                if ap[0] > bp[0]: continue          # a must be the upper line
                ov = min(aa[1], ba[1]) - max(aa[0], ba[0]); gap = bp[0] - ap[1]
                if ov > 5 * zoom and gap < 6 * zoom:
                    a['lines'] = a['lines'] + b['lines']; _absorb(a, b)
                    words.remove(b); merged = True; break
            if merged: break
    return words
