"""Process Case's stages in a child process of their own (phase 2 of the
Process Case plan). The window's process only waits for messages.

Why: in the window's process every stage's Python work (unpacking, the
header scan's readers, duplicate hashing, saving results) shared one
interpreter lock with the window, which stalled it 1-6 s at a time during
Process Case on IOS17 (freeze check, v0.50.134, 2026-12-08). A child has a
lock of its own.

One host per Process Case run (`StageHost.start`), kept for every stage of
the run, started at below-normal priority (`child_priority`) so the window
is served first. A stage is the same `process_stages` function as before,
called by name with the same arguments (`StageHost.call`); the callbacks it
reports through (progress, discovery, item_done...) come back as messages
and are called on the caller's thread, and its cancel_check reads a flag the
caller's own cancel_check sets. Several calls can run at once (duplicates
and the integrity hash run beside the other stages): each runs on a thread
of its own in the child. Duplicate hashing, the embedded-media sweep and
media metadata each used to start their own process pool at the full
CPU or disk setting; while duplicate hashing may still start a pool they
share one budget (`PoolBudget`) of max(CPU_PROCESSES, DISK_PROCESSES).

What crosses the pipe is kept in small pieces, since a big pickle or
unpickle is one call that holds the window's lock for its whole length: the
file list and folder map go by their mapped file (`file_table`) with only
the changes made since the case opened, in chunks; a big dict result comes
back in chunks too.

On Windows the child and every process it starts are in a job object that
ends them all when the window's process ends, even in a crash (B-100:
worker processes left running after the app was gone).

Errors: `HostUnavailable` when the child could not start (the caller then
runs the stage on its own thread, as before); `StageFailed` when the stage
raised or the child ended during it (the caller reports it, never runs it
again in the window's process: whatever ended the child could end the
window). `process_stages.StageSkipped` is raised again as itself.

Qt-free. Tests: tests/test_stage_host.py, tests/test_pool_budget.py.
"""
from __future__ import annotations

import parent_watch
import atexit
import itertools
# Imported before this module's atexit handler is registered, so its own
# exit handler (which waits for a non-daemon child) runs after ours.
import multiprocessing.util  # noqa: F401
import logging
import os
import queue
import sys
import threading
import time
import traceback
import weakref

# The functions a host runs, by name, all in process_stages.
STAGES = frozenset({
    'header_scan', 'unpack_archives', 'integrity_hash', 'embedded_media_sweep',
    'media_metadata', 'duplicates',
    'discover_archives', '_gzip_archive_types',
})

# helpers with no cancel_check of their own
_NO_CANCEL = frozenset({'discover_archives', '_gzip_archive_types'})

CHUNK = 5000              # dict items per message, both ways
READY_TIMEOUT_S = 180.0   # a frozen build on a slow, busy machine can take a while
POLL_S = 0.1              # how often a waiting call looks at its cancel_check


class PoolBudget:
    """How many worker processes beside-stages may start in this process.

    Preferences set two counts (A-98): CPU for the embedded-media sweep
    and media metadata, disk for duplicate hashing. Each stage started its
    own pool of that many processes, so a duplicate run beside either CPU
    stage started both. The pools stay separate (a cancel still ends only
    that stage's workers) but their sizes share one budget of
    max(cpu, disk): while duplicate hashing may still start a pool, a CPU
    stage starts only its share; once duplicate hashing has decided it
    will not, or its pool has shut down, a CPU stage starts its full
    count. A run that does not put those stages beside each other is
    unchanged. No budget is installed in the window's process, including
    when the child could not start, so those runs keep today's sizes.
    """

    def __init__(self, cpu: int, disk: int, share: bool):
        self.cpu = max(1, int(cpu))
        self.disk = max(1, int(disk))
        self.total = max(self.cpu, self.disk)
        # One process is not a pool (the stages already skip it), and a
        # budget of one cannot be split.
        self.share = bool(share) and self.cpu > 1 and self.disk > 1 and self.total >= 2
        if self.share:
            self.cpu_share, self.disk_share = _split_shares(self.cpu, self.disk, self.total)
        else:
            self.cpu_share, self.disk_share = self.cpu, self.disk
        self._lock = threading.Lock()
        # True from the moment sharing is on until duplicate hashing has
        # decided it will not start a pool, or that pool has shut down.
        # Set before any stage runs so a CPU stage cannot take the whole
        # budget in the gap before duplicate hashing's message is handled.
        self._disk_limits_cpu = self.share

    def cpu_workers(self, want: int) -> int:
        want = _as_count(want)
        if want <= 1:
            return want
        with self._lock:
            cap = self.cpu_share if (self.share and self._disk_limits_cpu) else self.cpu
            return min(want, cap)

    def disk_workers(self, want: int) -> int:
        want = _as_count(want)
        if want <= 1 or not self.share:
            return min(want, self.disk) if want > 1 else want
        return min(want, self.disk_share)

    def disk_pool(self, using: bool) -> None:
        """Duplicate hashing is starting a process pool, or it is not
        (decided not to, or the pool has shut down)."""
        with self._lock:
            self._disk_limits_cpu = bool(using) and self.share


