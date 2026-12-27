"""Process Case's stage process (app/stage_host.py): a stage runs in the
child with its callbacks back here, big values cross in pieces, a stage
error or a child ended mid-stage is StageFailed (never a hang), cancel
reaches the stage, and the child is in the kill-on-close job (B-100)."""
import hashlib
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import stage_host  # noqa: E402


@pytest.fixture(scope='module')
def host():
    h = stage_host.StageHost.start({'cpu': 2, 'disk': 2})
    yield h
    h.close()


def _sparse(path, size):
    with open(path, 'wb') as f:
        f.seek(size - 1)
        f.write(b'\0')


def test_stage_runs_in_the_child_with_its_progress_here(host, tmp_path):
    data = os.urandom(3 * 1024 * 1024)
    p = tmp_path / 'a.zip'
    p.write_bytes(data)
    seen = []
    digest = host.call('integrity_hash', {'zip_path': str(p)},
                       {'progress': lambda done, total: seen.append((done, total))})
    assert digest == hashlib.sha256(data).hexdigest()
    assert seen and seen[-1][1] == len(data)


def test_helper_without_cancel_check(host, tmp_path):
    assert host.call('_gzip_archive_types', {'case_dir': str(tmp_path)}) == {}


def test_stage_error_is_stage_failed_with_where(host, tmp_path):
    with pytest.raises(stage_host.StageFailed) as e:
        host.call('header_scan', {'zip_path': 'nowhere.zip', 'case_dir': None,
                                  'ui_metadata': None, 'ffs_adapter': None})
    assert 'process_stages.py' in str(e.value)
    # the host is still there for the next stage
    assert host.call('_gzip_archive_types', {'case_dir': str(tmp_path)}) == {}


def test_unknown_function_refused(host):
    with pytest.raises(ValueError):
        host.call('os.system', {})


def test_cancel_reaches_the_stage(host, tmp_path):
    p = tmp_path / 'big.zip'
    _sparse(p, 8 * 1024 ** 3)
    seen = []
    digest = host.call('integrity_hash', {'zip_path': str(p)},
                       {'progress': lambda d, t: seen.append(d)},
                       cancel_check=lambda: bool(seen))
    assert digest == ''                       # cancelled, not finished
    assert host.call('_gzip_archive_types', {'case_dir': str(tmp_path)}) == {}


def test_child_ended_mid_stage_is_stage_failed(tmp_path):
    h = stage_host.StageHost.start()
    try:
        p = tmp_path / 'big.zip'
        _sparse(p, 8 * 1024 ** 3)

        def kill(*_a):
            stage_host.end_process_tree(h._proc)
        with pytest.raises(stage_host.StageFailed):
            h.call('integrity_hash', {'zip_path': str(p)}, {'progress': kill})
        assert not h.alive
        with pytest.raises(stage_host.HostUnavailable):
            h.call('_gzip_archive_types', {'case_dir': str(tmp_path)})
    finally:
        h.close()


def test_big_dicts_cross_in_pieces():
    big = {f'k{i}': {'v': i} for i in range(stage_host.CHUNK * 2 + 7)}
    sent = []
    marked = stage_host._split_result((big, 3), lambda key, items: sent.append((key, items)))
    assert len(sent) == 3 and all(len(items) <= stage_host.CHUNK for _k, items in sent)
    parts = {}
    for key, items in sent:
        parts.setdefault(key, []).append(items)
    assert stage_host._join(marked, parts) == (big, 3)
    small = {'ok': 1, 'gzip_types': big}
    sent.clear()
    marked = stage_host._split_result(small, lambda key, items: sent.append((key, items)))
    parts = {}
    for key, items in sent:
        parts.setdefault(key, []).append(items)
    assert stage_host._join(marked, parts) == small


def test_file_list_goes_by_its_mapped_file_and_changes(tmp_path):
    import file_table
    meta = {f'a/f{i}.txt': {'size': i, 'mtime': 1.5} for i in range(50)}
    folders = {'a': [f'a/f{i}.txt' for i in range(50)]}
    path = str(tmp_path / 'files.ffsfiles')
    file_table.write(meta, folders, path)
    files, _fm = file_table.open_maps(path)
    files['a/new.txt'] = {'size': 9, 'mtime': 2.0}
    del files['a/f3.txt']
    head, items = stage_host._split_mapping(files)
    assert head[1] == path and len(items) == 1
    back = stage_host._join_mapping(head, items)
    assert dict(back.items()) == dict(files.items())
    plain = {str(i): i for i in range(stage_host.CHUNK + 1)}
    head, items = stage_host._split_mapping(plain)
    assert stage_host._join_mapping(head, items) == plain
    assert stage_host._split_mapping({'x': 1}) is None


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows job objects')
def test_child_in_the_kill_on_close_job(host):
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL('kernel32')
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x1000, False, host._proc.pid)   # QUERY_LIMITED_INFORMATION
    inside = wintypes.BOOL()
    k32.IsProcessInJob.argtypes = (wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL))
    assert k32.IsProcessInJob(h, stage_host._job, ctypes.byref(inside))
    k32.CloseHandle(h)
    assert inside.value


def test_stage_process_below_normal_priority(host, tmp_path):
    """child_priority.lower_this_process really lowers it (it silently did
    nothing on 64-bit Windows before 2026-12-08)."""
    psutil = pytest.importorskip('psutil')
    host.call('_gzip_archive_types', {'case_dir': str(tmp_path)})   # child ready
    nice = psutil.Process(host._proc.pid).nice()
    if sys.platform == 'win32':
        assert nice == psutil.BELOW_NORMAL_PRIORITY_CLASS
    else:
        assert nice > psutil.Process().nice()     # not 0: a GitHub Mac runs at -10
