"""Learning from the review, checked before it counts.

A correction made in the review (a symbol's type changed, an unsure one marked Looks right, one placed by hand) used to
go straight into the builder: every later clean used it, good or bad, and the builder drifted (a picture of an S's tail
or an arrowhead learned as a switch found switches on every curve). Now a correction is only a suggestion. A
plan's drawing, once it has been worked on and saved in CAD, is the builder's record of right answers: each block the
app wrote carries a tag, so the finished DWG says which symbols stayed, went, changed type or were added. (An export
is not: plans are often exported to be fixed in CAD.) In the background, on the admin's computer (the one that writes
the builders), each suggestion is tried on those finished plans: the
builder with it against the builder without it. It goes into the builder only when it gets 2 or more finished plans,
from 2 or more people, more right and none less right. A builder keeps about 3 pictures of each symbol: past that, a
suggestion takes the place of its weakest picture, and only if that does better.

All of it lives in the team folder, under Learning/<builder>/:
  suggest/<id>.json      a suggestion (the picture, who, when, the finished plans it has been tried on)
  finished/<key>.pdf     the one page of an exported plan, and <key>.json: its box, how it was cleaned, what was on it,
                         and 'final': what is on it in the finished DWG (without it, it proves nothing yet)
  checked/<key>-<v>.json what the builder version <v> found on a finished plan (so it's cleaned once per version)
  ready/                 passed the check while LIVE is off: checked again, then kept, once it's on
  kept/, turned_down/    suggestions decided
  before/                the builder as it was before each one kept
"""
from __future__ import annotations
import copy, getpass, hashlib, json, math, os, time
from dataclasses import asdict
from pathlib import Path

from .profile import Profile, SymbolExample, safe_name, config_dir

LIVE = False          # False: collect and check, but change no builder (what would be kept waits in ready/)
PER_SYMBOL = 3        # about this many pictures of each symbol
NEED_PLANS = 2        # a suggestion is kept when it helps on this many finished plans,
NEED_PEOPLE = 2       # from this many people, and makes none worse
NEAR = 4.0            # page points: a symbol found this close to one on the finished plan is that one
PLAN_KINDS = ('Electrical plan', 'Option')


def who():
    try: return getpass.getuser() or 'someone'
    except Exception: return 'someone'


def learning_dir(team_dir, builder):
    base = Path(team_dir) if team_dir else config_dir()
    d = base / 'Learning' / safe_name(builder)
    for sub in ('suggest', 'finished', 'checked', 'ready', 'kept', 'turned_down', 'before'): (d / sub).mkdir(parents=True, exist_ok=True)
    return d


def _write_json(path, d):
    tmp = Path(str(path) + '.tmp'); tmp.write_text(json.dumps(d, indent=1)); tmp.replace(path)


# ---------- what people do in the app
def suggest(team_dir, builder, ex: SymbolExample, source=None):
    """A correction from the review: kept as a suggestion until the finished plans say it helps."""
    d = learning_dir(team_dir, builder)
    e = asdict(ex); e['learned'] = True
    _write_json(d / 'suggest' / f'{ex.id}.json', dict(example=e, who=who(), when=time.time(), source=source or [], tried={}))
    return ex.id


def area_key(item, pdf_path=None):
    return hashlib.sha1(f'{Path(pdf_path or item.file).name}|{item.page}|{[round(v, 1) for v in item.region]}'.encode()).hexdigest()[:16]


def tag(item, result):
    """Before the drawing is written: every symbol says which one it is."""
    if item.kind != 'pdf' or item.area_type not in PLAN_KINDS: return
    k = area_key(item)
    for i, s in enumerate(result.symbols): s.tag = f'{k}|{i}'


