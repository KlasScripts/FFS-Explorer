"""startup_log: what it records, the stall snapshot, and the size limits.
Each case runs in a fresh interpreter with HOME/LOCALAPPDATA pointed at a temp
folder, so faulthandler/excepthook state never leaks between tests and nothing
is written to the real user log folder."""
import os
import subprocess
import sys
import textwrap

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app')


def _run(tmp_path, body: str, timeout=60):
    env = dict(os.environ, HOME=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               XDG_STATE_HOME=str(tmp_path))
    code = f"import sys; sys.path.insert(0, {APP!r})\nimport startup_log\n" + textwrap.dedent(body)
    subprocess.run([sys.executable, '-c', code], env=env, timeout=timeout,
                   capture_output=True)
    sys.path.insert(0, APP)
    import startup_log
    env_backup = dict(os.environ)
    try:
        os.environ.update(HOME=str(tmp_path), LOCALAPPDATA=str(tmp_path),
                          XDG_STATE_HOME=str(tmp_path))
        return startup_log.log_dir()
    finally:
        os.environ.clear()
        os.environ.update(env_backup)


def _read(d, name):
    with open(os.path.join(d, name), encoding='utf-8') as f:
        return f.read()


def test_steps_and_uncaught_errors_are_logged(tmp_path):
    d = _run(tmp_path, """
        import threading
        startup_log.setup()
        startup_log.step('building main window')
        t = threading.Thread(target=lambda: 1 / 0, name='worker-x'); t.start(); t.join()
        startup_log.window_shown()
        raise RuntimeError('boom at startup')
    """)
    log = _read(d, startup_log_name())
    assert 'FFS Explorer starting' in log
    assert 'building main window' in log
    assert 'Uncaught thread exception: ZeroDivisionError' in log
    assert 'worker-x' not in log
    assert 'Uncaught exception: RuntimeError' in log
    assert 'boom at startup' not in log
    assert 'exiting' in log


def test_stall_writes_stack_snapshot(tmp_path):
    d = _run(tmp_path, """
        import time
        startup_log.WATCHDOG_SECONDS = 1
        startup_log.setup()
        def stuck_building_window():
            time.sleep(3)
        stuck_building_window()
    """)
    crash = _read(d, 'crash.log')
    assert 'Startup watchdog timeout' in crash
    assert '<external>' in crash and 'stuck_building_window' not in crash


def test_previous_crash_snapshot_kept_once(tmp_path):
    for _ in range(2):
        d = _run(tmp_path, """
            import time
            startup_log.WATCHDOG_SECONDS = 1
            startup_log.setup()
            time.sleep(2)
        """)
    assert os.path.getsize(os.path.join(d, 'crash.prev.log')) > 0
    assert sorted(f for f in os.listdir(d) if f.startswith('crash')) == ['crash.log', 'crash.prev.log']


def test_repeats_collapsed_and_file_rotates(tmp_path):
    d = _run(tmp_path, """
        startup_log.setup()
        for _ in range(10_000):
            startup_log.message('warning', 'Qt warning: same thing again')
        for i in range(20_000):
            startup_log.message('warning', f'distinct message {i:06d} ' + 'x' * 120)
    """, timeout=120)
    log = _read(d, startup_log_name())
    assert 'same thing again' not in log
    assert 'distinct message' not in log
    assert 'repeated 9,995 more times' in log or os.path.exists(os.path.join(d, startup_log_name() + '.1'))
    files = [f for f in os.listdir(d) if f.startswith('ffs-explorer.log')]
    assert len(files) <= 4                               # current + 3 backups
    assert all(os.path.getsize(os.path.join(d, f)) <= 1_100_000 for f in files)


def startup_log_name():
    sys.path.insert(0, APP)
    import startup_log
    return startup_log.LOG_NAME


def test_falls_back_when_normal_folder_cannot_be_written(tmp_path):
    blocker = tmp_path / 'not_a_folder'
    blocker.write_text('x')                      # the normal log folder sits "under" a file
    tmp = tmp_path / 'tmp'
    tmp.mkdir()
    env = dict(os.environ, HOME=str(blocker), LOCALAPPDATA=str(blocker),
               XDG_STATE_HOME=str(blocker), TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))
    code = (f"import sys; sys.path.insert(0, {APP!r})\nimport startup_log\n"
            "d = startup_log.setup(); assert startup_log.setup() == d\n"
            "startup_log.step('building main window'); print(d)")
    out = subprocess.run([sys.executable, '-c', code], env=env, timeout=60,
                         capture_output=True, text=True)
    d = out.stdout.strip()
    assert d.startswith(str(tmp)), out.stderr
    log = _read(d, startup_log_name())
    assert 'building main window' in log and 'using fallback' in log
    assert log.count('FFS Explorer starting') == 1


def test_crash_logging_on_when_crash_log_cannot_be_rotated(tmp_path):
    """Another running copy holds crash.log, so it can't become
    crash.prev.log: this copy still gets a crash log, crash-<pid>.log."""
    d = _run(tmp_path, """
        import os, time
        os.makedirs(startup_log.log_dir(), exist_ok=True)
        with open(os.path.join(startup_log.log_dir(), 'crash.log'), 'w') as f:
            f.write('older crash')
        def held(*a, **k):
            raise PermissionError('in use by another process')
        os.replace = held
        startup_log.WATCHDOG_SECONDS = 1
        startup_log.setup()
        def stuck_in_second_copy():
            time.sleep(3)
        stuck_in_second_copy()
    """)
    others = [f for f in os.listdir(d) if f.startswith('crash-') and f.endswith('.log')]
    assert len(others) == 1
    assert 'Startup watchdog timeout' in _read(d, others[0])
    assert _read(d, 'crash.log') == 'older crash'


def test_logs_exclude_case_and_workstation_data(tmp_path):
    d = _run(tmp_path, r"""
        import threading
        from pathlib import Path
        old_dir = Path(startup_log.log_dir()).parent
        old_dir.mkdir(parents=True)
        (old_dir / 'ffs-explorer.log').write_text('old-personal-case')
        startup_log.setup()
        data = r'C:\Users\private-workstation\Case-4821\EXTRACTION_FFS.zip'
        startup_log.step(data)
        startup_log.message('warning', data + ' /mobile/private-name.jpg chat-content https://private.invalid')
        def bad_worker():
            raise RuntimeError(data)
        worker = threading.Thread(target=bad_worker, name='pii-thread-name')
        worker.start()
        worker.join()
        # A compiled traceback may have an evidence path as its filename.
        exec(compile("raise ValueError('private-source-line')", '/mobile/private-name.jpg', 'exec'))
    """)
    log = _read(d, startup_log_name())
    assert 'Diagnostic at' in log and 'Uncaught exception: ValueError' in log
    for private in ('private-workstation', 'Case-4821', 'private-name.jpg', 'chat-content',
                    'private.invalid', 'pii-thread-name', 'old-personal-case', 'private-source-line'):
        assert private not in log
    assert os.path.basename(d) == 'shareable'
