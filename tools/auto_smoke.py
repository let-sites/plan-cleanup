"""Auto mode, end to end, with no screen: a new plan from a PDF, every sheet's drawings found, a few of the ticked
ones cleaned in the background and added to the plan, and pictures of the windows along the way.

    python tools/auto_smoke.py SET.pdf BUILDER OUT_DIR [how many to clean] [words cache folder]
"""
import sys, os, time, shutil
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path


def main():
    from PySide6.QtWidgets import QApplication
    from planclean.gui.main import MainWindow
    from planclean.plan import Plan
    pdf, builder, out = sys.argv[1:4]
    n_clean = int(sys.argv[4]) if len(sys.argv) > 4 else 4
    cache = sys.argv[5] if len(sys.argv) > 5 else None
    Path(out).mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    w = MainWindow(); w.resize(1600, 1000); w.show()
    w.set_builder(builder)
    w.plan = Plan.create('Auto smoke ' + Path(pdf).stem[:8], builder, [pdf]); w.load([pdf]); w.fill_items()
    if cache: shutil.copytree(cache, Path(w.plan.folder) / 'autofind_cache', dirs_exist_ok=True)

    def wait(cond, limit):
        t0 = time.time()
        while not cond() and time.time() - t0 < limit:
            app.processEvents(); time.sleep(0.05)
        return cond()

    w.open_auto(); d = w._auto_dialog
    ok = wait(lambda: d.job is None, 3600)
    print('found all sheets:', ok, round(time.time()), 'to clean:', len(d._todo()))
    for k in range(min(len(d.sheets), 40)):
        p = d.found.page(*d.sheets[k])
        if p and sum(x['keep'] for x in p['items']) >= 2:
            d.pages.setCurrentRow(k); break
    app.processEvents(); d.boxes and d.boxes[0].setSelected(True); app.processEvents()
    d.grab().save(f'{out}/review.png')
    # a few of each kind, not the whole set
    todo = d._todo(); pick = []; seen = {}
    for t in todo:
        c = t[2]['choice']
        if seen.get(c, 0) < max(1, n_clean // 3): pick.append(t); seen[c] = seen.get(c, 0) + 1
    pick = pick[:n_clean]
    print('cleaning', [(i + 1, x['choice'], x['title']) for f, i, x in pick])
    t0 = time.time(); w.auto_clean(pick, d.found)
    wait(lambda: not w.auto_cleaner.busy(), 1800)
    print('cleaned in', round(time.time() - t0), 's;', w.auto_cleaner.done, 'added,', w.auto_cleaner.failed, 'failed')
    for f, i, x in pick:
        if x.get('state') == 'failed': print('FAILED', i + 1, x['title'], x.get('error', '')[-600:])
    print('plan areas:', [(it.label, it.area_type, it.level, it.elevation) for it in w.plan.items])
    app.processEvents(); d._fill_pages(); d.grab().save(f'{out}/review_after.png'); w.grab().save(f'{out}/main_after.png')
    if w.plan.items:                       # an area reopened from the plan, as Redo would show it
        w.open_item(0); app.processEvents(); w.grab().save(f'{out}/area1.png')
    d.close(); app.processEvents()


if __name__ == '__main__':      # (cleaning runs in processes that load this file again)
    main()
