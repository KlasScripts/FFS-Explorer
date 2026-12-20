"""artifact_table_model.py — the Artifact Viewer's report table: ArtifactTableModel (rows read from caseresults.db, sorted off the window by _ReportSortWorker, row tints and the virtual Bookmarks column: bookmarks_text, BOOKMARKS_HEADER, _ROW_TINT_ALPHA) and ArtifactFilterWorker (the report filter, off the window). Moved verbatim from artifact_viewer.py (split step 3a); imported back there under the same names."""
from PySide6.QtCore import QAbstractTableModel
from PySide6.QtCore import QModelIndex
from PySide6.QtCore import QThread
from PySide6.QtCore import Qt
from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from highlight_delegate import BOOKMARK_COLORS_ROLE
from highlight_delegate import LANDED_ROLE
from highlight_delegate import MEDIA_PATH_ROLE
import sqlite3


class _ReportSortWorker(QThread):
    """One ORDER BY for ArtifactTableModel.sort(), on its own read-only
    connection: the rowids in the new order."""
    done = Signal(int, object, bool)   # (sort number, rowids, ok); object: no list copy

    def __init__(self, db_path: str, sql: str, args: list, gen: int):
        super().__init__()
        self._db_path, self._sql, self._args, self._gen = db_path, sql, args, gen

    def run(self) -> None:
        try:
            conn = sqlite3.connect(f'file:{self._db_path}?mode=ro', uri=True, timeout=5)
            try:
                ids = [r[0] for r in conn.execute(self._sql, self._args)]
            finally:
                conn.close()
        except Exception:
            self.done.emit(self._gen, [], False)
            return
        self.done.emit(self._gen, ids, True)


# Bookmarks in a report (owner request 2026-12-16): a row bookmarked itself,
# or whose attachment is, is tinted with its group's colour and named in a
# "Bookmarks" column (not stored in the report). LANDED_ROLE: the row a jump
# landed on, outlined until another report or chat is opened or another jump
# is made (never saved).
BOOKMARKS_HEADER = "Bookmarks"


_ROW_TINT_ALPHA = 70          # of 255: the row's tint; the Bookmarks cell is full colour


def bookmarks_text(entries) -> str:
    """'Evidence (row), Interesting (attachment)'; a group with both kinds once."""
    kinds: dict = {}
    for _gid, name, _color, kind in entries:
        kinds.setdefault(name, []).append(kind)
    return ", ".join(f"{name} ({' + '.join(k)})" for name, k in kinds.items())


