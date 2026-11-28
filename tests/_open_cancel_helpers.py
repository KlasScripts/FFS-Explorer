"""Stand-in child processes for tests/test_open_cancel.py: the index
build's starts a worker pool of its own (as zip_index.parse_directory
does), writes its own and its workers' process ids to a file in the case folder, and then waits, so
a test can cancel the open while they run. Module level, for 'spawn'."""
import multiprocessing as mp
import os
import time
from concurrent.futures import ProcessPoolExecutor


def _sleep(_):
    time.sleep(60)


def _pool_and_wait(case_dir, tag):
    pool = ProcessPoolExecutor(2, mp_context=mp.get_context('spawn'))
    futs = [pool.submit(_sleep, i) for i in range(2)]
    deadline = time.time() + 30
    while len(pool._processes) < 2 and time.time() < deadline:
        time.sleep(0.05)
    pids = [str(p) for p in pool._processes]
    tmp = os.path.join(case_dir, f'{tag}.pids.tmp')
    with open(tmp, 'w') as f:
        f.write(f'{os.getpid()}\n' + '\n'.join(pids))
    os.replace(tmp, os.path.join(case_dir, f'{tag}.pids'))
    for f in futs:
        f.result()


def slow_index_child(zip_path, case_dir, processes=None):
    _pool_and_wait(case_dir, 'index')


def slow_parse_child(conn, zip_path, case_dir, ready_conn=None):
    """The parse child is a daemon process (it may start no workers), so
    this one only waits."""
    if ready_conn is not None:
        ready_conn.recv()                 # 'go' once the index is built
    tmp = os.path.join(case_dir, 'parse.pids.tmp')
    with open(tmp, 'w') as f:
        f.write(str(os.getpid()))
    os.replace(tmp, os.path.join(case_dir, 'parse.pids'))
    time.sleep(60)
