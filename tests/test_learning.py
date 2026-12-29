"""A review's correction goes into the builder only when finished plans show it helps (made-up drawings)."""
import copy, json, math, os, sys, tempfile, queue
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ezdxf, pymupdf
from test_engine import outlet, light
from planclean import dxfout, learning
from planclean.engine import pens_in
from planclean.jobs import _clean_pdf_worker
from planclean.plan import PlanItem, combine
from planclean.profile import Profile
from planclean.teach import Teacher
from planclean.vec import in_region

BOX = (90, 90, 510, 510)

def sheet(path, lx):
    doc = pymupdf.open(); page = doc.new_page(width=600, height=600)
    sh = page.new_shape(); sh.draw_rect(pymupdf.Rect(100, 100, 500, 500)); sh.finish(width=0.96, color=(0, 0, 0)); sh.commit()
    outlet(page, 109, 200); outlet(page, 109, 350); light(page, lx, 300); light(page, lx, 400)
    doc.save(path); return str(path)

def clean(pdf, prof):
    q = queue.Queue(); _clean_pdf_worker(pdf, 0, BOX, copy.deepcopy(prof), q, mode='plan')
    while True:
        k, v = q.get()
        if k != 'progress': break
    assert k == 'done', v
    return v

BLOCKS = {'outlet': 'OUT', 'ceiling_light': 'LITE', 'wall_light': 'LITE', 'fan': 'FAN'}

def export(tmp, team, name, pdf, res, monkeypatch, person):
    """Written to a drawing the way the app does it, among other areas."""
    lib = ezdxf.new('R2018')
    b = lib.blocks.new('OUT'); b.add_circle((0, 5), 3); b.add_line((-1, 0), (-1, 8))      # its insert point is on the wall
    for n in ('LITE', 'FAN'): lib.blocks.new(n).add_circle((0, 0), 4)
    it = PlanItem('x', pdf, 0, 'pdf', BOX, ''); learning.tag(it, res)
    other = copy.deepcopy(res)
    for s in other.symbols: s.tag = ''
    dwg = tmp / f'{name}.dxf'
    dxfout.write_dxf(combine([other, res]), str(dwg), lib, BLOCKS.get, layout=False)
    monkeypatch.setattr(learning, 'who', lambda: person)
    key = learning.record_finished(str(team), 'Acme', it, res); assert key
    learning.exported(dwg, 'Acme', [key])
    return dwg, key

def finish(dwg, change=lambda msp, doc: None):
    """Opened in CAD, changed, saved; then left alone for a day."""
    doc = ezdxf.readfile(dwg); change(doc.modelspace(), doc); doc.saveas(dwg)
    t = os.stat(dwg).st_mtime + 60; os.utime(dwg, (t, t)); return t + 86400

def setup(monkeypatch, people=('ann', 'bob'), same_sheet=False):
    monkeypatch.setattr(learning, 'LIVE', True)
    tmp = Path(tempfile.mkdtemp()); monkeypatch.setattr(learning, 'config_dir', lambda: tmp); monkeypatch.setattr(learning, 'synced_folders', lambda t=None: []); team = tmp / 'team'; (team / 'Builders').mkdir(parents=True)
    pdfs = [sheet(tmp / f'{i}.pdf', 250 if same_sheet else 250 + 40 * i) for i in range(2)]
    page = pymupdf.open(pdfs[0])[0]; full = Profile(name='Acme')
    for k in pens_in([p for p in page.get_drawings() if in_region(p, BOX)]): full.pen_roles[k] = 'wall' if k.startswith('0.96') else 'electrical'
    t = Teacher(page, BOX, full)
    out, _ = t.example_at(109, 200, 'outlet'); lit, _ = t.example_at(250, 300, 'ceiling_light')
    full.symbols = [out, lit]
    for pdf, person in zip(pdfs, people):          # exported as finished, with everything on them
        res = clean(pdf, full); assert sum(s.cls == 'ceiling_light' for s in res.symbols) == 2
        now = finish(export(tmp, team, person + Path(pdf).stem, pdf, res, monkeypatch, person)[0])
    assert learning.read_back(str(team), BLOCKS, log=print, now=now) == 2
    base = copy.deepcopy(full); base.symbols = [copy.deepcopy(out)]
    pf = team / 'Builders' / 'Acme.json'; base.save(pf)
    return team, pf, out, lit

