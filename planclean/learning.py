"""Learning from the review, checked before it counts.

A correction made in the review (a symbol's type changed, an unsure one marked Looks right, one placed by hand) used to
go straight into the builder: every later clean used it, good or bad, and the builder drifted (a picture of an S's tail
or an arrowhead learned as a switch found switches on every curve). Now a correction is only a suggestion.

When a plan is exported, what people fixed on it in the review is kept as the builder's record of right answers: only
the spots someone added, deleted, changed or marked Looks right. Everything else on it counts as not known, never as
right (plans are often exported to be fixed in CAD; the office's drawings themselves are never read). In the background,
on the admin's computer (the one that writes the builders), each suggestion is tried on those plans: the builder with it
against the builder without it. It goes into the builder only when it gets fixed spots right on 2 or more sheets, from 2
or more people, undoes none, and changes little that nobody looked at. A builder keeps about 3 pictures of each symbol:
past that, a suggestion takes the place of its weakest picture.

All of it lives in the team folder, under Learning/<builder>/:
  suggest/<id>.json      a suggestion (the picture, who, when, the plans it has been tried on)
  finished/<key>.pdf     the one page of an exported plan, and <key>.json: its box, how it was cleaned, what was fixed
  checked/<key>-<v>.json what the builder version <v> found on that plan (so it's cleaned once per version)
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
NEAR = 4.0            # page points: a symbol found this close to a spot is the one there
UNKNOWN = 3           # it may change this many spots nobody looked at (or as many as it fixes): more, and it waits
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
    """A correction from the review: kept as a suggestion until the plans people fixed say it helps."""
    d = learning_dir(team_dir, builder)
    for f in (d / 'suggest').glob('*.json'):       # the same spot corrected again: the newer picture
        try: o = json.loads(f.read_text(encoding='utf-8')); at = o.get('source') or []
        except Exception: continue
        if source and len(at) == len(source) == 4 and at[:2] == list(source[:2]) and o['example'].get('cls') == ex.cls \
                and abs(at[2] - source[2]) < 4 and abs(at[3] - source[3]) < 4: f.unlink(missing_ok=True)
    e = asdict(ex); e['learned'] = True
    _write_json(d / 'suggest' / f'{ex.id}.json', dict(example=e, who=who(), when=time.time(), source=source or [], tried={}))
    return ex.id


def fixes(result):
    """What a person fixed in the review: ('is', type, x, y) or ('not', type, x, y), page points. A spot nobody touched
    isn't in it."""
    left = {}
    for s in result.symbols:
        if getattr(s, 'src', None): left.setdefault((round(s.src[0], 2), round(s.src[1], 2)), []).append(s)
    out = []
    for cls, x, y, unsure in (result.stats or {}).get('found') or []:
        here = left.get((round(x, 2), round(y, 2))) or []
        s = next((q for q in here if q.cls == cls), here[0] if here else None)
        if s is None: out.append(['not', cls, x, y]); continue
        here.remove(s)
        if s.cls == 'remove': out.append(['not', cls, x, y])
        elif s.cls != cls: out.append(['not', cls, x, y]); out.append(['is', s.cls, x, y])
        elif unsure and not s.review: out.append(['is', cls, x, y])
    for ss in left.values():
        out += [['is', s.cls, float(s.src[0]), float(s.src[1])] for s in ss if getattr(s, 'added', False) and s.cls != 'remove']
    return out


def record_finished(team_dir, builder, item, result, pdf_path=None):
    """An area of an exported plan: its page, its box, how it was cleaned and what was fixed on it. Exporting it again
    replaces it."""
    import pymupdf
    if item.kind != 'pdf' or item.area_type not in PLAN_KINDS: return None
    args = (result.stats or {}).get('clean_args')
    if not args or args.get('mode') not in ('plan', 'blank?') or 'found' not in result.stats: return None
    pdf_path = pdf_path or item.file
    key = hashlib.sha1(f'{Path(pdf_path).name}|{item.page}|{[round(v, 1) for v in item.region]}'.encode()).hexdigest()[:16]
    d = learning_dir(team_dir, builder) / 'finished'
    src = pymupdf.open(pdf_path)
    # (two boxes on one sheet, or one sheet exported by two people, are one plan's worth of proof)
    sheet = hashlib.sha1(src[item.page].read_contents() or b'').hexdigest()[:16]
    one = pymupdf.open(); one.insert_pdf(src, from_page=item.page, to_page=item.page)
    tmp = d / f'{key}.pdf.tmp'; one.save(str(tmp), garbage=3, deflate=True); tmp.replace(d / f'{key}.pdf')
    _write_json(d / f'{key}.json', dict(region=list(item.region), args=args, fixes=fixes(result), who=who(), when=time.time(),
                                        label=item.label, sheet=sheet))
    return key


