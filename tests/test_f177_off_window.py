"""F-177: work proportional to the number of files kept off the window.

Phase 1: a big selection's filter, sort and date range read each core
column's cell from the path (LazySelectionModel._cheap_row) and build no
row, with the same result as built rows. Phase 2: thumbnails are made in
worker processes (thumb_decode), with the same decode as in the window's
process. Phase 3: the case-open injection of nested archives and
embedded media is worked out beforehand (a plan) and applied in one step,
with the same file list as setting each entry."""
import importlib.util
import io
import os
import random
import sys
import time
import zipfile

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

HEADERS = ['Name', 'Modified', 'Type', 'Size (Bytes)', 'Files', 'Path', 'Camera']


def _main():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_f177',
                                                  os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _drain(app, cond, limit=60):
    t = time.time() + limit
    while not cond() and time.time() < t:
        app.processEvents()
    assert cond()


# ── phase 1 ──────────────────────────────────────────────────────────────

def _rows(n=19000):     # under FileTableModel's background-sort size: it sorts at once
    rnd = random.Random(11)
    out = {}
    for i in range(n):
        folder = i % 50 == 0
        p = f'd{i % 97}/f{i:06d}' + ('' if folder else f'.{rnd.choice(["jpg", "txt", "db"])}')
        name = p.rsplit('/', 1)[1]
        mod = (f'2024-0{rnd.randint(1, 9)}-1{rnd.randint(0, 9)} 0{rnd.randint(0, 9)}:00:00 UTC'
               if i % 13 else '---')
        typ = 'Folder' if folder else name.rsplit('.', 1)[1]
        files = rnd.randint(0, 900) if folder else -1
        out[p] = ([name, mod, typ, f'{rnd.randint(0, 5000):,}',
                   f'{files:,}' if folder else '', p, f'cam{i % 7}'],
                  p, files, folder, False, False)
    return out


def _lazy(m, rows, built):
    # every column but Camera has a path function, as _new_lazy_model gives
    path_cols = {c: (lambda p, c=c: rows[p][0][c]) for c in range(6)}
    return m.LazySelectionModel(
        HEADERS, lambda p: (built.append(p), rows[p])[1], lambda p: rows[p][3],
        path_cols=path_cols, path_count=lambda p: rows[p][2])


def _ref(m, rows):
    ref = m.FileTableModel(HEADERS)
    ref.append_rows_batch(list(rows.values()))
    return ref


def _apply(app, model, **args):
    done = []
    model.filter_done.connect(lambda v, t: done.append(v))
    model.set_filter(**args)
    _drain(app, lambda: bool(done))


def test_filter_sort_and_date_range_build_no_rows_and_match_built_rows():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    rows = _rows()
    built = []
    lazy = _lazy(m, rows, built)
    lazy.set_paths(list(rows), complete=True)
    ref = _ref(m, rows)

    filters = [
        dict(text='f00', col=-1, text_cols=[0, 5]),
        dict(text='', date_col=1, date_from='2024-03-01', date_to='2024-06-30'),
        dict(text='', type_col=2, types={'jpg', 'Folder'}),
    ]
    for args in filters:
        for model in (lazy, ref):
            _apply(app, model, **args)
        for col in (1, 2, 3, 4, 5, 6):               # view columns: Name, Modified, Type, Size, Files, Path
            for order in (Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder):
                ref.sort(col, order)
                lazy.sort(col, order)
                _drain(app, lambda: not lazy.working)
                assert [lazy._paths[i] for i in lazy._vis] == [r[1] for r in ref._rows], (args, col, order)
    assert built == [], 'a filter or sort on path columns built rows'

    gen = lazy.date_range_steps(1)
    try:
        while True:
            next(gen)
    except StopIteration as stop:
        rng = stop.value
    dates = [r[0][1][:10] for r in ref._rows if r[0][1][:1].isdigit()]
    assert rng == (min(dates), max(dates))
    assert built == []