def _as_count(want: int) -> int:
    try:
        return int(want)
    except (TypeError, ValueError):
        return 1


def _split_shares(cpu: int, disk: int, total: int) -> tuple[int, int]:
    """(cpu_share, disk_share) summing to *total*, each at least 1 and
    not above that kind's own preference. Proportional to the two
    preferences, so a larger CPU setting keeps more of the budget."""
    cpu_share = int(round(total * cpu / (cpu + disk)))
    cpu_share = min(cpu, max(1, cpu_share))
    disk_share = total - cpu_share
    if disk_share < 1:
        disk_share = 1
        cpu_share = total - 1
    if disk_share > disk:
        disk_share = disk
        cpu_share = min(cpu, max(1, total - disk_share))
    if cpu_share < 1:
        cpu_share = 1
        disk_share = total - 1
    return cpu_share, disk_share


def share_pool(dedup: bool, cpu_stage: bool) -> bool:
    """True when duplicate hashing and a CPU-pool stage (the sweep or
    media metadata) will both run, so their pools must share a budget.
    The header scan's pool is not included: it has finished before
    duplicate hashing starts. LevelDB's pool is not in this child."""
    return bool(dedup and cpu_stage)


_budget: PoolBudget | None = None


def install_pool_budget(cpu: int, disk: int, share: bool) -> PoolBudget:
    """Install the budget for this process. The stage-host child does
    this from the run's settings; tests install one directly."""
    global _budget
    _budget = PoolBudget(cpu, disk, share)
    return _budget


def clear_pool_budget() -> None:
    global _budget
    _budget = None


def cpu_pool_size(want: int) -> int:
    """Worker processes a CPU stage may start. *want* when this process
    has no budget (the window, including when the child could not start)."""
    budget = _budget
    return want if budget is None else budget.cpu_workers(want)


def disk_pool_size(want: int) -> int:
    budget = _budget
    return want if budget is None else budget.disk_workers(want)


def note_disk_pool(using: bool) -> None:
    budget = _budget
    if budget is not None:
        budget.disk_pool(using)


def note_pool_capped(what: str, used: int, asked: int) -> None:
    """One log line when a stage started fewer processes than its setting.
    Counts only: startup_log.message drops the text, and a cap is not a
    warning. `_relog` keeps this line (the child forwards it)."""
    if used >= asked:
        return
    _relog(logging.INFO,
           f'{what}: {used} worker processes (the setting is {asked}; '
           f'duplicate hashing and the CPU stages share one budget)')


class HostUnavailable(Exception):
    """The child could not start: run the stage in this process instead."""


class StageFailed(Exception):
    """The stage raised in the child, or the child ended while it ran."""


# ── The window's side ───────────────────────────────────────────────────────

_live: 'weakref.WeakSet[StageHost]' = weakref.WeakSet()


@atexit.register
def _close_all() -> None:
    """At exit, before multiprocessing's own exit handler (registered
    earlier, so run later) would wait for the child: end every host now."""
    for host in list(_live):
        try:
            host.close(wait=1.0)
        except Exception:
            pass

