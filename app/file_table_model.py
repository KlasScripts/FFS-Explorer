"""The File Browser's table model (FileTableModel): rows, columns and their tooltips, sorting, and the metadata column names it shares with the window. Moved from ffs-explorer.py."""
import file_browser_presets
import nested_archive
import off_window
from bg_pools import _BG_POOL
from file_table import any_set as _ft_any_set
from functools import partial
from operator import itemgetter
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont


# File Browser columns for app/media_metadata_scan.py's EXIF/video-
# container metadata — added 2026-10-11, direct request ("get all the
# exif and add it as ad[d]itional columns"). "(EXIF)" suffix on every
# one — direct choice when this overlap was flagged: iOS's Photos.sql
# already provides Taken/Camera/GPS (the _PHOTO_HEADERS above) for
# Photos-indexed images specifically; these columns instead come from
# the file's OWN bytes directly and apply to every Picture/Graphic/
# Video file in scope, Photos-indexed or not — keeping the existing
# names unchanged (never renamed to disambiguate) avoids touching
# anything already shipped/saved in a report or column layout.
_EXIF_HEADERS = ['Taken (EXIF)', 'Camera (EXIF)', 'GPS (EXIF)',
                 'Duration (EXIF)', 'Dimensions (EXIF)', 'Software (EXIF)',
                 'Orientation (EXIF)', 'Other Metadata (EXIF)']


# Acquisition-time hashes recorded by GrayKey for every file (not folders) —
# added 2026-10-20, direct request: hashes "without any work", e.g. for a
# Project VIC export. Parsed by app/adapters/graykey.py from the S2/S1/MD
# extra-field blocks (ASSUMPTIONS.md A-73). "(GrayKey)" in each header keeps
# them apart from duplicate detection's own computed "MD5" column. Each is
# shown only when this archive carries it (self._meta_col_keys, set in
# on_metadata_ready) — CTF26 records SHA-256 only, IOS18 all three.
_ACQ_HASH_HEADERS = {'sha256': 'SHA-256 (GrayKey)', 'sha1': 'SHA-1 (GrayKey)',
                     'md5': 'MD5 (GrayKey)'}


# Columns shown straight from a per-file metadata key, each only when this
# archive has it (self._meta_col_keys, set in on_metadata_ready). "Capture"
# (added 2026-10-20, ASSUMPTIONS.md A-72): "1 of 2" / "2 of 2" on every copy
# of a path GrayKey wrote more than once; the earlier copies also carry
# "[capture k of n]" in their name (zip_cd_cache.capture_alias).
# "Notes" (2026-11-19): short facts about how the tool found or read a file,
# one column for all of them instead of a column per fact; each source sets
# 'notes' on its own entries ('; ' between notes). So far: embedded-media
# hits (embedded_media_hits.notes, e.g. a plist image referenced in several
# places). Tool-written and rebuilt with the case, never the examiner's own.
_META_COL_HEADERS = {'capture': 'Capture', **_ACQ_HASH_HEADERS,
                     'source_url': 'Source URL',   # media extracted from a web cache record
                     'notes': 'Notes'}


def _meta_col_keys_for(data: dict) -> tuple:
    """Which _META_COL_HEADERS keys *data* carries. A full scan of every
    entry (~0.4 s on an 830k-entry archive), so ZipMetadataWorker runs it
    before metadata_ready instead of the GUI thread (see _ui_extras)."""
    return tuple(k for k in _META_COL_HEADERS if _ft_any_set(data, k))


# A File Browser cell counts as "no data" when blank, or '---' (a timestamp
# that isn't set). '0' is real data (e.g. a zero-byte file's size).
_NO_DATA_VALUES = frozenset(('', '---'))


_FILTER_CHUNK = 8000   # rows processed per frame during incremental filter


_HEADER_TOOLTIPS: dict[str, str] = {
    'Created': 'btime — file birth time (when first created)',
    'Changed': 'ctime — last metadata change (permissions, ownership, or content write)',
    'Modified': 'mtime — last content write',
    'Taken':         'Photos.sqlite — when the photo was taken (ZDATECREATED; from EXIF, not a filesystem date)',
    'Added':         'Photos.sqlite — when the photo was added to this device\'s library (ZADDEDDATE); a large gap from Taken means it was received/imported, not captured here',
    'Original Name': 'Photos.sqlite — filename before any rename by the Photos library',
    'ZUUID':         'Photos.sqlite ZASSET.ZUUID — the asset\'s own unique id in the Photos library, '
                     'as other records name it (e.g. Biome photo activity). Not the app-container UUID',
    'Album':         'Photos.sqlite — album(s) containing this asset',
    'Flags':         'Triage categories derived from Labels (Weapon, Document, Vehicle…) plus Minor (face) from the face-age estimate. A review aid for prioritising images — NOT detection; Apple does not classify drugs or abuse material. Edit photo_flags.json (next to the app) to customise.',
    'Labels':        'psi.sqlite — Apple\'s scene/object classification (e.g. Dog, Beach, Receipt)',
    'Origin':        'Photos.sqlite ZIMPORTEDBY — how the photo entered this library, naming the source: Back/Front Camera = captured on this device; an app name (WhatsApp, Instagram…), AirDrop, Messages, Safari or Screenshot = arrived another way',
    'Camera':        'Photos.sqlite — EXIF camera make and model; a model differing from the device suggests an imported/received photo',
    'Place':         'Photos.sqlite — reverse-geocoded location recorded by Apple',
    'GPS':           'Photos.sqlite — latitude, longitude (blank if no GPS data)',
    'Faces':         'Photos.sqlite — number of faces Apple detected in the image',
    'Face Ages':     'Photos.sqlite — Apple\'s age estimate per detected face (e.g. Adult ×2, Child)',
    'Status':        'Photos.sqlite — Favorite, Hidden and/or Recently Deleted (in trash, not yet purged) state',
}