def test_a_column_without_a_path_function_still_filters_right():
    from PySide6.QtWidgets import QApplication
    m = _main()
    app = QApplication.instance()
    rows = _rows(3000)
    built = []
    lazy = _lazy(m, rows, built)
    lazy.set_paths(list(rows), complete=True)
    ref = _ref(m, rows)
    for model in (lazy, ref):
        _apply(app, model, text='cam3', col=6)       # Camera: built rows only
    assert [r[1] for r in lazy._rows] == [r[1] for r in ref._rows] and lazy._rows
    assert built                                     # it had to build them


def test_app_column_asks_for_container_parents_once(monkeypatch):
    m = _main()

    class Adapter:
        calls = 0

        def container_parents(self, folder_map=None):
            Adapter.calls += 1
            return ('mobile/Containers/Data/Application',)

        def bundle_id_for_path(self, path, guid_map, folder_map=None, parents=None):
            assert parents == ('mobile/Containers/Data/Application',)
            return 'com.x' if path.startswith(parents[0]) else None

    w = m.FastZipBrowser.__new__(m.FastZipBrowser)
    w._adapter, w.folder_map, w.guid_to_bundle, w.zip_path = Adapter(), {}, {}, 'a.zip'
    got = [w._app_for_path(f'mobile/Containers/Data/Application/G/{i}') for i in range(100)]
    assert got == ['com.x'] * 100 and Adapter.calls == 1


# ── phase 3 ──────────────────────────────────────────────────────────────

def _file_list(tmp_path, name='files.ffsfiles'):
    import file_table as ft
    ui = {f'a/f{i}.db': {'size': i, 'mtime': 1_700_000_000 + i} for i in range(200)}
    ui['a/arch.zip'] = {'size': 5, 'mtime': 1_700_000_500}
    fm = {'a': list(ui)}
    path = str(tmp_path / name)
    ft.write(ui, fm, path)
    meta, _folders = ft.open_maps(path)
    return meta


def test_add_new_gives_the_same_mapping_as_setting_each(tmp_path):
    import file_table as ft
    one, many = _file_list(tmp_path, 'one.ffsfiles'), _file_list(tmp_path, 'many.ffsfiles')
    items = {f'a/arch.zip/x{i}.jpg': {'size': i} for i in range(50)}
    items['a/f3.db'] = {'size': 99}                  # a stored key replaced
    for k, v in items.items():
        one[k] = v
    many.add_new(items, ft.stored_keys_absent(many, items))
    assert len(one) == len(many) and list(one) == list(many)
    assert all(one[k] == many[k] for k in one)
    assert many.get_size('a/f3.db') == 99 and 'a/arch.zip/x7.jpg' in many


def test_injection_plans_hold_what_the_window_used_to_set(tmp_path):
    m = _main()
    meta = _file_list(tmp_path)
    archives = [('a/arch.zip', 'stored/arch.zip', {'e': 1},
                 [('a/arch.zip/one.jpg', {'size': 3}, 'Picture'),
                  ('a/arch.zip/two.bin', {'size': 4}, 'Other')])]
    nested = m._nested_inject_plan(archives, meta)
    assert nested['folders'] == [('a/arch.zip', ['a/arch.zip/one.jpg', 'a/arch.zip/two.bin'])]
    assert nested['overrides'] == {'a/arch.zip/one.jpg': 'Picture'}
    assert nested['not_stored'] == {'a/arch.zip/one.jpg', 'a/arch.zip/two.bin'}
    assert nested['archive_map'] == {'a/arch.zip': {'stored_path': 'stored/arch.zip', 'entries': {'e': 1}}}

    def hit(container, name, kind, n, media='image'):
        return {'source_ui_path': container, 'display_name': name, 'extracted_path': f'/x/{name}',
                'byte_length': n, 'source_kind': kind, 'media_kind': media, 'recovered': True,
                'location': '', 'recovery_source': ''}
    hits = [hit('a/f1.db', 'p.jpg', 'sqlite', 10), hit('a/f1.db', 'p.jpg', 'sqlite', 20),
            hit('a/f2.db', 'c.mp4', 'cache', 30, 'video')]
    plan = m._embedded_inject_plan(hits, {'a/f2.db': {'url': 'https://example.test/c'}},
                                   meta.get, meta)
    assert dict(plan['folders']) == {'a/f1.db': ['a/f1.db/p.jpg', 'a/f1.db/p (2).jpg'],
                                     'a/f2.db': ['a/f2.db/c.mp4']}
    assert plan['meta']['a/f1.db']['size'] == 30 and plan['meta']['a/f1.db']['mtime'] == 1_700_000_001
    child = plan['meta']['a/f2.db/c.mp4']
    assert child['mtime'] == 1_700_000_002 and child['source_url'] == 'https://example.test/c'
    assert plan['overrides']['a/f2.db/c.mp4'] == 'Video'
    assert plan['cache_children'] == {'a/f2.db/c.mp4'}
    assert plan['not_stored'] == {'a/f1.db/p.jpg', 'a/f1.db/p (2).jpg', 'a/f2.db/c.mp4'}
    assert 'source_url' in plan['meta_keys'] or not any(
        'source_url' == k for k in m._META_COL_HEADERS)