class _Call:
    __slots__ = ('q', 'cancelled')

    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.cancelled = False


class StageHost:
    """The child process and the calls running in it. Thread-safe."""

    def __init__(self, proc, conn):
        self._proc = proc
        self._conn = conn
        self._send_lock = threading.Lock()
        self._calls: dict[int, _Call] = {}
        self._calls_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._ready = threading.Event()
        self._gone = threading.Event()
        self._gone_reason = ''
        self._closing = False
        self._reader = threading.Thread(target=self._read, name='ffs-stage-host-read',
                                        daemon=True)
        self._reader.start()

    @classmethod
    def start(cls, settings: dict | None = None) -> 'StageHost':
        """Start the child; returns at once (its imports run meanwhile).
        Raises HostUnavailable if it cannot be started. *settings*: the
        worker counts (`cpu`, `disk`) the stages use, from Preferences,
        and `share_pool` when duplicate hashing runs beside a CPU stage
        so those pools share one budget."""
        try:
            import multiprocessing as mp
            ctx = mp.get_context('spawn')
            here, there = ctx.Pipe(duplex=True)
            proc = parent_watch.spawn_process(_child_main, args=(there, dict(settings or {})),
                               name='ffs-process-case', daemon=False)
            proc.start()
            there.close()
        except Exception as exc:
            raise HostUnavailable(f'could not start ({type(exc).__name__}: {exc})') from exc
        in_job = kill_with_this_process(proc.pid)
        _relog(logging.INFO, f'Process Case: stage process started'
                             f'{"" if in_job or sys.platform != "win32" else " (not in the job object)"}')
        host = cls(proc, here)
        _live.add(host)
        return host

    # -- calling a stage

    def call(self, fn: str, kwargs: dict, events: dict | None = None,
             cancel_check=None):
        """Run process_stages.<fn>(**kwargs) in the child and return its
        result. *events*: {keyword: callable}, the stage's callbacks, called
        here. *cancel_check*: polled here; once true the stage's own
        cancel_check is true in the child."""
        if fn not in STAGES:
            raise ValueError(fn)
        if not self._wait_ready():
            raise HostUnavailable(self._gone_reason or 'did not start')
        events = dict(events or {})
        cid = next(self._ids)
        call = _Call()
        with self._calls_lock:
            self._calls[cid] = call
        try:
            try:
                self._send_args(cid, fn, kwargs, list(events))
            except (OSError, EOFError) as exc:
                raise StageFailed(f'the stage process ended ({exc})') from exc
            except Exception as exc:          # an argument that would not pickle
                raise StageFailed(f'could not send the stage its arguments '
                                  f'({type(exc).__name__}: {exc})') from exc
            parts: dict[tuple, list] = {}
            while True:
                # looked at between messages too: a stage that reports often
                # never leaves the queue empty for long
                if not call.cancelled and cancel_check is not None and cancel_check():
                    call.cancelled = True
                    try:
                        self._send(('cancel', cid))
                    except (OSError, EOFError, ValueError):
                        pass
                try:
                    msg = call.q.get(timeout=POLL_S)
                except queue.Empty:
                    continue
                kind = msg[0]
                if kind == 'event':
                    events[msg[1]](*msg[2])
                elif kind == 'part':
                    parts.setdefault(msg[1], []).append(msg[2])
                elif kind == 'done':
                    return _join(msg[1], parts)
                elif kind == 'skipped':
                    import process_stages
                    raise process_stages.StageSkipped(msg[1])
                elif kind == 'error':
                    raise StageFailed(msg[1])
                elif kind == 'gone':
                    raise StageFailed(f'the stage process ended ({msg[1]})')
        finally:
            with self._calls_lock:
                self._calls.pop(cid, None)

    def _wait_ready(self) -> bool:
        end = time.monotonic() + READY_TIMEOUT_S
        while not self._ready.is_set():
            if (self._gone.is_set() or time.monotonic() > end
                    or not self._proc.is_alive()):
                return False
            self._ready.wait(0.1)
        return not self._gone.is_set()

    def _send(self, msg) -> None:
        with self._send_lock:
            self._conn.send(msg)

    def _send_args(self, cid: int, fn: str, kwargs: dict, event_names: list) -> None:
        """The arguments, a big mapping in pieces (_split_mapping), then 'run'.
        One lock for the whole call so another call's pieces never mix in."""
        plain, mappings = {}, []
        for key, value in kwargs.items():
            head_items = _split_mapping(value)
            if head_items is None:
                plain[key] = value
            else:
                mappings.append((key,) + head_items)
        with self._send_lock:
            for key, head, items in mappings:
                self._conn.send(('map', cid, key, head))
                for chunk in _chunks(items):
                    self._conn.send(('map_part', cid, key, chunk))
            self._conn.send(('run', cid, fn, plain, event_names))

    # -- messages from the child

    def _read(self) -> None:
        reason = 'closed'
        try:
            while True:
                msg = self._conn.recv()
                kind = msg[0]
                if kind == 'ready':
                    self._ready.set()
                elif kind == 'log':
                    _relog(msg[1], msg[2])
                else:
                    with self._calls_lock:
                        call = self._calls.get(msg[1])
                    if call is not None:
                        call.q.put((kind,) + tuple(msg[2:]))
        except (EOFError, OSError) as exc:
            reason = 'closed' if self._closing else f'{type(exc).__name__}'
        except Exception as exc:          # a message that would not unpickle
            reason = f'{type(exc).__name__}: {exc}'
        code = None
        try:
            self._proc.join(1.0)
            code = self._proc.exitcode
        except Exception:
            pass
        if code not in (None, 0) and not self._closing:
            reason = f'exit code {code:#x}' if code > 255 else f'exit code {code}'
        self._gone_reason = reason
        self._gone.set()
        with self._calls_lock:
            pending = list(self._calls.values())
        for call in pending:
            call.q.put(('gone', reason))
        if not self._closing:
            _relog(logging.WARNING, f'Process Case: the stage process ended ({reason})')

    # -- the end

    @property
    def alive(self) -> bool:
        return not self._gone.is_set() and self._proc.is_alive()

    def close(self, wait: float = 5.0) -> None:
        """Ask the child to end (its running stages are cancelled first),
        then end it and anything it started if it has not ended by *wait*.
        Called on a thread of its own by the dialog: the wait is never on
        the window's thread."""
        self._closing = True
        try:
            self._send(('quit',))
        except Exception:
            pass
        try:
            self._proc.join(wait)
        except Exception:
            pass
        try:
            if self._proc.is_alive():
                end_process_tree(self._proc)
        except Exception:
            pass
        try:
            self._conn.close()
        except Exception:
            pass

    def close_later(self) -> None:
        threading.Thread(target=self.close, name='ffs-stage-host-close', daemon=True).start()


