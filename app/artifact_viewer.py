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
import parallel_reports
import time
from artifact_db import write_artifact_results
from PySide6.QtCore import (
    QTimer, Qt, QThread, Signal, Slot, QAbstractTableModel, QModelIndex,
    QSettings, QSize, QSignalBlocker,
)
from PySide6.QtGui import QStandardItemModel, QStandardItem, QFont, QPainter, QColor, QIcon, QPixmap
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QToolButton

from timeline import UNIFIED_LOG_WINDOW_MINUTES, to_unix_seconds
from db_utils import _open_results_db, start_run_log, complete_run_log, load_last_run
from zip_cd_cache import CachedZipView, load as _zcd_load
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
import off_window
import photo_assets
import app_icons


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


# Bookmarks in a report (owner request 2026-12-16): a row bookmarked itself,
# or whose attachment is, is tinted with its group's colour and named in a
# "Bookmarks" column (not stored in the report). LANDED_ROLE: the row a jump
# landed on, outlined until another report or chat is opened or another jump
# is made (never saved).
BOOKMARKS_HEADER = "Bookmarks"
from highlight_delegate import BOOKMARK_COLORS_ROLE, LANDED_ROLE, MEDIA_PATH_ROLE  # noqa: E402  (painted there)
_ROW_TINT_ALPHA = 70          # of 255: the row's tint; the Bookmarks cell is full colour


def load_report_bookmarks(conn: sqlite3.Connection, script: str) -> dict:
    """{rowid: [(group id, group name, colour, "row" | "attachment")]} for
    the report *script*: rows bookmarked themselves (found by their kept
    values, as the Bookmarks tab finds them, so a report run again still
    matches) and rows with a bookmarked attachment
    (artifact_attachment_links). Group order: lowest id first."""
    import json
    import bookmark_records
    from db_utils import BOOKMARK_COLOR_PALETTE
    try:
        groups = {gid: (name, color or BOOKMARK_COLOR_PALETTE[0])
                  for gid, name, color in conn.execute("SELECT id, name, color FROM bookmark_groups")}
    except sqlite3.Error:
        return {}
    out: dict = {}

    def add(rowid, gid, kind):
        if gid in groups and rowid is not None:
            entry = (gid, groups[gid][0], groups[gid][1], kind)
            if entry not in out.setdefault(rowid, []):
                out[rowid].append(entry)
    try:
        for gid, data in conn.execute(
                "SELECT group_id, data FROM bookmark_records WHERE kind = ? AND source = ?",
                (bookmark_records.REPORT_ROW, script)).fetchall():
            add(bookmark_records.find_report_row(conn, script, json.loads(data)), gid, "row")
        for row_id, gid in conn.execute(
                "SELECT DISTINCT l.row_id, e.group_id FROM artifact_attachment_links l "
                "JOIN bookmark_entries e ON e.ui_path = l.ui_path WHERE l.script_name = ?",
                (script,)).fetchall():
            add(row_id, gid, "attachment")
    except sqlite3.Error:
        pass
    for entries in out.values():
        entries.sort(key=lambda e: (e[0], e[3]))
    return out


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
_ART_GROUP  = "__art_group__:"   # app-name node — clicking it shows the Report
_ART_APP_ONLY = "__art_app__:"   # an app node with no overview report: a click opens it out only
_ART_APP_GROUP = "__art_app_group__:"  # multi-report app parent (see app_group_label
                                        # below) — clicking it shows one designated
                                        # member report (the suffix names which script)
_ART_NOTES  = "__art_notes__:"
_ART_SCRIPT = "__art_script__:"
_ART_SOURCE = "__art_source__:"
_ART_FILES  = "__art_files__:"
_ART_VALIDATION = "__art_validation__:"
# Pages that used to be a child of every report. They open from the
# report's right-click menu; the tree keeps the report and its chat groups.
_REPORT_MENU_PAGES = (
    ("Report Notes/Warning", _ART_NOTES),
    ("Script", _ART_SCRIPT),
    ("Source in ZIP", _ART_SOURCE),
    ("Exported Files", _ART_FILES),
    ("Validation", _ART_VALIDATION),
)


def report_menu_entries(script_name: str) -> list[tuple[str, str]]:
    """(label, role) for one report's right-click menu."""
    return [(label, prefix + script_name) for label, prefix in _REPORT_MENU_PAGES]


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


def report_tree_item(label: str, script_name: str, decl, chat_index) -> QStandardItem:
    """One report in the artifact tree. Chat groups are its only children."""
    it = QStandardItem(label)
    it.setEditable(False)
    it.setCheckable(False)
    it.setData(_ART_GROUP + script_name, Qt.ItemDataRole.UserRole)
    it.setFont(QFont("Arial", weight=QFont.Weight.Bold))
    if decl and chat_index:
        it.insertRow(0, [_art_chat_folder(script_name, decl, chat_index)])
    return it


def deleted_tree_label(name: str) -> str:
    """The short tree name of a deleted-records report under its main
    report: "Photos — Deleted & Changed Assets" -> "Assets". The report
    itself keeps its full name (title, Timeline Source, exports)."""
    short = name.split(' — ', 1)[1] if ' — ' in name else name
    for lead in ('Deleted & Changed ', 'Deleted '):
        if short.startswith(lead):
            short = short[len(lead):]
            break
    for tail in (' (iOS)', ' (Android)'):
        if short.endswith(tail):
            short = short[:-len(tail)]
    if not short:
        return name
    # sentence case, as the tree's own words: "Additional Attributes" ->
    # "Additional attributes"; a name in capitals or mixed case (URL,
    # DbMessage) is kept as it is
    words = short.split(' ')
    for i in range(1, len(words)):
        w = words[i]
        core = w.lstrip('(')
        if core[:1].isupper() and core[1:].islower():
            words[i] = w[:len(w) - len(core)] + core.lower()
    short = ' '.join(words)
    return short[:1].upper() + short[1:]


def deleted_folder_label(names) -> str:
    """"Deleted & changed" when any of the reports lists changed records
    too (most do: an earlier version of a row still there), else
    "Deleted"."""
    return 'Deleted & changed' if any('& Changed' in n for n in names) else 'Deleted'


def deleted_tree_item(members) -> QStandardItem:
    """The deleted-records reports [(script_name, name)] of one main
    report, as one tree item under it: one report is that item itself; more
    are a folder (clicking it opens nothing) of short-named reports."""
    folder = deleted_folder_label([n for _sn, n in members])
    if len(members) == 1:
        return report_tree_item(folder, members[0][0], None, None)
    it = QStandardItem(f"{folder} ({len(members)})")
    it.setEditable(False)
    it.setCheckable(False)
    for sn, name in members:
        it.appendRow(report_tree_item(deleted_tree_label(name), sn, None, None))
    return it


def tree_label(label: str, app: str | None, plain_prefix: bool = False) -> str:
    """A report's name under its app node, without the app's own name in
    front: "Photos — Biome Activity" under Photos is "Biome Activity";
    with *plain_prefix* (every report of the app is named "Chrome ...")
    "Chrome Web History" under Chrome is "Web History". Kept whole when
    what is left would not be a name ("Google Messages (SMS/MMS/RCS)")."""
    if not app:
        return label
    for lead in (app + ' — ',) + ((app + ' ',) if plain_prefix else ()):
        rest = label[len(lead):]
        if label.startswith(lead) and rest[:1].isalnum():
            return rest
    return label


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


# moved to parallel_reports (its worker processes use them); same names here
from parallel_reports import (RecordingZipView as _RecordingZipView,  # noqa: E402
                              earlier_capture_warnings as _earlier_capture_warnings)


def _run_seconds_text(seconds) -> str:
    """How long a report took, for the run log ("4.2 s", "2 min 5 s")."""
    if seconds < 60:
        return f"{seconds:.1f} s"
    return f"{int(seconds // 60)} min {int(seconds % 60)} s"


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


def with_required_reports(selected, available):
    """Run an applicable prerequisite before the report that consumes it."""
    ordered = {}
    visiting = set()

    def add(script_name, module):
        if script_name in ordered:
            return
        if script_name in visiting:
            raise ValueError(f"Circular artifact report dependency: {script_name}")
        visiting.add(script_name)
        required = getattr(module, 'requires_report', None)
        if required in available:
            add(required, available[required])
        visiting.remove(script_name)
        ordered[script_name] = module

    for script_name, module in selected:
        add(script_name, module)
    return list(ordered.items())