# ── phase 2 ──────────────────────────────────────────────────────────────

def _jpeg(w=640, h=480):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (w, h), (0, 128, 255)).save(buf, format='JPEG')
    return buf.getvalue()


@pytest.fixture(scope='module')
def qt():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    import thumb_decode
    yield thumb_decode
    thumb_decode.shutdown()


def test_worker_process_makes_the_same_thumbnail_as_the_window(qt, tmp_path):
    thumb_decode = qt
    import media_viewer
    data = _jpeg()
    zp = tmp_path / 'a.zip'
    with zipfile.ZipFile(zp, 'w', zipfile.ZIP_STORED) as z:
        z.writestr('x/p.jpg', data)
    with zipfile.ZipFile(zp) as z:
        info = z.getinfo('x/p.jpg')
    off = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    assert thumb_decode.available()
    here = media_viewer._image_thumbnail(data, '.jpg', 96)
    for where in (('bytes', data), ('slice', str(zp), off, len(data))):
        img, why, jpeg = thumb_decode.unpack(thumb_decode.submit(where, '.jpg', 96).result(60))
        assert why is None and jpeg[:2] == b'\xff\xd8'
        assert (img.width(), img.height()) == (here.width(), here.height()) == (96, 72)
        assert img.pixelColor(48, 36).name() == here.pixelColor(48, 36).name()
    for where, why in ((('bytes', b''), thumb_decode.WHY_EMPTY),
                       (('bytes', b'plain text' * 50), thumb_decode.WHY_NOT_MEDIA),   # as .dat below
                       (('bytes', b'\xff\xd8\xff\xe0' + b'\x00' * 2000), thumb_decode.WHY_UNDECODABLE),
                       (('file', str(tmp_path / 'missing.jpg')), thumb_decode.WHY_UNREADABLE)):
        ext = '.dat' if why == thumb_decode.WHY_NOT_MEDIA else '.jpg'
        assert thumb_decode.unpack(thumb_decode.submit(where, ext, 96).result(60))[1] == why


