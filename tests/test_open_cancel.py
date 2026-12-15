"""A cancelled open (a newer open replaces it: _retire_worker asks it to
stop) ends everything it started, the worker pools of its child processes
included, shows nothing, saves nothing, and does not start the parse again
in its own thread (review of the first open, 2026-11-28)."""
import importlib.util
import os
import sqlite3
import sys
import time
import zipfile

import psutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT, os.path.dirname(os.path.abspath(__file__))]

import _open_cancel_helpers as helpers  # noqa: E402


def _main():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_cancel',
                                                  os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _case(tmp_path):
    zp = str(tmp_path / 'a.zip')
    with zipfile.ZipFile(zp, 'w', zipfile.ZIP_STORED) as z:
        for n in ['Dump/', 'Dump/data/'] + [f'Dump/data/f{i}.txt' for i in range(20)]:
            z.writestr(n, b'' if n.endswith('/') else b'x')
    case = str(tmp_path / 'case')
    os.makedirs(case)
    return zp, case


def _alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _cancel_when_running(m, zp, case, tag, n_pids, monkeypatch):
    from PySide6.QtCore import Qt
    spawned = []
    real_spawn = m.ZipMetadataWorker._spawn_parse_child

    def spy(self, early=False):
        out = real_spawn(self, early)
        if out is not None:
            spawned.append(out[0].pid)
        return out
    monkeypatch.setattr(m.ZipMetadataWorker, '_spawn_parse_child', spy)
    monkeypatch.setattr(m, 'parse_archive_metadata',
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError('in-thread parse')))
    w = m.ZipMetadataWorker(zp, case_dir=case)
    got, status = [], []
    w.metadata_ready.connect(lambda *a: got.append(a), Qt.ConnectionType.DirectConnection)
    w.status_update.connect(status.append, Qt.ConnectionType.DirectConnection)
    w.start()
    pid_file = os.path.join(case, f'{tag}.pids')
    deadline = time.time() + 60
    while not os.path.exists(pid_file) and time.time() < deadline:
        time.sleep(0.05)
    assert os.path.exists(pid_file), status
    pids = [int(x) for x in open(pid_file).read().split()]
    assert len(pids) == n_pids and all(_alive(p) for p in pids)
    w.requestInterruption()
    assert w.wait(30000)
    deadline = time.time() + 10
    while any(_alive(p) for p in pids + spawned) and time.time() < deadline:
        time.sleep(0.1)
    try:
        left = [p for p in pids + spawned if _alive(p)]
        assert left == [], f'still running: {left}'
        assert got == []
        assert 'Open cancelled.' in status
        db = os.path.join(case, 'casecache.db')
        if os.path.exists(db):
            c = sqlite3.connect(db)
            try:
                tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
                assert 'blobs' not in tables or c.execute('SELECT COUNT(*) FROM blobs').fetchone()[0] == 0
            finally:
                c.close()
    finally:
        for p in pids + spawned:
            try:
                psutil.Process(p).kill()
            except psutil.NoSuchProcess:
                pass


def test_cancel_during_the_index_build(tmp_path, monkeypatch):
    m = _main()
    import zip_cd_cache
    monkeypatch.setattr(zip_cd_cache, 'build_index_child', helpers.slow_index_child)
    zp, case = _case(tmp_path)
    _cancel_when_running(m, zp, case, 'index', 3, monkeypatch)


def test_cancel_during_the_parse(tmp_path, monkeypatch):
    m = _main()
    import zip_metadata_worker   # ZipMetadataWorker starts the child from its own module
    monkeypatch.setattr(zip_metadata_worker, '_ffs_parse_child', helpers.slow_parse_child)
    zp, case = _case(tmp_path)
    _cancel_when_running(m, zp, case, 'parse', 1, monkeypatch)
