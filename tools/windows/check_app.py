"""Run by the Windows build: open the real window, clean the example plan, and report how long it took
and every window the app shows (a stray empty window would be listed)."""
import os, sys, time


def main():
    global app, seen
    sys.path.insert(0, sys.argv[1])
    os.chdir(sys.argv[1])
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QTimer
    app = QApplication([])
    from planclean.gui import style; style.apply(app)
    from planclean.gui import main as M
    from planclean.profile import Profile

    def windows():
        out = [f"qt {type(t).__name__} {t.objectName()!r} {t.geometry().getRect()} {getattr(t, 'text', lambda: '')()!r} parent={t.parent()}" for t in app.topLevelWidgets() if t.isVisible()]
        try:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            def cb(h, _):
                if u.IsWindowVisible(h):
                    pid = wintypes.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(pid))
                    n = ctypes.create_unicode_buffer(200); u.GetWindowTextW(h, n, 200)
                    c = ctypes.create_unicode_buffer(200); u.GetClassNameW(h, c, 200)
                    r = wintypes.RECT(); u.GetWindowRect(h, ctypes.byref(r))
                    if pid.value != 0 and c.value not in ('Progman', 'Shell_TrayWnd', 'WorkerW', 'Shell_SecondaryTrayWnd'):
                        out.append(f'win pid={pid.value}{" (this app)" if pid.value == os.getpid() else ""} class={c.value} title={n.value!r} rect={(r.left, r.top, r.right, r.bottom)}')
                return True
            u.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(cb), 0)
        except Exception as e: out.append(f'(no window list: {e})')
        return out

    w = M.MainWindow(); w.show(); app.processEvents()
    w.load([os.path.join('assets', 'example_plan.pdf')], index=1); app.processEvents()
    print('after open:', *windows(), sep='\n  ')
    prof = Profile(name='check'); prof.inches_per_pt = 48 / 72
    from planclean.gui.tour import Tour
    x0, y0, x1, y1 = Tour.EX_BOX
    t0 = time.time(); seen = []
    def watch():
        for line in windows():
            if line not in seen: seen.append(line); print(f'  {time.time() - t0:5.1f}s new window: {line}')
        if w.result is not None or time.time() - t0 > 300:
            print(f'clean took {time.time() - t0:.1f} s; kind={w.result and w.result.stats.get("kind")} '
                  f'symbols={w.result and len(w.result.symbols)} texts={w.result and len(w.result.texts)}')
            app.quit()
    timer = QTimer(); timer.timeout.connect(watch); timer.start(250)
    w.run_pdf_job(os.path.abspath(os.path.join('assets', 'example_plan.pdf')), 1, (x0, y0, x1, y1), prof, 'plan')
    app.exec()
    print('at the end:', *windows(), sep='\n  ')
    stray = [l for l in seen if l.startswith('qt ') and not l.startswith('qt MainWindow')]
    if w.result is None or stray:
        print('PROBLEM:', 'no result' if w.result is None else f'stray windows {stray}'); sys.exit(1)


if __name__ == '__main__':   # the cleanup process re-imports this file: only run here
    main()
