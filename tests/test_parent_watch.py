"""B-100: a worker process ends when the app that started it is gone."""
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

APP = Path(__file__).resolve().parents[1] / 'app'

CHILD = r'''
import os, sys, time
sys.path.insert(0, sys.argv[1])
import parent_watch

def _pid():
    return os.getpid()

def _sleep():
    time.sleep(120)

if __name__ == '__main__':
    if sys.argv[2] == 'pool':
        pool = parent_watch.spawn_pool(2)
        pids = {pool.submit(_pid).result() for _ in range(8)}
    else:
        proc = parent_watch.spawn_process(_sleep, daemon=False)
        proc.start()
        pids = {proc.pid}
    print(' '.join(map(str, sorted(pids))), flush=True)
    time.sleep(120)
'''


def _alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@pytest.mark.parametrize('kind', ['pool', 'process'])
def test_workers_end_when_the_parent_is_killed(tmp_path, kind):
    script = tmp_path / 'parent.py'
    script.write_text(CHILD)
    parent = subprocess.Popen([sys.executable, str(script), str(APP), kind],
                              stdout=subprocess.PIPE, text=True)
    workers = []
    try:
        workers = [int(p) for p in parent.stdout.readline().split()]
        assert workers and all(_alive(w) for w in workers)
        parent.kill()
        parent.wait(10)
        deadline = time.monotonic() + 10
        while any(_alive(w) for w in workers) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not [w for w in workers if _alive(w)]
    finally:
        parent.kill()
        for w in workers:
            try:
                psutil.Process(w).kill()
            except psutil.NoSuchProcess:
                pass


def test_watch_parent_is_a_no_op_in_the_main_process():
    sys.path.insert(0, str(APP))
    import parent_watch
    parent_watch.watch_parent()   # must not start a thread that exits us
    time.sleep(0.1)
    assert os.getpid()
