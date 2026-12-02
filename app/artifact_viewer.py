"""artifact_viewer.py — ArtifactRunnerWorker, ArtifactRunnerDialog, and ArtifactViewerMixin."""

import html
import os
import pathlib
import re
import sqlite3
from contextlib import closing, nullcontext
from datetime import datetime, timedelta, timezone
from functools import partial

from PySide6.QtWidgets import (
    QWidget, QLabel, QLineEdit, QComboBox, QHBoxLayout, QVBoxLayout,
    QTableView, QTreeView, QPlainTextEdit, QStackedWidget, QSplitter,
    QScrollArea, QCheckBox, QPushButton, QDialog, QMessageBox,
    QProgressDialog, QMenu, QSpinBox, QDoubleSpinBox, QGroupBox,
    QTextBrowser, QListWidget, QListWidgetItem, QAbstractItemView,
    QTreeWidget, QTreeWidgetItem, QHeaderView,
)
import artifact_categories
from PySide6.QtCore import Qt, QThread, Signal, Slot, QAbstractTableModel, QModelIndex, QSettings, QSize
from PySide6.QtGui import QStandardItemModel, QStandardItem, QFont, QPainter, QColor
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QToolButton

from timeline import to_unix_seconds
from db_utils import _open_results_db, start_run_log, complete_run_log, load_last_run
from zip_cd_cache import CachedZipView, load as _zcd_load, is_capture_alias, capture_marker
from highlight_delegate import HighlightDelegate
from artifact_media import (
    MediaThumbnailDelegate, WebpageThumbnailRenderer, THUMB_CELL_SIZE,
)
# MediaFullViewDialog lives in media_viewer.py (moved there 2026-09-14 when
# the Media Browser grew its own double-click call site) rather than
# artifact_media.py, where it originally lived as this file's own single
# caller.
from media_viewer import MediaFullViewDialog
from dialog_helpers import (note_label, error_label, show_item_checkboxes,
                            ERROR_STYLE, WARNING_COLOR, ACTIVE_BUTTON_STYLE)
import validation_store
import parser_validation
import parser_versions


def _local_date(iso_str: str) -> str:
    """'YYYY-MM-DD' local-date for a stored UTC run_log ISO timestamp.

    Tool-provenance only (when the examiner ran this parser), never
    evidence — see ffs-explorer.py's _format_tool_ts_local for the fuller
    version (with UTC offset) used elsewhere; this one only needs the date.
    """
    if not iso_str:
        return ''
    try:
        dt_utc = datetime.strptime(iso_str, '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)
    except ValueError:
        return iso_str[:10]
    return dt_utc.astimezone().strftime('%Y-%m-%d')


_SENTENCE_SPLIT_RE = re.compile(r'(?<=[.?!])\s+(?=[A-Z0-9(])')
_BACKTICK_SPLIT_RE = re.compile(r'`([^`]+)`')


def _notes_html_paragraphs(text: str, sentences_per_para: int = 2) -> str:
    """Turn one of this project's hand-written `description`/`warning`
    strings — always a single sentence-dense paragraph in the source, easy
    to read there but a hard-to-scan wall of text in the UI — into
    readable HTML: paragraph breaks every couple of sentences, and
    `backtick`-quoted identifiers (already used throughout these strings
    for table/column names) rendered as monospace spans."""
    if not text:
        return ''
    sentences = _SENTENCE_SPLIT_RE.split(text.strip())
    paras = [' '.join(sentences[i:i + sentences_per_para])
             for i in range(0, len(sentences), sentences_per_para)]
    out = []
    for para in paras:
        # Alternating [plain, code, plain, code, ..., plain] — escape each
        # piece on its own so a literal '<'/'&' inside a `backtick span`
        # (e.g. a SQL comparison) can't break the surrounding markup.
        pieces = _BACKTICK_SPLIT_RE.split(para)
        rendered = []
        for i, piece in enumerate(pieces):
            escaped = html.escape(piece)
            if i % 2 == 1:  # odd indices are the backtick-captured groups
                escaped = (f'<code style="background:rgba(127,127,127,0.15); '
                          f'padding:1px 4px; border-radius:3px;">{escaped}</code>')
            rendered.append(escaped)
        out.append(f'<p style="margin:0 0 10px 0; line-height:145%;">{"".join(rendered)}</p>')
    return ''.join(out)


# ── DB-backed virtual table model ─────────────────────────────────────────────

class _LazySizes:
    """{physical path: size} for ThumbnailWorker, made at its first .get()
    (on the worker's thread), not by the window."""

    def __init__(self, ui_paths, resolve, metadata):
        self._args, self._map = (ui_paths, resolve, metadata), None

    def get(self, physical, default=0):
        if self._map is None:
            ui_paths, resolve, meta = self._args
            self._map = {resolve(p): (meta.get(p) or {}).get('size', 0) for p in ui_paths}
        return self._map.get(physical, default)


class _ReportExtrasWorker(QThread):
    """report_extras.build_all for a report made before its extras were
    saved with it: once, off the window thread."""
    done = Signal(str, str, object)   # (case_dir, script_name, entries or None)

    def __init__(self, case_dir: str, script_name: str, mod):
        super().__init__()
        self._case_dir, self._script_name, self._mod = case_dir, script_name, mod

    def run(self) -> None:
        import report_extras
        try:
            entries = report_extras.build_all(self._case_dir, self._script_name, self._mod)
        except Exception:
            entries = None
        self.done.emit(self._case_dir, self._script_name, entries)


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
        self.layoutChanged.emit()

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
        self._rowids = list(rowids)
        self._where  = where
        self._wargs  = wargs or []
        self._cache.clear()
        self._lru.clear()
        self.endResetModel()

    def clear_filter(self) -> None:
        self.apply_rowids(self._all_ids)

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
        return 0 if parent.isValid() else len(self._visible_idx)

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
        if not index.isValid() or role != Qt.ItemDataRole.DisplayRole:
            return None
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

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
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


# ── Background SQL filter worker ──────────────────────────────────────────────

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


# ── Tree node role sentinels ──────────────────────────────────────────────────
_ART_AI_SUMMARY = "__art_ai_summary__"  # singleton — opens AISummaryDialog, no page of its own
_ART_GROUP  = "__art_group__:"   # app-name node — clicking it shows the Report
_ART_APP_GROUP = "__art_app_group__:"  # multi-report app parent (see app_group_label
                                        # below) — clicking it shows one designated
                                        # member report (the suffix names which script)
_ART_NOTES  = "__art_notes__:"
_ART_SCRIPT = "__art_script__:"
_ART_SOURCE = "__art_source__:"
_ART_FILES  = "__art_files__:"
_ART_VALIDATION = "__art_validation__:"
def _art_chat_folder(script_name: str, decl: dict, index: list) -> QStandardItem:
    """The report tree's "Chat Groups (N)" folder from the saved chat index
    [(key, name, messages)] (report_extras)."""
    def _item(text, role_val):
        it = QStandardItem(text)
        it.setEditable(False)
        it.setCheckable(False)
        it.setData(role_val, Qt.ItemDataRole.UserRole)
        return it
    folder = _item(f"Chat Groups ({len(index):,})", _ART_CHATS + script_name)
    for key, name, messages in index:
        title = f"{name} ({messages:,})"
        if decl.get('id') and key not in (None, ''):
            title = f"{key}  {title}"
        folder.appendRow(_item(title, f"{_ART_CHAT}{script_name}\x1f{key}"))
    return folder


def _notes_markdown_path(platform: str, script_name: str) -> str | None:
    """artifacts/<platform>/<script>.notes.md, if the parser has one."""
    from artifact_runner import _ARTIFACTS_DIR
    path = os.path.join(_ARTIFACTS_DIR, platform, f"{script_name}.notes.md")
    return path if os.path.isfile(path) else None


_NOTES_CSS = """
body { font-size: 13px; line-height: 140%; }
h1 { font-size: 22px; margin: 4px 0 10px 0; }
h2 { font-size: 18px; margin: 22px 0 8px 0; color: #1f3a5f; }
h3 { font-size: 15px; margin: 16px 0 6px 0; }
h4 { font-size: 13px; margin: 14px 0 4px 0; color: #2e6b30; }
p  { margin: 6px 0 8px 0; }
li { margin: 3px 0; }
th { background-color: #eef2f7; font-weight: 600; text-align: left; }
td, th { padding: 6px 8px; vertical-align: top; }
code { font-family: Menlo, Consolas, monospace; background-color: #f2f2f2; }
blockquote { background-color: #f6f8fa; margin: 8px 0; padding: 6px 10px; }
a { color: #1a5fb4; }
"""


def _notes_court_banner() -> str:
    """First thing on every Report Notes page. The reports are still being
    checked, so a page must not read as something to take into court on its own."""
    return (
        '<div style="background:#fff4e5; border:1px solid #c47b00; border-radius:4px; '
        'padding:8px 10px; margin:0 0 14px 0; color:#5c3b00;">'
        '<b>Work in progress.</b> This report should not be used in court '
        'without additional validation.'
        '</div>'
    )


def _notes_warning_html(warning: str) -> str:
    """A report's own `warning`, in red, above its Notes page."""
    if not warning:
        return ''
    return (
        '<div style="background:#fdecea; border:1px solid #d64545; border-radius:4px; '
        'padding:8px 10px; margin:0 0 14px 0; color:#3a1414;">'
        '<b>⚠️&nbsp; Warning</b><br>'
        f'{_notes_html_paragraphs(warning)}'
        '</div>'
    )


def _notes_markdown_html(text: str, warning: str = '') -> str:
    """Render a parser's notes Markdown to HTML for QTextBrowser: headings
    get ids (so "#deleted-messages" links jump to the section), tables get
    visible borders and padding. Uses the Python `markdown` package (tables,
    toc); without it, Qt's own GitHub-dialect renderer is used and anchors
    are added by hand."""
    import re as _re
    # GitHub-style lists may follow a line of text directly; Python-Markdown
    # needs a blank line first, so add it rather than make writers remember.
    lines, prev = [], ''
    for line in text.splitlines():
        if (_re.match(r'\s*([-*]|\d+\.)\s', line) and prev.strip()
                and not _re.match(r'\s*([-*]|\d+\.)\s', prev) and not prev.lstrip().startswith('|')):
            lines.append('')
        lines.append(line)
        prev = line
    text = '\n'.join(lines)
    try:
        import markdown as _md
        body = _md.markdown(text, extensions=['tables', 'toc', 'sane_lists'])
    except Exception:
        from PySide6.QtGui import QTextDocument
        doc = QTextDocument()
        doc.setMarkdown(text, QTextDocument.MarkdownFeature.MarkdownDialectGitHub)
        body = doc.toHtml()

        def _anchor(m):
            inner = _re.sub(r'<[^>]+>', '', m.group(2))
            slug = _re.sub(r'[^a-z0-9]+', '-', inner.lower()).strip('-')
            return f'{m.group(1)}<a name="{slug}"></a>{m.group(2)}{m.group(3)}'
        body = _re.sub(r'(<h[1-4][^>]*>)(.*?)(</h[1-4]>)', _anchor, body, flags=_re.S)
    # QTextBrowser scrolls to <a name>, not to id= — give every id an anchor
    body = _re.sub(r'(<h[1-4][^>]*\bid="([^"]+)"[^>]*>)', r'\1<a name="\2"></a>', body)
    body = _re.sub(r'<table[^>]*>',
                   '<table border="1" cellspacing="0" cellpadding="6" width="100%" '
                   'style="border-collapse: collapse; border-color: #cfd6de; margin: 4px 0 12px 0;">',
                   body)
    body = _re.sub(r'<hr\s*/?>', '', body)          # headings already separate sections
    body = body.replace('<td>', '<td style="border-bottom: 1px solid #e3e7ec;">')
    return (
        f'<html><head><style>{_NOTES_CSS}</style></head><body>'
        f'{_notes_court_banner()}{_notes_warning_html(warning)}{body}</body></html>'
    )


def _chat_summary_columns(decl) -> list:
    """Chat Groups headers. Gap, disappearing, and "by me / by them"
    columns are only declared by iOS WhatsApp. Calls only when the report
    has a call_pattern. `id` puts the chat key first. An undeclared
    column is omitted, not shown blank."""
    columns = []
    if decl.get('id'):
        columns.append(decl['id'])
    if decl.get('icon'):
        columns.append("Icon")
    columns += ["Chat", "Red Flags", "Red Flag Score", "Type", "Participants", "Messages",
               "Incoming", "Outgoing", "Media In", "Media Out", "Deleted"]
    if decl.get('call_pattern'):
        columns.append("Calls")
    columns += ["Links", "Bookmarked", "Last 30 Days", "First Message", "Last Received", "Last Sent"]
    if decl.get('sort'):
        columns += ["Issued / Present", "Missing (Gaps)", "Missing At End", "Deletion Windows"]
    if decl.get('deleted_for_everyone'):
        columns.append("Deleted For Everyone (Me/Them)")
    if decl.get('setting') or decl.get('expires'):
        columns += ["Disappearing", "Set By", "Set At", "Setting History",
                    "Missing Consistent With Timer", "Missing Not Explained"]
    return columns


def _chat_summary_extra(act, decl) -> tuple:
    """The tail of one Chat Groups row, matching _chat_summary_columns.
    act is the 11-tuple from _deletion_activity."""
    extra = []
    if decl.get('sort'):
        extra.extend(act[0:4])
    if decl.get('deleted_for_everyone'):
        extra.append(act[4])
    if decl.get('setting') or decl.get('expires'):
        extra.extend(act[5:11])
    return tuple(extra)


def _deletion_activity(c, ref, fmt, name) -> tuple:
    """The Chat Groups summary's deletion / disappearing-messages columns
    for one chat (owner request, 2026-10-24). Blank where the report has no
    such data (only iOS WhatsApp declares sort/issued).

    - Missing (Gaps): numbers absent between surviving messages; each gap's
      window = the surviving messages either side.
    - Missing At End: issued - 1 - highest surviving number (the counter is
      the next number to use; observed, not tested after "Clear chat").
    - Missing Consistent With Timer: for a gap, disappearing messages was on
      (same setting) at both ends of its window and even a message sent at
      the window's end would have expired by *ref* (the acquisition time,
      else the newest message) — the window bounds the send time, so this
      holds for every message in the gap. For Missing At End there is no
      such bound (a message sent just before acquisition would not have
      expired yet): counted here when the timer was on after the last
      surviving message and that message's own expiry is before *ref* —
      consistent with expiry, not proof of it.
    - Missing Not Explained: the timer was off at both ends (or, at the end,
      off after the last message with no later change): removed on this
      device by other means (e.g. "delete for me"). Anything else is left
      out of both columns."""
    def timer_at(t):
        val, who, when = 0, None, None
        for st, out, secs in sorted((x for x in c['settings'] if x[0] is not None), key=lambda x: x[0]):
            if t is None or st <= t:
                val, who, when = secs or 0, out, st
        return val, who, when

    dfe = f"{c['dfe_me']}/{c['dfe_them']}" if (c['dfe_me'] or c['dfe_them']) else ''
    settings = sorted((x for x in c['settings'] if x[0] is not None), key=lambda x: x[0])
    if settings:
        cur, who, when = settings[-1][2], settings[-1][1], settings[-1][0]
        disappearing = 'Off' if not cur else f"On ({_duration_label(cur)})"
        set_by, set_at = ('Me' if who else 'Other party'), fmt(when)
        history = '; '.join(f"{fmt(t)} {'Me' if o else 'Other party'}: "
                            f"{'Off' if not v else _duration_label(v)}" for t, o, v in settings)
    elif c.get('expiry_seen'):
        disappearing, set_by, set_at, history = 'On (from expiry times; change not found)', '', '', ''
    elif c.get('has_setting'):
        disappearing, set_by, set_at, history = 'No change recorded', '', '', ''
    else:
        disappearing = set_by = set_at = history = ''
    if not c.get('has_sort'):
        return ('', '', '', '', dfe, disappearing, set_by, set_at, history, '', '')

    seq = sorted(c['seq'])
    present = len(seq)
    issued = c['issued']
    explained = unexplained = 0
    gaps, windows = 0, []

    def judge(n, t1, t2):
        nonlocal explained, unexplained
        d1, _, _ = timer_at(t1)
        d2, _, _ = timer_at(t2)
        if d1 and d1 == d2 and ref and t2 is not None and t2 + d1 <= ref:
            explained += n
        elif not d1 and not d2:
            unexplained += n
    for (s1, t1), (s2, t2) in zip(seq, seq[1:]):
        if s2 - s1 > 1:
            n = s2 - s1 - 1
            gaps += n
            windows.append(f"{n} between {fmt(t1)} and {fmt(t2)}")
            judge(n, t1, t2)
    at_end = ''
    if issued and seq:
        at_end = max(0, issued - 1 - seq[-1][0])
        if at_end:
            last_t = seq[-1][1]
            d, _, _ = timer_at(last_t)
            if d and ref and last_t is not None and last_t + d <= ref:
                explained += at_end
            elif not d and not any(x[0] and last_t and x[0] > last_t for x in settings):
                unexplained += at_end
    shown = '; '.join(windows[:3]) + (f"; … {len(windows) - 3} more" if len(windows) > 3 else '')
    return (f"{issued or '?'} / {present}", gaps, at_end, shown, dfe, disappearing, set_by,
            set_at, history, explained, unexplained)


def _duration_label(seconds) -> str:
    if not seconds:
        return 'Off'
    for n, unit in ((86400, 'day'), (3600, 'hour')):
        if seconds % n == 0:
            k = seconds // n
            return f"{k} {unit}{'s' if k != 1 else ''}"
    return f"{seconds} seconds"


_ART_CHATS = "__art_chats__:"      # "Chat Groups (N)" folder: shows the whole report
_ART_CHAT  = "__art_chat__:"       # one chat: <script>\x1f<key> — the report scoped to it


class _RecordingZipView:
    """Wraps the CachedZipView a parser run reads through and records every
    entry name it asks for — every artifact_runner read goes through
    getinfo() (see ArtifactRunnerWorker.run), so this sees exactly which
    files a parser touched without changing any parser."""

    def __init__(self, view):
        self._view = view
        self.touched: set[str] = set()

    def getinfo(self, name):
        self.touched.add(name)
        return self._view.getinfo(name)

    def __getattr__(self, attr):
        return getattr(self._view, attr)


def _earlier_capture_warnings(touched, earlier: dict) -> list[str]:
    """Run-log lines for files a parser read that have an earlier capture in
    the zip (ASSUMPTIONS.md A-72) — the file itself, or its -wal/-shm/
    -journal, since an earlier capture of a sidecar holds an earlier state
    of the same database. *earlier* maps a real entry name to the names
    zip_cd_cache gave its earlier copies. Parsers read only the latest copy;
    this tells the examiner the others exist (owner's decision, run log
    only, 2026-10-20)."""
    lines = []
    seen = set()
    for name in sorted(touched):
        for cand in (name, name + '-wal', name + '-shm', name + '-journal'):
            if cand in seen or cand not in earlier:
                continue
            seen.add(cand)
            copies = ', '.join(c.rsplit('/', 1)[-1] for c in earlier[cand])
            caps = ', '.join(capture_marker(c).strip(' []') for c in earlier[cand])
            lines.append(
                f"  WARNING: an earlier capture of {cand.lstrip('/')} exists "
                f"({caps}). This parser read only the latest copy. You may "
                f"wish to review the earlier one: {copies}")
    return lines


def with_deleted_reports(selected: list) -> list:
    """*selected* with each main report's deleted-records reports (one per
    table, artifact_runner deleted_reports) right after it: they run
    whenever it runs, on the files it extracted (A-95, 2026-11-27). A
    deleted report chosen on its own is kept once, where it was."""
    out, seen = [], set()
    for script_name, mod in selected:
        if script_name in seen:
            continue
        out.append((script_name, mod))
        seen.add(script_name)
        for d in getattr(mod, 'deleted_reports', None) or ():
            if d.__name__ not in seen:
                out.append((d.__name__, d))
                seen.add(d.__name__)
    return out


class ArtifactRunnerWorker(QThread):
    log  = Signal(str)
    done = Signal()
    validate_pages = Signal(list, dict, object, object)

    def __init__(self, selected, zip_path, adapter, case_dir, platform: str,
                guid_to_bundle: dict | None = None):
        super().__init__()
        self._selected        = with_deleted_reports(selected)
        self._zip_path        = zip_path
        self._adapter         = adapter
        self._case_dir        = case_dir
        self._platform        = platform
        self.validate_pages.connect(self._start_page_validation, Qt.ConnectionType.QueuedConnection)
        self._guid_to_bundle  = guid_to_bundle or {}

    @Slot(list, dict, object, object)
    def _start_page_validation(self, rows, fields, done, results):
        try:
            from cache_page_validation import CachePageValidation
            validation = CachePageValidation(rows, fields, self)

            def finish(statuses):
                results.extend(statuses)
                validation.deleteLater()
                done.set()

            validation.finished.connect(finish)
            validation.start()
        except Exception:
            done.set()

    def _filter_cache_pages(self, rows, fields):
        from threading import Event
        from cache_page_validation import apply_page_validation

        completed = Event()
        results = []
        self.log.emit(f"  Checking previews for {len(rows)} cached pages…")
        self.validate_pages.emit(rows, fields, completed, results)
        completed.wait(timeout=15 * len(rows) + 10)
        kept, _ = apply_page_validation(rows, results)
        return kept

    def run(self):
        from artifact_runner import run_artifact
        from artifact_db import write_artifact_results, build_attachment_links

        try:
            case_conn = _open_results_db(self._case_dir)
        except Exception as exc:
            self.log.emit(f"Could not open results database: {exc}")
            self.done.emit()
            return

        # CachedZipView (the local .zcd sidecar), never a raw
        # zipfile.ZipFile on the main archive — this project's own
        # standing Convention has no exception for this case. Confirmed
        # safe: every real use of zip_obj in artifact_runner.py
        # (_make_zip_byte_reader, _extract_candidate) only ever calls
        # .namelist()/.getinfo() on it — metadata-only, exactly what
        # CachedZipView provides — routing every actual byte read through
        # ZipEntry itself, never zip_obj.read(name) directly (the one
        # convenience method CachedZipView deliberately doesn't
        # replicate). case_dir is always set for this worker (a parser
        # run only ever happens inside an already-loaded case), so .zcd
        # is already guaranteed to exist by the time this runs.
        try:
            infos = _zcd_load(self._zip_path, self._case_dir)
            if infos is None:
                raise RuntimeError("Local .zcd cache not available")
            zip_obj = CachedZipView(self._zip_path, infos)
        except Exception as exc:
            self.log.emit(f"Could not open archive: {exc}")
            case_conn.close()
            self.done.emit()
            return

        # Real entry name -> the names of its earlier captures (A-72).
        # Empty for almost every archive, and then nothing is wrapped.
        earlier: dict[str, list[str]] = {}
        for info in infos:
            if is_capture_alias(info.filename):
                earlier.setdefault(info.orig_filename, []).append(info.filename)

        try:
            for script_name, module in self._selected:
                label = getattr(module, 'name', script_name)
                self.log.emit(f"Running: {label}…")
                reader = _RecordingZipView(zip_obj) if earlier else zip_obj
                run_id = None
                try:
                    import parser_versions
                    version = parser_versions.get_current_version(self._platform, script_name)
                    # device_wide parsers (app_report.py) derive has_parser/
                    # score from the FULL set of available parsers, not just
                    # their own script — recording a coverage fingerprint
                    # alongside the ordinary per-script version lets the
                    # "newer parser version available" banner also catch a
                    # DIFFERENT parser having changed since this last ran.
                    # See parser_versions.get_coverage_fingerprint's own
                    # docstring.
                    fingerprint = (parser_versions.get_coverage_fingerprint(self._platform)
                                  if getattr(module, 'device_wide', False) else None)
                    run_id = start_run_log(case_conn, f'artifact_{script_name}',
                                           parser_version=version,
                                           coverage_fingerprint=fingerprint)
                except Exception:
                    pass
                rows, error = run_artifact(
                    script_name, module,
                    self._zip_path, self._adapter,
                    case_dir=self._case_dir,
                    zip_obj=reader,
                    guid_to_bundle=self._guid_to_bundle,
                )
                if earlier:
                    for line in _earlier_capture_warnings(reader.touched, earlier):
                        self.log.emit(line)
                from artifact_runner import take_open_notes
                for line in take_open_notes():
                    self.log.emit(line)
                if error:
                    self.log.emit(f"  Error: {error}")
                    # The run stays incomplete; its error is kept so the
                    # report can say why its rows are from an earlier run
                    # (see _update_art_version_banner).
                    if run_id is not None:
                        try:
                            case_conn.execute('UPDATE run_log SET notes=? WHERE id=?',
                                              (str(error)[:2000], run_id))
                            case_conn.commit()
                        except Exception:
                            pass
                else:
                    replay_fields = getattr(module, 'replay_fields', None)
                    if rows and replay_fields:
                        rows = self._filter_cache_pages(rows, replay_fields)
                        for row in rows:
                            row.pop('preview_validation')
                    count = write_artifact_results(case_conn, script_name, rows)
                    self.log.emit(f"  Done — {count} rows written.")
                    # What opening the report needs (filled columns, media
                    # paths, Chat Groups), saved now so opening it never
                    # scans every row (report_extras.py).
                    if count:
                        try:
                            import report_extras
                            report_extras.build_all(self._case_dir, script_name, module)
                        except Exception as exc:
                            self.log.emit(f"  Report extras not saved ({exc}); they are "
                                          "worked out when the report is opened.")
                    if run_id is not None:
                        try:
                            complete_run_log(case_conn, run_id,
                                             processed=count, output_rows=count)
                        except Exception:
                            pass
                    self._precache_media_thumbnails(module, rows, zip_obj)
                    self._register_attachment_links(
                        case_conn, script_name, module, rows, label)
        except Exception as exc:
            self.log.emit(f"\nUnexpected error: {exc}")
        finally:
            case_conn.close()
            # CachedZipView holds no real handle of its own (each read
            # opens/closes its own file internally, see zip_entry.ZipEntry)
            # -- unlike the raw zipfile.ZipFile this replaced, there is
            # nothing to close here. A real, self-inflicted regression:
            # this `zip_obj.close()` call survived the zipfile->CachedZipView
            # swap and raised AttributeError on every single run since,
            # which — because it fired inside `finally`, after the `except`
            # above had already handled the try block's own exceptions —
            # propagated straight out of run() uncaught, meaning
            # self.done.emit() a few lines below was NEVER reached. Every
            # caller waiting on that signal (the Photos.sqlite quick-process
            # offer's QProgressDialog, and the main "Run Artifact Parsers"
            # dialog) hung forever with no error shown, since a QThread's
            # own unhandled exception doesn't crash the app or surface in
            # the GUI, only prints to stderr. Found via a direct user
            # report: "went to the DCIM folder... it is not completing."

        self.log.emit("\nAll selected parsers finished.")
        self.done.emit()

    def _precache_media_thumbnails(self, module, rows: list[dict], zip_obj) -> None:
        """Warm the on-disk thumbnail cache for a `media_fields` parser right
        after its rows are written, so the Report tab's thumbnails are
        already cached by the time anyone opens it — the on-open decode in
        artifact_viewer's _start_art_media_thumbnails was fine for a
        handful of attachments, but visibly slow to fill in the first time
        a report with hundreds/thousands of media rows (e.g. WhatsApp) was
        opened. Reuses media_viewer.ThumbnailWorker's own QThread class as
        a plain synchronous call (.run(), not .start()) — safe because
        we're already running on this worker's own background QThread, not
        the GUI thread, and ThumbnailWorker touches no GUI/widget state,
        only QImage decode + its own zip handle + its own cache DB
        connection. Same cache (keyed ui_path+file_size+thumb_size) the
        Report tab reads from, so a hit there is instant regardless of
        whether it was filled here or on an earlier report open. Best
        effort: never allowed to fail the parser run itself."""
        media_fields = getattr(module, 'media_fields', None)
        if not media_fields or not rows:
            return
        paths = {row[f] for f in media_fields for row in rows if row.get(f)}
        if not paths:
            return
        try:
            zip_info_map = {}
            for p in paths:
                physical = self._adapter.resolve(p)
                try:
                    zip_info_map[physical] = zip_obj.getinfo(physical).file_size
                except KeyError:
                    pass
            self.log.emit(f"  Pre-caching thumbnails for {len(paths)} attachment(s)…")
            from media_viewer import ThumbnailWorker
            thumb_worker = ThumbnailWorker(
                self._zip_path, list(paths), self._adapter.resolve,
                THUMB_CELL_SIZE, zip_info_map, cache_dir=self._case_dir)
            thumb_worker.run()
        except Exception as exc:
            self.log.emit(f"  Thumbnail pre-cache skipped: {exc}")

    def _register_attachment_links(self, case_conn, script_name: str, module,
                                    rows: list[dict], label: str) -> None:
        """File Browser "Linked Report" column — added 2026-10-12, direct
        request: see app/artifact_db.build_attachment_links' own
        docstring for the full design. Reuses the SAME `media_fields`
        declaration _precache_media_thumbnails just read off *module* a
        moment ago, and must run with this EXACT *rows* list (same
        order) write_artifact_results was just called with, for the
        SAME reason that function's own docstring explains — row_id
        here has to agree with the real table's own freshly-assigned
        rowid. Best effort, like thumbnail pre-caching right above:
        never allowed to fail the parser run itself."""
        try:
            from artifact_db import build_attachment_links
            from db_utils import save_attachment_links
            # link_fields names the column holding the ARCHIVE file a row
            # came from, when media_fields points at a decoded copy on disk
            # instead (Chrome cache parsers); [] means "no per-row archive
            # file, don't link". Absent: media_fields, as before.
            link_fields = getattr(module, 'link_fields', None)
            if link_fields is None:
                link_fields = getattr(module, 'media_fields', None)
            links = build_attachment_links(script_name, rows, link_fields, label)
            save_attachment_links(case_conn, script_name, links)
            if links:
                self.log.emit(f"  Linked {len(links)} attachment(s) to this report.")
        except Exception as exc:
            self.log.emit(f"  Attachment linking skipped: {exc}")


class ArtifactRunnerDialog(QDialog):
    parsers_completed = Signal()

    def __init__(self, zip_path, zip_names, adapter, case_dir,
                 is_android, parent=None, guid_to_bundle: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Run Artifact Parsers")
        self.setMinimumSize(620, 640)
        self._worker = None
        self._guid_to_bundle = guid_to_bundle or {}

        platform = 'android' if is_android else 'ios'
        self._platform = platform

        from artifact_runner import (load_artifacts, _resolve_app_group_base,
                                     _resolve_app_bundle_base, _resolve_glob_subpath)
        all_artifacts, load_errors = load_artifacts(platform)

        def _exists(candidates):
            return any(c in zip_names for c in candidates)

        def _mod_matches(mod):
            matches_entry = getattr(mod, 'matches_archive_entry', None)
            if matches_entry is not None:
                return any(matches_entry(name) for name in zip_names)
            if getattr(mod, 'device_wide', False):
                # Scans every app on the device rather than one app's own
                # files. A device-wide report stays listed on every case
                # of its platform unless it names existence_check_paths:
                # a substring that must occur in some archive entry, so a
                # report whose files are absent (notification history on
                # an image that never wrote that folder) is not offered.
                needles = tuple(getattr(mod, 'existence_check_paths', ()) or ())
                if not needles:
                    return True
                return any(
                    needle in name
                    for needle in needles
                    for name in zip_names
                )
            # The parser's base folder and files are resolved exactly as
            # run_artifact resolves them (app_path, app_group or
            # app_bundle_id; a glob in a file path), so the list and the run
            # can't disagree. Until 2026-11-17 a glob was checked literally
            # (never matched) and app_bundle_id had no branch: both kinds of
            # parser were left out of this list (iOS Instagram, LINE).
            app_base = None
            if hasattr(mod, 'files'):
                if hasattr(mod, 'app_path'):
                    app_base = mod.app_path.strip('/')
                elif hasattr(mod, 'app_group'):
                    app_base = _resolve_app_group_base(mod.app_group, self._guid_to_bundle)
                    if app_base is None:
                        return False
                elif hasattr(mod, 'app_bundle_id'):
                    app_base = _resolve_app_bundle_base(mod.app_bundle_id, self._guid_to_bundle)
                    if app_base is None:
                        return False
            if app_base is not None:
                # A parser that enumerates a whole directory itself rather
                # than declaring fixed files (e.g. chrome_cache.py) names
                # existence_check_paths instead; files itself is empty.
                check_paths = (list(mod.files.values())
                               or list(getattr(mod, 'existence_check_paths', ())))
                for sub in check_paths:
                    resolved = _resolve_glob_subpath(app_base, sub, adapter, zip_names)
                    if resolved is None:
                        continue
                    if _exists(adapter.user_candidates(f"{app_base}/{resolved.lstrip('/')}")):
                        return True
                return False
            return any(
                _exists(adapter.user_candidates(ui_path))
                for ui_path in getattr(mod, 'target_paths', [])
            )

        # A deleted-records report is not a choice of its own: it runs with
        # its main report (with_deleted_reports), named on that report's row.
        available = [
            (script_name, mod)
            for script_name, mod in all_artifacts
            if not getattr(mod, 'deleted_of', None) and _mod_matches(mod)
        ]

        layout = QVBoxLayout(self)

        # Surface parser scripts that failed to import (e.g. a dependency that
        # wasn't bundled into the frozen build).  Without this they'd silently
        # disappear from the list, making it look like nothing matched.
        if load_errors:
            err_lines = "\n".join(f"  • {fn}: {msg}" for fn, msg in load_errors)
            warn = note_label(
                "⚠ Some parser scripts could not be loaded and are unavailable:\n"
                f"{err_lines}", style=ERROR_STYLE)
            layout.addWidget(warn)

        if not available:
            layout.addWidget(QLabel(
                "No parsers are available — see the errors above."
                if load_errors else
                "No artifact parsers matched files in the loaded archive."))
            close_btn = QPushButton("Close")
            close_btn.clicked.connect(self.reject)
            layout.addWidget(close_btn)
            return

        layout.addWidget(QLabel(f"Parsers matched ({platform.upper()}) — select to run:"))

        # Load run history for all available parsers in one DB open
        run_history: dict[str, dict] = {}
        if case_dir:
            try:
                with closing(_open_results_db(case_dir)) as rdb:
                    for _sn, _m in with_deleted_reports(available):
                        _last = load_last_run(rdb, f'artifact_{_sn}')
                        if _last:
                            run_history[_sn] = _last
            except Exception:
                pass

        # Category → App → Report (artifact_categories.py). Ticking a
        # category or app ticks everything under it.
        tree = QTreeWidget()
        tree.setColumnCount(2)
        tree.setHeaderLabels(["Report", "Last run"])
        tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        tree.header().setStretchLastSection(False)
        show_item_checkboxes(tree)
        self._tree = tree
        self._checkboxes: list[tuple[QTreeWidgetItem, str, object]] = []
        bold = QFont()
        bold.setBold(True)
        tristate = (Qt.ItemFlag.ItemIsAutoTristate | Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEnabled)

        def _parent(owner, text, count):
            it = QTreeWidgetItem(owner, [f"{text}  ({count})"])
            it.setFlags(tristate)
            it.setFont(0, bold)
            it.setCheckState(0, Qt.CheckState.Unchecked)
            return it

        def _leaf(owner, script_name, mod):
            last = run_history.get(script_name)
            label = getattr(mod, 'name', None) or script_name
            n_deleted = len(getattr(mod, 'deleted_reports', None) or ())
            if n_deleted:
                label += (f"  (+ {n_deleted} deleted-records "
                          f"report{'s' if n_deleted > 1 else ''})")
            it = QTreeWidgetItem(owner, [label, ""])
            it.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                        | Qt.ItemFlag.ItemIsSelectable)
            deleted = list(getattr(mod, 'deleted_reports', None) or ())
            if deleted:
                it.setToolTip(0, "Runs with its deleted-records reports, one per table: "
                              + "; ".join(getattr(d, 'name', d.__name__) for d in deleted))
            # Default to unchecked for parsers already run to completion in
            # this case — they don't need re-running. Never-run and
            # incomplete parsers stay ticked, as does one whose
            # deleted-records reports have not all run to completion.
            done = all((run_history.get(sn) or {}).get('complete')
                       for sn in [script_name] + [d.__name__ for d in deleted])
            it.setCheckState(0, Qt.CheckState.Unchecked if done else Qt.CheckState.Checked)
            if last:
                rows = last['output_rows'] or 0
                run_at = _local_date(last['run_at'])
                if last['complete']:
                    it.setText(1, f"last run {run_at} · {rows:,} rows")
                    it.setForeground(1, QColor('grey'))
                else:
                    it.setText(1, f"last run {run_at} · incomplete")
                    it.setForeground(1, QColor('#b8860b'))
            self._checkboxes.append((it, script_name, mod))

        for cat, apps in artifact_categories.arrange(platform, available):
            n = sum(len(members) for _app, members in apps)
            cat_item = _parent(tree, cat, n)
            for app, members in apps:
                owner = _parent(cat_item, app, len(members)) if app else cat_item
                for script_name, mod in members:
                    _leaf(owner, script_name, mod)
            cat_item.setExpanded(True)
        layout.addWidget(tree, 1)

        pick = QHBoxLayout()
        for text, state in (("Tick all", Qt.CheckState.Checked),
                            ("Untick all", Qt.CheckState.Unchecked)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, st=state: [
                it.setCheckState(0, st) for it, _sn, _m in self._checkboxes])
            pick.addWidget(b)
        pick.addStretch()
        layout.addLayout(pick)

        layout.addWidget(QLabel("Log:"))
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setFixedHeight(170)
        self._log.setFont(QFont("Courier", 10))
        layout.addWidget(self._log)

        btn_row = QHBoxLayout()
        self._run_btn   = QPushButton("Run")
        self._close_btn = QPushButton("Close")
        self._run_btn.clicked.connect(self._run)
        self._close_btn.clicked.connect(self.reject)
        btn_row.addStretch()
        btn_row.addWidget(self._run_btn)
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

        self._zip_path        = zip_path
        self._adapter         = adapter
        self._case_dir        = case_dir

    def _run(self):
        selected = [
            (sn, mod)
            for it, sn, mod in self._checkboxes
            if it.checkState(0) == Qt.CheckState.Checked
        ]
        if not selected:
            return

        self._run_btn.setEnabled(False)
        self._close_btn.setEnabled(False)
        self._log.clear()

        self._worker = ArtifactRunnerWorker(
            selected, self._zip_path, self._adapter,
            self._case_dir, self._platform,
            guid_to_bundle=self._guid_to_bundle,
        )
        self._worker.log.connect(self._log.appendPlainText)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self):
        self._run_btn.setEnabled(True)
        self._close_btn.setEnabled(True)
        self.parsers_completed.emit()

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            event.ignore()
        else:
            super().closeEvent(event)


