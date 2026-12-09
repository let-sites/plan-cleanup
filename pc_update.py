"""Team updates through the shared OneDrive folder (no GitHub needed).

The admin publishes the app's code as a small zip into  <team folder>/Updates  (File > Publish Update).
Everyone else's app checks there each time it opens, before anything else is loaded, and swaps the
new code in. Only the code travels (about 1 MB): Python and the libraries came with the first download.
If an update needs newer libraries, the app says so and keeps running the version it has.

This file must not import planclean: it runs before planclean is loaded, so planclean can be replaced.
"""
from __future__ import annotations
import hashlib, json, os, shutil, sys, time, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent          # the app folder: run_plancleanup.py, planclean/, assets/
PARTS = ('planclean', 'assets', 'run_plancleanup.py', 'pc_update.py', 'requirements.txt')
KEEP = 3                                        # published zips kept in the Updates folder


def config_dir() -> Path:
    if os.name == 'nt': base = Path(os.environ.get('APPDATA', Path.home()))
    elif sys.platform == 'darwin': base = Path.home() / 'Library' / 'Application Support'
    else: base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    d = base / 'PlanCleanup'; d.mkdir(parents=True, exist_ok=True); return d


def team_dir():
    try: d = json.loads((config_dir() / 'settings.json').read_text()).get('team_folder') or ''
    except Exception: return None
    return Path(d) if d and Path(d).is_dir() else None


def updates_dir():
    d = team_dir()
    if not d: return None
    return d / 'Updates'          # made only by Publish: an empty one made here could clash with the admin's in OneDrive


def from_source() -> bool:
    """Running from the developer's own copy (a git checkout): never overwritten by an update."""
    return (HERE / '.git').exists()


def installed() -> dict:
    try: return json.loads((HERE / 'BUILD.json').read_text())
    except Exception: return {'stamp': '', 'version': ''}


def req_hash(text: str) -> str:
    lines = sorted(l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith('#'))
    return hashlib.sha256('\n'.join(lines).encode()).hexdigest()[:16]


def _version(root: Path) -> str:
    for line in (root / 'planclean' / '__init__.py').read_text().splitlines():
        if line.startswith('__version__'): return line.split('=', 1)[1].strip().strip('"\'')
    return ''


def _vt(v):
    try: return tuple(int(x) for x in v.split('.'))
    except Exception: return (0,)


def next_version() -> str:
    """The number the next publish goes out as: one past the last published, never below the code's own."""
    mine = _version(HERE)
    last = (latest() or {}).get('version', '')
    if not last or _vt(last) == (0,): return mine
    t = list(_vt(last)); t[-1] += 1
    bumped = '.'.join(map(str, t))
    return max(mine, bumped, key=_vt)


def latest():
    u = updates_dir()
    if not u: return None
    try: return json.loads((u / 'latest.json').read_text())
    except Exception: return None


def waiting():
    """While the app is open: a newer published version, or None. ('ready' = reopen to get it, 'download' = needs the new Setup.)"""
    if from_source(): return None
    try:
        new = latest()
        if not new or new.get('stamp', '') <= installed().get('stamp', ''): return None
        mine = req_hash((HERE / 'requirements.txt').read_text()) if (HERE / 'requirements.txt').exists() else ''
        return {'kind': 'download' if new.get('req_hash') and mine and new['req_hash'] != mine else 'ready', **new}
    except Exception: return None


def _note(kind, info):
    (config_dir() / 'update_note.json').write_text(json.dumps({'kind': kind, **info}))


def take_note():
    """What happened at start-up, shown once by the app: an update put in, or one that needs a new download."""
    f = config_dir() / 'update_note.json'
    if not f.exists(): return None
    try: d = json.loads(f.read_text())
    except Exception: d = None
    try: f.unlink()
    except Exception: pass
    return d


def _log(msg):
    """The last start-up check, in words (Help > About shows it)."""
    try: (config_dir() / 'update_check.txt').write_text(f'{time.strftime("%Y-%m-%d %H:%M")}: {msg}')
    except Exception: pass


def last_check() -> str:
    try: return (config_dir() / 'update_check.txt').read_text()
    except Exception: return ''