class ArtifactTableModel(QAbstractTableModel):
    """Virtual model backed by SQLite — only visible rows are fetched.

    Supports two modes:
      DB mode   — opened via load_from_db(); holds an open sqlite3.Connection.
                  Rows are fetched on demand using a page cache keyed by rowid.
                  Memory use is bounded to _MAX_PAGES × _PAGE_SIZE rows at once.
      List mode — opened via load_rows(); stores a plain list for small tables
                  (e.g. the Exported Files view) where a DB connection is not needed.

    The model owns its connection and closes it on clear() / load_from_db().
    """

    sort_busy = Signal(bool)   # a background sort started (True) / ended or dropped (False)

    _PAGE_SIZE = 300   # rows fetched per cache page
    _MAX_PAGES = 12    # evict LRU page above this limit

    def __init__(self, parent=None):
        super().__init__(parent)
        self._conn:    sqlite3.Connection | None = None
        self._table:   str  = ''
        self._columns: list = []
        self._rowids:  list = []   # current view order (all or filtered/sorted)
        self._all_ids: list = []   # unfiltered rowids (used by clear_filter)
        self._rows:    list = []   # list mode only
        self._cache:   dict = {}   # page_num -> [tuple, …]
        self._lru:     list = []   # LRU eviction order
        # Retained filter clause so sort() can re-apply it
        self._where: str  = ''
        self._wargs: list = []
        # Timestamp display: {column_name: unit_code} from the parser
        # module's own timestamp_fields declaration, plus a formatter
        # callback — see set_timestamp_formatting(). Empty/None means no
        # timestamp columns in this report, or nothing to reformat (the
        # ordinary case for most tables).
        self._ts_units:     dict = {}
        self._ts_formatter        = None
        # Header text that replaces a column name, by real column name.
        # Only the Database tab sets it, to say a column was converted.
        self._header_labels: dict = {}
        # Column names (by real column name, same space as _ts_units —
        # NOT visible-index space) whose raw value is a byte count (int)
        # to be MB-formatted at display time — see set_byte_columns().
        # Same raw-value/format-at-display split as timestamps above, and
        # for the identical reason: a value baked into a display string
        # before storage (e.g. '51.80 MB') can't be sorted as a number —
        # sort() would compare it lexicographically ('10.00 MB' sorting
        # before '9.00 MB'). Added 2026-08-25 for the Apps table's Total
        # Size column, after fixing list-mode sort() the same day made
        # this exact failure mode reachable/visible for the first time.
        self._byte_cols:    set  = set()
        # Column indices holding an archive ui_path to an attachment/media
        # file — from the parser module's own media_fields declaration
        # (names), resolved to indices here. See set_media_columns().
        self._media_cols:   set  = set()
        # Real (self._columns-space) indices of columns actually shown in
        # the Report table — everything by default. A parser's own
        # hidden_fields declaration (see set_hidden_columns()) narrows
        # this, e.g. a joined table's raw rowid kept only for the Hex
        # panel's Record mode to look up, never meant for display. Every
        # QAbstractTableModel method below works in VISIBLE-index space
        # (what the QTableView actually sees); row_dict() is the one
        # exception, deliberately returning ALL columns since callers like
        # ArtifactViewerMixin._art_load_record_hex need the hidden fields.
        self._visible_idx:  list = []
        # Background sorts (sort()): the newest one's number, and the ones
        # still running, kept alive until they end.
        self._sort_gen = 0
        self._sort_workers: set = set()
        self._bm: dict = {}          # rowid -> bookmark entries (load_report_bookmarks)
        self._bm_only = False        # "Bookmarked only": the shown rows are the bookmarked ones
        self._landed = None          # rowid a jump landed on (LANDED_ROLE)

    # ── Connection ────────────────────────────────────────────────────────

    def _close_conn(self):
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    # ── Loading ───────────────────────────────────────────────────────────

    def load_from_db(self, conn: sqlite3.Connection, table: str,
                     columns: list, rowids: list) -> None:
        """DB mode: rows fetched on demand; conn is owned by this model."""
        self._drop_pending_sort()
        self.beginResetModel()
        self._close_conn()
        self._conn    = conn
        self._table   = table
        self._columns = list(columns)
        self._rowids  = list(rowids)
        self._all_ids = list(rowids)
        self._rows    = []
        self._cache.clear()
        self._lru.clear()
        self._where = ''
        self._wargs = []
        self._ts_units, self._ts_formatter = {}, None
        self._header_labels = {}
        self._byte_cols = set()
        self._media_cols = set()
        self._visible_idx = list(range(len(self._columns)))
        self._bm, self._landed = {}, None
        self.endResetModel()

    def load_rows(self, columns: list, rows: list) -> None:
        """List mode: small in-memory dataset (e.g. exported-files view)."""
        self._drop_pending_sort()
        self.beginResetModel()
        self._close_conn()
        self._columns = list(columns)
        self._rows    = list(rows)
        self._rowids  = list(range(len(rows)))
        self._all_ids = list(self._rowids)
        self._table   = ''
        self._cache.clear()
        self._lru.clear()
        self._where = ''
        self._wargs = []
        self._ts_units, self._ts_formatter = {}, None
        self._header_labels = {}
        self._byte_cols = set()
        self._media_cols = set()
        self._visible_idx = list(range(len(self._columns)))
        self._bm, self._landed = {}, None
        self.endResetModel()

    def clear(self) -> None:
        self._drop_pending_sort()
        self.beginResetModel()
        self._close_conn()
        self._columns = []
        self._rowids  = []
        self._all_ids = []
        self._rows    = []
        self._table   = ''
        self._cache.clear()
        self._lru.clear()
        self._where = ''
        self._wargs = []
        self._ts_units, self._ts_formatter = {}, None
        self._header_labels = {}
        self._byte_cols = set()
        self._media_cols = set()
        self._visible_idx = []
        self._bm, self._landed = {}, None
        self.endResetModel()

    def set_header_labels(self, labels: dict) -> None:
        """labels: {column name: header text}. Resets on every load."""
        self._header_labels = dict(labels) if labels else {}
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, max(0, self.columnCount() - 1))

    def set_timestamp_formatting(self, units: dict, formatter) -> None:
        """units: {column_name: unit_code}, from the parser module's own
        timestamp_fields declaration. formatter(raw_value, unit_code) -> str,
        or None to disable (no timestamp columns in this report). The
        active mode itself is shown once, in the shared banner above every
        tab (see FastZipBrowser._refresh_timestamp_mode_indicator) — not
        repeated per column header here. Call once, right after
        load_from_db()/load_rows() — resets on every fresh load, so a
        report with no declaration never inherits a previous report's
        formatting."""
        self._ts_units     = dict(units) if units else {}
        self._ts_formatter = formatter if units else None
        # layoutChanged rather than hand-built dataChanged/headerDataChanged
        # ranges — simpler, and safe on an empty table (no row/column-bound
        # index construction to get right).
        self.layoutChanged.emit()

    def set_byte_columns(self, col_names) -> None:
        """col_names: iterable of column-name strings whose raw stored
        value is a byte count (int) — displayed as fixed-unit MB
        ('51.80 MB') rather than baked into the stored value, so the
        underlying int stays numerically sortable (see sort()'s list-mode
        branch). Call once, right after load_from_db()/load_rows() — same
        reset-on-every-load reasoning as set_timestamp_formatting above."""
        self._byte_cols = set(col_names) if col_names else set()
        self.layoutChanged.emit()

    def set_media_columns(self, col_names) -> None:
        """col_names: iterable of column-name strings from the parser
        module's own media_fields declaration — cells there hold an archive
        ui_path to an attachment/media file, and are painted as thumbnails
        by MediaThumbnailDelegate (see ArtifactViewerMixin._art_show_report)
        rather than as plain path text. Indices are in VISIBLE-column space
        (what setItemDelegateForColumn etc. actually address) — call after
        set_hidden_columns() so self._visible_idx already reflects any
        hidden fields. Call once, right after load_from_db()/load_rows() —
        resets on every fresh load, same reasoning as
        set_timestamp_formatting() above."""
        names = set(col_names) if col_names else set()
        self._media_cols = {vis_i for vis_i, real_i in enumerate(self._visible_idx)
                            if self._columns[real_i] in names}
        self._media_resolvers = {}
        self.layoutChanged.emit()

    def set_media_id_columns(self, col_names, resolve) -> None:
        """Columns holding an id whose file is found by *resolve(value) ->
        ui_path or ''* (a Photos ZUUID, photo_uuid_fields, B-102): painted
        as thumbnails like media columns, the value itself unchanged for
        sorting, filtering and export. Call after set_media_columns()."""
        names = set(col_names) if col_names else set()
        cols = {vis_i for vis_i, real_i in enumerate(self._visible_idx)
                if self._columns[real_i] in names}
        self._media_resolvers = dict.fromkeys(cols, resolve)
        self._media_cols |= cols
        self.layoutChanged.emit()

    def refresh_media_ids(self) -> None:
        """Repaint the id columns (their lookup has arrived)."""
        for col in getattr(self, '_media_resolvers', {}):
            if self.rowCount():
                self.dataChanged.emit(self.index(0, col), self.index(self.rowCount() - 1, col))

    def media_columns(self) -> set:
        return set(self._media_cols)

    def columns_with_values(self, where=None, args=()):
        """Column names that have at least one non-blank cell in the
        rows *where* selects, or None if that could not be checked.
        No *where* scans the whole table. See report_columns_store."""
        import report_columns_store
        if self._conn:
            return report_columns_store.nonempty_column_names(
                self._conn, self._table, self._columns, where, args)
        return report_columns_store.nonempty_from_rows(self._columns, self._rows)

    def set_hidden_columns(self, names) -> None:
        """names: iterable of column-name strings from the parser module's
        own hidden_fields declaration — internal plumbing (e.g. a joined
        table's raw rowid, kept only for the Hex panel's Record mode to
        look up — see record_source) that should never appear as a Report
        table column. Changes columnCount(), so it's a structural reset,
        not just layoutChanged. Call once, right after load_from_db()/
        load_rows(), and BEFORE set_media_columns() (which indexes in the
        resulting visible-column space this method establishes)."""
        self.beginResetModel()
        hidden = set(names) if names else set()
        self._visible_idx = [i for i, c in enumerate(self._columns) if c not in hidden]
        self.endResetModel()

    # ── Filter / sort ─────────────────────────────────────────────────────

    def apply_rowids(self, rowids: list, where: str = '', wargs: list = None) -> None:
        """Update the visible row set (result of filtering or sorting)."""
        self._drop_pending_sort()
        self.beginResetModel()
        self._rowids = self._bm_rows(rowids)
        self._where  = where
        self._wargs  = wargs or []
        self._cache.clear()
        self._lru.clear()
        self.endResetModel()

    def clear_filter(self) -> None:
        self.apply_rowids(self._all_ids)

    # ── Bookmarks and the landed row ──────────────────────────────────────

    def _bm_rows(self, rowids) -> list:
        return [r for r in rowids if r in self._bm] if self._bm_only else list(rowids)

    def _bm_column(self) -> int:
        """The Bookmarks column's index (the last), or -1 when no row of
        this report is bookmarked (no column then)."""
        return len(self._visible_idx) if self._bm else -1

    def set_bookmarks(self, bm: dict) -> None:
        """*bm* from load_report_bookmarks. The column comes or goes with
        whether any row is bookmarked; the rows shown stay."""
        had = bool(self._bm)
        if had != bool(bm):
            self.layoutAboutToBeChanged.emit()
            self._bm = dict(bm)
            self.layoutChanged.emit()
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, max(0, self.columnCount() - 1))
        else:
            self._bm = dict(bm)
            if self.rowCount() and self.columnCount():
                self.dataChanged.emit(self.index(0, 0),
                                      self.index(self.rowCount() - 1, self.columnCount() - 1))

    def set_bookmarked_only(self, on: bool) -> None:
        self._bm_only = bool(on)

    def set_landed(self, rowid) -> None:
        self._landed = rowid
        if self.rowCount() and self.columnCount():
            self.dataChanged.emit(self.index(0, 0),
                                  self.index(self.rowCount() - 1, self.columnCount() - 1),
                                  [LANDED_ROLE])

    def filter_rows_inmem(self, term: str, col_idx: int) -> int:
        """List-mode synchronous filter. Returns visible count."""
        t = term.casefold()
        if col_idx < 0:
            ids = [i for i, row in enumerate(self._rows)
                   if any(t in str(v).casefold() for v in row)]
        else:
            ids = [i for i, row in enumerate(self._rows)
                   if t in str(row[col_idx]).casefold()]
        self.apply_rowids(ids)
        return len(ids)

    # ── Page cache ────────────────────────────────────────────────────────

    def _fetch_page(self, page_num: int) -> list:
        start = page_num * self._PAGE_SIZE
        batch = self._rowids[start: start + self._PAGE_SIZE]
        if not batch:
            return []

        if self._conn is None:
            # List mode: batch contains plain list indices
            return [self._rows[i] for i in batch if i < len(self._rows)]

        # DB mode: fetch by rowid, preserving _rowids order
        ph = ','.join('?' * len(batch))
        try:
            by_id = {r[0]: r[1:] for r in self._conn.execute(
                f'SELECT rowid, * FROM "{self._table}" WHERE rowid IN ({ph})', batch)}
        except Exception:
            by_id = {}
        empty = (None,) * len(self._columns)
        return [by_id.get(rid, empty) for rid in batch]

    def _get_row(self, model_row: int):
        pg  = model_row // self._PAGE_SIZE
        off = model_row  % self._PAGE_SIZE
        if pg not in self._cache:
            if len(self._cache) >= self._MAX_PAGES:
                old = self._lru.pop(0)
                del self._cache[old]
            self._cache[pg] = self._fetch_page(pg)
            self._lru.append(pg)
        page = self._cache[pg]
        return page[off] if off < len(page) else None

    # ── Convenience properties ────────────────────────────────────────────

    @property
    def total_rows(self) -> int:
        return len(self._all_ids)

    @property
    def visible_rows(self) -> int:
        return len(self._rowids)

    # ── QAbstractTableModel interface ─────────────────────────────────────

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rowids)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._visible_idx) + (1 if self._bm else 0)

    def column_name(self, visible_col: int) -> str | None:
        """The raw column (field) name at *visible_col* — never the
        header text, which set_header_labels can change."""
        real_col = self._real_col(visible_col)
        return None if real_col is None else self._columns[real_col]

    def _real_col(self, visible_col: int) -> int | None:
        """Translate a QTableView column index (visible-space, the only
        space the view/header/sort ever deal in) to its real index into
        self._columns/a row tuple. None if out of range."""
        return (self._visible_idx[visible_col]
                if 0 <= visible_col < len(self._visible_idx) else None)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        if role != Qt.ItemDataRole.DisplayRole:
            return self._extra_data(index, role)
        if index.column() == self._bm_column():
            entries = self._bm.get(self._rowids[index.row()]) if index.row() < len(self._rowids) else None
            return bookmarks_text(entries) if entries else ''
        row = self._get_row(index.row())
        if row is None:
            return ''
        real_col = self._real_col(index.column())
        if real_col is None:
            return ''
        val = row[real_col] if real_col < len(row) else None
        if val is None or val == '':
            return ''
        col_name = self._columns[real_col]
        unit_code = self._ts_units.get(col_name)
        if unit_code and self._ts_formatter:
            return self._ts_formatter(val, unit_code)
        if col_name in self._byte_cols:
            try:
                return f"{float(val) / 1_048_576:,.2f} MB"
            except (TypeError, ValueError):
                return str(val)
        return str(val)

    def _extra_data(self, index, role):
        """Bookmark colours and the landed row, by rowid; an id column's file."""
        if index.row() >= len(self._rowids):
            return None
        resolve = getattr(self, '_media_resolvers', {}).get(index.column())
        if role == MEDIA_PATH_ROLE:
            return resolve(self.data(index)) if resolve else None
        if role == Qt.ItemDataRole.ToolTipRole and resolve:
            found = resolve(self.data(index))
            return (f"{self.data(index)}\nPhoto: {found} (by ZUUID, from Photos Metadata)" if found
                    else f"{self.data(index)}\nNo file for this asset (Photos Metadata not run, "
                         "or the file is not in this extraction)")
        rowid = self._rowids[index.row()]
        if role == LANDED_ROLE:
            return self._landed is not None and rowid == self._landed
        entries = self._bm.get(rowid)
        if not entries:
            return None
        if role == BOOKMARK_COLORS_ROLE and index.column() == self._bm_column():
            colors = []
            for e in entries:
                if e[2] not in colors:
                    colors.append(e[2])
            return colors
        if role == Qt.ItemDataRole.BackgroundRole:
            if index.column() == self._bm_column() and len({e[2] for e in entries}) > 1:
                return None             # painted as bands (highlight_delegate.paint_bookmark_bands)
            color = QColor(entries[0][2])
            if index.column() != self._bm_column():
                color.setAlpha(_ROW_TINT_ALPHA)
            return color
        if role == Qt.ItemDataRole.ToolTipRole and index.column() == self._bm_column():
            return bookmarks_text(entries)
        if role == Qt.ItemDataRole.ForegroundRole and index.column() == self._bm_column():
            # the names readable on a dark group colour or band
            dark = any(QColor(e[2]).lightnessF() < 0.45 for e in entries)
            return QColor("white") if dark else None
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal and section == self._bm_column():
            return BOOKMARKS_HEADER
        if orientation == Qt.Orientation.Horizontal:
            real_col = self._real_col(section)
            if real_col is None:
                return None
            name = self._columns[real_col]
            return self._header_labels.get(name, name)
        return str(section + 1)

    def row_dict(self, model_row: int) -> dict:
        """Raw (unformatted) column-name -> value mapping for one row —
        used by the "jump to record in hex" feature, which needs the
        actual rowid/source-table values a parser wrote (ints, not
        display text), unlike data() which stringifies everything and
        reformats timestamp columns for on-screen display."""
        row = self._get_row(model_row)
        if row is None:
            return {}
        return {col: (row[i] if i < len(row) else None)
                for i, col in enumerate(self._columns)}

    def sort(self, col: int, order: Qt.SortOrder) -> None:
        """DB mode: re-query rowids from SQLite using ORDER BY — fast
        C-level sort. List mode: sort the in-memory rows directly in
        Python (added 2026-08-25 — list mode never implemented sorting at
        all before this; the header click reached here via
        setSortingEnabled(True) same as DB mode, but this method's own
        `if not self._conn: return` silently no-op'd every time, which is
        why sorting looked broken specifically for a list-mode table like
        the Apps view or Exported Files, never for an ordinary DB-backed
        Report). *col* arrives from the QTableView header in visible-space,
        same as every other QAbstractTableModel method here — see
        _real_col()."""
        if col == self._bm_column():
            # not in the table: sorted here, bookmarked rows first (A-Z)
            reverse = order == Qt.SortOrder.DescendingOrder
            marked = [r for r in self._rowids if r in self._bm]
            marked.sort(key=lambda r: bookmarks_text(self._bm[r]).casefold(), reverse=reverse)
            rest = [r for r in self._rowids if r not in self._bm]
            self._sort_gen += 1
            self.sort_busy.emit(True)
            self._on_sort_done(self._sort_gen, marked + rest if not reverse else rest + marked, True)
            return
        real_col = self._real_col(col)
        if real_col is None:
            return
        if self._conn is None:
            if not self._rows:
                return
            reverse = order == Qt.SortOrder.DescendingOrder

            def _key(i):
                row = self._rows[i]
                v = row[real_col] if real_col < len(row) else None
                # Blank/None sorts as the smallest value regardless of the
                # column's real type (int, str, ...) — comparing (0, '')
                # against (1, v) never touches '' vs v directly, since
                # tuple comparison short-circuits on the leading 0/1, so
                # this is safe even when v isn't otherwise comparable to
                # a bare ''.
                return (0, '') if v is None or v == '' else (1, v)
            try:
                new_order = sorted(self._rowids, key=_key, reverse=reverse)
            except TypeError:
                # Same column holding genuinely mixed, mutually-incomparable
                # types (shouldn't happen by construction — each parser's
                # own row-dict column is one type — but degrade to a
                # string sort rather than leaving the click silently doing
                # nothing, same spirit as the old no-op).
                new_order = sorted(self._rowids, key=lambda i: str(_key(i)), reverse=reverse)
            self.beginResetModel()
            self._rowids = new_order
            self._cache.clear()
            self._lru.clear()
            self.endResetModel()
            return
        direction = 'DESC' if order == Qt.SortOrder.DescendingOrder else 'ASC'
        col_name  = self._columns[real_col]
        if self._where:
            sql  = (f'SELECT rowid FROM "{self._table}" WHERE {self._where}'
                    f' ORDER BY "{col_name}" {direction}')
            args = list(self._wargs)
        else:
            sql  = f'SELECT rowid FROM "{self._table}" ORDER BY "{col_name}" {direction}'
            args = []
        # On its own connection in a thread: on the window thread this
        # query froze the window ~0.75 s for 500,000 messages (2026-11-21).
        # The current order stays on show, scrollable, until it is done.
        try:
            db_path = self._conn.execute('PRAGMA database_list').fetchone()[2]
        except Exception:
            db_path = ''
        if not db_path:
            return
        self._sort_gen += 1
        worker = _ReportSortWorker(db_path, sql, args, self._sort_gen)
        worker.done.connect(self._on_sort_done)
        self._sort_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._sort_workers.discard(w))
        self.sort_busy.emit(True)
        worker.start()

    def _on_sort_done(self, gen: int, new_ids: list, ok: bool) -> None:
        if gen != self._sort_gen:
            return          # a newer sort, filter or load came first
        self.sort_busy.emit(False)
        if not ok:
            return
        new_ids = self._bm_rows(new_ids)     # an SQL sort knows nothing of "Bookmarked only"
        # A layout change, not a reset: the selected and current rows move
        # with their records (a jump to a row made while the sort ran stays
        # on that row), as with Qt's own sorting.
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        if old:
            pos = ({rid: i for i, rid in enumerate(new_ids)} if len(old) > 20 else None)

            def where(rid):
                if pos is not None:
                    return pos.get(rid)
                try:
                    return new_ids.index(rid)
                except ValueError:
                    return None
            moved = []
            for idx in old:
                r = idx.row()
                to = where(self._rowids[r]) if 0 <= r < len(self._rowids) else None
                moved.append(self.index(to, idx.column()) if to is not None else QModelIndex())
        self._rowids = new_ids
        self._cache.clear()
        self._lru.clear()
        if old:
            self.changePersistentIndexList(old, moved)
        self.layoutChanged.emit()

    def _drop_pending_sort(self) -> None:
        """A filter, reload or clear replaces the rows: a sort still
        running was for the old ones."""
        if self._sort_workers:
            self.sort_busy.emit(False)
        self._sort_gen += 1


