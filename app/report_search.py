"""Keyword Search ▸ "Reports" mode: search the text of every artifact report
already run in this case (caseresults.db `artifact_<script>` tables, deleted-
record reports included). A row matches when any of its stored values
contains the term (Unicode case-insensitive; ' ’ ‘ treated as one
character). SQLite LIKE narrows each table first; the exact check is done on
the candidate rows. Results list the report, the row's time, the matching
columns and the matched text; double-click opens the row in its report.
"""

import re
import time
from contextlib import closing
from datetime import datetime, timezone

from PySide6.QtCore import QSortFilterProxyModel, Qt, QThread, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QApplication, QMenu, QTableView

COLUMNS = ("Report", "Time (UTC)", "Matched Column", "Match", "Row")
SORT_ROLE = Qt.ItemDataRole.UserRole + 1
HIT_ROLE = Qt.ItemDataRole.UserRole + 2
SHOW_LIMIT = 50_000
BATCH = 500
_APOSTROPHES = "'’‘"


def term_pattern(term):
    """The exact test: Unicode case-insensitive, any apostrophe form."""
    parts = ["['’‘]" if c in _APOSTROPHES else re.escape(c) for c in term]
    return re.compile("".join(parts), re.IGNORECASE)


def like_pattern(term):
    """A LIKE pattern that every match also satisfies: SQLite folds case for
    ASCII only, so an apostrophe or other non-ASCII character becomes '_'."""
    out = []
    for c in term:
        if c in "%_\\":
            out.append("\\" + c)
        elif c in _APOSTROPHES or ord(c) > 127:
            out.append("_")
        else:
            out.append(c)
    return "%" + "".join(out) + "%"


def excerpt(value, match, width=60):
    start, end = max(0, match.start() - width), min(len(value), match.end() + width)
    text = value[start:end].replace("\n", " ")
    return ("…" if start else "") + text + ("…" if end < len(value) else "")


def report_catalog(platform):
    """{script: module} for the platform's reports and their deleted-record reports."""
    from artifact_runner import load_artifacts
    catalog = {}
    for script, mod in load_artifacts(platform)[0]:
        catalog[script] = mod
        for deleted in getattr(mod, "deleted_reports", None) or ():
            catalog.setdefault(deleted.__name__, deleted)
    return catalog


def row_time(mod, values):
    """UTC seconds of the row's first declared time column that converts, or None."""
    from timeline import to_unix_seconds
    for field, unit in (getattr(mod, "timestamp_fields", None) or {}).items():
        seconds = to_unix_seconds(values.get(field), unit)
        if seconds is not None:
            return seconds
    return None


def search_reports(case_dir, platform, term, cancelled=lambda: False, limit=SHOW_LIMIT):
    """Yield one hit per matching report row (Qt-free), then a final summary
    dict {"reports": searched, "rows": count}. Stops after *limit* hits."""
    from artifact_db import list_completed_artifacts
    from db_utils import _open_results_db
    exact, like = term_pattern(term.strip()), like_pattern(term.strip())
    catalog = report_catalog(platform)
    searched = count = 0
    with closing(_open_results_db(case_dir)) as db:
        for script in sorted(list_completed_artifacts(db)):
            if cancelled() or count >= limit:
                break
            table = f"artifact_{script}"
            columns = [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]
            if not columns:
                continue
            searched += 1
            mod = catalog.get(script)
            name = getattr(mod, "name", script)
            labels = getattr(mod, "column_labels", None) or {}
            where = " OR ".join(f'"{c}" LIKE ? ESCAPE \'\\\'' for c in columns)
            quoted = ", ".join(f'"{c}"' for c in columns)
            for row in db.execute(f'SELECT rowid, {quoted} FROM "{table}" WHERE {where}', [like] * len(columns)):
                if cancelled():
                    break
                values = dict(zip(columns, row[1:]))
                matched = [(c, exact.search(v)) for c, v in values.items() if v]
                matched = [(c, m) for c, m in matched if m]
                if not matched:
                    continue
                first_column, first = matched[0]
                count += 1
                yield {
                    "script": script, "report": name, "rowid": row[0],
                    "time": row_time(mod, values) if mod else None,
                    "columns": [labels.get(c, c) for c, _ in matched],
                    "match": excerpt(values[first_column], first),
                    "summary": " · ".join(
                        str(values[c])[:80] for c in (getattr(mod, "core_fields", None) or [])[:3]
                        if values.get(c)),
                }
                if count >= limit:
                    break
    yield {"reports": searched, "rows": count}