def _sorted_rows_and_lists(all_rows: list, rows: list, steps, flags: dict):
    """_sorted_rows, plus FileTableModel's flagged-rows state
    ([flagged file paths, file count] of the visible rows) and visible
    path list in the new order, all on the background thread."""
    new_all, new_rows = _sorted_rows(all_rows, rows, steps)
    files = [r for r in new_rows if r[2] < 0]
    flag_state = [[r[1] for r in files if flags.get(r[1])], len(files)]
    return new_all, new_rows, flag_state, [r[1] for r in new_rows]


def _sorted_rows(all_rows: list, rows: list, steps) -> tuple[list, list]:
    """(all_rows, rows) sorted by *steps* [(key, descending)], least
    significant first, each stable: the same order list.sort gives. Run on
    a background thread (FileTableModel._start_sort): the keys are made in
    Python, and the sort is off_window.sorted_chunked, so Python's lock is
    never held for long (one list.sort of
    1.56 million rows holds it the whole time). *rows* (the visible ones,
    a subsequence of *all_rows* in the same order) come out in the new
    order of all_rows."""
    order = list(range(len(all_rows)))
    for key, rev in steps:
        keys = [key(all_rows[i]) for i in order]
        merged = off_window.sorted_chunked(range(len(keys)), key=keys.__getitem__, reverse=rev)
        order = [order[j] for j in merged]
    new_all = [all_rows[i] for i in order]
    if len(rows) == len(all_rows):
        return new_all, list(new_all)
    visible = {id(r) for r in rows}
    return new_all, [r for r in new_all if id(r) in visible]


