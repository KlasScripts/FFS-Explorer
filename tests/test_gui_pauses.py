"""Work the window waits for, or does itself, stays short (2026-11-21):
the search-index load stops when asked, the hex reader stops between
chunks instead of being killed, the last search hits are added in slices,
and a report sort runs off the window thread."""
import os
import time
from contextlib import closing

import msgpack
import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def test_search_index_load_stops_when_asked(tmp_path):
    import keyword_search as ks
    from db_utils import _open_cache_db, save_blob
    entries = [(f'f/{i}.bin', i * 10, 10) for i in range(200_000)]
    with closing(_open_cache_db(str(tmp_path))) as db:
        save_blob(db, 'search_entries', ks._SEARCH_ENTRIES_VERSION,
                  msgpack.packb(entries, use_bin_type=True))
    w = ks.SearchIndexWorker('unused.zip', case_dir=str(tmp_path))
    assert len(w._load_from_db()) == 200_000
    w.stop()
    assert w._load_from_db() is None             # stopped at the first 20k check
    got = []
    w.entries_ready.connect(got.append)
    w.run()
    assert got == []                             # nothing handed to the window


def test_hex_reader_is_set_aside_not_waited_for():
    from hex_viewer import HexViewerMixin

    class Worker:
        def isRunning(self):
            return True

        def wait(self):
            raise AssertionError('the window waited for the hex reader')

        def terminate(self):
            raise AssertionError('the hex reader was killed')

    class Window(HexViewerMixin):
        def __init__(self):
            self.retired = []
            self._hex_worker = Worker()

        def _retire_worker(self, w):
            self.retired.append(w)

    win = Window()
    old = win._hex_worker
    win._stop_hex_worker()
    assert win.retired == [old] and win._hex_worker is None


def test_case_open_never_terminates_a_thread():
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'ffs-explorer.py'), encoding='utf-8').read()
    assert '_hex_worker.terminate()' not in src


def test_last_hits_go_in_in_slices_then_the_search_finishes():
    """Each slice of _flush_live_hits gives the window back within about
    _FLUSH_SLICE_S; the finish step runs once, after the last hit."""
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    import keyword_search as ks

    class View:
        def setUpdatesEnabled(self, v):
            pass

    class Win:
        _FLUSH_SLICE_S = ks.KeywordSearchMixin._FLUSH_SLICE_S
        for _n in ('_flush_live_hits', '_after_hits_added', '_run_after_hits_added',
                   '_on_db_loader_rows'):
            locals()[_n] = getattr(ks.KeywordSearchMixin, _n)

        def __init__(self):
            self.search_results_view = View()
            self._live_hit_buffer = []
            self._live_hit_flush_scheduled = False
            self._after_hits_added_cbs = []
            self.added = 0
            self.slices = []

        def _search_add_hit(self, *a, **k):
            self.added += 1
            t = time.perf_counter()       # a hit costs a little window time
            while time.perf_counter() - t < 0.00002:
                pass

        def _search_apply_counts(self):
            pass

    w = Win()
    finished = []
    for start in range(0, 60_000, 200):     # the saved-search loader's batches
        w._on_db_loader_rows([(f'f{i}', i, 'ctx') for i in range(start, start + 200)])
    w._after_hits_added(lambda: finished.append(w.added))
    assert w.added == 0 and finished == []  # nothing added while the batches arrived
    longest, deadline = 0.0, time.monotonic() + 60
    while not finished and time.monotonic() < deadline:
        t = time.perf_counter()
        app.processEvents()
        longest = max(longest, time.perf_counter() - t)
    assert finished == [60_000]
    assert longest < 0.25, f'one slice held the window {longest:.2f} s'


