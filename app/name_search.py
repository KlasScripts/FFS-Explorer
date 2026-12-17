"""Keyword Search over file and folder names: the matching, Qt-free, run in a
process of its own for a big case (phase 3 of the Process Case plan).

Why a process: matching every name (about 1M on IOS17, files and folders)
is Python work, and on a thread in the window's process it shared the
interpreter lock with the window: a 2.3 s freeze while a search started on
the v0.50.135 exe, 5.5 s on v0.50.134 from source (IOS17, 2026-12-08).

The process reads the names itself: the file list and folder map by their
mapped file (`file_table`, with the names added since the case opened and
the ones removed), or a list sent in pieces (a "Selected Only" scope). It
sends back only the candidates (label, path, matched spelling, span); the
checks that need the window (scope, folder check, archive name, skip list)
run on the few candidates in the caller's thread
(`keyword_search.NameSearchWorker`).

`find_in_process` raises `Unavailable` when no process could start; the
caller then matches on its own thread, as before.

Tests: tests/test_name_search.py.
"""
from __future__ import annotations

import parent_watch
from functools import lru_cache

PROCESS_MIN_NAMES = 50_000   # fewer: a thread is quicker than starting a process
PIECE = 50_000               # names or candidates per message


class Unavailable(Exception):
    """No process: match on the caller's thread."""


@lru_cache(maxsize=32)
def name_matches(keyword: str):
    """callable(name) -> the matched span (start, end) in *name*, or None:
    the keyword in any of its spellings (keyword_scan.keyword_forms: case,
    composed / decomposed accents), case-insensitive."""
    import unicodedata
    import keyword_scan
    forms = []
    for f in keyword_scan.keyword_forms(keyword):
        for g in (f, unicodedata.normalize('NFC', f), unicodedata.normalize('NFD', f)):
            g = g.lower()
            if g and g not in forms:
                forms.append(g)

    def match(name: str):
        low = name.lower()
        for g in forms:
            i = low.find(g)
            if i >= 0:
                return i, i + len(g)
        return None
    return match


def _match_name_or_path(path, match, full_path, display_path=None):
    """Return the matching path spelling and the highlight span within it."""
    start = 0 if full_path else path.rfind('/') + 1
    text = path[start:].replace('\\', '/') if full_path else path[start:]
    span = match(text) if text else None
    if span is not None:
        return path, (start + span[0], start + span[1])
    if display_path is not None:
        alias = display_path(path)
        if alias != path:
            return _match_name_or_path(alias, match, full_path)
    return path, None


def display_path_for(guid_to_bundle: dict | None):
    """The window's display spelling (FastZipBrowser._display_path): each
    container GUID segment as its bundle id. None without a map."""
    if not guid_to_bundle:
        return None
    get = guid_to_bundle.get

    def display(path: str) -> str:
        if '-' not in path:           # GUID segments always contain '-'
            return path
        return '/'.join(get(seg, seg) for seg in path.split('/'))
    return display


def is_layered(value) -> bool:
    try:
        import file_table
        return isinstance(value, file_table._Layered)
    except Exception:
        return False


def candidates(keyword: str, full_path: bool, sources, display=None, stop=None):
    """Yield (label, ui_path, matched_path, span) for every name in
    *sources* [(label, iterable of ui_paths)] that matches; *stop()* is
    looked at every 16k names. *full_path*: match the whole path (Names &
    Paths with a slash in the keyword), else the last part."""
    match = name_matches(keyword)
    for label, paths in sources:
        for i, ui_path in enumerate(paths):
            if stop is not None and not (i & 0x3FFF) and stop():
                return
            matched_path, span = _match_name_or_path(ui_path, match, full_path, display)
            if span is not None:
                yield label, ui_path, matched_path, span


# ── The process ─────────────────────────────────────────────────────────────

def _job(conn) -> None:
    """The child: ('start', keyword, full_path, guid_to_bundle), then each
    source as ('layered', label, kind, path, added, gone) or ('list', label)
    + ('names', piece)*, then ('go',). Sends ('found', piece)* and
    ('end', names looked at)."""
    try:
        import child_priority
        child_priority.lower_this_process()
    except Exception:
        pass
    _k, keyword, full_path, guid_to_bundle = conn.recv()
    sources = []
    while True:
        msg = conn.recv()
        if msg[0] == 'go':
            break
        if msg[0] == 'layered':
            _k, label, kind, path, added, gone = msg
            import file_table
            sources.append((label, file_table._reopen(kind, path, dict.fromkeys(added), set(gone))))
        elif msg[0] == 'list':
            sources.append((msg[1], []))
        elif msg[0] == 'names':
            sources[-1][1].extend(msg[1])
    looked = [0]

    def counted(paths):
        for p in paths:
            looked[0] += 1
            yield p
    piece = []
    for c in candidates(keyword, full_path, [(lb, counted(ps)) for lb, ps in sources],
                        display_path_for(guid_to_bundle)):
        piece.append(c)
        if len(piece) >= PIECE:
            conn.send(('found', piece))
            piece = []
    if piece:
        conn.send(('found', piece))
    conn.send(('end', looked[0]))
    conn.close()


def find_in_process(keyword: str, full_path: bool, sources, guid_to_bundle=None,
                    stop=None, on_found=None) -> int | None:
    """Match in a process of its own; *on_found(candidates)* for each piece
    as it comes. *sources*: [(label, file_table mapping or list of paths)].
    Returns how many names were looked at, None if *stop()* ended it (the
    process is then ended at once). Raises Unavailable if it cannot start;
    any other failure after it started is raised as it is."""
    try:
        import multiprocessing as mp
        ctx = mp.get_context('spawn')
        here, there = ctx.Pipe(duplex=True)
        proc = parent_watch.spawn_process(_job, args=(there,), name='ffs-name-search', daemon=True)
        proc.start()
        there.close()
    except Exception as exc:
        raise Unavailable(f'{type(exc).__name__}: {exc}') from exc
    try:
        import stage_host
        stage_host.kill_with_this_process(proc.pid)
    except Exception:
        pass
    try:
        here.send(('start', keyword, full_path, dict(guid_to_bundle or {}) or None))
        for label, paths in sources:
            if is_layered(paths):
                copy = paths.copy()           # retries if another thread changes it
                here.send(('layered', label, type(paths).__name__, copy.table.path,
                           list(copy.top), list(copy.gone)))
            else:
                here.send(('list', label))
                paths = list(paths)
                for i in range(0, len(paths), PIECE):
                    here.send(('names', paths[i:i + PIECE]))
        here.send(('go',))
        while True:
            if stop is not None and stop():
                return None
            while not here.poll(0.1):
                if stop is not None and stop():
                    return None
                if not proc.is_alive() and not here.poll(0):
                    raise EOFError(f'name search process ended (exit code {proc.exitcode})')
            msg = here.recv()
            if msg[0] == 'found':
                if on_found is not None:
                    on_found(msg[1])
            elif msg[0] == 'end':
                return msg[1]
    finally:
        try:
            here.close()
        except Exception:
            pass
        try:
            if proc.is_alive():
                proc.kill()
            proc.join(2.0)
        except Exception:
            pass