class FileTableModel(QAbstractTableModel):
    """Lightweight table model backed by a plain Python list.
    Dramatically faster than QStandardItemModel for large row counts:
    no per-cell QStandardItem allocation, sort() runs as a native
    Python list sort, and filtering is incremental (chunked per frame)
    so the visible row count decreases live while filtering runs."""

    filter_progress = Signal(int, int)   # (visible, total)
    filter_done     = Signal(int, int)   # (visible, total)
    # (ui_path, is_folder, checked) — the new far-left tickbox column's own
    # checkbox toggle, added 2026-09-26 (see the class-level _checked_paths
    # docstring below); FastZipBrowser._on_file_row_check_toggled is the
    # one connected slot, in _set_file_model.
    check_toggled   = Signal(str, bool, bool)
    sort_busy       = Signal(bool)       # a background sort started / ended

    _GREY_COLOR        = QColor(Qt.GlobalColor.darkGray)
    _BOLD_FONT         = QFont("Arial", weight=QFont.Weight.ExtraBold)
    _BOLD_ITALIC_FONT  = QFont("Arial", weight=QFont.Weight.ExtraBold, italic=True)

    # Research-status styling callbacks (ui_path -> QColor|None / str|None),
    # injected by _set_file_model so every model construction site gets them.
    _research_fg  = None
    _research_tip = None
    # A nested archive's DOS-only time (nested_archive.MDATE_LOCAL): local,
    # zone unknown. Shown orange with a tooltip, sorted after real times.
    _local_time_tip = None
    _LOCAL_TIME_COLOR = QColor('#e07b00')

    # {ui_path: ["#rrggbb", ...]} for the Name column's own background
    # tint — every group color a file belongs to, in group-id order
    # (db_utils.load_bookmark_colors_multi), injected by _set_file_model
    # the same way as the research callbacks above. Added 2026-09-26,
    # direct request: "can the filename cell for the bookmarked file in
    # backgroud be the colour of the bookmark[?] so when you look at the
    # files in the folder you can see the bookmark against the other
    # files" — the right-click "Select Bookmarked Files" action (see that
    # method's own docstring) selects a bookmark's CONTAINING folder(s),
    # not the individual files, so browsing into one of those folders
    # shows the bookmarked file mixed in with every other real file
    # there; this is what lets it still stand out. A single-color list
    # renders as a plain tint; 2+ colors render as hard-edged equal
    # bands (see the BackgroundRole branch below) — added 2026-10-07,
    # direct report after a file bookmarked into two groups silently
    # only showed its EARLIEST group's color, making the other
    # membership invisible at a glance.
    _bookmark_colors: dict = {}

    def __init__(self, headers, parent=None):
        super().__init__(parent)
        self._headers  = list(headers)
        self._all_rows = []   # all rows, never modified by filtering
        self._rows     = []   # currently visible (filtered) rows
        # Bumped whenever _rows changes (rows added, filtered, sorted), so a
        # list worked out from the visible rows (cached()) is reused until
        # then: on 2.19 million rows the Media Browser's tab-switch check
        # took 10 s every switch (2026-11-21).
        self._rows_version = 0
        self._derived: dict = {}
        self._sort_gen = 0           # the newest sort (_start_sort)
        # A per-row flag (the Media Browser's "is this media"), worked out as
        # rows are added, so a tab switch only reads it (set_row_flagger).
        self._row_flagger = None
        self._row_flags_key = None
        self._row_flags: dict = {}
        # The visible flagged paths and file count, kept as rows are added or
        # filtered in (_note_visible_added); None after a sort or a new flag
        # key, worked out again on the next read (flagged_rows).
        self._flag_state = None
        # The visible rows' paths in order, kept the same way, for
        # row_of_path: building it on the first lookup took 2 s on 1.56
        # million rows (2026-11-21). None after a sort.
        self._path_list = []
        # Columns (index into _headers, 'Name' never) with no real value in
        # any row added so far — kept up to date per batch in
        # append_rows_batch, the only way rows enter _all_rows, so
        # FastZipBrowser._empty_columns needn't rescan every row at the end.
        self._no_data_cols = {i for i, h in enumerate(self._headers) if h != 'Name'}
        self._files_col = self._headers.index('Files') if 'Files' in self._headers else -1
        self._size_col  = self._headers.index('Size (Bytes)') if 'Size (Bytes)' in self._headers else -1
        self._filter_gen = 0  # bump to cancel an in-flight filter
        self._sort_col: int = -1
        self._sort_order: Qt.SortOrder = Qt.SortOrder.AscendingOrder
        self._show_files   = True
        self._show_folders = True
        # {ui_path} currently ticked in the new far-left tickbox column —
        # added 2026-09-26, direct request: "is it possible that the
        # folder[s] are shown in the selected view because a single file
        # is selected[?] lets have a column at the far left that is a
        # tick box so a single file can be selected." Deliberately a
        # SYNTHETIC column (columnCount() = len(_headers) + 1, real
        # headers shifted +1) rather than a real entry in self._headers —
        # keeps it permanently pinned at the far left, unhideable and
        # unhidden-from the Columns dialog, with no special-case exclusion
        # logic needed in every column-management method. Pushed here by
        # FastZipBrowser._refresh_file_checked_paths (set_checked_paths)
        # any time self._checked_folders/_checked_files changes, and once
        # on every model swap — this set is display-only, never the
        # authoritative selection state itself.
        self._checked_paths: set = set()
        # Folder rows rendered half-ticked — added 2026-10-02 alongside
        # the folder-checkbox 2/3-click cycle (_advance_folder_tick_state)
        # so a folder whose own direct files are checked, but the folder
        # itself isn't, shows PartiallyChecked here too — matching the
        # tree's own pre-existing half-tick, not just a binary
        # checked/unchecked this table rendered before. Display-only,
        # same as _checked_paths — mirrors FastZipBrowser._partial_folders.
        self._partial_paths: set = set()
        # Fallback for a FILE row that was never individually added to
        # _checked_paths, but whose containing folder (at ANY depth
        # above it) is fully checked — added 2026-10-02, alongside
        # per-file exclusion (_exclude_from_full_ancestor): without
        # this, browsing into a fully-ticked folder showed every one of
        # its own files as Unchecked, even though they genuinely ARE
        # part of the selection — leaving nothing visibly "checked" to
        # click in order to exclude one specifically. A plain callable
        # (FastZipBrowser._ancestor_checked_state), not a precomputed
        # set — scoped naturally to whatever's actually rendered,
        # rather than walking the whole archive up front.
        self._ancestor_check_fn = None

    def set_checked_paths(self, paths, partial=(), ancestor_check_fn=None) -> None:
        """Update which rows render their far-left checkbox as ticked
        (or half-ticked) and repaint that column. Both are display-only
        state — the real selection lives in FastZipBrowser.
        _checked_folders/_checked_files/_partial_folders; this only
        controls what CheckStateRole returns. *partial* only ever
        matters for a FOLDER row (a file can't be half of itself).
        *ancestor_check_fn* is the fallback described on
        self._ancestor_check_fn's own docstring above."""
        self._checked_paths = set(paths)
        self._partial_paths = set(partial)
        self._ancestor_check_fn = ancestor_check_fn
        if self._rows:
            top = self.index(0, 0)
            bottom = self.index(len(self._rows) - 1, 0)
            self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.CheckStateRole])

    # ── required overrides ──────────────────────────────────────────────────

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()):
        # +1 for the synthetic far-left tickbox column — see _checked_paths.
        return 0 if parent.isValid() else len(self._headers) + 1

    def flags(self, index: QModelIndex | QPersistentModelIndex):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0:
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        row = self._rows[index.row()]
        col = index.column()
        # UserRole/UserRole+1 are column-independent by design (many call
        # sites read them via .index(row, 0) regardless of which column is
        # actually visible/checked) — resolved before the col==0 branch so
        # the new checkbox column doesn't break any of them.
        if role == Qt.ItemDataRole.UserRole:
            return row[1]
        if role == Qt.ItemDataRole.UserRole + 1:
            return row[2]
        if col == 0:
            if role == Qt.ItemDataRole.CheckStateRole:
                if row[1] in self._checked_paths:
                    return Qt.CheckState.Checked
                if row[1] in self._partial_paths:
                    return Qt.CheckState.PartiallyChecked
                if self._ancestor_check_fn is not None:
                    return self._ancestor_check_fn(row[1])
                return Qt.CheckState.Unchecked
            return None
        real_col = col - 1
        if role == Qt.ItemDataRole.DisplayRole:
            cols = row[0]
            return cols[real_col] if real_col < len(cols) else None
        if role == Qt.ItemDataRole.ForegroundRole:
            cols = row[0]
            if real_col < len(cols) and isinstance(cols[real_col], str) \
                    and cols[real_col].endswith(nested_archive.MDATE_LOCAL):
                return self._LOCAL_TIME_COLOR
            if self._research_fg is not None:
                c = self._research_fg(row[1])
                if c is not None:
                    return c
            return self._GREY_COLOR if row[4] else None
        if role == Qt.ItemDataRole.BackgroundRole and real_col == 0 and self._bookmark_colors:
            colors = self._bookmark_colors.get(row[1])
            if not colors:
                return None
            # Only the plain single-color case is handled here — a flat
            # QColor paints correctly through the normal BackgroundRole
            # path. 2+ colors are handled entirely by
            # BookmarkSplitColorDelegate (installed on this column)
            # instead — see that class's own docstring for why a delegate
            # was used rather than a QLinearGradient brush returned from
            # here.
            if len(colors) == 1:
                # Translucent, not the group's own full-saturation color —
                # same "tint, don't paint over" convention this project's
                # own sqlite_viewer.py WAL-diff/segb_viewer.py deleted-
                # record highlighting already use, so filenames stay
                # readable in both light and dark mode regardless of
                # which bookmark color a group happens to use.
                c = QColor(colors[0])
                c.setAlpha(70)
                return c
            return None
        if role == Qt.ItemDataRole.ToolTipRole:
            cols = row[0]
            if (self._local_time_tip is not None and real_col < len(cols)
                    and isinstance(cols[real_col], str)
                    and cols[real_col].endswith(nested_archive.MDATE_LOCAL)):
                return self._local_time_tip(row[1])
            return self._research_tip(row[1]) if self._research_tip else None
        if role == Qt.ItemDataRole.FontRole:
            if row[3]:
                return self._BOLD_ITALIC_FONT if (len(row) > 5 and row[5]) else self._BOLD_FONT
            return None
        return None

    def setData(self, index: QModelIndex | QPersistentModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if (not index.isValid() or role != Qt.ItemDataRole.CheckStateRole
                or index.column() != 0 or index.row() >= len(self._rows)):
            return False
        row = self._rows[index.row()]
        try:
            state = Qt.CheckState(value)
        except (TypeError, ValueError):
            state = value
        checked = state == Qt.CheckState.Checked
        if checked:
            self._checked_paths.add(row[1])
        else:
            self._checked_paths.discard(row[1])
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        self.check_toggled.emit(row[1], row[2] >= 0, checked)
        return True

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if orientation != Qt.Orientation.Horizontal:
            return None
        if section == 0:
            if role == Qt.ItemDataRole.ToolTipRole:
                return 'Tick to select this file (or folder) for "Selected only"'
            return None
        real_section = section - 1
        if 0 <= real_section < len(self._headers):
            if role == Qt.ItemDataRole.DisplayRole:
                return self._headers[real_section]
            if role == Qt.ItemDataRole.ToolTipRole:
                # Modified/Changed can carry a " (handset: ...)"-style
                # suffix when a non-UTC timestamp-display mode is active —
                # strip it so the lookup still matches the bare key.
                header = self._headers[real_section].split(' (', 1)[0]
                return _HEADER_TOOLTIPS.get(header)
        return None

    # ── bulk mutation ────────────────────────────────────────────────────────

    def append_rows_batch(self, rows):
        """Append rows to _all_rows; only add to _rows those passing the type filter."""
        if not rows:
            return
        if self._no_data_cols:
            cells = [r[0] for r in rows]
            for i in list(self._no_data_cols):
                if not _NO_DATA_VALUES.issuperset(map(str, map(itemgetter(i), cells))):
                    self._no_data_cols.discard(i)
        self._all_rows.extend(rows)
        if self._row_flagger is not None:
            flag, flags = self._row_flagger, self._row_flags
            for r in rows:
                flags[r[1]] = flag(r)
        visible = [r for r in rows if (self._show_folders if r[2] >= 0 else self._show_files)]
        if visible:
            first = len(self._rows)
            last  = first + len(visible) - 1
            self.beginInsertRows(QModelIndex(), first, last)
            self._rows.extend(visible)
            self._rows_version += 1
            self._note_visible_added(visible)
            self.endInsertRows()

    def _note_visible_added(self, rows) -> None:
        if self._path_list is not None:
            self._path_list.extend(r[1] for r in rows)
        st = self._flag_state
        if st is not None:
            flags = self._row_flags
            files = [r for r in rows if r[2] < 0]
            st[0].extend(r[1] for r in files if flags.get(r[1]))
            st[1] += len(files)

    def cached(self, name: str, key, compute):
        """compute() over the visible rows, reused while they and *key*
        are unchanged (see _rows_version)."""
        hit = self._derived.get(name)
        if hit is not None and hit[0] == (self._rows_version, key):
            return hit[1]
        value = compute()
        self._derived[name] = ((self._rows_version, key), value)
        return value

    def set_row_flagger(self, flag, key) -> None:
        """flag(row) -> bool for every row, worked out as rows are added
        (append_rows_batch) and here for rows already in; a new *key* (what
        the flag depends on changed) works them all out again."""
        if key != self._row_flags_key or self._row_flagger is None:
            self._row_flags = {r[1]: flag(r) for r in self._all_rows}
            self._row_flags_key = key
            # from the rows already visible (none, or one folder's, when a
            # model is installed); kept up to date as rows come in after
            flags = self._row_flags
            files = [r for r in self._rows if r[2] < 0]
            self._flag_state = [[r[1] for r in files if flags.get(r[1])], len(files)]
        self._row_flagger = flag

    def flagged_rows(self) -> tuple[tuple, int]:
        """(paths of the visible flagged rows in order, number of visible
        files): only reads the flags, so a sort or filter costs one pass of
        lookups, not a check of every file."""
        flags = self._row_flags
        if self._flag_state is None:
            files = [r for r in self._rows if r[2] < 0]
            self._flag_state = [[r[1] for r in files if flags.get(r[1])], len(files)]
        st = self._flag_state
        return self.cached('flagged', self._row_flags_key, lambda: (tuple(st[0]), st[1]))

    def row_of_path(self, ui_path: str) -> int:
        """The visible row of *ui_path*, or -1: one C-level search of the
        visible paths (kept per version), not a Python loop through the
        model's data() calls row by row."""
        if self._path_list is None:
            self._path_list = [r[1] for r in self._rows]
        paths = self._path_list
        try:
            return paths.index(ui_path)
        except ValueError:
            return -1

    # ── filtering ────────────────────────────────────────────────────────────

    def _filter_predicate(self, text, col=-1, text_cols=None,
                          date_col=-1, date_from='', date_to='',
                          type_col=-1, types=None,
                          extra_date_filters=None, extra_text_filters=None):
        """(row_ok(row) -> bool, trivial) for set_filter's arguments (see
        there); trivial when only the files/folders choice applies. Shared
        by FileTableModel.set_filter and LazySelectionModel.set_filter, so
        both keep exactly the same rows."""
        needle = text.casefold()
        ncols  = self.columnCount()
        if text_cols is not None:
            check_cols = [c for c in text_cols if c < ncols]
        else:
            check_cols = list(range(ncols)) if col < 0 else [col]
        show_files   = self._show_files
        show_folders = self._show_folders

        def _row_ok(r):
            is_folder = r[2] >= 0  # fc == -1 for files, >= 0 for folders
            if not (show_folders if is_folder else show_files):
                return False
            cols = r[0]
            if date_col >= 0:
                v = cols[date_col] if date_col < len(cols) else ''
                if not v or not (date_from <= v[:10] <= date_to):
                    return False
            if types is not None:
                tv = cols[type_col] if 0 <= type_col < len(cols) else ''
                if (tv or '') not in types:
                    return False
            if needle:
                if not any(needle in cols[c].casefold()
                           for c in check_cols if c < len(cols) and cols[c]):
                    return False
            if extra_date_filters:
                for ef in extra_date_filters:
                    c = ef['col']
                    v = cols[c] if c < len(cols) else ''
                    if not v or not (ef['from'] <= v[:10] <= ef['to']):
                        return False
            if extra_text_filters:
                for tf in extra_text_filters:
                    if not any(c < len(cols) and cols[c]
                               and file_browser_presets.match_text(cols[c], tf['mode'], tf['values'])
                               for c in tf['cols']):
                        return False
            return True
        trivial = (not needle and date_col < 0 and types is None
                   and not extra_date_filters and not extra_text_filters)
        return _row_ok, trivial

    def set_filter(self, text, col=-1, text_cols=None,
                   date_col=-1, date_from='', date_to='',
                   type_col=-1, types=None,
                   extra_date_filters=None, extra_text_filters=None):
        """Start an incremental filter. Clears visible rows immediately, then
        adds matching rows in chunks so the UI count updates live.

        text/text_cols — substring match across the given columns (all if None
                         and col < 0, the single column if col >= 0).
        date_col/from/to — keep rows whose 'YYYY-MM-DD …' cell date is within
                           [date_from, date_to] (inclusive, 'YYYY-MM-DD').
        type_col/types — keep rows whose type cell is in the *types* set
                         (None = no type filtering).

        extra_date_filters/extra_text_filters — added 2026-10-11 for the
        File Browser's preset dropdown (see app/file_browser_presets.py),
        which can need several independent date ranges and/or several
        independent column criteria ANDed together, something the single
        date_col/text_cols pair above (designed for the plain filter bar,
        which only ever has ONE of each) can't express. Each is a list:
          extra_date_filters: [{'col': int, 'from': 'YYYY-MM-DD', 'to': 'YYYY-MM-DD'}, ...]
          extra_text_filters: [{'cols': [int, ...], 'mode': 'contains'|'ends_with'|'equals',
                                'values': [str, ...]}, ...]
        — every list entry is ANDed with the others and with the plain
        text/date_col/type_col checks above; within one text entry,
        'values' is OR'd (see file_browser_presets.match_text) and so are
        the columns in 'cols'. Plain filter-bar callers never pass these
        (default None), so existing behavior is unchanged."""
        self._filter_gen += 1
        my_gen = self._filter_gen
        _row_ok, trivial = self._filter_predicate(
            text, col, text_cols, date_col, date_from, date_to, type_col, types,
            extra_date_filters, extra_text_filters)
        total  = len(self._all_rows)

        # Clear visible rows immediately
        self.beginResetModel()
        self._rows = []
        self._rows_version += 1
        self._path_list = []
        if self._flag_state is not None:
            self._flag_state = [[], 0]
        self.endResetModel()

        if trivial:
            visible = [r for r in self._all_rows if _row_ok(r)]
            if visible:
                # beginInsertRows(0, -1) is an invalid range per Qt docs —
                # only call it when there's at least one row to insert.
                self.beginInsertRows(QModelIndex(), 0, len(visible) - 1)
                self._rows = visible
                self._rows_version += 1
                self._note_visible_added(visible)
                self.endInsertRows()
            else:
                self._rows = visible
                self._rows_version += 1
            self.filter_done.emit(len(visible), total)
            return

        source = self._all_rows
        idx = [0]

        def _chunk():
            if self._filter_gen != my_gen:
                return  # superseded
            end = min(idx[0] + _FILTER_CHUNK, total)
            matched = [r for r in source[idx[0]:end] if _row_ok(r)]
            if matched:
                first = len(self._rows)
                last  = first + len(matched) - 1
                self.beginInsertRows(QModelIndex(), first, last)
                self._rows.extend(matched)
                self._rows_version += 1
                self._note_visible_added(matched)
                self.endInsertRows()
            idx[0] = end
            self.filter_progress.emit(len(self._rows), total)
            if idx[0] < total:
                QTimer.singleShot(0, _chunk)
            else:
                self.filter_done.emit(len(self._rows), total)

        QTimer.singleShot(0, _chunk)

    def distinct_values(self, header: str) -> list[str]:
        """Sorted distinct cell values for the given header across all rows."""
        try:
            col = self._headers.index(header)
        except ValueError:
            return []
        seen = {r[0][col] for r in self._all_rows
                if col < len(r[0]) and r[0][col]}
        return sorted(seen)

    def set_type_filter(self, show_files: bool, show_folders: bool, **filter_args):
        self._show_files   = show_files
        self._show_folders = show_folders
        self.set_filter(**filter_args)

    # ── sorting ──────────────────────────────────────────────────────────────

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        """Sort both _all_rows and _rows so sort survives re-filtering.
        column is the real QTableView/model column (checkbox column 0
        included) — shifted back down to _headers/cols space below."""
        if column == 0:
            return  # the tickbox column isn't sortable
        real_column = column - 1
        self._sort_col = column
        self._sort_order = order
        reverse = (order == Qt.SortOrder.DescendingOrder)
        self._start_sort([(self._sort_key_for_column(real_column), reverse)])

    def _sort_key_for_column(self, real_column):
        """A sort key callable for one real _headers-space column index
        (no checkbox-column offset) — shared by sort() (view-column
        space, offset applied by its own caller) and sort_multi() below."""
        if real_column == self._files_col:
            return itemgetter(2)   # C-level accessor — faster than a lambda on large row lists
        if real_column == self._size_col:
            return lambda r: int(r[0][real_column].replace(',', '')) if real_column < len(r[0]) and r[0][real_column] else 0
        local = nested_archive.MDATE_LOCAL.lower()

        def key(r):
            v = r[0][real_column].lower() if real_column < len(r[0]) and r[0][real_column] else ''
            # A local, zone-unknown time can't be ordered against UTC times:
            # its own group, after them, in its own written order.
            return '\uffff' + v if v.endswith(local) else v
        return key

    def sort_multi(self, levels: list) -> None:
        """Excel-style multi-level sort for the File Browser's preset
        dropdown (app/file_browser_presets.py) — *levels* is
        [(real_column, descending), ...] in priority order, first =
        primary key. Unlike sort(), *real_column* is a plain index into
        self._headers with NO checkbox-column offset, since callers only
        ever have header names (preset JSON), never a view column.

        list.sort() is Python's own stable sort — sorting once per
        level, from LEAST to MOST significant, means each pass's
        relative row order survives untouched among rows the next (more
        senior) pass treats as equal, which is exactly a real composite
        sort with an independent ascending/descending per level, without
        needing a single combined tuple key (which couldn't give each
        level its own direction anyway when some are numeric-descending
        and others string-ascending)."""
        if not levels:
            return
        self._sort_col = -1   # no single header arrow applies to a multi-sort
        self._start_sort([(self._sort_key_for_column(real_column), descending)
                          for real_column, descending in reversed(levels)])

    # Below this many rows a sort is done at once, as it always was.
    _BACKGROUND_SORT_MIN = 20000

    def _start_sort(self, steps) -> None:
        """Sort _all_rows and _rows by *steps* [(key, descending)], least
        significant first, each a stable sort (the same order as
        list.sort). A big table is sorted on a background thread
        (_sorted_rows) and the order swapped in when it is ready, the old
        order staying on show meanwhile: on the window thread, sorting
        1.56 million rows held it for seconds (2026-11-21). If the rows
        change meanwhile (rows added, filtered), it sorts again."""
        self._sort_gen += 1
        gen = self._sort_gen
        if len(self._all_rows) < self._BACKGROUND_SORT_MIN:
            self._begin_reorder()
            for key, rev in steps:
                self._all_rows.sort(key=key, reverse=rev)
                self._rows.sort(key=key, reverse=rev)
            self._sorted_applied()
            return
        version = self._rows_version
        flags = self._row_flags
        fut = _BG_POOL.submit(_sorted_rows_and_lists, list(self._all_rows), list(self._rows),
                              steps, flags)
        self.sort_busy.emit(True)

        def poll():
            if gen != self._sort_gen:
                return                      # a newer sort superseded this one
            if not fut.done():
                QTimer.singleShot(30, poll)
                return
            if self._rows_version != version:
                self._start_sort(steps)     # rows changed while it sorted
                return
            try:
                new_all, new_rows, flag_state, path_list = fut.result()
            except Exception:
                self.sort_busy.emit(False)
                return
            self._begin_reorder()
            self._all_rows, self._rows = new_all, new_rows
            # the media flags and the path list in the new order, made with
            # the sort: worked out again on the window thread, the first
            # Media Browser switch after sorting 1.56 million rows held it
            # 2.18 s (2026-11-21). Kept only if the flags are unchanged.
            self._sorted_applied(path_list)
            if self._row_flags is flags:
                self._flag_state = flag_state
            self.sort_busy.emit(False)
        QTimer.singleShot(30, poll)

    # More persistent indexes than this (a selection of many separate
    # rows) are left where they were rather than looked up one by one.
    _KEEP_PERSISTENT_MAX = 1000

    def _row_path(self, row: int):
        return self._rows[row][1]

    def _begin_reorder(self) -> None:
        """Rows are about to be reordered (B-85): note the file each
        persistent index (the selection, the current row) is on, so it
        follows that file and not its old row number."""
        self.layoutAboutToBeChanged.emit()
        saved = []
        idxs = self.persistentIndexList()
        if len(idxs) <= self._KEEP_PERSISTENT_MAX:
            n = len(self._rows)
            for idx in idxs:
                row = idx.row()
                path = self._row_path(row) if 0 <= row < n else None
                saved.append((idx, path, idx.column()))
        self._reorder_saved = saved

    def _sorted_applied(self, path_list=None) -> None:
        """The rows are in their new order. *path_list*: the visible
        paths in that order, if the caller has them."""
        self._rows_version += 1
        self._flag_state = None
        self._path_list = path_list
        saved, self._reorder_saved = getattr(self, '_reorder_saved', None), None
        if saved:
            old, new = [], []
            for idx, path, col in saved:
                row = self.row_of_path(path) if path is not None else -1
                old.append(idx)
                new.append(self.index(row, col) if row >= 0 else QModelIndex())
            self.changePersistentIndexList(old, new)
        self.layoutChanged.emit()


# The File Browser's extra columns, moved from ffs-explorer.py (step 2i)
# and imported back there under the same names.
# File Browser <-> Artifact Report cross-reference — added 2026-10-12,
# direct request: "i want to be able to link together the artifact
# view and the file browser if a[n] messaging report ha[s] a[n]
# attachment... you could filter for sms in that column and get all
# the atacha[t]ment for sms." One column, conditionally shown the same
# way as _EXIF_HEADERS/_PHOTO_HEADERS — see app/artifact_db.py's
# build_attachment_links for where the underlying rows come from.
_LINKED_REPORT_HEADER = 'Linked Report'


def _format_attachment_links(links: list) -> str:
    """[{script_name, row_id, label}, ...] -> one display string for the
    "Linked Report" cell — grouped by *label* (a report's own display
    name is the same for every link from it, by design — see
    build_attachment_links) so a file referenced by several rows of
    the SAME report (a group-MMS attachment shared across multiple
    message rows is the common real case) shows one entry with a
    count, e.g. "SMS Messages (×3)", rather than three near-duplicate
    ones. A file referenced by two DIFFERENT reports (rarer, but not
    assumed impossible) shows both, comma-joined."""
    if not links:
        return ''
    counts: dict[str, int] = {}
    for link in links:
        counts[link['label']] = counts.get(link['label'], 0) + 1
    parts = [f"{label} (×{n})" if n > 1 else label
            for label, n in counts.items()]
    return ', '.join(parts)

# "Inode" column — added 2026-10-16, direct request after confirming (inode,
# devID) reliably identifies same-file-different-path entries on GrayKey
# archives (real bind-mount/hardlink aliases found and cross-checked against
# CRC32+size with zero false positives). GrayKey-only: Cellebrite's zip_extras
# format (Android) never carries inode, and Cellebrite's metadata.msgpack
# format (iOS) carries inode but with no device qualifier — confirmed ~23%
# of its same-inode groups are coincidental collisions between unrelated
# files, so it is deliberately NOT shown there. Display-only, filterable by
# the user — NOT used anywhere to drive automatic duplicate detection.
_INODE_HEADER = 'Inode'


def _format_inode(meta: dict) -> str:
    """'<inode>:<devid>' for a GrayKey entry (devid disambiguates Android's
    several mount filesystems); bare '<inode>' for Cellebrite iOS user-
    partition entries, which have no devid key at all but were confirmed
    (metadata2/metadata.msgpack, new-layout archives only) to carry inode
    numbers that don't collide within that one partition. '' when absent."""
    inode = meta.get('inode') or 0
    if not inode:
        return ''
    if 'devid' in meta:
        return f"{inode}:{meta.get('devid') or 0}"
    return str(inode)

# "Link Count" column — added 2026-10-16, direct request, same batch as
# Accessed above. Named "Link Count" rather than plain "Links" to avoid
# confusion with the existing "Linked Report" column (File Browser <->
# Artifact Report cross-reference, an unrelated feature). Real (non-None)
# only on Cellebrite's metadata.msgpack format (both old- and new-layout —
# unlike Inode, a plain hardlink count isn't subject to the cross-
# partition collision problem, so no old_layout gating needed here);
# GrayKey never stores it (always None, confirmed in graykey.py's own
# docstring). Gated on real sampled data (self._has_link_count_data, set
# in on_metadata_ready), not a format check — "only want the column
# present if the data is present."
_LINK_COUNT_HEADER = 'Link Count'


def _format_link_count(meta: dict) -> str:
    links = meta.get('links')
    return str(links) if links is not None else ''

# "Duplicate Count" and "MD5" columns — added 2026-10-16, direct request,
# surfacing app/duplicate_scan.py's size+CRC32+MD5 duplicate detection
# (a new optional Process Case stage) in the File Browser. Unlike Inode/
# Link Count/Accessed above, this isn't per-archive-format metadata — it's
# a precomputed result dict (self._duplicate_files, keyed by ui_path,
# loaded from casecache.db) that genuinely is empty until the examiner
# runs the stage, so "only present if data present" here just means
# `bool(self._duplicate_files)`, no sampling needed. A file absent from
# that dict has no duplicate on record — both columns blank, not '0'/'1
# group', since "not checked yet" and "checked, no duplicate found" are
# not actually distinguishable from this dict alone (see its own
# docstring) and blank reads honestly as "nothing to report" either way.
_DUPLICATE_COUNT_HEADER = 'Duplicate Count'
_MD5_HEADER = 'MD5'


# Cocoa/Mac epoch (2001-01-01) -> Unix epoch, seconds. photos_metadata.py's
# Taken/Added (timestamp_fields unit "cocoa_s") store the raw value in this
# unit; _build_entry_row converts to Unix seconds before calling format_ts.
_APPLE_COCOA_EPOCH_OFFSET = 978307200
