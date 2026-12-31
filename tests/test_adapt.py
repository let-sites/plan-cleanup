"""A builder taught on one sheet, cleaning a sheet drawn differently (made-up drawings)."""
import copy, os, queue, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pymupdf, pytest
import test_engine  # noqa: F401  (puts the program on the path)
from planclean.engine import pens_in
from planclean.jobs import _clean_pdf_worker
from planclean.profile import Profile
from planclean.teach import Teacher
from planclean.vec import in_region

BOX = (90, 90, 510, 510)
OUTLETS = [(200,), (270,), (350,), (430,)]
LIGHTS = [(250, 200), (250, 300), (400, 200), (400, 400)]

def sheet(path, size=1.0, pens=1.0):
    """Outlets on the left wall and lights in the room; size: how big its symbols are, pens: how heavy its lines."""
    doc = pymupdf.open(); page = doc.new_page(width=600, height=600); w = 0.36 * pens
    def draw(what, width):
        sh = page.new_shape(); what(sh); sh.finish(width=width, color=(0, 0, 0)); sh.commit()
    draw(lambda sh: sh.draw_rect(pymupdf.Rect(100, 100, 500, 500)), 0.96 * pens)
    for k in range(60): draw(lambda sh: sh.draw_line((300, 110 + 6 * k), (320, 110 + 6 * k)), 0.12 * pens)      # stairs
    for (y,) in OUTLETS:
        x = 100 + 9 * size
        draw(lambda sh: sh.draw_circle((x, y), 5 * size), w)
        draw(lambda sh: [sh.draw_line((100, y + s * 1.5 * size), (x + 6 * size, y + s * 1.5 * size)) for s in (-1, 1)], w)
    for x, y in LIGHTS:
        draw(lambda sh: sh.draw_circle((x, y), 5 * size), w)
        draw(lambda sh: [sh.draw_line((x - 8 * size * a, y - 8 * size * b), (x + 8 * size * a, y + 8 * size * b)) for a, b in ((1, 0), (0, 1))], w)
    doc.save(path); return str(path)

@pytest.fixture(scope='module')
def builder():
    pdf = sheet(Path(tempfile.mkdtemp()) / 'taught.pdf'); page = pymupdf.open(pdf)[0]; b = Profile(name='Acme')
    for k in pens_in([p for p in page.get_drawings() if in_region(p, BOX)]):
        b.pen_roles[k] = 'wall' if k.startswith('0.96') else 'misc' if k.startswith('0.12') else 'electrical'
    t = Teacher(page, BOX, b)
    b.symbols = [t.example_at(109, 200, 'outlet')[0], t.example_at(250, 200, 'ceiling_light')[0]]
    return b

@pytest.mark.parametrize('size,pens', [(1, 1), (0.65, 1), (0.8, 1), (1.3, 1), (1, 1.6), (1, 0.6), (0.7, 1.6)])
def test_drawn_differently(builder, size, pens):
    pdf = sheet(Path(tempfile.mkdtemp()) / 'other.pdf', size, pens)
    q = queue.Queue(); _clean_pdf_worker(pdf, 0, BOX, copy.deepcopy(builder), q, mode='plan')
    while True:
        k, v = q.get()
        if k != 'progress': break
    assert k == 'done', v
    want = [('outlet', 100 + 9 * size, y) for y, in OUTLETS] + [('ceiling_light', x, y) for x, y in LIGHTS]
    assert len(v.symbols) == len(want), [(s.cls, s.src) for s in v.symbols]
    for cls, x, y in want: assert any(s.cls == cls and abs(s.src[0] - x) < 1.5 and abs(s.src[1] - y) < 1.5 for s in v.symbols), (cls, x, y)
    # the building stays its true size: 400 points across at 8 inches a pace
    xs = [p[0] for role, pts, _ in v.lines if role == 'wall' for p in pts]
    assert abs((max(xs) - min(xs)) - 400 * builder.inches_per_pt) < 1
    assert abs(v.stats.get('symbol_size', 1) - size) < 0.05 and abs(v.stats.get('pen_weight', 1) - pens) < 0.05


def strokes(pens):
    """Lines of the given widths, as many of each as said: {width: count}."""
    return [dict(type='s', width=w, color=(0, 0, 0)) for w, n in pens.items() for _ in range(n)]


@pytest.mark.parametrize('heavier', [1, 1.6, 0.6, 1.3])
def test_pen_weight_when_one_pen_lands_on_another(heavier):
    from planclean.hatch import pen_weight
    taught = {f'{w:.2f} #000000': 'misc' for w in (0.24, 0.36, 0.38, 0.48, 0.60)}      # (0.24 plotted 1.6 times as heavy is 0.38)
    n = {0.24: 800, 0.36: 20, 0.375: 200, 0.48: 20, 0.60: 20}
    assert abs(pen_weight(taught, strokes({w * heavier: c for w, c in n.items()})) - heavier) < 0.03 * heavier


def test_joined_on_the_building():
    from planclean.engine import joined_on
    P = pymupdf.Point
    line = lambda *a: dict(items=[('l', P(*a[:2]), P(*a[2:]))])
    wall, jog, side, wire = line(0, 0, 100, 0), line(100, 0, 100, 6), line(100, 6, 108, 6), line(50, 3, 80, 40)
    assert joined_on([wall], [side, jog, wire]) == {id(jog), id(side)}
