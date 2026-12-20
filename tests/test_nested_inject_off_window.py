"""After Process Case unpacks archives, their records are read and the
injection plan made off the window thread (_on_nested_extraction_done);
only applying it runs on the window thread. Read there, it froze the window
1.2 s on IOS17 (v0.50.133 exe, 2026-12-08). If the file list changed
meanwhile, or the read failed, the plan is worked out again on the window
thread rather than skipped (the archives must still reach the tree)."""
import importlib.util
import os
import sys
import threading
import time
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import process_results  # the window code these tests drive moved here (step 2m)


def _main():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_nested',
                                                  os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m, app


def _drain(app, cond, limit=10):
    t = time.time() + limit
    while not cond() and time.time() < t:
        app.processEvents()
        time.sleep(0.005)
    assert cond()


def _window(m, applied):
    w = SimpleNamespace(_case_dir='case', full_metadata=object())

    def apply():
        applied.append((threading.current_thread() is threading.main_thread(),
                        w.__dict__.get('_prefetched_nested_plan')))
    w._apply_nested_extraction = apply
    return w


def test_read_off_the_window_thread_applied_on_it(monkeypatch):
    m, app = _main()
    read_on = []
    monkeypatch.setattr(process_results, '_read_nested_archives',
                        lambda case: read_on.append(threading.current_thread()) or ['a'])
    monkeypatch.setattr(process_results, '_nested_inject_plan', lambda archives, meta: {'plan': archives})
    applied = []
    w = _window(m, applied)
    m.FastZipBrowser._on_nested_extraction_done(w)
    assert applied == []                         # nothing done on the window thread yet
    _drain(app, lambda: applied)
    assert read_on and read_on[0] is not threading.main_thread()
    assert applied == [(True, {'plan': ['a']})]


def test_file_list_changed_meanwhile_worked_out_again(monkeypatch):
    m, app = _main()
    applied = []
    w = _window(m, applied)
    monkeypatch.setattr(process_results, '_read_nested_archives', lambda case: ['a'])

    def plan(archives, meta):
        w.full_metadata = object()               # replaced while the worker ran
        return {'plan': archives}
    monkeypatch.setattr(process_results, '_nested_inject_plan', plan)
    m.FastZipBrowser._on_nested_extraction_done(w)
    _drain(app, lambda: applied)
    assert applied == [(True, None)]             # applied, its plan made again there


def test_failed_read_still_applies(monkeypatch):
    m, app = _main()
    applied = []
    w = _window(m, applied)

    def boom(case):
        raise OSError('gone')
    monkeypatch.setattr(process_results, '_read_nested_archives', boom)
    m.FastZipBrowser._on_nested_extraction_done(w)
    _drain(app, lambda: applied)
    assert applied == [(True, None)]


def test_new_archives_in_a_ticked_folder_all_ticked_each_parent_looked_up_once():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QStandardItem, QStandardItemModel
    m, _app = _main()
    F = m.FastZipBrowser
    model = QStandardItemModel()
    root = QStandardItem('/')
    model.invisibleRootItem().appendRow(root)

    def folder(parent, path):
        it = QStandardItem(path.rsplit('/', 1)[-1])
        it.setData(path, Qt.ItemDataRole.UserRole)
        parent.appendRow(it)
        return it
    docs = folder(root, 'Docs')
    folder(docs, 'Docs/a.txt')
    other = folder(root, 'Other')
    folder(other, 'Other/x')            # not ticked: its new archives stay unticked

    inserted, lookups = [], []
    w = SimpleNamespace(tree_model=model, _checked_folders={'Docs', 'Docs/a.txt', 'Other'},
                        _nested_archive_map={})

    def inject():
        w._nested_archive_map = {p: {} for p in
                                 ('Docs/one.zip', 'Docs/two.zip', 'Docs/three.zip', 'Other/o.zip')}
    w._inject_nested_archives = inject
    w._item_has_placeholder = lambda item: F._item_has_placeholder(w, item)
    w._find_tree_item = lambda path, root_item=None: (lookups.append(path),
                                                      F._find_tree_item(w, path, root_item))[1]
    w._insert_tree_folder_items = lambda parent, items: inserted.extend(items)
    w._rebuild_file_view_from_checked = lambda **kw: None
    F._apply_nested_extraction(w)
    assert sorted(lookups) == ['Docs', 'Other']
    ticked = {p for p, state in inserted if state == Qt.CheckState.Checked}
    assert ticked == {'Docs/one.zip', 'Docs/two.zip', 'Docs/three.zip'}
    assert {'Docs/one.zip', 'Docs/two.zip', 'Docs/three.zip'} <= w._checked_folders
    assert ('Other/o.zip', Qt.CheckState.Unchecked) in inserted


def test_new_folders_go_in_sorted_in_batches():
    """_insert_tree_folder_items: new folders land in sorted place among the
    existing ones, one insertRows per run (not one insert per folder, which
    froze the window 6.7 s after unpacking IOS17, v0.50.152 test); a folder
    already there is not added twice; a parent not expanded yet (only its
    placeholder) is left for its expansion to build."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QStandardItem, QStandardItemModel
    m, _app = _main()
    F = m.FastZipBrowser
    model = QStandardItemModel()
    root = QStandardItem('/')
    model.invisibleRootItem().appendRow(root)

    def folder(parent, path):
        it = QStandardItem(path.rsplit('/', 1)[-1])
        it.setData(path, Qt.ItemDataRole.UserRole)
        parent.appendRow(it)
        return it
    for p in ('b', 'd', 'f'):
        folder(root, p)
    unexpanded = folder(root, 'g')
    ph = QStandardItem()
    ph.setData(m._TREE_PLACEHOLDER, Qt.ItemDataRole.UserRole)
    unexpanded.appendRow(ph)

    calls = []
    real_insert = root.insertRows

    class _View:
        def setUpdatesEnabled(self, on):
            pass
    w = SimpleNamespace(tree_view=_View(), _tree_populating=False)
    w._item_has_placeholder = lambda item: F._item_has_placeholder(w, item)

    def new_item(path, state):
        it = QStandardItem(path)
        it.setData(path, Qt.ItemDataRole.UserRole)
        it.setCheckable(True)
        it.setCheckState(state)
        return it
    w._new_tree_folder_item = new_item
    w._insert_tree_folder_item = lambda *a: calls.append(('one', a))
    U = Qt.CheckState.Unchecked
    F._insert_tree_folder_items(w, root, [(p, U) for p in ('e', 'a', 'c', 'd', 'h', 'e2')])
    kids = [root.child(r).data(Qt.ItemDataRole.UserRole) for r in range(root.rowCount())]
    assert kids == ['a', 'b', 'c', 'd', 'e', 'e2', 'f', 'g', 'h']
    assert not calls                                  # the batch path, not one by one
    F._insert_tree_folder_items(w, unexpanded, [('g/x', U)])
    assert unexpanded.rowCount() == 1                 # still only its placeholder
    assert w._tree_populating is False