def record_finished(team_dir, builder, item, result, pdf_path=None):
    """An area of an exported plan: its page, its box, how it was cleaned and the symbols on it. It proves nothing until
    its DWG has been finished in CAD (read_back). Exporting it again replaces it."""
    import pymupdf
    if item.kind != 'pdf' or item.area_type not in PLAN_KINDS: return None
    args = (result.stats or {}).get('clean_args')
    if not args or args.get('mode') not in ('plan', 'blank?'): return None
    syms = [[s.cls, *(map(float, s.src[:2]) if getattr(s, 'src', None) else (None, None)), float(s.x), float(s.y)] for s in result.symbols]
    xs = [x for _, q, _ in result.lines for x, _ in q]; ys = [y for _, q, _ in result.lines for _, y in q]
    if not xs or not syms: return None
    pdf_path = pdf_path or item.file
    key = area_key(item, pdf_path)
    d = learning_dir(team_dir, builder) / 'finished'
    src = pymupdf.open(pdf_path)
    # (two boxes on one sheet, or one sheet exported by two people, are one plan's worth of proof)
    sheet = hashlib.sha1(src[item.page].read_contents() or b'').hexdigest()[:16]
    one = pymupdf.open(); one.insert_pdf(src, from_page=item.page, to_page=item.page)
    tmp = d / f'{key}.pdf.tmp'; one.save(str(tmp), garbage=3, deflate=True); tmp.replace(d / f'{key}.pdf')
    _write_json(d / f'{key}.json', dict(region=list(item.region), args=args, symbols=syms, who=who(), when=time.time(),
                                        label=item.label, sheet=sheet, extent=[min(xs), min(ys), max(xs), max(ys)],
                                        sheet_map=(result.stats or {}).get('sheet_map')))
    return key


# ---------- the finished drawing, read back
LOOK_EVERY = 6 * 3600       # OneDrive is looked through this often,
LOOK_FOR = 180 * 86400      # for this long after an export
QUIET = 12 * 3600     # not touched for this long: done with it for now (changed again later, it's read again)
SAME = 24.0           # inches: a block nudged this little is still the same symbol
ROOM = 24.0           # inches around an area that still count as in it


def exports_file(): return config_dir() / 'exports.json'


def exported(dwg, builder, keys):
    """A drawing was just written, on this computer: look at it again once it has been changed in CAD."""
    f = exports_file()
    try: d = json.loads(f.read_text())
    except Exception: d = {}
    d[str(dwg)] = dict(builder=builder, keys=list(keys), wrote=os.stat(dwg).st_mtime, read=0)
    _write_json(f, d)


