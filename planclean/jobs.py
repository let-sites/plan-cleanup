"""Run a PDF cleanup in a separate process.

The cleanup is heavy (OCR, template matching, tens of thousands of paths). Running it in
its own process keeps the window responsive on every OS, avoids sharing a PyMuPDF
document between threads, and lets the user cancel it.
"""
from __future__ import annotations
import multiprocessing as mp
import queue, time, traceback


def looks_blank(page, region):
    """A floor plan with no electrical on it: its sheet is titled FLOOR PLAN, and nothing on it says ELECTRICAL
    (the title inside the box is read first, then the whole sheet's)."""
    import re, pymupdf
    try:
        inside = page.get_text('text', clip=pymupdf.Rect(*region)).upper()
        if re.search(r'ELECTRICAL|LIGHTING|POWER PLAN', inside): return False
        if re.search(r'FLOOR\s+PLAN', inside): return True
        whole = page.get_text('text').upper()
        return bool(re.search(r'FLOOR\s+PLAN', whole)) and not re.search(r'ELECTRICAL\s+PLAN|LIGHTING\s+PLAN', whole)
    except Exception:
        return False


def read_title(pdf_path, page_index, region):
    """The title under a drawing whose letters are drawn as lines (no typed text): the bottom of the box as you see
    it and a strip under it, read with OCR. Opens its own copy of the PDF, so it can run beside the window."""
    import pymupdf
    from planclean import ocr
    from planclean.vec import in_region
    page = pymupdf.open(pdf_path)[page_index]
    M = page.rotation_matrix
    d = pymupdf.Rect(region) * M; d.normalize()
    h = d.y1 - d.y0
    # titles sit at the top of the box or under the drawing: the top third, and the bottom third with a strip under it
    rs = []; drawings = page.get_drawings()
    for band in (pymupdf.Rect(d.x0, d.y0, d.x1, d.y0 + 0.33 * h),
                 pymupdf.Rect(d.x0, d.y0 + 0.67 * h, d.x1, min(d.y1 + max(0.2 * h, 60), page.rect.y1))):
        # read in pieces about 600 pt wide (one wide strip reads as nothing), overlapping so no word is cut
        x = band.x0
        while x < band.x1:
            piece = pymupdf.Rect(x, band.y0, min(x + 600, band.x1), band.y1) * page.derotation_matrix; piece.normalize()
            b = (piece.x0, piece.y0, piece.x1, piece.y1)
            ps = [p for p in drawings if in_region(p, b)]
            for w in (ocr._read_area(ps, b, page.rotation, 1.5) if ps else []):
                r = pymupdf.Rect(w['bb']) * M; r.normalize()
                if not any(abs(r.x0 - q.x0) < 4 and abs(r.y0 - q.y0) < 4 for _, q in rs): rs.append((w, r))
            x += 520
    if not rs: return ''
    import re
    # its lines of words, top to bottom
    rs.sort(key=lambda wr: (wr[1].y0 + wr[1].y1) / 2)
    lines = []
    for w, r in rs:
        c = (r.y0 + r.y1) / 2
        if lines and abs(c - lines[-1]['c']) < 0.6 * max(r.height, lines[-1]['h']):
            L = lines[-1]; L['w'].append((w, r)); L['h'] = max(L['h'], r.height)
        else: lines.append({'c': c, 'h': r.height, 'w': [(w, r)]})
    for L in lines: L['t'] = ' '.join(w['n'].upper() for w, r in sorted(L['w'], key=lambda wr: wr[1].x0))
    # the title: a line naming a drawing (ELEVATION, PLAN...), nearest the box's top or bottom edge
    named = [L for L in lines if re.search(r'EL[EA]?[VY]AT|[A-Z]EVAT[A-Z]?[O0][NM]\b|\bPLAN\b|ELECTR|LIGHTING|SECT[I1]', L['t'])] or lines
    L = min(named, key=lambda L: min(abs(L['c'] - d.y0), abs(L['c'] - d.y1)))
    i = lines.index(L)
    title = L['t'] + (' ' + lines[i + 1]['t'] if i + 1 < len(lines) and lines[i + 1]['c'] - L['c'] < 1.8 * L['h']
                      and lines[i + 1]['h'] >= 0.6 * L['h'] else '')
    # its SCALE line: the one nearest it
    sc = sorted((x for x in lines if 'SCALE' in x['t']), key=lambda x: abs(x['c'] - L['c']))
    return title + (' ' + sc[0]['t'] if sc and sc[0]['t'] not in title else '')


