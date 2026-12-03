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
    band = pymupdf.Rect(d.x0, d.y0 + 0.7 * h, d.x1, min(d.y1 + max(0.2 * h, 60), page.rect.y1)) * page.derotation_matrix
    band.normalize(); b = (band.x0, band.y0, band.x1, band.y1)
    ps = [p for p in page.get_drawings() if in_region(p, b)]
    if not ps: return ''
    ws = ocr._read_area(ps, b, page.rotation, 1.5)
    if not ws: return ''
    # the title: the biggest letters, on the line nearest the box's bottom edge (others below belong to other drawings)
    def disp(w):
        r = pymupdf.Rect(w['bb']) * M; r.normalize(); return r
    rs = [(w, disp(w)) for w in ws]
    big = max(r.height for _, r in rs)
    tall = [(w, r) for w, r in rs if r.height >= 0.7 * big]
    line = min(tall, key=lambda wr: abs((wr[1].y0 + wr[1].y1) / 2 - d.y1))[1]
    mid = (line.y0 + line.y1) / 2
    near = [(w, r) for w, r in rs if abs((r.y0 + r.y1) / 2 - mid) < 1.6 * big]     # its line and the one under it
    title = ' '.join(w['n'].upper() for w, r in sorted(near, key=lambda wr: (round(wr[1].y0 / big), wr[1].x0)))
    # its SCALE line can be smaller and a little further off: taken from anywhere in the strip
    sc = [w['n'].upper() for w, r in sorted(rs, key=lambda wr: abs((wr[1].y0 + wr[1].y1) / 2 - mid)) if 'SCALE' in w['n'].upper()]
    return title + (' ' + sc[0] if sc and sc[0] not in title else '')


def kind_from_title(t):
    """What a drawn title says the area is: 'elevation', 'option', 'plan', 'blank', or '' when it can't tell."""
    import re
    if re.search(r'ELEVAT|ELEV\b|LEVATI[O0]N', t): return 'elevation'
    if re.search(r'\bOPT(\.|ION|IONAL)?\b', t): return 'option'
    if re.search(r'ELECTR|LIGHTING|POWER', t): return 'plan'
    if re.search(r'FL(OO|O0|0O|00)R\s*PLAN|\bPLAN\b', t): return 'blank'
    return ''


def _clean_pdf_worker(pdf_path, page_index, region, profile, q, mode='auto'):
    """mode: 'auto' (an elevation or a blank floor plan is recognised by its title), 'plan', 'blank' or 'elevation'."""
    try:
        import pymupdf
        from planclean.engine import clean_pdf
        from planclean import elevation
        page = pymupdf.open(pdf_path)[page_index]
        prog = lambda m: q.put(('progress', m))
        if mode == 'auto':
            prog('Is it a plan or an elevation?')
            mode = 'elevation' if elevation.looks_like_elevation(page, region) else 'blank' if looks_blank(page, region) else 'plan'
        if mode == 'elevation':
            res = elevation.clean_elevation(page, region, profile.inches_per_pt, progress=prog)
        else:
            res = clean_pdf(page, region, profile, progress=prog, blank=(mode == 'blank')); res.stats['kind'] = 'plan'; res.stats['blank'] = mode == 'blank'
        res.to_page = None                      # functions can't cross processes
        q.put(('done', res))
    except Exception:
        q.put(('failed', traceback.format_exc()))


def attach_to_page(res, profile, region):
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
