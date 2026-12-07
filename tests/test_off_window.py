"""off_window: work runs off the window thread, the newest run wins, a stale
or invalid result is dropped, a failure is reported; the chunked helpers
give exactly what the single call would."""
import os
import random
import threading
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import off_window as ow  # noqa: E402


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _wait(pred, timeout=5.0):
    app = _app()
    end = time.monotonic() + timeout
    while not pred() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)
    return pred()


def test_runs_off_the_window_thread_and_delivers_on_it():
    _app()
    main = threading.current_thread()
    got = []
    ow.run('t-thread', lambda x: (threading.current_thread() is not main, x * 2), 21,
           done=lambda r: got.append((r, threading.current_thread() is main)))
    assert _wait(lambda: got)
    assert got == [((True, 42), True)]


def test_newest_run_wins_and_cancel_drops():
    _app()
    gate = threading.Event()
    got = []
    ow.run('t-latest', lambda: (gate.wait(5), 'old')[1], done=got.append)
    ow.run('t-latest', lambda: 'new', done=got.append)
    gate.set()
    assert _wait(lambda: got)
    time.sleep(0.1)
    _wait(lambda: False, 0.2)
    assert got == ['new']
    ow.run('t-cancel', lambda: 'x', done=got.append)
    ow.cancel('t-cancel')
    _wait(lambda: False, 0.3)
    assert got == ['new']


def test_still_valid_is_checked_on_delivery():
    _app()
    got = []
    ow.run('t-valid', lambda: 1, done=got.append, still_valid=lambda: False)
    ow.run('t-valid2', lambda: 2, done=got.append, still_valid=lambda: True)
    assert _wait(lambda: got)
    _wait(lambda: False, 0.2)
    assert got == [2]


def test_failure_is_reported_not_swallowed():
    _app()
    errs = []
    ow.run('t-fail', lambda: 1 / 0, done=lambda r: None, failed=errs.append)
    assert _wait(lambda: errs)
    assert errs[0].startswith('ZeroDivisionError')


def test_chunked_helpers_match_the_single_call(monkeypatch):
    monkeypatch.setattr(ow, 'CHUNK', 7)
    rnd = random.Random(3)
    items = [(rnd.randrange(5), k) for k in range(200)]
    for key in (None, lambda t: t[0]):
        for rev in (False, True):
            assert ow.sorted_chunked(items, key=key, reverse=rev) == sorted(
                items, key=key, reverse=rev)
    vals = [rnd.randrange(30) for _ in range(300)]
    assert ow.dedupe_chunked(vals) == list(dict.fromkeys(vals))
    assert ow.set_chunked(vals) == set(vals) and ow.set_chunked([]) == set()
    assert ow.sorted_chunked([]) == [] and ow.dedupe_chunked([]) == []


def test_warm_pools_starts_every_thread():
    from concurrent.futures import ThreadPoolExecutor
    pools = [ThreadPoolExecutor(max_workers=n) for n in (1, 4)]
    ow.warm_pools(*pools)
    for p in pools:
        assert len(p._threads) == p._max_workers
        p.shutdown(wait=True)


def test_list_pack_in_pieces_is_the_same_bytes(monkeypatch):
    """packb_list_chunked gives packb's bytes (fixarray, array16 and array32
    lists); unpackb_list_chunked reads them back."""
    import msgpack
    for n in (0, 1, 15, 16, 70, 65535, 65536, 70000):
        items = [f'folder/{k}/x' * (k % 3 + 1) for k in range(n)]
        for chunk in (7, 50_000):
            monkeypatch.setattr(ow, 'CHUNK', chunk)
            raw = ow.packb_list_chunked(items)
            assert raw == msgpack.packb(items, use_bin_type=True), (n, chunk)
            assert ow.unpackb_list_chunked(raw) == items


def test_pace_limits_updates_and_always_gives_the_last():
    pace = ow.Pace(interval=0.05)
    total = 200_000
    t0 = time.monotonic()
    sent = [i for i in range(1, total + 1) if pace.due(i, total)]
    took = time.monotonic() - t0
    assert sent[0] == 1 and sent[-1] == total        # first and last always
    assert len(sent) <= 2 + took / 0.05 + 1           # at most one per interval otherwise
    bare = ow.Pace(interval=10)
    assert bare.due() and not bare.due()             # without done/total: time only


def test_merged_chunked_is_base_then_extra(monkeypatch):
    monkeypatch.setattr(ow, 'CHUNK', 7)
    base = {f'a{i}': i for i in range(100)}
    extra = {f'a{i}': -i for i in range(50, 130)}
    before = (dict(base), dict(extra))
    assert ow.merged_chunked(base, extra) == {**base, **extra}
    assert (base, extra) == before                    # inputs unchanged