def final_symbols(doc, key, rec, block_of):
    """What is on an area in the finished drawing: [type(s), page x, page y, how near counts], or None when the drawing
    can't say (the area was deleted, exploded or redrawn). block_of: symbol type -> block name."""
    from collections import Counter
    from .dxfout import TAG_APP, block_offset
    from .result import sheet_mapper
    from .symbols import ORIENTED
    types = {}
    for c, b in block_of.items(): types.setdefault((b or '').upper(), []).append(c)
    refs = []
    for e in doc.modelspace().query('INSERT'):
        t = None
        if e.has_xdata(TAG_APP):
            try:
                k, i, *v = [x for c, x in e.get_xdata(TAG_APP) if c == 1000][0].split('|')
                if k == key: t = (int(i), *map(float, v))
            except Exception: pass
        refs.append((e, t))
    mine = [(e, t) for e, t in refs if t]
    if not mine: return None
    # the whole area moved on the sheet: the move most of its blocks share
    (sx, sy), _ = Counter((round(e.dxf.insert.x - t[1], 1), round(e.dxf.insert.y - t[2], 1)) for e, t in mine).most_common(1)[0]
    syms = rec['symbols']
    ax, ay = Counter((round(t[3] - syms[t[0]][3], 2), round(t[4] - syms[t[0]][4], 2)) for _, t in mine if t[0] < len(syms)).most_common(1)[0][0]
    here = lambda x, y: (x - sx - ax, y - sy - ay)                      # drawing -> the area's own inches
    if rec.get('sheet_map'): to_page = sheet_mapper(rec['sheet_map']); K = rec['sheet_map'][8]
    else:
        K = rec['args']['inches_per_pt']; r = rec['region']; to_page = lambda X, Y: (X / K + r[0], -Y / K + r[1])
    per_pt = math.dist(to_page(0, 0), to_page(1, 0))                    # page points per inch
    x0, y0, x1, y1 = rec['extent']
    def kind(e):
        return types.get(e.dxf.name.upper(), [])
    def centre(e, c):
        """A block sits on the wall; what was drawn on the sheet is its symbol's middle."""
        x, y = e.dxf.insert.x, e.dxf.insert.y
        blk = doc.blocks.get(e.dxf.name)
        if c in ORIENTED and blk is not None:
            off = block_offset(blk); a = math.radians(e.dxf.get('rotation', 0.0) + 90.0); x += off * math.cos(a); y += off * math.sin(a)
        return here(x, y)
    out = []; used = set(); kept = 0
    for i in range(len(syms)):
        c, px, py = syms[i][:3]
        if px is None: continue
        near = [(math.hypot(e.dxf.insert.x - sx - t[1], e.dxf.insert.y - sy - t[2]), n, e) for n, (e, t) in enumerate(refs) if t and t[0] == i]
        near = [q for q in near if q[0] <= SAME]
        if not near: continue                                          # deleted, or dragged somewhere else (added there)
        _, n, e = min(near, key=lambda q: q[:2]); used.add(n); kept += 1
        ks = kind(e)
        # (a dynamic block that was stretched has a made-up name, *U12: still what it was)
        out.append([c if c in ks or not ks else '|'.join(ks), px, py, NEAR])
    if kept < 0.5 * sum(1 for s in syms if s[1] is not None): return None
    for n, (e, t) in enumerate(refs):
        if n in used: continue
        ks = kind(e) or ([syms[t[0]][0]] if t and t[0] < len(syms) else [])
        if not ks: continue
        X, Y = centre(e, ks[0])
        if not (x0 - ROOM <= X <= x1 + ROOM and y0 - ROOM <= Y <= y1 + ROOM): continue
        px, py = to_page(X, Y)
        out.append(['|'.join(ks), px, py, max(NEAR, 10.0 * per_pt)])    # (put in by eye: a looser fit)
    return out


def synced_folders(team_dir=None):
    """The OneDrive folders on this computer (finished drawings are filed there)."""
    home = Path.home()
    roots = [Path(os.environ[k]) for k in ('OneDriveCommercial', 'OneDrive', 'OneDriveConsumer') if os.environ.get(k)]
    roots += list(home.glob('OneDrive*')) + list((home / 'Library' / 'CloudStorage').glob('OneDrive*'))
    if team_dir:                                                       # (the one the team folder is in, wherever that is)
        up = [q for q in Path(team_dir).parents if q.name.lower().startswith('onedrive')]
        roots += up[-1:]
    out = []
    for r in roots:
        try: r = r.resolve()
        except OSError: continue
        if r.is_dir() and not any(r == q or q in r.parents for q in out): out = [q for q in out if r not in q.parents] + [r]
    return out


def drawings_in(roots):
    """Every drawing filed there: [(name without its ending, path, last saved)]. Names and dates only: nothing is
    opened, so a file kept online isn't downloaded."""
    out = []
    for r in roots:
        for d, subs, files in os.walk(r):
            subs[:] = [x for x in subs if not x.startswith('.')]
            for n in files:
                if n.lower().endswith(('.dwg', '.dxf')) and not n.startswith('.'):
                    q = os.path.join(d, n)
                    try: out.append((os.path.splitext(n)[0].lower(), q, os.stat(q).st_mtime))
                    except OSError: pass
    return out