class AISummaryWorker(QThread):
    """Runs ai_summary.run_summary() on a background thread. A real run is
    several sequential local-LLM calls (one per time-gap chunk, plus a
    hierarchical reduce over the mini-summaries — see ai_summary.py's own
    module docstring) — confirmed by direct testing to take anywhere from
    well under a minute (a handful of chunks) to several minutes (a
    fragmented, multi-month dataset), so this must never run on the GUI
    thread."""

    done = Signal(dict)      # the full result dict from run_summary (has 'error' on failure)
    progress = Signal(str)   # one short status line per chunk/combine call — see ai_summary.run_summary's own progress param

    def __init__(self, case_dir: str, script_name: str, platform: str, parent=None):
        super().__init__(parent)
        self._case_dir = case_dir
        self._script_name = script_name
        self._platform = platform

    def run(self) -> None:
        import ai_summary
        try:
            result = ai_summary.run_summary(self._case_dir, self._script_name,
                                            platform=self._platform,
                                            progress=self.progress.emit)
        except Exception as exc:
            result = {"error": str(exc)}
        self.done.emit(result)


class RedFlagsWorker(QThread):
    """Red flags of one chat_groups report, scored in chat_flags' worker
    process (seconds on a big phone; a QThread doing it would starve the GUI
    of the GIL) and kept in casecache.db."""
    done = Signal(str, str, str, object)      # case_dir, script, fingerprint, flags or None

    def __init__(self, case_dir, script_name, platform, missing, model, fp, parent=None):
        super().__init__(parent)
        self._args = (case_dir, script_name, platform, missing, model, fp)

    def run(self):
        case_dir, script_name, platform, missing, model, fp = self._args
        flags = None
        try:
            import chat_flags
            flags = chat_flags.compute_in_process(case_dir, script_name, platform, missing, model)
            chat_flags.cache_put(case_dir, script_name, fp, flags)
        except Exception as exc:
            try:
                import startup_log
                startup_log.message('warning', f"red flags for {script_name} failed: {exc}")
            except Exception:
                pass
        self.done.emit(case_dir, script_name, fp, flags)


class ChatSummaryWorker(QThread):
    """Runs ai_summary.run_chat_summaries() off the GUI thread: one local-LLM
    summary per chat of a chat_groups report, each saved as it finishes.
    stop() ends the run after the chat in progress."""

    done = Signal(dict)
    progress = Signal(str)

    def __init__(self, case_dir: str, script_name: str, platform: str,
                 only_missing: bool, parent=None, keys=None, focus=None):
        super().__init__(parent)
        self._case_dir = case_dir
        self._script_name = script_name
        self._platform = platform
        self._only_missing = only_missing
        self._keys, self._focus = keys, focus
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        import ai_summary
        from artifact_runner import list_artifacts
        try:
            mod = {sn: m for sn, m in list_artifacts(self._platform)}.get(self._script_name)
            result = ai_summary.run_chat_summaries(
                self._case_dir, self._script_name, getattr(mod, 'chat_groups', None) or {},
                getattr(mod, 'timestamp_fields', {}) or {}, only_missing=self._only_missing,
                progress=self.progress.emit, should_stop=lambda: self._stop,
                keys=self._keys, focus=self._focus)
        except Exception as exc:
            result = {"error": str(exc)}
        self.done.emit(result)


class MeaningCheckWorker(QThread):
    """Embeds every message of a chat_groups report with the local embedding
    model (meaning_check.run), caching vectors in casecache.db."""

    done = Signal(dict)
    progress = Signal(str)

    def __init__(self, case_dir: str, script_name: str, platform: str, model: str, parent=None):
        super().__init__(parent)
        self._case_dir, self._script_name = case_dir, script_name
        self._platform, self._model = platform, model
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        import ai_summary
        import ai_summary_store
        import meaning_check
        from artifact_runner import list_artifacts
        try:
            # every messaging report: the phone's own messages are the
            # harmless side of the comparison, so all of them are needed
            from artifact_db import list_completed_artifacts
            mods = {sn: m for sn, m in list_artifacts(self._platform)}
            with closing(_open_results_db(self._case_dir)) as conn:
                done = list_completed_artifacts(conn)
            chats = {}
            for sn in done:
                mod = mods.get(sn)
                if mod is None or not getattr(mod, 'chat_groups', None):
                    continue
                for k, c in ai_summary.load_chat_messages(
                        self._case_dir, sn, mod.chat_groups,
                        getattr(mod, 'timestamp_fields', {}) or {}).items():
                    chats[f"{sn}\x1f{k}"] = c
            result = meaning_check.run(self._case_dir, chats, ai_summary_store.get_connection(),
                                       self._model, progress=self.progress.emit,
                                       should_stop=lambda: self._stop)
        except Exception as exc:
            result = {"error": str(exc)}
        self.done.emit(result)


class ModelListWorker(QThread):
    """GET .../models against the configured local LLM server — a plain
    network call (local_llm.list_models), but still off the GUI thread:
    the server may be unreachable and hang up to its own timeout rather
    than fail instantly."""

    done = Signal(dict)  # {'models': [...]} or {'error': ...}

    def __init__(self, endpoint_base: str, api_key: str, parent=None):
        super().__init__(parent)
        self._endpoint_base = endpoint_base
        self._api_key = api_key

    def run(self) -> None:
        import local_llm
        self.done.emit(local_llm.list_models(self._endpoint_base, self._api_key))


