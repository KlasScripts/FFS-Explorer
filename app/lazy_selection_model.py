"""The table model for Show Only Selected (LazySelectionModel): rows built when first shown, and the sliced sorting that keeps the window responsive (FRAME_BUDGET_SECS, _run_in_slices). Moved from ffs-explorer.py."""
import gc
import heapq
import time
from file_table_model import FileTableModel, _EXIF_HEADERS
from itertools import compress, islice
from PySide6.QtCore import QTimer, Signal


FRAME_BUDGET_SECS = 0.016   # max seconds per UI batch — keeps the interface responsive at 60 fps while the tree builds


class _LazyRows:
    """Rows for a list of row numbers, each built when read
    (LazySelectionModel): len() and the order are the numbers', so a count
    or a loop over every row still covers the whole selection."""
    __slots__ = ('ids', 'row')

    def __init__(self, ids, row):
        self.ids, self.row = ids, row

    def __len__(self):
        return len(self.ids)

    def __bool__(self):
        return bool(self.ids)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self.row(j) for j in self.ids[i]]
        return self.row(self.ids[i])

    def __iter__(self):
        return map(self.row, self.ids)


class _PathCells:
    """A row's cells as LazySelectionModel._cheap_row gives them: a column
    with a path function (_path_cols) is worked out from the path, any
    other one from the built row (built then, and kept). Read by
    _filter_predicate and the sort keys like a list of cells."""
    __slots__ = ('model', 'i', 'path')

    def __init__(self, model, i, path):
        self.model, self.i, self.path = model, i, path

    def __len__(self):
        return len(self.model._headers)

    def __getitem__(self, c):
        fn = self.model._path_cols.get(c)
        if fn is not None:
            return fn(self.path)
        return self.model._row(self.i)[0][c]


class _PathsOf:
    """The paths of a list of row numbers, in order (FileTableModel's
    _path_list, for row_of_path), without a second list of strings."""
    __slots__ = ('ids', 'paths')

    def __init__(self, ids, paths):
        self.ids, self.paths = ids, paths

    def __len__(self):
        return len(self.ids)

    def __iter__(self):
        return map(self.paths.__getitem__, self.ids)

    def __getitem__(self, i):
        return self.paths[self.ids[i]]

    def index(self, path):
        # paths are unique: its number, then where that number is shown
        return self.ids.index(self.paths.index(path))


def _run_in_slices(steps, alive, done) -> None:
    """Run the generator *steps* on the window thread, about one frame
    (FRAME_BUDGET_SECS) per event-loop turn, then done(its return value).
    Stops silently once alive() is False. On the window thread, not a
    worker thread: a Python thread doing row work made each of the
    window's many re-entries into Python (every cell drawn, every timer)
    wait up to 5 ms for Python's lock, 2.5 s pauses on 1.25 million rows
    (prototype, 2026-11-28)."""
    def turn():
        if not alive():
            return
        deadline = time.monotonic() + FRAME_BUDGET_SECS
        try:
            while time.monotonic() < deadline:
                next(steps)
        except StopIteration as stop:
            # in a turn of its own: not on top of this turn's frame of work
            value = stop.value
            QTimer.singleShot(0, lambda: done(value) if alive() else None)
            return
        QTimer.singleShot(0, turn)
    QTimer.singleShot(0, turn)


_SLICE = 2048         # items between yields of a sliced job


def _sorted_in_slices(items, chunk: int = 20000, piece: int = 8192):
    """Generator returning sorted(items) (the same order as list.sort), a
    slice at a time for _run_in_slices: chunks sorted, then merged a piece
    at a time, with a yield after each, so no one call sorts the whole
    list on the window thread."""
    items = items if isinstance(items, list) else list(items)
    chunks = []
    for lo in range(0, len(items), chunk):
        chunks.append(sorted(items[lo:lo + chunk]))
        yield
    if len(chunks) <= 1:
        return chunks[0] if chunks else []
    out, it = [], heapq.merge(*chunks)
    while True:
        part = list(islice(it, piece))
        if not part:
            return out
        out.extend(part)
        yield


