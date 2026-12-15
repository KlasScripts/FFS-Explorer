"""Case-safe startup diagnostics. Persist code locations, never error payloads."""

import atexit
import builtins
import logging
import logging.handlers
import os
import platform
import re
import sys
import threading
import time

import crash_dump

LOG_NAME = 'ffs-explorer.log'
CRASH_NAME = 'crash.log'
MAX_BYTES = 1_000_000
BACKUPS = 3
WATCHDOG_SECONDS = 60
QUIT_DUMP_SECONDS = 60
_REPEAT_LIMIT = 5

_logger = logging.getLogger('ffs_explorer.startup')
_log_dir: str | None = None
_crash_file = None
_watchdog = None
_t0 = time.monotonic()
_seen: dict[tuple, int] = {}
_seen_lock = threading.Lock()
_code_roots = (os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
               os.path.abspath(sys.base_prefix))
_steps = {
    'loading modules', 'Qt and app modules loaded', 'creating QApplication',
    'QApplication ready', 'worker processes configured', 'building main window',
    'main window built', 'main window show() called', 'main window shown, event loop running',
    'quitting: stopping background work', 'exiting',
}
_code_name = re.compile(r'(?:[A-Za-z_]\w*|<[a-z_]+>)\Z', re.ASCII)


def log_dir() -> str:
    if sys.platform == 'win32':
        base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~\\AppData\\Local')
        return os.path.join(base, 'FFS Explorer', 'logs', 'shareable')
    if sys.platform == 'darwin':
        return os.path.expanduser('~/Library/Logs/FFS Explorer/shareable')
    base = os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state')
    return os.path.join(base, 'FFS Explorer', 'logs', 'shareable')


def _candidate_dirs() -> list[str]:
    import tempfile
    return [log_dir(), os.path.join(tempfile.gettempdir(), 'FFS Explorer', 'logs', 'shareable'),
            os.path.join(os.path.dirname(os.path.abspath(sys.executable)), 'logs', 'shareable')]


def active_log_dir() -> str | None:
    return _log_dir


def code_location(frame, line=None) -> tuple[str, int, str]:
    code = frame.f_code
    filename = code.co_filename
    leaf = filename.replace('\\', '/').rsplit('/', 1)[-1]
    module = frame.f_globals.get('__name__', '').rsplit('.', 1)[-1]
    module_file = (leaf in {module + '.py', '__init__.py'}
                   or (module == '__main__' and leaf == 'ffs-explorer.py'))
    # Frozen modules may carry build-time relative source filenames.
    trusted = module_file and any(filename.startswith(root + os.sep) for root in _code_roots)
    if getattr(sys, 'frozen', False) and not os.path.isabs(filename):
        trusted = module_file
    if filename in {'<frozen importlib._bootstrap>', '<frozen importlib._bootstrap_external>'}:
        trusted = True
    lineno = frame.f_lineno if line is None else line
    if not trusted:
        return '<external>', lineno, '<hidden>'
    return leaf, lineno, (
        code.co_name if _code_name.fullmatch(code.co_name) else '<hidden>'
    )


def _location_text(frame, line=None) -> str:
    filename, lineno, function = code_location(frame, line)
    return f'{filename}:{lineno} {function}'


def setup() -> str | None:
    global _log_dir, _crash_file
    if _log_dir is not None:
        return _log_dir
    for candidate in _candidate_dirs():
        try:
            os.makedirs(candidate, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(
                os.path.join(candidate, LOG_NAME), maxBytes=MAX_BYTES,
                backupCount=BACKUPS, encoding='utf-8',
            )
        except OSError:
            continue
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)-7s %(message)s'))
        _logger.addHandler(handler)
        _logger.setLevel(logging.INFO)
        _logger.propagate = False
        _log_dir = candidate
        break
    if _log_dir is None:
        return None

    _crash_file = _open_crash_file(_log_dir)
    _enable_native_crash_dump(_log_dir)
    _arm_watchdog(WATCHDOG_SECONDS, 'Startup watchdog timeout')
    _install_excepthooks()
    atexit.register(_at_exit)
    _logger.info('FFS Explorer starting')
    try:
        from version import app_version
        version = app_version() or ''
        if not re.fullmatch(r'v?\d+(?:\.\d+){1,3}(?:-\d+(?:-g[0-9a-f]+)?)?', version):
            version = 'unknown version'
        _logger.info('FFS Explorer %s | %s | Python %s', version, sys.platform,
                     platform.python_version())
    except Exception:
        pass
    if _log_dir != log_dir():
        _logger.warning('Normal diagnostics folder unavailable; using fallback')
    return _log_dir


