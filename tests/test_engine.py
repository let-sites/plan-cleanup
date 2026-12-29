"""Tests on small made-up drawings (no customer files needed)."""
import math, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
import pymupdf, ezdxf
from planclean.profile import Profile, Settings
from planclean.teach import Teacher
from planclean.engine import clean_pdf, pens_in
from planclean.vec import in_region
from planclean import dxfout, dwgin

def outlet(page, x, y, vertical_wall=True):
    """Builder-style receptacle: circle with two parallel lines through it, drawn at width 0.36."""
    sh = page.new_shape(); sh.draw_circle((x, y), 5); sh.finish(width=0.36, color=(0, 0, 0))
    if vertical_wall:
        sh.draw_line((x - 9, y - 1.5), (x + 6, y - 1.5)); sh.draw_line((x - 9, y + 1.5), (x + 6, y + 1.5))
    else:
        sh.draw_line((x - 1.5, y - 9), (x - 1.5, y + 6)); sh.draw_line((x + 1.5, y - 9), (x + 1.5, y + 6))
    sh.finish(width=0.36, color=(0, 0, 0)); sh.commit()

def light(page, x, y):
    sh = page.new_shape(); sh.draw_circle((x, y), 5); sh.finish(width=0.36, color=(0, 0, 0))
    for dx, dy in ((1, 0), (0, 1)):
        sh.draw_line((x - 8 * dx, y - 8 * dy), (x + 8 * dx, y + 8 * dy))
    sh.finish(width=0.36, color=(0, 0, 0)); sh.commit()

def make_pdf(path):
    doc = pymupdf.open(); page = doc.new_page(width=600, height=600)
    sh = page.new_shape(); sh.draw_rect(pymupdf.Rect(100, 100, 500, 500)); sh.finish(width=0.96, color=(0, 0, 0)); sh.commit()
    outlet(page, 109, 200); outlet(page, 109, 350); outlet(page, 300, 109, vertical_wall=False)
    light(page, 300, 300)
    doc.save(path); return path

def test_pdf_teach_and_clean(tmp_path=None):
    tmp = tempfile.mkdtemp()
    doc = pymupdf.open(make_pdf(os.path.join(tmp, 'p.pdf'))); page = doc[0]
    region = (90, 90, 510, 510)
    prof = Profile(name='Test')
    paths = [p for p in page.get_drawings() if in_region(p, region)]
    for k in pens_in(paths):
        prof.pen_roles[k] = 'wall' if k.startswith('0.96') else 'electrical'
    t = Teacher(page, region, prof)
    ex, _ = t.example_at(109, 200, 'outlet'); prof.symbols.append(ex)
    ex, _ = t.example_at(300, 300, 'ceiling_light'); prof.symbols.append(ex)
    p = os.path.join(tmp, 'prof.json'); prof.save(p); prof = Profile.load(p)
    res = clean_pdf(page, region, prof)
    kinds = sorted(s.cls for s in res.symbols)
    assert kinds == ['ceiling_light', 'outlet', 'outlet', 'outlet'], kinds
    # outlets face into the room: left wall -> +x, top wall -> -y in page = +y in drawing
    left = [s for s in res.symbols if s.cls == 'outlet' and s.src[0] < 120]
    assert all(s.dx > 0.9 for s in left)
    top = [s for s in res.symbols if s.cls == 'outlet' and s.src[1] < 120][0]
    assert top.dy < -0.9  # page y grows downward; drawing y grows upward, top wall faces down into room
    # writing works without a library (placeholders)
    out = os.path.join(tmp, 'o.dxf')
    missing = dxfout.write_dxf(res, out, None, Settings().block_for)
    d = ezdxf.readfile(out)
    assert len(d.modelspace().query('INSERT')) == 4
    assert 'standard_outlet' in missing

def test_dwg_input():
    tmp = tempfile.mkdtemp()
    doc = ezdxf.new(); msp = doc.modelspace()
    doc.layers.add('A-WALL'); doc.layers.add('E-POWR'); doc.layers.add('DIMS')
    msp.add_lwpolyline([(0, 0), (240, 0), (240, 240), (0, 240)], close=True, dxfattribs={'layer': 'A-WALL'})
    b = doc.blocks.new('BLDR-RECEP'); b.add_circle((0, 0), 3)
    msp.add_blockref('BLDR-RECEP', (6, 120), dxfattribs={'layer': 'E-POWR'})
    msp.add_text('KITCHEN', height=9, dxfattribs={'layer': 'E-POWR'}).set_placement((120, 120))
    msp.add_text('GFI', height=4, dxfattribs={'layer': 'E-POWR'}).set_placement((12, 126))
    msp.add_line((0, -20), (240, -20), dxfattribs={'layer': 'DIMS'})
    p = os.path.join(tmp, 'b.dxf'); doc.saveas(p)
    d = dwgin.open_drawing(p)
    prof = Profile(name='T', dwg_block_map={'BLDR-RECEP': 'outlet'}, dwg_layer_roles={'A-WALL': 'wall', 'DIMS': 'remove', 'E-POWR': 'electrical'})
    res = dwgin.clean_dwg(d, (-10, -30, 250, 250), prof)
    assert [s.cls for s in res.symbols] == ['outlet']
    assert res.symbols[0].dx > 0.9
    assert [t.lines for t in res.texts if t.kind == 'room'] == [['KITCHEN']]
    assert 'GFI' in res.dropped_labels
    assert all(r != 'remove' for r, _, _ in res.lines)


