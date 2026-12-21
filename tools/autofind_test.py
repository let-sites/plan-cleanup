"""Try the automatic drawing finder on a PDF: writes one picture per sheet with the boxes it found, and a list.

    python tools/autofind_test.py SET.pdf OUT_DIR [first-last]
"""
import sys, os, json, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import cv2, numpy as np
from planclean import autofind

COL = {'floor plan': (40, 140, 40), 'electrical plan': (200, 120, 0), 'elevation': (30, 60, 220), 'section': (160, 40, 160),
       'unknown': (0, 160, 220)}

def draw(r, path):
    if r.get('cover'): return                                   # a cover sheet: nothing found, nothing drawn
    img = cv2.cvtColor(r['img'], cv2.COLOR_GRAY2BGR)
    img = (img * 0.55 + 255 * 0.45).astype(np.uint8)          # the sheet faded, so the boxes stand out
    if os.environ.get('DEBUG'):
        img[r['dividers'] > 0] = (0, 0, 255)
        for (b, n) in r['cells']: cv2.rectangle(img, b[:2], b[2:], (255, 0, 0) if n == 1 else (255, 0, 255), 2)
        for T in r['titles']: cv2.rectangle(img, T['box'][:2], T['box'][2:], (0, 200, 255), 3)
    for d in r['drawings']:
        x0, y0, x1, y1 = d['pix']
        c = COL.get(d['kind'], (150, 150, 150)) if d['keep'] else (150, 150, 150)
        cv2.rectangle(img, (x0, y0), (x1, y1), c, 4 if d['keep'] else 2)
        label = d['kind'].upper() + ('' if d['keep'] else ' (skip)')
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2)
        cv2.rectangle(img, (x0, y0), (x0 + tw + 8, y0 + th + 10), c, -1)
        cv2.putText(img, label, (x0 + 4, y0 + th + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.imwrite(path, img)

def main():
    pdf, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)
    import pymupdf
    n = len(pymupdf.open(pdf))
    if len(sys.argv) > 3:
        a, b = sys.argv[3].split('-'); pages = range(int(a) - 1, int(b))
    else: pages = range(n)
    rows = []
    for r in autofind.find_in_pdf(pdf, pages, progress=lambda m: print(m, flush=True), cache_dir=os.environ.get('WORDS_CACHE')):
        draw(r, os.path.join(out, f"p{r['page'] + 1:02d}.png"))
        for d in r['drawings']:
            rows.append({'page': r['page'] + 1, 'kind': d['kind'], 'keep': d['keep'], 'title': d['title'],
                         'box': [round(v, 1) for v in d['box']]})
            print(f"  p{r['page'] + 1}: {d['kind']:<18} {'keep' if d['keep'] else 'skip'}  {d['title']}")
    json.dump(rows, open(os.path.join(out, 'found.json'), 'w'), indent=1)

if __name__ == '__main__':
    t = time.time(); main(); print(f'{time.time() - t:.0f}s')
