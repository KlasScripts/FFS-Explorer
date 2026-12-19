"""timeline_viewer.py — TimelineViewerMixin: the Timeline centre tab.

One table of timed events across the artifact reports (built by
timeline.py into casecache.db), with what each time means, the source's
known catch, and a link back to the report row. "Show activity around this
time" from a report row (or a Timeline row) sets a time window here.

Nothing is corrected: times are as each source stored them.
"""
import re
from contextlib import closing
from heapq import merge

from PySide6.QtCore import (Qt, QAbstractTableModel, QModelIndex, QThread, Signal,
                            QDateTime, QTimeZone)
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QTableView, QComboBox, QLineEdit, QCheckBox, QSpinBox,
                               QDateTimeEdit, QMenu, QDialog, QTableWidget,
                               QTableWidgetItem, QHeaderView, QAbstractItemView, QMessageBox)

import timeline
from db_utils import _open_cache_db, _open_results_db

TIMELINE_TAB_INDEX = 4

_HEADERS = ["Time", "What this time means", "Source", "App", "Event", "Detail",
            "Record", "Caution", "Raw value"]
_IDX = {c: i for i, c in enumerate(timeline.COLUMNS)}
_LOG_WINDOW = "__unified_window__"
_LOG_BOUNDARY = "__unified_window_boundary__"
_HMS = re.compile(r'(\d{2}:\d{2}:\d{2})')


def _unified_window_rows(records, start, end):
    """Timeline rows for decoded records, bracketed by the limits of the display."""
    outside = "Unified Log records outside this window are not displayed."
    before = (start, "Beginning of displayed range", "Unified Log", "",
              "Unified Log window starts", outside, "", "", "", "",
              _LOG_BOUNDARY, 0, "", "", "")
    after = (end, "End of displayed range", "Unified Log", "",
             "Unified Log window ends", outside, "", "", "", "",
             _LOG_BOUNDARY, 0, "", "", "")
    rows = [
        (record["timestamp_ms"], "Time recorded by Unified Log", "Unified Log",
         record.get("process") or "", record.get("event_type") or "Log entry",
         record.get("message") or "", record.get("evidence") or "",
         " · ".join(str(value) for value in (
             record.get("log_type"), record.get("subsystem"), record.get("category"),
             f"PID {record['pid']}" if record.get("pid") is not None else None,
         ) if value), record["timestamp"], "UTC", _LOG_WINDOW, 0, "timestamp",
         record.get("source_path") or "", "")
        for record in records
    ]
    rows.sort(key=lambda row: row[0])
    return rows, (before, after)


def _filter_unified_rows(rows, params):
    if params['scripts'] and _LOG_WINDOW not in params['scripts']:
        return []
    text = params['text']
    pattern = (re.compile(re.escape(text).replace('%', '.*').replace('_', '.'),
                          re.I | re.ASCII | re.S) if text else None)
    searchable = ('meaning', 'app', 'event', 'detail', 'source', 'record', 'path', 'caution')
    start, end, app = params['start'], params['end'], params['app']
    return [
        row for row in rows
        if (start is None or row[0] >= start)
        and (end is None or row[0] <= end)
        and (not app or row[_IDX['app']] == app)
        and (not pattern or any(pattern.search(row[_IDX[key]]) for key in searchable))
    ]


class TimelineLogWindowWorker(QThread):
    done = Signal(object, object, str)

    def __init__(self, case_dir, zip_path, adapter, center, description):
        super().__init__()
        self.case_dir = case_dir
        self.zip_path = zip_path
        self.adapter = adapter
        self.center = center
        self.description = description
        radius = round(timeline.UNIFIED_LOG_WINDOW_MINUTES * 60_000)
        self.bounds = (center - radius, center + radius)

    def run(self):
        from unified_log_case import window_records

        try:
            with closing(window_records(
                self.zip_path, self.case_dir, self.adapter, *self.bounds,
                cancelled=self.isInterruptionRequested,
            )) as records:
                rows, boundaries = _unified_window_rows(records, *self.bounds)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.done.emit(self, None, str(exc))
            return
        if not self.isInterruptionRequested():
            window = dict(case_dir=self.case_dir, center=self.center, description=self.description,
                          bounds=self.bounds, rows=rows, boundaries=boundaries,
                          apps={row[_IDX['app']] for row in rows if row[_IDX['app']]})
            self.done.emit(self, window, '')