class ArtifactRunnerWorker(QThread):
    log  = Signal(str)
    done = Signal()
    validate_pages = Signal(list, dict, object, object)

    def __init__(self, selected, zip_path, adapter, case_dir, platform: str,
                guid_to_bundle: dict | None = None):
        super().__init__()
        self._selected        = selected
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
            validation.progress.connect(
                lambda n, total: (n % 25 == 0 or n == total)
                and self.log.emit(f"  Checked {n:,} of {total:,} pages"))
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
        try:
            case_conn = _open_results_db(self._case_dir)
        except Exception as exc:
            self.log.emit(f"Could not open results database: {exc}")
            self.done.emit()
            return

        # CachedZipView (the local .zcd sidecar), never a raw
        # zipfile.ZipFile on the main archive: every use of zip_obj in
        # artifact_runner.py only calls .namelist()/.getinfo() on it and
        # reads bytes through ZipEntry. case_dir is always set for this
        # worker, so the .zcd exists.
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
        earlier = parallel_reports.earlier_captures(infos)

        try:
            required = {getattr(module, 'requires_report', None) for _, module in self._selected}
            available = {}
            if required - {None}:
                from artifact_runner import list_artifacts
                names = zip_obj.namelist()
                for script_name, module in list_artifacts(self._platform):
                    if script_name in required:
                        matches = getattr(module, 'matches_archive_entry', None)
                        if matches is None or any(map(matches, names)):
                            available[script_name] = module
            items = with_deleted_reports(with_required_reports(self._selected, available))
            jobs = parallel_reports.plan_jobs(
                self._platform, items, parallel_reports.last_durations(case_conn))
            if self.parallel and len(jobs) > 1:
                left = self._run_on_pool(case_conn, jobs)
            else:
                left = jobs
            # work several reports of one in-process run share
            # (run_artifact's *shared*)
            shared = {}
            failed = set()
            for job in left:
                for script_name, module in job.items:
                    self._run_here(case_conn, zip_obj, earlier, script_name, module,
                                   shared, failed)
        except Exception as exc:
            self.log.emit(f"\nUnexpected error: {exc}")
        finally:
            case_conn.close()
            # CachedZipView holds no handle of its own (each read opens
            # and closes its own file): nothing to close here. A
            # zip_obj.close() left here once raised in this finally and
            # done was never emitted, so every caller waited forever.

        self.log.emit("\nAll selected parsers finished.")
        self.done.emit()

    # Worker processes for runs of more than one job (parallel_reports.py).
    # False runs every report in this thread, one at a time.
    parallel = True

    def _start_log(self, case_conn, script_name, module):
        try:
            import parser_versions
            version = parser_versions.get_current_version(self._platform, script_name)
            # device_wide parsers (app_report.py) derive has_parser/score
            # from the FULL set of available parsers: a coverage
            # fingerprint beside the per-script version lets the "newer
            # parser version available" banner also catch a DIFFERENT
            # parser having changed (parser_versions.get_coverage_fingerprint).
            fingerprint = (parser_versions.get_coverage_fingerprint(self._platform)
                           if getattr(module, 'device_wide', False) else None)
            return start_run_log(case_conn, f'artifact_{script_name}',
                                 parser_version=version, coverage_fingerprint=fingerprint)
        except Exception:
            return None

    def _report_error(self, case_conn, run_id, error):
        self.log.emit(f"  Error: {error}")
        # The run stays incomplete; its error is kept so the report can say
        # why its rows are from an earlier run (_update_art_version_banner).
        if run_id is not None:
            try:
                case_conn.execute('UPDATE run_log SET notes=? WHERE id=?',
                                  (str(error)[:2000], run_id))
                case_conn.commit()
            except Exception:
                pass

    def _report_done(self, case_conn, script_name, module, run_id, count, seconds=None):
        took = f" ({_run_seconds_text(seconds)})" if seconds is not None else ""
        self.log.emit(f"  Done — {count} rows written{took}.")
        # What opening the report needs (filled columns, media paths, Chat
        # Groups), saved now so opening it never scans every row
        # (report_extras.py).
        if count:
            try:
                import report_extras
                report_extras.build_all(self._case_dir, script_name, module)
            except Exception as exc:
                self.log.emit(f"  Report extras not saved ({exc}); they are "
                              "worked out when the report is opened.")
        if run_id is not None:
            try:
                complete_run_log(case_conn, run_id, processed=count, output_rows=count)
            except Exception:
                pass

    def _write_page_rows(self, case_conn, script_name, module, rows):
        """A cache pages report's rows: the page check (window's web views),
        then written as any report. Returns the count."""
        if rows:
            rows = self._filter_cache_pages(rows, module.replay_fields)
            for row in rows:
                row.pop('preview_validation')
        count = write_artifact_results(case_conn, script_name, rows)
        return count, rows

    def _run_here(self, case_conn, zip_obj, earlier, script_name, module, shared, failed):
        """One report in this thread (a run of one job, or when worker
        processes can't be used)."""
        from artifact_runner import run_artifact, take_open_notes
        prerequisite = getattr(module, 'requires_report', None)
        label = getattr(module, 'name', script_name)
        self.log.emit(f"Running: {label}…")
        reader = _RecordingZipView(zip_obj) if earlier else zip_obj
        run_id = self._start_log(case_conn, script_name, module)
        started = time.monotonic()
        if prerequisite in failed:
            rows, error = [], f"Required report {prerequisite} failed"
        else:
            rows, error = run_artifact(
                script_name, module, self._zip_path, self._adapter,
                case_dir=self._case_dir, zip_obj=reader,
                guid_to_bundle=self._guid_to_bundle, shared=shared)
        if earlier:
            for line in _earlier_capture_warnings(reader.touched, earlier):
                self.log.emit(line)
        for line in take_open_notes():
            self.log.emit(line)
        if error:
            failed.add(script_name)
            self._report_error(case_conn, run_id, error)
            return
        if getattr(module, 'replay_fields', None):
            count, rows = self._write_page_rows(case_conn, script_name, module, rows)
        else:
            count = write_artifact_results(case_conn, script_name, rows)
        self._report_done(case_conn, script_name, module, run_id, count,
                          time.monotonic() - started)
        self._register_attachment_links(case_conn, script_name, module, rows, label)

    def _run_on_pool(self, case_conn, jobs):
        """Run *jobs* on worker processes (parallel_reports.run_job), each
        report's table merged into caseresults.db here as its job finishes.
        Returns the jobs not run (worker processes could not be used): the
        caller runs them here."""
        import pickle
        import shutil
        import tempfile
        from concurrent.futures import as_completed
        from parent_watch import spawn_pool
        try:
            pickle.dumps((self._adapter, self._guid_to_bundle))
        except Exception as exc:
            self.log.emit(f"Running the reports one at a time ({exc}).")
            return jobs
        temp_dir = tempfile.mkdtemp(prefix='.report_parts-', dir=self._case_dir)
        modules = {name: mod for job in jobs for name, mod in job.items}
        workers = parallel_reports.pool_size(len(jobs))
        left = []
        try:
            try:
                pool = spawn_pool(workers)
            except Exception as exc:
                self.log.emit(f"Running the reports one at a time ({exc}).")
                return jobs
            n = sum(len(job.items) for job in jobs)
            self.log.emit(f"Running {n} reports on {workers} worker processes "
                          f"(results are listed as each finishes)…")
            with pool:
                futures = {}
                for job in jobs:
                    spec = {'platform': self._platform, 'names': job.names,
                            'zip_path': self._zip_path, 'case_dir': self._case_dir,
                            'adapter': self._adapter, 'guid_to_bundle': self._guid_to_bundle,
                            'temp_dir': temp_dir, 'failed': []}
                    futures[pool.submit(parallel_reports.run_job, spec)] = job
                for future in as_completed(futures):
                    job = futures[future]
                    try:
                        results = future.result()
                    except Exception as exc:
                        results = [{'name': name, 'error': "the worker process stopped "
                                    f"({type(exc).__name__}: {exc})", 'count': 0,
                                    'log': [], 'seconds': None} for name in job.names]
                    for result in results:
                        self._take_result(case_conn, modules[result['name']], result)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return left

    def _take_result(self, case_conn, module, result):
        """One report a worker process ran: logged, its table merged, its
        run_log row, extras and attachment links saved as _run_here does."""
        from artifact_db import merge_artifact_table
        script_name = result['name']
        label = getattr(module, 'name', script_name)
        self.log.emit(f"Finished: {label}")
        run_id = self._start_log(case_conn, script_name, module)
        if run_id is not None and result.get('seconds') is not None:
            # run_at is when the worker started it, so run_log keeps how
            # long each report takes (parallel_reports.last_durations)
            try:
                started = datetime.now(timezone.utc) - timedelta(seconds=result['seconds'])
                case_conn.execute('UPDATE run_log SET run_at=? WHERE id=?',
                                  (started.strftime('%Y-%m-%dT%H:%M:%S'), run_id))
                case_conn.commit()
            except Exception:
                pass
        for line in result.get('log') or ():
            self.log.emit(line)
        if result.get('error'):
            self._report_error(case_conn, run_id, result['error'])
            return
        try:
            if 'rows' in result:
                count, rows = self._write_page_rows(case_conn, script_name, module, result['rows'])
                links = None
            else:
                count = merge_artifact_table(case_conn, script_name, result['part'])
                rows, links = None, result.get('links')
        except Exception as exc:
            self._report_error(case_conn, run_id, f"saving the report failed: {exc}")
            return
        self._report_done(case_conn, script_name, module, run_id, count, result.get('seconds'))
        if rows is not None:
            self._register_attachment_links(case_conn, script_name, module, rows, label)
        elif result.get('links_error'):
            self.log.emit(f"  Attachment linking skipped: {result['links_error']}")
        else:
            try:
                from db_utils import save_attachment_links
                save_attachment_links(case_conn, script_name, links or [])
                if links:
                    self.log.emit(f"  Linked {len(links)} attachment(s) to this report.")
            except Exception as exc:
                self.log.emit(f"  Attachment linking skipped: {exc}")

    def _register_attachment_links(self, case_conn, script_name: str, module,
                                    rows: list[dict], label: str) -> None:
        """File Browser "Linked Report" column — added 2026-10-12, direct
        request: see app/artifact_db.build_attachment_links' own
        docstring for the full design. Reuses the parser's `media_fields`
        declaration, and must run with this EXACT *rows* list (same
        order) write_artifact_results was just called with, for the
        SAME reason that function's own docstring explains — row_id
        here has to agree with the real table's own freshly-assigned
        rowid. Best effort, 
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
            links = build_attachment_links(script_name, rows, link_fields, label,
                                           getattr(module, 'photo_uuid_fields', None))
            save_attachment_links(case_conn, script_name, links)
            if links:
                self.log.emit(f"  Linked {len(links)} attachment(s) to this report.")
        except Exception as exc:
            self.log.emit(f"  Attachment linking skipped: {exc}")


def parsers_for_case(platform, zip_names, adapter, guid_to_bundle):
    """(available, load_errors): the parser scripts of *platform* whose files
    this archive has, deleted-records reports left out (they run with their
    main report). Qt-free and safe on a worker thread: it tests every parser
    against every archive name, 3.9 s on the IOS17 case, which froze the
    window when the Run Artifact Parsers dialog did it while opening
    (v0.50.150 test, 2026-12-14). _open_artifact_runner runs it off the
    window and keeps the answer for the case."""
    guid_to_bundle = guid_to_bundle or {}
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
                app_base = _resolve_app_group_base(mod.app_group, guid_to_bundle)
                if app_base is None:
                    return False
            elif hasattr(mod, 'app_bundle_id'):
                app_base = _resolve_app_bundle_base(mod.app_bundle_id, guid_to_bundle,
                                                    adapter, zip_names)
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
    return available, load_errors


# The list parsers_for_case gives, kept in casecache.db (blobs) so the Run
# Artifact Parsers dialog opens at once, also on a reopened case: worked out
# in the background when the case has opened (_art_find_runner_parsers).
_RUNNER_LIST_KEY = 'artifact_runner_parsers'
_RUNNER_LIST_VERSION = 1


def runner_list_ident(platform, zip_names, adapter, guid_to_bundle):
    """What the saved list depends on: the archive's file list (the file
    table, named per parse, and its counts), the adapter's layout, the GUID
    map and every script of the platform (name, size, time). None when the
    file list is not a file table: then nothing is saved."""
    table = getattr(zip_names, 'table', None)
    if table is None or not getattr(table, 'path', None):
        return None
    import hashlib
    from artifact_runner import _scripts_signature
    return hashlib.sha1(repr((
        _RUNNER_LIST_VERSION, platform, os.path.basename(table.path),
        table.n_files, len(zip_names),
        getattr(adapter, 'format', None), getattr(adapter, 'user_prefix', None),
        getattr(adapter, 'sys_prefix', None), getattr(adapter, 'old_layout', None),
        sorted(repr(kv) for kv in (guid_to_bundle or {}).items()),
        _scripts_signature(platform))).encode()).hexdigest()


def parsers_for_case_saved(case_dir, platform, zip_names, adapter, guid_to_bundle):
    """parsers_for_case, from the list saved for this case when it still
    matches (runner_list_ident), else worked out and saved. Qt-free, for a
    worker thread."""
    import json
    from artifact_runner import load_artifacts
    from db_utils import _open_cache_db, load_blob, save_blob
    ident = runner_list_ident(platform, zip_names, adapter, guid_to_bundle) if case_dir else None
    if ident is not None:
        try:
            with closing(_open_cache_db(case_dir)) as db:
                raw = load_blob(db, _RUNNER_LIST_KEY, ident)
        except Exception:
            raw = None
        if raw is not None:
            try:
                names = set(json.loads(raw))
                all_artifacts, load_errors = load_artifacts(platform)
                available = [(sn, m) for sn, m in all_artifacts if sn in names]
                if len(available) == len(names):
                    return available, load_errors
            except Exception:
                pass
    matched = parsers_for_case(platform, zip_names, adapter, guid_to_bundle)
    if ident is not None:
        try:
            with closing(_open_cache_db(case_dir)) as db:
                save_blob(db, _RUNNER_LIST_KEY, ident,
                          json.dumps([sn for sn, _m in matched[0]]).encode())
        except Exception:
            pass
    return matched


class ArtifactRunnerDialog(QDialog):
    parsers_completed = Signal()

    def __init__(self, zip_path, zip_names, adapter, case_dir,
                 is_android, parent=None, guid_to_bundle: dict | None = None,
                 matched=None):
        super().__init__(parent)
        self.setWindowTitle("Run Artifact Parsers")
        self.setMinimumSize(620, 640)
        self._worker = None
        self._guid_to_bundle = guid_to_bundle or {}

        platform = 'android' if is_android else 'ios'
        self._platform = platform

        if matched is None:
            matched = parsers_for_case(platform, zip_names, adapter, self._guid_to_bundle)
        available, load_errors = matched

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
            companions = list(getattr(mod, 'deleted_reports', None) or ())
            n_unref = sum(1 for d in companions if getattr(d, 'unreferenced_of', None))
            n_deleted = len(companions) - n_unref
            extra = [f"{n} {kind} report{'s' if n > 1 else ''}"
                     for n, kind in ((n_deleted, 'deleted-records'), (n_unref, 'unreferenced-files')) if n]
            if extra:
                label += f"  (+ {' and '.join(extra)})"
            it = QTreeWidgetItem(owner, [label, ""])
            it.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                        | Qt.ItemFlag.ItemIsSelectable)
            deleted = list(getattr(mod, 'deleted_reports', None) or ())
            if deleted:
                it.setToolTip(0, "Runs with its deleted-records reports (one per table) and files no row names: "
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
        self._sync_required_reports()
        tree.itemChanged.connect(lambda *_: self._sync_required_reports())

        pick = QHBoxLayout()
        for text, state in (("Tick all", Qt.CheckState.Checked),
                            ("Untick all", Qt.CheckState.Unchecked)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, st=state: self._set_all_checked(st))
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

    def _set_all_checked(self, state):
        with QSignalBlocker(self._tree):
            for item, _, _ in self._checkboxes:
                item.setCheckState(0, state)

    def _sync_required_reports(self):
        items = {name: item for item, name, _ in self._checkboxes}
        available = {name: module for _, name, module in self._checkboxes}
        selected = [(name, module) for item, name, module in self._checkboxes
                    if item.checkState(0) == Qt.CheckState.Checked]
        with QSignalBlocker(self._tree):
            for name, _ in with_required_reports(selected, available):
                items[name].setCheckState(0, Qt.CheckState.Checked)

    def _run(self):
        self._sync_required_reports()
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


class RedFlagsWorker(QThread):
    """Red flags of one chat_groups report, scored in chat_flags' worker
    process (seconds on a big phone; a QThread doing it would starve the GUI
    of the GIL) and kept in casecache.db."""
    done = Signal(str, str, str, object)      # case_dir, script, fingerprint, flags or None

    def __init__(self, case_dir, script_name, platform, missing, fp, parent=None):
        super().__init__(parent)
        self._args = (case_dir, script_name, platform, missing, fp)

    def run(self):
        case_dir, script_name, platform, missing, fp = self._args
        flags = None
        try:
            import chat_flags
            flags = chat_flags.compute_in_process(case_dir, script_name, platform, missing)
            chat_flags.cache_put(case_dir, script_name, fp, flags)
        except Exception as exc:
            try:
                import startup_log
                startup_log.message('warning', f"red flags for {script_name} failed: {exc}")
            except Exception:
                pass
        self.done.emit(case_dir, script_name, fp, flags)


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


def _art_version_banner_text(case_dir, script_name, platform, device_wide):
    """(banner text, button text or None) for a report's version banner, or
    None for no banner (ArtifactViewerMixin._update_art_version_banner): the
    last run ended badly or found no rows; a newer parser version; or, for a
    device_wide parser, parsers added or updated since. Off the window."""
    try:
        with closing(_open_results_db(case_dir)) as db:
            last_run = load_last_run(db, f'artifact_{script_name}')
    except Exception:
        return None
    if not last_run:
        return None
    # The rows on screen are from an EARLIER run when the last run ended
    # with an error (it writes nothing), or found no rows before
    # write_artifact_results removed the table in that case. Said first and
    # plainly: the examiner must not take them as current.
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
        return (f"{what} The rows below are from an earlier run, not from the last one.",
                "Run again")
    current_version = parser_versions.get_current_version(platform, script_name)
    used_version = last_run.get('parser_version')
    # used_version is None for a report run before this feature existed, or
    # if recording it failed at run time (start_run_log is best-effort) —
    # nothing to honestly compare against, so stay quiet rather than claim
    # an update is available when we can't say from what.
    if current_version is not None and used_version is not None and current_version > used_version:
        changelog = parser_versions.get_changelog_entry(platform, script_name, current_version)
        note = changelog or "No changelog has been recorded for this update."
        return (f"A newer version of this parser is available "
                f"(v{used_version} → v{current_version}). {note}", None)
    # device_wide coverage-staleness check — only meaningful for a parser
    # that declares device_wide (app_report.py).
    if not device_wide:
        return None
    used_fingerprint = last_run.get('coverage_fingerprint')
    if used_fingerprint is None:
        return None
    if parser_versions.get_coverage_fingerprint(platform) == used_fingerprint:
        return None
    return ("A parser script has been added or updated since this report "
            "last ran — has_parser/score/category may be out of date. "
            "Re-run to refresh against the current parser coverage.", None)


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
        self._art_tree_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._art_tree_view.customContextMenuRequested.connect(self._on_art_tree_context_menu)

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
        # only the rows bookmarked themselves or by an attachment; shown
        # when this report has any (_art_load_bookmarks)
        self._art_bookmarked_only = QCheckBox("Bookmarked only")
        self._art_bookmarked_only.setToolTip(
            "Only rows that are bookmarked, or whose attachment is (see the Bookmarks column)")
        self._art_bookmarked_only.toggled.connect(self._on_art_bookmarked_only)
        self._art_bookmarked_only.setVisible(False)
        report_filter_row.addWidget(self._art_bookmarked_only)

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
        self._art_media_delegate.wanted.connect(self._on_art_thumbs_wanted)
        self._art_thumb_pages = False      # the report's media are web pages
        self._art_thumbs_asked = []        # the batch being made now
        self._art_thumb_repaint = QTimer(self._art_report_view)
        self._art_thumb_repaint.setSingleShot(True)
        self._art_thumb_repaint.setInterval(60)
        self._art_thumb_repaint.timeout.connect(
            lambda: self._art_report_view.viewport().update())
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
        # Wraps, as _art_row_label: one line as wide as its text made the
        # window 3,364 px for SMS Messages (2026-12-11).
        self._art_deleted_link.setWordWrap(True)
        self._art_deleted_link.setMinimumWidth(1)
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
        # for scripts with long descriptions). Opened from the report's
        # right-click menu.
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

        # Document page — a report declaring view_mode = "document" (e.g.
        # artifacts/ios|android/device_info.py) renders as prose/markdown
        # here instead of the normal table.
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
        self._art_stack.addWidget(document_page)            # 5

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
        self._hex_record_part_combo.currentIndexChanged.connect(self._on_art_record_part_chosen)

    def _on_art_hex_source_toggled(self, *_args) -> None:
        """Re-load hex for whatever row is currently selected under the
        newly-chosen mode/source — so flipping Record/Attachment, or
        picking a different joined-record source, updates the panel
        immediately instead of waiting for the next row click. Takes
        *_args so it can be connected to either buttonClicked (passes the
        button) or currentIndexChanged (passes an int) without a wrapper
        per signal."""
        self._art_set_record_parts([])      # set again by a Record load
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
        self._art_reset_thumbnails(pages=self._art_thumb_pages)
        dialog = getattr(self, '_art_media_dialog', None)
        if dialog is not None:
            dialog.close()   # _on_art_media_dialog_closed clears the reference
        self._clear_art_hex()
        self._art_current_mod = None
        self._art_current_record_sources = []
        self._art_record_source_sticky = {}
        self._hex_record_source_combo.setVisible(False)
        self._hex_record_part_combo.setVisible(False)
        # {tree role: report module}: which items get an app icon
        # (_art_set_icons). Names only: an item object kept here outlives
        # the model's clear() and was freed twice (a crash in Keyword
        # Search after the tree was rebuilt, 2026-12-08).
        self._art_icon_roles = {}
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
                if "airdrop_unified_logs" in completed and "airdrop_files" in completed:
                    columns = {row[1] for row in case_conn.execute('PRAGMA table_info("artifact_airdrop_files")')}
                    if "log_record_id" in columns:
                        # The combined report now covers these log records.
                        # Keep the old table for any saved row references.
                        completed.remove("airdrop_unified_logs")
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

        # A deleted-records report (deleted_of, A-95) sits under the report
        # it came from, not beside it; on its own only when that report has
        # no table (it ran and found no live rows).
        deleted_of_main: dict = {}
        for sn in completed:
            # deleted_of, or "under" in the category store: a report of its
            # own that lists deleted items of another (Google Messages'
            # deleted conversations, from the audit tables)
            main = (getattr(modules.get(sn), 'deleted_of', None)
                    or artifact_categories.tree_parent(platform, sn))
            if main and main in completed:
                deleted_of_main.setdefault(main, []).append(sn)
        in_tree = [sn for sn in completed
                   if not any(sn in v for v in deleted_of_main.values())]

        def _build_report_item(script_name, with_icon=True, app=None, plain_prefix=False):
            mod   = modules.get(script_name)
            label = artifact_categories.tree_name(platform, script_name, mod)
            label = tree_label(label, app, plain_prefix)
            decl = getattr(mod, 'chat_groups', None) if mod else None
            # From the index saved with the report (report_extras), never
            # the summary itself: building it here froze case open 17 s
            # for 500,000 messages (2026-11-21). A report made before the
            # index was saved gets its folder when the background build
            # ends (_art_extras_done). Clicking the report opens it;
            # notes, script, the zip source, exported files and validation
            # are its right-click menu (report_menu_entries).
            index = self._art_extra(script_name, 'chat_index', mod) if decl else None
            group = report_tree_item(label, script_name, decl, index)
            deleted = deleted_of_main.get(script_name)
            if deleted:
                group.appendRow(deleted_tree_item(sorted(
                    ((sn, getattr(modules.get(sn), 'name', sn)) for sn in deleted),
                    key=lambda m: m[1].lower())))
            if with_icon:
                self._art_icon_roles[_ART_GROUP + script_name] = mod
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
                platform, [(sn, modules.get(sn)) for sn in in_tree]):
            n = sum(len(members) for _app, members in apps)
            cat_item = _item(f"{cat}  ({n})")
            cat_item.setFont(bold)
            for app, members in apps:
                if app:
                    # arrange() puts the overview first. Clicking the app
                    # opens a report only when one is named its overview
                    # (Chrome Web History, Photos Metadata); otherwise it
                    # only opens out (Google Files: no report is the app).
                    overview = members[0][0]
                    if artifact_categories.is_overview(platform, *members[0]):
                        role = _ART_APP_GROUP + overview
                    else:
                        role = _ART_APP_ONLY + app
                    app_item = _item(f"{app} ({len(members)})", role)
                    app_item.setFont(bold)
                    # the app's icon on the app, not on each of its reports
                    self._art_icon_roles[role] = modules.get(overview)
                    # "Chrome Web History" under Chrome is "Web History" when
                    # every report of the app is named "Chrome ..."
                    names = [artifact_categories.tree_name(platform, sn, m) for sn, m in members]
                    plain = (len(names) > 1 and all(n.startswith(app + ' ') for n in names)
                             and not any(n.startswith(app + ' — ') for n in names))
                    for script_name, _m in members:
                        app_item.appendRow(_build_report_item(
                            script_name, with_icon=False, app=app, plain_prefix=plain))
                    cat_item.appendRow(app_item)
                else:
                    cat_item.appendRow(_build_report_item(members[0][0]))
            root.appendRow(cat_item)
            self._art_tree_view.setExpanded(self._art_tree_model.indexFromItem(cat_item), True)
        self._art_set_icons()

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

    def _art_set_icons(self) -> None:
        """Each report's (or app's) own icon, read from the phone
        (app_icons.py), on the tree items the last build named
        (_art_icon_roles). Only the apps that have a report are read, once
        per case, on a worker thread; until they arrive (or for an app the
        phone holds no icon of) the item has none. Items without one get a
        blank of the same size, so names line up. The items are found
        afresh in the model each time, never kept."""
        roles = getattr(self, '_art_icon_roles', None) or {}
        icons, owners = self._art_app_icons(list(roles.values()))
        if not icons:
            return
        blank = getattr(self, '_art_blank_icon', None)
        if blank is None:
            pm = QPixmap(app_icons.ICON_PX, app_icons.ICON_PX)
            pm.fill(Qt.GlobalColor.transparent)
            blank = self._art_blank_icon = QIcon(pm)
        root = self._art_tree_model.invisibleRootItem()
        for c in range(root.rowCount()):                 # category
            cat = root.child(c)
            for a in range(cat.rowCount()):              # app or report
                item = cat.child(a)
                level = [item] + [item.child(r) for r in range(item.rowCount())]
                for it in level:                         # its reports
                    mod = roles.get(it.data(Qt.ItemDataRole.UserRole))
                    if mod is not None or it.data(Qt.ItemDataRole.UserRole) in roles:
                        it.setIcon(icons.get(app_icons.report_app_id(mod, owners)) or blank)
        # Deleted-records reports, chat folders and chats under a report
        # are left without one: only an app or a report on its own has an
        # icon (_art_icon_roles names only those).

    def _art_app_icons(self, mods):
        """({app id: QIcon}, {app group: bundle id}) for the apps of *mods*
        (the reports in the tree), or what is known so far while
        app_icons.ensure reads the rest on a worker thread (_art_set_icons
        runs again when they arrive)."""
        case = self._case_dir
        memo = getattr(self, '_art_icons', None)
        if memo is None or memo[0] != case:
            memo = self._art_icons = (case, {}, {}, set())
        _case, icons, owners, asked = memo
        decl = {(getattr(m, 'app_bundle_id', None), getattr(m, 'app_path', None),
                 getattr(m, 'app_group', None), getattr(m, 'icon_app_id', None))
                for m in mods if m is not None}
        new = decl - asked
        if not case or not new:
            return icons, owners
        asked |= new
        zip_path, adapter, folder_map = self.zip_path, self._adapter, self.folder_map
        android = self._is_android_archive()
        wanted_mods = [m for m in mods if m is not None]

        def work():
            groups = {}
            if not android:
                from db_utils import _open_cache_db, load_app_registry
                with closing(_open_cache_db(case)) as db:
                    groups = app_icons.group_owners(load_app_registry(db))
            ids = {app_icons.report_app_id(m, groups) for m in wanted_mods} - {None}
            infos = _zcd_load(zip_path, case)
            view = CachedZipView(zip_path, infos) if infos is not None else None

            def read(ui_path):
                if view is None:
                    return None
                try:
                    with view.open(adapter.resolve(ui_path)) as f:
                        return f.read()
                except Exception:
                    return None
            return app_icons.ensure(case, android, folder_map, read, ids), groups

        def done(result):
            memo_now = getattr(self, '_art_icons', None)
            if self._case_dir != case or memo_now is None or memo_now[0] != case:
                return
            pngs, groups = result
            for app_id, png in pngs.items():
                pm = QPixmap()
                if png and pm.loadFromData(png, 'PNG'):
                    memo_now[1][app_id] = QIcon(pm)
            memo_now[2].update(groups)
            self._art_set_icons()

        off_window.run('app icons', work, done=done)
        return icons, owners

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
        worker_before = self._art_filter_worker
        scan_detail = False
        if script_name == "airdrop_files":
            with closing(_open_results_db(self._case_dir)) as db:
                columns = {row[1] for row in db.execute('PRAGMA table_info("artifact_airdrop_files")')}
                if "rule_labels" in columns:
                    record = db.execute(
                        'SELECT rule_labels FROM artifact_airdrop_files WHERE rowid = ?', (report_rowid,)
                    ).fetchone()
                    scan_detail = bool(record and record[0] in ("Scanning mode", "AirDrop scanning mode"))
        if scan_detail:
            self._art_show_report(
                script_name, scope=("rowid = ?", (report_rowid,), "Scanning mode from the Timeline"),
                scope_key="airdrop_scan_detail",
            )
        else:
            self._art_show_report(script_name)

        group_item = self._art_find_tree_item_by_role(_ART_GROUP + script_name)
        if group_item is not None:
            self._art_tree_view.setCurrentIndex(
                self._art_tree_model.indexFromItem(group_item))

        self._art_select_once_shown(report_rowid, worker_before)

    def _art_select_once_shown(self, report_rowid, worker_before) -> None:
        """Select *report_rowid* once the view just opened has its rows.
        Opening a report or a chat starts its default filter in a background
        ArtifactFilterWorker; when that finishes it resets the table's rows,
        which wiped a selection made here first (found 2026-10-23: the row
        was selected, then cleared one event-loop pass later). A filter
        started by this opening (*worker_before* is the one there was) may
        already have finished with its result still on its way, so "is one
        running" is not the test (a chat's filter is that quick: the row
        was selected among the report's 60 rows, then the chat's 22 came
        and cleared it, 2026-12-16)."""
        if self._art_filter_worker is not None and self._art_filter_worker is not worker_before:
            self._art_pending_jump = report_rowid
            return
        self._art_select_report_rowid(report_rowid)

    def _art_chat_key_column(self, script_name: str):
        """The column a messaging report names its chats by (its
        `chat_groups` declaration's "key"), or None for a report without
        chats. Read from the report itself, so every messaging report gets
        "Open row in its chat" without code of its own."""
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
        return (getattr(mod, 'chat_groups', None) or {}).get('key')

    def _art_jump_to_chat_row(self, script_name: str, report_rowid) -> None:
        """Like _art_jump_to_report_row, into the row's own chat: the chat
        (from the row's value in the declared key column) is selected under
        the report's Chat Groups and shown, then the row is selected in it.
        A report without chats opens whole."""
        col = self._art_chat_key_column(script_name)
        if not col:
            self._art_jump_to_report_row(script_name, report_rowid)
            return
        with closing(_open_results_db(self._case_dir)) as db:
            got = db.execute(f'SELECT "{col}" FROM "artifact_{script_name}" WHERE rowid = ?',
                             (report_rowid,)).fetchone()
        if got is None:
            self.status_bar.showMessage(
                "That row is no longer in the report (it was run again since); open the report "
                "and search it again.", 8000)
            return
        key = "" if got[0] is None else str(got[0])
        self.center_tabs.setCurrentIndex(3)
        worker_before = self._art_filter_worker
        role = f"{_ART_CHAT}{script_name}\x1f{key}"
        m = self._art_tree_model
        hits = m.match(m.index(0, 0), Qt.ItemDataRole.UserRole, role, 1,
                       Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive)
        label = key or "(no chat)"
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
        self._art_select_once_shown(report_rowid, worker_before)

    def _art_load_bookmarks(self, script_name: str) -> None:
        """The open report's bookmarked rows: their tint, the Bookmarks
        column and the "Bookmarked only" box (shown when there are any).
        A few small queries, on the window thread."""
        model = self._art_table_model
        bm = {}
        if model._conn is not None and getattr(self, '_case_dir', None):
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    bm = load_report_bookmarks(db, script_name)
            except Exception:
                bm = {}
        model.set_bookmarks(bm)
        box = self._art_bookmarked_only
        box.setVisible(bool(bm))
        if not bm and box.isChecked():
            box.blockSignals(True)
            box.setChecked(False)
            box.blockSignals(False)
        model.set_bookmarked_only(box.isChecked() and bool(bm))

    def _art_refresh_bookmarks(self) -> None:
        """A bookmark was added, removed or recoloured: the open report
        shows it at once (rows stay as they are unless "Bookmarked only")."""
        model = getattr(self, '_art_table_model', None)
        table = getattr(model, '_table', '') if model is not None else ''
        if not table.startswith('artifact_'):
            return
        self._art_load_bookmarks(table[len('artifact_'):])
        if self._art_bookmarked_only.isChecked():
            self._apply_art_filter()

    def _on_art_bookmarked_only(self, on: bool) -> None:
        self._art_table_model.set_bookmarked_only(on)
        self._apply_art_filter()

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
        self._art_table_model.set_landed(report_rowid)     # outlined until you move on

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
        self._art_set_record_parts([])

    def _show_art_hex_message(self, message: str) -> None:
        """Explanatory placeholder in the Hex panel (e.g. "Record location
        not available for this parser yet") instead of stale bytes or the
        generic default text — still counts as Artifact-viewer-owned
        content for _clear_art_hex's purposes, so leaving the tab/report
        resets it the same as real hex content would."""
        self._clear_hex_preview(message)
        self._art_hex_active = True
        # The status bar still named the previous row's file and offset
        # (e.g. a WAL offset shown for a Wi-Fi row): clear a location line.
        sb = getattr(self, 'status_bar', None)
        if sb is not None and '  —  offset: ' in sb.currentMessage():
            sb.clearMessage()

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

    def _art_plist_entry_hex(self, data: bytes, ui_path: str, key) -> None:
        """A row built from one top-level entry of a plist (record_source
        `plist_key_field`, any plist report, no offsets stored by the
        parser): the hex view at that entry (plist_spans), and the Text tab
        with the decoded plist at its key, since in a binary plist the
        entry's values are separate objects around the file (B-103)."""
        import plist_spans
        span = plist_spans.top_level_spans(data).get(key) if key else None
        if span is None:
            self._show_art_hex_message(f"No top-level entry {key!r} in {ui_path}")
            return
        self._load_hex_preview_from_bytes_at(data, ui_path, span[0], span[1])
        self._art_hex_active = True
        self.status_bar.showMessage(
            f"{ui_path}  —  offset: {span[0]:,}  (plist entry {key}; decoded in the Text tab)")
        self._art_text_at_key(data, ui_path, key)

    def _art_text_at_key(self, data: bytes, ui_path: str, key) -> None:
        """The Text tab holds the decoded plist, scrolled to the row's
        top-level key. Labelled as decoded, not the file's bytes."""
        import json
        text = self._render_as_text(data, ui_path) if key else None
        if not text:
            return
        self.text_label.setText(f"{ui_path}  (decoded plist, not the file's bytes)  at {key}")
        self.text_view.setPlainText(text)
        # a top-level key: json.dumps(indent=2) puts it two spaces in
        needle = '\n  ' + json.dumps(key, ensure_ascii=False) + ': '
        at = text.find(needle)
        if at < 0:
            return
        at += 3
        from PySide6.QtGui import QTextCursor
        cursor = self.text_view.textCursor()
        cursor.setPosition(at)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfLine, QTextCursor.MoveMode.KeepAnchor)
        self.text_view.setTextCursor(cursor)
        self.text_view.centerCursor()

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
        self._art_set_record_parts([])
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
        # row_dict hands every column back as text: 'False' is a string,
        # truthy, so a live deletion-log row in a deleted report went down
        # this carved path and failed on its empty offset (B-103)
        recovered = str(row.get('recovered')).strip().lower() in ('true', '1')
        if recovered and row.get('raw_offset') not in (None, ''):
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
            if 'plist_key_field' in rs:
                self._art_plist_entry_hex(data, ui_path, row.get(rs['plist_key_field']))
                return
            try:
                offset = int(row.get(rs.get('offset_field', 'raw_offset')))
            except (TypeError, ValueError):
                # plist, XML and protobuf reports record the row's place in
                # its file since 2026-12-19 (B-103); an older run did not
                self._show_art_hex_message(
                    f"This row's position inside {ui_path} is not recorded. "
                    "Run the report again to record it.")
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
        main, main_path = data, ui_path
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
        overflow_note = ""
        if loc.get('overflows'):
            # B-08: the overflow pages, each its own part (main file or WAL)
            import sqlite_recovery
            parts, status = sqlite_recovery.overflow_parts(
                main, wal, loc.get('file', 'main'), loc['abs_offset'])
            files = {'main': (main, main_path), 'wal': (wal, main_path + '-wal')}
            choices = [(f"Record cell ({os.path.basename(ui_path)})",
                        (data, ui_path, loc['abs_offset'], loc['length']))]
            for i, part in enumerate(parts, 1):
                buf, path = files[part['file']]
                choices.append((f"Overflow {i} of {len(parts)}: page {part['page']}"
                                f"{' (WAL)' if part['file'] == 'wal' else ''}",
                                (buf, path, part['abs_offset'], part['length'])))
            self._art_set_record_parts(choices)
            overflow_note = (f"  (record continues on {len(parts)} overflow page"
                             f"{'s' if len(parts) != 1 else ''}: choose them beside Record"
                             f"{'' if status == 'complete' else f'; chain stopped: {status}'})")
        self.status_bar.showMessage(f"{ui_path}  —  offset: {loc['abs_offset']:,}{overflow_note}")

    def _art_set_record_parts(self, choices: list) -> None:
        """Fill (or hide, for none) the Part chooser: [(label, (data,
        ui_path, offset, length))], the first being the record's cell."""
        combo = self._hex_record_part_combo
        combo.blockSignals(True)
        combo.clear()
        for label, where in choices:
            combo.addItem(label, where)
        combo.setCurrentIndex(0 if choices else -1)
        combo.blockSignals(False)
        combo.setVisible(bool(choices))

    def _on_art_record_part_chosen(self, index: int) -> None:
        where = self._hex_record_part_combo.itemData(index)
        if not where:
            return
        data, ui_path, offset, length = where
        self._load_hex_preview_from_bytes_at(data, ui_path, offset, length)
        self._art_hex_active = True
        self.status_bar.showMessage(
            f"{ui_path}  —  offset: {offset:,}  ({self._hex_record_part_combo.itemText(index)})")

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
            self._art_reset_thumbnails()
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

    def _art_red_flags(self, script_name: str, chats: list | None = None) -> dict:
        """{chat key: chat_flags result} for a chat_groups report (each with
        its chat 'name'), or {} while they are worked out in the background
        (_art_flags_pending is then True; the page or chat on show is
        refreshed when they arrive) or can't be (never breaks the page).
        Kept in memory and in casecache.db under chat_flags.fingerprint (the
        report's rows, keyword lists), so a page or
        chat opens at once after the first time. Until 2026-11-17 this
        re-scored every message on the GUI thread on every click: its key
        held the case databases' file times, which change all the time.
        *chats*: the Chat Groups summary when the caller has it."""
        try:
            import chat_flags
            from artifact_runner import list_artifacts
            fp = chat_flags.fingerprint(self._case_dir, script_name)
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
            worker = RedFlagsWorker(self._case_dir, script_name, platform, missing, fp, self)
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
        """Put the red flags in the bottom Text tab: one chat's (*key*) with
        its key messages in context, or every chat ranked when *key* is
        None (the Chat Groups folder)."""
        import chat_flags
        import chat_messages
        self._art_summary_text_target = (script_name, key)
        flags = self._art_red_flags(script_name)
        pending = self._art_flags_pending(script_name)
        sep = "\n\n" + "═" * 70 + "\n\n"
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
                            chat = chat_messages.load_chat_messages(
                                self._case_dir, script_name, decl,
                                getattr(mod, 'timestamp_fields', {}) or {}, only_key=key).get(key) or {}
                            self._art_one_chat_memo = (ck, chat)
                except Exception:
                    chat = {}
            name = (flags.get(key) or {}).get("name") or chat.get("name") or "this chat"
            parts = []
            if pending:
                parts.append("RED FLAGS — being worked out in the background; this text "
                             "updates when done.")
            elif chat:
                parts.append(chat_flags.report_text(name, chat["messages"], flags.get(key)))
            self._load_text_preview(sep.join(parts), f"Red flags — {name}")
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
            parts.append("\n".join(lines))
        self._load_text_preview(sep.join(parts), "Red flags")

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
        self._art_expand_clicked(index)
        role_val = index.data(Qt.ItemDataRole.UserRole)
        if not role_val:
            return
        self._art_open_role(role_val, index.data())

    def _on_art_tree_context_menu(self, pos) -> None:
        """Right-click a report: its notes, script, zip source, exported
        files and validation. A click still opens the report. Chat groups
        and other rows have no menu here."""
        index = self._art_tree_view.indexAt(pos)
        if not index.isValid():
            return
        role_val = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(role_val, str) or not role_val.startswith(_ART_GROUP):
            return
        script_name = role_val[len(_ART_GROUP):]
        self._art_tree_view.setCurrentIndex(index)
        menu = QMenu(self._art_tree_view)
        for label, role in report_menu_entries(script_name):
            menu.addAction(label).triggered.connect(
                lambda _checked=False, r=role: self._art_open_role(r))
        menu.exec(self._art_tree_view.viewport().mapToGlobal(pos))

    def _art_expand_clicked(self, index) -> None:
        """A click on an app, a report or a folder opens it out, and a
        report's "Deleted & changed" folder with it, so its deleted reports
        show. The Chat Groups folder stays as it is (it can hold thousands
        of chats)."""
        view = getattr(self, '_art_tree_view', None)
        model = index.model() if hasattr(index, 'model') else None
        if view is None or model is None or not model.hasChildren(index):
            return
        view.expand(index)
        for r in range(model.rowCount(index)):
            child = model.index(r, 0, index)
            if child.data(Qt.ItemDataRole.UserRole) is None and model.hasChildren(child):
                view.expand(child)

    def _art_open_role(self, role_val, label=None):
        """Open the report, chat or page a tree role names."""
        self._clear_art_hex()
        self._art_chat_summary = None
        if role_val.startswith(_ART_GROUP):
            self._art_show_report(role_val[len(_ART_GROUP):])
        elif role_val.startswith(_ART_APP_GROUP):
            self._art_show_report(role_val[len(_ART_APP_GROUP):])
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
            self._art_show_chat(script_name, key, "" if label is None else label)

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
                    state = (f'ran {when}: no files found that no row names'
                             if getattr(deleted, 'unreferenced_of', None)
                             else f'ran {when}: no deleted or changed records found')
                elif last:
                    state = 'its last run did not finish (Tools ▸ Run Artifact Parsers)'
                else:
                    state = 'not run yet (Tools ▸ Run Artifact Parsers)'
                parts.append(f'"{name}": {state}')
        heading = ('Deleted and changed records, and files no row names: '
                   if any(getattr(d, 'unreferenced_of', None) for d in reports)
                   else 'Deleted and changed records: ')
        self._art_deleted_link.setText('Live rows only. ' + heading + '; '.join(parts) + '.')
        self._art_deleted_link.setVisible(True)

    def _art_open_deleted_report(self, script_name: str) -> None:
        item = self._art_find_tree_item_by_role(_ART_GROUP + script_name)
        if item is None:
            return
        index = item.index()
        parent = index.parent()        # it sits under its main report
        while parent.isValid():
            self._art_tree_view.expand(parent)
            parent = parent.parent()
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
        # Worked out off the window (_art_version_banner_text: the run log
        # and the parser versions, 28 ms a click, 2026-12-05); shown if the
        # same report is still open when it lands.
        self._art_version_banner.setVisible(False)
        self._art_version_update_btn.setText("Update")
        mod = self._art_current_mod
        case_dir = self._case_dir
        device_wide = bool(getattr(mod, 'device_wide', False))

        def show(got):
            if got is None:
                return
            text, button = got
            self._art_version_banner_label.setText(text)
            if button:
                self._art_version_update_btn.setText(button)
            self._art_version_banner.setVisible(True)
        off_window.run('report version banner', _art_version_banner_text,
                       case_dir, script_name, platform, device_wide, done=show,
                       still_valid=lambda: (self._case_dir == case_dir
                                            and self._art_current_script == script_name))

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
            self._art_stack.setCurrentIndex(5)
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
        elif 'source_path' in cols and 'raw_offset' in cols:
            # rows from a shared reader carry where they came from
            # (segb_records.STANDARD_COLUMNS): Record hex with no declaration
            record_sources = [{"label": "Record", "ui_path_field": "source_path"}]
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
        # where each row's bytes are: plumbing for Record hex, never a column
        hidden_fields |= {'raw_offset', 'raw_length', 'raw_rowid'}
        self._art_table_model.set_hidden_columns(hidden_fields)
        self._art_table_model.set_header_labels(getattr(mod, 'column_labels', {}) or {})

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
        # for a thumbnail; the delegate asks for the pictures on screen
        # (MediaThumbnailDelegate in artifact_media.py, _on_art_thumbs_wanted).
        self._art_media_delegate.show_filename = True
        self._art_table_model.set_media_columns(media_fields)
        uuid_fields = [c for c in (getattr(mod, 'photo_uuid_fields', ()) if mod else ()) if c in cols]
        if uuid_fields:
            self._art_table_model.set_media_id_columns(uuid_fields, self._art_photo_file)
            self._art_load_photo_files()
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
        self._art_load_bookmarks(script_name)
        self._apply_art_filter()

    # ── Media columns (thumbnails + full view) ──────────────────────────────

    def _art_start_thumbnails(self, script_name: str, media: dict) -> None:
        """Set up the open report's thumbnails. None is made here: the
        delegate asks for the ones on screen (_on_art_thumbs_wanted)."""
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        mod = {sn: m for sn, m in list_artifacts(platform)}.get(script_name)
        self._art_reset_thumbnails(
            pages=bool(mod and getattr(mod, 'webpage_thumbnail_fields', None)))

    def _art_reset_thumbnails(self, pages: bool = False) -> None:
        """A new table is shown: drop the last one's pictures and work.
        *pages*: its media are web pages, rendered (WebpageThumbnailRenderer),
        not decoded."""
        self._retire_art_media_worker()
        self._retire_art_webpage_worker()
        self._art_thumb_pages = pages
        self._art_thumbs_asked = []
        self._art_media_delegate.set_cache({})
        self._art_report_view.viewport().update()

    def _retire_art_media_worker(self):
        worker = getattr(self, '_art_media_thumb_worker', None)
        if worker is not None:
            self._retire_worker(worker)
            self._art_media_thumb_worker = None

    def _art_load_photo_files(self) -> None:
        """The Photos ZUUID -> files lookup (photo_assets, from the Photos
        Metadata report) for a report's photo_uuid_fields pictures, read
        off the window, then those cells repaint (B-102)."""
        case_dir = self._case_dir
        if not case_dir:
            return

        def read(case_dir):
            with closing(_open_results_db(case_dir)) as conn:
                return photo_assets.zuuid_files(conn) or {}

        def done(files):
            self._art_zuuid_files = (case_dir, files)
            self._art_table_model.refresh_media_ids()
        off_window.run('report photo files', read, case_dir, done=done,
                       still_valid=lambda: self._case_dir == case_dir)

    def _art_photo_file(self, zuuid) -> str:
        """The asset's own file in this extraction, or '' (none found, or
        the lookup not read yet)."""
        held = getattr(self, '_art_zuuid_files', None)
        if not held or held[0] != self._case_dir or not zuuid:
            return ''
        files = getattr(self, 'full_metadata', None) or {}
        for path, note in held[1].get(str(zuuid).strip().upper(), ()):
            if not note and path in files:
                return path
        return ''

    def _on_art_thumbs_wanted(self, paths: list) -> None:
        """Make the thumbnails of the cells on screen, one batch at a time,
        off the UI thread. A batch still being made is left to finish; the
        repaint at its end asks for whatever is on screen by then. Same
        on-disk thumbnail cache as the Media tab (keyed by thumb size)."""
        if self._art_thumbs_asked or not self.zip_path:
            return
        self._art_thumbs_asked = paths
        if self._art_thumb_pages:
            renderer = getattr(self, '_art_webpage_thumb_renderer', None)
            if renderer is None:
                renderer = WebpageThumbnailRenderer(
                    [], THUMB_CELL_SIZE, cache_dir=self._case_dir, parent=self)
                renderer.thumbnail_ready.connect(self._on_art_media_thumbnail_ready)
                renderer.thumbnail_failed.connect(self._on_art_media_thumbnail_failed)
                renderer.finished_all.connect(self._on_art_thumbs_done)
                self._art_webpage_thumb_renderer = renderer
            renderer.request(paths)
            return
        from media_viewer import ThumbnailWorker
        worker = ThumbnailWorker(
            self.zip_path, paths, self._adapter.resolve, THUMB_CELL_SIZE,
            _LazySizes(paths, self._adapter.resolve, self.full_metadata),
            cache_dir=self._case_dir)
        worker.thumbnail_ready.connect(self._on_art_media_thumbnail_ready)
        worker.thumbnail_failed.connect(self._on_art_media_thumbnail_failed)
        worker.finished.connect(self._on_art_thumbs_done)
        self._art_media_thumb_worker = worker
        worker.start()

    def _on_art_media_thumbnail_ready(self, ui_path, img):
        from PySide6.QtGui import QPixmap
        self._art_media_delegate.set_pixmap(ui_path, QPixmap.fromImage(img))
        if not self._art_thumb_repaint.isActive():
            self._art_thumb_repaint.start()      # one repaint for many pictures

    def _on_art_media_thumbnail_failed(self, ui_path, _why):
        self._art_media_delegate.set_pixmap(ui_path, None)

    def _on_art_thumbs_done(self) -> None:
        worker = getattr(self, '_art_media_thumb_worker', None)
        if worker is not None and worker.isRunning():
            return      # an older batch's end, arriving late
        for p in self._art_thumbs_asked:
            if not self._art_media_delegate.has_result(p):
                self._art_media_delegate.set_pixmap(p, None)    # never asked for again
        self._art_thumbs_asked = []
        self._art_thumb_repaint.start()

    def _retire_art_webpage_worker(self):
        renderer = getattr(self, '_art_webpage_thumb_renderer', None)
        if renderer is not None:
            renderer.stop()
            renderer.deleteLater()
            self._art_webpage_thumb_renderer = None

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
            self._art_add_unified_log_action(menu, index)
            self._art_add_bookmark_action(menu, index)
        if menu.isEmpty():
            return
        menu.exec(self._art_report_view.viewport().mapToGlobal(pos))

    def _art_add_bookmark_action(self, menu, index) -> None:
        """Bookmark ▸ group for the selected report rows (or the clicked one).
        Only a report stored in the case database: its rows have rowids and
        values to keep (bookmark_records)."""
        model = self._art_table_model
        script = self._art_current_script
        if getattr(model, '_conn', None) is None or not script or not hasattr(self, '_record_bookmark_submenu'):
            return
        rows = sorted({ix.row() for ix in self._art_report_view.selectionModel().selectedRows()}
                      | {index.row()})
        mod = self._art_current_mod

        def records():
            import bookmark_records
            return [bookmark_records.report_row_record(script, mod, model.row_dict(r), model._rowids[r])
                    for r in rows if r < len(model._rowids)]
        menu.addSeparator()
        self._record_bookmark_submenu(menu, records)

    def _art_add_unified_log_action(self, menu, index) -> None:
        if not getattr(self._art_current_mod, 'unified_log_context', False):
            return
        row = self._art_table_model.row_dict(index.row())
        timestamp = to_unix_seconds(row.get('timestamp'), 's')
        if timestamp is None:
            return
        raw_action = menu.addAction(
            f"Show Unified Logs ±{UNIFIED_LOG_WINDOW_MINUTES:g} minutes on the Timeline"
        )
        raw_action.triggered.connect(lambda _=False: self._timeline_show_unified_window(
            round(timestamp * 1000), self._art_current_mod.name
        ))
        action = menu.addAction("Show selected Unified Logs around this time (±1 minute)")
        action.setToolTip("Open records retained by the case's Unified Log scan near this timestamp.")
        action.triggered.connect(
            lambda _=False: self._art_show_unified_log_context(timestamp, row.get('log_record_id')))

    def _art_show_unified_log_context(self, timestamp, log_record_id) -> None:
        script = 'unified_log_important'
        table = 'artifact_unified_log_important'
        where = 'CAST("timestamp" AS REAL) BETWEEN ? AND ?'
        bounds = (timestamp - 60, timestamp + 60)
        target = None
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                columns = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
                if 'timestamp' not in columns:
                    self.status_bar.showMessage("Run Unified Logs — Selected Records to show log context.")
                    return
                if log_record_id and 'log_record_id' in columns:
                    target = db.execute(
                        f'SELECT rowid FROM "{table}" WHERE {where} AND log_record_id = ?',
                        (*bounds, log_record_id),
                    ).fetchone()
        except sqlite3.Error as exc:
            self.status_bar.showMessage(f"Could not read Unified Log context: {exc}")
            return
        from report_columns_store import WHOLE_REPORT
        self._art_show_report(
            script, scope=(where, bounds, "Selected Unified Logs within ±1 minute"),
            scope_key=WHOLE_REPORT,
        )
        group = self._art_find_tree_item_by_role(_ART_GROUP + script)
        if group is not None:
            self._art_tree_view.setCurrentIndex(self._art_tree_model.indexFromItem(group))
        self._art_pending_sort = 'timestamp'
        if target:
            self._art_pending_jump = target[0]
        if self._art_filter_worker is None or not self._art_filter_worker.isRunning():
            self._art_apply_pending_sort()
            if target:
                self._art_pending_jump = None
                self._art_select_report_rowid(target[0])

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
        time last, as chat_messages.load_chat_messages orders them), with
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
        # this very row on the Timeline (its rowid is the Timeline's report_rowid)
        rowids = getattr(self._art_table_model, '_rowids', None) or []
        prefer = ({'script': self._art_current_script, 'rowid': rowids[index.row()]}
                  if index.row() < len(rowids) and self._art_table_model._conn is not None else None)
        act = menu.addAction(f"Show activity around this time ({field}) on the Timeline")
        act.triggered.connect(lambda _=False: self._timeline_show_around(
            utc_ms, f"from {label}, {field}", prefer=prefer))
        # Every time column of the row: go to it, or ±1 day around it.
        times = []
        for col, unit in units.items():
            raw = row.get(col)
            secs = timeline.to_unix_seconds(raw, unit)
            if secs is not None and float(raw) != 0:
                times.append((col, int(round(secs * 1000)), f"from {label}, {col}"))
        self._timeline_add_time_menu(menu, times, prefer=prefer)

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
        sql_scope = (scope[0], scope[1]) if scope else None
        if (self._art_columns_script_name == "airdrop_files"
                and "rule_labels" in self._art_table_model._columns
                and self._art_scope_key != "airdrop_scan_detail"):
            condition = """COALESCE("rule_labels", '') NOT IN ('Scanning mode', 'AirDrop scanning mode')"""
            sql_scope = (f"({sql_scope[0]}) AND {condition}", sql_scope[1]) if sql_scope else (condition, ())
        if not term and not hide_lowconf and not sql_scope:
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
            scope=sql_scope,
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
        self._art_find_runner_parsers(show=True)

    def _art_find_runner_parsers(self, show: bool) -> None:
        """Which parsers this archive has, off the window: from the list
        saved in casecache.db (parsers_for_case_saved), else worked out
        (it tests every parser against every archive name: 3.9 s on IOS17)
        and saved. Kept for the session too. Called when the case has
        opened (show=False), so the dialog opens at once, and by the menu
        (show=True); a menu click while it is on its way shows the dialog
        when it arrives."""
        if not self.zip_path or not self._case_dir:
            return
        from artifact_runner import _scripts_signature
        is_android = self._is_android_archive()
        platform = 'android' if is_android else 'ios'
        zip_names, guid_map = self.zip_names, self.guid_to_bundle
        key = (self._case_dir, id(zip_names), len(zip_names), platform,
               len(guid_map or ()), _scripts_signature(platform))
        kept = getattr(self, '_art_runner_matched', None)
        if kept is not None and kept[0] == key:
            if show:
                self._show_artifact_runner(is_android, kept[1])
            return
        if show:
            self._art_runner_wanted = key     # this case's list only
        if getattr(self, '_art_runner_pending', None) == key:
            if show:
                self.status_bar.showMessage("Finding the reports this case has…")
            return                                  # already on its way
        self._art_runner_pending = key
        if show:
            self.status_bar.showMessage("Finding the reports this case has…")
        adapter, case_dir = self._adapter, self._case_dir

        def done(matched):
            self._art_runner_pending = None
            self._art_runner_matched = (key, matched)
            if getattr(self, '_art_runner_wanted', None) == key:
                self._art_runner_wanted = None
                self.status_bar.clearMessage()
                self._show_artifact_runner(is_android, matched)

        def failed(exc):
            self._art_runner_pending = None
            if getattr(self, '_art_runner_wanted', None) == key:
                self._art_runner_wanted = None
                self.status_bar.clearMessage()
                QMessageBox.warning(self, "Run Artifact Parsers",
                                    f"Could not work out which reports this case has:\n{exc}")

        off_window.run('artifact runner parsers', parsers_for_case_saved,
                       case_dir, platform, zip_names, adapter, guid_map,
                       done=done, failed=failed,
                       still_valid=lambda: self._case_dir == case_dir)

    def _show_artifact_runner(self, is_android, matched):
        dlg = ArtifactRunnerDialog(
            zip_path=self.zip_path,
            zip_names=self.zip_names,
            adapter=self._adapter,
            case_dir=self._case_dir,
            is_android=is_android,
            parent=self,
            guid_to_bundle=self.guid_to_bundle,
            matched=matched,
        )
        dlg.parsers_completed.connect(self._refresh_artifact_tab)
        dlg.parsers_completed.connect(self._on_photo_index_changed)
        dlg.parsers_completed.connect(self._on_attachment_links_changed)
        dlg.exec()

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