def types(pf): return sorted(e.cls for e in Profile.load(pf).symbols)

def test_kept_when_it_helps(monkeypatch):
    team, pf, out, lit = setup(monkeypatch)
    learning.suggest(str(team), 'Acme', lit); told = []
    r = learning.run(str(team), str(pf.parent), log=print, changed=told.append)
    assert [x[2] for x in r] == ['kept'] and types(pf) == ['ceiling_light', 'outlet'] and told == ['Acme']
    assert [f.name for f in pf.parent.glob('*')] == ['Acme.json']                 # no copy that looks like a builder
    assert len(list((team / 'Learning' / 'Acme' / 'before').glob('*.json'))) == 1

def test_collecting_changes_no_builder(monkeypatch):
    team, pf, out, lit = setup(monkeypatch); monkeypatch.setattr(learning, 'LIVE', False)
    learning.suggest(str(team), 'Acme', lit); was = pf.read_bytes()
    assert learning.run(str(team), str(pf.parent))[0][2] == 'ready' and pf.read_bytes() == was
    monkeypatch.setattr(learning, 'LIVE', True)                                   # turned on later: kept then
    assert learning.run(str(team), str(pf.parent))[0][2] == 'kept' and types(pf) == ['ceiling_light', 'outlet']

def test_turned_down_when_it_hurts(monkeypatch):
    team, pf, out, lit = setup(monkeypatch)
    bad = copy.deepcopy(lit); bad.cls = 'fan'; bad.id = 'bad'
    learning.suggest(str(team), 'Acme', bad)
    assert [x[2] for x in learning.run(str(team), str(pf.parent))] == ['turned down'] and types(pf) == ['outlet']

def test_waits_for_two_people_and_two_sheets(monkeypatch):
    for kw in (dict(people=('ann', 'ann')), dict(same_sheet=True)):
        team, pf, out, lit = setup(monkeypatch, **kw)
        learning.suggest(str(team), 'Acme', lit)
        assert [x[2] for x in learning.run(str(team), str(pf.parent))] == ['waiting'] and types(pf) == ['outlet']

def test_what_was_taught_meanwhile_stays(monkeypatch):
    team, pf, out, lit = setup(monkeypatch)
    learning.suggest(str(team), 'Acme', lit); real = learning.clean_finished
    def teach_then_clean(*a):
        p = Profile.load(pf)
        if not any(e.id == 'taught' for e in p.symbols):
            e = copy.deepcopy(out); e.id = 'taught'; e.cls = 'switch'; p.symbols.append(e); p.save(pf)
        return real(*a)
    monkeypatch.setattr(learning, 'clean_finished', teach_then_clean)
    assert learning.run(str(team), str(pf.parent))[0][2] == 'kept' and types(pf) == ['ceiling_light', 'outlet', 'switch']