def kind_from_title(t):
    """What a drawn title says the area is: 'elevation', 'option', 'plan', 'blank', or '' when it can't tell."""
    import re
    if re.search(r'SECT[I1][O0]N', t) and not re.search(r'WALL\s*SECT', t): return 'section'
    if re.search(r'\bRCP\b|REFLECTED', t): return 'option' if re.search(r'\bOPT(\.|ION|IONAL)?\b', t) else 'plan'
    t = re.sub(r'EL[EA]?[VY]AT[O0]R', '', t)       # an elevator's plan isn't an elevation
    # (misreads too: the L of a drawn ELEVATION read as M or K, 'FRONTEMEVATON', C502-A)
    if re.search(r'EL[EA]?[VY]AT|ELEV\b|LEVATI[O0]N|[A-Z]EVAT[A-Z]?[O0][NM]\b', t): return 'elevation'
    if re.search(r'\bOPT(\.|ION|IONAL)?\b', t): return 'option'
    if re.search(r'ELECTR|LIGHTING|POWER', t): return 'plan'
    if re.search(r'FL(OO|O0|0O|00)R\s*PLAN|\bPLAN\b', t): return 'blank'
    return ''


def drawn_unlike(page, region, profile):
    """(how heavy its lines, how big its symbols) next to the sheets the builder was taught on; 1.0 = as usual."""
    from planclean import detect
    from planclean.hatch import near_pen, pen_weight
    from planclean.vec import in_region
    pl = [p for p in page.get_drawings() if in_region(p, region)]
    pens = pen_weight(profile.pen_roles, pl)
    if pens != 1.0:
        for p in pl:
            if p.get('width'): p['width'] = round(p['width'] / pens, 4)
    pen = near_pen(dict(profile.pen_roles))
    return pens, detect.symbol_scale([p for p in pl if pen(p) == 'electrical'], profile.symbols)


def _clean_pdf_worker(pdf_path, page_index, region, profile, q, mode='auto'):
    """mode: 'auto' (an elevation or a blank floor plan is recognised by its title), 'plan', 'blank', 'blank?' (titled a
    floor plan: blank unless switches, outlets and lights are on it) or 'elevation'."""
    try:
        from planclean import ocr
        ocr.warm()                               # the text reader loads while the sheet is opened and looked over
        import pymupdf
        from planclean.engine import clean_pdf
        from planclean import elevation
        page = pymupdf.open(pdf_path)[page_index]
        region0 = tuple(region)
        # how it was cleaned: the builder's finished plans are cleaned again the same way to check what it learns
        args = dict(inches_per_pt=profile.inches_per_pt, print_factor=float(getattr(profile, 'print_factor', 1.0) or 1.0))                  # on the sheet as it is (the title is read off that)
        f = float(getattr(profile, 'print_factor', 1.0) or 1.0)
        if abs(f - 1.0) <= 0.05: f = 1.0
        from planclean.vec import working_page
        w = working_page(pdf_path, page_index, f)
        Minv = None; sheet, taught = region, profile
        def work_on(w, f):
            """Read the sheet from this working page: same true-size drawing."""
            nonlocal page, region, profile, Minv, keep
            import copy as _copy
            page, M, keep = w; Minv = ~M
            r = pymupdf.Rect(sheet) * M; r.normalize(); region = tuple(r)
            profile = _copy.copy(taught); profile.inches_per_pt = taught.inches_per_pt / f
        keep = None
        if w is not None: work_on(w, f)          # turned upright and/or read at full size (a sheet printed small)
        turn = ocr.sideways(page, region)        # saved lying on its side: read the way its words read
        if turn: work_on(working_page(pdf_path, page_index, f, turn=turn), f)
        prog = lambda m: q.put(('progress', m))
        if mode == 'auto':
            prog('Is it a plan or an elevation?')
            e = elevation.looks_like_elevation(page, region)
            # its title can be at the top of the box, and the bottom a neighbour's title cut in half ('TION - UT'):
            # the title is read as Step 1 reads it (Clean clicked before Step 1 had read it)
            k = ''
            if not e:
                try: k = kind_from_title(read_title(pdf_path, page_index, region0)); e = k in ('elevation', 'section')
                except Exception: e = False
            mode = ('section' if k == 'section' else 'elevation') if e else 'blank?' if looks_blank(page, region) else 'plan'
        if mode in ('elevation', 'section'):
            res = elevation.clean_elevation(page, region, profile.inches_per_pt, progress=prog)
            title = ' '.join(' '.join(t.lines) for t in res.texts if t.kind == 'title').upper()
            if mode == 'section' or 'SECTION' in title:   # a building section: its level lines, note frames, bubbles and dimensions go too
                from planclean import sections
                prog('Taking off the section\'s notes'); sections.tidy(res); res.stats['section'] = True
        else:
            # 'blank?': its title says floor plan, but switches, outlets and lights on it make it an electrical plan
            blank = 'auto' if mode == 'blank?' else mode == 'blank'
            # drawn unlike the sheets the builder was taught on: lines plotted heavier or lighter, symbols smaller or
            # bigger. The sheet is read as if it were drawn the usual way (its true size stays right)
            prog('Finding symbols')
            pens, size = drawn_unlike(page, region, taught)
            if pens != 1.0 or size != 1.0:
                work_on(working_page(pdf_path, page_index, f / size, pens, turn), f / size)
                profile.room_text_min_size = taught.room_text_min_size / size; profile.zoom = 1 / size
            res = clean_pdf(page, region, profile, progress=prog, blank=blank); res.stats['kind'] = 'plan'
            if size != 1.0: res.stats['symbol_size'] = round(size, 3)
            if pens != 1.0: res.stats['pen_weight'] = pens
        if Minv is not None:                     # where things came from, back in the sheet's own points
            for s in res.symbols:
                if getattr(s, "src", None): o = pymupdf.Point(*s.src[:2]) * Minv; s.src = (o.x, o.y)
            res.stats['sheet_map'] = (Minv.a, Minv.b, Minv.c, Minv.d, Minv.e, Minv.f, region[0], region[1], profile.inches_per_pt)
        res.to_page = None                      # functions can't cross processes
        res.stats['clean_args'] = dict(args, mode=mode)
        # what the app itself found, so what a person fixed in the review can be told from what nobody looked at
        res.stats['found'] = [(s.cls, *map(float, s.src[:2]), bool(s.review)) for s in res.symbols if getattr(s, 'src', None)]
        q.put(('done', res))
    except Exception:
        q.put(('failed', traceback.format_exc()))


