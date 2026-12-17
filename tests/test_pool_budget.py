"""Beside-stages in the stage-host child share one process-pool budget.

Duplicate hashing, the embedded-media sweep and media metadata each used
to start a pool of the full CPU or disk setting. While duplicate hashing
may still start a pool, the two kinds split max(cpu, disk). After it has
decided not to, or its pool has shut down, a CPU stage starts its full
count. No budget is installed outside the child, so those sizes stay the
caller's.
"""
import concurrent.futures
import types

import pytest

import duplicate_scan
import media_metadata_scan
import process_stages
import stage_host


@pytest.fixture
def budget():
    """cpu 8, disk 8, sharing: each share is 4 and they sum to 8."""
    installed = stage_host.install_pool_budget(8, 8, True)
    try:
        yield installed
    finally:
        stage_host.clear_pool_budget()


def test_shares_sum_to_the_larger_preference_and_stay_inside_it():
    for cpu, disk in ((9, 10), (8, 4), (2, 2), (3, 12), (12, 3)):
        budget = stage_host.PoolBudget(cpu, disk, True)
        assert budget.share
        assert budget.cpu_share + budget.disk_share == budget.total
        assert budget.total == max(cpu, disk)
        assert 1 <= budget.cpu_share <= cpu
        assert 1 <= budget.disk_share <= disk


def test_no_split_when_a_pool_would_not_start():
    alone = stage_host.PoolBudget(1, 8, True)
    assert not alone.share
    assert alone.cpu_workers(1) == 1
    assert alone.disk_workers(8) == 8
    off = stage_host.PoolBudget(8, 4, False)
    assert not off.share
    assert off.cpu_workers(8) == 8
    assert off.disk_workers(4) == 4


def test_without_a_budget_the_callers_count_is_kept():
    stage_host.clear_pool_budget()
    assert stage_host.cpu_pool_size(3) == 3
    assert stage_host.disk_pool_size(5) == 5


def test_cpu_stage_is_capped_only_while_duplicate_hashing_may_pool(budget):
    assert stage_host.cpu_pool_size(8) == budget.cpu_share
    assert stage_host.disk_pool_size(8) == budget.disk_share
    assert budget.cpu_share + budget.disk_share == 8
    stage_host.note_disk_pool(False)
    assert stage_host.cpu_pool_size(8) == 8
    stage_host.note_disk_pool(True)
    assert stage_host.cpu_pool_size(8) == budget.cpu_share


def test_share_pool_is_dedup_beside_a_cpu_stage():
    assert stage_host.share_pool(True, True) is True
    assert stage_host.share_pool(True, False) is False
    assert stage_host.share_pool(False, True) is False


def test_apply_settings_installs_the_childs_budget():
    import zip_reader
    saved = (process_stages.CPU_PROCESSES, process_stages.DISK_PROCESSES,
             media_metadata_scan.METADATA_PROCESSES, zip_reader.THREAD_WORKERS)
    try:
        stage_host._apply_settings({'cpu': 6, 'disk': 4, 'share_pool': True})
        installed = stage_host._budget
        assert installed is not None and installed.share
        assert installed.cpu == 6 and installed.disk == 4
        assert process_stages.CPU_PROCESSES == 6
        assert media_metadata_scan.METADATA_PROCESSES == 6
        assert process_stages.DISK_PROCESSES == 4
        assert stage_host.cpu_pool_size(6) == installed.cpu_share
        assert stage_host.disk_pool_size(4) == installed.disk_share
    finally:
        (process_stages.CPU_PROCESSES, process_stages.DISK_PROCESSES,
         media_metadata_scan.METADATA_PROCESSES, zip_reader.THREAD_WORKERS) = saved
        stage_host.clear_pool_budget()


class _RecordingPool:
    sizes = []

    def __init__(self, n, mp_context=None, **kw):
        _RecordingPool.sizes.append(n)
        self._processes = {}

    def submit(self, fn, *args):
        done = concurrent.futures.Future()
        done.set_result(())
        return done

    def shutdown(self, *args, **kwargs):
        pass


def test_sweep_and_metadata_start_their_share_then_the_full_count(budget, monkeypatch):
    _RecordingPool.sizes = []
    monkeypatch.setattr(concurrent.futures, 'ProcessPoolExecutor', _RecordingPool)
    monkeypatch.setattr(process_stages, 'CPU_PROCESSES', 8)
    monkeypatch.setattr(media_metadata_scan, 'METADATA_PROCESSES', 8)
    monkeypatch.setattr(media_metadata_scan, 'PROCESS_MIN_FILES', 1)
    monkeypatch.setattr(media_metadata_scan, 'JOB_FILES', 1)
    jobs = [('sqlite', f'{i}.db', None, None, None, None, None, None) for i in range(2)]
    list(process_stages.run_sweep_jobs(jobs, lambda: False))
    local = [(f'{i}.jpg', 'missing.jpg', 'jpg') for i in range(2)]
    media_metadata_scan.scan_all('none.zip', [], local, cancel_check=lambda: False)
    assert _RecordingPool.sizes == [budget.cpu_share, budget.cpu_share]
    stage_host.note_disk_pool(False)
    _RecordingPool.sizes.clear()
    list(process_stages.run_sweep_jobs(jobs, lambda: False))
    assert _RecordingPool.sizes == [8]


def test_duplicate_pool_uses_the_disk_share(budget, monkeypatch):
    sizes = []

    class Boom:
        def __init__(self, n, mp_context=None, **kw):
            sizes.append(n)
            raise RuntimeError('stop before any worker starts')

    monkeypatch.setattr(concurrent.futures, 'ProcessPoolExecutor', Boom)
    import zip_cd_cache
    monkeypatch.setattr(zip_cd_cache, 'compute_data_offsets', lambda path, infos: {'a': 0})
    zinfo = types.SimpleNamespace(filename='a', file_size=4, compress_type=0)
    member = ('a', 'a', zinfo, 0, 0, '', None)
    left = duplicate_scan._hash_in_processes(
        'z.zip', [[(member, ['a'])]], [(0, 0)], 8, lambda *a: None, None)
    assert sizes == [budget.disk_share]
    assert left == [(0, 0)]          # the pool did not start; the unit is left for threads


def test_deciding_not_to_pool_releases_the_cpu_share(budget):
    assert stage_host.cpu_pool_size(8) == budget.cpu_share
    duplicate_scan.find_duplicate_groups('unused.zip', [], processes=8)
    assert stage_host.cpu_pool_size(8) == 8