def test_the_finished_drawing_is_the_answer(monkeypatch):
    tmp = Path(tempfile.mkdtemp()); team = tmp / 'team'; team.mkdir(); monkeypatch.setattr(learning, 'config_dir', lambda: tmp); monkeypatch.setattr(learning, 'synced_folders', lambda t=None: [])
    pdf = sheet(tmp / 'a.pdf', 300); page = pymupdf.open(pdf)[0]; full = Profile(name='Acme')
    for k in pens_in([p for p in page.get_drawings() if in_region(p, BOX)]): full.pen_roles[k] = 'wall' if k.startswith('0.96') else 'electrical'
    t = Teacher(page, BOX, full); full.symbols = [t.example_at(109, 200, 'outlet')[0], t.example_at(300, 300, 'ceiling_light')[0]]
    res = clean(pdf, full); dwg, key = export(tmp, team, 'a', pdf, res, monkeypatch, 'ann')
    rec = lambda: json.loads((team / 'Learning/Acme/finished' / f'{key}.json').read_text())
    day = os.stat(dwg).st_mtime + 86400 * 2
    assert learning.read_back(str(team), BLOCKS, now=day) == 0 and 'final' not in rec()             # exported, not touched: no proof
    assert learning.finished(learning.learning_dir(str(team), 'Acme')) == {}
    at = {(round(s.src[0]), round(s.src[1])): i for i, s in enumerate(res.symbols)}
    def cad(msp, doc):
        mine = {int(e.get_xdata(dxfout.TAG_APP)[0][1].split('|')[1]): e for e in msp.query('INSERT') if e.has_xdata(dxfout.TAG_APP)}
        assert len(mine) == 4
        for e in msp: e.translate(500, -300, 0)                       # the whole sheet moved
        msp.delete_entity(mine[at[(300, 400)]])                       # a light taken off
        doc.blocks.new('FAN').add_circle((0, 0), 4)
        mine[at[(300, 300)]].dxf.name = 'FAN'                         # a light that is really a fan
        mine[at[(109, 200)]].translate(0, 6, 0)                       # an outlet nudged
        c = mine[at[(109, 350)]].copy(); msp.add_entity(c); c.translate(0, -50 * full.inches_per_pt, 0)   # copied 50 pt down the wall
    now = finish(dwg, cad)
    assert learning.read_back(str(team), BLOCKS, now=now - 86400 + 60) == 0                          # maybe still being worked on
    assert learning.read_back(str(team), BLOCKS, log=print, now=now) == 1
    got = sorted(((c, round(x), round(y)) for c, x, y, _ in rec()['final']), key=lambda g: (g[0], g[2]))
    want = [('fan', 300, 300), ('outlet', 109, 200), ('outlet', 109, 350), ('outlet', 109, 400)]
    assert len(got) == 4 and all(g[0] == w[0] and math.hypot(g[1] - w[1], g[2] - w[2]) <= 3 for g, w in zip(got, want)), got
    assert learning.read_back(str(team), BLOCKS, now=now) == 0                                       # read once
    now = finish(dwg, lambda msp, doc: [msp.delete_entity(e) for e in list(msp.query('INSERT')) if e.has_xdata(dxfout.TAG_APP)])
    was = rec()['final']; learning.read_back(str(team), BLOCKS, now=now); assert rec()['final'] == was   # gone or exploded: says nothing

def test_a_drawing_filed_in_onedrive_is_found(monkeypatch):
    import shutil
    tmp = Path(tempfile.mkdtemp()); team = tmp / 'team'; team.mkdir(); monkeypatch.setattr(learning, 'config_dir', lambda: tmp)
    pdf = sheet(tmp / 'a.pdf', 300); page = pymupdf.open(pdf)[0]; full = Profile(name='Acme')
    for k in pens_in([p for p in page.get_drawings() if in_region(p, BOX)]): full.pen_roles[k] = 'wall' if k.startswith('0.96') else 'electrical'
    t = Teacher(page, BOX, full); full.symbols = [t.example_at(109, 200, 'outlet')[0], t.example_at(300, 300, 'ceiling_light')[0]]
    res = clean(pdf, full); dwg, key = export(tmp, team, 'LET Oak', pdf, res, monkeypatch, 'ann')
    job = tmp / 'OneDrive - LET' / 'Jobs' / 'Oak'; job.mkdir(parents=True); roots = [tmp / 'OneDrive - LET']
    rec = lambda: json.loads((team / 'Learning/Acme/finished' / f'{key}.json').read_text())
    back = lambda now: learning.read_back(str(team), BLOCKS, log=print, now=now, roots=roots)
    # another plan with a longer name beside it; and this one, moved there and renamed a little
    ezdxf.new('R2018').saveas(job / 'LET Oak Ridge.dxf')
    here = job / 'LET Oak - final.dxf'; shutil.move(dwg, here)
    now = os.stat(here).st_mtime + 86400
    assert back(now) == 0 and 'final' not in rec()                      # only moved so far
    def off(msp, doc): msp.delete_entity([e for e in msp.query('INSERT') if e.has_xdata(dxfout.TAG_APP)][0])
    was = here.read_bytes(); now = finish(here, off) + 86400
    later = now + 100; os.utime(job / 'LET Oak Ridge.dxf', (now - 80000, now - 80000))     # saved later than ours
    before = here.read_bytes()
    assert back(now) == 1 and len(rec()['final']) == 3 and here.read_bytes() == before      # found, right one, not changed
    assert back(later) == 0
    now = finish(here, off) + 86400 * 3; assert back(now) == 1 and len(rec()['final']) == 2      # changed again: read again