# ---------- the check
def _at(found, cls, x, y):
    return any(f[0] == cls and math.hypot(f[1] - x, f[2] - y) <= NEAR for f in found)


def wrong(found, fixed):
    """How much a clean gets wrong at the spots people fixed: what isn't there, what shouldn't be, and another type
    found right on a symbol (close: a switch beside it is its own)."""
    n = sum(_at(found, c, x, y) != (k == 'is') for k, c, x, y in fixed)
    return n + sum(any(f[0] != c and math.hypot(f[1] - x, f[2] - y) <= 1.5 for f in found) for k, c, x, y in fixed if k == 'is')


def unknown_changes(before, after, fixed):
    """Symbols that came or went where nobody looked: they may be right or wrong."""
    diff = [f for f in before if not _at(after, *f[:3])] + [f for f in after if not _at(before, *f[:3])]
    return sum(not any(math.hypot(f[1] - x, f[2] - y) <= NEAR for _, _, x, y in fixed) for f in diff)


def _program():
    """This version of the program: an update can find other things with the same builder."""
    global _prog
    if _prog is None:
        from . import __version__
        h = hashlib.sha1(str(__version__).encode())
        for n in ('engine', 'detect', 'marks', 'vec', 'jobs', 'rooms', 'ocr', 'symbols', 'optional', 'fixtures', 'wiring'):
            try: h.update((Path(__file__).parent / f'{n}.py').read_bytes())
            except OSError: pass                 # (packed into the app: its version number says it)
        _prog = h.hexdigest()
    return _prog
_prog = None


def version(profile):
    """A builder's pictures and settings and the program itself, as one short id (what was found is kept per version)."""
    d = asdict(profile); d.pop('turns', None)
    return hashlib.sha1((_program() + json.dumps(d, sort_keys=True, default=str)).encode()).hexdigest()[:12]


def clean_finished(rec_dir, key, profile):
    """Clean an exported plan's area again with this builder, as the app cleaned it: the symbols found."""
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
            if 'fixes' in r and (d / 'finished' / f'{f.stem}.pdf').exists(): out[f.stem] = r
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
    """Try each suggestion for one builder on its exported plans. save_profile(old, new) writes the builder (with a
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
                try:
                    fa, fb = _found(d, key, profile, base_v), _found(d, key, new, new_v)
                    a, b = wrong(fa, rec['fixes']), wrong(fb, rec['fixes']); u = unknown_changes(fa, fb, rec['fixes'])
                except Exception as e:
                    log(f'could not check {key}: {e}'); unsure = True; continue
                r = tried[key] = dict(v=base_v, when=rec.get('when'), before=a, after=b, unknown=u)
                s['tried'] = tried; _write_json(f, s)
            if r.get('unknown', 0) > max(UNKNOWN, r['before'] - r['after']): unsure = True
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


def _worker(team_dir, profiles_dir, q):
    try:
        lock = _only_one()
        if lock is None: q.put(('done', [])); return
        try: os.nice(15)                         # in the background: the app's own cleans come first
        except Exception: pass
        parent = os.getppid()
        q.put(('done', run(team_dir, profiles_dir, log=lambda m: q.put(('log', m)), stop=lambda: os.getppid() != parent,
                           changed=lambda name: q.put(('changed', name)))))
    except Exception:
        import traceback; q.put(('failed', traceback.format_exc()))


class CheckJob:
    """The check, in its own process. start(); poll() now and then."""
    def __init__(self, team_dir, profiles_dir):
        import multiprocessing as mp
        self.ctx = mp.get_context('spawn'); self.q = self.ctx.Queue(); self.args = (str(team_dir or ''), str(profiles_dir))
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