def report_row_records(case_dir, platform, hits):
    """Bookmark records for report-search hits: each row's values read now
    from its report (a row gone since the search is skipped)."""
    import bookmark_records
    from db_utils import _open_results_db
    catalog = report_catalog(platform)
    out = []
    with closing(_open_results_db(case_dir)) as db:
        for hit in hits:
            table = f"artifact_{hit['script']}"
            cursor = db.execute(f'SELECT * FROM "{table}" WHERE rowid = ?', (hit["rowid"],))
            row = cursor.fetchone()
            if row is None:
                continue
            values = dict(zip([d[0] for d in cursor.description], row))
            out.append(bookmark_records.report_row_record(hit["script"], catalog.get(hit["script"]),
                                                          values, hit["rowid"]))
    return out


def utc_text(seconds):
    if seconds is None:
        return ""
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class ReportSearchWorker(QThread):
    rows_found = Signal(list)
    done = Signal(int, int, str, bool, float)      # rows, reports searched, error, stopped, seconds

    def __init__(self, case_dir, platform, term, parent=None):
        super().__init__(parent)
        self._args = (case_dir, platform, term)
        self._stopped = False

    def stop(self):
        self._stopped = True

    def run(self):
        case_dir, platform, term = self._args
        batch, summary, error = [], {"reports": 0, "rows": 0}, ""
        started = time.monotonic()
        try:
            for hit in search_reports(case_dir, platform, term, cancelled=lambda: self._stopped):
                if "script" not in hit:
                    summary = hit
                    continue
                batch.append(hit)
                if len(batch) >= BATCH:
                    self.rows_found.emit(batch)
                    batch = []
        except Exception as exc:           # shown in the status line, never raised into Qt
            error = str(exc) or type(exc).__name__
        if batch:
            self.rows_found.emit(batch)
        self.done.emit(summary["rows"], summary["reports"], error, self._stopped,
                       time.monotonic() - started)


