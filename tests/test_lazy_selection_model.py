"""LazySelectionModel (prototype of the recursive File Browser view,
2026-11-28) keeps the same rows, in the same order, as FileTableModel for
the same sort and filter, over every selected path; a filter set while only
the first page is in still covers the whole selection, and only the newest
request is shown."""
import importlib.util
import os
import random
import sys
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

HEADERS = ['Name', 'Modified', 'Type', 'Size (Bytes)', 'Files', 'Path']


def _main():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_lazy_sel',
                                                  os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _rows(n=30000):
    rnd = random.Random(7)
    out = {}
    for i in range(n):
        p = f'd{i % 97}/f{i:06d}.{rnd.choice(["jpg", "txt", "db"])}'
        name = p.rsplit('/', 1)[1]
        mod = f'2024-0{rnd.randint(1, 9)}-1{rnd.randint(0, 9)} 0{rnd.randint(0, 9)}:00:00'
        out[p] = ([name, mod, name.rsplit('.', 1)[1], f'{rnd.randint(0, 5000):,}', '', p],
                  p, -1, False, False, False)
    return out


def _drain(app, cond, limit=60):
    t = time.time() + limit
    while not cond() and time.time() < t:
        app.processEvents()
    assert cond()


def _visible(model):
    return [r[1] for r in model._rows]


def test_same_rows_as_file_table_model():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    rows = _rows()
    paths = list(rows)
    ref = m.FileTableModel(HEADERS)
    ref.append_rows_batch([rows[p] for p in paths])
    built = []
    lazy = m.LazySelectionModel(HEADERS, lambda p: (built.append(p), rows[p])[1], lambda p: False)
    lazy.set_paths(paths[:2000], complete=False)
    assert lazy.rowCount() == 2000 and built == []           # nothing built until read

    # a filter set while only the first page is in
    done = []
    lazy.filter_done.connect(lambda v, t: done.append((v, t)))
    args = dict(text='f0001', col=-1, text_cols=[0])
    lazy.set_filter(**args)
    lazy.set_paths(paths, complete=True)
    _drain(app, lambda: done and done[-1][1] == len(paths))
    ref_done = []
    ref.filter_done.connect(lambda v, t: ref_done.append(v))
    ref.set_filter(**args)
    _drain(app, lambda: bool(ref_done))
    assert _visible(lazy) == _visible(ref) and len(_visible(ref)) > 0

    # sort by each column both ways, the filter still on
    for col in range(1, len(HEADERS) + 1):
        for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
            for model in (ref, lazy):
                laid = []
                model.layoutChanged.connect(lambda *a, l=laid: l.append(1))
                model.sort(col, order)
                _drain(app, lambda l=laid: bool(l))
            assert _visible(lazy) == _visible(ref), (HEADERS[col - 1], order)
            assert [r[1] for r in lazy._all_rows] == [r[1] for r in ref._all_rows]
    assert lazy.row_of_path(_visible(ref)[-1]) == ref.row_of_path(_visible(ref)[-1])


def test_only_the_newest_request_is_shown():
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    rows = _rows(60000)
    paths = list(rows)
    lazy = m.LazySelectionModel(HEADERS, rows.__getitem__, lambda p: False)
    lazy.set_paths(paths, complete=True)
    done = []
    lazy.filter_done.connect(lambda v, t: done.append(v))
    lazy.set_filter(text='.jpg', col=-1, text_cols=[0])
    lazy.set_filter(text='f00004', col=-1, text_cols=[0])     # before the first is done
    _drain(app, lambda: bool(done))
    for _ in range(20):
        app.processEvents()
    assert len(done) == 1
    assert _visible(lazy) == [p for p in paths if 'f00004' in p.rsplit('/', 1)[1]]


def test_wide_folder_yields_before_listing_all_children():
    from types import SimpleNamespace

    m = _main()
    files = [f'wide/{i:07d}.txt' for i in range(4 * m._SLICE)]
    window = SimpleNamespace(folder_map={'wide': files}, full_metadata={},
                             _empty_folder_entries=set(), _hide_empty_folders=True,
                             _nested_virtual_paths=set(), _LAZY_FIRST_PAGE=2000)
    window._classify_entry = m.FastZipBrowser._classify_entry.__get__(window)
    pages, visited = [], []
    listing = m.FastZipBrowser._selection_paths(
        window, {'wide'}, [], lambda paths, *_: pages.append(paths),
        lambda path, _: visited.append(path))
    while not pages:
        next(listing)
    assert pages == [files[:2000]]
    assert visited == files[:m._SLICE]
    for _ in listing:
        pass
    assert visited == files