class AISummaryDialog(QDialog):
    """The AI Summary feature's configuration + run dialog — reachable from
    the Artifact tree's own "AI Summary" top-level node (_ART_AI_SUMMARY /
    ArtifactViewerMixin._open_ai_summary_dialog below). Lets an examiner
    pick which already-completed report to summarize, which of its columns
    get sent to the local LLM, the chunk-size/time-gap thresholds that
    drive ai_summary.py's map-reduce splitting, and the prompt template
    itself — then run it and see the result.

    Deliberately reads/writes settings through ai_summary.py /
    ai_summary_store.py, the SAME module the MCP tools
    (get_ai_summary_settings/set_ai_summary_settings/run_ai_summary in
    mcp_server.py) already use — a setting saved here and one saved via an
    AI client editing it through MCP are the same setting, never two
    independent copies, and a run triggered from either surface sends
    exactly the same data the same way.
    """

    def __init__(self, case_dir: str, platform: str, reports: list,
                parent=None):
        """*reports* is [(script_name, display_label), ...] for every
        report that's actually been run in this case — built by the caller
        (ArtifactViewerMixin._open_ai_summary_dialog) the same way
        _refresh_artifact_tab already enumerates completed parsers, so
        this dialog never needs its own copy of that logic."""
        super().__init__(parent)
        self.setWindowTitle("AI Summary")
        self._case_dir = case_dir
        self._platform = platform
        self._worker = None
        self._model_worker = None
        self._generating_script_name = None
        self._column_checks: list[tuple[QCheckBox, str]] = []

        outer = QVBoxLayout(self)

        if not reports:
            outer.addWidget(note_label(
                "No artifact reports have been run in this case yet — run a "
                "parser first (see the Apps node), then reopen AI Summary."))
            close_btn = QPushButton("Close")
            close_btn.clicked.connect(self.reject)
            outer.addWidget(close_btn)
            self.setMinimumSize(420, 120)
            return

        # Everything configuration-related lives in ONE scrollable section
        # (report picker, columns, chunking, prompt, connection) — found
        # necessary by direct testing: this dialog has enough content that
        # a fixed dialog height (via setMinimumSize alone, the first cut's
        # approach) squeezed rows below their natural size and made the
        # chunk-size row visually collide with the column checklist above
        # it. Wrapping the config section in a QScrollArea means it simply
        # scrolls instead, regardless of how many columns a report has or
        # how small the dialog gets resized — never another cramped-layout
        # bug of this shape. The action buttons, progress log, and result
        # area stay OUTSIDE the scroll, pinned at the bottom, since those
        # are what an examiner needs visible at a glance once a run starts.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        form_widget = QWidget()
        form = QVBoxLayout(form_widget)

        # ── Report picker ──────────────────────────────────────────────
        report_row = QHBoxLayout()
        report_row.addWidget(QLabel("Report:"))
        self._report_combo = QComboBox()
        for script_name, label in reports:
            self._report_combo.addItem(label, script_name)
        report_row.addWidget(self._report_combo, 1)
        form.addLayout(report_row)

        # ── Columns to send ────────────────────────────────────────────
        # Per-chat mode (2026-10-24): a report declaring chat_groups is
        # summarised one chat at a time, shown in the Text tab when the
        # chat is opened; columns/chunking don't apply there.
        self._chat_mode_note = note_label(
            "This is a messaging report, so it is summarised one chat at a time. "
            "Each summary appears in the bottom Text tab when you open that chat "
            "(or all of them when you open Chat Groups). The model fills in a fixed "
            "checklist (picture requests, meeting or calls, delete/hide/don't tell, "
            "sex/age/money/drugs/threats) with quoted words and message numbers; "
            "the app checks every entry, works out who sent media itself, and adds "
            "its own word scan as a safety net.")
        form.addWidget(self._chat_mode_note)
        self._only_missing_check = QCheckBox(
            "Only chats without an up-to-date summary (skip unchanged chats)")
        self._only_missing_check.setChecked(True)
        form.addWidget(self._only_missing_check)
        self._which_row = QWidget()
        which_lay = QHBoxLayout(self._which_row)
        which_lay.setContentsMargins(0, 0, 0, 0)
        which_lay.addWidget(QLabel("Which chats:"))
        self._which_combo = QComboBox()
        self._which_combo.addItem("Chats with red flags, highest first", "flagged")
        self._which_combo.addItem("Top 10 by red flags", "top10")
        self._which_combo.addItem("All chats", "all")
        self._which_combo.setToolTip(
            "Red-flagged chats first, so the model spends its time where it matters. Chats over "
            "150 messages are summarised around their strongest red-flag session.")
        which_lay.addWidget(self._which_combo, 1)
        form.addWidget(self._which_row)
        self._meaning_row = QWidget()
        meaning_lay = QHBoxLayout(self._meaning_row)
        meaning_lay.setContentsMargins(0, 0, 0, 0)
        meaning_lay.addWidget(QLabel("Embedding model (meaning check):"))
        self._embed_combo = QComboBox()
        self._embed_combo.setEditable(True)
        meaning_lay.addWidget(self._embed_combo, 1)
        self._meaning_btn = QPushButton("Run Meaning Check")
        self._meaning_btn.setToolTip(
            "Turn every message into a meaning vector with the local embedding model, so Red "
            "Flags can also find messages that mean something like known grooming messages in "
            "other words. Each message is only embedded once.")
        self._meaning_btn.clicked.connect(self._on_meaning_check)
        meaning_lay.addWidget(self._meaning_btn)
        form.addWidget(self._meaning_row)

        columns_group = QGroupBox("Columns to send")
        self._columns_group = columns_group
        self._columns_layout = QVBoxLayout(columns_group)
        self._columns_layout.setSpacing(2)
        form.addWidget(columns_group)

        # ── Chunking ───────────────────────────────────────────────────
        chunk_group = QGroupBox("Chunking")
        self._chunk_group = chunk_group
        chunk_group_layout = QVBoxLayout(chunk_group)
        chunk_row = QHBoxLayout()
        chunk_row.addWidget(QLabel("Rows per chunk (max):"))
        self._chunk_size_spin = QSpinBox()
        self._chunk_size_spin.setRange(1, 1000)
        chunk_row.addWidget(self._chunk_size_spin)
        chunk_row.addSpacing(20)
        chunk_row.addWidget(QLabel("New chunk after a gap of (minutes):"))
        self._max_gap_spin = QDoubleSpinBox()
        self._max_gap_spin.setRange(0.5, 100000)
        self._max_gap_spin.setDecimals(1)
        chunk_row.addWidget(self._max_gap_spin)
        chunk_row.addStretch()
        chunk_group_layout.addLayout(chunk_row)
        chunk_group_layout.addWidget(note_label(
            "Rows are grouped into chunks along natural time gaps in the "
            "data, not fixed counts — a chunk only splits mid-session if it "
            "also hits the row cap above. Each chunk gets its own LLM call; "
            "more than one chunk is then combined into a final narrative."))
        form.addWidget(chunk_group)

        # ── Prompt ─────────────────────────────────────────────────────
        prompt_group = QGroupBox("Prompt template (must contain {data})")
        prompt_group_layout = QVBoxLayout(prompt_group)
        self._prompt_edit = QPlainTextEdit()
        self._prompt_edit.setFixedHeight(140)
        prompt_group_layout.addWidget(self._prompt_edit)
        self._prompt_error = error_label()
        prompt_group_layout.addWidget(self._prompt_error)
        form.addWidget(prompt_group)

        # ── Connection ─────────────────────────────────────────────────
        conn_group = QGroupBox("Local LLM connection")
        conn_group_layout = QVBoxLayout(conn_group)
        conn_row = QHBoxLayout()
        conn_row.addWidget(QLabel("Endpoint:"))
        self._endpoint_edit = QLineEdit()
        conn_row.addWidget(self._endpoint_edit, 1)
        conn_group_layout.addLayout(conn_row)

        key_row = QHBoxLayout()
        key_row.addWidget(QLabel("API key:"))
        self._api_key_edit = QLineEdit()
        self._api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        key_row.addWidget(self._api_key_edit, 1)
        conn_group_layout.addLayout(key_row)

        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("Model:"))
        self._model_combo = QComboBox()
        self._model_combo.setEditable(True)
        model_row.addWidget(self._model_combo, 1)
        self._refresh_models_btn = QPushButton("Refresh Models")
        self._refresh_models_btn.clicked.connect(self._on_refresh_models)
        model_row.addWidget(self._refresh_models_btn)
        conn_group_layout.addLayout(model_row)

        self._connection_status = note_label("")
        conn_group_layout.addWidget(self._connection_status)
        form.addWidget(conn_group)

        form.addStretch()
        scroll.setWidget(form_widget)
        outer.addWidget(scroll, 1)

        # ── Action buttons (pinned, not scrolled) ─────────────────────
        btn_row = QHBoxLayout()
        self._save_btn = QPushButton("Save Settings")
        self._save_btn.clicked.connect(self._on_save_settings)
        self._generate_btn = QPushButton("Generate Summary")
        self._generate_btn.clicked.connect(self._on_generate)
        self._stop_btn = QPushButton("Stop")
        self._stop_btn.setToolTip("Stop after the chat being summarised now; finished ones are kept")
        self._stop_btn.clicked.connect(self._on_stop)
        self._stop_btn.setVisible(False)
        self._close_btn = QPushButton("Close")
        self._close_btn.clicked.connect(self.reject)
        btn_row.addWidget(self._save_btn)
        btn_row.addStretch()
        btn_row.addWidget(self._generate_btn)
        btn_row.addWidget(self._stop_btn)
        btn_row.addWidget(self._close_btn)
        outer.addLayout(btn_row)

        # ── Log (pinned) — a lightweight sense of what's being sent/
        # returned call-by-call, fed by AISummaryWorker's progress signal
        # (itself fed by ai_summary.run_summary's own progress callback).
        # Deliberately just short status lines, never the actual chunk
        # text/prompt content — see the "not too much data" ask this was
        # built for. ──────────────────────────────────────────────────
        log_group = QGroupBox("Log")
        log_group_layout = QVBoxLayout(log_group)
        self._log_edit = QPlainTextEdit()
        self._log_edit.setReadOnly(True)
        self._log_edit.setFixedHeight(90)
        self._log_edit.setFont(QFont("Courier", 10))
        log_group_layout.addWidget(self._log_edit)
        outer.addWidget(log_group)

        # ── Result (pinned) ────────────────────────────────────────────
        result_group = QGroupBox("Result")
        result_group_layout = QVBoxLayout(result_group)
        self._status_label = note_label("Ready.")
        result_group_layout.addWidget(self._status_label)
        self._output_edit = QPlainTextEdit()
        self._output_edit.setReadOnly(True)
        result_group_layout.addWidget(self._output_edit, 1)

        self._show_chunks_check = QCheckBox("Show per-chunk detail")
        self._show_chunks_check.toggled.connect(self._on_toggle_chunk_detail)
        result_group_layout.addWidget(self._show_chunks_check)
        self._chunk_detail_edit = QPlainTextEdit()
        self._chunk_detail_edit.setReadOnly(True)
        self._chunk_detail_edit.setFixedHeight(140)
        self._chunk_detail_edit.setVisible(False)
        result_group_layout.addWidget(self._chunk_detail_edit)
        outer.addWidget(result_group, 1)

        # A true floor (the dialog can be resized smaller and the scroll
        # area absorbs it) plus an explicit initial size that actually
        # fits the content — NOT relying on Qt's sizeHint-on-first-show,
        # since setMinimumSize below would itself pre-empt that (the exact
        # bug this whole restructure fixes; see the scroll-area comment
        # above). resize() after setMinimumSize wins since it's above the
        # floor either way.
        self.setMinimumSize(560, 480)
        self.resize(720, 860)

        self._report_combo.currentIndexChanged.connect(self._on_report_changed)
        self._on_report_changed()

    # ── Helpers ────────────────────────────────────────────────────────

    def _current_script_name(self):
        return self._report_combo.currentData()

    def _is_chat_report(self, script_name) -> bool:
        from artifact_runner import list_artifacts
        mod = {sn: m for sn, m in list_artifacts(self._platform)}.get(script_name)
        return bool(getattr(mod, 'chat_groups', None))

    def _rebuild_column_checks(self, all_columns: list, selected: set) -> None:
        while self._columns_layout.count():
            item = self._columns_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._column_checks = []
        for col in all_columns:
            cb = QCheckBox(col)
            cb.setChecked(col in selected)
            self._columns_layout.addWidget(cb)
            self._column_checks.append((cb, col))
        self._columns_layout.addStretch()

    def _collect_selected_columns(self) -> list:
        return [col for cb, col in self._column_checks if cb.isChecked()]

    def _validate_prompt(self) -> bool:
        if "{data}" not in self._prompt_edit.toPlainText():
            self._prompt_error.setText(
                "Prompt must contain a {data} placeholder — nothing would be sent otherwise.")
            return False
        self._prompt_error.setText("")
        return True

    # ── Slots ──────────────────────────────────────────────────────────

    def _on_report_changed(self, *_args) -> None:
        import ai_summary
        import ai_summary_store
        script_name = self._current_script_name()
        if not script_name:
            return
        settings = ai_summary.get_settings(self._case_dir, script_name)
        self._rebuild_column_checks(settings["all_columns"], set(settings["columns"]))
        self._chunk_size_spin.setValue(settings["chunk_size"])
        self._max_gap_spin.setValue(settings["max_gap_minutes"])
        self._chat_mode = self._is_chat_report(script_name)
        for w in (self._columns_group, self._chunk_group):
            w.setVisible(not self._chat_mode)
        for w in (self._chat_mode_note, self._only_missing_check, self._meaning_row, self._which_row):
            w.setVisible(self._chat_mode)
        if self._chat_mode and not self._embed_combo.currentText():
            self._embed_combo.addItem(ai_summary_store.get_embedding_model())
        self._show_chunks_check.setVisible(not self._chat_mode)
        if self._chat_mode:
            self._show_chunks_check.setChecked(False)
        self._generate_btn.setText("Summarise Chats" if self._chat_mode else "Generate Summary")
        self._prompt_edit.setPlainText(ai_summary_store.get_chat_prompt(script_name)
                                       if self._chat_mode else settings["prompt"])
        self._prompt_error.setText("")

        conn = ai_summary_store.get_connection()
        self._endpoint_edit.setText(conn["endpoint"])
        self._api_key_edit.setText(conn["api_key"])
        self._model_combo.clear()
        if conn["model"]:
            self._model_combo.addItem(conn["model"])
        self._model_combo.setCurrentText(conn["model"])

        self._output_edit.clear()
        self._chunk_detail_edit.clear()
        self._log_edit.clear()
        self._status_label.setText(
            "Ready." if settings["all_columns"] else
            "This report has no columns yet — has it been run in this case?")

    def _on_save_settings(self) -> bool:
        import ai_summary_store
        if not self._validate_prompt():
            return False
        if getattr(self, '_chat_mode', False):
            ai_summary_store.set_chat_prompt(self._current_script_name(),
                                             self._prompt_edit.toPlainText())
            ai_summary_store.set_connection(
                endpoint=self._endpoint_edit.text().strip(),
                api_key=self._api_key_edit.text(),
                model=self._model_combo.currentText().strip(),
            )
            self._status_label.setText("Settings saved.")
            return True
        columns = self._collect_selected_columns()
        if not columns:
            self._prompt_error.setText("Select at least one column to send.")
            return False
        ai_summary_store.set_report_settings(
            self._current_script_name(),
            columns=columns,
            chunk_size=self._chunk_size_spin.value(),
            max_gap_minutes=self._max_gap_spin.value(),
            prompt=self._prompt_edit.toPlainText(),
        )
        ai_summary_store.set_connection(
            endpoint=self._endpoint_edit.text().strip(),
            api_key=self._api_key_edit.text(),
            model=self._model_combo.currentText().strip(),
        )
        self._status_label.setText("Settings saved.")
        return True

    def _on_refresh_models(self) -> None:
        endpoint = self._endpoint_edit.text().strip()
        if not endpoint:
            self._connection_status.setText("Enter an endpoint first.")
            return
        # *endpoint* is the full chat-completions URL; the models list
        # lives at the API root instead (see local_llm.list_models).
        base = endpoint
        if base.endswith("/chat/completions"):
            base = base[: -len("/chat/completions")]
        self._refresh_models_btn.setEnabled(False)
        self._connection_status.setText("Checking…")
        self._model_worker = ModelListWorker(base, self._api_key_edit.text())
        self._model_worker.done.connect(self._on_models_listed)
        self._model_worker.start()

    def _on_models_listed(self, result: dict) -> None:
        self._refresh_models_btn.setEnabled(True)
        if "error" in result:
            self._connection_status.setText(f"Could not reach server: {result['error']}")
            return
        models = result.get("models", [])
        embed_models = [m for m in models if "embed" in m.lower()]
        if embed_models:
            cur_embed = self._embed_combo.currentText()
            self._embed_combo.clear()
            self._embed_combo.addItems(embed_models)
            if cur_embed:
                self._embed_combo.setCurrentText(cur_embed)
        models = [m for m in models if "embed" not in m.lower()] or models
        current = self._model_combo.currentText()
        self._model_combo.clear()
        self._model_combo.addItems(models)
        if current and current not in models:
            self._model_combo.addItem(current)
        self._model_combo.setCurrentText(current)
        self._connection_status.setText(
            f"{len(models)} model(s) found." if models else
            "Connected, but no models are currently loaded.")

    def _on_generate(self) -> None:
        if not self._on_save_settings():
            return
        if getattr(self, '_chat_mode', False):
            self._on_generate_chats()
            return
        script_name = self._current_script_name()
        self._generating_script_name = script_name
        for w in (self._generate_btn, self._save_btn, self._report_combo, self._close_btn):
            w.setEnabled(False)
        self._output_edit.clear()
        self._chunk_detail_edit.clear()
        self._log_edit.clear()
        self._status_label.setText(
            "Running — one LLM call per time-gap chunk, then a combine pass. "
            "Can take from under a minute to several minutes depending on how "
            "fragmented the data is.")

        self._worker = AISummaryWorker(self._case_dir, script_name, self._platform)
        self._worker.progress.connect(self._log_edit.appendPlainText)
        self._worker.done.connect(self._on_generate_done)
        self._worker.start()

    def _on_generate_done(self, result: dict) -> None:
        for w in (self._generate_btn, self._save_btn, self._report_combo, self._close_btn):
            w.setEnabled(True)

        if "error" in result:
            self._status_label.setText(f"Error: {result['error']}")
            completed = result.get("completed_chunks")
            if completed:
                self._output_edit.setPlainText(
                    "(The final combine step failed — showing the per-chunk "
                    "mini-summaries that did complete, so nothing already "
                    "produced is lost.)\n\n" + self._render_chunks(completed))
            return

        self._output_edit.setPlainText(result["text"])
        self._status_label.setText(
            f"Done — {result['chunk_count']} chunk(s), {result['total_rows']} row(s).")
        self._chunk_detail_edit.setPlainText(self._render_chunks(result.get("chunks", [])))

        import ai_summary
        ai_summary.save_summary(self._case_dir, self._generating_script_name, result)

    def _on_generate_chats(self) -> None:
        script_name = self._current_script_name()
        self._generating_script_name = script_name
        for w in (self._generate_btn, self._save_btn, self._report_combo, self._close_btn):
            w.setEnabled(False)
        self._stop_btn.setVisible(True)
        self._stop_btn.setEnabled(True)
        self._output_edit.clear()
        self._log_edit.clear()
        self._status_label.setText("Summarising chats (red-flagged first); each is saved as it finishes.")
        keys, focus = None, None
        parent = self.parent()
        which = self._which_combo.currentData()
        if parent is not None and hasattr(parent, '_art_red_flags'):
            flags = parent._art_red_flags(script_name)
            if parent._art_flags_pending(script_name):
                self._status_label.setText("Red flags for this report are still being worked out "
                                           "in the background; try again in a moment.")
                for w in (self._generate_btn, self._save_btn, self._report_combo, self._close_btn):
                    w.setEnabled(True)
                self._stop_btn.setVisible(False)
                return
            ranked = sorted(flags, key=lambda k: -flags[k].get('score', 0))
            focus = {k: f['session'] for k, f in flags.items() if f.get('session')}
            if which == "flagged":
                keys = [k for k in ranked if flags[k].get('score')]
            elif which == "top10":
                keys = [k for k in ranked if flags[k].get('score')][:10]
            else:
                keys = ranked
            if not keys:
                self._status_label.setText("No chats have red flags with the current keyword "
                                           "lists — choose \"All chats\" to summarise them anyway.")
                for w in (self._generate_btn, self._save_btn, self._report_combo, self._close_btn):
                    w.setEnabled(True)
                self._stop_btn.setVisible(False)
                return
        self._worker = ChatSummaryWorker(self._case_dir, script_name, self._platform,
                                         self._only_missing_check.isChecked(), keys=keys, focus=focus)
        self._worker.progress.connect(self._log_edit.appendPlainText)
        self._worker.done.connect(self._on_chats_done)
        self._worker.start()

    def _on_meaning_check(self) -> None:
        import ai_summary_store
        if not self._on_save_settings():
            return
        model = self._embed_combo.currentText().strip()
        if not model:
            self._status_label.setText("Choose an embedding model (Refresh Models lists them).")
            return
        ai_summary_store.set_embedding_model(model)
        for w in (self._generate_btn, self._save_btn, self._report_combo, self._close_btn,
                  self._meaning_btn):
            w.setEnabled(False)
        self._stop_btn.setVisible(True)
        self._stop_btn.setEnabled(True)
        self._log_edit.clear()
        self._status_label.setText("Meaning check: embedding messages (each only once)…")
        self._worker = MeaningCheckWorker(self._case_dir, self._current_script_name(),
                                          self._platform, model)
        self._worker.progress.connect(self._log_edit.appendPlainText)
        self._worker.done.connect(self._on_meaning_done)
        self._worker.start()

    def _on_meaning_done(self, result: dict) -> None:
        for w in (self._generate_btn, self._save_btn, self._report_combo, self._close_btn,
                  self._meaning_btn):
            w.setEnabled(True)
        self._stop_btn.setVisible(False)
        if "error" in result:
            self._status_label.setText(f"Meaning check failed: {result['error']}")
            return
        self._status_label.setText(
            f"Meaning check done: {result.get('embedded', 0):,} message(s) embedded now, "
            f"{result.get('cached', 0):,} already done. Red Flags now include meaning.")
        parent = self.parent()
        if parent is not None and hasattr(parent, '_art_refresh_chat_summary_text'):
            parent._art_flags_mem = None
            parent._art_refresh_chat_summary_text()

    def _on_stop(self) -> None:
        if self._worker is not None and isinstance(self._worker, (ChatSummaryWorker, MeaningCheckWorker)):
            self._worker.stop()
            self._stop_btn.setEnabled(False)
            self._status_label.setText("Stopping after the current chat…")

    def _on_chats_done(self, result: dict) -> None:
        for w in (self._generate_btn, self._save_btn, self._report_combo, self._close_btn):
            w.setEnabled(True)
        self._stop_btn.setVisible(False)
        if "error" in result:
            self._status_label.setText(f"Error: {result['error']}")
            return
        self._status_label.setText(
            f"{result['done']} chat(s) summarised, {result['skipped']} unchanged, "
            f"{result['failed']} failed, in {result['seconds']:.0f} s"
            + (f" — {result['flagged']} point(s) flagged ⚠" if result['flagged'] else "")
            + ". Open a chat to read its summary in the Text tab.")
        self._output_edit.setPlainText(
            "Summaries are shown in the bottom Text tab: open a chat under Chat Groups, "
            "or the Chat Groups folder for all of them.")
        parent = self.parent()
        if parent is not None and hasattr(parent, '_art_refresh_chat_summary_text'):
            parent._art_refresh_chat_summary_text()

    @staticmethod
    def _render_chunks(chunks: list) -> str:
        return "\n\n".join(
            f"[{c['rows']} rows"
            + (f", {c['time_range']}" if c.get("time_range") else "")
            + f"]\n{c['text']}"
            for c in chunks
        )

    def _on_toggle_chunk_detail(self, checked: bool) -> None:
        self._chunk_detail_edit.setVisible(checked)

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            event.ignore()
        else:
            super().closeEvent(event)


# Local copy of ffs-explorer.py's QSettings names (app/ modules never import
# the top-level script; see media_viewer.py's copy).
_SETTINGS_ORG = "KlasScripts"
_SETTINGS_APP = "FFS Explorer"
_SIDEBAR_FOLDED_KEY = 'artifact_sidebar_folded'


