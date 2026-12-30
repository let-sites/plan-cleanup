import math
import pymupdf
from planclean import tidy
from planclean.engine import drawn_letters

R = pymupdf.Rect
P = pymupdf.Point
def line(a, b, **k): return dict(type='s', rect=R(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])), items=[('l', P(*a), P(*b))], fill=None, **k)
def box(x0, y0, x1, y1): return dict(type='f', rect=R(x0, y0, x1, y1), items=[('re', R(x0, y0, x1, y1), 1)], fill=(0.0, 0.0, 0.0))

def test_height_marker_goes_with_its_stem_and_nothing_else():
    pl = [box(100, 93, 107, 100), box(93, 100, 100, 107), line((92, 100), (108, 100)), line((100, 91), (100, 60)),
          line((60, 130), (200, 130)), line((100, 130), (100, 160))]
    assert tidy.height_markers(pl, lambda p: 'misc') == {0, 1, 2, 3}

def test_push_button_is_kept_only_on_a_stem():
    sq = [line((0, 0), (9, 0)), line((0, 9), (9, 9)), line((0, 0), (0, 9)), line((9, 0), (9, 9))]
    ring = [line((4, 4), (5, 4)), line((5, 4), (5, 5)), line((5, 5), (4, 5)), line((4, 5), (4, 4))]
    assert tidy.push_buttons(sq + ring, lambda p: 'electrical', [False] * 8) == set()
    pl = sq + ring + [line((-7, 4.5), (0, 4.5))]
    assert tidy.push_buttons(pl, lambda p: 'electrical', [False] * 9) == set(range(9))

def test_window_edges_leave_the_wiring_layer():
    walls = [('wall', [(0, 0), (100, 0)], False), ('wall', [(0, 6), (100, 6)], False)]
    edge = ('wiring', [(50, 0), (50, 6)], False); loose = ('wiring', [(20, 40), (30, 40)], False)
    wire = ('wiring', [(70, 40), (80, 40)], False); slant = ('wiring', [(20, 50), (25, 55)], False)
    got = tidy.window_edges(walls + [edge, loose, wire, slant], [((82, 40), 5)])
    assert [l[0] for l in got[2:]] == ['opening', 'misc', 'wiring', 'wiring']

def test_specks_go_and_small_parts_of_things_stay():
    long = ('wall', [(0, 0), (100, 0)], False)
    on_it = ('misc', [(50, 0), (50, 2)], False); speck = ('misc', [(50, 40), (51, 41)], False)
    chain = [('misc', [(i, 80), (i + 2, 80)], False) for i in range(0, 20, 2)]
    assert tidy.specks([long, on_it, speck] + chain) == [long, on_it] + chain

def test_an_i_is_read_with_its_word():
    def o(x):       # an O: an outline and its hole
        a = [(x, 0), (x + 5, 0), (x + 5, 8), (x, 8), (x, 0)]; b = [(x + 1, 1), (x + 4, 1), (x + 4, 7), (x + 1, 7), (x + 1, 1)]
        return dict(type='f', rect=R(x, 0, x + 5, 8), fill=(0.0, 0.0, 0.0), items=[('l', P(*p), P(*q)) for r in (a, b) for p, q in zip(r, r[1:])])
    word = [o(7 * i) for i in range(12)]
    i, far, tall = box(84, 0, 84.9, 8), box(120, 0, 120.9, 8), box(-3, -20, -2.1, 40)
    got = drawn_letters(word + [i, far, tall])
    assert any(p is i for p in got) and not any(p is far or p is tall for p in got)