def read_back(team_dir, block_of, oda_path='', log=lambda m: None, now=None, roots=None):
    """This computer's exported drawings that have been changed in CAD since, and left alone for a while: what's on them
    now is the right answer. Looked for where it was saved, and by its name (or its name with something added) in
    OneDrive; the tags on its blocks show it's the one. Drawings are only read."""
    from . import dwgin, oda
    f = exports_file()
    try: d = json.loads(f.read_text())
    except Exception: return 0
    now = now or time.time(); done = 0; filed = None
    for path, x in list(d.items()):
        try:
            seen = dict(x.get('seen') or {})                                 # drawings looked into: path -> when it was last saved
            new = lambda q, m: m > x['wrote'] + 5 and m != seen.get(q) and now - m >= QUIET
            cands = []
            for q in {path, x.get('at') or path}:
                try: cands.append((q, os.stat(q).st_mtime))
                except OSError: pass
            look = now - x.get('looked', 0) >= LOOK_EVERY and now - x['wrote'] <= LOOK_FOR
            if look:
                if filed is None: filed = drawings_in(synced_folders(team_dir) if roots is None else roots)
                stem = Path(path).stem.lower()
                cands += [(q, m) for n, q, m in filed if n.startswith(stem) and q not in {c[0] for c in cands}]
            got_at = None; read = 0
            for q, m in sorted((c for c in cands if new(*c)), key=lambda c: -c[1]):       # the latest first
                if m <= x.get('read', 0): break                        # (an older copy than the one already read)
                try: doc = dwgin.open_drawing(oda.to_dxf(q, oda.find_converter(oda_path)))
                except Exception as e: log(f'could not read {Path(q).name}: {e}'); continue
                seen[q] = m; fin = learning_dir(team_dir, x['builder']) / 'finished'; n = 0
                for k in x['keys']:
                    rf = fin / f'{k}.json'
                    if not rf.exists(): continue
                    rec = json.loads(rf.read_text()); got = final_symbols(doc, k, rec, block_of)
                    if got is None: continue
                    rec['final'] = got; rec['when'] = m; _write_json(rf, rec); n += 1
                if n: got_at = q; read = m; done += n; break
                log(f'{Path(q).name}: not this plan')
            if look or seen != (x.get('seen') or {}) or got_at:
                try: cur = json.loads(f.read_text())                   # (another export may have been added meanwhile)
                except Exception: cur = d
                if path in cur and cur[path]['wrote'] == x['wrote']:
                    c = cur[path]; c['seen'] = seen
                    if look: c['looked'] = now
                    if got_at: c['at'] = got_at; c['read'] = read
                    _write_json(f, cur)
        except Exception as e: log(f'could not look for {Path(path).name}: {e}')
    return done


# ---------- the check
def errors(found, truth, near=NEAR):
    """How far a clean is from the finished plan: symbols it put where there were none, plus ones it missed
    (or got the wrong type), matched closest first."""
    lim = lambda b: b[3] if len(b) > 3 else near
    pairs = sorted((math.hypot(a[1] - b[1], a[2] - b[2]), i, j) for i, a in enumerate(found) for j, b in enumerate(truth)
                   if a[0] in b[0].split('|') and math.hypot(a[1] - b[1], a[2] - b[2]) <= lim(b))
    ui, uj = set(), set()
    for dd, i, j in pairs:
        if i not in ui and j not in uj: ui.add(i); uj.add(j)
    return (len(found) - len(ui)) + (len(truth) - len(uj))


def version(profile):
    """A builder's pictures and settings, as one short id (what was found is kept per version)."""
    d = asdict(profile); d.pop('turns', None)
    return hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()[:12]


def clean_finished(rec_dir, key, profile):
    """Clean a finished plan's area again with this builder, as the app cleaned it: the symbols found."""
    import queue
    from .jobs import _clean_pdf_worker
    rec = json.loads((rec_dir / f'{key}.json').read_text())
    prof = copy.deepcopy(profile)
    prof.inches_per_pt = rec['args']['inches_per_pt']; prof.print_factor = rec['args'].get('print_factor', 1.0)
    q = queue.Queue()
    _clean_pdf_worker(str(rec_dir / f'{key}.pdf'), 0, tuple(rec['region']), prof, q, mode=rec['args']['mode'])
    while True:
        k, v = q.get()
        if k != 'progress': break
    if k != 'done': raise RuntimeError(str(v)[-300:])
    return [(s.cls, float(s.src[0]), float(s.src[1])) for s in v.symbols if getattr(s, 'src', None)]