def _relog(level: int, text: str) -> None:
    try:
        import startup_log
        startup_log._logger.log(level, '[process case] %s', text)
    except Exception:
        pass


# ── Big values in pieces ────────────────────────────────────────────────────

def _chunks(items: list):
    for i in range(0, len(items), CHUNK):
        yield items[i:i + CHUNK]


def _split_mapping(value):
    """(head, items) for a value sent in pieces: a file_table mapping goes by
    its mapped file plus its changes, a plain dict of more than CHUNK items
    as its items. None for anything else (sent as it is)."""
    try:
        import file_table
        layered = isinstance(value, file_table._Layered)
    except Exception:
        layered = False
    if layered:
        copy = value.copy()              # retries if another thread changes it
        return ((type(value).__name__, copy.table.path, set(copy.gone)),
                list(copy.top.items()))
    if type(value) is dict and len(value) > CHUNK:
        return ('dict', None, None), list(value.items())
    return None


def _join_mapping(head, items: list):
    kind, path, gone = head
    if kind == 'dict':
        return dict(items)
    import file_table
    return file_table._reopen(kind, path, dict(items), gone)


def _split_result(result, send_part) -> object:
    """*result* with each big dict in it (itself, or an item of a tuple, or
    a value of a small dict) replaced by a marker, its items sent first
    through *send_part(key, items)*."""
    counter = itertools.count()

    def one(v):
        if type(v) is dict and len(v) > CHUNK:
            key = ('big', next(counter))
            items = list(v.items())
            for chunk in _chunks(items):
                send_part(key, chunk)
            return _Big(key)
        return v

    if type(result) is tuple:
        return tuple(one(v) for v in result)
    if type(result) is dict and len(result) <= CHUNK:
        return {k: one(v) for k, v in result.items()}
    return one(result)


