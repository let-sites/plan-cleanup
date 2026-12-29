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