def _found(d, key, profile, ver=None):
    ver = ver or version(profile)
    f = d / 'checked' / f'{key}-{ver}.json'
    if f.exists():
        try: return [tuple(x) for x in json.loads(f.read_text())]
        except Exception: pass
    got = clean_finished(d / 'finished', key, profile)
    _write_json(f, got)
    return got


def finished(d):
    out = {}
    for f in (d / 'finished').glob('*.json'):
        try:
            r = json.loads(f.read_text())
            if r.get('final') is not None and (d / 'finished' / f'{f.stem}.pdf').exists(): out[f.stem] = r
        except Exception: pass
    return out


def with_suggestion(profile, ex: SymbolExample):
    """The builder with the suggestion in: added, or in place of its weakest picture of that symbol when it has
    enough already. None: it knows one just like it, or has as many taught pictures of it as it keeps (a taught
    picture stays)."""
    from .detect import look_alike, _alike, distinct
    p = copy.deepcopy(profile)
    same = [e for e in p.symbols if e.cls == ex.cls]
    if len(distinct(same + [ex])) == len(distinct(same)): return None      # it knows one just like it
    if len(same) >= PER_SYMBOL:
        learned = [e for e in same if e.learned]
        if not learned: return None
        look_alike(same)                         # (works out how much each looks like a taught one)
        weakest = min(learned, key=lambda e: _alike.get(e.id, 0.0))
        p.symbols = [e for e in p.symbols if e.id != weakest.id]
    p.symbols.append(ex)
    return p


def check(team_dir, profile, builder, save_profile, log=lambda m: None, stop=lambda: False, people=NEED_PEOPLE):
    """Try each suggestion for one builder on its finished plans. save_profile(old, new) writes the builder (with a
    copy of the old one kept) and returns it as it is now. Returns what it decided: [(id, 'kept' | 'ready' | 'turned down' | 'waiting')]."""
    d = learning_dir(team_dir, builder)
    recs = finished(d)
    out = []
    if LIVE:
        for f in (d / 'ready').glob('*.json'): f.replace(d / 'suggest' / f.name)
    for f in sorted((d / 'suggest').glob('*.json'), key=lambda f: f.stat().st_mtime):
        if stop(): break
        try: s = json.loads(f.read_text())
        except Exception: continue
        ex = SymbolExample(**{k: v for k, v in s['example'].items() if k in SymbolExample.__dataclass_fields__})
        new = with_suggestion(profile, ex)
        if new is None:
            f.replace(d / 'turned_down' / f.name); out.append((ex.id, 'turned down')); continue
        base_v, new_v = version(profile), version(new)
        tried = s.get('tried') or {}
        better, worse, unsure = [], [], False
        for key, rec in recs.items():
            if stop(): break
            if key in tried and tried[key].get('v') == base_v and tried[key].get('when') == rec.get('when'):
                r = tried[key]
            else:
                truth = [tuple(t) for t in rec['final']]
                try:
                    a = errors(_found(d, key, profile, base_v), truth)
                    b = errors(_found(d, key, new, new_v), truth)
                except Exception as e:
                    log(f'could not check {key}: {e}'); unsure = True; continue
                r = tried[key] = dict(v=base_v, when=rec.get('when'), before=a, after=b)
                s['tried'] = tried; _write_json(f, s)
            if r['after'] > r['before']: worse.append(key)
            elif r['after'] < r['before']: better.append((rec.get('sheet') or key, rec.get('who', '')))
            if worse: break
        if stop() and not worse: break            # (not tried on them all: nothing decided)
        if worse:
            f.replace(d / 'turned_down' / f.name); out.append((ex.id, 'turned down')); log(f'{ex.cls} {ex.id}: worse on {worse[0]}')
        elif not unsure and len({b[0] for b in better}) >= NEED_PLANS and len({b[1] for b in better}) >= people:
            if not LIVE:
                f.replace(d / 'ready' / f.name); out.append((ex.id, 'ready')); log(f'{ex.cls} {ex.id}: would be kept'); continue
            profile = save_profile(profile, new)
            f.replace(d / 'kept' / f.name); out.append((ex.id, 'kept')); log(f'{ex.cls} {ex.id}: kept ({len(better)} plans better)')
        else:
            out.append((ex.id, 'waiting'))
    return out