def _report_model(tmp_path, n=200_000):
    import random
    import sqlite3
    from artifact_viewer import ArtifactTableModel
    db = str(tmp_path / 'caseresults.db')
    c = sqlite3.connect(db)
    c.execute('CREATE TABLE "artifact_x" (message TEXT, ts INTEGER)')
    rnd = random.Random(1)
    c.executemany('INSERT INTO "artifact_x" VALUES (?,?)',
                  ((f'm{rnd.randrange(10**9):09d}', i) for i in range(n)))
    c.commit()
    c.close()
    m = ArtifactTableModel()
    conn = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
    ids = [r[0] for r in conn.execute('SELECT rowid FROM "artifact_x"')]
    m.load_from_db(conn, 'artifact_x', ['message', 'ts'], ids)
    return m, db


def _wait(app, cond, secs=60):
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)


def test_report_sort_runs_off_the_window_thread_and_keeps_the_selection(tmp_path):
    import sqlite3
    from PySide6.QtCore import Qt, QItemSelectionModel
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    m, db = _report_model(tmp_path)
    sel = QItemSelectionModel(m)
    picked = m._rowids[12_345]
    sel.setCurrentIndex(m.index(12_345, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect)
    busy = []
    m.sort_busy.connect(busy.append)
    t = time.perf_counter()
    m.sort(0, Qt.SortOrder.AscendingOrder)
    assert time.perf_counter() - t < 0.1          # the window is not held
    assert m._rowids[12_345] == picked            # old order until it is done
    _wait(app, lambda: busy == [True, False])
    want = [r[0] for r in sqlite3.connect(db).execute(
        'SELECT rowid FROM "artifact_x" ORDER BY "message" ASC')]
    assert m._rowids == want
    cur = sel.currentIndex()
    assert cur.isValid() and m._rowids[cur.row()] == picked   # still on the same record


def test_a_filter_during_a_sort_wins(tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    m, _db = _report_model(tmp_path, n=100_000)
    m.sort(0, Qt.SortOrder.DescendingOrder)
    m.apply_rowids([5, 3, 1])                     # a filter result lands first
    _wait(app, lambda: not m._sort_workers)
    app.processEvents()
    assert m._rowids == [5, 3, 1]


def test_file_browser_lists_are_kept_until_its_rows_change():
    """(15,000 rows: below FileTableModel._BACKGROUND_SORT_MIN, so the sort
    here is done at once.) Switching to the Media Browser checked every File Browser row each
    time: 10 s on 2.19 million rows (2026-11-21). The list is now kept by
    the model until its rows change (added, filtered, sorted)."""
    import importlib.util
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location('ffs_main_pauses', os.path.join(root, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    model = m.FileTableModel(['Name', 'Size (Bytes)'])
    model.append_rows_batch([([f'f{i:06d}.jpg', str(i)], f'd/f{i:06d}.jpg', -1) for i in range(15_000)])
    calls = []

    def compute():
        calls.append(1)
        return tuple(r[1] for r in model._rows)
    first = model.cached('media', 'k', compute)
    again = model.cached('media', 'k', compute)
    assert again is first and len(calls) == 1                 # reused while unchanged
    assert model.row_of_path('d/f014999.jpg') == 14_999
    model.sort(1, Qt.SortOrder.DescendingOrder)                # rows reordered
    assert model.cached('media', 'k', compute)[0] == 'd/f014999.jpg' and len(calls) == 2
    assert model.row_of_path('d/f014999.jpg') == 0
    assert model.cached('media', 'other key', compute) and len(calls) == 3
    model.set_filter('')                                       # rows replaced
    assert model.cached('media', 'other key', compute) and len(calls) == 4


def test_media_flags_and_path_list_kept_as_rows_arrive():
    """The media list and the path list are kept as rows come in, so a
    tab switch or a selection only reads them; a sort rebuilds them once;
    nothing is counted twice."""
    import importlib.util
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location('ffs_main_flags', os.path.join(root, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    model = m.FileTableModel(['Name', 'Size (Bytes)'])
    model.append_rows_batch([(['dir', '0'], 'd', 3)])                      # a folder, before the flagger
    model.set_row_flagger(lambda r: r[2] < 0 and r[1].endswith('.jpg'), 'k')
    for start in range(0, 3000, 500):
        model.append_rows_batch([([f'f{i}', '1'], f'd/f{i:04d}.{"jpg" if i % 3 == 0 else "txt"}', -1)
                                 for i in range(start, start + 500)])
    media, files = model.flagged_rows()
    assert files == 3000 and len(media) == 1000 and media[0] == 'd/f0000.jpg'
    assert model.row_of_path('d/f2999.txt') == 3000 and len(model._path_list) == 3001
    model.sort(1, Qt.SortOrder.DescendingOrder)
    media2, files2 = model.flagged_rows()
    assert files2 == 3000 and sorted(media2) == sorted(media)
    assert list(media2) == [r[1] for r in model._rows if r[1].endswith('.jpg')]   # in the new order
    assert model.row_of_path('d/f2997.jpg') == [r[1] for r in model._rows].index('d/f2997.jpg')
    model.set_filter('')                                                   # rows put back
    assert model.flagged_rows()[1] == 3000 and len(model._path_list) == 3001


def _main_module():
    import importlib.util
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location('ffs_main_ticks', os.path.join(root, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_names_and_paths_search_uses_scope_without_reading_contents(monkeypatch, tmp_path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtWidgets import QApplication, QMenu
    import keyword_search

    app = QApplication.instance() or QApplication([])
    m = _main_module()
    browser = m.FastZipBrowser()
    browser.zip_path = '/unused.zip'
    browser._case_dir = None
    browser._adapter = m.FfsAdapter(m.FfsAdapter.FORMAT_ZIP_EXTRAS, 'Dump', '')
    user_file, code_file = 'data/user/10/example/base.apk', 'data/app/example/base.apk'
    browser.full_metadata = {user_file: {}, code_file: {}}
    folder = 'data/user/10/example'
    browser.folder_map = {folder: [user_file], 'data/app/example': [code_file]}

    def unexpected(*args, **kwargs):
        raise AssertionError('name search opened a content scanner or dialog')

    def search_and_wait():
        browser._start_keyword_search()
        deadline = time.monotonic() + 5
        while not browser.search_btn.isEnabled() and time.monotonic() < deadline:
            app.processEvents()
        assert browser.search_btn.isEnabled()
        assert not browser.search_stop_btn.isEnabled()

    def switch_layout(label):
        chooser = browser.search_layout_combo
        chooser.setCurrentIndex(chooser.findText(label))
        deadline = time.monotonic() + 5
        while not chooser.isEnabled() and time.monotonic() < deadline:
            app.processEvents()
        assert chooser.isEnabled()
        assert chooser.currentText() == label

    monkeypatch.setattr(keyword_search, 'KeywordSearchWorker', unexpected)
    monkeypatch.setattr(keyword_search, 'SearchProgressDialog', unexpected)
    try:
        assert [browser.search_scope_combo.itemText(i) for i in range(4)] == [
            'All User Data', 'App User Data', 'All Data', 'Selected Data',
        ]
        assert browser.search_scope_combo.currentData() == 'user_data'
        browser.search_mode_combo.setCurrentIndex(1)
        assert browser.search_scope_combo.currentData() == 'all'
        browser.search_field.setText('base.apk')
        search_and_wait()
        assert set(browser._search_file_hits) == {'Dump/' + user_file, 'Dump/' + code_file}

        browser.search_scope_combo.setCurrentIndex(0)
        search_and_wait()
        assert list(browser._search_file_hits) == ['Dump/' + user_file]

        browser.search_scope_combo.setCurrentIndex(1)
        browser.search_field.setText('user/10/example')
        search_and_wait()
        assert set(browser._search_file_hits) == {'Dump/' + folder, 'Dump/' + user_file}
        assert browser._current_search_db_key.endswith('App Data, names and paths')
        model = browser.search_results_model
        assert [model.horizontalHeaderItem(i).text() for i in range(model.columnCount())] == [
            'Name', 'Type', 'Path',
        ]
        assert model.rowCount() == 2
        assert {tuple(model.item(row, i).text() for i in range(3)) for row in range(2)} == {
            ('example', 'Folder', folder), ('base.apk', 'File', user_file),
        }
        assert all(model.item(row, 0).rowCount() == 0 for row in range(2))
        assert not browser.search_results_view.rootIsDecorated()

        browser.search_field.setText(r'user\10/example')
        search_and_wait()
        assert set(browser._search_file_hits) == {'Dump/' + folder, 'Dump/' + user_file}
        for row in range(2):
            path_cell = model.item(row, 2)
            start, end = path_cell.data(Qt.ItemDataRole.UserRole)
            assert path_cell.text()[start:end] == 'user/10/example'

        opened = []
        monkeypatch.setattr(browser, 'navigate_tree_to_path', opened.append)
        view = browser.search_results_view
        proxy = view.model()
        header = view.header()
        header.sectionClicked.emit(0)
        assert [proxy.index(i, 0).data() for i in range(2)] == ['base.apk', 'example']
        header.sectionClicked.emit(0)
        assert [proxy.index(i, 0).data() for i in range(2)] == ['example', 'base.apk']
        browser._on_search_results_double_clicked(proxy.index(0, 0))
        assert opened == []          # Table: double-click opens nothing

        menu = browser._search_type_menu()
        next(a for a in menu.actions() if a.text() == 'Files').trigger()
        assert proxy.rowCount() == 1 and proxy.index(0, 2).data() == user_file
        next(a for a in menu.actions() if a.text() == 'Folders').trigger()
        assert proxy.rowCount() == 1 and proxy.index(0, 2).data() == folder
        browser._checked_files = {user_file}
        browser._selected_only_mode = True

        class ChooseFolderMenu(QMenu):
            def exec(self, _pos):
                return next(a for a in self.actions() if a.text() == 'Show in File Browser')

        with monkeypatch.context() as patch:
            patch.setattr(view, 'indexAt', lambda _: proxy.index(0, 0))
            patch.setattr(keyword_search, 'QMenu', ChooseFolderMenu)
            browser._on_search_results_context_menu(QPoint())
        assert opened == [folder]
        assert not browser._selected_only_mode
        assert browser._checked_files == {user_file}
        next(a for a in menu.actions() if a.text() == 'All').trigger()
        assert proxy.rowCount() == 2
        next(a for a in menu.actions() if a.text() == 'Sort A to Z').trigger()
        assert [proxy.index(i, 1).data() for i in range(2)] == ['File', 'Folder']
        header.sectionClicked.emit(2)
        assert [proxy.index(i, 2).data() for i in range(2)] == [folder, user_file]
        menu.deleteLater()

        browser._checked_files = {user_file}
        browser.search_scope_combo.setCurrentIndex(3)
        browser.search_field.setText('base.apk')
        search_and_wait()
        assert list(browser._search_file_hits) == ['Dump/' + user_file]

        browser._refresh_search_scope_combo([{'id': 1, 'name': 'App files', 'count': 1}])
        browser.search_mode_combo.setCurrentIndex(0)
        assert browser.search_scope_combo.currentData() == 'user_data'
        monkeypatch.setattr(browser, '_get_ui_paths_for_search_scope', lambda _: [code_file])
        browser._set_search_scope_by_label('BM: App files, names and paths')
        search_and_wait()
        assert list(browser._search_file_hits) == ['Dump/' + code_file]

        browser._case_dir = str(tmp_path)
        browser.search_scope_combo.setCurrentIndex(2)
        search_and_wait()
        db_key = browser._current_search_db_key
        assert browser._load_search_from_db(db_key)
        deadline = time.monotonic() + 5
        while model.rowCount() != 2 and time.monotonic() < deadline:
            app.processEvents()
        assert model.rowCount() == 2
        assert {model.item(row, 2).text() for row in range(2)} == {user_file, code_file}

        guid = '036E363A-EDC5-4A3E-B440-3EB20331A7FA'
        plist = f'mobile/Containers/Data/Application/{guid}/.com.apple.mobile_container_manager.metadata.plist'
        bundle_path = plist.replace(guid, 'com.apple.reminders')
        browser._adapter = m.FfsAdapter(m.FfsAdapter.FORMAT_CELLEBRITE, 'filesystem1', '', True)
        browser.guid_to_bundle = {guid: 'com.apple.reminders'}
        browser.full_metadata = {plist: {}}
        browser.folder_map = {}
        browser.search_field.setText(bundle_path)
        search_and_wait()
        physical = 'filesystem1/private/var/' + plist
        assert list(browser._search_file_hits) == [physical]
        assert model.item(0, 2).text() == bundle_path
        assert model.item(0, 2).toolTip() == plist
        assert browser._search_row_ui_path(model.item(0, 0)) == plist
        browser.search_field.setText(plist)
        search_and_wait()
        assert list(browser._search_file_hits) == [physical]
        assert model.item(0, 2).text() == plist
        assert browser.search_layout_combo.currentText() == 'Table'
        switch_layout('Tree')
        assert browser.search_results_view.rootIsDecorated()
        assert list(browser._search_file_hits) == [physical]
        switch_layout('Table')
        assert browser.search_results_model is model
        assert model.item(0, 2).text() == plist

        browser._set_search_scope_by_label('all files, media metadata only, no app folders')
        assert browser.search_scope_combo.currentData() == 'user_data'
        assert browser.search_mode_combo.currentData() == 'keyword'
        model.clear()
        browser._search_file_items.clear()
        browser._search_folder_items.clear()
        browser._search_reset_hit_store()
        browser._set_search_results_layout(False)
        browser._current_search_db_key = 'base'
        name = 'Dump/' + user_file
        hits = [(12, '[base]'), (32, 'other [base]')]
        browser._search_add_file_hits(name, hits)
        assert [model.horizontalHeaderItem(i).text() for i in range(model.columnCount())] == [
            'Name', 'Hits', 'Context', 'Offset',
        ]
        assert browser.search_results_view.rootIsDecorated()
        file_item = browser._search_file_items[name]
        assert file_item.parent() is not None
        assert file_item.rowCount() == 1
        browser._search_show_hits(file_item, name)
        assert file_item.rowCount() == 2
        assert browser.search_layout_combo.currentText() == 'Tree'

        switch_layout('Table')
        table = browser.search_results_view.model()
        assert table.rowCount() == 1
        assert [table.index(0, i).data() for i in range(4)] == ['base.apk', 2, 'base', '12']
        assert browser._search_file_hits[name] == hits
        assert not browser.search_results_view.rootIsDecorated()

        switch_layout('Tree')
        assert browser.search_results_model is model
        assert browser._search_file_items[name] is file_item
        assert file_item.rowCount() == 2
    finally:
        browser.zip_path = None
        browser.close()


def test_search_progress_stops_animating_without_a_file_count():
    from PySide6.QtWidgets import QApplication
    from keyword_search import SearchProgressDialog

    app = QApplication.instance() or QApplication([])
    dialog = SearchProgressDialog('test')
    assert dialog._bar.maximum() == 0
    dialog.mark_finished(0, 0)
    assert dialog._bar.maximum() == dialog._bar.value() == 1


def test_ticks_same_result_without_walking_every_file():
    """Ticking a big folder walked every folder's whole child list (22.7 s
    for the root of 2.19 million entries, 2026-11-21). The descendant
    folders, the dropped single-file ticks and the half-ticked folders
    are the same as the old walk gives."""
    import random
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    m = _main_module()
    rnd = random.Random(7)
    fm = {'': []}

    def add(parent, depth):
        for i in range(rnd.randint(1, 4)):
            name = f'{parent}/d{i}' if parent else f'd{i}'
            if depth < 6 and rnd.random() < 0.6:
                fm[parent].append(name)
                fm[name] = []
                add(name, depth + 1)
            else:
                fm[parent].append(name + '.txt')
    add('', 0)
    win = m.FastZipBrowser.__new__(m.FastZipBrowser)
    win.folder_map = fm
    folders = list(fm)

    def old_descendants(root):
        seen, out, stack = {root}, [root], [root]
        while stack:
            for c in fm.get(stack.pop(), ()):
                if c in fm and c not in seen:
                    seen.add(c); out.append(c); stack.append(c)
        return out
    for root in folders:
        assert set(m.FastZipBrowser._descendant_folders(win, root)) == set(old_descendants(root))
    files = [c for k in fm for c in fm[k] if c not in fm]
    for _ in range(200):
        path = rnd.choice(folders)
        win._checked_files = set(rnd.sample(files, min(len(files), 8)))
        expect = set(win._checked_files)
        for d in old_descendants(path):
            for c in fm.get(d, []):
                if c not in fm:
                    expect.discard(c)
        m.FastZipBrowser._drop_ticked_files_under(win, path)
        assert win._checked_files == expect
        # half ticks: the same as the old walk over every ticked folder
        checked = set()
        for top in rnd.sample(folders, 3):
            checked.update(old_descendants(top))      # a full tick, as the app keeps it
        win._checked_folders = checked
        m.FastZipBrowser._recompute_partial_folders(win)
        got = win._partial_folders
        want = set()
        for p in list(checked) + list(win._checked_files):
            cur = p
            while True:
                cur = cur.rsplit('/', 1)[0] if '/' in cur else ''
                if cur in checked:
                    break
                want.add(cur)
                if cur == '':
                    break
        assert got == want


def test_main_window_builds():
    """The main window is built once with no case (the File Browser's first
    model is set before its view exists): a start-up crash there on
    2026-11-21 was caught by hand, not by a test."""
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    m = _main_module()
    w = m.FastZipBrowser()
    try:
        assert w.file_view.updatesEnabled() and w.file_model.rowCount() == 0
    finally:
        w.close()
        w.deleteLater()


def test_background_file_sort_gives_the_same_order():
    """A big File Browser sort runs in the background (chunks merged),
    with exactly the order list.sort gives, ties kept in place; the visible
    rows follow; a sort superseded, or rows changed meanwhile, never lands
    stale (2026-11-21: 1.56 million rows held the window for seconds)."""
    import random
    import time as _t
    from operator import itemgetter
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    m = _main_module()
    rnd = random.Random(5)
    rows = [([f'n{rnd.randrange(500):03d}', str(rnd.randrange(50))], f'p{i}', -1) for i in range(120_000)]
    # the chunked sorter, both directions and two levels, against list.sort
    for steps in ([(lambda r: r[0][0], False)], [(lambda r: r[0][0], True)],
                  [(lambda r: int(r[0][1]), True), (lambda r: r[0][0], False)]):
        want = list(rows)
        for key, rev in steps:
            want.sort(key=key, reverse=rev)
        vis = rows[::3]
        got_all, got_vis = m._sorted_rows(list(rows), vis, steps)
        assert got_all == want
        keep = {id(r) for r in vis}
        assert got_vis == [r for r in want if id(r) in keep]

    model = m.FileTableModel(['Name', 'Size (Bytes)'])
    model.append_rows_batch(rows)
    model.set_row_flagger(lambda r: r[0][1].endswith('7'), 'k')
    busy = []
    model.sort_busy.connect(busy.append)
    t = _t.perf_counter()
    model.sort(1, Qt.SortOrder.DescendingOrder)
    assert _t.perf_counter() - t < 0.2                       # the window is not held
    deadline = _t.monotonic() + 60
    while busy != [True, False] and _t.monotonic() < deadline:
        app.processEvents()
        _t.sleep(0.01)
    want = sorted(rows, key=lambda r: r[0][0].lower(), reverse=True)
    assert model._all_rows == want and model._rows == want
    # the media flags and path list came with the sort, in the new order
    assert model._flag_state is not None and model._path_list is not None
    assert model.flagged_rows() == (tuple(r[1] for r in want if r[0][1].endswith('7')), len(want))
    assert model._path_list == [r[1] for r in want]
    # a newer sort wins over one still running
    model.sort(1, Qt.SortOrder.AscendingOrder)
    model.sort(2, Qt.SortOrder.AscendingOrder)
    busy.clear()
    deadline = _t.monotonic() + 60
    while len(busy) < 2 and _t.monotonic() < deadline:
        app.processEvents()
        _t.sleep(0.01)
    for _ in range(50):
        app.processEvents()
        _t.sleep(0.01)
    key = model._sort_key_for_column(1)
    assert model._all_rows == sorted(want, key=key)


def test_ticked_folders_sorted_in_the_background_same_order():
    """Ticking the root sorted its 475,533 folders on the window thread
    (0.4-1.2 s, 2026-11-21). They are sorted in the background now, in
    exactly sorted()'s order, and a view replaced meanwhile never fills."""
    import random
    import time as _t
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    m = _main_module()
    rnd = random.Random(11)
    parts = ['a', 'a-b', 'a b', 'A', 'é', 'z', '_x', 'a.b', '0']
    paths = list({'/'.join(rnd.choice(parts) + str(rnd.randrange(30))
                           for _ in range(rnd.randint(1, 5))) for _ in range(130_000)})
    assert m._sorted_chunked(list(paths)) == sorted(paths)
    assert m._sorted_chunked([]) == []

    win = m.FastZipBrowser.__new__(m.FastZipBrowser)
    for gen_after, should_run in ((1, True), (2, False)):
        win._load_gen = 1
        folders, extra = list(paths), list(paths[:500])
        ran = []
        t = _t.perf_counter()
        m.FastZipBrowser._sort_lists_then(win, (folders, extra), 1, lambda: ran.append(1))
        assert _t.perf_counter() - t < 0.2              # the window is not held
        win._load_gen = gen_after                       # 2: a newer view replaced it
        deadline = _t.monotonic() + 30
        while _t.monotonic() < deadline and not ran:
            QCoreApplication.processEvents()
            _t.sleep(0.01)
            if not should_run and _t.monotonic() > deadline - 25:
                break
        assert bool(ran) == should_run
        if should_run:
            assert folders == sorted(paths) and extra == sorted(paths[:500])


def test_root_descendants_of_a_big_case_are_every_folder():
    """Ticking the root of a case with over 5000 folders takes every folder
    name with no walk (0.13-0.35 s of child-list reads on 475,233
    folders, 2026-11-21): the same folders the walk finds, since the
    folder tree links every folder up to the root."""
    import sys
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    m = _main_module()
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app'))
    from ffs_metadata import _build_folder_tree
    meta = {f'a{i % 7}/b{i % 300}/c{i}/f.txt': {} for i in range(9000)}
    fm = _build_folder_tree(meta)
    assert len(fm) > 5000
    win = m.FastZipBrowser.__new__(m.FastZipBrowser)
    win.folder_map = fm
    seen, stack = {''}, ['']
    while stack:
        for c in fm.get(stack.pop(), ()):
            if c in fm and c not in seen:
                seen.add(c)
                stack.append(c)
    got = m.FastZipBrowser._descendant_folders(win, '')
    assert set(got) == seen and len(got) == len(seen)


def test_table_hit_navigator_steps_through_a_files_hits(monkeypatch):
    """Keyword Table rows are one per file; the bar above the hex view
    steps through that file's hits (owner request, 2026-11-29), opening
    each as selecting its Tree row does, and skipping name hits."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    m = _main_module()
    browser = m.FastZipBrowser()
    browser.zip_path = '/unused.zip'
    browser._case_dir = None
    browser._adapter = m.FfsAdapter(m.FfsAdapter.FORMAT_ZIP_EXTRAS, 'Dump', '')
    path = 'data/user/0/app/notes.db'
    browser.full_metadata = {path: {}}
    browser.folder_map = {'data/user/0/app': [path]}
    opened = []
    monkeypatch.setattr(browser, '_open_hex_from_search',
                        lambda phys, p, off, kw: opened.append(('zip', off)))
    monkeypatch.setattr(browser, '_open_nested_hex_from_search',
                        lambda st, en, p, off, kw: opened.append(('nested', st, en, off)))
    try:
        browser.center_tabs.setCurrentIndex(browser._SEARCH_TAB_INDEX)
        name = 'Dump/' + path
        hits = [(10, 'a [needle] b'), (0, '[file name] [needle].db'), (70, 'c [needle] d'),
                (5, 'in zip [needle]', 'stored.bin', 'inner/x.txt', None, None, None)]
        # the targets are the values a Tree hit row gets
        for h in hits:
            row = browser._search_hit_row(path, name, h, 'needle')
            r = row[0]
            assert browser._search_hit_target(h) == (
                r.data(Qt.ItemDataRole.UserRole + 1), r.data(Qt.ItemDataRole.UserRole + 3),
                r.data(Qt.ItemDataRole.UserRole + 4))
        browser._search_reset_hit_store()
        browser._current_search_db_key = 'needle'
        browser.search_field.setText('needle')
        browser._set_search_results_layout(False, True)
        browser._search_add_file_hits(name, hits)
        view = browser.search_results_view
        from PySide6.QtCore import QItemSelectionModel
        view.selectionModel().select(
            view.model().index(0, 0),
            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows)
        app.processEvents()
        nav, label = browser._hex_hit_nav, browser._hex_hit_label
        assert nav.isVisibleTo(browser) and label.text() == 'Search hit 1 of 3'
        assert opened == [('zip', 10)]
        assert not browser._hex_hit_prev.isEnabled() and browser._hex_hit_next.isEnabled()
        browser._hex_hit_next.click()          # the name hit is skipped
        assert opened[-1] == ('zip', 70) and label.text() == 'Search hit 2 of 3'
        browser._hex_hit_next.click()
        assert opened[-1] == ('nested', 'stored.bin', 'inner/x.txt', 5)
        assert label.text() == 'Search hit 3 of 3' and not browser._hex_hit_next.isEnabled()
        browser._hex_hit_prev.click()
        assert opened[-1] == ('zip', 70)
        browser.center_tabs.setCurrentIndex(0)
        assert not nav.isVisibleTo(browser)
        browser.center_tabs.setCurrentIndex(browser._SEARCH_TAB_INDEX)
        assert nav.isVisibleTo(browser)
        # right-click "Show in Search Tree": Tree, opened at this file
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QMenu
        import keyword_search

        class ChooseTree(QMenu):
            def exec(self, _pos):
                names = [a.text() for a in self.actions()]
                assert 'Show in File Browser' in names
                return next(a for a in self.actions() if a.text() == 'Show in Search Tree')
        table_index = view.model().index(0, 0)
        monkeypatch.setattr(view, 'indexAt', lambda _: table_index)
        monkeypatch.setattr(keyword_search, 'QMenu', ChooseTree)
        browser._on_search_results_context_menu(QPoint())
        deadline = time.monotonic() + 5
        while not browser.search_layout_combo.isEnabled() and time.monotonic() < deadline:
            app.processEvents()
        app.processEvents()
        assert browser.search_layout_combo.currentText() == 'Tree'
        assert not nav.isVisibleTo(browser)
        file_item = browser._search_file_items[name]
        current = view.currentIndex()
        assert browser.search_results_model.itemFromIndex(current) is file_item
        assert view.isExpanded(current) and file_item.rowCount() >= 3
        p = file_item.parent()
        while p is not None:
            assert view.isExpanded(browser.search_results_model.indexFromItem(p))
            p = p.parent()
    finally:
        browser.zip_path = None
        browser.close()
