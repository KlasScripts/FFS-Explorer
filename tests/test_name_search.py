"""The file-name search in a process of its own (app/name_search.py): the
same hits as on the thread, the file list and folder map read from their
mapped file with the names added and removed since, the GUID -> bundle id
spelling, stop ends the process."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import name_search  # noqa: E402

GUID = '036E363A-EDC5-4A3E-B440-3EB20331A7FA'


def _run(keyword, files, folders, *, process, monkeypatch, **kw):
    from PySide6.QtCore import QCoreApplication
    import keyword_search
    QCoreApplication.instance() or QCoreApplication([])
    monkeypatch.setattr(name_search, 'PROCESS_MIN_NAMES', 1 if process else 10 ** 9)
    w = keyword_search.NameSearchWorker(keyword, files, folders, lambda p: 'fs/' + p, **kw)
    found = {}
    w.results_found.connect(lambda n, h: found.setdefault(n, []).extend(h))
    w.run()
    return found, w


def test_same_hits_in_the_process_as_on_the_thread(monkeypatch):
    files = ['mobile/Media/DCIM/Passport_Scan.JPG', 'mobile/Trips/notes.txt',
             'mobile/Trips/passport copy.pdf', 'containers/App.app/passport.png']
    folders = ['mobile/Trips', 'mobile/Passport Photos', 'mobile/Media']
    skip = lambda z: '.app/' in z
    t, wt = _run('passport', files, folders, process=False, monkeypatch=monkeypatch, skip_entry=skip)
    p, wp = _run('passport', files, folders, process=True, monkeypatch=monkeypatch, skip_entry=skip)
    assert wt.where == 'thread' and wp.where == 'process'
    assert p == t and len(p) == 3
    assert wp.visited == wp.total == len(files) + len(folders)


def test_mapped_file_list_with_changes(monkeypatch, tmp_path):
    import file_table
    meta = {f'mobile/a/f{i}.txt': {'size': i} for i in range(20)}
    meta['mobile/a/needle old.txt'] = {'size': 1}
    folders = {'mobile': ['mobile/a'], 'mobile/a': list(meta)}
    path = str(tmp_path / 'files.ffsfiles')
    file_table.write(meta, folders, path)
    fl, fm = file_table.open_maps(path)
    fl['mobile/b/needle new.txt'] = {'size': 2}          # added since the case opened
    del fl['mobile/a/needle old.txt']                     # removed
    fm['mobile/b/Needle Folder'] = []
    found, w = _run('needle', fl, fm, process=True, monkeypatch=monkeypatch,
                    is_folder=fm.__contains__)
    assert w.where == 'process'
    assert set(found) == {'fs/mobile/b/needle new.txt', 'fs/mobile/b/Needle Folder'}


def test_bundle_id_spelling_in_the_process(monkeypatch):
    folder = f'mobile/Containers/Data/Application/{GUID}'
    found, w = _run('com.apple.reminders', [folder + '/x.plist'], [folder], process=True,
                    monkeypatch=monkeypatch, full_path=True,
                    display_map={GUID: 'com.apple.reminders'})
    assert w.where == 'process'
    assert list(found) == ['fs/' + folder]


def test_display_callable_stays_on_the_thread(monkeypatch):
    _found, w = _run('x', ['a/x'], [], process=True, monkeypatch=monkeypatch,
                     display_path=lambda p: p)
    assert w.where == 'thread'


def test_stop_ends_the_process():
    names = [f'dir/file{i}.txt' for i in range(200_000)]
    got = name_search.find_in_process('file', False, [('file name', names)],
                                      stop=lambda: True)
    assert got is None


def test_unavailable_falls_back_to_the_thread(monkeypatch):
    def no_process(*_a, **_k):
        raise name_search.Unavailable('test')
    monkeypatch.setattr(name_search, 'find_in_process', no_process)
    found, w = _run('trips', ['mobile/Trips/a.txt'], ['mobile/Trips'], process=True,
                    monkeypatch=monkeypatch)
    assert w.where == 'thread' and list(found) == ['fs/mobile/Trips']
