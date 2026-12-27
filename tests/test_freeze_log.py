"""freeze_log: a stretch with no beats is logged as one freeze with its
length and where the 'GUI' thread was (and what else was busy); regular
beats log nothing; nothing is logged after stop(); the exit watchdog ends a
process stuck after "exiting" and writes its stacks, and leaves crash.log
empty on a normal exit."""
import importlib
import logging
import os
import subprocess
import sys
import threading
import time

import pytest

import freeze_log

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app')


@pytest.fixture
def fl(monkeypatch):
    m = importlib.reload(freeze_log)
    monkeypatch.setattr(m, 'THRESHOLD_S', 0.3)
    monkeypatch.setattr(m, 'SAMPLE_S', 0.05)
    yield m
    m.stop()


def _beat_for(m, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        m.beat()
        time.sleep(0.02)


def _busy_gui_work(seconds):
    end = time.monotonic() + seconds
    x = 0
    while time.monotonic() < end:
        x += 1
    return x


def _run_as_gui(m, body):
    """Run *body* on a thread that start()s the logger (so it is the 'GUI
    thread'); returns when it ends."""
    t = threading.Thread(target=lambda: (m.start(None), body()))
    t.start()
    t.join(30)


def test_freeze_logged_with_stack(fl, caplog):
    caplog.set_level(logging.INFO, logger='ffs_explorer.startup')
    _run_as_gui(fl, lambda: (_beat_for(fl, 0.4), _busy_gui_work(0.9), _beat_for(fl, 0.4)))
    # the longest freeze: on a busy machine a short extra one can also be
    # logged, from this thread itself being scheduled late
    rec = max(fl.recent, key=lambda r: r['seconds'])
    assert 0.6 < rec['seconds'] < 1.5
    assert rec['samples'] >= 3
    assert rec['stack'][0][2] == '_busy_gui_work'
    assert 'GUI froze' in caplog.text and '_busy_gui_work' in caplog.text
    assert 'freezes over' in fl.summary()


def test_regular_beats_log_nothing(fl, monkeypatch):
    # 1 s, not 0.3 s: under CPU load the beating thread itself can be
    # scheduled a few hundred ms late (seen once in 12 loaded runs)
    monkeypatch.setattr(fl, 'THRESHOLD_S', 1.0)
    _run_as_gui(fl, lambda: _beat_for(fl, 1.0))
    assert fl.recent == [] and fl.summary() is None


def test_other_busy_thread_reported(fl):
    stop = threading.Event()

    def _competing_worker():
        while not stop.is_set():
            sum(range(1000))
    w = threading.Thread(target=_competing_worker, name='ffs-caseopen_0')
    w.start()
    try:
        _run_as_gui(fl, lambda: (_beat_for(fl, 0.2), _busy_gui_work(0.8), _beat_for(fl, 0.3)))
    finally:
        stop.set(); w.join()
    others = max(fl.recent, key=lambda r: r['seconds'])['others']
    assert any(name == f'Thread {w.ident}' and any(fn == '_competing_worker' for _f, _n, fn in st)
               for name, st, _k in others)


def test_nothing_after_stop(fl):
    _run_as_gui(fl, lambda: (_beat_for(fl, 0.2), fl.stop(), time.sleep(0.8)))
    assert fl.recent == []


def test_event_loop_stack_recognised():
    assert freeze_log._in_event_loop((('ffs-explorer.py', 18083, 'main'), ('ffs-explorer.py', 18090, '<module>')))
    assert not freeze_log._in_event_loop((('x.py', 1, 'reload_tree'), ('ffs-explorer.py', 1, 'main')))


def test_qt_wait_recognised():
    """app.exec() at module level and a dialog's exec() are Qt's event
    loop, not Python work (v0.50.50 logs named those lines as causes)."""
    mod = (('ffs-explorer.py', 18471, '<module>'),)
    assert freeze_log._qt_wait(mod, None)
    dlg = (('ffs-explorer.py', 12649, '_open_process_dialog'), ('ffs-explorer.py', 18471, '<module>'))
    assert freeze_log._qt_wait(dlg, 'dlg.exec')
    assert not freeze_log._qt_wait(dlg, 'self._refresh_stats')
    assert not freeze_log._qt_wait(dlg, None)


def test_callee_read_from_bytecode():
    import json
    seen = []

    def grab(x):
        seen.append(freeze_log._callee(sys._getframe(1)))
        return x
    sorted([2, 1], key=grab)                      # this frame is in the call to sorted
    assert seen[0] == 'sorted'
    seen.clear()
    json.dumps([1], default=None, sort_keys=bool(grab(1)))
    assert seen[0] == 'grab'                      # the call running when grab looked
    f = sys._getframe()
    # outside the assert: pytest's own calls are on an assert's line too
    line_calls = freeze_log._line_calls(f)
    assert 'freeze_log._line_calls' in (line_calls or '')


def test_every_missed_freeze_counted(fl):
    """While the watcher is shut out the GUI thread can freeze several
    times: beat() notes each one and all are logged (only the last was,
    first version 2026-11-20), the longest with what the watcher saw."""
    fl._state['started'] = True     # a running logger (beats record nothing while off)
    fl._state['last'] = time.monotonic() - 0.7
    fl.beat()
    fl._state['last'] = time.monotonic() - 1.2
    fl.beat()
    fl._state['last'] = time.monotonic() - 0.6
    fl.beat()
    assert len(fl._state['missed']) == 3
    fl._log_missed(None, None, None, 0.0)
    assert fl._state['count'] == 3 and fl._state['missed'] == []
    recs = fl.recent[-3:]
    assert [round(r['seconds'], 1) for r in recs] == [0.7, 1.2, 0.6]
    assert recs[1]['same_stretch'] is None
    assert recs[0]['same_stretch'] == recs[2]['same_stretch'] == pytest.approx(recs[1]['seconds'])


def test_lock_holder_named(fl):
    """One thread holding Python's lock in a long C call (json.dumps): the
    GUI thread can get the lock back first, so beat() notes the gap; the
    freeze is logged with the thread that used the CPU meanwhile."""
    import json
    if not freeze_log._thread_cpu(threading.enumerate()):
        pytest.skip('no per-thread CPU time on this platform')
    big = [{'a': [i, str(i), [i] * 5]} for i in range(200_000)]
    t = time.perf_counter()
    json.dumps(big)
    reps = max(1, int(1.0 / max(time.perf_counter() - t, 0.01)))
    big = big * reps                              # one dumps of about 1 s

    def lock_holder():
        time.sleep(0.4)
        json.dumps(big)

    ident = []

    def attempt():
        fl.recent.clear()
        h = threading.Thread(target=lock_holder)
        h.start()
        ident.append(f'Thread {h.ident}')         # the log gives numbers, not names
        try:
            _run_as_gui(fl, lambda: _beat_for(fl, 2.5))
        finally:
            h.join()
        return max(fl.recent, key=lambda r: r['seconds']) if fl.recent else None

    def named(rec):
        # The holder is the thread credited with the most CPU meanwhile.
        # Not a fixed number of seconds: on a busy machine (other test runs,
        # the app open beside them) it gets less CPU in the same freeze, and
        # a 0.5 s floor failed 1 run in 3 (2026-11-21).
        return (rec is not None and rec['seconds'] > 0.6
                and rec['starved'] > 0.5 * rec['seconds'] and rec['held']
                and max(rec['held'], key=lambda h: h[3])[0] == ident[-1])
    rec = attempt()
    if not named(rec):
        rec = attempt()                           # once more if the machine was busy
    assert named(rec), rec


_CHILD = r"""
import sys, time
sys.path.insert(0, {app!r})
import freeze_log
f = open({crash!r}, 'a')
freeze_log.arm_exit_watchdog({secs})
if {hang}:
    time.sleep(30)
"""


@pytest.mark.parametrize('hang', [True, False])
def test_exit_watchdog(tmp_path, hang):
    crash = str(tmp_path / 'crash.log')
    code = _CHILD.format(app=APP, crash=crash, secs=1.0, hang=hang)
    t = time.monotonic()
    p = subprocess.run([sys.executable, '-c', code], timeout=20)
    took = time.monotonic() - t
    text = open(crash).read()
    if hang:
        assert p.returncode != 0 and took < 10
        assert text == ''
    else:
        assert p.returncode == 0 and text == ''


def test_beat_arms_nothing(fl, monkeypatch):
    """beat() only records the time: until 2026-11-19 it re-armed
    faulthandler.dump_traceback_later every second on the GUI thread
    (Windows crashes in beat() after long freezes)."""
    import faulthandler
    calls = []
    monkeypatch.setattr(faulthandler, 'dump_traceback_later', lambda *a, **k: calls.append(a))
    monkeypatch.setattr(faulthandler, 'dump_traceback', lambda *a, **k: calls.append(a))
    _run_as_gui(fl, lambda: _beat_for(fl, 1.5))
    assert calls == []


def test_long_freeze_dumps_every_thread_once(fl, monkeypatch, tmp_path):
    monkeypatch.setattr(fl, 'HARD_S', 0.8)
    crash = open(tmp_path / 'crash.log', 'w+')
    t = threading.Thread(target=lambda: (fl.start(crash), _beat_for(fl, 0.3),
                                         _busy_gui_work(1.6), _beat_for(fl, 0.4)))
    t.start()
    t.join(30)
    crash.flush()
    text = open(tmp_path / 'crash.log').read()
    assert text.count('GUI not responding for') == 1
    assert '_busy_gui_work' in text and 'Thread ' in text
    rec = max(fl.recent, key=lambda r: r['seconds'])
    assert rec['seconds'] > 1.2


def test_listeners_get_every_freeze_even_past_the_log_cap(fl, monkeypatch):
    """The scripted freeze check (app/freeze_check.py) hears every freeze,
    with the same text the log gets, also after MAX_LOGGED."""
    monkeypatch.setattr(fl, 'MAX_LOGGED', 0)
    heard = []
    fl.listeners.append(lambda s, text: heard.append((s, text)))
    _run_as_gui(fl, lambda: (_beat_for(fl, 0.4), _busy_gui_work(0.9), _beat_for(fl, 0.4)))
    assert heard
    s, text = max(heard)
    assert 0.6 < s < 1.5
    assert text.startswith('GUI froze')


def test_sampled_locals_freed_on_the_gui_thread(fl, monkeypatch):
    """A frame the watcher sampled owns its function's locals once the
    function returns; they must be freed on the GUI thread (in beat), never
    on the watcher: a QWidget freed there made PySide queue its delete to
    the GUI thread, which crashed (2026-12-08). The watcher is held in the
    middle of a sample until the sampled function has returned."""
    freed_on = []
    sampled, returned = threading.Event(), threading.Event()

    class Local:
        def __del__(self):
            freed_on.append(threading.current_thread().name)

    def holds_a_local():
        obj = Local()          # noqa: F841 (kept alive by this frame only)
        sampled.wait(5)        # until the watcher has this frame in a sample

    def in_sample(frames):
        for f in frames.values():
            while f is not None:
                if f.f_code is holds_a_local.__code__:
                    return True
                f = f.f_back
        return False

    real_cpu = fl._thread_cpu

    def cpu_after_return(threads):   # runs mid-sample, after the frames are taken
        seen = sys._getframe(1).f_locals
        frames = seen.get('frames') or {}
        if type(seen) is dict:
            seen.clear()         # Python 3.12: a copy the watcher's frame would keep
        if not sampled.is_set() and in_sample(frames):
            sampled.set()
            returned.wait(5)
        return real_cpu(threads)
    monkeypatch.setattr(fl, '_thread_cpu', cpu_after_return)

    before_beat = []

    def gui():
        fl.start(None)
        holds_a_local()
        returned.set()         # the watcher finishes its sample and lets go
        time.sleep(0.3)
        before_beat.extend(freed_on)
        fl.beat()
        time.sleep(0.3)        # the watcher's next samples: still not freed there

    t = threading.Thread(target=gui, name='gui')
    t.start()
    t.join(30)
    assert sampled.is_set()
    assert before_beat == []               # nothing freed on the watcher
    assert freed_on == ['gui']             # freed by beat, on the GUI thread


# ── the Preferences switch (off by default, owner 2026-12-15) ──────────

def _watchers():
    return [t for t in threading.enumerate() if t.name == 'ffs-freeze-watch' and t.is_alive()]


def test_off_by_default():
    m = importlib.reload(freeze_log)
    try:
        assert m.ENABLED is False
    finally:
        m.stop()


def test_window_shown_starts_it_only_when_enabled(fl, monkeypatch):
    import startup_log
    monkeypatch.setattr(startup_log, '_freeze_state', {'shown': False})
    monkeypatch.setattr(startup_log.crash_dump, 'reinstall', lambda: None)
    monkeypatch.setattr(startup_log, '_cancel_watchdog', lambda: None)
    fl.ENABLED = False
    startup_log.window_shown()
    assert not fl._state['started']
    fl.ENABLED = True
    monkeypatch.setattr(startup_log, '_freeze_state', {'shown': False})
    startup_log.window_shown()
    assert fl._state['started'] and not fl._state['stopped']


def test_switch_starts_and_stops_it_once_the_window_is_up(fl, monkeypatch):
    import startup_log
    monkeypatch.setattr(startup_log, '_freeze_state', {'shown': False})
    startup_log.set_freeze_logging(True)          # before the window: only noted
    assert fl.ENABLED and not fl._state['started']
    monkeypatch.setattr(startup_log, '_freeze_state', {'shown': True})
    startup_log.set_freeze_logging(True)
    assert fl._state['started'] and not fl._state['stopped']
    startup_log.set_freeze_logging(False)
    assert not fl.ENABLED and fl._state['stopped']


def test_started_again_after_stop_has_one_watcher_and_keeps_counts(fl):
    time.sleep(0.5)                                # earlier tests' watchers end
    before = set(_watchers())
    fl.start(None)
    fl._state['count'] = 3
    fl.stop()
    fl.start(None)                                 # ticked again
    assert fl._state['count'] == 3 and not fl._state['stopped']
    time.sleep(fl.SAMPLE_S * 6)                    # the old watcher wakes and ends
    assert len(set(_watchers()) - before) == 1


def test_beats_while_off_are_not_freezes_when_turned_on(fl, caplog):
    """Beats run all session; with the logger off they must record nothing,
    or turning it on reports the time since boot as one freeze (v0.50.155:
    'GUI froze 16520.39 s' the moment the preference was ticked)."""
    caplog.set_level(logging.INFO, logger='ffs_explorer.startup')
    fl.beat()                      # first beat of the session: 'last' was 0.0
    time.sleep(fl.THRESHOLD_S + 0.1)
    fl.beat()                      # a real gap, while off
    _run_as_gui(fl, lambda: _beat_for(fl, 0.5))
    assert fl._state['count'] == 0
    assert not [r for r in caplog.records if 'froze' in r.getMessage()]