class ReportSearchMixin:
    """The Reports mode's table and run; KeywordSearchMixin calls the hooks."""

    def _rs_build_widgets(self, layout):
        self._rs_model = QStandardItemModel(0, len(COLUMNS))
        self._rs_model.setHorizontalHeaderLabels(COLUMNS)
        self._rs_proxy = QSortFilterProxyModel(self)
        self._rs_proxy.setSourceModel(self._rs_model)
        self._rs_proxy.setSortRole(SORT_ROLE)
        self._rs_view = QTableView()
        self._rs_view.setModel(self._rs_proxy)
        self._rs_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._rs_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._rs_view.setAlternatingRowColors(True)
        self._rs_view.setWordWrap(False)
        self._rs_view.verticalHeader().setVisible(False)
        self._rs_view.verticalHeader().setDefaultSectionSize(self._rs_view.fontMetrics().height() + 6)
        header = self._rs_view.horizontalHeader()
        for column, width in enumerate((220, 170, 180, 520, 360)):
            header.resizeSection(column, width)
        header.setStretchLastSection(True)
        self._rs_view.doubleClicked.connect(self._rs_open_row)
        self._rs_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._rs_view.customContextMenuRequested.connect(self._rs_context_menu)
        self._rs_view.setVisible(False)
        layout.addWidget(self._rs_view, stretch=1)
        self._rs_worker = None
        self._rs_term = ""
        self._rs_hits = []          # what the table shows, kept for Recent (search_all.py)

    def _rs_mode_changed(self, active):
        self._rs_view.setVisible(active)
        if active:
            self.search_results_view.setVisible(False)
            self.search_scope_combo.setVisible(False)
            self.search_layout_combo.setVisible(False)
            self.search_field.setPlaceholderText("Words, names, numbers or ids in report rows…")

    def _rs_platform(self):
        adapter = getattr(self, "_adapter", None)
        try:
            return "android" if adapter is not None and adapter.is_android(self.folder_map) else "ios"
        except Exception:
            return "ios"

    def _rs_start(self, term):
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir:
            self.search_status.setText("Open a case to search its reports.")
            return
        self._rs_stop(wait=True)
        self._rs_model.removeRows(0, self._rs_model.rowCount())
        self._rs_term = term
        self._rs_hits = []
        worker = ReportSearchWorker(case_dir, self._rs_platform(), term, parent=self)
        self._rs_worker = worker
        worker.rows_found.connect(lambda rows, w=worker: self._rs_add_rows(rows) if w is self._rs_worker else None)
        worker.done.connect(lambda *result, w=worker: self._rs_done(*result) if w is self._rs_worker else None)
        self.search_btn.setEnabled(False)
        self.search_stop_btn.setEnabled(True)
        self.search_status.setText("Searching reports…")
        worker.start()

    def _rs_stop(self, wait=False):
        worker = getattr(self, "_rs_worker", None)
        if worker is not None and worker.isRunning():
            worker.stop()
            if wait:
                worker.wait()

    def _rs_clear(self):
        if not hasattr(self, "_rs_model"):
            return
        self._rs_stop(wait=True)
        self._rs_model.removeRows(0, self._rs_model.rowCount())
        self._rs_term = ""
        self._rs_hits = []

    def _rs_add_rows(self, hits):
        self._rs_view.setSortingEnabled(False)
        self._rs_hits.extend(hits)
        for hit in hits:
            values = (
                (hit["report"], hit["report"].casefold()),
                (utc_text(hit["time"]), hit["time"] if hit["time"] is not None else -1.0),
                (", ".join(hit["columns"]), ", ".join(hit["columns"]).casefold()),
                (hit["match"], hit["match"].casefold()),
                (hit["summary"], hit["summary"].casefold()),
            )
            row = []
            for text, key in values:
                item = QStandardItem(text)
                item.setData(key, SORT_ROLE)
                row.append(item)
            row[0].setData(hit, HIT_ROLE)
            row[3].setToolTip(hit["match"])
            if hit["time"] is not None and hasattr(self, "format_ts"):
                row[1].setToolTip(self.format_ts(hit["time"]))
            self._rs_model.appendRow(row)
        self.search_status.setText(f"Reports: {self._rs_model.rowCount():,} rows so far…")

    def _rs_done(self, rows, reports, error, stopped, seconds):
        self._rs_view.setSortingEnabled(True)
        self.search_btn.setEnabled(True)
        self.search_stop_btn.setEnabled(False)
        if error:
            self.search_status.setText(f"Report search failed: {error}")
            return
        if not reports:
            self.search_status.setText("No reports have been run in this case yet.")
            return
        in_reports = len({self._rs_model.item(r, 0).data(HIT_ROLE)["script"]
                          for r in range(self._rs_model.rowCount())})
        parts = [f"{rows:,} report row{'' if rows == 1 else 's'} for “{self._rs_term}”",
                 f"in {in_reports:,} of {reports:,} report{'' if reports == 1 else 's'}"]
        if rows >= SHOW_LIMIT:
            parts.append(f"stopped at {SHOW_LIMIT:,}: use a longer term")
        parts.append(f"{seconds:.1f} s")
        if stopped:
            parts.insert(0, "Stopped")
        self.search_status.setText(" · ".join(parts))

    def _rs_hit(self, index):
        source = self._rs_proxy.mapToSource(index)
        return self._rs_model.item(source.row(), 0).data(HIT_ROLE)

    def _rs_open_row(self, index):
        hit = self._rs_hit(index)
        if hit and hasattr(self, "_art_jump_to_report_row"):
            self._art_jump_to_report_row(hit["script"], hit["rowid"])

    def _rs_context_menu(self, pos):
        index = self._rs_view.indexAt(pos)
        if not index.isValid():
            return
        hit = self._rs_hit(index)
        if not hit:
            return
        menu = QMenu(self._rs_view)
        menu.addAction("Open row in report").triggered.connect(lambda: self._rs_open_row(index))
        if hasattr(self, "_art_chat_key_column") and self._art_chat_key_column(hit["script"]):
            menu.addAction("Open row in its chat").triggered.connect(
                lambda: self._art_jump_to_chat_row(hit["script"], hit["rowid"]))
        if hit["time"] is not None and hasattr(self, "_timeline_show_around"):
            menu.addAction("Show activity around this time (Timeline)").triggered.connect(
                lambda: self._timeline_show_around(round(hit["time"] * 1000),
                                                   f"Report search “{self._rs_term}”: {hit['report']}"))
        if hasattr(self, "_record_bookmark_submenu"):
            rows = sorted({ix.row() for ix in self._rs_view.selectionModel().selectedRows()} | {index.row()})
            hits = [h for h in (self._rs_hit(self._rs_proxy.index(r, 0)) for r in rows) if h]
            menu.addSeparator()
            self._record_bookmark_submenu(
                menu, lambda: report_row_records(self._case_dir, self._rs_platform(), hits))
        menu.addSeparator()
        menu.addAction("Copy match").triggered.connect(
            lambda: QApplication.clipboard().setText(hit["match"]))
        menu.exec(self._rs_view.viewport().mapToGlobal(pos))