def test_size_sort_and_type_filter_do_not_format_rows():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    m = _main()
    app = QApplication.instance()
    sizes = {'small': 1, 'text': 1000, 'large': 2000}
    built = []
    model = m.LazySelectionModel(
        HEADERS, built.append, lambda _: False,
        path_type=lambda p, _: 'Text' if p == 'text' else 'Picture',
        path_size=sizes.__getitem__)
    model.set_paths(list(sizes), complete=False)
    model.sort(HEADERS.index('Size (Bytes)') + 1, Qt.SortOrder.DescendingOrder)
    model.set_filter('', type_col=HEADERS.index('Type'), types={'Picture'})
    _drain(app, lambda: list(model._path_list) == ['large', 'small'])
    assert built == []


def test_processing_refresh_keeps_lazy_selection_sort_and_type_filter(monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    m = _main()
    app = QApplication.instance()
    window = m.FastZipBrowser()
    # Use the real File Browser, row builder, and Process Case completion
    # handlers. The scan output is supplied directly so the test is repeatable.
    n = int(os.environ.get('FFS_TEST_LAZY_REFRESH_ROWS', '22000'))
    small, large, discovered = 'selected/a.jpg', 'selected/z.jpg', 'selected/m.unknown'
    ordinary = [f'selected/f{i:07d}.txt' for i in range(n - 3)]
    files = [small, large, *ordinary, discovered]
    window.folder_map = {'': ['selected'], 'selected': files}
    window.full_metadata = dict.fromkeys(files, {'size': 1})
    window.full_metadata[large] = {'size': 3}
    window.full_metadata[discovered] = {'size': 2}
    window._zip_ui_paths = set(files)
    window._empty_folder_entries = set()
    window._checked_folders = {'selected'}
    window._media_exif = {}
    window._attachment_links = {}
    window._duplicate_files = {}
    window._has_link_count_data = False
    window._meta_col_keys = ()
    monkeypatch.setattr(window, '_refresh_bookmark_panel', lambda: None)

    try:
        window._rebuild_file_view_from_checked()
        _drain(app, lambda: window.file_model.complete)
        model = window.file_model
        assert isinstance(model, m.LazySelectionModel)
        window._set_type_filter({'Picture'})
        model.sort(model._headers.index('Size (Bytes)') + 1, Qt.SortOrder.DescendingOrder)
        _drain(app, lambda: _visible(model) == [large, small])

        types = dict.fromkeys(ordinary, 'Text')
        types.update(dict.fromkeys((small, large, discovered), 'Picture'))
        # The types are merged in slices across event-loop turns, then the
        # view is refreshed (A-101): wait for the refreshed model.
        window._on_header_scan_done(types)
        _drain(app, lambda: (window.file_model.complete and window.file_model.rowCount() == 3
                             and _visible(window.file_model) == [large, discovered, small]))
        model = window.file_model

        media = dict.fromkeys(files, {'camera': 'Test Camera'})
        # Merged off the window, then refreshed.
        window._on_media_metadata_scan_done(media)
        _drain(app, lambda: (window._media_exif is not None and len(window._media_exif) == n
                             and window.file_model.complete and window.file_model.rowCount() == 3))
        model = window.file_model
        assert _visible(model) == [large, discovered, small]
        row = model._rows[1]
        assert 'Test Camera' in row[0]
        assert len(model._all_rows) == n
        assert len(window._header_type_overrides) == len(window._media_exif) == n
        assert window._checked_folders == {'selected'}
    finally:
        window.close()


def test_no_filter_result_before_the_whole_selection_is_in():
    """B-80: a filter over the first page alone said "0 of 2,000 items
    (filtered)" as if it were the answer; only the whole selection's result
    counts."""
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    rows = _rows()
    paths = list(rows)
    lazy = m.LazySelectionModel(HEADERS, rows.__getitem__, lambda p: False)
    lazy.set_paths(paths[:2000], complete=False)
    done, finished = [], []
    lazy.filter_done.connect(lambda v, t: done.append((v, t)))
    lazy.work_finished.connect(lambda: finished.append(1))
    lazy.set_filter(text='f0001', col=-1, text_cols=[0])
    _drain(app, lambda: bool(finished))
    assert done == [] and not lazy.working
    lazy.set_paths(paths, complete=True)
    _drain(app, lambda: bool(done))
    assert done[-1][1] == len(paths)
    assert done[-1][0] == sum('f0001' in p.rsplit('/', 1)[1] for p in paths)


def test_a_long_sort_reports_progress_and_its_end():
    """B-80: sorting 1.56 million rows ran 15 s with nothing on screen; the
    model reports progress through the sort and the filter after it."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    rows = _rows(60000)
    paths = list(rows)
    lazy = m.LazySelectionModel(HEADERS, rows.__getitem__, lambda p: False)
    lazy.set_paths(paths, complete=True)
    seen, finished = [], []
    lazy.work_progress.connect(lambda what, d, t: seen.append((what, d, t)))
    lazy.work_finished.connect(lambda: finished.append(1))
    lazy.set_filter(text='.jpg', col=-1, text_cols=[0])
    lazy.sort(1, Qt.SortOrder.DescendingOrder)
    assert lazy.working
    _drain(app, lambda: bool(finished) and not lazy.working)
    sorting = [d for what, d, t in seen if what == 'Sorting']
    filtering = [d for what, d, t in seen if what == 'Filtering']
    assert len(set(sorting)) > 2 and sorting == sorted(sorting)
    assert all(t == len(paths) for _, _, t in seen)
    assert filtering                       # the filter after the sort said so too
    names = [r[0][0] for r in lazy._rows]
    assert names == sorted(names, reverse=True) and all('.jpg' in n for n in names)


def test_filter_and_sort_wait_while_a_selection_is_listed(monkeypatch):
    """B-80 (owner: "block filtering until the data has finished loading"):
    while the recursive view lists, the filter row, presets and header sort
    are off and the status bar's job slot says the list is still coming; when it ends they are
    back, and text already in the filter box is applied to the whole list."""
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    window = m.FastZipBrowser()
    n = 30000
    files = [f'selected/f{i:06d}.{"jpg" if i % 3 == 0 else "txt"}' for i in range(n)]
    window.folder_map = {'': ['selected'], 'selected': files}
    window.full_metadata = dict.fromkeys(files, {'size': 1})
    window._zip_ui_paths = set(files)
    window._empty_folder_entries = set()
    window._checked_folders = {'selected'}
    window._media_exif = {}
    window._attachment_links = {}
    window._duplicate_files = {}
    window._has_link_count_data = False
    window._meta_col_keys = ()
    monkeypatch.setattr(window, '_refresh_bookmark_panel', lambda: None)
    try:
        window.filter_input.setText('.jpg')
        window._rebuild_file_view_from_checked()
        header = window.file_view.horizontalHeader()
        assert window._file_listing and window._job_slot.isVisibleTo(window)
        assert window._job_label.text().startswith('Loading the files of 1 selected folder')
        assert not window.filter_input.isEnabled() and not window.preset_combo.isEnabled()
        assert not header.sectionsClickable()
        model = window.file_model
        _drain(app, lambda: model.complete and not model.working
               and window.table_status_label.text().endswith('(filtered)'))
        assert not window._file_listing and not window._job_slot.isVisibleTo(window)
        assert window.filter_input.isEnabled() and header.sectionsClickable()
        want = sum(f.endswith('.jpg') for f in files)
        assert model.rowCount() == want
        assert window.table_status_label.text() == f'{want:,} of {n:,} items (filtered)'
    finally:
        window.close()


def test_case_open_time_stays_in_the_status_bar():
    """Owner 2026-12-02: the case-open time was an ordinary status message,
    replaced by the next one, and easy to miss. It stays in the job slot
    (and goes in the case log) until the next case; a File Browser job
    shows over it while it runs, then it is back."""
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    window = m.FastZipBrowser()
    logged = []
    window._log = logged.append
    try:
        window._load_start = m.time.monotonic() - 75
        window._case_open_begin()
        window.status_bar.showMessage('Reading the central directory…')
        # the count-up alone: the stage is the status text, not repeated
        assert window._job_label.text() == 'Opening case…  1:15'
        window._case_open_tree_s = 12.3
        window.status_bar.showMessage('something else')        # no longer replaces it
        window._case_open_end(opened=True)
        assert window._job_label.text().startswith('Case opened in 1 min 15 s')
        assert '(folder tree at 12.3 s)' in window._job_label.text()
        assert logged == [window._job_label.text()]
        assert window._job_slot.isVisibleTo(window) and not window._job_bar.isVisibleTo(window)

        window._file_busy_show('Sorting 2,000,000 rows…', 5, 10)
        assert window._job_label.text() == 'Sorting 2,000,000 rows…'
        window._file_busy_hide()
        assert window._job_label.text().startswith('Case opened in 1 min 15 s')

        # background case-open jobs still running: the clock waits for them
        class Job:
            finished = False

            def done(self):
                return self.finished
        job = Job()
        window._load_start = m.time.monotonic() - 2
        window._case_open_begin()
        window._track_load_job('header-scan counts', job)
        window._case_open_end(opened=True)
        assert window._case_opening and window._job_label.text().startswith('Opening case…')
        assert 'Finishing: header-scan counts' in window.status_bar.currentMessage()
        window._set_file_model(m.FileTableModel(HEADERS))     # a folder click meanwhile
        job.finished = True
        _drain(app, lambda: not window._case_opening, 10)
        assert window._job_label.text().startswith('Case opened in 2.')

        window._load_start = m.time.monotonic() - 3
        window._case_open_begin()
        window._case_open_end(opened=False)
        assert window._job_label.text() == 'Case open stopped after 3.0 s'
        app.processEvents()
    finally:
        window.close()


def _big_selection_window(m, monkeypatch, n=30000):
    window = m.FastZipBrowser()
    exts = ('png', 'jpg', 'txt')
    files = [f'selected/f{i:06d}.{exts[i % 3]}' for i in range(n)]
    window.folder_map = {'': ['selected'], 'selected': files}
    window.full_metadata = dict.fromkeys(files, {'size': 1})
    window._zip_ui_paths = set(files)
    window._empty_folder_entries = set()
    window._checked_folders = {'selected'}
    window._media_exif = {}
    window._attachment_links = {}
    window._duplicate_files = {}
    window._has_link_count_data = False
    window._meta_col_keys = ()
    monkeypatch.setattr(window, '_refresh_bookmark_panel', lambda: None)
    return window, files


def test_type_menu_never_builds_the_rows(monkeypatch):
    """B-88 (Windows log 2026-12-02 12:54 and 12:56): opening the Type menu
    and ticking a type each built every row of a big selection on the
    window thread (11.5 s, then 15.5 s, and the app was gone). The menu now
    lists every type the case can show, without looking at the rows."""
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    window, files = _big_selection_window(m, monkeypatch)
    try:
        window._rebuild_file_view_from_checked()
        model = window.file_model
        _drain(app, lambda: model.complete and not model.working)
        model.cancel_pending_work()            # the background row pass: not yet done
        built_before = sum(r is not None for r in model._built)
        monkeypatch.setattr(m.LazySelectionModel, 'distinct_values',
                            lambda *a: (_ for _ in ()).throw(AssertionError('rows read')))
        window._populate_type_menu()
        names = [a.text() for a in window._type_menu.actions()]
        assert 'Graphic' in names and 'Picture' in names and 'Video' in names
        graphic = next(a for a in window._type_menu.actions() if a.text() == 'Graphic')
        for a in window._type_menu.actions():
            if a.isCheckable() and a.text() not in ('Files', 'Folders', 'Graphic'):
                a.setChecked(False)            # leave Graphic only
        assert graphic.isChecked()
        assert sum(r is not None for r in model._built) == built_before
        _drain(app, lambda: not model.working and model.rowCount() == n_png(files))
    finally:
        window.close()


def n_png(files):
    return sum(f.endswith('.png') for f in files)


def test_media_browser_follows_a_file_browser_filter_still_running(monkeypatch):
    """B-87: with Type = Graphic still filtering, switching to the Media
    Browser read the cleared rows and showed 0 of 263,018 graphics (1.56
    million file image); nothing loaded it again. It now waits, then shows
    exactly the File Browser's media, and a pick there selects the same
    File Browser row."""
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    window, files = _big_selection_window(m, monkeypatch)
    loads = []
    monkeypatch.setattr(window, '_start_thumbnail_load',
                        lambda paths, *a, **k: loads.append(list(paths)))
    try:
        window._rebuild_file_view_from_checked()
        model = window.file_model
        _drain(app, lambda: model.complete and not model.working)
        window._set_type_filter({'Graphic'})
        assert model.working
        window.center_tabs.setCurrentIndex(1)
        assert 'Waiting for the File Browser' in window._media_status.text()
        want = [f for f in files if f.endswith('.png')]
        _drain(app, lambda: loads and loads[-1] == want)
        assert model.rowCount() == len(want)
        window._select_file_in_table(want[7])
        cur = window.proxy_model.mapToSource(window.file_view.currentIndex())
        assert model._path_list[cur.row()] == want[7]
    finally:
        window.close()


def test_column_widths_are_set_not_measured_and_a_dragged_one_is_kept(monkeypatch):
    """B-94: sizing to contents at the end of a load froze the window 31 s
    on Windows; widths are defaults now, and a dragged one survives a
    reload."""
    from PySide6.QtWidgets import QApplication, QTableView
    m = _main()
    app = QApplication.instance()
    window, _files = _big_selection_window(m, monkeypatch)
    monkeypatch.setattr(QTableView, 'resizeColumnsToContents',
                        lambda self: (_ for _ in ()).throw(AssertionError('measured')))
    try:
        for dragged in (None, 333):
            window._rebuild_file_view_from_checked()
            model = window.file_model
            _drain(app, lambda: model.complete and not model.working)
            name = model._headers.index('Name') + 1
            assert window.file_view.columnWidth(name) == (dragged or window._COL_WIDTHS['Name'])
            window.file_view.setColumnWidth(name, 333)       # as a drag does
    finally:
        window.close()


def test_media_browser_waits_for_new_media_flags(monkeypatch):
    """B-95: after new Header Scan types the media flags start again, and
    switching to the Media Browser worked them out for every file at once."""
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    window, files = _big_selection_window(m, monkeypatch)
    loads = []
    monkeypatch.setattr(window, '_start_thumbnail_load',
                        lambda paths, *a, **k: loads.append(list(paths)))
    try:
        window._rebuild_file_view_from_checked()
        model = window.file_model
        _drain(app, lambda: model.complete and not model.working)
        window._header_type_overrides = {files[2]: 'Picture'}    # a .txt that is a picture
        window.center_tabs.setCurrentIndex(1)
        assert loads == [[]] and model.flags_pending()
        want = [f for i, f in enumerate(files) if not f.endswith('.txt') or i == 2]
        _drain(app, lambda: loads[-1] == want)
    finally:
        window.close()


def test_recursive_folder_view_is_one_list_not_batches(monkeypatch):
    """B-97: the recursive view of one folder added rows in batches and
    redrew the table after each (10,000 files: 20 s beside busy threads).
    B-84: its "Loading... N of N" message stayed."""
    m = _main()
    window, files = _big_selection_window(m, monkeypatch)
    try:
        window._view_path = 'selected'
        window._refresh_folder_view_recursive()
        model = window.file_model
        assert isinstance(model, m.LazySelectionModel) and model.complete
        assert list(model._path_list) == sorted(files)
        assert 'Loading' not in window.status_bar.currentMessage()
        monkeypatch.setattr(window, '_should_apply_selected_only_filter', lambda: True)
        window._checked_folders, window._checked_files = set(), {files[3], files[9]}
        window._refresh_folder_view_recursive()
        assert list(window.file_model._path_list) == [files[3], files[9]]
    finally:
        window.close()


def _selected_after_sort(model, view_rows, app, wait):
    """Select a row of *model* in a view, sort it, return (path before,
    path the selection is on after)."""
    from PySide6.QtCore import QItemSelectionModel, Qt
    sel = QItemSelectionModel(model)
    row = view_rows // 3
    before = model.index(row, 0).data(Qt.ItemDataRole.UserRole)
    sel.setCurrentIndex(model.index(row, 1), QItemSelectionModel.SelectionFlag.ClearAndSelect
                        | QItemSelectionModel.SelectionFlag.Rows)
    model.sort(1, Qt.SortOrder.DescendingOrder)
    wait()
    rows = {i.row() for i in sel.selectedRows()}
    after = [model.index(r, 0).data(Qt.ItemDataRole.UserRole) for r in rows]
    current = model.index(sel.currentIndex().row(), 0).data(Qt.ItemDataRole.UserRole)
    return before, after, current, model.index(0, 0).data(Qt.ItemDataRole.UserRole) != before


def test_a_sort_keeps_the_selection_on_the_same_file():
    """B-85: after a sort the selection stayed on the old row number, now a
    different file; it follows the file, in both File Browser models."""
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    for n in (500, 30000):          # sorted at once / on a background thread
        rows = _rows(n)
        ref = m.FileTableModel(HEADERS)
        ref.append_rows_batch(list(rows.values()))
        busy = []
        ref.sort_busy.connect(busy.append)
        before, after, current, moved = _selected_after_sort(
            ref, n, app, lambda: _drain(app, lambda: n < ref._BACKGROUND_SORT_MIN or busy[-1:] == [False]))
        assert moved and (n < ref._BACKGROUND_SORT_MIN or busy == [True, False])
        assert after == [before] and current == before
    rows = _rows(30000)
    lazy = m.LazySelectionModel(HEADERS, rows.__getitem__, lambda p: False)
    lazy.set_paths(list(rows), complete=True)
    before, after, current, _ = _selected_after_sort(
        lazy, 30000, app, lambda: _drain(app, lambda: not lazy.working))
    assert after == [before] and current == before