def attach_to_page(res, profile, region):
    if res.stats.get('sheet_map'):
        from planclean.result import sheet_mapper
        res.to_page = sheet_mapper(res.stats['sheet_map']); return res
    K, x0, y0 = profile.inches_per_pt, region[0], region[1]
    res.to_page = lambda X, Y: (X / K + x0, -Y / K + y0)
    return res


class CleanJob:
    """Start with start(); call poll() regularly. poll() returns a list of (kind, payload)."""
    def __init__(self, pdf_path, page_index, region, profile, mode='auto'):
        self.args = (pdf_path, page_index, tuple(region), profile); self.mode = mode
        self.ctx = mp.get_context('spawn')
        self.q = self.ctx.Queue()
        self.proc = None
        self.t0 = None
        self.finished = False

    def start(self):
        self.proc = self.ctx.Process(target=_clean_pdf_worker, args=(*self.args, self.q, self.mode), daemon=True)
        self.proc.start(); self.t0 = time.time()

    def elapsed(self):
        return time.time() - self.t0 if self.t0 else 0.0

    def poll(self):
        out = []
        while True:
            try: msg = self.q.get_nowait()
            except queue.Empty: break
            out.append(msg)
            if msg[0] in ('done', 'failed'): self.finished = True
        if not self.finished and self.proc is not None and not self.proc.is_alive():
            # the worker died without reporting (crash, out of memory)
            try: msg = self.q.get(timeout=0.5); out.append(msg); self.finished = msg[0] in ('done', 'failed')
            except queue.Empty: pass
            if not self.finished:
                self.finished = True
                out.append(('failed', f'The cleanup stopped unexpectedly (exit code {self.proc.exitcode}).'))
        return out

    def cancel(self):
        if self.proc is not None and self.proc.is_alive():
            self.proc.terminate(); self.proc.join(2)
        self.finished = True


def _ping(q):
    q.put('pong')


def selftest_process():
    """True if a cleanup process can start (checks the packaged app's multiprocessing setup)."""
    ctx = mp.get_context('spawn'); q = ctx.Queue()
    p = ctx.Process(target=_ping, args=(q,)); p.start()
    try: ok = q.get(timeout=60) == 'pong'
    except queue.Empty: ok = False
    p.join(10)
    return ok