def keep_on_device(folder):
    """Windows OneDrive: mark the team folder 'Always keep on this device' (once), so updates and builders
    are really there when the app reads them, not just cloud placeholders."""
    if os.name != 'nt' or not folder: return
    flag = config_dir() / 'team_pinned.txt'
    if flag.exists() and flag.read_text() == str(folder): return
    try:
        import subprocess
        subprocess.run(['attrib', '+P', '-U', str(folder), '/S', '/D'], timeout=60, capture_output=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        flag.write_text(str(folder))
    except Exception: pass


def apply_update() -> bool:
    """At start-up: put in a newer published version if there is one. True if the code changed."""
    if from_source(): _log('this is a developer copy; it updates with git'); return False
    try:
        if not team_dir(): _log('no team folder is set (Settings > General > Team folder)'); return False
        keep_on_device(team_dir())
        new = latest()
        if not new: _log(f'no published update found in {updates_dir()}'); return False
        if new.get('stamp', '') <= installed().get('stamp', ''):
            _log(f'up to date (this copy {installed().get("stamp", "?")}, newest published {new.get("stamp", "?")})'); return False
        mine = req_hash((HERE / 'requirements.txt').read_text()) if (HERE / 'requirements.txt').exists() else ''
        if new.get('req_hash') and mine and new['req_hash'] != mine:
            seen = config_dir() / 'update_skipped.txt'
            if not seen.exists() or seen.read_text() != new['stamp']:
                seen.write_text(new['stamp']); _note('download', new)
            _log(f'{new.get("version")} needs the new installer (its libraries changed)'); return False
        z = updates_dir() / new['file']
        tmp = HERE.parent / '_update_new'
        shutil.rmtree(tmp, ignore_errors=True)
        with zipfile.ZipFile(z) as zf: zf.extractall(tmp)
        if not (tmp / 'planclean' / '__init__.py').exists(): raise RuntimeError('the update is incomplete')
        old = HERE.parent / '_update_old'; shutil.rmtree(old, ignore_errors=True); old.mkdir()
        for p in PARTS:                       # swap each part; the old copy is kept until this works
            if (HERE / p).exists(): shutil.move(str(HERE / p), str(old / p))
            if (tmp / p).exists(): shutil.move(str(tmp / p), str(HERE / p))
        (HERE / 'BUILD.json').write_text(json.dumps({k: new.get(k, '') for k in ('stamp', 'version', 'notes')}))
        shutil.rmtree(tmp, ignore_errors=True); shutil.rmtree(old, ignore_errors=True)
        _note('updated', new); _log(f'updated to {new.get("version")} ({new.get("stamp")})')
        return True
    except Exception as e:
        # put back whatever was moved, so the app still opens as it was
        old = HERE.parent / '_update_old'
        if old.exists():
            for p in PARTS:
                if (old / p).exists():
                    if (HERE / p).exists():
                        shutil.rmtree(HERE / p, ignore_errors=True) if (HERE / p).is_dir() else (HERE / p).unlink()
                    shutil.move(str(old / p), str(HERE / p))
        try: (config_dir() / 'update_error.txt').write_text(f'{time.ctime()}: {e}\n')
        except Exception: pass
        _log(f'the update could not be put in: {e}')
        return False


STABLE = 'stable'      # the branch employees get: what they have, plus fixes only


def stable_files() -> dict:
    """The stable branch's app files, {path: bytes}, straight from git (fetched first; this copy isn't touched)."""
    import subprocess, tarfile, io
    git = lambda *a: subprocess.run(['git', '-C', str(HERE), *a], capture_output=True, timeout=120)
    git('fetch', '-q', 'origin', STABLE)                       # offline: what was fetched last time
    ref = f'origin/{STABLE}' if git('rev-parse', '--verify', '-q', f'origin/{STABLE}').returncode == 0 else STABLE
    r = git('archive', '--format=tar', ref, *PARTS)
    if r.returncode != 0: raise RuntimeError(f'Could not read the {STABLE} version: {r.stderr.decode(errors="replace").strip()}')
    out = {}
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as t:
        for m in t.getmembers():
            if m.isfile(): out[m.name] = t.extractfile(m).read()
    return out


def publish(notes: str, who: str = '', stable: bool = False) -> dict:
    """The admin's side: pack the code into the team's Updates folder. stable: the stable branch (fixes only),
    else this copy as it is (every new feature on this Mac). Returns what was published."""
    u = updates_dir()
    if not u: raise RuntimeError('No team folder is set (Settings > General > Team folder).')
    files = stable_files() if stable else None
    u.mkdir(exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime())
    version = next_version()
    name = f'PlanCleanup-{version}-{stamp}.zip'
    def numbered(text):        # the published copy carries the new number; the code itself is left as it is
        return ''.join(f'__version__ = "{version}"\n' if l.startswith('__version__') else l for l in text.splitlines(True))
    with zipfile.ZipFile(u / (name + '.part'), 'w', zipfile.ZIP_DEFLATED) as zf:
        if files is not None:
            for path, data in sorted(files.items()):
                if '__pycache__' in path or path.endswith('.pyc') or Path(path).name.startswith('_old'): continue
                if path == 'planclean/__init__.py': zf.writestr(path, numbered(data.decode()))
                else: zf.writestr(path, data)
            reqs = files.get('requirements.txt', b'').decode()
        else:
            init = (HERE / 'planclean' / '__init__.py').resolve()
            for p in PARTS:
                src = HERE / p
                if src.is_file(): zf.write(src, p)
                elif src.is_dir():
                    for f in sorted(src.rglob('*')):
                        if f.is_file() and '__pycache__' not in f.parts and not f.name.startswith('_old') and f.suffix != '.pyc':
                            if f.resolve() == init: zf.writestr(f.relative_to(HERE).as_posix(), numbered(f.read_text()))
                            else: zf.write(f, f.relative_to(HERE).as_posix())
            reqs = (HERE / 'requirements.txt').read_text()
    (u / (name + '.part')).replace(u / name)          # whole zip first, then point latest.json at it
    info = {'stamp': stamp, 'version': version, 'file': name, 'notes': notes.strip(), 'by': who,
            'published': time.strftime('%Y-%m-%d %H:%M'),
            'req_hash': req_hash(reqs), 'from': STABLE if stable else 'this copy'}
    (u / 'latest.json.part').write_text(json.dumps(info, indent=1)); (u / 'latest.json.part').replace(u / 'latest.json')
    for old in sorted(u.glob('PlanCleanup-*.zip'), key=lambda f: f.stat().st_mtime)[:-KEEP]:
        try: old.unlink()
        except Exception: pass
    return info