def run(team_dir, profiles_dir, log=print, stop=lambda: False, changed=lambda name: None):
    """Check every builder's suggestions (the admin's computer, in the background)."""
    base = Path(team_dir) if team_dir else config_dir()
    root = base / 'Learning'
    if not root.is_dir(): return []
    done = []
    for bd in sorted(root.iterdir()):
        if stop(): break
        pf = Path(profiles_dir) / f'{bd.name}.json'
        if not bd.is_dir() or not pf.exists() or not any(f for sub in (('suggest', 'ready') if LIVE else ('suggest',)) for f in (bd / sub).glob('*.json')): continue
        profile = Profile.load(pf)
        def save(old, new, pf=pf, bd=bd):
            """Only the pictures it swapped: whatever was taught meanwhile stays."""
            (bd / 'before' / f'{time.strftime("%Y-%m-%d %H%M%S")}.json').write_text(pf.read_text())
            cur = Profile.load(pf); was = {e.id for e in old.symbols}; now = {e.id for e in new.symbols}
            cur.symbols = [e for e in cur.symbols if e.id not in was - now] + [e for e in new.symbols if e.id not in was]
            tmp = pf.with_name(pf.name + '.tmp'); cur.save(tmp); tmp.replace(pf); changed(bd.name)
            return cur
        done += [(bd.name,) + r for r in check(team_dir, profile, profile.name or bd.name, save, log, stop,
                                                  people=NEED_PEOPLE if team_dir else 1)]     # (on your own: only you)
    return done


def _only_one():
    """One check at a time on this computer, however many copies of the app are open (let go when it ends)."""
    f = open(config_dir() / 'learning.lock', 'a+')
    try:
        if os.name == 'nt':
            import msvcrt; f.seek(0); msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl; fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: f.close(); return None
    return f


def _worker(team_dir, profiles_dir, block_of, oda_path, admin, q):
    try:
        lock = _only_one()
        if lock is None: q.put(('done', [])); return
        try: os.nice(15)                         # in the background: the app's own cleans come first
        except Exception: pass
        parent = os.getppid()
        read_back(team_dir, block_of, oda_path, log=lambda m: q.put(('log', m)))    # (every computer: its own drawings)
        if not admin: q.put(('done', [])); return
        q.put(('done', run(team_dir, profiles_dir, log=lambda m: q.put(('log', m)), stop=lambda: os.getppid() != parent,
                           changed=lambda name: q.put(('changed', name)))))
    except Exception:
        import traceback; q.put(('failed', traceback.format_exc()))


class CheckJob:
    """Reading finished drawings back, and (admin) the check, in their own process. start(); poll() now and then."""
    def __init__(self, team_dir, profiles_dir, block_of=None, oda_path='', admin=True):
        import multiprocessing as mp
        self.ctx = mp.get_context('spawn'); self.q = self.ctx.Queue(); self.args = (str(team_dir or ''), str(profiles_dir), dict(block_of or {}), oda_path or '', admin)
        self.proc = None

    def start(self):
        self.proc = self.ctx.Process(target=_worker, args=(*self.args, self.q), daemon=True); self.proc.start()

    def poll(self):
        out = []
        try:
            while True: out.append(self.q.get_nowait())
        except Exception: pass
        return out

    def alive(self):
        return self.proc is not None and self.proc.is_alive()

    def cancel(self):
        if self.alive(): self.proc.terminate()