class _Big:
    __slots__ = ('key',)

    def __init__(self, key):
        self.key = key


def _join(result, parts: dict):
    def one(v):
        if isinstance(v, _Big):
            out = {}
            for chunk in parts.get(v.key, ()):
                out.update(chunk)
            return out
        return v
    if type(result) is tuple:
        return tuple(one(v) for v in result)
    if type(result) is dict:
        return {k: one(v) for k, v in result.items()}
    return one(result)


# ── Ending processes ────────────────────────────────────────────────────────

_job = None
_job_lock = threading.Lock()


def kill_with_this_process(pid: int) -> bool:
    """Put process *pid* in this process's kill-on-close job object
    (Windows): it, and every process it starts afterwards, ends when this
    process ends, crash included. False where that is not possible."""
    if sys.platform != 'win32':
        return False
    global _job
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int,
                                                ctypes.c_void_p, wintypes.DWORD)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        with _job_lock:
            if _job is None:
                class _Basic(ctypes.Structure):
                    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64),
                                ('PerJobUserTimeLimit', ctypes.c_int64),
                                ('LimitFlags', wintypes.DWORD),
                                ('MinimumWorkingSetSize', ctypes.c_size_t),
                                ('MaximumWorkingSetSize', ctypes.c_size_t),
                                ('ActiveProcessLimit', wintypes.DWORD),
                                ('Affinity', ctypes.c_size_t),
                                ('PriorityClass', wintypes.DWORD),
                                ('SchedulingClass', wintypes.DWORD)]

                class _Io(ctypes.Structure):
                    _fields_ = [(n, ctypes.c_uint64) for n in (
                        'ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                        'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

                class _Extended(ctypes.Structure):
                    _fields_ = [('BasicLimitInformation', _Basic),
                                ('IoInfo', _Io),
                                ('ProcessMemoryLimit', ctypes.c_size_t),
                                ('JobMemoryLimit', ctypes.c_size_t),
                                ('PeakProcessMemoryUsed', ctypes.c_size_t),
                                ('PeakJobMemoryUsed', ctypes.c_size_t)]
                job = k32.CreateJobObjectW(None, None)
                if not job:
                    return False
                info = _Extended()
                JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                JobObjectExtendedLimitInformation = 9
                if not k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation,
                                                   ctypes.byref(info), ctypes.sizeof(info)):
                    k32.CloseHandle(job)
                    return False
                _job = job               # kept open for this process's life
            PROCESS_SET_QUOTA, PROCESS_TERMINATE = 0x0100, 0x0001
            h = k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
            if not h:
                return False
            try:
                return bool(k32.AssignProcessToJobObject(_job, h))
            finally:
                k32.CloseHandle(h)
    except Exception:
        return False


def end_process_tree(proc, grace: float = 2.0, wait_children: bool = False) -> None:
    """End *proc* and every process it started. Terminating only the child
    leaves its worker pool running on its own: a spawned
    ProcessPoolExecutor's workers outlived their terminated owner (checked
    2026-11-28, review of the first open). The child is paused first, so it
    cannot start another while its processes are listed (psutil); without
    psutil only the child is ended. *wait_children*: also wait up to *grace*
    seconds for the processes it started to be gone."""
    kids = []
    try:
        import psutil
        p = psutil.Process(proc.pid)
        try:
            p.suspend()
        except Exception:
            pass
        kids = p.children(recursive=True)
    except Exception:
        pass
    for k in kids:
        try:
            k.kill()
        except Exception:
            pass
    try:
        if proc.is_alive():
            proc.kill()
        proc.join(grace)
    except Exception:
        pass
    if kids and wait_children:
        try:
            import psutil
            psutil.wait_procs(kids, timeout=grace)
        except Exception:
            pass


# ── The child's side ────────────────────────────────────────────────────────

class _PipeLog(logging.Handler):
    """The child's log lines, sent to the window's process for its log."""

    def __init__(self, send):
        super().__init__(logging.INFO)
        self._send_msg = send

    def emit(self, record):
        try:
            self._send_msg(('log', record.levelno, record.getMessage()))
        except Exception:
            pass


def _apply_settings(settings: dict) -> None:
    import media_metadata_scan
    import process_stages
    import zip_reader
    cpu, disk = settings.get('cpu'), settings.get('disk')
    if cpu:
        process_stages.CPU_PROCESSES = cpu
        media_metadata_scan.METADATA_PROCESSES = cpu
    if disk:
        process_stages.DISK_PROCESSES = disk
        zip_reader.THREAD_WORKERS = disk
    install_pool_budget(process_stages.CPU_PROCESSES, process_stages.DISK_PROCESSES,
                        bool(settings.get('share_pool')))


def _child_main(conn, settings: dict) -> None:
    """The child: runs each 'run' on a thread of its own until 'quit' or
    the window's end of the pipe closes."""
    import child_priority
    child_priority.lower_this_process()
    send_lock = threading.Lock()

    def send(msg):
        with send_lock:
            conn.send(msg)

    try:
        import startup_log
        startup_log._logger.handlers[:] = [_PipeLog(send)]
        startup_log._logger.setLevel(logging.INFO)
        startup_log._logger.propagate = False
    except Exception:
        pass
    import process_stages
    from db_utils import ResultsNotSaved
    _apply_settings(settings)
    send(('ready',))

    flags: dict[int, threading.Event] = {}
    maps: dict[int, dict] = {}
    threads: list[threading.Thread] = []

    def run(cid, fn, kwargs, event_names, flag):
        try:
            for name in event_names:
                kwargs[name] = (lambda n: lambda *a: send(('event', cid, n, a)))(name)
            if fn not in _NO_CANCEL:
                kwargs['cancel_check'] = flag.is_set
            result = getattr(process_stages, fn)(**kwargs)
            send(('done', cid, _split_result(result,
                                             lambda key, items: send(('part', cid, key, items)))))
        except process_stages.StageSkipped as exc:
            send(('skipped', cid, str(exc)))
        except ResultsNotSaved as exc:
            send(('error', cid, str(exc)))
        except BaseException as exc:
            where = traceback.extract_tb(exc.__traceback__)
            at = ' <- '.join(f'{os.path.basename(f.filename)}:{f.lineno} {f.name}'
                             for f in reversed(where[-4:]))
            try:
                send(('error', cid, f'{type(exc).__name__} at {at}'))
            except Exception:
                pass
        finally:
            if fn == 'duplicates':
                # The pool is already shut down; a CPU stage still to come
                # (media metadata after a short duplicate run) may use its
                # full count.
                note_disk_pool(False)
            flags.pop(cid, None)

    try:
        while True:
            msg = conn.recv()
            kind = msg[0]
            if kind == 'quit':
                break
            if kind == 'cancel':
                flag = flags.get(msg[1])
                if flag is not None:
                    flag.set()
            elif kind == 'map':
                _k, cid, key, head = msg
                maps.setdefault(cid, {})[key] = (head, [])
            elif kind == 'map_part':
                _k, cid, key, items = msg
                maps[cid][key][1].extend(items)
            elif kind == 'run':
                _k, cid, fn, kwargs, event_names = msg
                for key, (head, items) in maps.pop(cid, {}).items():
                    kwargs[key] = _join_mapping(head, items)
                if fn not in STAGES:
                    send(('error', cid, f'unknown stage {fn}'))
                    continue
                flag = flags[cid] = threading.Event()
                t = threading.Thread(target=run, args=(cid, fn, kwargs, event_names, flag),
                                     name=f'ffs-stage-{fn}', daemon=True)
                t.start()
                threads.append(t)
    except (EOFError, OSError):
        pass
    for flag in list(flags.values()):
        flag.set()
    end = time.monotonic() + 3.0
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    import child_priority
    child_priority.end_now(0)