class _VerticalTab(QAbstractButton):
    """The folded Device Artifacts sidebar: a full-height strip with »
    at the top and "Device Artifacts" reading down; click to unfold."""

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Show Device Artifacts")

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(fm.height() + 12, fm.horizontalAdvance(self.text()) + 48)

    def minimumSizeHint(self) -> QSize:
        return QSize(self.sizeHint().width(), 40)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        pal = self.palette()
        bg = pal.color(pal.ColorRole.Midlight if self.underMouse() else pal.ColorRole.Button)
        p.fillRect(self.rect(), bg)
        p.setPen(pal.color(pal.ColorRole.Mid))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.setPen(pal.color(pal.ColorRole.ButtonText))
        p.drawText(0, 6, self.width(), 20, Qt.AlignmentFlag.AlignCenter, "»")
        p.translate(self.width(), 0)
        p.rotate(90)      # text runs top to bottom, like a book spine
        p.drawText(32, 0, self.height() - 40, self.width(),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.text())
        p.end()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class ArtifactViewerMixin:
    """Mixin providing the Artifact Viewer tab and runner dialog for FastZipBrowser."""

    def _setup_artifact_tab(self) -> QWidget:
        """Build the Artifact Viewer tab — own tree on the left, content on the right."""
        self._art_tree_model = QStandardItemModel()
        self._art_tree_model.setHorizontalHeaderLabels(["Device Artifacts"])

        self._art_tree_view = QTreeView()
        self._art_tree_view.setModel(self._art_tree_model)
        self._art_tree_view.setEditTriggers(QTreeView.EditTrigger.NoEditTriggers)
        self._art_tree_view.setSelectionBehavior(QTreeView.SelectionBehavior.SelectRows)
        # Its title sits in the fold-away row above it (see
        # _build_art_sidebar), so the tree's own header is hidden.
        self._art_tree_view.setHeaderHidden(True)
        self._art_tree_view.clicked.connect(self._on_art_tree_clicked)

        # ── Right side: stacked widget ────────────────────────────────────────
        self._art_placeholder = QLabel("Select a Report or Script from the tree.")
        self._art_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._art_placeholder.setStyleSheet("color: grey; font-style: italic;")

        # Report page — filter bar + virtual table view
        report_page = QWidget()
        report_layout = QVBoxLayout(report_page)
        report_layout.setContentsMargins(0, 0, 0, 0)
        report_layout.setSpacing(4)

        # Top row: row-count label far LEFT, Columns controls far RIGHT —
        # same left/right split as ffs-explorer.py's own File Browser
        # sel_bar (table_status_label ... stretch ... columns_btn), its
        # own row ABOVE the filter row (not beside it). "All"/"Core" sit
        # as their own quick-access buttons next to "Columns…" so the
        # examiner can jump straight to either without opening the
        # dialog — "Columns…" itself still opens the full dialog (see
        # _show_art_columns_dialog) for individual toggles/reordering/
        # "None". Not Apps-only — meaningful for every real per-parser
        # report — so all three start hidden and _setup_report_filter_ui
        # shows/hides them per call depending on whether a real
        # script_name was given (Exported Files/Apps pass none and get
        # them hidden, same pattern Category/Date use, just inverted). A
        # parser opts "Core" in (both here and in the dialog) via a
        # module-level core_fields list (see WRITING_ARTIFACT_PARSERS.md)
        # — absent for a report that declares none, and it's also this
        # project's chosen DEFAULT view for a report the examiner has
        # never customized (see _setup_report_filter_ui) — a report
        # showing every field a parser happens to produce by default is
        # exactly the overwhelm this whole feature exists to avoid.
        self._art_columns_script_name: str | None = None
        self._art_columns_all: list = []
        self._art_columns_core: list = []
        # Wraps, and an explicit minimum width of 1 stops its text setting
        # the window's width: a one-line label is at least as wide as its
        # text, and Qt grows the whole window to fit it (and never shrinks
        # it back). Found 2026-10-24: the Chat Groups summary line pushed
        # the window to 2,179 px on a 1,710 px screen, dropping it out of
        # full screen and off the left edge.
        self._art_row_label = QLabel()
        self._art_row_label.setWordWrap(True)
        self._art_row_label.setMinimumWidth(1)
        report_columns_row = QHBoxLayout()
        report_columns_row.addWidget(self._art_row_label, 1)
        report_columns_row.addStretch()
        self._art_columns_all_btn = QPushButton("All")
        self._art_columns_all_btn.clicked.connect(
            lambda: self._set_art_visible_columns(self._art_columns_all))
        self._art_columns_all_btn.setVisible(False)
        report_columns_row.addWidget(self._art_columns_all_btn)
        self._art_columns_core_btn = QPushButton("Core")
        self._art_columns_core_btn.clicked.connect(
            lambda: self._set_art_visible_columns(self._art_columns_core))
        self._art_columns_core_btn.setVisible(False)
        report_columns_row.addWidget(self._art_columns_core_btn)
        self._art_columns_filter_btn = QPushButton("Columns…")
        self._art_columns_filter_btn.setToolTip(
            "Show, hide, or reorder this report's columns.")
        self._art_columns_filter_btn.clicked.connect(self._show_art_columns_dialog)
        self._art_columns_filter_btn.setVisible(False)
        report_columns_row.addWidget(self._art_columns_filter_btn)
        report_layout.addLayout(report_columns_row)

        report_filter_row = QHBoxLayout()
        self._art_filter_input = QLineEdit()
        self._art_filter_input.setPlaceholderText("Filter…")
        self._art_filter_input.returnPressed.connect(self._apply_art_filter)
        self._art_filter_col = QComboBox()
        self._art_filter_col.addItem("All Columns")
        self._art_filter_col.currentIndexChanged.connect(self._apply_art_filter)
        self._art_filter_btn = QPushButton("Filter")
        self._art_filter_btn.setFixedWidth(60)
        self._art_filter_btn.clicked.connect(self._apply_art_filter)
        report_filter_row.addWidget(QLabel("Filter:"))
        report_filter_row.addWidget(self._art_filter_input, 1)
        report_filter_row.addWidget(self._art_filter_col)
        report_filter_row.addWidget(self._art_filter_btn)
        # Only meaningful for a report declaring recoverable_tables (see
        # _setup_report_filter_ui, which shows/hides and resets this per
        # load) -- filters OUT rows whose own source label carries the
        # confidence-gate's "(likely false positive" suffix (see
        # sqlite_carve.py's notnull_violations/timestamp_issues). Checked
        # by default per direct instruction ("no value in having them
        # reported"), but this is a FILTER, not a delete: total_rows
        # still counts them (see _apply_art_filter/_art_row_label), so
        # unchecking it always brings them straight back -- nothing is
        # ever silently gone the way an actual row deletion would be,
        # which this project's standing rule treats as a real problem for
        # a forensic tool (see CLAUDE.md's app_intelligence.py escalation
        # precedent).
        self._art_hide_lowconf_checkbox = QCheckBox("Hide likely false positives")
        self._art_hide_lowconf_checkbox.setChecked(True)
        self._art_hide_lowconf_checkbox.toggled.connect(self._apply_art_filter)
        self._art_hide_lowconf_checkbox.setVisible(False)
        report_filter_row.addWidget(self._art_hide_lowconf_checkbox)

        report_layout.addLayout(report_filter_row)

        self._art_table_model   = ArtifactTableModel()
        self._art_table_model.sort_busy.connect(self._art_on_sort_busy)
        self._art_active_filter = ''
        self._art_filter_worker: ArtifactFilterWorker | None = None

        self._art_report_view = QTableView()
        self._art_report_view.setModel(self._art_table_model)
        self._art_report_view.setSortingEnabled(True)
        self._art_report_view.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self._art_report_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self._art_report_view.setAlternatingRowColors(True)
        self._art_report_view.setWordWrap(True)
        self._art_report_view.horizontalHeader().setStretchLastSection(True)
        self._art_report_view.verticalHeader().hide()
        self._art_report_view.verticalHeader().setDefaultSectionSize(80)
        self._art_highlight_delegate = HighlightDelegate(
            lambda: self._art_active_filter)
        self._art_report_view.setItemDelegate(self._art_highlight_delegate)
        self._art_media_delegate = MediaThumbnailDelegate(self._art_report_view)
        self._art_media_thumb_worker = None
        self._art_hex_active = False
        self._art_current_mod = None
        self._art_current_script: str | None = None
        self._art_current_platform: str | None = None
        self._art_current_record_sources: list = []
        # {source_value: entry_label} -- the examiner's last manually-picked
        # record_source entry for a given row `source` (e.g. "Chrome
        # History"), sticky across every OTHER row sharing that same
        # source until the report itself reloads (_art_show_report /
        # _refresh_artifact_tab reset this) -- see _art_load_record_hex.
        self._art_record_source_sticky: dict = {}
        self._art_update_worker = None
        self._art_report_view.doubleClicked.connect(self._on_art_report_double_clicked)
        self._art_report_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._art_report_view.customContextMenuRequested.connect(self._on_art_report_context_menu)
        self._art_report_view.selectionModel().currentRowChanged.connect(
            self._on_art_report_row_selected)

        # Parser-version banner (see parser_versions.py / Conventions):
        # non-blocking notice, shown only when the current report was
        # produced by an older version of its parser than what's on disk
        # now. Hidden by default — _art_show_report toggles it per report.
        self._art_version_banner = QWidget()
        self._art_version_banner.setStyleSheet(
            f"background: #fdf3d9; border: 1px solid {WARNING_COLOR}; "
            "border-radius: 4px;")
        _vb_layout = QHBoxLayout(self._art_version_banner)
        _vb_layout.setContentsMargins(10, 6, 10, 6)
        self._art_version_banner_label = QLabel()
        self._art_version_banner_label.setWordWrap(True)
        self._art_version_banner_label.setStyleSheet(f"color: {WARNING_COLOR};")
        self._art_version_update_btn = QPushButton("Update")
        self._art_version_update_btn.setFixedWidth(80)
        self._art_version_update_btn.clicked.connect(self._on_art_update_parser_version)
        _vb_layout.addWidget(self._art_version_banner_label, 1)
        _vb_layout.addWidget(self._art_version_update_btn)
        self._art_version_banner.setVisible(False)
        report_layout.addWidget(self._art_version_banner)

        # A main report holds live rows only; this names its deleted-records
        # report (deleted_of, ASSUMPTIONS.md A-95) and opens it.
        self._art_deleted_link = QLabel()
        self._art_deleted_link.setTextFormat(Qt.TextFormat.RichText)
        self._art_deleted_link.linkActivated.connect(self._art_open_deleted_report)
        self._art_deleted_link.setVisible(False)
        report_layout.addWidget(self._art_deleted_link)

        report_layout.addWidget(self._art_report_view)

        # Script page — read-only monospace text editor
        self._art_script_view = QPlainTextEdit()
        self._art_script_view.setReadOnly(True)
        self._art_script_view.setFont(QFont("Courier", 11))

        # Notes/Warning page — a script's own `description` (where this data
        # comes from, and any known reliability caveats), moved out of the
        # report view (it was pushing the table down, sometimes off-screen,
        # for scripts with long descriptions) into its own tree entry.
        # `warning` (optional, module-level, separate from `description`) is
        # styled red when a module sets one — reserved for something the
        # examiner must read before trusting the report, not routine notes.
        self._art_notes_label = QLabel()
        self._art_notes_label.setWordWrap(True)
        self._art_notes_label.setTextFormat(Qt.TextFormat.RichText)
        self._art_notes_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._art_notes_label.setStyleSheet(
            "background: palette(base); border: 1px solid palette(mid); "
            "border-radius: 4px; padding: 10px 12px;")
        _notes_scroll = QScrollArea()
        _notes_scroll.setWidgetResizable(True)
        _notes_scroll.setWidget(self._art_notes_label)
        _notes_scroll.setStyleSheet("QScrollArea { border: none; }")
        # A parser's own notes page (artifacts/<platform>/<script>.notes.md,
        # owner request 2026-10-24): a readable write-up with a "what could
        # catch you out" table, a section per risk and a Validation part —
        # rendered here instead of the plain description when it exists.
        self._art_notes_browser = QTextBrowser()
        self._art_notes_browser.setOpenExternalLinks(True)
        self._art_notes_browser.setOpenLinks(True)
        self._art_notes_browser.document().setDocumentMargin(18)
        _notes_page = QWidget()
        _notes_layout = QVBoxLayout(_notes_page)
        _notes_layout.setContentsMargins(0, 0, 0, 0)
        _notes_layout.addWidget(_notes_scroll)
        _notes_layout.addWidget(self._art_notes_browser)
        self._art_notes_browser.setVisible(False)
        self._art_notes_scroll = _notes_scroll

        # Validation page — diffs this parser's current schema/folder
        # structure against a recorded GTD baseline (see
        # validation_store.py / parser_validation.py), or offers to record
        # one. Plain monospace text (like the Script page) rather than rich
        # text: this is a structured diff report, not prose.
        validation_page = QWidget()
        validation_layout = QVBoxLayout(validation_page)
        validation_layout.setContentsMargins(4, 4, 4, 4)
        self._art_validation_record_btn = QPushButton("Record This Case as Validation Baseline")
        self._art_validation_record_btn.clicked.connect(self._on_art_record_validation_baseline)
        validation_layout.addWidget(self._art_validation_record_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self._art_validation_view = QPlainTextEdit()
        self._art_validation_view.setReadOnly(True)
        self._art_validation_view.setFont(QFont("Courier", 11))
        validation_layout.addWidget(self._art_validation_view)
        self._art_validation_script_name = None

        # AI Summary group-root page — an app_group's designated overview
        # member can opt in to showing its persisted AI Summary here
        # (rendered as markdown/rich text) instead of a raw stats report;
        # see artifacts/android/chrome_web_history.py's group_overview_mode
        # and _art_show_ai_summary_panel below. Read-only display only —
        # nothing on this page ever calls the LLM itself, that only
        # happens through the AI Summary dialog (_open_ai_summary_dialog)
        # or the MCP run_ai_summary tool, both of which persist their
        # result the same way (ai_summary.save_summary) so either surface
        # generating a summary makes it show up here.
        ai_summary_page = QWidget()
        ai_summary_page_layout = QVBoxLayout(ai_summary_page)
        ai_summary_page_layout.setContentsMargins(4, 4, 4, 4)
        self._art_ai_summary_label = note_label("")
        ai_summary_page_layout.addWidget(self._art_ai_summary_label)
        self._art_ai_summary_view = QTextBrowser()
        self._art_ai_summary_view.setOpenExternalLinks(False)
        ai_summary_page_layout.addWidget(self._art_ai_summary_view)

        # Document page — a report declaring view_mode = "document" (e.g.
        # artifacts/ios|android/device_info.py) renders as prose/markdown
        # here instead of the normal table, via the SAME QTextBrowser
        # widget the AI Summary page above already uses — this page is
        # deliberately a separate, generic instance rather than reusing
        # ai_summary_page itself, since that one is specifically tied to
        # ai_summary.py's own generated-at/chunk-count label and the
        # group_overview_mode dispatch, neither of which applies here.
        # Storage stays completely unchanged: the module's run() still
        # returns list[dict] like every other parser (one row, one
        # "document_markdown" column) via the normal write_artifact_results
        # path — only the RENDER branch differs (_art_show_report checks
        # view_mode before deciding table vs. this page).
        document_page = QWidget()
        document_page_layout = QVBoxLayout(document_page)
        document_page_layout.setContentsMargins(4, 4, 4, 4)
        self._art_document_view = QTextBrowser()
        self._art_document_view.setOpenExternalLinks(False)
        document_page_layout.addWidget(self._art_document_view)

        self._art_stack = QStackedWidget()
        self._art_stack.addWidget(self._art_placeholder)  # 0
        self._art_stack.addWidget(report_page)             # 1
        self._art_stack.addWidget(self._art_script_view)  # 2
        self._art_stack.addWidget(_notes_page)             # 3
        self._art_stack.addWidget(validation_page)          # 4
        self._art_stack.addWidget(ai_summary_page)          # 5
        self._art_stack.addWidget(document_page)            # 6

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_art_sidebar())
        splitter.addWidget(self._art_stack)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setCollapsible(0, False)
        self._art_splitter = splitter
        try:
            folded = QSettings(_SETTINGS_ORG, _SETTINGS_APP).value(
                _SIDEBAR_FOLDED_KEY, False, type=bool)
        except Exception:
            folded = False
        self._set_art_sidebar_folded(bool(folded), save=False)

        tab = QWidget()
        QHBoxLayout(tab).addWidget(splitter)
        tab.layout().setContentsMargins(4, 4, 4, 4)
        return tab

    def _build_art_sidebar(self) -> QWidget:
        """The Device Artifacts list, foldable to a thin vertical strip to
        give the report the width (owner request 2026-10-24). Open: a title
        row with a « button above the tree. Folded: _VerticalTab only."""
        self._art_sidebar_open = QWidget()
        open_layout = QVBoxLayout(self._art_sidebar_open)
        open_layout.setContentsMargins(0, 0, 0, 0)
        open_layout.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(4, 0, 0, 0)
        title_row.addWidget(QLabel("<b>Device Artifacts</b>"))
        title_row.addStretch()
        fold_btn = QToolButton()
        fold_btn.setText("«")
        fold_btn.setAutoRaise(True)
        fold_btn.setToolTip("Fold away Device Artifacts to give the report more room")
        fold_btn.clicked.connect(lambda: self._set_art_sidebar_folded(True))
        title_row.addWidget(fold_btn)
        open_layout.addLayout(title_row)
        open_layout.addWidget(self._art_tree_view)

        self._art_sidebar_strip = _VerticalTab("Device Artifacts")
        self._art_sidebar_strip.clicked.connect(lambda: self._set_art_sidebar_folded(False))

        sidebar = QWidget()
        lay = QHBoxLayout(sidebar)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._art_sidebar_open)
        lay.addWidget(self._art_sidebar_strip)
        self._art_sidebar = sidebar
        self._art_sidebar_width = 240
        return sidebar

    def _set_art_sidebar_folded(self, folded: bool, save: bool = True) -> None:
        """Fold or unfold the Device Artifacts sidebar; remembered across
        sessions. The open width the examiner dragged to is kept."""
        splitter = self._art_splitter
        sizes = splitter.sizes()
        if folded and self._art_sidebar_open.isVisible() and sizes[0] > 0:
            self._art_sidebar_width = sizes[0]
        self._art_sidebar_open.setVisible(not folded)
        self._art_sidebar_strip.setVisible(folded)
        if folded:
            w = self._art_sidebar_strip.sizeHint().width()
            self._art_sidebar.setMinimumWidth(w)
            self._art_sidebar.setMaximumWidth(w)
        else:
            w = self._art_sidebar_width
            self._art_sidebar.setMinimumWidth(200)
            self._art_sidebar.setMaximumWidth(320)
        total = sum(sizes)
        if total > 0:
            splitter.setSizes([w, max(total - w, 1)])
        if save:
            try:
                QSettings(_SETTINGS_ORG, _SETTINGS_APP).setValue(_SIDEBAR_FOLDED_KEY, folded)
            except Exception:
                pass

    def _finish_artifact_hex_wiring(self) -> None:
        """Connect the shared hex panel's Record/Attachment toggle and the
        joined-record source selector (HexViewerMixin._setup_hex_panel) to
        the Artifact Viewer. Must run AFTER _setup_hex_panel exists —
        ffs-explorer.py builds the Artifact Viewer tab before the hex
        panel, so this can't be done inline in _setup_artifact_tab."""
        self._hex_source_btn_group.buttonClicked.connect(self._on_art_hex_source_toggled)
        self._hex_record_source_combo.currentIndexChanged.connect(self._on_art_hex_source_toggled)

    def _on_art_hex_source_toggled(self, *_args) -> None:
        """Re-load hex for whatever row is currently selected under the
        newly-chosen mode/source — so flipping Record/Attachment, or
        picking a different joined-record source, updates the panel
        immediately instead of waiting for the next row click. Takes
        *_args so it can be connected to either buttonClicked (passes the
        button) or currentIndexChanged (passes an int) without a wrapper
        per signal."""
        idx = self._art_report_view.currentIndex()
        if idx.isValid():
            self._on_art_report_row_selected(idx, idx)
        else:
            # No row selected — including a fresh switch into this tab
            # when no report has ever been opened here yet (see "Per-tab
            # state on switching" in CLAUDE.md). Clear directly (not via
            # _clear_art_hex, whose _art_hex_active guard would wrongly
            # no-op here if the panel is currently showing some OTHER
            # tab's content) rather than leaving that content showing
            # under this one.
            self._clear_hex_preview()
            self._art_hex_active = False

    def _refresh_artifact_tab(self):
        """Rebuild the artifact tree from completed parsers in the case DB."""
        if not hasattr(self, '_art_tree_model'):
            return
        from artifact_db import list_completed_artifacts
        from artifact_runner import list_artifacts

        self._cancel_art_filter_worker()
        self._retire_art_media_worker()
        self._retire_art_webpage_worker()
        dialog = getattr(self, '_art_media_dialog', None)
        if dialog is not None:
            dialog.close()   # _on_art_media_dialog_closed clears the reference
        self._clear_art_hex()
        self._art_current_mod = None
        self._art_current_record_sources = []
        self._art_record_source_sticky = {}
        self._hex_record_source_combo.setVisible(False)
        self._art_tree_model.clear()
        self._art_tree_model.setHorizontalHeaderLabels(["Device Artifacts"])
        self._art_table_model.clear()   # closes any open SQLite connection
        self._art_active_filter = ''
        self._art_stack.setCurrentIndex(0)

        # Reports may have changed: the Timeline rebuilds when next shown.
        if hasattr(self, '_refresh_timeline_tab'):
            self._refresh_timeline_tab()
        if not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as case_conn:
                completed = list_completed_artifacts(case_conn)
        except Exception:
            return

        platform = 'android' if self._is_android_archive() else 'ios'
        modules  = {sn: mod for sn, mod in list_artifacts(platform)}

        def _item(text, role_val=None):
            it = QStandardItem(text)
            it.setEditable(False)
            it.setCheckable(False)
            if role_val is not None:
                it.setData(role_val, Qt.ItemDataRole.UserRole)
            return it

        # No fixed "Apps" wrapping node any more (removed 2026-09-15, per
        # direct user request — the per-app inventory that used to live
        # there is now a normal parser script, artifacts/ios|android/
        # app_report.py, run manually from the "Run Artifact Parsers"
        # dialog like every other report, not auto-populated at case
        # load). Standalone reports and app-grouped reports below both
        # append directly to the tree root instead of to that former
        # parent — per-app GROUPING itself (app_group_label, e.g. every
        # Chrome sub-report nesting under one "Chrome" node) is unchanged.
        if not completed:
            no_parsers = _item("No parsers run yet — see Tools ▸ Run Artifact Parsers")
            no_parsers.setEnabled(False)
            self._art_tree_model.invisibleRootItem().appendRow(no_parsers)

        def _build_report_item(script_name):
            mod   = modules.get(script_name)
            label = getattr(mod, 'name', script_name) if mod else script_name
            group = _item(label, _ART_GROUP + script_name)
            group.setFont(QFont("Arial", weight=QFont.Weight.Bold))
            # No separate "Report" child — clicking the app-name group item
            # itself shows the report now (see _on_art_tree_clicked). The
            # rest stay as children, collapsed by default (see expand()
            # call below) rather than always sprawled open.
            group.appendRow(_item("Report Notes/Warning", _ART_NOTES + script_name))
            group.appendRow(_item("Script",         _ART_SCRIPT + script_name))
            group.appendRow(_item("Source in ZIP",  _ART_SOURCE + script_name))
            group.appendRow(_item("Exported Files", _ART_FILES  + script_name))
            group.appendRow(_item("Validation",     _ART_VALIDATION + script_name))
            decl = getattr(mod, 'chat_groups', None) if mod else None
            if decl:
                # From the index saved with the report (report_extras), never
                # the summary itself: building it here froze case open 17 s
                # for 500,000 messages (2026-11-21). A report made before the
                # index was saved gets its folder when the background build
                # ends (_art_extras_done).
                index = self._art_extra(script_name, 'chat_index', mod)
                if index:
                    group.insertRow(0, [_art_chat_folder(script_name, decl, index)])
            return group

        # A parser opts into a shared parent tree node (instead of sitting
        # flat under Apps like every other report) by declaring a module-
        # level `app_group_label` string — reports sharing the same label
        # nest under one bold node named after it. Optional per-member
        # `is_group_overview = True` picks which single report the PARENT
        # node itself shows when clicked (see _ART_APP_GROUP dispatch);
        # optional `group_sort_key` (int, default 100) orders members
        # within the group — the overview member always sorts first
        # regardless, since it's the one thing worth seeing before anything
        # else in that family. A label with no member run yet never
        # appears — this only groups reports that actually completed.
        # Category → App → Report (artifact_categories.py), the same
        # arrangement as Run Artifact Parsers. An app node only for an app
        # with more than one report; its overview member (is_group_overview)
        # is what clicking the app shows. Only reports that completed.
        root = self._art_tree_model.invisibleRootItem()
        bold = QFont("Arial", weight=QFont.Weight.Bold)
        for cat, apps in artifact_categories.arrange(
                platform, [(sn, modules.get(sn)) for sn in completed]):
            n = sum(len(members) for _app, members in apps)
            cat_item = _item(f"{cat}  ({n})")
            cat_item.setFont(bold)
            for app, members in apps:
                if app:
                    overview = next((sn for sn, m in members
                                     if getattr(m, 'is_group_overview', False)), members[0][0])
                    app_item = _item(app, _ART_APP_GROUP + overview)
                    app_item.setFont(bold)
                    for script_name, _m in members:
                        app_item.appendRow(_build_report_item(script_name))
                    cat_item.appendRow(app_item)
                else:
                    cat_item.appendRow(_build_report_item(members[0][0]))
            root.appendRow(cat_item)
            self._art_tree_view.setExpanded(self._art_tree_model.indexFromItem(cat_item), True)

        # A second, always-present top-level sibling — clicking it opens
        # AISummaryDialog directly (see _on_art_tree_clicked) rather than
        # showing a page of its own in _art_stack, so it needs no report-
        # notes/script/source/etc. children the way a per-parser group
        # does. Always shown, even with nothing parsed yet — the dialog
        # itself explains when there's nothing to summarize yet.
        ai_summary_item = _item("AI Summary", _ART_AI_SUMMARY)
        ai_summary_item.setFont(QFont("Arial", weight=QFont.Weight.Bold))
        self._art_tree_model.invisibleRootItem().appendRow(ai_summary_item)

        # Deliberately NOT auto-selecting/showing anything here, even
        # though this method also runs after a parser finishes running
        # (parsers_completed -> _refresh_artifact_tab) — forcing a switch
        # on every rebuild would discard whatever report the examiner had
        # open mid-session, exactly the bug this project already fixed
        # once (see the Artifact Viewer per-tab-state note in CLAUDE.md's
        # Conventions section: _on_center_tab_changed used to call this
        # unconditionally and it "discarded whichever report was open").
        # ffs-explorer.py's archive-open completion handler no longer
        # force-selects anything here either (removed 2026-09-15 alongside
        # the former Apps node) — a freshly-loaded case now starts on the
        # blank "Select a Report or Script..." placeholder like it always
        # did before any parser had ever been run, since there's no longer
        # a report that exists unconditionally before the examiner runs
        # something.

    def _art_find_tree_item_by_role(self, role_value: str):
        """Depth-first search of the Artifact tree for the item whose
        Qt.ItemDataRole.UserRole data equals *role_value* exactly (e.g.
        _ART_GROUP + script_name) -- needed because a report's own group
        item can sit either directly at the tree root or nested one level
        deeper inside an app_group parent (see _refresh_artifact_tab), so
        a flat child(0)/child(1) walk isn't enough here."""
        root = self._art_tree_model.invisibleRootItem()
        stack = [root.child(i) for i in range(root.rowCount())]
        while stack:
            it = stack.pop()
            if it is None:
                continue
            if it.data(Qt.ItemDataRole.UserRole) == role_value:
                return it
            stack.extend(it.child(i) for i in range(it.rowCount()))
        return None

    def _art_jump_to_report_row(self, script_name: str, report_rowid) -> None:
        """Switch to the Artifact Viewer tab, open *script_name*'s report,
        and select+scroll to the row whose implicit SQLite rowid is
        *report_rowid* -- the "jump to exact row" fast-follow to the
        v1 "Interpret as SQL Record" feature's 'report' case (TODO.md
        item 1), which previously only named the report and showed that
        row's values inline without navigating there. Shared groundwork
        with item 11 (bookmark row-citation), which needs the identical
        row-select capability.

        A no-op (with a status-bar explanation) if the report no longer
        has that row -- e.g. the parser was re-run since this hit was
        interpreted and the underlying data changed -- rather than
        selecting the wrong row or raising."""
        self.center_tabs.setCurrentIndex(3)
        self._art_show_report(script_name)

        group_item = self._art_find_tree_item_by_role(_ART_GROUP + script_name)
        if group_item is not None:
            self._art_tree_view.setCurrentIndex(
                self._art_tree_model.indexFromItem(group_item))

        # Opening the report starts its default filter in a background
        # ArtifactFilterWorker; when that finishes it resets the table's rows,
        # which wiped a selection made here first (found 2026-10-23: the row
        # was selected, then cleared one event-loop pass later). Select once
        # the filter is done instead.
        if self._art_filter_worker is not None and self._art_filter_worker.isRunning():
            self._art_pending_jump = report_rowid
            return
        self._art_select_report_rowid(report_rowid)

    def _art_select_report_rowid(self, report_rowid) -> None:
        """Select and scroll to the open report's row *report_rowid*; see
        _art_jump_to_report_row."""
        # The target row may be present in the report's own full row set
        # (_all_ids) but hidden by the default "Hide likely false
        # positives" filter _art_show_report just applied (checked by
        # default -- see _apply_art_filter). Unchecking it takes the
        # SYNCHRONOUS clear_filter() fast path in _apply_art_filter (no
        # term, no hide_lowconf -> no background ArtifactFilterWorker), so
        # this is safe to do inline rather than needing to wait on a
        # worker callback. Only attempted when the row is genuinely
        # hidden by this specific filter -- never touches the free-text
        # filter box or the optional date-range filter, both deliberate
        # examiner choices this jump shouldn't silently override.
        if (report_rowid not in self._art_table_model._rowids
                and report_rowid in self._art_table_model._all_ids
                and self._art_hide_lowconf_checkbox.isVisible()
                and self._art_hide_lowconf_checkbox.isChecked()):
            self._art_hide_lowconf_checkbox.blockSignals(True)
            self._art_hide_lowconf_checkbox.setChecked(False)
            self._art_hide_lowconf_checkbox.blockSignals(False)
            self._apply_art_filter()

        try:
            row = self._art_table_model._rowids.index(report_rowid)
        except ValueError:
            # Real bug found 2026-09-25, direct report: this used to only
            # post to the status bar and return -- leaving the Hex panel
            # showing whatever it had before (often nothing at all, i.e.
            # Qt's own generic "Double-click a file to preview it here..."
            # placeholder text), with zero explanation there. A status-bar
            # message is easy to miss mid-workflow, and a bare, context-
            # free placeholder reads as "nothing happened" rather than "the
            # jump specifically failed, here's why" -- exactly the report:
            # "it just said double-click a file to preview it here... no
            # info what happened." Now shows the same explanation in BOTH
            # places, matching the message every OTHER failure branch in
            # this hex-jump code already writes to the panel itself, not
            # just the status bar.
            msg = ("That report row is no longer present, or is excluded "
                  "by the current filter (the parser may have been "
                  "re-run since this hit was interpreted).")
            self.status_bar.showMessage(msg)
            self._show_art_hex_message(msg)
            return
        self._art_report_view.selectRow(row)
        self._art_report_view.scrollTo(self._art_table_model.index(row, 0))

    def _clear_art_hex(self) -> None:
        """Wipe the shared bottom Hex panel and mark it as no longer showing
        Artifact-viewer content — called on any navigation away from the
        row/report that populated it (a different report, a different tree
        node, or leaving the Artifact Viewer tab entirely) so stale
        attachment bytes never linger past the selection that loaded them."""
        if not self._art_hex_active:
            return
        self._clear_hex_preview()
        self._art_hex_active = False

    def _show_art_hex_message(self, message: str) -> None:
        """Explanatory placeholder in the Hex panel (e.g. "Record location
        not available for this parser yet") instead of stale bytes or the
        generic default text — still counts as Artifact-viewer-owned
        content for _clear_art_hex's purposes, so leaving the tab/report
        resets it the same as real hex content would."""
        self._clear_hex_preview(message)
        self._art_hex_active = True

    def _on_art_report_row_selected(self, current, previous):
        """Single-click / keyboard row selection: loads hex for the row
        per the panel's Record/Attachment toggle (HexViewerMixin), and
        keeps doing so as the user moves between rows — the toggle is the
        sticky state, not the row, so scrolling through rows in either
        mode keeps showing that same mode for each new row.

        `_on_art_hex_source_toggled` re-invokes this same method with
        current==previous (same index passed twice) when the examiner
        flips Record/Attachment or changes the joined-record combo for the
        ALREADY-selected row — as opposed to a genuine new-row selection,
        where previous is either invalid (nothing selected yet) or a
        different row. `_art_load_record_hex` needs that distinction: a
        new row always resets to ITS OWN main table (record_source's
        first entry for that row's own query), while a same-row re-trigger
        must leave whatever the examiner just picked in the combo alone —
        see reset_source_combo there."""
        if not current.isValid():
            self._clear_art_hex()
            return
        row = self._art_table_model.row_dict(current.row())
        if self._hex_source_is_record():
            is_new_row = not previous.isValid() or previous.row() != current.row()
            self._art_load_record_hex(row, reset_source_combo=is_new_row)
        else:
            self._art_load_attachment_hex(row)
        self._art_sync_open_media_dialog(row)

    def _art_preferred_media_field(self) -> str | None:
        """The picture column the examiner chose: the open viewer's chosen
        single column (wanted_mode, never a fallback it is showing because
        this row lacks the choice), otherwise the column they last
        double-clicked or picked in the viewer's bar (kept while the
        viewer is side by side, so the hex panel never drifts to another
        of the row's pictures). None = no choice yet."""
        media_fields = getattr(self._art_current_mod, 'media_fields', ()) \
            if self._art_current_mod else ()
        dialog = getattr(self, '_art_media_dialog', None)
        mode = dialog.wanted_mode() if dialog is not None and dialog.isVisible() else None
        if mode in media_fields:
            return mode
        chosen = getattr(self, '_art_hex_media_field', None)
        return chosen if chosen in media_fields else None

    def _art_resolve_row_attachment(self, row: dict):
        """(field, ui_path, data, missing) for the picture of *row* the hex
        panel should show: the examiner's chosen column
        (_art_preferred_media_field) when this row has it, otherwise the
        first non-empty media_fields value. *missing* names the chosen
        column when this row lacks it (so the fallback can be said out
        loud), else None. ('', '', None, missing) if the row has no
        attachment. Shared by _art_load_attachment_hex and
        _art_sync_open_media_dialog so there's exactly one definition of
        "this row's own attachment"."""
        media_fields = list(getattr(self._art_current_mod, 'media_fields', ()) \
            if self._art_current_mod else ())
        preferred = self._art_preferred_media_field()
        missing = None
        if preferred:
            if row.get(preferred):
                media_fields.remove(preferred)
                media_fields.insert(0, preferred)
            else:
                missing = preferred
        for field in media_fields:
            val = row.get(field)
            if val:
                return field, val, self._read_zip_bytes(val), missing
        return '', '', None, missing

    def _art_hex_status(self, field: str, ui_path: str, missing=None) -> str:
        """Status-bar text naming which of the row's pictures the hex
        panel is on — a row can hold more than one."""
        note = f"  (no {missing} on this row)" if missing else ""
        return f"Hex: {field} — {ui_path}{note}" if field else ui_path

    def _art_load_attachment_hex(self, row: dict) -> None:
        """Attachment hex mode: the row's first non-empty media_fields
        value, same resolution _on_art_report_double_clicked uses for the
        specific cell clicked."""
        field, ui_path, data, missing = self._art_resolve_row_attachment(row)
        if not ui_path:
            self._show_art_hex_message("No attachment on this row")
            return
        if data is None:
            self._show_art_hex_message(f"Attachment not found in archive: {ui_path}")
            return
        self._load_hex_preview_from_bytes(data, ui_path)
        self._art_hex_active = True
        self.status_bar.showMessage(self._art_hex_status(field, ui_path, missing))

    def _on_art_media_mode_chosen(self, mode: str) -> None:
        """The examiner picked a picture in the open viewer's bar: the hex
        panel (Attachment mode) moves to that same picture now, not on the
        next row change. Side by side keeps the hex panel's column."""
        media_fields = getattr(self._art_current_mod, 'media_fields', ()) \
            if self._art_current_mod else ()
        if mode in media_fields:
            self._art_hex_media_field = mode
        idx = self._art_report_view.currentIndex()
        if not idx.isValid() or self._hex_source_is_record():
            return
        self._art_load_attachment_hex(self._art_table_model.row_dict(idx.row()))

    def _art_sync_open_media_dialog(self, row: dict) -> None:
        """If a MediaFullViewDialog is currently open (non-modal — see
        _on_art_report_double_clicked), keep it following row selection:
        swap its content to the newly-selected row's own attachment
        instead of leaving it showing the previous row's. Silently does
        nothing if no dialog is open, or this row has no attachment to
        show — an examiner paging through rows that mix "has an
        attachment" and "doesn't" shouldn't have the open viewer close
        or error out on the gaps, just stay on its last real content."""
        dialog = getattr(self, '_art_media_dialog', None)
        if dialog is None or not dialog.isVisible():
            return
        mode = dialog.wanted_mode()
        if mode is not None:
            # Row mode (see _on_art_report_double_clicked): keep the column
            # the examiner chose, and name it — never silently fall back
            # to the row's first picture.
            items = self._art_row_media_items(row)
            if items:
                dialog.load_row(items, mode)
            return
        _field, ui_path, data, _missing = self._art_resolve_row_attachment(row)
        if not ui_path or data is None:
            return
        dialog.load_content(ui_path, data)

    def _art_row_media_items(self, row: dict) -> list:
        """[(column name, ui_path, data)] for every non-empty, readable
        media_fields value of *row*, in declaration order. The label is
        the column name exactly as the Report table's header shows it."""
        media_fields = getattr(self._art_current_mod, 'media_fields', ()) \
            if self._art_current_mod else ()
        items = []
        for field in media_fields:
            val = row.get(field)
            if not val:
                continue
            data = self._read_zip_bytes(val)
            if data is not None:
                items.append((field, val, data))
        return items

    def _art_record_sources_for_row(self, row: dict) -> list:
        """Narrow the parser's full record_source declaration down to just
        the entries relevant to the QUERY that actually produced this row
        — for a report that merges more than one live query into one
        table (e.g. chrome_web_history's Chrome History rows vs.
        Segmentation Platform rows), each query has its own main table and
        its own join(s), and offering every parser-wide entry regardless
        of which query built the selected row would let an examiner pick
        a join that structurally can't apply to it (a Segmentation
        Platform row has no `visits` counterpart to jump to at all).

        An entry with no `source_match` applies to every row — the
        original, still-common single-query-parser case, unchanged.  An
        entry WITH `source_match` (a list of `source` column values)
        applies only when this row's own `source` field is one of them.
        Order is preserved from the module's own declaration, so the
        parser controls which entry is "the row's own main table" (first)
        versus a joined table reachable via the dropdown (after it) —
        see chrome_web_history.py for the worked two-query example.

        A second, independent narrowing: an entry whose presence check is
        empty/None on this row is dropped too — a LEFT JOIN that found
        nothing for this particular row (WhatsApp's Location entry on a
        plain text message, say, or Chat Mapped JID on a chat with no
        LID-privacy identity) has nothing to jump to, so listing it would
        only offer a dead end. This is genuinely per-ROW, not just
        per-query: two rows from the exact same query/source can still
        differ here depending on which of that query's own LEFT JOINs
        actually matched for each one. The check itself is
        `presence_fields` (a list) if the entry declares one, else
        `rowid_fields` — a SEPARATE declaration is needed for an entry
        whose rowid is a value BORROWED from a different, always-present
        column rather than one specific to its own join (WhatsApp's Media/
        Location: their own rowid is provably identical to the row's own
        `message_id`, reused rather than re-selected — see
        artifacts/android/whatsapp.py — so `message_id` alone can't say
        whether THEIR join matched, since it's populated whether or not
        it did; `presence_fields: ["media_path"]` / `["latitude"]` check
        the actual joined value instead)."""
        entries = self._art_current_record_sources
        row_source = row.get('source')
        scoped = [e for e in entries
                 if 'source_match' not in e or row_source in e['source_match']]
        def _resolved(e):
            # ui_path_field entries (see _art_load_record_hex) have no
            # rowid concept at all -- their own presence check falls back
            # to the ui_path field itself when neither of the other two
            # is declared, so a row with nothing at that field (no nav
            # decoded for it, say) is dropped the same way a missed
            # SQL JOIN is, rather than offered as a dead end.
            fields = (e.get('presence_fields') or e.get('rowid_fields')
                     or (('ui_path_field' in e) and [e['ui_path_field']]) or ())
            return any(row.get(f) not in (None, '') for f in fields)
        return [e for e in scoped if _resolved(e)]

    def _art_load_record_hex(self, row: dict, reset_source_combo: bool = True) -> None:
        """Record hex mode: jump to this row's own on-disk database cell
        in its source db file — see the parser module's `record_source`
        declaration (a list of entries, one per DB row a joined report's
        own rows are actually built from) and sqlite_carve.locate_live_row.
        Never guesses: a missing declaration, a row with no rowid/table
        data, an unresolvable source file, or a rowid not found in the
        CURRENT live b-tree (may be WAL-only and not yet checkpointed, or
        genuinely deleted — recover_deleted_rows' job, not this one's)
        shows a specific explanatory message rather than silently doing
        nothing or showing the wrong bytes.

        *reset_source_combo* is False only when this is the SAME row as
        last time and the examiner just changed the toggle/combo
        themselves (see _on_art_report_row_selected) — a genuine new-row
        selection (the default) always repopulates the combo to that
        row's own query-scoped entries and resets to the first one (the
        row's own main table), per direct design instruction: select a
        row, see its own row by default; deliberately pick a join from
        the dropdown, rather than staying on whichever join a previous,
        possibly differently-sourced row happened to have selected."""
        mod     = self._art_current_mod
        entries = self._art_current_record_sources
        if not entries:
            self._hex_record_source_combo.setVisible(False)
            self._show_art_hex_message("Record location not available for this parser yet")
            return

        from artifact_runner import resolve_module_file_ui_path

        # A recovered/carved row already has its exact on-disk location
        # from the carving pass itself (sqlite_carve.recover_deleted_rows
        # — raw_offset/raw_length/raw_file) — no live b-tree search needed,
        # and none would find it anyway: a carved row is by definition not
        # in the live b-tree locate_live_row walks. This is also, per
        # direct instruction, deliberately NOT part of the per-row
        # query-scoping below — a carved row's own location never depends
        # on which joined table the examiner has picked, only on where the
        # carving pass actually found it.
        if row.get('recovered') and row.get('raw_offset') is not None:
            if reset_source_combo:
                # A carved row has no join to pick — its own location
                # never depends on the combo (see above) — but the combo
                # widget itself still needs to say something CURRENT for
                # this row rather than silently keep showing whichever
                # live row's entries were last populated here, which is
                # stale content masquerading as still-current state.
                self._hex_record_source_combo.blockSignals(True)
                self._hex_record_source_combo.clear()
                # Bare label, no "N of M" prefix -- same convention a
                # single-entry LIVE row (e.g. a UKM row) already follows:
                # the prefix exists to signal a choice needs making, and a
                # carved row has none, same as a single-entry live one.
                self._hex_record_source_combo.addItem("Carved Record", None)
                self._hex_record_source_combo.setCurrentIndex(0)
                self._hex_record_source_combo.blockSignals(False)
                self._hex_record_source_combo.setVisible(True)
            source_table = row.get('source_table')
            # More than one declared entry can legitimately share a bare
            # table name (chrome_web_history's own "urls" vs ukm_db's
            # "urls" — the exact collision recoverable_tables' own
            # file_key pinning already exists to resolve at CARVE time;
            # source_file_key carries that same disambiguator through to
            # here, since matching by table name alone would silently
            # pick whichever same-named entry happens to be declared
            # first). Narrow by table name first, then by file_key only if
            # that left more than one candidate and there's a file_key on
            # the row to disambiguate with — a single match never needs
            # narrowing, so this changes nothing for the common case where
            # no other record_source entry shares that table name.
            table_matches = [e for e in entries if
                             (e['table'] if 'table' in e else row.get(e.get('table_field', ''))) == source_table]
            source_file_key = row.get('source_file_key')
            if len(table_matches) > 1 and source_file_key:
                table_matches = [e for e in table_matches
                                 if e.get('file_key') == source_file_key] or table_matches
            rs = table_matches[0] if table_matches else entries[0]
            # 'main', 'wal' or 'journal' (sqlite_recovery): a sidecar is the
            # database's own path + '-wal' / '-journal', as the runner
            # extracts it (_extract_db_sidecars), declared by the parser or not.
            raw_file = row.get('raw_file') or 'main'
            ui_path = resolve_module_file_ui_path(
                mod, rs['file_key'], self.guid_to_bundle,
                adapter=self._adapter, zip_names=self.zip_names)
            if ui_path and raw_file in ('wal', 'journal'):
                ui_path = f"{ui_path}-{raw_file}"
            if not ui_path:
                self._show_art_hex_message("Could not resolve the source database path for this parser")
                return
            data = self._read_zip_bytes(ui_path)
            if data is None:
                self._show_art_hex_message(f"Not found in archive: {ui_path}")
                return
            # row came from ArtifactTableModel.row_dict(), which for DB-mode
            # (the normal case — a report read back from caseresults.db
            # after the parser ran) hands back every column as a plain str:
            # artifact_db.write_artifact_results stores the whole table as
            # TEXT (see its own docstring). raw_offset/raw_length are ints
            # at the moment sqlite_carve produces them, but by the time a
            # click reaches here they're "683", not 683 — passed unconverted
            # into _load_hex_preview_from_bytes_at's own offset arithmetic
            # (`offset - 10`, `max(length, 0)`), this raised an uncaught
            # TypeError on every recovered row, carved or WAL alike (both
            # go through this exact branch) — silently, since nothing here
            # catches it: the row selection signal handler just stopped
            # partway through with the hex panel never updating. Confirmed
            # directly, not assumed: `("683" - 10)` reproduces the same
            # TypeError this code path was hitting.
            try:
                offset = int(row['raw_offset'])
            except (TypeError, ValueError):
                self._show_art_hex_message("No record-location data on this row")
                return
            try:
                length = int(row.get('raw_length') or 0)
            except (TypeError, ValueError):
                length = 0
            self._load_hex_preview_from_bytes_at(data, ui_path, offset, length)
            self._art_hex_active = True
            self.status_bar.showMessage(
                f"{ui_path}  —  offset: {offset:,}  (recovered: {row.get('recovery_method', '?')})")
            return

        # Live row: only the entries relevant to the query that actually
        # built THIS row (see _art_record_sources_for_row) — never the
        # parser's full, unscoped list, which may include join(s) that
        # structurally belong to a DIFFERENT query this row never went
        # through at all.
        scoped = self._art_record_sources_for_row(row)
        if not scoped:
            self._show_art_hex_message("Record location not available for this row's source")
            return

        if reset_source_combo:
            self._hex_record_source_combo.blockSignals(True)
            self._hex_record_source_combo.clear()
            # "N of M - label" only when there's actually more than one
            # entry to navigate — a bare label the rest of the time (an
            # always-"1 of 1" prefix would be noise, not clarity). Short
            # and consistent on purpose, per direct instruction: the
            # number alone is what tells the examiner a second table
            # exists at all and needs picking to see the full record —
            # the label after it just says which one this entry is.
            multi = len(scoped) > 1
            for i, entry in enumerate(scoped):
                # "label" was only ever REQUIRED with >1 entry (see
                # artifact_runner.py's docstring) -- back when a single-
                # entry combo stayed hidden, an omitted label was
                # invisible and harmless. Now that the combo is always
                # shown (see above), every OTHER existing parser's
                # single, label-less entry would otherwise surface as a
                # bare "?" -- fall back to the entry's own table name
                # (same resolution the actual jump uses further down:
                # entry['table'] if it never varies, else the row's own
                # value for table_field) instead, which is always at
                # least as informative as the declared label would be.
                label = entry.get('label') or (
                    entry['table'] if 'table' in entry
                    else row.get(entry.get('table_field', ''))) or '?'
                if multi:
                    label = f"{i + 1} of {len(scoped)} - {label}"
                self._hex_record_source_combo.addItem(label, entry)
            # A NEW row still starts on this source's own remembered pick —
            # not always scoped[0] — if the examiner already chose a
            # different entry for an EARLIER row of this same source
            # (row.get('source')) since the report was last (re)loaded.
            # _art_record_source_sticky is cleared on report reload only
            # (_art_show_report/_refresh_artifact_tab), never per-row, so a
            # deliberate join choice survives scrolling through the rest of
            # that source's rows instead of resetting on every single one.
            # Matched against the entry's own bare label (rs.get('label')),
            # never the "N of M - " display text above, which is purely
            # cosmetic and would break this match if compared directly.
            sticky_label = self._art_record_source_sticky.get(row.get('source'))
            default_idx = next(
                (i for i, e in enumerate(scoped) if e.get('label') == sticky_label), 0)
            self._hex_record_source_combo.setCurrentIndex(default_idx)
            self._hex_record_source_combo.blockSignals(False)
            # Always visible once there's at least one entry to show (even
            # just one) -- per direct instruction, so the panel's layout
            # doesn't reflow between a 1-entry row and a 2-entry row as the
            # examiner scrolls through a mixed-source report like this one.
            self._hex_record_source_combo.setVisible(True)

        if len(scoped) == 1:
            rs = scoped[0]
        else:
            rs = self._hex_record_source_combo.currentData() or scoped[0]
            # Record this as the standing choice for every OTHER row of
            # the same source too — whether it's a fresh re-application of
            # an earlier sticky pick (reset_source_combo True, harmless
            # no-op rewrite) or the examiner just changed the combo for
            # THIS row (reset_source_combo False, the actual new choice).
            self._art_record_source_sticky[row.get('source')] = rs.get('label')

        # ui_path_field entries: a parser that enumerates its own dynamically
        # -named files (no fixed files/optional_files key for
        # resolve_module_file_ui_path to key by — chrome_sessions.py/
        # chrome_app_tabs.py, each file a different real timestamp/tab id)
        # already knows the EXACT archive ui_path and byte offset for each
        # of its own rows at parse time — added 2026-09-05 as a second,
        # independent record_source declaration shape alongside the
        # table/table_field+rowid_fields SQL one above, for exactly that
        # case: no live-lookup needed (there's no database or b-tree to
        # search), the row already carries its own answer directly.
        if 'ui_path_field' in rs:
            ui_path = row.get(rs['ui_path_field'])
            if not ui_path:
                self._show_art_hex_message("No record-location data on this row")
                return
            data = self._read_zip_bytes(ui_path)
            if data is None:
                self._show_art_hex_message(f"Not found in archive: {ui_path}")
                return
            try:
                offset = int(row.get(rs.get('offset_field', 'raw_offset')))
            except (TypeError, ValueError):
                self._show_art_hex_message("No record-location data on this row")
                return
            try:
                length = int(row.get(rs.get('length_field', 'raw_length')) or 0)
            except (TypeError, ValueError):
                length = 0
            self._load_hex_preview_from_bytes_at(data, ui_path, offset, length)
            self._art_hex_active = True
            self.status_bar.showMessage(f"{ui_path}  —  offset: {offset:,}")
            return

        table = rs['table'] if 'table' in rs else row.get(rs.get('table_field', 'source_table'))
        rowid = None
        for field in rs.get('rowid_fields', ()):
            val = row.get(field)
            if val is not None:
                rowid = val
                break
        if not table or rowid is None:
            self._show_art_hex_message("No record-location data on this row")
            return
        try:
            rowid_int = int(rowid)
        except (TypeError, ValueError):
            self._show_art_hex_message("No record-location data on this row")
            return
        ui_path = resolve_module_file_ui_path(
            mod, rs['file_key'], self.guid_to_bundle,
            adapter=self._adapter, zip_names=self.zip_names)
        if not ui_path:
            self._show_art_hex_message("Could not resolve the source database path for this parser")
            return
        data = self._read_zip_bytes(ui_path)
        if data is None:
            self._show_art_hex_message(f"Source database not found in archive: {ui_path}")
            return
        import sqlite_carve
        # With a -wal, the row is looked up where the committed view has it:
        # the latest committed WAL frame of its page, else the main file
        # (sqlite_recovery.locate_committed_row). Until 2026-11-17 only the
        # main file was searched: a row only in the WAL was "not found", and
        # a row the WAL changed was shown at its stale bytes.
        wal = self._read_zip_bytes(ui_path + '-wal')
        if wal:
            import sqlite_recovery
            loc = sqlite_recovery.locate_committed_row(data, wal, str(table), rowid_int)
            if loc is not None and loc['file'] == 'wal':
                data, ui_path = wal, ui_path + '-wal'
        else:
            loc = sqlite_carve.locate_live_row(data, str(table), rowid_int)
        if loc is None:
            self._show_art_hex_message(
                f"Record not found in {os.path.basename(ui_path)}"
                f"{' or its -wal' if wal else ''} (it may have been deleted)")
            return
        self._load_hex_preview_from_bytes_at(data, ui_path, loc['abs_offset'], loc['length'])
        self._art_hex_active = True
        # A record whose payload overflows onto another page (see
        # sqlite_carve._cell_local_payload_size) is only PARTIALLY shown
        # here — the highlighted span is the real, correctly-bounded
        # on-page portion, never guessed past it, but the rest of this
        # row's own content genuinely continues on a page this view
        # doesn't show; said explicitly rather than implying completeness.
        overflow_note = "  (record continues on an overflow page, not shown)" if loc.get('overflows') else ""
        self.status_bar.showMessage(f"{ui_path}  —  offset: {loc['abs_offset']:,}{overflow_note}")

    def _art_chat_groups(self, script_name: str, decl: dict) -> list:
        """The Chat Groups summary of a messaging report (report_extras.
        build_chat_groups: one dict per conversation, sorted by name), with
        each chat's bookmarked-message count worked out now. Saved when the
        report is made, so this only reads it. A report made before that is
        built here once (the background build saves it for next time); until
        2026-11-21 it was built on every first visit and at case open:
        5-17 s for 500,000 messages."""
        import chat_flags
        import report_extras
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                bookmarked = {r[0] for r in conn.execute("SELECT ui_path FROM bookmark_entries")}
            stamp = chat_flags.report_stamp(self._case_dir, script_name)
        except Exception:
            bookmarked, stamp = set(), None
        memo = getattr(self, '_art_chat_groups_memo', None)
        memo_key = (self._case_dir, script_name, repr(sorted(decl.items(), key=str)),
                    stamp, len(bookmarked), hash(frozenset(bookmarked)))
        if stamp is not None and memo and memo[0] == memo_key:
            return memo[1]
        out = (report_extras.chat_groups(self._case_dir, script_name, stamp, bookmarked)
               if stamp is not None else None)
        if out is None:
            from artifact_runner import list_artifacts
            platform = 'android' if self._is_android_archive() else 'ios'
            mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
            try:
                with closing(_open_results_db(self._case_dir)) as conn:
                    chats, link_rows = report_extras.build_chat_groups(conn, script_name, decl, mod)
            except Exception:
                chats, link_rows = [], []
            out = report_extras.apply_bookmarks(chats, link_rows, bookmarked)
            self._art_extra(script_name, 'chat_groups', mod)   # saves it for next time
        if stamp is not None:
            self._art_chat_groups_memo = (memo_key, out)
        return out

    def _art_reset_list_presentation(self) -> None:
        """Clear what a report left on the shared table before a list view
        (chat summary, exported files) loads into it: the media-column
        thumbnail delegates and the model's media/timestamp/byte columns.
        Without this a summary column at the same position as the last
        report's attachment column was painted as an (empty) thumbnail —
        found 2026-10-24: "Media In" showed a square instead of a count."""
        self._art_table_model.set_media_columns([])
        self._art_table_model.set_timestamp_formatting({}, None)
        self._art_table_model.set_byte_columns([])
        for col in range(self._art_table_model.columnCount()):
            self._art_report_view.setItemDelegateForColumn(col, self._art_highlight_delegate)
        self._art_report_view.verticalHeader().setDefaultSectionSize(28)

    def _art_show_chat_summary(self, script_name: str) -> None:
        """The "Chat Groups" folder's page: one row per conversation with
        its participants, message and media counts in/out, and first /
        last received / last sent times. Double-click a row to open that
        chat (the report limited to it)."""
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
        decl = getattr(mod, 'chat_groups', None) or {}
        chats = self._art_chat_groups(script_name, decl) if decl else []
        fmt = lambda ts: self.format_ts(ts) if ts else ''
        ref, ref_label = self._art_chat_ref(chats)
        flags = self._art_red_flags(script_name, chats)
        pending = self._art_flags_pending(script_name)
        import chat_flags
        columns = _chat_summary_columns(decl)
        rows = []
        for c in chats:
            recent = (sum(1 for t in c['times'] if ref - 30 * 86400 <= t <= ref)
                      if ref else '')
            kind = c['type'] or ("Group" if c['people'] > 1 else "1:1")
            if kind == "Group" and c['people']:
                kind = f"Group ({c['people']})"
            act = _deletion_activity(c, ref, fmt, c['name'])
            fl = flags.get(c['key']) or {}
            row = []
            if decl.get('id'):
                row.append(c['key'])
            if decl.get('icon'):
                row.append(c.get('icon') or '')
            row += [c['name'], chat_flags.flags_label(fl) if not pending else "(working out…)",
                   fl.get('score', 0) if not pending else '', kind, c['participants'],
                   c['messages'], c['incoming'], c['outgoing'], c['media_in'], c['media_out'], c['deleted']]
            if decl.get('call_pattern'):
                row.append('' if c['calls'] is None else c['calls'])
            tail = [fmt(c['first']), fmt(c['last_in']), fmt(c['last_out'])]
            row.extend((c['links'], c['bookmarked'], recent, *tail, *_chat_summary_extra(act, decl)))
            rows.append(tuple(row))
        self._cancel_art_filter_worker()
        self._art_scope = None
        self._art_table_model.load_rows(columns, rows)
        self._art_reset_list_presentation()
        icon_paths = [c.get('icon') for c in chats if c.get('icon')]
        if icon_paths:
            self._art_table_model.set_media_columns(["Icon"])
            self._art_media_delegate.show_filename = False
            media_col_idx = self._art_table_model.media_columns()
            for col in range(self._art_table_model.columnCount()):
                self._art_report_view.setItemDelegateForColumn(
                    col, self._art_media_delegate if col in media_col_idx
                    else self._art_highlight_delegate)
            self._art_report_view.verticalHeader().setDefaultSectionSize(THUMB_CELL_SIZE + 16)
            self._start_art_media_thumbnails(icon_paths)
        # Own key so this page's column choices do not replace the
        # message report's. A column that is blank on every chat
        # (the group picture, when the extract has none) starts hidden.
        self._setup_report_filter_ui(columns, script_name=f"{script_name}#chat-groups")
        self._art_resize_columns()
        label = getattr(mod, 'name', script_name) if mod else script_name
        self._art_row_label.setText(
            f"{label}: {len(rows):,} {'chat' if len(rows) == 1 else 'chats'} — double-click one "
            f"to open it — Participants = everyone in the chat as at extraction"
            + (" — Deletion/disappearing columns: validation status in this report's Notes"
               if decl.get('sort') or decl.get('setting') else "")
            + (f" — Last 30 Days = {ref_label}" if ref_label else "")
            + (" — Red flags: being worked out in the background; this page updates when done"
               if pending else ""))
        self._art_stack.setCurrentIndex(1)
        self._art_chat_summary = (script_name, [(c['key'], c['name']) for c in chats])
        if any(f.get('score') for f in flags.values()):
            self._art_report_view.sortByColumn(
                columns.index("Red Flag Score"), Qt.SortOrder.DescendingOrder)
        self._art_show_chat_summary_text(script_name, None)

    def _art_chat_ref(self, chats: list) -> tuple:
        """(reference time, label) for "Last 30 Days" and timer checks: the
        acquisition time when the case has one (Cellebrite .ufd), else the
        newest message."""
        fmt = lambda ts: self.format_ts(ts) if ts else ''
        ref, ref_label = None, ''
        try:
            import device_timezone
            got = device_timezone.detect_acquisition_offset(self.zip_path) if self.zip_path else None
            if got:
                offset_h, acquired_local = got
                from datetime import timezone as _tz, timedelta as _td
                ref = (acquired_local - _td(hours=offset_h)).replace(tzinfo=_tz.utc).timestamp()
                ref_label = f"30 days before acquisition ({fmt(ref)})"
        except Exception:
            ref = None
        if ref is None:
            newest = max((t for c in chats for t in c['times']), default=None)
            if newest:
                ref, ref_label = newest, f"30 days before the newest message ({fmt(newest)})"
        return ref, ref_label

    def _art_all_chat_messages(self) -> dict:
        """{"<script>\x1f<chat key>": chat} for every chat_groups report run in
        this case: the phone's own messaging, the harmless side of the
        meaning check."""
        import ai_summary
        from artifact_db import list_completed_artifacts
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        mods = {sn: m for sn, m in list_artifacts(platform)}
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                done = list_completed_artifacts(conn)
        except Exception:
            done = []
        out = {}
        for sn in done:
            mod = mods.get(sn)
            decl = getattr(mod, 'chat_groups', None) if mod else None
            if not decl:
                continue
            try:
                chats = ai_summary.load_chat_messages(self._case_dir, sn, decl,
                                                      getattr(mod, 'timestamp_fields', {}) or {})
            except Exception:
                continue
            out.update({f"{sn}\x1f{k}": c for k, c in chats.items()})
        return out

    def _art_red_flags(self, script_name: str, chats: list | None = None) -> dict:
        """{chat key: chat_flags result} for a chat_groups report (each with
        its chat 'name'), or {} while they are worked out in the background
        (_art_flags_pending is then True; the page or chat on show is
        refreshed when they arrive) or can't be (never breaks the page).
        Kept in memory and in casecache.db under chat_flags.fingerprint (the
        report's rows, keyword lists, meaning-check vectors), so a page or
        chat opens at once after the first time. Until 2026-11-17 this
        re-scored every message on the GUI thread on every click: its key
        held the case databases' file times, which change all the time.
        *chats*: the Chat Groups summary when the caller has it."""
        try:
            import ai_summary_store
            import chat_flags
            from artifact_runner import list_artifacts
            model = ai_summary_store.get_embedding_model()
            fp = chat_flags.fingerprint(self._case_dir, script_name, model)
            mem = getattr(self, '_art_flags_mem', None)
            if mem is None:
                mem = self._art_flags_mem = {}
            hit = mem.get((self._case_dir, script_name))
            if hit and hit[0] == fp:
                return hit[1]
            got = chat_flags.cache_get(self._case_dir, script_name, fp)
            if got is not None:
                mem[(self._case_dir, script_name)] = (fp, got)
                return got
            running = getattr(self, '_art_flags_running', None)
            if running is None:
                running = self._art_flags_running = {}
            if running.get((self._case_dir, script_name), (None,))[0] == fp:
                return {}
            platform = 'android' if self._is_android_archive() else 'ios'
            mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
            decl = getattr(mod, 'chat_groups', None) or {}
            if not decl:
                return {}
            missing = {}
            if decl.get('sort'):           # only then are there gaps to count
                if chats is None:
                    chats = self._art_chat_groups(script_name, decl)
                ref, _ = self._art_chat_ref(chats)
                fmt = lambda ts: self.format_ts(ts) if ts else ''
                for c in chats:
                    act = _deletion_activity(c, ref, fmt, c['name'])
                    if isinstance(act[10], int) and act[10] > 0:
                        missing[c['key']] = act[10]
            worker = RedFlagsWorker(self._case_dir, script_name, platform, missing, model, fp, self)
            worker.done.connect(self._art_red_flags_done)
            running[(self._case_dir, script_name)] = (fp, worker)
            worker.start()
            return {}
        except Exception as exc:
            try:
                import startup_log
                startup_log.message('warning', f"red flags for {script_name} failed: {exc}")
            except Exception:
                pass
            return {}

    def _art_flags_pending(self, script_name: str) -> bool:
        running = getattr(self, '_art_flags_running', None) or {}
        return (self._case_dir, script_name) in running

    def _art_red_flags_done(self, case_dir: str, script_name: str, fp: str, flags) -> None:
        running = getattr(self, '_art_flags_running', None) or {}
        got = running.pop((case_dir, script_name), None)
        if got is not None:
            got[1].deleteLater()
        if case_dir != self._case_dir:
            return
        if getattr(self, '_art_flags_mem', None) is None:
            self._art_flags_mem = {}
        # a failure is kept as "none" for this fingerprint: not retried on every click
        self._art_flags_mem[(case_dir, script_name)] = (fp, flags or {})
        summary = getattr(self, '_art_chat_summary', None)
        if summary and summary[0] == script_name and self._art_stack.currentIndex() == 1:
            self._art_show_chat_summary(script_name)
            return
        target = getattr(self, '_art_summary_text_target', None)
        if target and target[0] == script_name:
            self._art_show_chat_summary_text(*target)

    def _art_show_chat_summary_text(self, script_name: str, key: str | None) -> None:
        """Put the saved AI chat summary in the bottom Text tab: one chat's
        (*key*), or every chat's when *key* is None (the Chat Groups
        folder). Says so plainly when there is none yet."""
        import ai_summary
        import chat_flags
        self._art_summary_text_target = (script_name, key)
        try:
            saved = ai_summary.load_chat_summaries(self._case_dir, script_name)
        except Exception:
            saved = {}
        flags = self._art_red_flags(script_name)
        pending = self._art_flags_pending(script_name)
        sep = "\n\n" + "═" * 70 + "\n\n"
        how = ("No AI summary yet. To make one: AI Summary (bottom of the Device "
               "Artifacts list) → choose this report → Summarise Chats.")
        if key is not None:
            chat = {}
            if not pending:
                try:
                    from artifact_runner import list_artifacts
                    platform = 'android' if self._is_android_archive() else 'ios'
                    mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
                    decl = getattr(mod, 'chat_groups', None) or {}
                    if decl:
                        ck = (self._case_dir, script_name, key,
                              chat_flags.report_stamp(self._case_dir, script_name))
                        memo = getattr(self, '_art_one_chat_memo', None)
                        if memo and memo[0] == ck:
                            chat = memo[1]
                        else:
                            chat = ai_summary.load_chat_messages(
                                self._case_dir, script_name, decl,
                                getattr(mod, 'timestamp_fields', {}) or {}, only_key=key).get(key) or {}
                            self._art_one_chat_memo = (ck, chat)
                except Exception:
                    chat = {}
            rec = saved.get(key)
            name = ((rec or {}).get("chat_name") or (flags.get(key) or {}).get("name")
                    or chat.get("name") or "this chat")
            parts = []
            if pending:
                parts.append("RED FLAGS — being worked out in the background; this text "
                             "updates when done.")
            elif chat:
                parts.append(chat_flags.report_text(name, chat["messages"], flags.get(key)))
            parts.append(rec["report"] if rec else how)
            self._load_text_preview(sep.join(parts), f"Red flags and AI summary — {name}")
            return
        ranked = sorted((k for k in flags if flags[k].get("score")),
                        key=lambda k: -flags[k]["score"])
        parts = []
        if pending:
            parts.append("WHERE TO LOOK FIRST — red flags are being worked out in the background; "
                         "this text updates when done.")
        if flags:
            lines = ["WHERE TO LOOK FIRST — chats ranked by red flags (a ranking aid, not a finding)",
                     "Open a chat to see its key messages with context.", ""]
            for i, k in enumerate(ranked[:25], 1):
                f = flags[k]
                lines.append(f"{i:2}. {f['level']}  {f.get('name') or k}  (score {f['score']:g})"
                             + (f"  — {f['window']}" if f['window'] else ""))
                for r in f["reasons"]:
                    lines.append(f"       • {r}")
            if not ranked:
                lines.append("No red flags with the current keyword lists (Tools ▸ Keyword Lists). "
                             "That is not proof nothing is there.")
            elif len(ranked) > 25:
                lines.append(f"… and {len(ranked) - 25} more with lower scores (sort the Red Flag "
                             "Score column to see them all).")
            note = next((f["rarity_note"] for f in flags.values() if f.get("rarity_note")), "")
            if note:
                lines += ["", f"Note: {note}."]
            first = next(iter(flags.values()), {})
            state = first.get("meaning", "not run")
            pool = first.get("meaning_pool", 0)
            import meaning_check
            if state != "not run" and pool < meaning_check.MIN_HARMLESS:
                lines += ["", f"Meaning check: the phone has only {pool} message(s) to compare with, "
                              "so meaning scores are less reliable here."]
            if state != "complete":
                lines += ["", "Meaning check: " + ("only partly run" if state == "partial" else "not run")
                          + " — it finds messages that MEAN something like known grooming messages "
                            "in other words. Run it from AI Summary → this report → Run Meaning "
                            "Check (needs LM Studio with an embedding model)."]
            parts.append("\n".join(lines))
        if saved:
            recs = sorted(saved.values(), key=lambda r: (r["chat_name"] or "").lower())
            parts += [r["report"] for r in recs]
        else:
            parts.append(how)
        self._load_text_preview(sep.join(parts), "Red flags and AI chat summaries")

    def _art_refresh_chat_summary_text(self) -> None:
        """Re-show the summary for whatever chat/folder is open (after a run)."""
        target = getattr(self, '_art_summary_text_target', None)
        showing_chat = (getattr(self, '_art_scope', None) is not None
                        or getattr(self, '_art_chat_summary', None) is not None)
        if target and showing_chat and self._art_stack.currentIndex() == 1:
            self._art_show_chat_summary_text(*target)

    def _art_show_chat(self, script_name: str, key: str, label: str) -> None:
        """The report limited to one conversation (exact match on the
        declared key column); typed filters and sorting stay within it."""
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
        decl = getattr(mod, 'chat_groups', None) or {}
        col = decl.get('key')
        if not col:
            self._art_show_report(script_name)
            return
        if key:
            where, args = f'"{col}" = ?', [key]
        else:
            where, args = f'("{col}" IS NULL OR "{col}" = \'\')', []
        import report_columns_store
        self._art_show_report(script_name, scope=(where, args, f"Chat: {label.rsplit(' (', 1)[0]}"),
                              scope_key=report_columns_store.chat_scope_key(key))
        self._art_show_chat_summary_text(script_name, key)

    def _on_art_tree_clicked(self, index):
        self._clear_art_hex()
        self._art_chat_summary = None
        role_val = index.data(Qt.ItemDataRole.UserRole)
        if not role_val:
            return
        if role_val == _ART_AI_SUMMARY:
            self._open_ai_summary_dialog()
        elif role_val.startswith(_ART_GROUP):
            self._art_show_report(role_val[len(_ART_GROUP):])
        elif role_val.startswith(_ART_APP_GROUP):
            overview_script = role_val[len(_ART_APP_GROUP):]
            from artifact_runner import list_artifacts
            platform = 'android' if self._is_android_archive() else 'ios'
            mod = {sn: m for sn, m in list_artifacts(platform)}.get(overview_script)
            if getattr(mod, 'group_overview_mode', None) == 'ai_summary':
                self._art_show_ai_summary_panel(overview_script)
            else:
                self._art_show_report(overview_script)
        elif role_val.startswith(_ART_NOTES):
            self._art_show_notes(role_val[len(_ART_NOTES):])
        elif role_val.startswith(_ART_SCRIPT):
            self._art_show_script(role_val[len(_ART_SCRIPT):])
        elif role_val.startswith(_ART_SOURCE):
            self._art_goto_source(role_val[len(_ART_SOURCE):])
        elif role_val.startswith(_ART_FILES):
            self._art_show_files(role_val[len(_ART_FILES):])
        elif role_val.startswith(_ART_VALIDATION):
            self._art_show_validation(role_val[len(_ART_VALIDATION):])
        elif role_val.startswith(_ART_CHATS):
            self._art_show_chat_summary(role_val[len(_ART_CHATS):])
        elif role_val.startswith(_ART_CHAT):
            script_name, key = role_val[len(_ART_CHAT):].split('\x1f', 1)
            self._art_show_chat(script_name, key, index.data())

    # ── Report display ────────────────────────────────────────────────────────

    def _setup_report_filter_ui(self, columns: list, hidden: set = frozenset(),
                                script_name: str | None = None,
                                core_fields: list | None = None,
                                has_recoverable: bool = False) -> None:
        """Reset filter controls for a newly loaded report. *hidden* (a
        parser's own hidden_fields declaration) is skipped in the dropdown
        — an internal plumbing field isn't something an examiner can
        usefully filter by — but each surviving item still carries its
        REAL index into *columns* as Qt item data, since that's the index
        space ArtifactFilterWorker/filter_rows_inmem actually key off
        (unaffected by which columns are merely hidden from display).

        *script_name*/*core_fields* drive the Columns menu (see
        report_columns_store.py) — only given by _art_show_report for a
        real per-parser report; _art_show_files calls this with neither,
        which correctly hides the Columns button for that list-mode view.

        *has_recoverable* shows the "Hide likely false positives" checkbox
        (see its own construction comment) only for a report whose parser
        actually declares recoverable_tables — no other report can ever
        produce a header_signature-carved row, so the control would be
        meaningless noise everywhere else. Always reset to CHECKED here,
        same reset-per-load convention as everything else in this method —
        an examiner who unchecked it to inspect a flagged row on one
        report should not have that carry over, unnoticed, into a
        different report opened afterward."""
        self._cancel_art_filter_worker()
        self._art_active_filter = ''
        self._art_filter_input.clear()
        self._art_hide_lowconf_checkbox.setVisible(has_recoverable)
        self._art_hide_lowconf_checkbox.blockSignals(True)
        self._art_hide_lowconf_checkbox.setChecked(True)
        self._art_hide_lowconf_checkbox.blockSignals(False)
        self._art_filter_col.blockSignals(True)
        self._art_filter_col.clear()
        self._art_filter_col.addItem("All Columns", -1)
        for i, col in enumerate(columns):
            if col in hidden:
                continue
            self._art_filter_col.addItem(col, i)
        self._art_filter_col.blockSignals(False)
        self._art_filter_btn.setEnabled(True)

        # Columns state (see report_columns_store.py) — recomputed on
        # every load, same reset-per-load convention as everything else
        # here, so a previous report's column choice never leaks into a
        # newly opened one.
        self._art_columns_script_name = script_name
        self._art_columns_all = [c for c in columns if c not in hidden]
        self._art_columns_core = [c for c in (core_fields or [])
                                  if c in self._art_columns_all]
        self._art_columns_filter_btn.setVisible(script_name is not None)
        self._art_columns_all_btn.setVisible(script_name is not None)
        self._art_columns_core_btn.setVisible(
            script_name is not None and bool(self._art_columns_core))
        import report_columns_store
        # Every report, every time it is opened. A saved Columns choice
        # still decides which filled columns appear. A column that is
        # blank on every row in this view is dropped, including a column
        # that has values in other chats. Not written back to the session
        # store, so opening a group afterwards can show it again. All and
        # the Columns dialog put it back for the view open now.
        scope = getattr(self, '_art_scope', None)
        populated = self._art_filled_columns(script_name, scope)
        self._art_apply_filled_columns(script_name, scope, populated)
        if script_name is not None:
            order = report_columns_store.get_column_order(
                script_name, self._art_columns_all)
            if order:
                self._apply_art_column_order(order)
        self._update_art_columns_indicator()

    def _art_apply_filled_columns(self, script_name, scope, populated) -> None:
        """Show the chosen columns that have values in this view
        (*populated*; None keeps the usual columns)."""
        import report_columns_store
        chosen = (report_columns_store.get_visible_columns(
                      script_name, self._art_columns_all)
                  if script_name is not None else None)
        if chosen is None:
            chosen = report_columns_store.default_visible_columns(
                self._art_columns_all, self._art_columns_core, None)
        visible = report_columns_store.columns_for_this_view(
            chosen, populated, one_chat=scope is not None,
            direct=self._art_open_chat_is_direct(scope))
        self._apply_art_column_visibility(visible)

    def _art_extra(self, script_name: str, key: str, mod=None):
        """A saved report extra (report_extras.py) for the report as it is
        now, or None. On None the extras are built once on a background
        thread (_art_extras_done applies them when they arrive)."""
        import chat_flags
        import report_extras
        if not self._case_dir:
            return None
        got = report_extras.load(self._case_dir, script_name,
                                 chat_flags.report_stamp(self._case_dir, script_name), key)
        if got is None:
            running = getattr(self, '_art_extras_running', None)
            if running is None:
                running = self._art_extras_running = {}
            if (self._case_dir, script_name) not in running:
                if mod is None:
                    from artifact_runner import list_artifacts
                    platform = 'android' if self._is_android_archive() else 'ios'
                    mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
                worker = _ReportExtrasWorker(self._case_dir, script_name, mod)
                worker.done.connect(self._art_extras_done)
                running[(self._case_dir, script_name)] = worker
                worker.start()
        return got

    def _art_filled_columns(self, script_name, scope):
        """Which columns have values in the view being opened: saved with
        the report (report_extras 'filled:<scope>'), so opening never scans
        every row. The whole report and one chat are saved; any other view
        (a short run of rows) and an in-memory view are checked directly,
        which is quick. A report made before this was saved gets None now,
        the usual columns; the empty ones are hidden when the background
        build ends."""
        import report_columns_store
        model = self._art_table_model
        if (script_name is None or not self._case_dir or model._conn is None
                or model._table != f'artifact_{script_name}'):
            return model.columns_with_values(scope[0] if scope else None,
                                             scope[1] if scope else ())
        key = getattr(self, '_art_scope_key', None) if scope else report_columns_store.WHOLE_REPORT
        if key is None:
            return model.columns_with_values(scope[0], scope[1])
        got = self._art_extra(script_name, 'filled:' + key)
        return set(got) if got is not None else None

    def _art_extras_done(self, case_dir: str, script_name: str, entries) -> None:
        """A background extras build ended: add the Chat Groups folder to
        the tree, and, if that report is open, hide its empty columns,
        start its thumbnails and check its row count."""
        running = getattr(self, '_art_extras_running', None) or {}
        running.pop((case_dir, script_name), None)
        if entries is None or case_dir != self._case_dir:
            return
        import report_columns_store
        index = entries.get('chat_index')
        group = self._art_find_tree_item_by_role(_ART_GROUP + script_name)
        if index and group is not None and not any(
                (group.child(i).data(Qt.ItemDataRole.UserRole) or '') == _ART_CHATS + script_name
                for i in range(group.rowCount())):
            from artifact_runner import list_artifacts
            platform = 'android' if self._is_android_archive() else 'ios'
            mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
            decl = getattr(mod, 'chat_groups', None) or {}
            if decl:
                group.insertRow(0, [_art_chat_folder(script_name, decl, index)])
        model = self._art_table_model
        if model._conn is None or model._table != f'artifact_{script_name}':
            return
        if entries.get('rows') != model.total_rows:
            # Row ids were taken as 1..N from the last rowid; a table with
            # gaps (not one this tool wrote) is read again in full.
            self._art_show_report(script_name, getattr(self, '_art_scope', None),
                                  getattr(self, '_art_scope_key', None))
            return
        scope = getattr(self, '_art_scope', None)
        key = getattr(self, '_art_scope_key', None) if scope else report_columns_store.WHOLE_REPORT
        if key is not None and ('filled:' + key) in entries:
            self._art_apply_filled_columns(script_name, scope, set(entries['filled:' + key]))
            self._update_art_columns_indicator()
        if getattr(self, '_art_media_pending', None) == script_name:
            self._art_media_pending = None
            self._art_start_thumbnails(script_name, entries.get('media') or {})

    def _art_open_chat_is_direct(self, scope) -> bool:
        """True when the open view is one one-to-one chat.

        chat_jid on those rows repeats phone_jid or lid. A group, a
        channel, and the full report are not direct, so chat_jid stays."""
        model = self._art_table_model
        if not scope or model._conn is None or "chat_type" not in model._columns:
            return False
        try:
            row = model._conn.execute(
                f'SELECT "chat_type" FROM "{model._table}" WHERE {scope[0]} LIMIT 1',
                tuple(scope[1])).fetchone()
        except Exception:
            return False
        return bool(row) and row[0] == "1:1"

    def _apply_art_column_visibility(self, visible_names) -> None:
        """Show/hide QTableView columns per *visible_names* (a list —
        possibly empty — or None meaning "show every column"). Mirrors
        ffs-explorer.py's own File Browser column show/hide
        (QTableView.setColumnHidden on the view directly) rather than
        touching ArtifactTableModel — the model's own _visible_idx is
        reserved for a parser's PERMANENT hidden_fields declaration
        (never user-toggleable, never offered as a choice here); this is
        a second, independent, user-controlled layer applied at the view
        level on top of it."""
        model_visible_cols = [self._art_table_model._columns[i]
                              for i in self._art_table_model._visible_idx]
        for logical, name in enumerate(model_visible_cols):
            hide = visible_names is not None and name not in visible_names
            self._art_report_view.setColumnHidden(logical, hide)

    def _art_current_visible_column_names(self) -> set:
        model_visible_cols = [self._art_table_model._columns[i]
                              for i in self._art_table_model._visible_idx]
        return {name for logical, name in enumerate(model_visible_cols)
               if not self._art_report_view.isColumnHidden(logical)}

    def _set_art_visible_columns(self, names) -> None:
        """Apply AND persist a new visible-column set immediately — used
        by the quick "All"/"Core" buttons in the Columns row, and by the
        dialog's own All/None/Core presets. *names* is always stored as a
        concrete list, even when it happens to equal every column —
        deliberately NOT collapsed to None ("never customized"), because
        the DEFAULT for "never customized" is Core, not All (see
        _setup_report_filter_ui): once the examiner has made any real
        choice, including "show everything", it must stick as that exact
        choice rather than silently re-becoming "never touched" and
        picking up a future default change."""
        self._apply_art_column_visibility(list(names))
        self._update_art_columns_indicator()
        if self._art_columns_script_name:
            import report_columns_store
            report_columns_store.set_visible_columns(
                self._art_columns_script_name, list(names))

    def _apply_art_column_order(self, order_names: list) -> None:
        """Rearrange the Report table's header sections to match
        *order_names* (a list of visible-space column names, left to
        right) — same header.moveSection() mechanism ffs-explorer.py's
        own File Browser uses for its own column reordering
        (_apply_column_order). Any current column missing from
        *order_names* keeps its relative place at the end, same "identity
        order for the rest" fallback the File Browser uses."""
        header = self._art_report_view.horizontalHeader()
        model_visible_cols = [self._art_table_model._columns[i]
                              for i in self._art_table_model._visible_idx]
        order = [n for n in order_names if n in model_visible_cols]
        order += [n for n in model_visible_cols if n not in order]
        for visual_pos, name in enumerate(order):
            logical = model_visible_cols.index(name)
            cur = header.visualIndex(logical)
            if cur != visual_pos:
                header.moveSection(cur, visual_pos)

    def _art_current_column_order(self) -> list:
        """Current on-screen left-to-right order of visible-space column
        names — reads the header's own visual order, so it reflects any
        reordering already applied (by a previous saved order, or a drag
        just made in the dialog)."""
        header = self._art_report_view.horizontalHeader()
        model_visible_cols = [self._art_table_model._columns[i]
                              for i in self._art_table_model._visible_idx]
        return [model_visible_cols[header.logicalIndex(v)]
               for v in range(len(model_visible_cols))]

    def _update_art_columns_indicator(self) -> None:
        """Reflect the current column state on the row's own buttons —
        two independent signals, both recomputed here so every call site
        that changes visibility (the quick All/Core buttons, the dialog's
        presets/individual toggles, and a report's own initial load) stays
        in sync without each needing to know about the other:

        1. "Columns ⊘N" / tooltip-lists-hidden-names on the Columns button
           itself, same behaviour as ffs-explorer.py's own File Browser
           _update_columns_indicator — visible at a glance without
           opening the dialog.
        2. The quick All/Core buttons highlight blue (ACTIVE_BUTTON_STYLE)
           when what's CURRENTLY shown exactly matches that preset —
           neither highlights for a custom subset — a second, independent
           signal for "is anything hidden, and is it a preset or a custom
           choice" that doesn't require reading the tooltip."""
        if self._art_columns_script_name is None:
            return
        visible = self._art_current_visible_column_names()
        all_set = set(self._art_columns_all)
        core_set = set(self._art_columns_core)
        hidden = sorted(all_set - visible)
        if hidden:
            self._art_columns_filter_btn.setText(f"Columns ⊘{len(hidden)}")
            self._art_columns_filter_btn.setToolTip("Hidden: " + ", ".join(hidden))
        else:
            self._art_columns_filter_btn.setText("Columns…")
            self._art_columns_filter_btn.setToolTip(
                "Show, hide, or reorder this report's columns.")
        self._art_columns_all_btn.setStyleSheet(
            ACTIVE_BUTTON_STYLE if visible == all_set else "")
        self._art_columns_core_btn.setStyleSheet(
            ACTIVE_BUTTON_STYLE if (core_set and visible == core_set) else "")

    def _show_art_columns_dialog(self) -> None:
        """The Report table's "Columns" dialog — same shape as
        ffs-explorer.py's own File Browser _show_columns_dialog (tick to
        show/hide, drag rows or use the arrows to reorder), plus an
        "All"/"None"/"Core" preset row above the list (Core only when the
        parser declares core_fields — see WRITING_ARTIFACT_PARSERS.md)
        that a plain file listing has no equivalent need for."""
        order = self._art_current_column_order()
        currently_visible = self._art_current_visible_column_names()

        dlg = QDialog(self)
        dlg.setWindowTitle("Columns")
        dlg.setMinimumSize(320, 420)
        lay = QVBoxLayout(dlg)
        lay.addWidget(note_label(
            "Tick to show, untick to hide. Drag rows — or use the arrows "
            "— to reorder."))

        preset_row = QHBoxLayout()
        all_btn = QPushButton("All")
        none_btn = QPushButton("None")
        preset_row.addWidget(all_btn)
        preset_row.addWidget(none_btn)
        core_btn = None
        if self._art_columns_core:
            core_btn = QPushButton("Core")
            preset_row.addWidget(core_btn)
        preset_row.addStretch()
        lay.addLayout(preset_row)

        lst = QListWidget()
        show_item_checkboxes(lst)
        lst.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        lst.setDefaultDropAction(Qt.DropAction.MoveAction)
        for name in order:
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if name in currently_visible
                               else Qt.CheckState.Unchecked)
            lst.addItem(item)
        lay.addWidget(lst)

        def _apply_and_persist():
            names = [lst.item(i).text() for i in range(lst.count())]
            checked = [lst.item(i).text() for i in range(lst.count())
                      if lst.item(i).checkState() == Qt.CheckState.Checked]
            # Deliberately never collapsed to None here even when every
            # column ends up checked — see _set_art_visible_columns for
            # why "show everything" must persist as an explicit choice
            # now that "never customized" defaults to Core, not All.
            self._set_art_visible_columns(checked)
            self._apply_art_column_order(names)
            if self._art_columns_script_name:
                import report_columns_store
                report_columns_store.set_column_order(
                    self._art_columns_script_name, names)

        def _on_reordered(*_a):
            _apply_and_persist()

        def _move_current(delta: int):
            row = lst.currentRow()
            if row < 0 or not (0 <= row + delta < lst.count()):
                return
            item = lst.takeItem(row)
            lst.insertItem(row + delta, item)
            lst.setCurrentRow(row + delta)
            _on_reordered()

        def _set_all(checked_names: set):
            lst.blockSignals(True)
            for i in range(lst.count()):
                it = lst.item(i)
                it.setCheckState(Qt.CheckState.Checked if it.text() in checked_names
                                 else Qt.CheckState.Unchecked)
            lst.blockSignals(False)
            _apply_and_persist()

        lst.itemChanged.connect(lambda _item: _apply_and_persist())
        lst.model().rowsMoved.connect(_on_reordered)
        all_btn.clicked.connect(lambda: _set_all(set(self._art_columns_all)))
        none_btn.clicked.connect(lambda: _set_all(set()))
        if core_btn is not None:
            core_btn.clicked.connect(lambda: _set_all(set(self._art_columns_core)))

        move_row = QHBoxLayout()
        up_btn = QPushButton("▲ Move Up")
        down_btn = QPushButton("▼ Move Down")
        up_btn.clicked.connect(lambda: _move_current(-1))
        down_btn.clicked.connect(lambda: _move_current(1))
        move_row.addWidget(up_btn)
        move_row.addWidget(down_btn)
        lay.addLayout(move_row)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        lay.addWidget(close_btn)

        dlg.exec()

    def _art_resize_columns(self, max_width: int = 320):
        """Estimate column widths by sampling the first 200 visible rows."""
        fm          = self._art_report_view.fontMetrics()
        n_cols      = self._art_table_model.columnCount()
        n_rows      = min(200, self._art_table_model.rowCount())
        media_cols  = self._art_table_model.media_columns()
        for col in range(n_cols):
            if col in media_cols:
                # Cell shows a fixed-size thumbnail, not the raw ui_path
                # text — size from that, not from sampling path lengths.
                self._art_report_view.setColumnWidth(col, max_width)
                continue
            header = self._art_table_model.headerData(col, Qt.Orientation.Horizontal) or ''
            w = fm.horizontalAdvance(str(header)) + 24
            for row in range(n_rows):
                text = self._art_table_model.data(
                    self._art_table_model.index(row, col)) or ''
                w = max(w, fm.horizontalAdvance(text) + 12)
            self._art_report_view.setColumnWidth(col, min(w, max_width))

    def _update_art_deleted_link(self, mod) -> None:
        """Under a main report: the line naming its deleted-records reports
        (one per table, set by artifact_runner._take_from_main_report),
        each a link when it has been run, else how to run it."""
        reports = list(getattr(mod, 'deleted_reports', None) or []) if mod is not None else []
        if not reports:
            self._art_deleted_link.setVisible(False)
            return
        try:
            db = _open_results_db(self._case_dir)
        except Exception:
            db = None
        parts = []
        with closing(db) if db is not None else nullcontext():
            for deleted in reports:
                name = html.escape(getattr(deleted, 'name', deleted.__name__))
                if self._art_find_tree_item_by_role(_ART_GROUP + deleted.__name__) is not None:
                    parts.append(f'<a href="{html.escape(deleted.__name__)}">{name}</a>')
                    continue
                # Not in the tree: never run, or run and found nothing (a
                # report with no rows has no table). The run log says which.
                try:
                    last = load_last_run(db, f'artifact_{deleted.__name__}') if db is not None else None
                except Exception:
                    last = None
                if last and last['complete']:
                    when = html.escape(_local_date(last.get('completed_at') or last.get('run_at') or ''))
                    state = f'ran {when}: no deleted or changed records found'
                elif last:
                    state = 'its last run did not finish (Tools ▸ Run Artifact Parsers)'
                else:
                    state = 'not run yet (Tools ▸ Run Artifact Parsers)'
                parts.append(f'"{name}": {state}')
        self._art_deleted_link.setText(
            'Live rows only. Deleted and changed records: ' + '; '.join(parts) + '.')
        self._art_deleted_link.setVisible(True)

    def _art_open_deleted_report(self, script_name: str) -> None:
        item = self._art_find_tree_item_by_role(_ART_GROUP + script_name)
        if item is None:
            return
        index = item.index()
        self._art_tree_view.setCurrentIndex(index)
        self._on_art_tree_clicked(index)

    def _update_art_version_banner(self, script_name: str, platform: str) -> None:
        """Show/hide the non-blocking version banner above the report
        table: visible either when the parser version that produced THIS
        report (run_log.parser_version, recorded at run time) is older
        than the parser's current on-disk version (parser_versions.py), OR
        — for a `device_wide` parser like app_report.py, whose own
        has_parser/score output depends on the FULL SET of available
        parsers, not just its own script — when a DIFFERENT parser has
        been added or updated since this report last ran
        (parser_versions.get_coverage_fingerprint). Never blocks viewing
        the existing (older) results — the examiner decides whether/when
        to update via the banner's own button."""
        self._art_version_banner.setVisible(False)
        self._art_version_update_btn.setText("Update")
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                last_run = load_last_run(db, f'artifact_{script_name}')
        except Exception:
            return
        if not last_run:
            return

        # The rows on screen are from an EARLIER run when the last run
        # ended with an error (it writes nothing), or found no rows before
        # write_artifact_results removed the table in that case. Said
        # first and plainly: the examiner must not take them as current.
        if not last_run.get('complete') or last_run.get('output_rows') == 0:
            # Tool provenance: local time with its offset (CLAUDE.md).
            when = last_run.get('completed_at') or last_run.get('run_at') or ''
            try:
                from datetime import datetime, timezone
                when = (datetime.fromisoformat(when).replace(tzinfo=timezone.utc)
                        .astimezone().isoformat(sep=' ', timespec='seconds'))
            except ValueError:
                when = when or 'time not recorded'
            if not last_run.get('complete'):
                why = last_run.get('notes') or "no error was recorded (it may have been stopped)"
                what = f"The last run of this report ({when}) ended with an error: {why}."
            else:
                what = f"The last run of this report ({when}) found no rows."
            self._art_version_banner_label.setText(
                f"{what} The rows below are from an earlier run, not from the last one.")
            self._art_version_update_btn.setText("Run again")
            self._art_version_banner.setVisible(True)
            return

        current_version = parser_versions.get_current_version(platform, script_name)
        used_version = last_run.get('parser_version')
        # used_version is None for a report run before this feature existed,
        # or if recording it failed at run time (start_run_log is
        # best-effort) — nothing to honestly compare against, so stay quiet
        # rather than claim an update is available when we can't say from what.
        if current_version is not None and used_version is not None and current_version > used_version:
            changelog = parser_versions.get_changelog_entry(platform, script_name, current_version)
            note = changelog or "No changelog has been recorded for this update."
            self._art_version_banner_label.setText(
                f"A newer version of this parser is available "
                f"(v{used_version} → v{current_version}). {note}")
            self._art_version_banner.setVisible(True)
            return

        # device_wide coverage-staleness check — only meaningful for a
        # parser that actually declares device_wide (app_report.py); every
        # other parser's used_fingerprint is always None and this is a
        # silent no-op for them.
        mod = self._art_current_mod
        if not getattr(mod, 'device_wide', False):
            return
        used_fingerprint = last_run.get('coverage_fingerprint')
        if used_fingerprint is None:
            return
        current_fingerprint = parser_versions.get_coverage_fingerprint(platform)
        if current_fingerprint == used_fingerprint:
            return
        self._art_version_banner_label.setText(
            "A parser script has been added or updated since this report "
            "last ran — has_parser/score/category may be out of date. "
            "Re-run to refresh against the current parser coverage.")
        self._art_version_banner.setVisible(True)

    def _on_art_update_parser_version(self) -> None:
        """The version banner's Update button: re-runs just this report's
        parser against the current case, then reloads the report and
        refreshes the tree (mirroring what a normal multi-parser run
        already does via parsers_completed → _refresh_artifact_tab)."""
        script_name = self._art_current_script
        mod         = self._art_current_mod
        platform    = self._art_current_platform
        if not script_name or not mod or not platform:
            return
        self._art_version_update_btn.setEnabled(False)
        self._art_version_banner_label.setText("Updating…")
        worker = ArtifactRunnerWorker(
            [(script_name, mod)], self.zip_path, self._adapter,
            self._case_dir, platform,
            guid_to_bundle=self.guid_to_bundle,
        )

        def _done():
            self._art_version_update_btn.setEnabled(True)
            self._refresh_artifact_tab()
            self._art_show_report(script_name)

        worker.done.connect(_done)
        self._art_update_worker = worker   # keep a reference so it isn't GC'd mid-run
        worker.start()

    def _art_show_ai_summary_panel(self, script_name: str) -> None:
        """Group-root landing view for an app_group whose designated
        overview member opts in via group_overview_mode = "ai_summary"
        (see artifacts/android/chrome_web_history.py) — shows the LAST
        GENERATED AI Summary for that report (ai_summary.load_summary),
        rendered as markdown/rich text via QTextBrowser.setMarkdown,
        rather than a raw stats table. Nothing here ever calls the LLM
        itself — generating/regenerating only happens through the AI
        Summary dialog (_open_ai_summary_dialog) or the MCP run_ai_summary
        tool, both of which persist their result the same way
        (ai_summary.save_summary); this is a read-only display of
        whichever surface generated it last."""
        import ai_summary
        summary = ai_summary.load_summary(self._case_dir, script_name) if self._case_dir else None
        if not summary:
            self._art_ai_summary_label.setText(
                "No AI summary has been generated yet for this report.")
            self._art_ai_summary_view.setMarkdown(
                "Open **AI Summary** from the tree, pick this report, and click "
                "**Generate Summary** to create one. This view shows the result "
                "once one exists — nothing here calls the model itself."
            )
        else:
            generated = _local_date(summary.get("generated_at") or "")
            self._art_ai_summary_label.setText(
                f"Generated {generated or 'unknown date'} — "
                f"{summary['chunk_count']} chunk(s), {summary['total_rows']} row(s) "
                f"of real data went into this. It's an AI-generated narrative, not "
                f"raw evidence — verify anything material against the underlying "
                f"report before relying on it.")
            self._art_ai_summary_view.setMarkdown(summary["text"])
        self._art_stack.setCurrentIndex(5)

    def _art_show_report(self, script_name: str, scope: tuple | None = None,
                         scope_key: str | None = None):
        """*scope*: (where, args, label) limiting the report to a subset,
        e.g. one chat (see _art_show_chat); kept under any typed filter.
        *scope_key*: its saved filled-columns name, when it has one
        (report_columns_store.chat_scope_key)."""
        self._art_scope_key = scope_key
        self._cancel_art_filter_worker()
        self._art_pending_jump = None    # a jump into a previous report is void
        self._art_pending_sort = None
        self._art_scope = scope
        self._art_chat_summary = None
        table = f'artifact_{script_name}'
        try:
            conn = _open_results_db(self._case_dir)
            cur  = conn.execute(f'SELECT * FROM "{table}" LIMIT 0')
            cols = [d[0] for d in cur.description]
            # Rows 1..N, never read: artifact_db.write_artifact_results makes
            # a new table and inserts them in order, so the last rowid is the
            # count. Reading every rowid froze the window 4 s for 500,000
            # messages (2026-11-21). The background extras build counts the
            # rows; a table with gaps is then read in full (_art_extras_done).
            last = conn.execute(f'SELECT max(rowid) FROM "{table}"').fetchone()[0] or 0
            ids  = range(1, last + 1)
        except Exception as exc:
            self.status_bar.showMessage(f"Could not load report: {exc}")
            try:
                conn.close()
            except Exception:
                pass
            return

        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
        self._art_current_mod = mod
        self._art_current_script = script_name
        self._art_current_platform = platform

        # Parser-version banner (see parser_versions.py / Conventions):
        # list_artifacts() above already ran check_version() for every
        # script it loaded, so the store's version for `script_name` is
        # already current — just compare it against whatever version
        # produced THIS report (recorded in run_log at run time).
        self._update_art_version_banner(script_name, platform)
        self._update_art_deleted_link(mod)

        # view_mode = "document" (see artifacts/ios|android/device_info.py):
        # a report whose run() returns ONE row with a single
        # "document_markdown" column renders as prose via QTextBrowser
        # instead of the normal table — everything below this branch
        # (record_source, media columns, filter UI, ArtifactTableModel)
        # only applies to table-shaped reports, so a document report
        # skips it all rather than building table machinery for a table
        # that will never actually be shown. Storage is completely
        # unchanged (write_artifact_results, same as any other parser) —
        # only this render branch differs.
        if mod is not None and getattr(mod, 'view_mode', None) == 'document':
            try:
                row = conn.execute(
                    f'SELECT document_markdown FROM "{table}" LIMIT 1').fetchone()
            except Exception as exc:
                row = None
                self.status_bar.showMessage(f"Could not load report: {exc}")
            conn.close()
            self._art_document_view.setMarkdown(row[0] if row else "*No data.*")
            self._art_stack.setCurrentIndex(6)
            return

        # record_source (see Conventions): a list of {label, file_key,
        # table_field/table, rowid_fields, source_match} entries, one per
        # DB row this report's own rows are actually built from — a joined
        # report has more than one (its own table plus whatever it LEFT
        # JOINed in), and a report merging more than one live query (see
        # source_match / _art_record_sources_for_row) can have entries
        # that only apply to SOME rows. This is the full, unscoped
        # declaration — used as-is only by a carved row's own table-name
        # lookup in _art_load_record_hex; a live row narrows it per its
        # own `source` before the combo is ever populated, which only
        # happens once a row is actually selected (see
        # _on_art_report_row_selected/_art_load_record_hex) — nothing
        # meaningful to show in the combo before that, so it starts
        # empty/hidden here rather than pre-filled with entries that may
        # not even apply to whichever row gets selected first.
        raw_rs = getattr(mod, 'record_source', None) if mod else None
        if isinstance(raw_rs, dict):
            record_sources = [raw_rs]
        elif raw_rs:
            record_sources = list(raw_rs)
        else:
            record_sources = []
        self._art_current_record_sources = record_sources
        self._art_record_source_sticky = {}
        self._hex_record_source_combo.blockSignals(True)
        self._hex_record_source_combo.clear()
        self._hex_record_source_combo.blockSignals(False)
        self._hex_record_source_combo.setVisible(False)

        # Media columns (see media_fields on the parser module): pull every
        # distinct non-empty value now, while conn is still ours and unused
        # by anything else — load_from_db() below transfers ownership to
        # the model, and nothing may safely query it out from under that
        # afterwards.
        # Every distinct media path, for the thumbnails: saved with the
        # report (report_extras 'media'). Reading them here froze the window
        # 2.65 s for 500,000 messages (2026-11-21). A report made before
        # that gets its thumbnails when the background build ends.
        media_fields = list(getattr(mod, 'media_fields', ())) if mod else []
        saved_media = (self._art_extra(script_name, 'media', mod)
                       if any(c in cols for c in media_fields) else {})
        self._art_media_pending = script_name if saved_media is None else None

        # Transfer connection ownership to the model
        self._art_table_model.load_from_db(conn, table, cols, ids)

        # Internal plumbing fields (see hidden_fields in Conventions) — a
        # joined table's raw rowid kept only for the Hex panel's Record
        # mode to look up (record_source), never meant as report content.
        # Must run before set_media_columns(), which indexes in the
        # visible-column space this establishes.
        hidden_fields = set(getattr(mod, 'hidden_fields', ())) if mod else set()
        self._art_table_model.set_hidden_columns(hidden_fields)

        # Raw-value timestamp columns (see timestamp_fields on the parser
        # module) get formatted per the case's UTC/handset/acquisition
        # setting at display time — set_timestamp_formatting must be called
        # AFTER load_from_db, which resets it to empty/None on every load.
        units = getattr(mod, 'timestamp_fields', {}) if mod else {}
        if units:
            def _fmt(raw_value, unit_code):
                # One conversion for reports and the Timeline (timeline.py):
                # s, ms, cocoa_s, cocoa_ns, webkit_us (Chromium: microseconds
                # since 1601-01-01 UTC).
                secs = to_unix_seconds(raw_value, unit_code)
                if secs is None:
                    return str(raw_value)
                return self.format_ts(secs)
            self._art_table_model.set_timestamp_formatting(units, _fmt)
        else:
            self._art_table_model.set_timestamp_formatting({}, None)

        # Raw-value byte-count columns (see byte_fields on the parser
        # module, added 2026-09-15 for artifacts/ios|android/app_report.py
        # — same reasoning as timestamp_fields above: the stored value
        # stays a raw, numerically-sortable int, MB-formatted only at
        # display time. Generalizes what used to be a one-off manual
        # set_byte_columns(["Total Size"]) call hardcoded to the former
        # "Apps" tree node's own list-mode table (see CLAUDE.md's Apps-
        # node Conventions entry) into a declarative convention any report
        # can use, matching timestamp_fields' own shape.
        self._art_table_model.set_byte_columns(list(getattr(mod, 'byte_fields', ())) if mod else [])

        # Media columns: thumbnail delegate per-column (never touches the
        # other columns' normal HighlightDelegate), row height tall enough
        # for a thumbnail, and an async decode pass over every distinct
        # path collected above — see MediaThumbnailDelegate in
        # artifact_media.py and _start_art_media_thumbnails below.
        self._art_media_delegate.show_filename = True
        self._art_table_model.set_media_columns(media_fields)
        self._art_hex_media_field = None   # see _art_resolve_row_attachment
        media_col_idx = self._art_table_model.media_columns()
        for col in range(self._art_table_model.columnCount()):
            self._art_report_view.setItemDelegateForColumn(
                col, self._art_media_delegate if col in media_col_idx
                     else self._art_highlight_delegate)
        self._art_report_view.verticalHeader().setDefaultSectionSize(
            THUMB_CELL_SIZE + 16 if media_col_idx else 80)
        # webpage_thumbnail_fields (optional, e.g. chrome_cache_pages.py's
        # reconstructed_mhtml_path): a still-image decode (ThumbnailWorker)
        # can't produce a meaningful thumbnail for an .mhtml -- it isn't an
        # image at all, it's a page. A module declaring this routes its
        # media_fields thumbnails through WebpageThumbnailRenderer instead
        # (an actual headless-render, see artifact_media.py) — simplifying
        # assumption: the whole media_paths set goes through ONE renderer
        # or the other, never split per-column, since no parser has needed
        # a genuine mix of the two kinds in the same report yet.
        self._art_start_thumbnails(script_name, saved_media or {})

        core_fields = getattr(mod, 'core_fields', None) if mod else None
        # The "Hide likely false positives" box: for a table holding carved
        # rows, a deleted-records report or a report made before main
        # reports went live-only (A-95, 2026-11-21) and not re-run since.
        has_recoverable = 'source' in cols and 'recovered' in cols
        self._setup_report_filter_ui(cols, hidden_fields, script_name, core_fields, has_recoverable)
        self._art_resize_columns()
        self._art_row_label.setText(f"{len(ids):,} rows")
        self._art_stack.setCurrentIndex(1)
        # Apply the default filter state now that the model actually holds
        # this report's rows -- covers both a checked "Hide likely false
        # positives" (the common case, see _setup_report_filter_ui) and a
        # leftover free-text term from... nothing, actually, since the
        # filter box was just cleared above, but _apply_art_filter is the
        # one place that already knows how to combine both correctly, so
        # reusing it here (rather than a parallel one-off query) keeps
        # there being exactly one implementation of "what's currently
        # filtered" instead of two that could drift apart.
        self._apply_art_filter()

    # ── Media columns (thumbnails + full view) ──────────────────────────────

    def _art_start_thumbnails(self, script_name: str, media: dict) -> None:
        """Thumbnails for the open report's media columns, from the saved
        {media column: distinct paths} (report_extras)."""
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
        fields = list(getattr(mod, 'media_fields', ())) if mod else []
        paths = sorted({v for c in fields for v in (media.get(c) or ())})
        if mod and getattr(mod, 'webpage_thumbnail_fields', None):
            self._start_art_webpage_thumbnails(paths)
        else:
            self._start_art_media_thumbnails(paths)

    def _retire_art_media_worker(self):
        worker = getattr(self, '_art_media_thumb_worker', None)
        if worker is not None:
            self._retire_worker(worker)
            self._art_media_thumb_worker = None

    def _start_art_media_thumbnails(self, media_paths: list):
        """Decode a thumbnail for every distinct media-column path in the
        just-loaded report, off the UI thread. Reuses media_viewer's own
        ThumbnailWorker — same zip-reading logic and the
        same on-disk thumbnail cache the Media tab uses (keyed separately
        by thumb size, so this never collides with the Media tab's own
        160px thumbnails)."""
        self._retire_art_media_worker()
        self._retire_art_webpage_worker()
        self._art_media_delegate.set_cache({})
        if not media_paths or not self.zip_path:
            return
        from media_viewer import ThumbnailWorker
        # Filled on the worker's thread at its first lookup: built here it
        # froze the window 0.83 s for 50,000 media paths (2026-11-21).
        zip_info_map = _LazySizes(media_paths, self._adapter.resolve, self.full_metadata)
        worker = ThumbnailWorker(
            self.zip_path, media_paths, self._adapter.resolve, THUMB_CELL_SIZE,
            zip_info_map, cache_dir=self._case_dir)
        worker.thumbnail_ready.connect(self._on_art_media_thumbnail_ready)
        self._art_media_thumb_worker = worker
        worker.start()

    def _on_art_media_thumbnail_ready(self, ui_path, img):
        from PySide6.QtGui import QPixmap
        self._art_media_delegate.set_pixmap(ui_path, QPixmap.fromImage(img))
        self._art_report_view.viewport().update()

    def _retire_art_webpage_worker(self):
        renderer = getattr(self, '_art_webpage_thumb_renderer', None)
        if renderer is not None:
            renderer.stop()
            renderer.deleteLater()
            self._art_webpage_thumb_renderer = None

    def _start_art_webpage_thumbnails(self, media_paths: list):
        """Reconstructed Web Pages' own thumbnail pass — WebpageThumbnailRenderer
        (artifact_media.py) actually renders each .mhtml in a headless
        QWebEngineView rather than decoding bytes, so this is NOT
        ThumbnailWorker/_start_art_media_thumbnails: those paths are local
        filesystem paths (parser-generated, not archive entries), and the
        thing being previewed is a rendered page, not a still image."""
        self._retire_art_media_worker()
        self._retire_art_webpage_worker()
        self._art_media_delegate.set_cache({})
        if not media_paths:
            return
        renderer = WebpageThumbnailRenderer(
            media_paths, THUMB_CELL_SIZE, cache_dir=self._case_dir, parent=self)
        renderer.thumbnail_ready.connect(self._on_art_media_thumbnail_ready)
        self._art_webpage_thumb_renderer = renderer
        renderer.start()

    def _on_art_report_context_menu(self, pos) -> None:
        """Right-click on the report table: Go to Chat (Chat Groups
        summary); Show messages around this one (a messaging report's
        message, in its chat); and Show activity around this time (any row
        with a time; opens the Timeline)."""
        index = self._art_report_view.indexAt(pos)
        if not index.isValid():
            return
        menu = QMenu(self._art_report_view)
        if getattr(self, '_art_chat_summary', None) is not None:
            go = menu.addAction("Go to Chat")
            go.setToolTip("Select this chat under Chat Groups and show its messages")
            go.triggered.connect(lambda _=False, ix=index: self._art_go_to_chat_at(ix))
        else:
            self._art_add_around_action(menu, index)
            self._art_add_replay_action(menu, index)
            self._art_add_timeline_action(menu, index)
        if menu.isEmpty():
            return
        menu.exec(self._art_report_view.viewport().mapToGlobal(pos))

    def _art_add_replay_action(self, menu, index) -> None:
        """"Open replay (scripts on)" on a cache page row: a report that
        declares replay_fields {url, index, time} (Safari / Chrome Cache -
        Pages). The window (app/cache_replay.py) answers every request
        from that report's replay store and fetches nothing."""
        mod = getattr(self, '_art_current_mod', None)
        decl = getattr(mod, 'replay_fields', None) if mod is not None else None
        if not decl:
            return
        try:
            rowid = self._art_table_model._rowids[index.row()]
        except (IndexError, AttributeError):
            return
        table = f'artifact_{self._art_current_script}'
        cols = [decl.get('url'), decl.get('index'), decl.get('time')]
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                have = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
                if not all(c in have for c in cols[:2]):
                    return
                sel = ', '.join(f'"{c}"' if c in have else 'NULL' for c in cols)
                got = conn.execute(f'SELECT {sel} FROM "{table}" WHERE rowid = ?', (rowid,)).fetchone()
        except Exception:
            return
        if not got or not got[0] or not got[1] or not os.path.isfile(got[1]):
            act = menu.addAction("Open replay (scripts on) - no replay store; re-run the report")
            act.setEnabled(False)
            return
        url, index_path, when = got
        try:
            when = float(when) if when not in (None, '') else None
        except (TypeError, ValueError):
            when = None
        act = menu.addAction("Open replay (scripts on)…")
        act.setToolTip("Run the page's own scripts against the phone's cached files only; "
                       "nothing is fetched. A view aid, not the evidence.")
        def _open(_=False, u=url, ix=index_path, t=when):
            import cache_replay
            cache_replay.open_replay(self, ix, u, t)
        act.triggered.connect(_open)
        menu.addSeparator()

    _AROUND_COUNTS = (1, 5, 20)

    def _art_add_around_action(self, menu, index) -> None:
        """"Show messages around this one ▸ ±1 / ±5 / ±20 messages" on a row of
        a messaging report (one with a chat_groups declaration): that
        message's own chat, limited to the N messages before and after it in
        time order, with it selected. Owner request 2026-11-17 (search for a
        message, then see it in context)."""
        mod = getattr(self, '_art_current_mod', None)
        decl = getattr(mod, 'chat_groups', None) if mod is not None else None
        if not decl or not decl.get('key'):
            return
        try:
            rowid = self._art_table_model._rowids[index.row()]
        except (IndexError, AttributeError):
            return
        script = self._art_current_script
        sub = menu.addMenu("Show messages around this one")
        for n in self._AROUND_COUNTS:
            act = sub.addAction(f"±{n} message{'s' if n > 1 else ''}")
            act.triggered.connect(lambda _=False, n=n: self._art_show_messages_around(script, rowid, n))
        menu.addSeparator()

    def _art_show_messages_around(self, script_name: str, rowid, n: int) -> None:
        """The report limited to *rowid*'s chat and the *n* messages either
        side of it, ordered as the chat is (time, then rowid; rows with no
        time last, as ai_summary.load_chat_messages orders them), with
        *rowid* selected. Says so when the row is gone."""
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
        decl = getattr(mod, 'chat_groups', None) or {}
        key_col, time_col = decl.get('key'), decl.get('time')
        table = f'artifact_{script_name}'
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                have = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
                if key_col not in have:
                    return
                got = conn.execute(f'SELECT "{key_col}" FROM "{table}" WHERE rowid = ?', (rowid,)).fetchone()
                if got is None:
                    self.status_bar.showMessage("That message is no longer in the report (re-run since?)")
                    return
                key = got[0]
                if key is None or key == '':
                    where, args = f'("{key_col}" IS NULL OR "{key_col}" = \'\')', []
                else:
                    where, args = f'"{key_col}" = ?', [key]
                order = (f'"{time_col}" IS NULL, "{time_col}", rowid' if time_col in have else 'rowid')
                ids = [r[0] for r in conn.execute(
                    f'SELECT rowid FROM "{table}" WHERE {where} ORDER BY {order}', args)]
                names = [c for c in ([decl['name']] if isinstance(decl.get('name'), str)
                                     else list(decl.get('name') or ())) if c in have]
                label = ''
                if names:
                    row = conn.execute(f'SELECT {", ".join(chr(34) + c + chr(34) for c in names)} '
                                       f'FROM "{table}" WHERE rowid = ?', (rowid,)).fetchone()
                    label = next((str(v) for v in row if v), '')
        except Exception as exc:
            self.status_bar.showMessage(f"Could not show the messages around this one: {exc}")
            return
        i = ids.index(rowid)
        window = ids[max(0, i - n): i + n + 1]
        before, after = i - max(0, i - n), len(window) - 1 - (i - max(0, i - n))
        scope_label = (f"Chat{': ' + label if label else ''} — the selected message and {before} "
                       f"before / {after} after it (±{n}; {len(ids):,} in the chat)")
        self._art_show_report(script_name, scope=(f'rowid IN ({",".join("?" * len(window))})',
                                                  list(window), scope_label))
        # time order (the chat's order), then select: after the view's own
        # filter pass, which would otherwise put rowid order back
        self._art_pending_sort = time_col
        if self._art_filter_worker is not None and self._art_filter_worker.isRunning():
            self._art_pending_jump = rowid
        else:
            self._art_apply_pending_sort()
            self._art_select_report_rowid(rowid)

    def _art_apply_pending_sort(self) -> None:
        col = getattr(self, '_art_pending_sort', None)
        self._art_pending_sort = None
        if not col:
            return
        model = self._art_table_model
        for vc in range(model.columnCount()):
            if model.column_name(vc) == col:
                self._art_report_view.sortByColumn(vc, Qt.SortOrder.AscendingOrder)
                return

    def _art_add_timeline_action(self, menu, index) -> None:
        """"Show activity around this time" for a report row: the clicked
        column if it is a time column, else the row's first Timeline (or
        any) time — see timeline.time_of_row. Names the column it used."""
        import timeline
        mod = self._art_current_mod
        units = getattr(mod, 'timestamp_fields', None) if mod is not None else None
        if not units:
            return
        row = self._art_table_model.row_dict(index.row())
        found = timeline.time_of_row(
            mod, row, self._art_table_model.column_name(index.column()))
        if found is None:
            return
        utc_ms, field = found
        label = getattr(mod, 'name', self._art_current_script)
        act = menu.addAction(f"Show activity around this time ({field}) on the Timeline")
        act.triggered.connect(lambda _=False: self._timeline_show_around(
            utc_ms, f"from {label}, {field}"))
        # Every time column of the row: go to it, or ±1 day around it.
        times = []
        for col, unit in units.items():
            raw = row.get(col)
            secs = timeline.to_unix_seconds(raw, unit)
            if secs is not None and float(raw) != 0:
                times.append((col, int(round(secs * 1000)), f"from {label}, {col}"))
        self._timeline_add_time_menu(menu, times)

    def _art_go_to_chat_at(self, index) -> None:
        """Open the chat on *index*'s row of the Chat Groups summary: select
        it in the Device Artifacts tree (unfolding the sidebar and expanding
        its Chat Groups folder) and show its messages in the table. Owner
        request 2026-10-24; double-click does the same."""
        summary = getattr(self, '_art_chat_summary', None)
        if summary is None or not index.isValid():
            return
        script_name, keys = summary
        key, name = keys[self._art_table_model._rowids[index.row()]]
        if not self._art_sidebar_open.isVisible():
            self._set_art_sidebar_folded(False)
        role = f"{_ART_CHAT}{script_name}\x1f{key}"
        m = self._art_tree_model
        hits = m.match(m.index(0, 0), Qt.ItemDataRole.UserRole, role, 1,
                       Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive)
        label = f"{name} ("
        if hits:
            tree_ix = hits[0]
            parent = tree_ix.parent()
            while parent.isValid():
                self._art_tree_view.expand(parent)
                parent = parent.parent()
            self._art_tree_view.setCurrentIndex(tree_ix)
            self._art_tree_view.scrollTo(tree_ix)
            label = tree_ix.data()
        self._art_show_chat(script_name, key, label)

    def _on_art_report_double_clicked(self, index):
        """Open the full-size image / video-player dialog for a
        media-column cell, and switch the Hex panel's toggle to
        "Attachment" (staying there for subsequent row clicks, same as any
        other toggle change — see _on_art_hex_source_toggled) so what's
        shown matches what the dialog just opened, rather than leaving a
        stale "Record" hex view underneath it. No-op for any non-media
        column.

        Non-modal (.show(), not .exec()) and tracked on self so
        _art_sync_open_media_dialog can keep swapping its content as the
        row selection changes, instead of it blocking the report table —
        a second double-click while one is already open reuses that same
        window (load_content + raise) rather than stacking another."""
        if getattr(self, '_art_chat_summary', None) is not None and index.isValid():
            self._art_go_to_chat_at(index)
            return
        if index.column() not in self._art_table_model.media_columns():
            return
        ui_path = self._art_table_model.data(index) or ''
        if not ui_path:
            return
        data = self._read_zip_bytes(ui_path)
        if data is None:
            self.status_bar.showMessage(
                f"Attachment not found in archive: {ui_path}", 5000)
            return
        # The column's field name, never its header text (which
        # set_header_labels can change): the viewer's bar and the hex
        # panel both key on field names.
        clicked = self._art_table_model.column_name(index.column())
        self._art_hex_media_field = clicked
        self._hex_source_attach_btn.setChecked(True)
        self._load_hex_preview_from_bytes(data, ui_path)
        self._art_hex_active = True
        self.status_bar.showMessage(self._art_hex_status(clicked, ui_path))

        # A row with more than one picture opens in row mode: a bar names
        # every picture, the one on screen is captioned, and the choice
        # is kept as the selection moves (_art_sync_open_media_dialog).
        # A report whose rows are a comparison (media_compare = True on
        # the parser, e.g. Likely Full-screen Views) opens side by side.
        items = self._art_row_media_items(
            self._art_table_model.row_dict(index.row()))
        row_mode = len(items) > 1
        mode = (MediaFullViewDialog.SIDE_BY_SIDE
                if getattr(self._art_current_mod, 'media_compare', False) else clicked)

        dialog = getattr(self, '_art_media_dialog', None)
        if dialog is None or not dialog.isVisible():
            dialog = MediaFullViewDialog(ui_path, data, parent=self)
            dialog.finished.connect(self._on_art_media_dialog_closed)
            dialog.mode_chosen.connect(self._on_art_media_mode_chosen)
            self._art_media_dialog = dialog
            if row_mode:
                dialog.load_row(items, mode)
            dialog.show()
            return
        if row_mode:
            dialog.load_row(items, mode)
        else:
            dialog.load_content(ui_path, data)
        dialog.raise_()
        dialog.activateWindow()

    def _on_art_media_dialog_closed(self, _result=None) -> None:
        self._art_media_dialog = None

    def _art_show_notes(self, script_name: str):
        """Report Notes/Warning page — a script's own `description` (where
        this data comes from, and known reliability caveats), and an
        optional `warning` for something the examiner must read before
        trusting the report. Off the report page itself (see
        _art_show_report) so a long description no longer pushes the table
        down or off-screen. Rendered as rich text (paragraph breaks at
        sentence boundaries, `backtick` spans as monospace) — these
        descriptions are written as one long sentence-dense paragraph in
        the source, which reads fine there but is hard to scan as a wall
        of text in the UI."""
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
        description = getattr(mod, 'description', '') if mod else ''
        warning     = getattr(mod, 'warning', '') if mod else ''

        notes_md = _notes_markdown_path(platform, script_name)
        if notes_md:
            try:
                with open(notes_md, encoding='utf-8') as f:
                    text = f.read()
            except OSError:
                text = None
            if text is not None:
                self._art_notes_browser.setSearchPaths([os.path.dirname(notes_md)])
                self._art_notes_browser.setHtml(_notes_markdown_html(text, warning))
                self._art_notes_scroll.setVisible(False)
                self._art_notes_browser.setVisible(True)
                self._art_stack.setCurrentIndex(3)
                return
        self._art_notes_browser.setVisible(False)
        self._art_notes_scroll.setVisible(True)

        if warning:
            parts = [
                '<div style="font-size:14px; font-weight:600; color:#8a1c1c; '
                'margin-bottom:8px;">⚠️&nbsp; Warning</div>',
                _notes_html_paragraphs(warning),
            ]
            if description:
                parts.append(
                    '<hr style="border:none; border-top:1px solid #e3b3b3; margin:14px 0;">'
                    '<div style="font-weight:600; margin-bottom:6px;">Notes</div>')
                parts.append(_notes_html_paragraphs(description))
            html_body = _notes_court_banner() + ''.join(parts)
            self._art_notes_label.setStyleSheet(
                "background:#fdecea; border:1px solid #d64545; border-radius:4px; "
                "padding:10px 12px; color:#3a1414;")
        else:
            html_body = _notes_court_banner() + (
                        _notes_html_paragraphs(description)
                        if description else
                        '<span style="color:#888888;">No notes declared for this report.</span>')
            self._art_notes_label.setStyleSheet(
                "background: palette(base); border: 1px solid palette(mid); "
                "border-radius: 4px; padding: 10px 12px;")
        self._art_notes_label.setText(html_body)
        self._art_stack.setCurrentIndex(3)

    # ── Validation baseline ─────────────────────────────────────────────────

    def _device_os_string(self) -> str:
        """Best-effort 'Model OS-version' string from this case's own
        device_info table — same source get_case_overview's MCP tool reads.
        Used only as context on a validation diff (see render_diff_text's
        device_os_mismatch note), never as a lookup key."""
        if not self._case_dir:
            return ''
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                rows = dict(db.execute('SELECT field_name, data FROM device_info'))
        except Exception:
            return ''
        model = rows.get('Model', '')
        for key in ('iOS Version', 'Android Version', 'OS Version'):
            if rows.get(key):
                return f"{model} {rows[key]}".strip()
        return model

    def _compute_validation_snapshot(self, script_name: str) -> dict:
        """Schema + folder-structure snapshot for script_name against the
        CURRENTLY OPEN case, reusing that parser's already-extracted files
        under case_dir/artifact_parser_files/<name>/ (no re-extraction —
        this only runs after a parser has already completed once) and this
        case's own self.folder_map (no new zip scan)."""
        from artifact_runner import list_artifacts, _resolve_app_group_base, _parser_files_dir

        platform = 'android' if self._is_android_archive() else 'ios'
        mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
        if mod is None:
            raise ValueError(f"parser module {script_name!r} not found")
        if not hasattr(mod, 'files'):
            raise ValueError("validation baselines only support the multi-file "
                             "(app_path/app_group + files) parser API")

        if hasattr(mod, 'app_path'):
            app_base = mod.app_path.strip('/')
        else:
            app_base = _resolve_app_group_base(mod.app_group, self.guid_to_bundle)
            if app_base is None:
                raise ValueError(f"app group {mod.app_group!r} not present on this device")

        parser_name = getattr(mod, 'name', script_name)
        dest_dir = _parser_files_dir(self._case_dir, parser_name)
        paths = {'_app_base_ui_path': app_base}
        for key, subpath in {**mod.files, **getattr(mod, 'optional_files', {})}.items():
            dest_path = os.path.join(dest_dir, os.path.basename(subpath))
            if os.path.isfile(dest_path):
                paths[key] = dest_path

        schema    = parser_validation.snapshot_schema(paths)
        structure = parser_validation.snapshot_structure(self.folder_map, app_base)
        return {'schema': schema, 'structure': structure}

    def _art_show_validation(self, script_name: str):
        self._art_validation_script_name = script_name
        platform = 'android' if self._is_android_archive() else 'ios'
        key = f'{platform}:{script_name}'
        baseline = validation_store.get(key)

        if baseline is None:
            self._art_validation_view.setPlainText(
                "No validation baseline recorded for this parser yet.\n\n"
                "Use the button above to record THIS case's schema and "
                "folder structure as the reference — only do this against "
                "a case you know is GTD-validated (a known device/app "
                "version the parser's output was actually checked "
                "against), never against real casework.")
            self._art_validation_record_btn.setText(
                "Record This Case as Validation Baseline")
        else:
            try:
                current = self._compute_validation_snapshot(script_name)
            except Exception as exc:
                self._art_validation_view.setPlainText(
                    f"Could not compute this case's current snapshot: {exc}")
                self._art_validation_record_btn.setText("Update Validation Baseline")
                self._art_stack.setCurrentIndex(4)
                return
            diff = parser_validation.diff_snapshot(baseline, current)
            text = parser_validation.render_diff_text(
                diff, baseline, self._device_os_string())
            self._art_validation_view.setPlainText(text)
            self._art_validation_record_btn.setText(
                "Update Validation Baseline (overwrites the recorded one)")
        self._art_stack.setCurrentIndex(4)

    def _on_art_record_validation_baseline(self):
        script_name = self._art_validation_script_name
        if not script_name:
            return
        reply = QMessageBox.question(
            self, "Record Validation Baseline",
            "This overwrites any existing validation baseline for this "
            "parser with a snapshot of THIS case's database schema and "
            "folder structure.\n\n"
            "Only do this against a case you know is GTD-validated — a "
            "known device/app version you trust this parser's output "
            "against — never against real casework.\n\nContinue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            snapshot = self._compute_validation_snapshot(script_name)
        except Exception as exc:
            self.status_bar.showMessage(f"Could not compute snapshot: {exc}", 5000)
            return
        platform = 'android' if self._is_android_archive() else 'ios'
        key = f'{platform}:{script_name}'
        case_label = os.path.basename((self._case_dir or '').rstrip('/')) or '?'
        validation_store.save_baseline(
            key, snapshot, case_label, self._device_os_string())
        self.status_bar.showMessage(
            f"Validation baseline recorded for {script_name}.", 5000)
        self._art_show_validation(script_name)

    # ── Filtering ─────────────────────────────────────────────────────────────

    def _apply_art_filter(self):
        term    = self._art_filter_input.text()
        col_idx = self._art_filter_col.currentData()   # -1 = all columns; see _setup_report_filter_ui
        if col_idx is None:
            col_idx = -1
        total   = self._art_table_model.total_rows

        self._art_active_filter = term
        # Only ever True for a real DB-mode report whose parser declares
        # recoverable_tables (see _setup_report_filter_ui/has_recoverable
        # — the checkbox stays hidden, hence never checked, otherwise), so
        # list-mode filtering below never needs to know about this at all.
        hide_lowconf = (self._art_hide_lowconf_checkbox.isVisible()
                       and self._art_hide_lowconf_checkbox.isChecked())

        scope = getattr(self, '_art_scope', None)
        if not term and not hide_lowconf and not scope:
            self._cancel_art_filter_worker()
            self._art_table_model.clear_filter()
            self._art_row_label.setText(f"{total:,} rows")
            return

        # List-mode (small datasets, e.g. exported files): filter in Python
        if self._art_table_model._conn is None:
            self._cancel_art_filter_worker()
            count = self._art_table_model.filter_rows_inmem(term, col_idx)
            self._art_row_label.setText(f"{count:,} of {total:,} rows")
            return

        # DB mode: run SQLite LIKE (+ the low-confidence exclusion, if
        # checked) on a background thread
        self._cancel_art_filter_worker()
        self._art_filter_btn.setEnabled(False)
        self._art_row_label.setText(f"Filtering {total:,} rows…")

        db_path = os.path.join(self._case_dir, 'caseresults.db')
        worker  = ArtifactFilterWorker(
            db_path,
            self._art_table_model._table,
            self._art_table_model._columns,
            term, col_idx,
            exclude_low_confidence=hide_lowconf,
            scope=(scope[0], scope[1]) if scope else None,
        )
        worker.done.connect(self._on_art_filter_done)
        self._art_filter_worker = worker
        worker.start()

    def _on_art_filter_done(self, rowids: list, where: str, wargs: list):
        self._art_table_model.apply_rowids(rowids, where, wargs)
        total = self._art_table_model.total_rows
        scope = getattr(self, '_art_scope', None)
        prefix = f"{scope[2]} — " if scope and len(scope) > 2 else ""
        self._art_row_label.setText(f"{prefix}{len(rowids):,} of {total:,} rows")
        self._art_filter_btn.setEnabled(True)
        self._art_apply_pending_sort()
        pending = getattr(self, '_art_pending_jump', None)
        if pending is not None:          # a jump waiting for this filter
            self._art_pending_jump = None
            self._art_select_report_rowid(pending)

    def _art_on_sort_busy(self, busy: bool) -> None:
        """Say a report sort is running (it runs in the background; the
        old order stays scrollable until the new one replaces it)."""
        bar = getattr(self, 'status_bar', None)
        if bar is None:
            return
        if busy:
            bar.showMessage("Sorting report…")
        elif bar.currentMessage() == "Sorting report…":
            bar.clearMessage()

    def _cancel_art_filter_worker(self):
        if self._art_filter_worker and self._art_filter_worker.isRunning():
            try:
                self._art_filter_worker.done.disconnect()
            except Exception:
                pass
            release = getattr(self, '_release_worker', None)   # still running: keep it alive
            if release is not None:
                release(self._art_filter_worker)
        self._art_filter_worker = None

    # ── Script / source / files views ─────────────────────────────────────────

    def _art_show_script(self, script_name: str):
        from artifact_runner import _ARTIFACTS_DIR
        platform    = 'android' if self._is_android_archive() else 'ios'
        script_path = os.path.join(_ARTIFACTS_DIR, platform, f"{script_name}.py")
        if not os.path.isfile(script_path):
            self.status_bar.showMessage(f"Script not found: {script_path}")
            return
        try:
            text = pathlib.Path(script_path).read_text(encoding='utf-8')
        except Exception as exc:
            self.status_bar.showMessage(f"Could not read script: {exc}")
            return
        self._art_script_view.setPlainText(text)
        self._art_stack.setCurrentIndex(2)
        self.status_bar.showMessage(f"Script: {script_path}")

    def _art_goto_source(self, script_name: str):
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        modules  = {sn: mod for sn, mod in list_artifacts(platform)}
        mod      = modules.get(script_name)
        if not mod:
            return
        if hasattr(mod, 'app_path') and hasattr(mod, 'files'):
            first_sub = next(iter(mod.files.values()), None)
            if not first_sub:
                return
            first_path = mod.app_path.strip('/') + '/' + first_sub.lstrip('/')
        else:
            target_paths = getattr(mod, 'target_paths', [])
            if not target_paths:
                return
            first_path = target_paths[0]
        parent = '/'.join(first_path.split('/')[:-1])
        self.center_tabs.setCurrentIndex(0)
        self.navigate_tree_to_path(parent)

    def _art_show_files(self, script_name: str):
        from artifact_runner import list_artifacts, safe_folder_name
        platform    = 'android' if self._is_android_archive() else 'ios'
        modules     = {sn: mod for sn, mod in list_artifacts(platform)}
        mod         = modules.get(script_name)
        parser_name = getattr(mod, 'name', script_name) if mod else script_name
        folder      = os.path.join(self._case_dir, 'artifact_parser_files',
                                   safe_folder_name(parser_name))
        if not os.path.isdir(folder):
            self.status_bar.showMessage(f"No exported files for {parser_name}")
            return

        columns = ["Name", "Size (Bytes)", "Modified", "Full Path"]
        rows    = []
        # scandir caches stat info per entry — one directory pass instead of
        # three stat calls per file.
        with os.scandir(folder) as it:
            for entry in sorted(it, key=lambda e: e.name):
                if not entry.is_file():
                    continue
                st    = entry.stat()
                # Local time, explicit offset: this is when the tool
                # extracted the file to local disk — tool provenance, not
                # evidence content, so local (what the examiner expects
                # for "things I did") rather than UTC (reserved for
                # evidence — see CLAUDE.md's Conventions section).
                local  = datetime.fromtimestamp(st.st_mtime).astimezone()
                offset = local.utcoffset() or timedelta(0)
                sign   = '+' if offset >= timedelta(0) else '-'
                hh, mm = divmod(abs(offset).seconds // 60, 60)
                mtime  = f"{local:%Y-%m-%d %H:%M:%S} (UTC{sign}{hh:02d}:{mm:02d})"
                rows.append((entry.name, f"{st.st_size:,}", mtime, entry.path))

        self._art_table_model.load_rows(columns, rows)
        self._art_reset_list_presentation()
        self._setup_report_filter_ui(columns)
        self._art_resize_columns()
        self._art_row_label.setText(f"{len(rows)} file(s)")
        self._art_stack.setCurrentIndex(1)
        self.status_bar.showMessage(f"Exported files — {folder}")

    def _open_artifact_runner(self):
        if not self.zip_path:
            return
        if not self._case_dir:
            QMessageBox.information(self, "No Case Folder",
                                    "A case folder is required to store results.\n"
                                    "Use File → Process Case… to set one first.")
            return
        dlg = ArtifactRunnerDialog(
            zip_path=self.zip_path,
            zip_names=self.zip_names,
            adapter=self._adapter,
            case_dir=self._case_dir,
            is_android=self._is_android_archive(),
            parent=self,
            guid_to_bundle=self.guid_to_bundle,
        )
        dlg.parsers_completed.connect(self._refresh_artifact_tab)
        dlg.parsers_completed.connect(self._on_photo_index_changed)
        dlg.parsers_completed.connect(self._on_attachment_links_changed)
        dlg.exec()

    def _open_ai_summary_dialog(self) -> None:
        """Entry point for the tree's "AI Summary" node (_ART_AI_SUMMARY).
        Builds the list of already-completed reports the same way
        _refresh_artifact_tab enumerates them, then hands off to
        AISummaryDialog for everything else — column selection, chunk
        size/time-gap thresholds, prompt editing, connection settings, and
        running it, all backed by ai_summary.py/ai_summary_store.py (the
        same modules the MCP tools use)."""
        if not self._case_dir:
            QMessageBox.information(self, "No Case Folder",
                                    "A case folder is required for AI Summary.\n"
                                    "Use File → Process Case… to set one first.")
            return
        from artifact_db import list_completed_artifacts
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        try:
            with closing(_open_results_db(self._case_dir)) as case_conn:
                completed = list_completed_artifacts(case_conn)
        except Exception:
            completed = []
        modules = {sn: mod for sn, mod in list_artifacts(platform)}
        reports = sorted(
            ((sn, getattr(modules.get(sn), 'name', sn)) for sn in completed),
            key=lambda t: t[1].lower(),
        )
        dlg = AISummaryDialog(self._case_dir, platform, reports, parent=self)
        dlg.exec()

    # ── Photos.sqlite quick-process offer ─────────────────────────────────────

    @staticmethod
    def _is_ios_media_path(ui_path: str) -> bool:
        """True for the iOS media root or any subfolder, for both Cellebrite
        ('mobile/Media/…') and GrayKey ('private/var/mobile/Media/…')."""
        return ui_path.endswith('mobile/Media') or 'mobile/Media/' in ui_path

    def _photos_db_present(self) -> bool:
        cands = self._adapter.user_candidates(
            'mobile/Media/PhotoData/Photos.sqlite')
        return any(c in getattr(self, 'zip_names', ()) for c in cands)

    def _maybe_offer_photos_processing(self, folder_path: str):
        """When the user first opens an iOS Media folder, offer to run the
        Photos.sqlite parser so the photo columns become available."""
        if getattr(self, '_photos_prompt_shown', False):
            return
        if not folder_path or self._is_android_archive():
            return
        if not self._is_ios_media_path(folder_path):
            return
        if self._photo_index or not self._case_dir:
            return   # already processed, or nowhere to store results
        if not self._photos_db_present():
            return
        self._photos_prompt_shown = True
        ans = QMessageBox.question(
            self, "Process Photo Data",
            "This device's photo library (Photos.sqlite) has not been "
            "processed yet.\n\n"
            "Processing it links each photo to its album, original filename, "
            "creating app, date taken, location and detected faces — shown as "
            "extra columns in the file browser.\n\n"
            "Process the photo metadata now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._run_photos_parser()

    def _run_photos_parser(self):
        from artifact_runner import list_artifacts
        selected = [(sn, m) for sn, m in list_artifacts('ios')
                    if sn == 'photos_metadata']
        if not selected:
            return
        prog = QProgressDialog("Processing Photos.sqlite…", None, 0, 0, self)
        prog.setWindowTitle("Photo Metadata")
        prog.setWindowModality(Qt.WindowModality.WindowModal)
        prog.setMinimumDuration(0)
        prog.setCancelButton(None)
        prog.show()
        self._photos_worker = ArtifactRunnerWorker(
            selected, self.zip_path, self._adapter,
            self._case_dir, 'ios')

        def _done():
            prog.close()
            self._on_photo_index_changed()
            self._refresh_artifact_tab()
            n = len(self._photo_index)
            self.status_bar.showMessage(
                f"Photo metadata processed — {n:,} photos linked", 6000)

        self._photos_worker.done.connect(_done)
        self._photos_worker.start()