def test_letter_runs_joins_the_same_runs_as_trying_every_pair():
    """The quick way against the plain one: each run with the first of the 40 before it that it goes with."""
    import numpy as np
    from planclean.detect import letter_runs
    G = 4.0
    def one(a, b):
        w = lambda q: q[2] - q[0]; h = lambda q: q[3] - q[1]
        if max(w(a), h(a)) >= 7.5 and max(w(b), h(b)) >= 7.5: return None
        ov, oh = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
        if not ((ov >= 0.5 * min(w(a), w(b)) and a[1] - G <= b[3] and b[1] - G <= a[3]) or
                (oh >= 0.5 * min(h(a), h(b)) and a[0] - G <= b[2] and b[0] - G <= a[2])): return None
        u = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]), a[4] + b[4]]
        return u if max(w(u), h(u)) < 12 else None
    def plain(boxes):
        boxes = sorted(boxes, key=lambda b: b[1]); done = False
        while not done:
            done = True; out = []
            for b in boxes:
                for a in out[-40:]:
                    u = one(a, b)
                    if u: a[:] = u; done = False; break
                else: out.append(b)
            boxes = sorted(out, key=lambda b: b[1])
        return boxes
    rng = np.random.default_rng(5)
    for n, wide, tall in ((400, 150, 80), (1500, 400, 60), (900, 900, 30), (300, 40, 40), (1, 5, 5), (0, 5, 5)):
        xy = rng.uniform(0, (wide, tall), (n, 2)); wh = rng.exponential(1.5, (n, 2))
        B = [[x, y, x + w, y + h, int(k)] for (x, y), (w, h), k in zip(xy.tolist(), wh.tolist(), rng.integers(1, 9, n))]
        assert letter_runs([b[:] for b in B]) == plain([b[:] for b in B])

def test_stroke_groups():
    from planclean.hatch import speck_groups
    s = [line((0, 0), (1, 0)), line((9, 9), (9.5, 9)), line((1.5, 0.3), (2, 1)), line((2, 1.7), (3, 3)), line((30, 1), (31, 1)), line((9.9, 9.6), (11, 11))]
    assert speck_groups(s) == [[0, 2, 3], [1, 5], [4]] and speck_groups([]) == []


def test_detector_letters_on_an_upright_sheet():
    """On a sheet turned upright a detector's letters can run either way: its picture is tried all four ways."""
    from types import SimpleNamespace as N
    from planclean import detect
    co, sw = N(cls='co_smoke', rotations=[0]), N(cls='switch', rotations=[0, 1])
    assert detect.turns(co) == [0] and detect.turns(co, True) == [0, 1, 2, 3]
    assert detect.turns(sw, True) == [0, 1]


def test_appliance_labels_are_no_notes():
    from planclean.engine import APPLIANCES
    assert all(APPLIANCES.fullmatch(t) for t in ('TVTD', 'GDDW42', 'MICRO', 'MCRO42'))
    assert not any(APPLIANCES.fullmatch(t) for t in ('SWITCHFOR', 'ALIGNSOFFIT', 'TVOUTLET'))


def _garage(outlet=(0.0, -6.7), wire_from=(-60.0, 80.0)):
    from planclean.result import Result, Sym
    from planclean import wires
    r = Result(); r.symbols += [Sym('ceiling_light', 0.0, 0.0, 0.9), Sym('ceiling_outlet', *outlet, 0.9)]
    wires.put(r, wire_from, ((wire_from[0] + outlet[0]) / 2 + 9, (wire_from[1] + outlet[1]) / 2), outlet)
    return r


def test_ceiling_outlet_goes_beside_its_light():
    from planclean import wires
    from planclean.tidy import outlets_beside_lights
    for x, side in ((-60.0, -1), (60.0, 1)):         # to the side its wire comes from
        r = _garage(wire_from=(x, 80.0)); light, out = r.symbols
        assert outlets_beside_lights(r) == 1 and out.x * side > 11 and (light.x, light.y) == (0.0, 0.0)
        ends = wires._ends(r, wires.pieces(r)[0])      # its wire still runs from where it did, to the outlet
        for want in ((x, 80.0), (out.x, out.y)):
            assert min(math.hypot(e[0] - want[0], e[1] - want[1]) for e in ends) < 0.01
        assert outlets_beside_lights(r) == 0
    assert outlets_beside_lights(_garage(outlet=(30.0, 0.0))) == 0      # drawn clear of it: left where it is


def test_loose_bits_outside():
    from planclean.result import Result
    from planclean.tidy import loose_bits
    r = Result(); keep = [('misc', [(0, -20), (200, -20)], False), ('misc', [(50, -20), (50, -12)], False), ('misc', [(20, 20), (30, 20)], False)]
    keep += [('misc', [(x, -40), (x + 6, -40)], False) for x in (0, 10, 20)]
    r.lines += keep + [('misc', [(100, -8), (110, -8)], False)]
    assert loose_bits(r, (0, 0, 200, 100)) == 1 and r.lines == keep