class TimelineBuildWorker(QThread):
    """Rebuilds the event table if anything it is built from changed. Owns
    its own database connections (a worker never shares the GUI's)."""
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, case_dir: str, modules: dict, force: bool = False, files=None):
        super().__init__()
        self.case_dir = case_dir
        self._case_dir = case_dir
        self._modules = modules
        self._force = force
        self._files = files      # timeline.build's *files* (collected on this thread)

    def run(self):
        try:
            with closing(_open_results_db(self._case_dir)) as res, \
                    closing(_open_cache_db(self._case_dir)) as cache:
                if self._files and 'prepare' in self._files:
                    # the file list's key, worked out here, not on the window
                    self._files = {'key': self._files['prepare'](),
                                   'collect': self._files['collect']}
                fp = timeline.fingerprint(res, self._modules,
                                          self._files['key'] if self._files else None)
                if not self._force and timeline.stored_fingerprint(cache) == fp:
                    self.done.emit({'rebuilt': False})
                    return
                out = timeline.build(res, cache, self._modules,
                                     cancelled=self.isInterruptionRequested,
                                     files=self._files)
                out['rebuilt'] = True
                self.done.emit(out)
        except Exception as exc:     # shown to the examiner, never swallowed
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class TimelineQueryWorker(QThread):
    """Runs one Timeline query (and, with *fill*, the Source/App lists) off
    the window thread: on a large case the sorted query alone took 0.45 s,
    which froze the window (freeze check, 2026-12-05). Own connection."""
    done = Signal(object)

    def __init__(self, case_dir: str, seq: int, params: dict, fill: bool = False):
        super().__init__()
        self.case_dir = case_dir
        self.seq = seq
        self._p = params
        self._fill = fill

    def run(self):
        p = self._p
        out = {'seq': self.seq, 'case_dir': self.case_dir,
               'center_ms': p['center_ms'], 'log_window_id': id(p.get('log_window'))}
        try:
            with closing(_open_cache_db(self.case_dir)) as cache:
                if self._fill:
                    out['sources'] = timeline.source_list(cache)
                    out['apps'] = timeline.apps(cache)
                args = (p['start'], p['end'], p['scripts'], p['app'], p['text'])
                hidden = tuple(p.get('hidden') or ())
                offset = 0
                if p['center_ms'] is not None:
                    total = timeline.count(cache, *args, hidden=hidden)
                    if total > p['limit']:
                        before = timeline.count_before(cache, p['center_ms'], *args,
                                                       descending=p['desc'], hidden=hidden)
                        offset = max(0, min(before - p['limit'] // 2, total - p['limit']))
                rows, total = timeline.query(cache, *args, descending=p['desc'],
                                             limit=p['limit'], offset=offset, hidden=hidden)
                out['kinds'] = timeline.kind_counts(cache, *args)
                out.update(rows=rows, total=total, offset=offset, n_all=cache.execute(
                    'SELECT COUNT(*) FROM timeline_events').fetchone()[0])
            window = p.get('log_window')
            if window is not None:
                matches = _filter_unified_rows(window['rows'], p)
                out['log_count'] = len(matches)
                before, after = window['boundaries']
                descending = p['desc']
                out['rows'] = list(merge(
                    rows, reversed(matches) if descending else matches,
                    (after, before) if descending else (before, after),
                    key=lambda row: (row[0], -1 if row is before else 1 if row is after else 0),
                    reverse=descending,
                ))
        except Exception as exc:     # shown to the examiner, never swallowed
            out['error'] = f"{type(exc).__name__}: {exc}"
        self.done.emit(out)


class TimelineTableModel(QAbstractTableModel):
    def __init__(self, fmt_ms):
        super().__init__()
        self._rows = []
        self._fmt_ms = fmt_ms

    def set_rows(self, rows):
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def row(self, r):
        return self._rows[r]

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(_HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return _HEADERS[section]
        if role == Qt.ItemDataRole.DisplayRole:
            return str(section + 1)
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        col = _HEADERS[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            if col == "Time":
                return self._fmt_ms(r[_IDX['utc_ms']])
            if col == "Raw value":
                raw = r[_IDX['raw']]
                return f"{raw} ({r[_IDX['unit']]}) · {r[_IDX['field']]}" if raw else ""
            key = {"What this time means": 'meaning', "Source": 'source', "App": 'app',
                   "Event": 'event', "Detail": 'detail', "Record": 'record',
                   "Caution": 'caution'}[col]
            return r[_IDX[key]] or ''
        if role == Qt.ItemDataRole.ToolTipRole and col in ("Detail", "Caution", "Record",
                                                           "What this time means"):
            return self.data(index) or None
        if role == Qt.ItemDataRole.ForegroundRole and (
            r[_IDX['script']] == _LOG_BOUNDARY or (col == "Record" and r[_IDX['record']])
        ):
            from PySide6.QtGui import QColor
            return QColor('#c0392b')
        return None


class TimelineViewerMixin:
    """Mixed into FastZipBrowser (ffs-explorer.py)."""

    # ── setup ────────────────────────────────────────────────────────────
    def _setup_timeline_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(4)

        top = QHBoxLayout()
        self._tl_status = QLabel("Open a case to build the Timeline.")
        top.addWidget(self._tl_status)
        top.addStretch()
        self._tl_sources_btn = QPushButton("Sources…")
        self._tl_sources_btn.setToolTip(
            "Which reports are on the Timeline, which have times whose meaning is "
            "not written yet, and how many values were blank or not a time")
        self._tl_sources_btn.clicked.connect(self._timeline_show_sources)
        top.addWidget(self._tl_sources_btn)
        self._tl_detailed = QCheckBox("Detailed: every file in the evidence folders")
        self._tl_detailed.setToolTip(
            "Off: User Media, web cache media, unpacked archives and the reports.\n"
            "On: also every other file in the evidence folders (the same folders Header "
            "Scan covers: app data, system and per-user folders, logs...), all types. "
            "Many more events, many written by the system or apps on their own.\n"
            "Saved for this case.")
        self._tl_detailed.toggled.connect(self._timeline_detailed_toggled)
        top.addWidget(self._tl_detailed)
        # Hidden by default, always counted (timeline.KIND_*): background
        # events the reports declare, and each file of a file-write burst
        # (one row stands for the burst).
        self._tl_show_background = QCheckBox("Background events")
        self._tl_show_background.setToolTip(
            "Events a report declares as app or system bookkeeping rather than a "
            "user action (for example Android's notification interruptions, standby "
            "bucket changes and foreground services). Hidden unless ticked; the "
            "count says how many the filters would show.")
        self._tl_show_background.toggled.connect(self._timeline_apply)
        top.addWidget(self._tl_show_background)
        self._tl_show_burst_files = QCheckBox("Each file of a burst")
        self._tl_show_burst_files.setToolTip(
            f"Where {timeline.BURST_MIN} or more files were written in one folder in the "
            "same second, one row stands for them (double-click opens the folder). Tick "
            "to list each file as well.")
        self._tl_show_burst_files.toggled.connect(self._timeline_apply)
        top.addWidget(self._tl_show_burst_files)
        self._tl_rebuild_btn = QPushButton("Rebuild")
        self._tl_rebuild_btn.setToolTip("Build the Timeline again from the reports")
        self._tl_rebuild_btn.clicked.connect(lambda: self._timeline_ensure_built(force=True))
        top.addWidget(self._tl_rebuild_btn)
        lay.addLayout(top)

        bar = QHBoxLayout()
        self._tl_window_check = QCheckBox("Only between (UTC)")
        self._tl_window_check.toggled.connect(self._timeline_apply)
        bar.addWidget(self._tl_window_check)
        utc = QTimeZone.utc()
        self._tl_from = QDateTimeEdit()
        self._tl_to = QDateTimeEdit()
        for w in (self._tl_from, self._tl_to):
            w.setTimeZone(utc)
            w.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
            w.setCalendarPopup(True)
            w.editingFinished.connect(self._timeline_apply)
        bar.addWidget(self._tl_from)
        bar.addWidget(QLabel("and"))
        bar.addWidget(self._tl_to)
        bar.addWidget(QLabel("  Around: ±"))
        self._tl_around = QSpinBox()
        self._tl_around.setRange(1, 24 * 60)
        self._tl_around.setValue(5)
        self._tl_around.setSuffix(" min")
        self._tl_around.setToolTip("Width of \"Show activity around this time\"")
        bar.addWidget(self._tl_around)
        bar.addStretch(1)
        lay.addLayout(bar)
        # The filters on a row of their own: on one row with the time window
        # it was 1,151 px of controls, and a tab widget is as wide as its
        # widest page, so the Timeline held every centre tab, and with the
        # panes beside it the window, at 1,520 px or more (2026-12-11).
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Source:"))
        self._tl_source = QComboBox()
        self._tl_source.currentIndexChanged.connect(self._timeline_apply)
        bar.addWidget(self._tl_source)
        bar.addWidget(QLabel("App:"))
        self._tl_app = QComboBox()
        self._tl_app.setMinimumContentsLength(18)
        self._tl_app.currentIndexChanged.connect(self._timeline_apply)
        bar.addWidget(self._tl_app)
        self._tl_text = QLineEdit()
        self._tl_text.setPlaceholderText("Filter text…")
        self._tl_text.setClearButtonEnabled(True)
        self._tl_text.returnPressed.connect(self._timeline_apply)
        self._tl_text.textChanged.connect(lambda t: self._timeline_apply() if not t else None)
        bar.addWidget(self._tl_text, 1)
        self._tl_desc = QCheckBox("Newest first")
        self._tl_desc.toggled.connect(self._timeline_apply)
        bar.addWidget(self._tl_desc)
        lay.addLayout(bar)

        self._tl_around_label = QLabel("")
        self._tl_around_label.setStyleSheet("color: #e07b00;")
        self._tl_around_label.setVisible(False)
        lay.addWidget(self._tl_around_label)
        log_bar = QHBoxLayout()
        self._tl_log_label = QLabel()
        self._tl_log_label.setWordWrap(True)
        self._tl_log_label.setTextFormat(Qt.TextFormat.PlainText)
        self._tl_log_label.hide()
        log_bar.addWidget(self._tl_log_label, 1)
        self._tl_log_remove = QPushButton("Remove log window")
        self._tl_log_remove.clicked.connect(self._timeline_remove_log_window)
        self._tl_log_remove.hide()
        log_bar.addWidget(self._tl_log_remove)
        lay.addLayout(log_bar)

        note = QLabel(
            "Times are as each source stored them; nothing is corrected. "
            "Only reports whose times have a written meaning are listed (see Sources…), "
            "plus every User Media file's own times (not Accessed) and its EXIF/video "
            "taken time when that has a UTC offset, web cache media (the cache record's "
            "times), and one event per unpacked archive (the files inside arrived with it). "
            "Caution gives the source's known catch. Double-click a row to open it in its "
            "report, or a file in the File Browser.")
        note.setWordWrap(True)
        note.setStyleSheet("color: grey;")
        lay.addWidget(note)

        self._tl_model = TimelineTableModel(self._timeline_fmt_ms)
        self._tl_view = QTableView()
        self._tl_view.setModel(self._tl_model)
        self._tl_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._tl_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tl_view.setWordWrap(False)
        self._tl_view.verticalHeader().setDefaultSectionSize(22)
        self._tl_view.horizontalHeader().setStretchLastSection(True)
        self._tl_view.doubleClicked.connect(self._timeline_open_row)
        self._tl_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tl_view.customContextMenuRequested.connect(self._timeline_context_menu)
        for i, w in enumerate((235, 300, 190, 190, 170, 320, 120, 300)):
            self._tl_view.setColumnWidth(i, w)
        lay.addWidget(self._tl_view, 1)

        self._tl_worker = None
        self._tl_after_build = []
        self._tl_built_for = None
        self._tl_log_window = None
        self._tl_log_worker = None
        return tab

    # ── formatting ───────────────────────────────────────────────────────
    def _timeline_fmt_ms(self, utc_ms) -> str:
        """The case's time display (UTC / handset / ...) with milliseconds,
        so events in the same second keep a visible order."""
        try:
            utc_ms = int(utc_ms)
        except (TypeError, ValueError):
            return ''
        secs, ms = divmod(utc_ms, 1000)
        text = self.format_ts(secs) if secs else self.format_ts(0.001)
        return _HMS.sub(lambda m: f"{m.group(1)}.{ms:03d}", text, count=1)

    # ── case lifecycle ───────────────────────────────────────────────────
    def _refresh_timeline_tab(self) -> None:
        """Case opened or reports re-run: the Timeline is rebuilt (if its
        inputs changed) the next time it is shown."""
        if not hasattr(self, '_tl_model'):
            return
        self._tl_built_for = None
        if self._tl_log_worker and self._tl_log_worker.case_dir != self._case_dir:
            self._tl_log_worker.requestInterruption()
            self._tl_log_worker = None
        if self._tl_log_window and self._tl_log_window['case_dir'] != self._case_dir:
            self._tl_log_window = None
        self._timeline_update_log_label()
        # Never leave another case's (or an older run's) rows on screen: a
        # double-click would open a row number in the wrong report.
        self._tl_model.set_rows([])
        self._tl_marker = None
        self._tl_around_label.setVisible(False)
        self._tl_status.setText("The Timeline is rebuilt from the reports when you open this tab.")
        if self.center_tabs.currentIndex() == TIMELINE_TAB_INDEX:
            self._timeline_ensure_built()

    def _timeline_on_shown(self) -> None:
        if self._tl_built_for != self._case_dir:
            self._timeline_ensure_built()

    def _timeline_modules(self) -> dict:
        from artifact_runner import list_artifacts
        platform = 'android' if self._is_android_archive() else 'ios'
        return dict(list_artifacts(platform))

    def _timeline_ensure_built(self, force: bool = False, then=None) -> None:
        """Start the build worker (a no-op build if nothing changed); *then*
        runs after it finishes."""
        if then is not None:
            self._tl_after_build.append(then)
        if not self._case_dir:
            self._tl_status.setText("Open a case to build the Timeline.")
            return
        if self._tl_worker is not None and self._tl_worker.isRunning():
            return
        self._timeline_sync_detailed_box()
        self._tl_status.setText("Building the Timeline from the reports and files…"
                                + (" (detailed)" if self._timeline_detailed_on() else ""))
        self._tl_rebuild_btn.setEnabled(False)
        worker = TimelineBuildWorker(self._case_dir, self._timeline_modules(), force,
                                     files=self._timeline_files_spec())
        worker.done.connect(self._timeline_on_built)
        worker.failed.connect(self._timeline_on_failed)
        # Kept referenced until the thread has really finished (Qt aborts
        # if a running QThread is garbage-collected).
        self._tl_old_workers = [w for w in getattr(self, '_tl_old_workers', [])
                                if w.isRunning()] + [worker]
        self._tl_worker = worker
        worker.start()

    def _timeline_detailed_on(self) -> bool:
        if not getattr(self, '_case_dir', None):
            return False
        try:
            from db_utils import load_case_setting
            with closing(_open_results_db(self._case_dir)) as db:
                return (load_case_setting(db, 'timeline_detailed', '') or '') == '1'
        except Exception:
            return False

    def _timeline_detailed_toggled(self, on: bool) -> None:
        if not getattr(self, '_case_dir', None):
            return
        try:
            from db_utils import save_case_setting
            with closing(_open_results_db(self._case_dir)) as db:
                save_case_setting(db, 'timeline_detailed', '1' if on else '')
        except Exception:
            pass
        self._timeline_ensure_built()

    def _timeline_detail_paths(self, keys, skip) -> list:
        """Detailed mode's files: every real file under an evidence folder
        (FfsAdapter.scan_folders minus scan_excludes, the Header Scan
        scope), except those another source already covers (*skip*) and
        the app's own synthetic entries (LevelDB records, embedded hits,
        files inside unpacked archives)."""
        adapter = getattr(self, '_adapter', None)
        if adapter is None:
            return []
        import scan_rules
        inc = scan_rules.folder_match(adapter.scan_folders())[1]
        exc = scan_rules.folder_match(adapter.scan_excludes())[1]
        ignored = adapter.ignore_test()          # the shared ignore list
        meta, folders = self.full_metadata, self.folder_map
        out = []
        for p in keys:
            if not p.startswith(inc) or (exc and p.startswith(exc)):
                continue
            if ignored is not None and ignored(p):
                continue
            if p in folders or p in skip:
                continue
            m = meta.get(p)
            if not m or '_display_name' in m:
                continue
            out.append(p)
        return out

    def _timeline_files_spec(self):
        """timeline.build's *files*: the User Media files (the Media
        Browser's own list of locations and media types, minus the ignore
        list; "seen" files stay in, since seen is not irrelevant), with the
        File Browser's time columns. The key list is taken here, on the GUI
        thread; the list itself is built on the worker (lookups only)."""
        metadata = getattr(self, 'full_metadata', None)
        if not metadata or not hasattr(self, '_user_media_candidate_paths'):
            return None
        import user_media_ignore_list
        # a list of a dict's keys (C-level), or the file table's cheap copy,
        # whose paths are read only by the worker (collect, below)
        keys = metadata.copy() if hasattr(metadata, 'table') else list(metadata)
        time_cols = list(getattr(self, '_time_cols', ()))
        entries = user_media_ignore_list.load()

        # Copies of the small lists only; sorting the cache media and
        # counting every unpacked archive's files is done by prepare() on
        # the build worker (77-114 ms of window per Timeline show before,
        # 2026-12-05).
        cache_children = list(getattr(self, '_cache_media_children', ()) or ())
        archive_names = list(getattr(self, '_nested_archive_map', {}) or {})
        folder_map = self.folder_map
        is_media = getattr(self, '_is_media_file', None)
        detailed = self._timeline_detailed_on()
        cache_paths, archives = [], {}

        def prepare():
            # web cache media on the shared ignore list stays out, as in its view
            cache_paths[:] = sorted(p for p in cache_children
                                    if not user_media_ignore_list.is_ignored(
                                        self._canonical_user_media_entry(p), entries))
            for a in archive_names:
                inside = folder_map.get(a) or []
                files = [p for p in inside if p not in folder_map]
                archives[a] = (len(files), sum(1 for p in files if is_media and is_media(p)))
            return repr((len(keys), time_cols, sorted(map(repr, entries)), len(cache_paths),
                         sorted(archives.items()), detailed))

        def collect():
            cands = self._user_media_candidate_paths(keys)
            paths = [p for p in cands if not user_media_ignore_list.is_ignored(
                self._canonical_user_media_entry(p), entries)]
            got = {'paths': paths, 'metadata': metadata, 'time_cols': time_cols,
                   'ignored': len(cands) - len(paths), 'cache_paths': cache_paths,
                   'archives': archives}
            if detailed:
                # Ignored User Media stays out here too: the examiner chose
                # to leave it out.
                got['detail_paths'] = self._timeline_detail_paths(
                    keys, set(cands) | set(cache_paths) | set(archives))
            return got

        return {'prepare': prepare, 'collect': collect}

    def _timeline_sync_detailed_box(self) -> None:
        box = getattr(self, '_tl_detailed', None)
        if box is not None:
            box.blockSignals(True)
            box.setChecked(self._timeline_detailed_on())
            box.blockSignals(False)

    def _timeline_on_built(self, out: dict) -> None:
        worker, self._tl_worker = self._tl_worker, None
        self._tl_rebuild_btn.setEnabled(True)
        if out.get('cancelled'):
            return
        if worker is not None and worker.case_dir != self._case_dir:
            # Built for a case that is no longer open: build this one.
            self._timeline_ensure_built()
            return
        self._tl_built_for = self._case_dir
        # The Source/App lists are refilled by the next query (whichever
        # load runs: a waiting "Go to" loads the list itself).
        self._tl_fill_pending = True
        pending, self._tl_after_build = self._tl_after_build, []
        if not pending:
            self._timeline_load()
        for fn in pending:
            fn()

    def _timeline_on_failed(self, msg: str) -> None:
        self._tl_worker = None
        self._tl_rebuild_btn.setEnabled(True)
        self._tl_after_build = []
        self._tl_status.setText(f"The Timeline could not be built: {msg}")

    def _timeline_stop_worker(self) -> None:
        for w in getattr(self, '_tl_old_workers', []):
            if w.isRunning():
                w.requestInterruption()
                w.wait(5000)

    # ── filters and query ────────────────────────────────────────────────
    def _timeline_fill_combos(self, sources, apps) -> bool:
        """Refill the Source and App lists (read by the query worker).
        True if a list's choice is no longer there and fell back to All."""
        fell_back = False
        on = sorted({(s[1], s[0]) for s in sources
                     if s[3] in timeline.HAS_EVENTS and s[4]})
        sources = [(lbl, sn) for lbl, sn in on]
        if self._tl_log_window is not None:
            sources.append(("Unified Log", _LOG_WINDOW))
            apps = sorted(set(apps) | self._tl_log_window['apps'])
        for combo, items in ((self._tl_source, sources),
                             (self._tl_app, [(a, a) for a in apps])):
            keep = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("All", None)
            for text, data in items:
                combo.addItem(text, data)
            i = combo.findData(keep) if keep is not None else 0
            fell_back = fell_back or i < 0
            combo.setCurrentIndex(max(i, 0))
            combo.blockSignals(False)
        return fell_back

    def _timeline_window_ms(self):
        if not self._tl_window_check.isChecked():
            return None, None
        return (self._tl_from.dateTime().toMSecsSinceEpoch(),
                self._tl_to.dateTime().toMSecsSinceEpoch())

    def _timeline_apply(self, *_a) -> None:
        """A filter was changed by hand: a "went to" / "around" note no
        longer describes what is listed, so it is cleared."""
        self._tl_marker = None
        self._tl_around_label.setVisible(False)
        self._timeline_load()

    def _timeline_load(self, center_ms=None, then=None) -> None:
        """Query and show the events the filters select, on a worker thread
        (TimelineQueryWorker); *then* runs once the rows are shown. Only the
        latest load is shown: an older one finishing later is dropped. With
        *center_ms* and more matches than the cap, the rows shown are centred
        on that time (and the status says which part of the list it is)."""
        if not getattr(self, '_case_dir', None) or self._tl_built_for != self._case_dir:
            return
        start, end = self._timeline_window_ms()
        script = self._tl_source.currentData()
        params = {'start': start, 'end': end, 'scripts': [script] if script else None,
                  'app': self._tl_app.currentData(),
                  'text': self._tl_text.text().strip() or None,
                  'desc': self._tl_desc.isChecked(), 'limit': 100_000,
                  'center_ms': center_ms, 'log_window': self._tl_log_window,
                  'hidden': self._timeline_hidden_kinds()}
        self._tl_query_seq = getattr(self, '_tl_query_seq', 0) + 1
        for previous in getattr(self, '_tl_old_workers', ()):
            if isinstance(previous, TimelineQueryWorker) and previous.isRunning():
                previous.requestInterruption()
        self._tl_query_then = then
        worker = TimelineQueryWorker(self._case_dir, self._tl_query_seq, params,
                                     fill=getattr(self, '_tl_fill_pending', False))
        worker.done.connect(self._timeline_on_query)
        # Kept referenced until the thread has really finished.
        self._tl_old_workers = [w for w in getattr(self, '_tl_old_workers', [])
                                if w.isRunning()] + [worker]
        self._tl_status.setText("Filtering Timeline…")
        worker.start()

    def _timeline_hidden_kinds(self) -> list:
        hidden = []
        if not self._tl_show_background.isChecked():
            hidden.append(timeline.KIND_BACKGROUND)
        if not self._tl_show_burst_files.isChecked():
            hidden.append(timeline.KIND_BURST_MEMBER)
        return hidden

    def _timeline_show_kind_counts(self, kinds: dict) -> None:
        """Each hide checkbox names how many events it holds back (or adds)."""
        for box, label, kind in ((self._tl_show_background, "Background events",
                                  timeline.KIND_BACKGROUND),
                                 (self._tl_show_burst_files, "Each file of a burst",
                                  timeline.KIND_BURST_MEMBER)):
            n = kinds.get(kind, 0)
            state = "shown" if box.isChecked() else "hidden"
            box.setText(f"{label} ({n:,} {state})" if n else label)

    def _timeline_on_query(self, out: dict) -> None:
        if (out['seq'] != getattr(self, '_tl_query_seq', 0)
                or out['case_dir'] != getattr(self, '_case_dir', None)
                or out['log_window_id'] != id(self._tl_log_window)):
            return      # a newer load is on its way, or another case is open
        if 'error' in out:
            self._tl_status.setText(f"The Timeline could not be read: {out['error']}")
            return
        if 'sources' in out:
            self._tl_fill_pending = False
            if self._timeline_fill_combos(out['sources'], out['apps']):
                # The chosen Source/App is gone: load again with All.
                self._timeline_load(out['center_ms'], self._tl_query_then)
                return
        rows, total, offset, n_all = out['rows'], out['total'], out['offset'], out['n_all']
        self._timeline_show_kind_counts(out.get('kinds') or {})
        self._tl_model.set_rows(rows)
        artifact_count = len(rows) - (out['log_count'] + 2 if 'log_count' in out else 0)
        if total > artifact_count:
            # Never silently capped (A-51).
            if offset:
                status = (f"Showing events {offset + 1:,}–{offset + artifact_count:,} of {total:,} "
                          f"(the part around the time you went to) — narrow the time "
                          f"window or filters to see the rest.")
            else:
                status = (f"Showing the first {artifact_count:,} of {total:,} matching events — "
                          f"narrow the time window or filters to see the rest.")
        elif n_all == 0 and 'log_count' in out:
            status = "0 artifact and file events"
        elif n_all == 0:
            status = ("Nothing in this case has Timeline times yet: see Sources… for "
                      "which reports and files have times and why they are not listed")
        else:
            status = f"{total:,} events"
            if total != n_all:
                status += f" (of {n_all:,} on the Timeline)"
        if 'log_count' in out:
            self._tl_log_window['matching'] = out['log_count']
            self._timeline_update_log_label()
            status = f"{artifact_count:,} of {total:,} matching file and artifact events shown" if total > artifact_count else f"{artifact_count:,} matching file and artifact events"
        self._tl_status.setText(status + f" · times shown as {self._timestamp_mode_text()}")
        then, self._tl_query_then = self._tl_query_then, None
        if then is not None:
            then()

    # ── pivot / go to ────────────────────────────────────────────────────
    def _timeline_add_time_menu(self, menu, times, prefer=None) -> bool:
        """Add a "🕒 Timeline" submenu to *menu* for a row's times.
        *times*: [(label, utc_ms, what)] — *label* names the time (a column),
        *what* says where it came from (shown on the Timeline). Each time
        gets "Go to … in the Timeline" and "Activity ±1 day around …".
        *prefer*: what the times belong to ({'path': ui_path} for a file,
        {'script', 'rowid'} for a report row), so the jump selects that very
        event and shows it if its kind is hidden.
        Returns False (nothing added) if no time is usable."""
        times = [(lbl, int(ms), what) for lbl, ms, what in times if ms]
        if not times:
            return False
        sub = menu.addMenu("🕒 Timeline")
        for lbl, ms, what in times:
            act = sub.addAction(f"Go to {lbl} ({self._timeline_fmt_ms(ms)}) in the Timeline")
            act.triggered.connect(lambda _=False, ms=ms, what=what:
                                  self._timeline_go_to(ms, what, prefer))
        sub.addSeparator()
        if not self._is_android_archive():
            for lbl, ms, what in times:
                act = sub.addAction(
                    f"Show Unified Logs ±{timeline.UNIFIED_LOG_WINDOW_MINUTES:g} minutes around {lbl}"
                )
                act.triggered.connect(lambda _=False, ms=ms, what=what:
                                      self._timeline_show_unified_window(ms, what))
            sub.addSeparator()
        for lbl, ms, what in times:
            act = sub.addAction(f"Activity ±1 day around {lbl}")
            act.triggered.connect(lambda _=False, ms=ms, what=what:
                                  self._timeline_show_around(ms, what, minutes=24 * 60,
                                                             prefer=prefer))
        return True

    def _timeline_file_times(self, ui_path: str) -> list:
        """[(label, utc_ms, what)] for a file's own times (the File
        Browser's time columns: Created/Changed/Modified as this archive
        has them), read from the archive metadata — never from the
        displayed text, which is in the case's time setting. Accessed is
        left out (owner decision, 2026-11-15): phones often don't update
        it, so it is not trustworthy enough for the Timeline."""
        meta = (getattr(self, 'full_metadata', None) or {}).get(ui_path) or {}
        name = ui_path.rsplit('/', 1)[-1] if ui_path else ''
        out = []
        for header, key in getattr(self, '_time_cols', ()):
            if key == 'atime':
                continue
            ms = timeline.file_time_ms(meta.get(key))
            if ms:
                out.append((header, ms, f"{header} of {name} (file system)"))
        return out

    def _timeline_when_ready(self, fn) -> None:
        self.center_tabs.setCurrentIndex(TIMELINE_TAB_INDEX)
        if self._tl_built_for == self._case_dir and not (
                self._tl_worker is not None and self._tl_worker.isRunning()):
            fn()
        else:
            self._timeline_ensure_built(then=fn)

    def _timeline_reset_filters(self, window_ms=None) -> None:
        """Clear source/app/text; set the UTC window to *window_ms*
        (start, end), or switch the window off for None. No reload."""
        for combo in (self._tl_source, self._tl_app):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._tl_text.blockSignals(True)
        self._tl_text.clear()
        self._tl_text.blockSignals(False)
        if window_ms is not None:
            for w, ms in zip((self._tl_from, self._tl_to), window_ms):
                w.blockSignals(True)
                w.setDateTime(QDateTime.fromMSecsSinceEpoch(int(ms), QTimeZone.utc()))
                w.blockSignals(False)
        self._tl_window_check.blockSignals(True)
        self._tl_window_check.setChecked(window_ms is not None)
        self._tl_window_check.blockSignals(False)

    def _timeline_select_nearest(self, utc_ms: int, prefer=None):
        """Select and centre the event nearest *utc_ms* (either list
        order); among events equally near, the one *prefer* names (the file
        or report row jumped from). Returns that event's utc_ms, or None if
        nothing is listed."""
        def named(event):
            if not prefer:
                return False
            if prefer.get('path'):
                return event[_IDX['path']] == prefer['path']
            return (event[_IDX['script']] == prefer.get('script')
                    and event[_IDX['report_rowid']] == prefer.get('rowid'))
        best, best_key = None, None
        for r in range(self._tl_model.rowCount()):
            event = self._tl_model.row(r)
            if event[_IDX['script']] == _LOG_BOUNDARY:
                continue
            key = (abs(event[_IDX['utc_ms']] - utc_ms), not named(event))
            if best_key is None or key < best_key:
                best, best_key = r, key
        if best is None:
            return None
        self._tl_view.selectRow(best)
        self._tl_view.scrollTo(self._tl_model.index(best, 0),
                               QAbstractItemView.ScrollHint.PositionAtCenter)
        return self._tl_model.row(best)[_IDX['utc_ms']]

    def _timeline_update_log_label(self) -> None:
        window = self._tl_log_window
        worker = self._tl_log_worker
        self._tl_log_remove.setVisible(window is not None or worker is not None)
        self._tl_log_label.setVisible(window is not None or worker is not None)
        parts = []
        if window is not None:
            start, end = map(self._timeline_fmt_ms, window['bounds'])
            count = len(window['rows'])
            matching = window.get('matching')
            shown = (f"{matching:,} of {count:,} log records match"
                     if matching is not None else f"{count:,} log records loaded")
            description = f" ({window['description']})" if window['description'] else ""
            parts.append(f"Selected time {self._timeline_fmt_ms(window['center'])}{description}"
                         f" · {start} to {end} · {shown}")
        if worker is not None:
            parts.append(f"Loading Unified Logs around {self._timeline_fmt_ms(worker.center)}…")
        self._tl_log_label.setText("\n".join(parts))

    def _timeline_remove_log_window(self) -> None:
        if self._tl_log_worker:
            self._tl_log_worker.requestInterruption()
            self._tl_log_worker = None
        self._tl_log_window = None
        self._timeline_update_log_label()
        self._tl_fill_pending = True
        if self._tl_source.currentData() == _LOG_WINDOW:
            self._tl_source.blockSignals(True)
            self._tl_source.setCurrentIndex(0)
            self._tl_source.blockSignals(False)
        self._timeline_load()

    def _timeline_focus_log_window(self, window) -> None:
        self._timeline_reset_filters(window['bounds'])
        self._timeline_update_log_label()
        self._tl_fill_pending = True
        self._timeline_load(center_ms=window['center'])

    def _timeline_show_unified_window(self, utc_ms: int, what: str = "") -> None:
        case_dir = self._case_dir

        def show():
            if self._case_dir != case_dir:
                return
            previous = self._tl_log_window
            worker = self._tl_log_worker
            if worker and worker.center == utc_ms:
                return
            if previous and previous['center'] == utc_ms and worker is None:
                self._timeline_focus_log_window(previous)
                return
            if previous or worker:
                answer = QMessageBox.question(
                    self, "Replace Unified Log window?",
                    "Load logs around a different time and replace the current window?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes or self._case_dir != case_dir:
                    return
            if worker:
                worker.requestInterruption()
            worker = TimelineLogWindowWorker(case_dir, self.zip_path, self._adapter, utc_ms, what)
            worker.done.connect(self._timeline_on_log_window)
            self._tl_old_workers = [w for w in getattr(self, '_tl_old_workers', ()) if w.isRunning()]
            self._tl_old_workers.append(worker)
            self._tl_log_worker = worker
            self._timeline_update_log_label()
            worker.start()

        self._timeline_when_ready(show)

    def _timeline_on_log_window(self, worker, window, error) -> None:
        if self._tl_log_worker is not worker or self._case_dir != worker.case_dir:
            return
        self._tl_log_worker = None
        if error:
            self._timeline_update_log_label()
            self._tl_status.setText(f"Could not load Unified Logs: {error}")
            return
        self._tl_log_window = window
        self._timeline_focus_log_window(window)

    def _timeline_show_around(self, utc_ms: int, what: str = "", minutes=None,
                              prefer=None) -> None:
        """Switch to the Timeline with a window of ±*minutes* (default: the
        tab's Around setting) on *utc_ms*; *what* says where the time came
        from."""
        def _go():
            m = int(minutes or self._tl_around.value())
            self._timeline_reset_filters((utc_ms - m * 60_000, utc_ms + m * 60_000))
            self._timeline_reveal_hidden_at(utc_ms, prefer)
            self._tl_marker = {'kind': 'around', 'ms': utc_ms, 'what': what, 'minutes': m,
                               'prefer': prefer}
            self._timeline_load(center_ms=utc_ms,
                                then=lambda: self._timeline_mark_nearest(utc_ms))
        self._timeline_when_ready(_go)

    def _timeline_reveal_hidden_at(self, utc_ms: int, prefer=None) -> None:
        """A jump from a report row or a file to its time: when the only
        events at exactly that time are of a hidden kind (a background
        event, a file inside a burst), tick that box so the event itself is
        listed and selected, not a neighbour. One indexed lookup on utc_ms."""
        try:
            with closing(_open_cache_db(self._case_dir)) as cache:
                kinds = timeline.kind_counts(cache, int(utc_ms), int(utc_ms))
                own = self._timeline_kinds_of(cache, int(utc_ms), prefer)
        except Exception:
            return
        if own is not None:              # the very event jumped from: show its kind
            kinds = {k: 1 for k in own}
        elif kinds.get('', 0) or kinds.get(timeline.KIND_BURST, 0):
            return                       # an event at that time is shown already
        for kind, box in ((timeline.KIND_BACKGROUND, self._tl_show_background),
                          (timeline.KIND_BURST_MEMBER, self._tl_show_burst_files)):
            if kinds.get(kind) and not box.isChecked():
                box.blockSignals(True)
                box.setChecked(True)
                box.blockSignals(False)

    @staticmethod
    def _timeline_kinds_of(cache, utc_ms: int, prefer):
        """The kinds of the events at *utc_ms* that *prefer* names, or None
        (no identity given, or no such event)."""
        if not prefer:
            return None
        if prefer.get('path'):
            rows = cache.execute("SELECT COALESCE(kind, '') FROM timeline_events "
                                 "WHERE utc_ms=? AND path=?", (utc_ms, prefer['path'])).fetchall()
        elif prefer.get('script'):
            rows = cache.execute("SELECT COALESCE(kind, '') FROM timeline_events WHERE utc_ms=? "
                                 "AND script=? AND report_rowid=?",
                                 (utc_ms, prefer['script'], prefer.get('rowid'))).fetchall()
        else:
            return None
        return {r[0] for r in rows} or None

    def _timeline_mark_nearest(self, utc_ms: int) -> None:
        """After a "Go to" / "around" load: select the nearest event and
        say how far it is from the time asked for."""
        mk = getattr(self, '_tl_marker', None)
        if not mk or mk['ms'] != utc_ms:
            return
        mk['nearest'] = self._timeline_select_nearest(utc_ms, mk.get('prefer'))
        self._timeline_set_around_label()

    def _timeline_go_to(self, utc_ms: int, what: str = "", prefer=None) -> None:
        """Switch to the Timeline with no filters and select the event
        nearest *utc_ms*; the note says how far that event is from it."""
        def _go():
            self._timeline_reset_filters(None)
            self._timeline_reveal_hidden_at(utc_ms, prefer)
            self._tl_marker = {'kind': 'goto', 'ms': utc_ms, 'what': what, 'prefer': prefer}
            self._timeline_load(center_ms=utc_ms,
                                then=lambda: self._timeline_mark_nearest(utc_ms))
        self._timeline_when_ready(_go)

    @staticmethod
    def _timeline_span_text(ms: int) -> str:
        ms = abs(int(ms))
        if ms < 1000:
            return f"{ms} ms"
        secs = ms // 1000
        d, rem = divmod(secs, 86400)
        h, rem = divmod(rem, 3600)
        m, s = divmod(rem, 60)
        parts = [f"{d} d" if d else "", f"{h} h" if h else "", f"{m} min" if m else "",
                 f"{s} s" if s and not d else ""]
        return " ".join(p for p in parts if p) or "0 s"

    def _timeline_set_around_label(self) -> None:
        mk = getattr(self, '_tl_marker', None)
        if not mk:
            self._tl_around_label.setVisible(False)
            return
        when = self._timeline_fmt_ms(mk['ms'])
        src = f" — {mk['what']}" if mk.get('what') else ""
        if mk['kind'] == 'around':
            m = mk['minutes']
            width = (f"{m // 1440} day{'s' if m // 1440 != 1 else ''}" if m % 1440 == 0
                     else f"{m // 60} h" if m % 60 == 0 else f"{m} min")
            text = f"Activity ±{width} around {when}{src}"
        else:
            text = f"Went to {when}{src}"
        near = mk.get('nearest')
        if near is None:
            text += ". No event is listed."
        elif near == mk['ms']:
            text += ". Selected: an event at exactly this time."
        else:
            gap = self._timeline_span_text(near - mk['ms'])
            text += (f". Selected: the nearest event, {gap} "
                     f"{'after' if near > mk['ms'] else 'before'} this time.")
        self._tl_around_label.setText(text)
        self._tl_around_label.setVisible(True)

    def _timeline_refresh_times(self) -> None:
        """The time setting changed (TimestampDisplayMixin): redraw the
        Time column, the note and the status line in the new zone. The
        window inputs stay in UTC and say so."""
        if not hasattr(self, '_tl_model'):
            return
        self._tl_model.layoutChanged.emit()
        self._timeline_set_around_label()
        self._timeline_update_log_label()
        if getattr(self, '_case_dir', None) and self._tl_built_for == self._case_dir:
            mk = getattr(self, '_tl_marker', None)
            self._timeline_load(center_ms=mk['ms'] if mk else None)

    def _timeline_open_row(self, index) -> None:
        if not index.isValid():
            return
        r = self._tl_model.row(index.row())
        if r[_IDX['script']] == _LOG_BOUNDARY:
            return
        if r[_IDX['script']] == _LOG_WINDOW:
            if r[_IDX['path']]:
                self.center_tabs.setCurrentIndex(0)
                self.navigate_tree_to_path(r[_IDX['path']])
            return
        if r[_IDX['script']] == timeline.ARCHIVE_SCRIPT:
            self.center_tabs.setCurrentIndex(0)
            self.navigate_tree_to_path(r[_IDX['path']])     # inside the archive
            return
        if r[_IDX['kind']] == timeline.KIND_BURST:
            self.center_tabs.setCurrentIndex(0)
            self.navigate_tree_to_path(r[_IDX['path']])     # the folder of the burst
            return
        if r[_IDX['script']] in timeline.FILE_SCRIPTS:
            self._open_parent_folder_from_search(r[_IDX['path']])
            return
        self._art_jump_to_report_row(r[_IDX['script']], r[_IDX['report_rowid']])

    def _timeline_context_menu(self, pos) -> None:
        index = self._tl_view.indexAt(pos)
        if not index.isValid():
            return
        r = self._tl_model.row(index.row())
        menu = QMenu(self._tl_view)
        if r[_IDX['script']] == _LOG_BOUNDARY:
            return
        is_file = r[_IDX['script']] in (*timeline.FILE_SCRIPTS, _LOG_WINDOW)
        if r[_IDX['script']] != _LOG_WINDOW or r[_IDX['path']]:
            menu.addAction("Show in File Browser" if is_file else "Open in report").triggered.connect(
                lambda _=False, ix=index: self._timeline_open_row(ix))
        what = f"{r[_IDX['source']]}: {r[_IDX['event']] or r[_IDX['meaning']]}"
        menu.addAction("Show activity around this time (±Around)").triggered.connect(
            lambda _=False: self._timeline_show_around(r[_IDX['utc_ms']], what))
        self._timeline_add_time_menu(menu, [("this event", r[_IDX['utc_ms']], what)])
        menu.exec(self._tl_view.viewport().mapToGlobal(pos))

    # ── sources ──────────────────────────────────────────────────────────
    def _timeline_show_sources(self) -> None:
        if not self._case_dir:
            return
        with closing(_open_cache_db(self._case_dir)) as cache:
            rows = timeline.source_list(cache)
        dlg = QDialog(self)
        dlg.setWindowTitle("Timeline sources")
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(
            "Every report in this case with a time column, and what happened to it. "
            "A report not run on this case is not listed unless it declares Timeline times."))
        heads = ["Source", "Time column", "Status", "Events", "Blank", "Zero",
                 "Not a time", "Outside 2000–2100 (kept, labelled)", "Note"]
        table = QTableWidget(len(rows), len(heads))
        table.setHorizontalHeaderLabels(heads)
        for i, s in enumerate(rows):
            _script, label, field, status, ev, blank, zero, bad, odd, note = s
            vals = [label, field, status] + ['' if v is None else f"{v:,}"
                                             for v in (ev, blank, zero, bad, odd)] + [note or '']
            for j, v in enumerate(vals):
                table.setItem(i, j, QTableWidgetItem(v))
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(table)
        dlg.resize(1200, 500)
        dlg.exec()