def step(message: str) -> None:
    if message in _steps:
        _logger.info('[+%.2fs] %s', time.monotonic() - _t0, message)


def window_shown() -> None:
    _cancel_watchdog()
    step('main window shown, event loop running')
    crash_dump.reinstall()   # now Qt is up, in case a library replaced the filter
    _freeze_state['shown'] = True
    try:
        import freeze_log
        if freeze_log.ENABLED:
            freeze_log.start(_crash_file)
        else:
            _logger.info('freeze logger off (Preferences > Performance)')
    except Exception:
        pass


_freeze_state = {'shown': False}


def set_freeze_logging(on: bool) -> None:
    """Preferences ▸ Performance "Log window freezes": on starts the
    freeze logger now (once the window is up), off stops it."""
    try:
        import freeze_log
        freeze_log.ENABLED = bool(on)
        if not _freeze_state['shown']:
            return              # window_shown starts it
        if on:
            freeze_log.start(_crash_file)
        else:
            freeze_log.stop()
            _logger.info('freeze logger off (Preferences > Performance)')
    except Exception:
        pass


def quitting() -> None:
    try:
        import freeze_log
        freeze_log.stop()
    except Exception:
        pass
    _arm_watchdog(QUIT_DUMP_SECONDS, 'Shutdown watchdog timeout')
    step('quitting: stopping background work')


def message(level: str, _text: str) -> None:
    """Record severity and code location. The caller's free text is private."""
    try:
        where = _location_text(sys._getframe(1))
        severity = logging.ERROR if level.lower() == 'error' else logging.WARNING
        key = (severity, where)
        with _seen_lock:
            n = _seen.get(key, 0) + 1
            _seen[key] = n
        if n <= _REPEAT_LIMIT:
            _logger.log(severity, 'Diagnostic at %s%s', where,
                        ' (further repeats not logged)' if n == _REPEAT_LIMIT else '')
    except Exception:
        pass


def _open_crash_file(directory):
    path = os.path.join(directory, CRASH_NAME)
    try:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            os.replace(path, os.path.join(directory, 'crash.prev.log'))
    except OSError:
        path = os.path.join(directory, f'crash-{os.getpid()}.log')
    try:
        return open(path, 'a', encoding='utf-8')
    except OSError:
        return None


_native_file = None
# written to the native dump file at a normal exit (_at_exit)
_EXIT_MARK = '--- run ended normally ---'
_FH_FRAME = re.compile(r'^\s*File "(?P<path>[^"]*)", line (?P<line>\d+) in (?P<func>\S+)')
_FH_HEAD = re.compile(r'^(Windows fatal exception|Fatal Python error|'
                      r'(Current thread|Thread) 0x[0-9a-fA-F]+)')


def _native_raw_path(directory: str) -> str:
    """Python's own dump of a native crash, outside the shareable folder:
    it holds full file paths (the user's folder name)."""
    return os.path.join(os.path.dirname(directory), 'native_crash.raw')


