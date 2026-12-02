"""B-80 check: tick every folder of a big case, filter ".jpg" and sort by Name
(descending), and print what the File Browser shows over time: the table
row count, the status line, the busy strip above the table, and whether the
filter row and header sort are on. Ends by checking the result against
every listed path.

    venv/bin/python scripts/lazy_browser_big_check.py ZIP CASE_DIR [after|during|scroll|open]

after:  filter and sort once the list is in; during: try them while it is
listed; scroll: scroll the full list to its middle and end; open: just
open the case and print the case-open time in the status bar. CASE_DIR should
be a scratch folder (the app writes its caches there), never a real case's.
Settings go to a harness profile, not the examiner's."""
import os, sys, time, importlib.util
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]
ZIP = CASE = None

def main():
    global ZIP, CASE
    ZIP, CASE = sys.argv[1], sys.argv[2]
    del sys.argv[1:3]
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    app = QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_b80', os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    m._SETTINGS_ORG, m._SETTINGS_APP = 'KlasScriptsHarness', 'FFS Explorer harness'
    os.makedirs(CASE, exist_ok=True)
    from PySide6.QtWidgets import QMessageBox, QDialog
    for n in ('question','warning','information','critical'):
        setattr(QMessageBox, n, staticmethod(lambda *a, _n=n, **k: (print('DIALOG', _n, a[1:3], flush=True), QMessageBox.StandardButton.No)[1]))
    QDialog.exec = lambda self, *a: (print('DIALOG exec', type(self).__name__, flush=True), 0)[1]
    QMessageBox.exec = lambda self, *a: (print('DIALOG mbox', self.text()[:120], flush=True), 0)[1]
    m.FastZipBrowser._get_or_ask_case_dir = lambda self, z: CASE
    m.FastZipBrowser._open_process_dialog_for_new_case = lambda self: None
    w = m.FastZipBrowser(); w.resize(1400, 900); w.show()
    T0=[time.time()]; last=[None]
    def pump(cond, limit, step=0.01):
        t = time.time() + limit
        while not cond() and time.time() < t:
            app.processEvents(); time.sleep(step)
            fm = getattr(w, 'file_model', None)
            cur = (w.table_status_label.text(), w.status_bar.currentMessage(), fm.rowCount() if fm else -1, getattr(fm,'complete',None), (w._job_slot.isVisible() and w._job_label.text()[:70], w._job_bar.isVisible() and w._job_bar.value()//100), w.filter_input.isEnabled(), w.file_view.horizontalHeader().sectionsClickable())
            if cur != last[0]:
                last[0] = cur; print(f'  t={time.time()-T0[0]:6.2f} rows={cur[2]:>9,} complete={cur[3]} label={cur[0]!r} bar={cur[1]!r} busy={cur[4]} filt_on={cur[5]} hdr={cur[6]}', flush=True)
        return cond()
    t0 = time.time(); w.start_loading(ZIP)
    print('loading', flush=True)
    assert pump(lambda: getattr(w, '_metadata_ready_fired', False), 900), 'no metadata'
    pump(lambda: not w._case_opening, 300)
    print('case-open slot:', repr(w._job_label.text()), flush=True)
    if len(sys.argv) > 1 and sys.argv[1] == 'open':
        pump(lambda: False, 5)
        print('after 5 s more:', repr(w._job_label.text()), '| bar', repr(w.status_bar.currentMessage()), flush=True)
        os._exit(0)
    pump(lambda: False, 5)
    print(f'opened in {time.time()-t0:.1f}s; folders={len(w.folder_map):,}')
    scen = sys.argv[1] if len(sys.argv) > 1 else 'after'
    w._checked_folders = set(w.folder_map); w._checked_files = set()
    T0[0]=time.time(); print('TICK ALL', flush=True)
    w._rebuild_file_view_from_checked()
    model = w.file_model
    if scen == 'during':
        pump(lambda: model.rowCount() > 0, 60)
        print('first page rows', model.rowCount(), 'complete', model.complete)
        print('FILTER+SORT at', round(time.time()-T0[0],2), flush=True); w.filter_input.setText('.jpg'); w._apply_filter()
        w.proxy_model.sort(1, Qt.SortOrder.DescendingOrder)
    pump(lambda: model.complete, 300)
    pump(lambda: False, 3)
    print(f'listed {len(model._paths):,} paths; rows={model.rowCount():,} proxy={w.proxy_model.rowCount():,} status={w.table_status_label.text()!r}')
    if scen == 'scroll':
        v = w.file_view; sb = v.verticalScrollBar()
        print('scrollmode', v.verticalScrollMode(), 'sb max', sb.maximum(), flush=True)
        for frac in (0.5, 1.0):
            sb.setValue(int(sb.maximum()*frac)); pump(lambda: False, 1)
            top = v.rowAt(0); bot = v.rowAt(v.viewport().height()-2)
            idx = w.proxy_model.index(bot if bot >= 0 else w.proxy_model.rowCount()-1, 1)
            print(f'  scroll {frac}: top={top:,} bottom={bot:,} of {w.proxy_model.rowCount():,} cell={idx.data()!r}', flush=True)
        os._exit(0)
    if scen == 'after':
        print('FILTER+SORT at', round(time.time()-T0[0],2), flush=True); w.filter_input.setText('.jpg'); w._apply_filter()
        w.proxy_model.sort(1, Qt.SortOrder.DescendingOrder)
    pump(lambda: False, 60)
    pump(lambda: ' (filter' not in w.table_status_label.text() or 'filtered)' in w.table_status_label.text(), 300)
    pump(lambda: False, 5)
    names = [model._row(i)[0][0] for i in model._vis]
    want = sum(1 for i in range(len(model._paths)) if '.jpg' in model._row(i)[0][0].casefold() or any('.jpg' in str(c).casefold() for c in model._row(i)[0]))
    print(f'shown={len(model._vis):,} expected_match={want:,} proxy={w.proxy_model.rowCount():,} vheader={w.file_view.verticalHeader().count():,} sorted_desc={names == sorted(names, key=str.lower, reverse=True)}')
    print('status', repr(w.table_status_label.text()), '| bar', repr(w.status_bar.currentMessage()))
    print('filter args', w._current_filter_args())
    os._exit(0)

if __name__ == '__main__':
    main()