def test_thumbnail_worker_decodes_nothing_in_its_own_process(qt, tmp_path, monkeypatch):
    import media_viewer as mv

    def refuse(*_a, **_k):
        raise AssertionError('decoded in the window process')
    monkeypatch.setattr(mv, '_image_thumbnail', refuse)
    monkeypatch.setattr(mv, '_video_thumbnail', refuse)
    files = {'ok.jpg': _jpeg(64, 48), 'empty.jpg': b''}
    zpath = str(tmp_path / 'ffs.zip')
    with zipfile.ZipFile(zpath, 'w', compression=zipfile.ZIP_STORED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    with zipfile.ZipFile(zpath) as z:
        infos = {i.filename: i for i in z.infolist()}

    class View:
        def getinfo(self, name):
            return infos[name]
    worker = mv.ThumbnailWorker(zpath, list(files), lambda p: p, 96,
                                {n: i.file_size for n, i in infos.items()})
    got, failed = {}, {}
    worker.thumbnail_ready.connect(lambda p, img: got.__setitem__(p, img))
    worker.thumbnail_failed.connect(lambda p, why: failed.__setitem__(p, why))
    view = View()
    worker._locate = (lambda orig: (lambda p, _v: orig(p, view)))(worker._locate)
    worker.run()
    assert set(got) == {'ok.jpg'} and failed == {'empty.jpg': mv.ThumbnailWorker.WHY_EMPTY}


def test_a_stopped_worker_cancels_what_is_not_started(qt, tmp_path):
    import media_viewer as mv
    data = _jpeg(2000, 1500)
    files = {f'p{i}.jpg': data for i in range(40)}
    zpath = str(tmp_path / 'many.zip')
    with zipfile.ZipFile(zpath, 'w', compression=zipfile.ZIP_STORED) as z:
        for name, d in files.items():
            z.writestr(name, d)
    with zipfile.ZipFile(zpath) as z:
        infos = {i.filename: i for i in z.infolist()}

    class View:
        def getinfo(self, name):
            return infos[name]
    worker = mv.ThumbnailWorker(zpath, list(files), lambda p: p, 96,
                                {n: i.file_size for n, i in infos.items()})
    got = []
    worker.thumbnail_ready.connect(lambda p, img: (got.append(p), worker.stop()))
    view = View()
    worker._locate = (lambda orig: (lambda p, _v: orig(p, view)))(worker._locate)
    t = time.monotonic()
    worker.run()
    assert 1 <= len(got) < len(files) and time.monotonic() - t < 30


def test_a_crashing_file_does_not_mark_good_files_undecodable(qt, tmp_path, monkeypatch):
    """One file kills its worker process: every file in flight in that pool
    comes back broken. Only the file to blame may be labelled Can't decode."""
    import os as _os
    import media_viewer as mv
    thumb_decode = qt
    thumb_decode.PROCESSES = 3
    data = _jpeg(1600, 1200)
    names = [f'p{i}.jpg' for i in range(20)]
    names.insert(7, 'crash.jpg')
    zpath = str(tmp_path / 'crash.zip')
    with zipfile.ZipFile(zpath, 'w', compression=zipfile.ZIP_STORED) as z:
        for name in names:
            z.writestr(name, data)
    with zipfile.ZipFile(zpath) as z:
        infos = {i.filename: i for i in z.infolist()}
    crash_off = {}

    class View:
        def getinfo(self, name):
            return infos[name]
    real_submit = thumb_decode.submit

    def submit(where, ext, size, with_jpeg=True):
        if where[0] == 'slice' and where[2] == crash_off['at']:
            return thumb_decode._get_pool().submit(_os._exit, 3)   # the decoder "crashes"
        return real_submit(where, ext, size, with_jpeg)
    monkeypatch.setattr(thumb_decode, 'submit', submit)
    worker = mv.ThumbnailWorker(zpath, list(names), lambda p: p, 96,
                                {n: i.file_size for n, i in infos.items()})
    view = View()
    crash_off['at'] = worker._locate('crash.jpg', view)[2].data_offset
    got, failed = set(), {}
    worker.thumbnail_ready.connect(lambda p, img: got.add(p))
    worker.thumbnail_failed.connect(lambda p, why: failed.__setitem__(p, why))
    worker._locate = (lambda orig: (lambda p, _v: orig(p, view)))(worker._locate)
    worker.run()
    assert failed == {'crash.jpg': mv.ThumbnailWorker.WHY_UNDECODABLE}
    assert got == set(names) - {'crash.jpg'}


def test_get_value_reads_one_field_as_get_does(tmp_path):
    meta = _file_list(tmp_path, 'gv.ffsfiles')
    meta['a/new.jpg'] = {'size': 1, 'mtime_local': '2020-01-01 10:00:00 (local)'}
    del meta['a/f9.db']
    for p in ('a/f1.db', 'a/arch.zip', 'a/new.jpg', 'a/f9.db', 'nope'):
        for k in ('mtime', 'size', 'btime', 'mtime_local'):
            assert meta.get_value(p, k) == (meta.get(p) or {}).get(k), (p, k)
