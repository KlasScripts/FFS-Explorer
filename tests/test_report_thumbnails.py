"""Report thumbnails are made for the cells on screen only (2026-12-03):
every attachment of a report was decoded and kept when it was opened, and
again after each parser run, which made the window unusable."""
import os
import sys
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]


def _wait(app, cond, limit=10):
    t = time.time() + limit
    while not cond() and time.time() < t:
        app.processEvents()
    assert cond()


def test_only_the_cells_on_screen_are_asked_for():
    from PySide6.QtCore import QStringListModel
    from PySide6.QtWidgets import QApplication, QTableView
    app = QApplication.instance() or QApplication([])
    from artifact_media import MediaThumbnailDelegate
    paths = [f'media/p{i:05d}.jpg' for i in range(11000)]
    view = QTableView()
    view.setModel(QStringListModel(paths))
    view.verticalHeader().setDefaultSectionSize(80)
    view.resize(500, 420)
    d = MediaThumbnailDelegate(view)
    view.setItemDelegate(d)
    asked = []
    d.wanted.connect(asked.append)
    view.show()
    _wait(app, lambda: bool(asked))
    assert asked[0][0] == paths[0] and len(asked[0]) < 10
    for p in asked[0]:
        d.set_pixmap(p, None)                    # no picture: not asked for again
    view.viewport().update()
    view.verticalScrollBar().setValue(view.verticalScrollBar().maximum())
    _wait(app, lambda: len(asked) > 1)
    assert paths[-1] in asked[1] and len(asked[1]) < 10 and not set(asked[0]) & set(asked[1])
    for p in paths:
        d.set_pixmap(p, None)
    assert len(d._pixmaps) == d._KEEP
    view.close()


def test_the_timestamp_count_reads_no_entry(tmp_path, monkeypatch):
    """B-93/B-95/B-96: counting GrayKey files without a UT time built every
    file's entry on the window thread (14-35 s at case open)."""
    import file_table as ft
    base = dict(atime=1, btime=None, ctime=3, gid=0, inode=5, links=1, mode=33188,
                mtime=7, prot=None, size=9, uid=0, xattr={})
    meta = {}
    for i in range(5000):
        meta[f'd/f{i}'] = dict(base, sha256='a' * 64, **({'no_ut': True} if i % 50 == 0 else {}))
    path = str(tmp_path / 'x.ffsfiles')
    ft.write(meta, {'': []}, path)
    files, _ = ft.open_maps(path)
    with monkeypatch.context() as mp:
        mp.setattr(ft.FileTable, 'entry', lambda *a: (_ for _ in ()).throw(AssertionError('built')))
        assert ft.count_flag(files, 'no_ut') == 100
    files['d/f0'] = dict(base)                   # changed, removed, added since
    del files['d/f50']
    files['new'] = dict(base, no_ut=True)
    assert ft.count_flag(files, 'no_ut') == 99 == sum(1 for v in files.values() if v.get('no_ut'))
