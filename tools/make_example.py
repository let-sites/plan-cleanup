"""Draws assets/example_plan.pdf: a made-up two-page builder set for the tutorial (no client drawings).

Page 1 is a cover sheet; page 2 an electrical sheet with a legend, a main plan and an option plan.
Run: python tools/make_example.py"""
import math
from pathlib import Path
import pymupdf

OUT = Path(__file__).resolve().parent.parent / 'assets' / 'example_plan.pdf'
W, H = 1584, 1224            # 22 x 17 in sheet
REGION = (300, 160, 1160, 860)   # the main plan: the tutorial's example box (page points)


def wall(pg, a, b, t=4):
    pg.draw_line(a, b, width=t)


def outlet(pg, x, y, horiz=True):
    pg.draw_circle((x, y), 6, width=1)
    if horiz: pg.draw_line((x - 9, y - 2), (x + 9, y - 2), width=1); pg.draw_line((x - 9, y + 2), (x + 9, y + 2), width=1)
    else: pg.draw_line((x - 2, y - 9), (x - 2, y + 9), width=1); pg.draw_line((x + 2, y - 9), (x + 2, y + 9), width=1)


def light(pg, x, y):
    pg.draw_circle((x, y), 8, width=1); pg.draw_line((x - 12, y), (x + 12, y), width=1); pg.draw_line((x, y - 12), (x, y + 12), width=1)


def switch(pg, x, y, text='S'):
    pg.insert_text((x - 4, y + 5), text, fontsize=14, fontname='helv')


def wire(pg, a, b, bow=0.25):
    """A dash-dot arc from a to b, as builders draw switch legs."""
    (x1, y1), (x2, y2) = a, b
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2; dx, dy = x2 - x1, y2 - y1
    cx, cy = mx - dy * bow, my + dx * bow
    pts = [((1 - t) ** 2 * x1 + 2 * (1 - t) * t * cx + t * t * x2, (1 - t) ** 2 * y1 + 2 * (1 - t) * t * cy + t * t * y2) for t in [i / 60 for i in range(61)]]
    sh = pg.new_shape()
    for i in range(0, 60, 4):
        sh.draw_polyline(pts[i:i + 3])
        if i + 3 < 61: sh.draw_line(pts[i + 3], pts[min(i + 3, 60)])
    sh.finish(width=0.8); sh.commit()


def door(pg, hinge, r, start, end):
    x, y = hinge; sh = pg.new_shape()
    pts = [(x + r * math.cos(math.radians(a)), y + r * math.sin(math.radians(a))) for a in range(start, end + 1, 5)]
    sh.draw_polyline(pts); sh.draw_line((x, y), pts[-1]); sh.finish(width=0.6); sh.commit()


def label(pg, x, y, text, size=13):
    pg.insert_text((x, y), text, fontsize=size, fontname='helv')


def main():
    doc = pymupdf.open()
    # page 1: cover
    p = doc.new_page(width=W, height=H)
    p.draw_rect(pymupdf.Rect(30, 30, W - 30, H - 30), width=2)
    label(p, 520, 520, 'EXAMPLE HOMES', 48); label(p, 560, 590, 'THE SAMPLE PLAN  -  ELEVATION A', 24)
    label(p, 560, 640, 'For the Plan Cleanup tutorial only', 16)
    # page 2: electrical
    p = doc.new_page(width=W, height=H)
    p.draw_rect(pymupdf.Rect(30, 30, W - 30, H - 30), width=2)
    p.draw_rect(pymupdf.Rect(W - 170, 30, W - 30, H - 30), width=1.5)         # title block
    label(p, W - 150, H - 120, 'E2', 40); label(p, W - 160, H - 80, 'ELECTRICAL', 12)
    # legend
    p.draw_rect(pymupdf.Rect(60, 60, 260, 420), width=1); label(p, 80, 90, 'ELECTRICAL LEGEND', 12)
    outlet(p, 90, 130); label(p, 115, 135, 'DUPLEX OUTLET', 10)
    light(p, 90, 175); label(p, 115, 180, 'CEILING LIGHT', 10)
    switch(p, 90, 220); label(p, 115, 225, 'SWITCH', 10)
    # main plan: two bedrooms, a hall and a bath
    x0, y0, x1, y1 = 340, 200, 1120, 780
    for a, b in [((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0)),
                 ((700, y0), (700, 560)), ((700, 640), (700, y1)), ((x0, 520), (620, 520)), ((680, 520), (700, 520)),
                 ((900, y0), (900, 470)), ((900, 470), (x1, 470))]:
        wall(p, a, b)
    door(p, (620, 520), 60, 0, 90); door(p, (700, 560), 80, 90, 180); door(p, (900, 410), 60, 270, 360)
    label(p, 420, 450, 'BEDROOM 2', 16); label(p, 820, 650, 'OWNER\'S SUITE', 16); label(p, 960, 330, 'BATH', 16)
    label(p, 450, 660, 'HALL', 16)
    for (x, y, h) in [(345, 300, False), (345, 450, False), (520, 205, True), (1115, 600, False), (900, 775, True), (1000, 475, True)]:
        outlet(p, x, y, h)
    light(p, 480, 360); light(p, 900, 620); light(p, 1010, 300); light(p, 520, 650)
    label(p, 1025, 285, 'DISK', 9)
    switch(p, 640, 535); switch(p, 715, 600); switch(p, 915, 450); switch(p, 690, 700, 'S3')
    wire(p, (640, 528), (480, 360)); wire(p, (715, 594), (900, 620), -0.2); wire(p, (915, 444), (1010, 300)); wire(p, (690, 694), (520, 650), 0.2)
    label(p, 480, 830, 'SECOND FLOOR ELECTRICAL PLAN', 20); label(p, 480, 852, 'SCALE: 1/4" = 1\'-0"', 11)
    # an option plan
    ox, oy = 1200, 600
    for a, b in [((ox, oy), (ox + 160, oy)), ((ox + 160, oy), (ox + 160, oy + 200)), ((ox + 160, oy + 200), (ox, oy + 200)), ((ox, oy + 200), (ox, oy))]:
        wall(p, a, b, 3)
    light(p, ox + 80, oy + 90); switch(p, ox + 15, oy + 185); wire(p, (ox + 15, oy + 180), (ox + 80, oy + 90))
    label(p, ox, oy + 230, 'OPT. LOFT', 13); label(p, ox, oy + 248, 'SCALE: 1/4" = 1\'-0"', 9)
    doc.save(OUT, garbage=4, deflate=True)
    print(OUT, OUT.stat().st_size)


if __name__ == '__main__':
    main()
