"""The File Browser's "Linked Report" data is re-read off the window thread
after a parser run (FastZipBrowser._on_attachment_links_changed). On the
iOS 16.5 case, after Safari Cache Media and Pages linked 2,078 files, the
read on the window froze it 1.44 s (v0.50.154 test, 2026-12-15)."""
import importlib.util
import os
import sys
import threading
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'app'))

import process_results  # the window code these tests drive moved here (step 2m)


def _main():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_attach_links',
                                                  os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _drain(cond, limit=20):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    end = time.time() + limit
    while not cond() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert cond()


def test_links_read_off_the_window_then_applied(tmp_path, monkeypatch):
    m = _main()
    window_thread = threading.get_ident()
    read_on = []
    links = {'private/var/a.jpg': [{'script_name': 's', 'row_id': 1, 'label': 'x'}]}

    def fake_load(db):
        read_on.append(threading.get_ident())
        return links
    monkeypatch.setattr(process_results, 'load_attachment_links', fake_load)

    refreshed = []
    win = SimpleNamespace(_case_dir=str(tmp_path), _attachment_links={},
                          _note_unmatched_photo_links=lambda _links: None,
                          _refresh_current_file_view=lambda **kw: refreshed.append(kw))
    m.FastZipBrowser._on_attachment_links_changed(win)
    assert refreshed == []                       # nothing applied on the call itself
    _drain(lambda: bool(refreshed))
    assert read_on and read_on[0] != window_thread
    assert win._attachment_links == links
    assert refreshed == [{'preserve_filter': True}]


def test_no_case_clears_at_once():
    m = _main()
    refreshed = []
    win = SimpleNamespace(_case_dir=None, _attachment_links={'x': []},
                          _note_unmatched_photo_links=lambda _links: None,
                          _refresh_current_file_view=lambda **kw: refreshed.append(kw))
    m.FastZipBrowser._on_attachment_links_changed(win)
    assert win._attachment_links == {} and refreshed == [{'preserve_filter': True}]


def test_unreadable_results_db_gives_no_links(tmp_path, monkeypatch):
    m = _main()

    def broken(case_dir):
        raise OSError('locked')
    monkeypatch.setattr(process_results, '_open_results_db', broken)
    assert m._read_attachment_links(str(tmp_path)) == {}