def _sorted_order_in_slices(rows, steps, progress=None):
    """Generator returning the positions of *rows* in the order
    _sorted_rows(rows, rows, steps) gives (stable; keys made in Python,
    chunks sorted, merged by heapq.merge), yielding between small pieces.
    progress(done, total), if given, is called now and then while the
    keys are made, the slow part (B-80: a sort of 1.56 million rows ran
    15 s or more with nothing on screen saying so)."""
    n = len(rows)
    order = range(n)
    builds_rows = isinstance(rows, _LazyRows)
    total = n * len(steps)
    for step_no, (key, rev) in enumerate(steps):
        keys = []
        for lo in range(0, n, _SLICE // 4):
            keys.extend(key(rows[i]) for i in order[lo:lo + _SLICE // 4])
            if (lo // (_SLICE // 4)) % 16 == 15:
                if builds_rows:
                    gc.freeze()
                if progress is not None:
                    progress(step_no * n + lo, total)
            yield
        chunks = []
        for lo in range(0, n, 20000):
            chunks.append(sorted(range(lo, min(lo + 20000, n)), key=keys.__getitem__, reverse=rev))
            yield
        if len(chunks) > 1:
            merged = []
            it = heapq.merge(*chunks, key=keys.__getitem__, reverse=rev)
            while True:
                piece = list(islice(it, 4096))
                if not piece:
                    break
                merged.extend(piece)
                yield
        else:
            merged = chunks[0] if chunks else []
        new = []
        for lo in range(0, n, 8 * _SLICE):
            new.extend(map(order.__getitem__, merged[lo:lo + 8 * _SLICE]))
            yield
        order = new
    return order


class LazySelectionModel(FileTableModel):
    """The File Browser's recursive selection view (2026-11-28; the only
    one since 2026-11-29): holds the selected paths and a list
    of row numbers, not the rows. A row is built
    (FastZipBrowser._build_entry_row, the same as FileTableModel's) when
    it is drawn or read, and kept. Sorting and filtering run in slices
    (_run_in_slices) over every selected path, and only the newest
    request's result is shown; the filtered rows are the ones
    FileTableModel.set_filter keeps (_filter_predicate). The paths are set
    whole (set_paths), after a first page that is their start
    (complete=False)."""

    # a sort or filter is under way: (what, done, total), and its end
    # (B-80: the window shows it, so a long one never looks like an empty
    # result)
    work_progress = Signal(str, int, int)
    work_finished = Signal()
    flags_done = Signal()       # the media flags are in (_start_flags)

    def __init__(self, headers, build_row, is_folder, parent=None, *,
                 path_type=None, path_size=None, path_text=None,
                 path_cols=None, path_count=None):
        super().__init__(headers, parent)
        self._path_text = path_text or {}    # heading -> its cell from the path alone
        # column index -> its cell from the path alone, and the row's file
        # count (-1 for a file): filter, sort and the date range read
        # these (_cheap_row) and build a row only for any other column
        self._path_cols = path_cols or {}
        self._path_count = path_count
        self.working = False
        self._build_row = build_row
        self._is_folder = is_folder
        self._path_type = path_type
        self._path_size = path_size
        self._paths: list = []           # in listing order; a row number indexes it
        self._built: list = []           # row number -> its row, or None
        self._ids: list = []             # every row number, in the current order
        self._vis: list = []             # the shown ones, in the same order
        self._all_rows = _LazyRows(self._ids, self._row)
        self._rows = _LazyRows(self._vis, self._row)
        self._path_list = _PathsOf(self._vis, self._paths)
        self.complete = False
        self._job_gen = 0
        self._sel_gen = 0
        self._sort_steps = None          # the newest sort (least significant first)
        self._sorted_by = None           # the sort _ids is already in
        self._filter_args = None         # the newest filter's set_filter arguments
        self._no_data_cols = set()       # _hide_media_cols
        self._flags = self._dirs = None  # row number -> media flag / is a folder
        self._path_flag = None
        self._flag_gen = 0

    def _row_path(self, row: int):
        return self._paths[self._vis[row]]

    def _row(self, i):
        r = self._built[i]
        if r is None:
            r = self._built[i] = self._build_row(self._paths[i])
        return r

    def _cheap_row(self, i):
        """Row number *i* as a filter or sort key reads it: the built row if
        there is one, else (cells, path, file count) whose cells come from
        the path (_PathCells), building the row only if a column with no
        path function is read. Same values as the built row (F-177)."""
        r = self._built[i]
        if r is not None or not self._path_cols or self._path_count is None:
            return r if r is not None else self._row(i)
        path = self._paths[i]
        return (_PathCells(self, i, path), path, self._path_count(path))

    def _cheap_rows_of(self, ids) -> list:
        if not self._path_cols or self._path_count is None:
            return self._rows_of(ids)
        return list(map(self._cheap_row, ids))

    def _rows_of(self, ids) -> list:
        """The rows of *ids*, in order: one C-level pass over the built
        rows, building only the missing ones."""
        rs = list(map(self._built.__getitem__, ids))
        if None in rs:
            row = self._row
            rs = [r if r is not None else row(i) for i, r in zip(ids, rs)]
        return rs

    # ── the selection ────────────────────────────────────────────────────
    def set_paths(self, paths: list, complete: bool, dirs=None, flags=None, flag_key=None) -> None:
        """*dirs*/*flags*: is-folder and the media flag per path, worked out
        while listing (FastZipBrowser._selection_paths); flags count only
        if made with the current path flagger (*flag_key*)."""
        n_old = len(self._paths)
        if paths[:n_old] != self._paths:          # not a longer list of the same start
            n_old = 0
            self._built = []
        self._built.extend([None] * (len(paths) - n_old))
        self._paths = paths
        self._sel_gen += 1
        self.complete = complete
        ids = range(len(paths))
        self._sorted_by = None
        self._flag_gen = getattr(self, '_flag_gen', 0) + 1
        if flags is not None and dirs is not None and flag_key == getattr(self, '_path_flag_key', None):
            self._flags, self._dirs = flags, dirs
            self._hide_media_cols()
        else:
            self._flags = self._dirs = None
            if complete:
                self._start_flags()
        if (self._sort_steps is None and self._filter_args is None
                and ((self._show_files and self._show_folders) or len(ids) <= _SLICE)):
            self._show(ids, self._type_visible(ids))
            return
        self._ids = ids
        self._schedule()

    def _type_visible(self, ids):
        if self._show_files and self._show_folders:
            return ids          # the lists are never changed in place, only replaced
        isf, sf, sd, paths = self._is_folder, self._show_files, self._show_folders, self._paths
        return [i for i in ids if (sd if isf(paths[i]) else sf)]

    def _install(self, ids, vis) -> None:
        self._ids, self._vis = ids, vis
        self._all_rows = _LazyRows(ids, self._row)
        self._rows = _LazyRows(vis, self._row)
        self._path_list = _PathsOf(vis, self._paths)

    def _show(self, ids, vis) -> None:
        self.beginResetModel()
        self._install(ids, vis)
        self._rows_version += 1
        self._flag_state = None
        self.endResetModel()

    def append_rows_batch(self, rows):
        raise RuntimeError('LazySelectionModel: rows come from set_paths')

    # ── filter and sort: one sliced job, the newest wins ─────────────────
    def set_filter(self, text, col=-1, text_cols=None, date_col=-1, date_from='', date_to='',
                   type_col=-1, types=None, extra_date_filters=None, extra_text_filters=None):
        self._filter_gen += 1
        self._filter_args = (text, col, text_cols, date_col, date_from, date_to, type_col,
                             types, extra_date_filters, extra_text_filters)
        # cleared at once, as FileTableModel.set_filter does: never the old
        # rows under the new filter
        self._show(self._ids, [])
        self._schedule()

    def _start_sort(self, steps) -> None:
        self._sort_gen += 1
        self._sort_steps = steps
        self._schedule()

    def cancel_pending_work(self) -> None:
        self._job_gen += 1
        self._sel_gen += 1
        self._flag_gen += 1
        if self.working:
            self.working = False
            self.work_finished.emit()

    def _schedule(self) -> None:
        self._job_gen += 1
        gen = self._job_gen
        ids = self._ids
        steps = self._sort_steps if self._sort_steps is not self._sorted_by else None
        if self._filter_args is not None:
            row_ok, trivial = self._filter_predicate(*self._filter_args)
        else:
            row_ok, trivial = None, True
        isf, sf, sd, paths = self._is_folder, self._show_files, self._show_folders, self._paths
        rows_of = self._cheap_rows_of
        # a sort key from the path alone, where there is one: no row built
        path_key = None
        if steps and self._sort_col > 0:
            text = self._path_text.get(self._headers[self._sort_col - 1])
            if self._sort_col - 1 == self._size_col:
                path_key = self._path_size
            elif text is not None:
                def path_key(p):
                    return text(p).lower()
        filter_types = None
        if self._path_type is not None and self._filter_args is not None:
            text, _, _, date_col, _, _, type_col, types, extra_dates, extra_text = self._filter_args
            if (not text and date_col < 0 and not extra_dates and not extra_text
                    and types is not None and 0 <= type_col < len(self._headers)
                    and self._headers[type_col] == 'Type'):
                filter_types = types
        if steps:
            self.sort_busy.emit(True)
        self.working = True
        n_ids = len(ids)
        self.work_progress.emit('Sorting' if steps else 'Filtering', 0, n_ids)

        def sort_progress(done, total):
            self.work_progress.emit('Sorting', done, total)

        def job():
            out = ids
            if steps:
                if path_key is not None:
                    order = yield from _sorted_order_in_slices(
                        ids, [(lambda i: path_key(paths[i]), steps[0][1])], sort_progress)
                else:
                    order = yield from _sorted_order_in_slices(
                        _LazyRows(ids, self._cheap_row), steps, sort_progress)
                if row_ok is not None or not (sf and sd):
                    self.work_progress.emit('Filtering', 0, n_ids)
                out = []
                for lo in range(0, len(order), 8 * _SLICE):
                    out.extend(map(ids.__getitem__, order[lo:lo + 8 * _SLICE]))
                    yield
            if trivial:
                if sf and sd:
                    vis = out   # never changed in place, only replaced
                else:
                    vis = []
                    for lo in range(0, len(out), _SLICE):
                        vis.extend(i for i in out[lo:lo + _SLICE] if (sd if isf(paths[i]) else sf))
                        yield
            elif filter_types is not None:
                vis = []
                for lo in range(0, len(out), _SLICE):
                    for i in out[lo:lo + _SLICE]:
                        path = paths[i]
                        folder = isf(path)
                        if (sd if folder else sf) and self._path_type(path, folder) in filter_types:
                            vis.append(i)
                    yield
            else:
                vis = []
                for lo in range(0, len(out), _SLICE):
                    piece = out[lo:lo + _SLICE]
                    vis.extend(compress(piece, map(row_ok, rows_of(piece))))
                    if (lo // _SLICE) % 16 == 15:
                        gc.freeze()     # rows built here: out of later collections
                        self.filter_progress.emit(len(vis), len(out))
                        self.work_progress.emit('Filtering', lo, len(out))
                    yield
            return out, vis

        def done(res):
            out, vis = res
            self.working = False
            if steps:
                self._begin_reorder()
                self._install(out, vis)
                self._sorted_by = steps
                self._sorted_applied(_PathsOf(vis, self._paths))
                self.sort_busy.emit(False)
            else:
                self._show(out, vis)
            # only for the whole selection: a filter over the first page
            # said "0 of 2,000 items (filtered)" as if it were the answer
            # (B-80); set_paths(complete=True) runs it again over every path
            if self._filter_args is not None and self.complete:
                self.filter_done.emit(len(vis), len(out))
            self.work_finished.emit()

        _run_in_slices(job(), lambda: gen == self._job_gen, done)

    # ── columns hidden as empty ──────────────────────────────────────────
    def _hide_media_cols(self) -> None:
        """Hide the media-only columns when the list holds no media. Finding
        every empty column built every row after each load: 12.7 s of
        window-thread work and 1.2 GB for 1.56 million files, to hide one
        column (owner, 2026-12-03: check for the file types instead)."""
        self._no_data_cols = (set() if self._flags is None or any(self._flags) else
                              {i for i, h in enumerate(self._headers) if h in _EXIF_HEADERS})

    def set_row_flagger(self, flag, key) -> None:
        # the media flag comes from set_path_flagger (no row built)
        self._row_flagger, self._row_flags_key = flag, key
        self._flag_state = None

    def set_path_flagger(self, flag, key) -> None:
        """flag(path, is_folder) -> the same bool as the row flagger's
        (MediaViewerMixin._install_media_flagger), worked out for every
        path in slices once they are all in (_start_flags)."""
        same = key == getattr(self, '_path_flag_key', None) and self._path_flag is not None
        self._path_flag, self._path_flag_key = flag, key
        if same:
            return      # called before every media read: only a new key works them out again
        self._flags = self._dirs = None
        self._flag_gen = getattr(self, '_flag_gen', 0) + 1
        self._rows_version += 1          # what flagged_rows kept is out of date
        if self.complete:
            self._start_flags()

    def _flags_for(self, lo, hi):
        isf, pf, paths = self._is_folder, self._path_flag, self._paths
        dirs = [isf(p) for p in paths[lo:hi]]
        return list(map(pf, paths[lo:hi], dirs)), dirs

    def _start_flags(self) -> None:
        if getattr(self, '_path_flag', None) is None:
            return
        gen, sel, n = self._flag_gen, self._sel_gen, len(self._paths)

        def job():
            flags, dirs = [], []
            for lo in range(0, n, _SLICE):
                f, d = self._flags_for(lo, min(lo + _SLICE, n))
                flags.extend(f)
                dirs.extend(d)
                yield
            return flags, dirs

        def done(res):
            self._flags, self._dirs = res
            self._hide_media_cols()
            self.flags_done.emit()
        _run_in_slices(job(), lambda: gen == self._flag_gen and sel == self._sel_gen, done)

    def flags_pending(self) -> bool:
        """The media flags of a big list are still being worked out in
        slices: reading flagged_rows() now would do them all at once."""
        return (self._path_flag is not None and self._flags is None
                and len(self._paths) > 10 * _SLICE)

    def flagged_rows(self) -> tuple[tuple, int]:
        """As FileTableModel's: (paths of the shown media files in order,
        number of shown files), kept until the shown rows change."""
        def compute():
            flags, dirs = self._flags, self._dirs
            if flags is None or len(flags) != len(self._paths):
                # asked before the sliced pass is done: the rest now
                # (path checks only, no rows built)
                flags, dirs = self._flags_for(0, len(self._paths)) \
                    if getattr(self, '_path_flag', None) is not None \
                    else ([False] * len(self._paths), [False] * len(self._paths))
                self._flags, self._dirs = flags, dirs
            paths, vis = self._paths, self._vis
            return (tuple(paths[i] for i in vis if flags[i]),
                    len(vis) - sum(map(dirs.__getitem__, vis)))
        return self.cached('flagged', getattr(self, '_path_flag_key', None), compute)

    def distinct_values(self, header: str) -> list[str]:
        try:
            col = self._headers.index(header)
        except ValueError:
            return []
        return sorted({c for r in _LazyRows(self._ids, self._cheap_row)
                       if col < len(r[0]) and (c := r[0][col])})

    def date_range_steps(self, col: int):
        """Generator for _run_in_slices: the (oldest, newest) 'YYYY-MM-DD'
        of column *col* over the shown rows (all rows if none are shown),
        or None; cells from the path where it can (_cheap_row), so a big
        selection builds no rows (B-98: the date filter's autofill built
        every row on the window thread, 15 s)."""
        ids = self._vis or self._ids
        lo = hi = None
        for a in range(0, len(ids), _SLICE):
            for r in map(self._cheap_row, ids[a:a + _SLICE]):
                cells = r[0]
                if col < len(cells):
                    v = cells[col]
                    if v and v[:1].isdigit():
                        d = v[:10]
                        if lo is None or d < lo:
                            lo = d
                        if hi is None or d > hi:
                            hi = d
            yield
        return (lo, hi) if lo is not None else None