def _curve(a, b, bow, n=14):
    from planclean import wiring
    f = wiring.arc_through(a, ((a[0] + b[0]) / 2 - (b[1] - a[1]) * bow, (a[1] + b[1]) / 2 + (b[0] - a[0]) * bow), b)
    P = np.array(wiring.arc_points(*f[1:], step_deg=((f[5] - f[4]) % 360) / n))
    return P if math.hypot(P[0][0] - a[0], P[0][1] - a[1]) < 1 else P[::-1]


def test_drawn_curves():
    """A wire drawn as one curve of short strokes is read whole; a straight run, a circle and a corner aren't one."""
    from planclean import wiring
    A, B = _curve((0, 0), (100, 0), 0.2), _curve((200, 0), (200, 90), -0.15)
    ring = np.c_[300 + 5 * np.cos(np.linspace(0, 2 * np.pi, 13)), 5 * np.sin(np.linspace(0, 2 * np.pi, 13))]
    line = np.c_[np.linspace(400, 500, 9), np.zeros(9)]
    st = [(f'{n}{i}', tuple(p), tuple(q)) for n, P in (('a', A), ('b', B), ('r', ring), ('l', line)) for i, (p, q) in enumerate(zip(P, P[1:]))]
    got = wiring.drawn_curves(st)
    assert [ks[0][0] for ks, _ in got] == ['a', 'b'] and len(got[0][1]) == len(A)


def test_follow_keeps_to_the_curve():
    """One arc where one arc fits; two or three where the builder's wire bends more at one end."""
    from planclean import wiring
    P = _curve((0, 0), (100, 0), 0.2)
    assert len(wiring.follow(P, P[0], P[-1])) == 1
    Q = np.vstack([_curve((0, 0), (30, 40), 0.35), _curve((30, 40), (160, 60), 0.05)[1:]])
    fs = wiring.follow(Q, Q[0], Q[-1]); assert 2 <= len(fs) <= 3
    pts = np.vstack([wiring.arc_points(*f[1:], step_deg=1.0) if f[0] == 'arc' else np.linspace(f[1], f[2], 40) for f in fs])
    assert max(np.hypot(*(pts - q).T).min() for q in Q) < 3.0


def test_change_wires_by_hand():
    from planclean import wires
    from planclean.result import Result, Sym
    r = Result(symbols=[Sym('switch', 0, 0), Sym('recessed_can', 100, 0), Sym('fan', 50, 80)])
    ref = wires.put(r, (0, 0), (50, 20), (100, 0)); chain, pts = wires.whole(r, ref)
    # an end moved to another symbol, still bowed; then the wire goes along with that symbol
    k = 0 if math.hypot(*pts[0]) > 1 else -1; new = wires.moved(pts, k, (50, 80)); wires.remove(r, chain)
    wires.put(r, new[0], wires.middle(new), new[-1])
    assert wires.symbol_at(r, new[k]).cls == 'fan' and len(wires.pieces(r)) == 1
    s = r.symbols[2]; s.x, s.y = 60, 90
    assert wires.follow_symbol(r, (50, 80), (60, 90)) == 1
    ends = wires._ends(r, wires.pieces(r)[0]); assert any(math.dist(e, (60, 90)) < 0.01 for e in ends) and any(math.dist(e, (0, 0)) < 0.01 for e in ends)
    # two arcs meeting away from any symbol are one wire; meeting at a symbol they're two
    r = Result(symbols=[Sym('switch', 0, 0), Sym('recessed_can', 100, 0), Sym('recessed_can', 200, 0)])
    a = wires.put(r, (0, 0), (25, 10), (50, 5)); wires.put(r, (50, 5), (75, -5), (100, 0)); wires.put(r, (100, 0), (150, 20), (200, 0))
    assert len(wires.whole(r, a)[0]) == 2
