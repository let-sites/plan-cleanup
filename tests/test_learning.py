"""A review's correction goes into the builder only when what people fixed on other plans shows it helps (made-up drawings)."""
import copy, json, os, sys, tempfile, queue
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pymupdf
from test_engine import outlet, light
from planclean import learning
from planclean.engine import pens_in
from planclean.jobs import _clean_pdf_worker
from planclean.plan import PlanItem
from planclean.profile import Profile
from planclean.result import Result, Sym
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

def setup(monkeypatch, people=('ann', 'bob'), same_sheet=False, fixed=(300, 400)):
    monkeypatch.setattr(learning, 'LIVE', True)
    tmp = Path(tempfile.mkdtemp()); team = tmp / 'team'; (team / 'Builders').mkdir(parents=True)
    pdfs = [sheet(tmp / f'{i}.pdf', 250 if same_sheet else 250 + 40 * i) for i in range(2)]
    page = pymupdf.open(pdfs[0])[0]; full = Profile(name='Acme')
    for k in pens_in([p for p in page.get_drawings() if in_region(p, BOX)]): full.pen_roles[k] = 'wall' if k.startswith('0.96') else 'electrical'
    t = Teacher(page, BOX, full)
    out, _ = t.example_at(109, 200, 'outlet'); lit, _ = t.example_at(250, 300, 'ceiling_light')
    full.symbols = [out, lit]
    base = copy.deepcopy(full); base.symbols = [copy.deepcopy(out)]
    for i, (pdf, person) in enumerate(zip(pdfs, people)):      # the app misses the lights; put in by hand, then exported
        res = clean(pdf, base); assert sum(s.cls == 'ceiling_light' for s in res.symbols) == 0
        lx = 250 if same_sheet else 250 + 40 * i
        for y in fixed: res.symbols.append(Sym('ceiling_light', 0, 0, src=(lx, y), added=True))
        monkeypatch.setattr(learning, 'who', lambda person=person: person)
        assert learning.record_finished(str(team), 'Acme', PlanItem('x', pdf, 0, 'pdf', BOX, ''), res)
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

def test_only_what_was_fixed_is_an_answer():
    S = lambda c, x, y, **k: Sym(c, 0, 0, src=(x, y), **k)
    r = Result(symbols=[S('switch', 1, 1), S('outlet', 2, 2), S('switch', 4, 4), S('switch', 5, 5, review='?'), S('fan', 9, 9, added=True)])
    r.stats['found'] = [('switch', 1., 1., False), ('switch', 2., 2., False), ('switch', 3., 3., False), ('switch', 4., 4., True), ('switch', 5., 5., True)]
    # 1 nobody touched, 2 its type changed, 3 deleted, 4 marked Looks right, 5 still unsure, 9 added
    assert sorted(learning.fixes(r)) == sorted([['not', 'switch', 2, 2], ['is', 'outlet', 2, 2], ['not', 'switch', 3, 3], ['is', 'switch', 4, 4], ['is', 'fan', 9, 9]])

def test_mistakes_left_in_an_export_do_not_count(monkeypatch):
    # one light on each sheet was left out (to be fixed in CAD): a picture that finds it is still kept
    team, pf, out, lit = setup(monkeypatch, fixed=(300,)); learning.suggest(str(team), 'Acme', lit)
    assert learning.run(str(team), str(pf.parent))[0][2] == 'kept'

def test_changes_nobody_looked_at_hold_it_back(monkeypatch):
    team, pf, out, lit = setup(monkeypatch); learning.suggest(str(team), 'Acme', lit)
    def fake(d, key, profile):
        got = [('outlet', 109, 200)]
        if any(e.cls == 'ceiling_light' for e in profile.symbols):
            got += [('ceiling_light', *f[2:]) for f in json.loads((d / f'{key}.json').read_text())['fixes']] + [('ceiling_light', 20 * i, 5) for i in range(5)]
        return got
    monkeypatch.setattr(learning, 'clean_finished', fake)
    assert learning.run(str(team), str(pf.parent))[0][2] == 'waiting' and types(pf) == ['outlet']

def test_an_update_of_the_program_checks_again(monkeypatch):
    p = Profile(name='Acme'); a = learning.version(p); assert learning.version(p) == a
    monkeypatch.setattr(learning, '_prog', 'newer'); assert learning.version(p) != a