def _enable_native_crash_dump(directory: str) -> None:
    """A native crash (an access violation in a library, 0xc0000005) ends
    the process with no Python traceback: without this the app vanished
    with nothing logged (v0.50.129 Process Case on IOS17, 2026-12-07,
    three times). faulthandler writes every thread's stack to a private
    file; the next start copies it into crash.log as code locations only
    (file name, line, function), as the freeze dumps."""
    global _native_file
    raw = _native_raw_path(directory)
    try:
        if os.path.exists(raw) and os.path.getsize(raw) > 0:
            with open(raw, encoding='utf-8', errors='replace') as f:
                text = f.read()
            # faulthandler on Windows also dumps an exception a library
            # raised and handled itself (0x8001010d from the folder dialog's
            # COM call): the run went on and ended normally, which the
            # mark written at exit shows. Reported as such, not as a crash
            # (v0.50.150 test, 2026-12-14).
            ended_normally = text.rstrip().endswith(_EXIT_MARK)
            dump = text.rstrip()[:-len(_EXIT_MARK)] if ended_normally else text
            prev_stamp = _run_stamp_of(dump)
            if not ended_normally:
                head, message = ('The previous run ended in a native crash:',
                                 'The previous run ended in a native crash (stacks in crash.log)')
                dmp = crash_dump.dump_name(prev_stamp) if prev_stamp else None
                if dmp and os.path.exists(os.path.join(os.path.dirname(directory), dmp)):
                    head += (f'\n(A Windows crash dump with the native stacks was saved in the '
                             f'private log folder, not this one: {dmp}. It can hold case text; '
                             f'read it there with scripts/read_crash_dump.py.)')
            else:
                head, message = ('The previous run ended normally; during it Windows reported an '
                                 'exception that a library handled (not a crash):',
                                 'The previous run ended normally; an exception a library handled '
                                 'was reported by Windows (stacks in crash.log)')
            if shareable_native_dump(dump):
                report = f'\n{head}\n' + ''.join(f'{line}\n' for line in shareable_native_dump(dump))
                if _crash_file is not None:
                    _crash_file.write(report)
                    _crash_file.flush()
                if not ended_normally:
                    # crash.log is replaced at every start, so a crash was gone
                    # two starts later (v0.50.152 test, 2026-12-15): each one is
                    # also kept in a file of its own.
                    _keep_crash_report(directory, prev_stamp, report)
                (_logger.info if ended_normally else _logger.error)('%s', message)
        import faulthandler
        stamp = crash_dump.run_stamp()
        _native_file = open(raw, 'w', encoding='utf-8')
        _native_file.write(f'{_RUN_MARK}{stamp}\n')
        _native_file.flush()
        # before faulthandler: it passes an abort on to the handler set here
        crash_dump.prune(os.path.dirname(directory))
        crash_dump.install(os.path.dirname(directory), stamp)
        faulthandler.enable(file=_native_file, all_threads=True)
        if sys.stderr is None:
            # A windowed build has no stderr, where Python writes why it
            # stopped ("Fatal Python error: <reason>"): only the abort that
            # follows reached the dump (v0.50.131, IOS17 search after Process
            # Case, 2026-12-07). The same private file takes it.
            os.dup2(_native_file.fileno(), 2)
    except Exception:
        pass


_RUN_MARK = '--- run '
KEEP_CRASH_REPORTS = 10


def _run_stamp_of(text: str) -> str | None:
    """The run id written first in native_crash.raw (crash_dump.run_stamp)."""
    first = text.split('\n', 1)[0].strip()
    stamp = first[len(_RUN_MARK):] if first.startswith(_RUN_MARK) else ''
    return stamp if re.fullmatch(r'\d{8}-\d{6}-\d+', stamp) else None


def _keep_crash_report(directory: str, stamp: str | None, report: str) -> None:
    """The shareable report of one crash in shareable/crashes/, newest
    KEEP_CRASH_REPORTS kept."""
    try:
        folder = os.path.join(directory, 'crashes')
        os.makedirs(folder, exist_ok=True)
        name = f'crash-{stamp or time.strftime("%Y%m%d-%H%M%S")}.log'
        with open(os.path.join(folder, name), 'w', encoding='utf-8') as f:
            f.write(report.lstrip('\n'))
        kept = sorted((os.path.join(folder, n) for n in os.listdir(folder) if n.endswith('.log')),
                      key=os.path.getmtime, reverse=True)
        for old in kept[KEEP_CRASH_REPORTS:]:
            os.remove(old)
    except OSError:
        pass


_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|<[^<>]*>")
_PATHLIKE = re.compile(r'\S*[\\/]\S*')