class ArtifactFilterWorker(QThread):
    """Runs a SQLite LIKE filter on a background thread.

    Opens its own read-only connection so the model's main-thread connection
    is never touched from the worker thread."""

    done = Signal(list, str, list)   # (rowids, where_clause, where_args)

    def __init__(self, db_path: str, table: str, columns: list,
                 term: str, col_idx: int, exclude_low_confidence: bool = False,
                 scope: tuple | None = None, parent=None):
        super().__init__(parent)
        self._scope   = scope    # (where, args) always applied, e.g. one chat
        self._db_path = db_path
        self._table   = table
        self._columns = columns
        self._pattern = f'%{term}%'
        self._term    = term
        self._col_idx = col_idx
        # See _apply_art_filter's "Hide likely false positives" checkbox —
        # only ever True for a report whose parser declares
        # recoverable_tables. ANDed onto the term match below (both can
        # be active at once — an examiner filtering by keyword still
        # doesn't want a garbage carved match cluttering the results);
        # the caller already guarantees at least one of term/this is
        # truthy before ever constructing this worker (see the
        # `not term and not hide_lowconf` early-return).
        self._exclude_low_confidence = exclude_low_confidence

    def run(self) -> None:
        p = self._pattern
        conditions, args = [], []
        if self._scope:
            conditions.append(f'({self._scope[0]})')
            args.extend(self._scope[1])
        if self._term:
            if self._col_idx < 0:
                conditions.append('(' + ' OR '.join(f'"{c}" LIKE ?' for c in self._columns) + ')')
                args.extend([p] * len(self._columns))
            else:
                conditions.append(f'"{self._columns[self._col_idx]}" LIKE ?')
                args.append(p)
        if self._exclude_low_confidence and 'source' in self._columns:
            # NULL-safe: LIKE against a genuinely NULL "source" evaluates
            # to NULL (neither true nor false in SQL's three-valued logic),
            # which a bare `NOT "source" LIKE ?` would silently drop —
            # this table's own "source" is never NULL in practice (always
            # at least '', see artifact_db.py's TEXT-column convention),
            # but the explicit OR IS NULL keeps this correct even if that
            # ever changes.
            conditions.append('("source" IS NULL OR "source" NOT LIKE ?)')
            args.append('%(likely false positive%')
        where = ' AND '.join(conditions) if conditions else '1'
        try:
            conn   = sqlite3.connect(self._db_path, timeout=5)
            rowids = [r[0] for r in conn.execute(
                f'SELECT rowid FROM "{self._table}" WHERE {where}', args)]
            conn.close()
        except Exception:
            rowids = []
        self.done.emit(rowids, where, args)