def _shareable_reason(line: str) -> str:
    """A crash header line with its reason ('Fatal Python error:
    PyEval_RestoreThread: the function must be called with the GIL held')
    kept, quoted text dropped and any path cut to its file name; a thread
    header is cut to 'Thread 0x...'."""
    head = _FH_HEAD.match(line).group(0)
    if head.startswith(('Thread', 'Current thread')):
        return head
    reason = _QUOTED.sub('…', line[len(head):])
    reason = _PATHLIKE.sub(lambda m: re.split(r'[\\/]', m.group(0).rstrip('\\/'))[-1], reason)
    return (head + reason)[:300]


def shareable_native_dump(text: str) -> list[str]:
    """faulthandler's dump reduced to its headers and code locations
    ('name.py:12 func'): no folder paths, nothing else."""
    out = []
    for line in text.splitlines():
        m = _FH_FRAME.match(line)
        if m:
            name = re.split(r'[\\/]', m['path'])[-1]
            func = m['func'] if _code_name.match(m['func']) else '?'
            out.append(f'  {name}:{m["line"]} {func}')
        elif _FH_HEAD.match(line.strip()):
            out.append(_shareable_reason(line.strip()))
    return out


# Frames sampled by a watchdog thread, never let go (see write_stack_snapshot).
_kept_frames: list = []


def write_stack_snapshot(file, event: str, hold: list | None = None) -> None:
    """Every thread's stack to *file*. Each frame object reached is kept in
    *hold* (default: for the session): a frame whose function has returned
    owns its locals, and letting go of it here would free any QWidget among
    them off the GUI thread (freeze_log._tick)."""
    try:
        if file is None:
            return
        keep = _kept_frames if hold is None else hold
        file.write(f'\n{time.strftime("%Y-%m-%d %H:%M:%S")} {event}\n')
        frames = sys._current_frames()
        keep.append(frames)
        for index, frame in enumerate(frames.values(), 1):
            file.write(f'Thread {index}:\n')
            for _ in range(50):
                if frame is None:
                    break
                file.write(f'  {_location_text(frame)}\n')
                frame = frame.f_back
                if frame is not None:
                    keep.append(frame)
        file.flush()
    except Exception:
        pass


def _cancel_watchdog() -> None:
    global _watchdog
    if _watchdog is not None:
        _watchdog.cancel()
        _watchdog = None


def _arm_watchdog(seconds, event) -> None:
    global _watchdog
    _cancel_watchdog()
    if _crash_file is not None:
        _watchdog = threading.Timer(seconds, write_stack_snapshot, (_crash_file, event))
        _watchdog.daemon = True
        _watchdog.start()


def _install_excepthooks() -> None:
    def record(exc_type, tb, event):
        try:
            name = exc_type.__name__
            if getattr(builtins, name, None) is not exc_type:
                name = 'Exception'
            lines = [f'{event}: {name}']
            for _ in range(50):
                if tb is None:
                    break
                lines.append(f'  {_location_text(tb.tb_frame, tb.tb_lineno)}')
                tb = tb.tb_next
            _logger.error('%s', '\n'.join(lines))
        except Exception:
            pass

    sys.excepthook = lambda kind, _value, tb: record(kind, tb, 'Uncaught exception')
    threading.excepthook = lambda args: record(
        args.exc_type, args.exc_traceback, 'Uncaught thread exception',
    )
    sys.unraisablehook = lambda args: record(
        args.exc_type, args.exc_traceback, 'Unraisable exception',
    )


def _at_exit() -> None:
    try:
        for (_, where), count in sorted(_seen.items(), key=lambda entry: -entry[1])[:20]:
            if count > _REPEAT_LIMIT:
                _logger.info('repeated %s more times at %s', f'{count - _REPEAT_LIMIT:,}', where)
        import freeze_log
        if line := freeze_log.summary():
            _logger.info('%s', line)
        step('exiting')
        if _native_file is not None:
            _native_file.write(f'\n{_EXIT_MARK}\n')
            _native_file.flush()
        _cancel_watchdog()
        freeze_log.arm_exit_watchdog()
    except Exception:
        pass
