"""Keyword Search ▸ "Unified Log" mode (F-185): search the decoded Unified Log
messages, one of the three ways into the log (known-value reports, around a
time, message search). The search runs in the native helper
(`unified_log_case.search_records`), which reads the log files in place in
the case archive and decodes every trace file, so a value written as a
number, hash, address or time (text only once decoded) is found. "Quick"
decodes only the files whose raw bytes hold the term: faster, but it misses
those values and a term that spans a message's wording and a value, and the
status says so. A dialog shows the steps, files decoded, records found and
the time left (`UnifiedLogSearchDialog`). Results are a table of records;
double-click shows the whole record, the menu opens the Timeline around it
or the trace file.

Every search is kept in the case's caseresults.db (unified_log_searches,
unified_log_search_hits) and listed under Recent in this mode, so it can be
reviewed again without decoding the log again; a new run of the same term
and mode replaces it.
"""

import time
from functools import partial
from contextlib import closing
from datetime import datetime, timezone

from PySide6.QtCore import QSortFilterProxyModel, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout,
    QLabel, QMenu, QPlainTextEdit, QProgressBar, QPushButton, QTableView, QVBoxLayout,
)

COLUMNS = ("Time (UTC)", "Process", "PID", "Type", "Subsystem", "Category", "Message", "Trace File")
SORT_ROLE = Qt.ItemDataRole.UserRole + 1
RECORD_ROLE = Qt.ItemDataRole.UserRole + 2
SHOW_LIMIT = 50_000          # rows put in the table; the status says when more were found
BATCH = 500


HIT_FIELDS = ("timestamp", "timestamp_ms", "process", "pid", "event_type", "log_type",
              "subsystem", "category", "message", "evidence", "source_path", "capture")


def save_search(case_dir, term, exact, records, *, record_count, complete, summaries, seconds, discarded=lambda: False):
    """Keep a search's records in caseresults.db, replacing an earlier run of
    the same term and mode. Qt-free (run on the search worker). Returns its id."""
    from db_utils import _open_results_db
    with closing(_open_results_db(case_dir)) as db, db:
        db.execute("DELETE FROM unified_log_searches WHERE term = ? AND exact = ?", (term, int(exact)))
        search_id = db.execute(
            """INSERT INTO unified_log_searches (term, exact, run_at, complete, record_count,
               saved_count, decoded_files, trace_files, in_format_strings, seconds)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (term, int(exact), int(time.time()), int(complete), record_count, len(records),
             sum(s.get("decoded_files", 0) for s in summaries) if summaries else None,
             sum(s.get("trace_files", 0) for s in summaries) if summaries else None,
             int(any(s.get("in_format_strings") for s in summaries)) if summaries else None,
             seconds)).lastrowid
        db.executemany(
            f"INSERT INTO unified_log_search_hits (search_id, {', '.join(HIT_FIELDS)}) "
            f"VALUES (?{', ?' * len(HIT_FIELDS)})",
            ((search_id, *(record.get(field) for field in HIT_FIELDS)) for record in records))
        if discarded():
            db.rollback()
            return None
    return search_id


def list_searches(case_dir, limit=30):
    """The case's kept Unified Log searches, newest first. Qt-free."""
    from db_utils import _open_results_db
    with closing(_open_results_db(case_dir)) as db:
        db.row_factory = __import__("sqlite3").Row
        return [dict(row) for row in db.execute(
            "SELECT * FROM unified_log_searches ORDER BY run_at DESC, id DESC LIMIT ?", (limit,))]


def load_search(case_dir, search_id):
    """(the search's row, its records in time order) or None. Qt-free."""
    from db_utils import _open_results_db
    with closing(_open_results_db(case_dir)) as db:
        db.row_factory = __import__("sqlite3").Row
        meta = db.execute("SELECT * FROM unified_log_searches WHERE id = ?", (search_id,)).fetchone()
        if meta is None:
            return None
        records = [dict(row) for row in db.execute(
            f"SELECT {', '.join(HIT_FIELDS)} FROM unified_log_search_hits WHERE search_id = ? "
            "ORDER BY rowid", (search_id,))]
    return dict(meta), records


QUICK_CAUTION = ("quick check: values written as numbers, hashes, addresses or times "
                 "are missed, run it again without Quick")


def summary_text(meta):
    """The status line for a search: live or kept (same wording). A search
    without "exact" used the quick check (the only mode before 2026-12-18)."""
    count, term = meta["record_count"], meta["term"]
    parts = [f"{count:,} log record{'' if count == 1 else 's'} for “{term}”"]
    if meta.get("trace_files"):
        parts.append(f"decoded {meta.get('decoded_files') or 0:,} of {meta['trace_files']:,} trace files")
    if not meta.get("exact", True):
        parts.append(QUICK_CAUTION)
    if meta.get("in_format_strings"):
        parts.append("the term is also in message templates, so every file was decoded")
    if meta["saved_count"] < count:
        parts.append(f"showing the first {meta['saved_count']:,}: use a longer term")
    if meta.get("seconds") is not None:
        parts.append(f"{meta['seconds']:.1f} s")
    if not meta["complete"]:
        parts.insert(0, "Stopped")
    return " · ".join(parts)


def record_utc_ms(record):
    """UTC milliseconds of a helper record (its RFC 3339 nanosecond time), or None."""
    stamp = record.get("timestamp")
    if not stamp:
        return None
    if record.get("timestamp_ms") is not None:
        return int(record["timestamp_ms"])
    head, _, frac = stamp.rstrip("Z").partition(".")
    seconds = datetime.fromisoformat(head).replace(tzinfo=timezone.utc).timestamp()
    return int(seconds * 1000) + int((frac + "000")[:3])


def utc_text(ms):
    if ms is None:
        return "(time unresolved)"
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " UTC"


def record_type(record):
    kind = record.get("event_type") or ""
    level = record.get("log_type") or ""
    return f"{kind} {level}".strip() if level and level != kind else kind


def eta_text(seconds):
    if seconds < 60:
        return f"about {max(1, round(seconds))} s left"
    return f"about {round(seconds / 60)} min left"


class UnifiedLogSearchDialog(QDialog):
    """Progress of one Unified Log search, laid out as Keyword Search's
    (term, step log, count line, bar, Cancel → Close); not modal, so the
    results can be read while it runs. The time left comes from the bytes
    decoded so far and is shown once there is enough to go on."""

    cancelled = Signal()

    def __init__(self, term, quick, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Unified Log Search")
        self.setModal(False)
        self.setMinimumWidth(520)
        self._finished = False
        self._started = None          # (monotonic time, bytes done) when decoding began
        self._records = 0
        self._last = None
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        title = QLabel()
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setText(f"Searching the Unified Log for: {term}"
                      + ("  (Quick: text values only)" if quick else ""))
        layout.addWidget(title)
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setFixedHeight(100)
        self._log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(self._log)
        self._label = QLabel("Starting…")
        self._label.setWordWrap(True)
        layout.addWidget(self._label)
        self._bar = QProgressBar()
        self._bar.setRange(0, 0)
        layout.addWidget(self._bar)
        row = QHBoxLayout()
        row.addStretch()
        self._button = QPushButton("Cancel")
        self._button.clicked.connect(self._on_button)
        row.addWidget(self._button)
        layout.addLayout(row)

    def add_step(self, text):
        self._log.appendPlainText(text)
        self._log.verticalScrollBar().setValue(self._log.verticalScrollBar().maximum())
        if self._last is None:
            self._label.setText(text)

    def set_records(self, count):
        if self._finished:
            return
        self._records = count
        if self._last is not None:
            self._show(*self._last)

    def update_progress(self, capture, captures, info):
        if self._finished:
            return
        self._last = (capture, captures, info)
        self._show(capture, captures, info)

    def _show(self, capture, captures, info):
        done, total = info.get("bytes_done", 0), info.get("bytes_total", 0)
        files, files_total = info.get("files_done", 0), info.get("files_total", 0)
        if self._started is None or self._started[2] != capture:
            self._started = (time.monotonic(), done, capture)
        if total:
            self._bar.setRange(0, 1000)
            self._bar.setValue(int(1000 * done / total))
        parts = []
        if captures > 1:
            parts.append(f"Capture {capture} of {captures}")
        parts.append(f"Decoded {files:,} / {files_total:,} trace files")
        parts.append(f"{self._records:,} record{'' if self._records == 1 else 's'} found")
        began, at_start, _ = self._started
        elapsed, gained = time.monotonic() - began, done - at_start
        if total and done < total and elapsed >= 1.5 and gained > 0:
            parts.append(eta_text((total - done) * elapsed / gained)
                         + (" in this capture" if captures > 1 else ""))
        self._label.setText("  ·  ".join(parts))

    def is_finished(self):
        return self._finished

    def finish(self, text, complete=True):
        self._finished = True
        self._bar.setRange(0, 1)
        self._bar.setValue(1 if complete else 0)
        self._label.setText(text)
        self._log.appendPlainText(text)
        self._button.setText("Close")

    def _on_button(self):
        if self._finished:
            self.close()
        else:
            self._button.setEnabled(False)
            self._label.setText("Stopping…")
            self.cancelled.emit()

    def closeEvent(self, event):
        if not self._finished:
            self.cancelled.emit()       # closing it stops the search, as Cancel does
        super().closeEvent(event)


class UnifiedLogSearchWorker(QThread):
    rows_found = Signal(list)
    stage = Signal(str)
    progress = Signal(int, int, dict)   # capture number, captures, the helper's progress
    done = Signal(int, str, list, bool, float, str)  # count, error, summaries, stopped, seconds, save note

    def __init__(self, zip_path, case_dir, adapter, term, exact, parent=None):
        super().__init__(parent)
        self._args = (zip_path, case_dir, adapter, term, exact)
        self._stopped = False
        self._discarded = False

    def stop(self):
        self._stopped = True

    def discard(self):
        self._discarded = True
        self.stop()

    def run(self):
        import unified_log_case
        zip_path, case_dir, adapter, term, exact = self._args
        summaries, batch, kept, count, error = [], [], [], 0, ""
        started = time.monotonic()
        try:
            for record in unified_log_case.search_records(
                    zip_path, case_dir, adapter, term, exact=exact,
                    cancelled=lambda: self._stopped,
                    on_summary=lambda _source, info: summaries.append(info),
                    on_stage=self.stage.emit,
                    on_progress=self.progress.emit):
                count += 1
                if count <= SHOW_LIMIT:
                    batch.append(record)
                    kept.append(record)
                    if len(batch) >= BATCH:
                        self.rows_found.emit(batch)
                        batch = []
        except Exception as exc:           # shown in the status line, never raised into Qt
            error = str(exc) or type(exc).__name__
        if batch:
            self.rows_found.emit(batch)
        seconds = time.monotonic() - started
        note = ""
        if not error and not self._discarded:
            try:
                save_search(case_dir, term, exact, kept, record_count=count, complete=not self._stopped,
                            summaries=summaries, seconds=seconds, discarded=lambda: self._discarded)
            except Exception as exc:      # the results stay on screen; say they were not kept
                note = f"not kept for later review ({exc})"
        self.done.emit(count, error, summaries, self._stopped, seconds, note)


class UnifiedLogSearchMixin:
    """The Unified Log mode's widgets and run; KeywordSearchMixin calls the hooks."""

    def _ul_build_widgets(self, search_ctrl, layout):
        self.search_ul_quick = QCheckBox("Quick")
        self.search_ul_quick.setToolTip(
            "Decode only the trace files whose raw bytes hold the term. Faster, but it misses "
            "values written as numbers, hashes, IP addresses or times (they are text only once "
            "decoded) and a term that runs from a message's wording into a value. Off: every "
            "trace file is decoded and every record is found.")
        self.search_ul_quick.setVisible(False)
        search_ctrl.insertWidget(search_ctrl.indexOf(self.search_mode_combo) + 1, self.search_ul_quick)
        self._ul_model = QStandardItemModel(0, len(COLUMNS))
        self._ul_model.setHorizontalHeaderLabels(COLUMNS)
        self._ul_proxy = QSortFilterProxyModel(self)
        self._ul_proxy.setSourceModel(self._ul_model)
        self._ul_proxy.setSortRole(SORT_ROLE)
        self._ul_view = QTableView()
        self._ul_view.setModel(self._ul_proxy)
        self._ul_view.setSortingEnabled(True)
        self._ul_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._ul_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._ul_view.setAlternatingRowColors(True)
        self._ul_view.setWordWrap(False)
        self._ul_view.verticalHeader().setVisible(False)
        self._ul_view.verticalHeader().setDefaultSectionSize(self._ul_view.fontMetrics().height() + 6)
        header = self._ul_view.horizontalHeader()
        for column, width in enumerate((190, 150, 60, 110, 170, 110, 520, 260)):
            header.resizeSection(column, width)
        header.setStretchLastSection(True)
        self._ul_view.doubleClicked.connect(self._ul_show_record)
        self._ul_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._ul_view.customContextMenuRequested.connect(self._ul_context_menu)
        self._ul_view.setVisible(False)
        layout.addWidget(self._ul_view, stretch=1)
        self._ul_worker = None
        self._ul_request = 0
        self._ul_cleanup = {}
        self._ul_term = ""
        self._ul_feed = []
        self._ul_dialog = None
        self._ul_exact = True

    def _ul_mode_changed(self, active):
        self.search_ul_quick.setVisible(active)
        self._ul_view.setVisible(active)
        self.search_results_view.setVisible(not active)
        self.search_scope_combo.setVisible(not active)
        self.search_layout_combo.setVisible(not active)
        self.search_field.setPlaceholderText(
            "Name, GUID, bundle id or words in a log message…" if active else "Enter keyword…")

    def _ul_start(self, term):
        self._ul_found = 0          # records the search found; the table holds up to SHOW_LIMIT
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir:
            self.search_status.setText("Open an FFS case to search the Unified Log.")
            return
        self._ul_reset_request()
        self._ul_model.removeRows(0, self._ul_model.rowCount())
        self._ul_term = term
        exact = not self.search_ul_quick.isChecked()
        self._ul_exact = exact
        worker = UnifiedLogSearchWorker(self.zip_path, case_dir, self._adapter, term, exact, parent=self)
        self._ul_worker = worker
        self._ul_open_dialog(term, exact)
        worker.rows_found.connect(lambda rows: self._ul_add_rows(rows) if worker is self._ul_worker else None)
        worker.stage.connect(lambda text: self._ul_stage(text) if worker is self._ul_worker else None)
        worker.progress.connect(
            lambda *info: self._ul_dialog.update_progress(*info)
            if worker is self._ul_worker and self._ul_dialog is not None else None)
        worker.done.connect(lambda *result: self._ul_done(*result) if worker is self._ul_worker else None)
        cleanup = partial(self._ul_release_thread, worker)
        self._ul_cleanup[worker] = cleanup
        worker.finished.connect(cleanup, Qt.ConnectionType.QueuedConnection)
        self._ul_feed = []
        self.search_btn.setEnabled(False)
        self.search_stop_btn.setEnabled(True)
        self.search_status.setText("Unified Log: preparing…")
        worker.start()

    def _ul_open_dialog(self, term, exact):
        """The progress dialog, in Unified Log mode only: Search All shows
        its own progress for every part."""
        self._ul_close_dialog()
        if getattr(self, "_sa_active", lambda: False)():
            return
        # Kept (not deleted on close) until the next search replaces it: a
        # Python callback on a deleted dialog crashed the test run.
        dialog = UnifiedLogSearchDialog(term, quick=not exact, parent=self)
        dialog.cancelled.connect(self._ul_stop)
        self._ul_dialog = dialog
        dialog.add_step("Reading the log files in place in the case archive.")
        dialog.show()

    def _ul_close_dialog(self):
        dialog, self._ul_dialog = getattr(self, "_ul_dialog", None), None
        if dialog is not None:
            if not dialog.is_finished():
                dialog.finish("Replaced by a new search.", complete=False)
            dialog.close()
            dialog.deleteLater()

    def _ul_stage(self, text):
        self.search_status.setText(text)
        if self._ul_dialog is not None:
            self._ul_dialog.add_step(text)

    def _ul_release_thread(self, worker):
        # finished can arrive before Qt has completed thread teardown.
        if not worker.wait(0):
            QTimer.singleShot(10, lambda: self._ul_release_thread(worker))
            return
        worker.rows_found.disconnect()
        worker.stage.disconnect()
        worker.done.disconnect()
        worker.finished.disconnect(self._ul_cleanup.pop(worker))
        worker.setParent(None)

    def _ul_stop(self):
        worker = getattr(self, "_ul_worker", None)
        if worker is not None:
            worker.stop()

    def _ul_reset_request(self):
        self._ul_found = 0          # records the search found; the table holds up to SHOW_LIMIT
        if not hasattr(self, "_ul_request"):
            return
        self._ul_request += 1
        worker, self._ul_worker = self._ul_worker, None
        if worker is not None:
            worker.discard()
            self._ul_close_dialog()
        self._ul_feed = []
        self.search_btn.setEnabled(True)
        self.search_stop_btn.setEnabled(False)

    def _ul_shutdown(self):
        self._ul_reset_request()
        for worker in self.findChildren(UnifiedLogSearchWorker):
            worker.discard()
            worker.wait()

    def _ul_add_rows(self, records):
        # Sorting stays off while rows arrive (a re-sort per batch paused the
        # window 258 ms at 20,000 rows) and is switched on when the search ends.
        self._ul_view.setSortingEnabled(False)
        for record in records:
            ms = record_utc_ms(record)
            process = record.get("process") or ""
            message = record.get("message") or ""
            values = (
                (utc_text(ms), ms if ms is not None else -1),
                (process.rsplit("/", 1)[-1], process),
                (str(record.get("pid") if record.get("pid") is not None else ""), record.get("pid") or 0),
                (record_type(record), record_type(record)),
                (record.get("subsystem") or "", record.get("subsystem") or ""),
                (record.get("category") or "", record.get("category") or ""),
                (message.split("\n", 1)[0][:500], message),
                (record.get("source_path") or record.get("evidence") or "", record.get("source_path") or ""),
            )
            row = []
            for text, key in values:
                item = QStandardItem(text)
                item.setData(key, SORT_ROLE)
                row.append(item)
            row[0].setData(record, RECORD_ROLE)
            row[1].setToolTip(process)
            if ms is not None and hasattr(self, "format_ts"):
                row[0].setToolTip(self.format_ts(ms / 1000))
            row[6].setToolTip(message[:2000])
            self._ul_model.appendRow(row)
        self.search_status.setText(f"Unified Log: {self._ul_model.rowCount():,} records so far…")
        if getattr(self, "_ul_dialog", None) is not None:
            self._ul_dialog.set_records(self._ul_model.rowCount())

    def _ul_done(self, count, error, summaries, stopped, seconds, save_note=""):
        self._ul_found = count
        self._ul_worker = None
        self._ul_view.setSortingEnabled(True)
        self.search_btn.setEnabled(True)
        self.search_stop_btn.setEnabled(False)
        dialog = getattr(self, "_ul_dialog", None)
        if error:
            self.search_status.setText(f"Unified Log search failed: {error}")
            if dialog is not None:
                dialog.finish(f"Search failed: {error}", complete=False)
            return
        meta = {"term": self._ul_term, "record_count": count, "saved_count": min(count, SHOW_LIMIT),
                "complete": not stopped, "seconds": seconds, "exact": self._ul_exact,
                "decoded_files": sum(s.get("decoded_files", 0) for s in summaries),
                "trace_files": sum(s.get("trace_files", 0) for s in summaries),
                "in_format_strings": any(s.get("in_format_strings") for s in summaries)}
        text = summary_text(meta)
        self.search_status.setText(f"{text} · {save_note}" if save_note else text)
        if dialog is not None:
            dialog.finish(f"{text} · {save_note}" if save_note else text, complete=not stopped)
        if hasattr(self, "_refresh_search_recent_combo"):
            self._refresh_search_recent_combo()

    # ── kept searches (Recent, in this mode) ─────────────────────────────────

    def _ul_refresh_recent(self):
        """Fill the Recent list with this case's kept Unified Log searches."""
        import off_window
        combo = self.search_recent_combo
        case_dir = getattr(self, "_case_dir", None)

        def fill(searches):
            if getattr(self, "_case_dir", None) != case_dir or not self._ul_mode_active():
                return
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("Recent Unified Log searches…")
            first = combo.model().item(0)
            first.setFlags(first.flags() & ~(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled))
            for search in searches:
                label = f"{search['term']}{'' if search['exact'] else ' · Quick'} · {search['record_count']:,}"
                combo.addItem(label, userData=("unified_log", search["id"]))
            combo.blockSignals(False)

        fill([])
        if case_dir:
            off_window.run("unified log recent", list_searches, case_dir, done=fill,
                           failed=lambda _message: None)

    def _ul_mode_active(self):
        return self.search_mode_combo.currentData() == "unified_log"

    def _ul_clear(self):
        """A new case: no rows or kept search of the previous one stay on screen."""
        self._ul_found = 0          # records the search found; the table holds up to SHOW_LIMIT
        if not hasattr(self, "_ul_model"):
            return
        self._ul_reset_request()
        self._ul_model.removeRows(0, self._ul_model.rowCount())
        self._ul_term = ""
        self._ul_feed = []

    def _ul_open_saved(self, search_id):
        import off_window
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir:
            return
        self._ul_reset_request()
        self._ul_feed = []
        self._ul_model.removeRows(0, self._ul_model.rowCount())
        self.search_status.setText("Opening a kept Unified Log search…")
        request = self._ul_request

        def failed(message):
            self.search_status.setText(f"Could not open the kept search: {message}")
            self._ul_saved_shown(False)

        off_window.run("unified log open", load_search, case_dir, search_id,
                       done=lambda result: self._ul_show_saved(case_dir, result),
                       failed=failed,
                       still_valid=lambda: self._ul_request == request and self._case_dir == case_dir)

    def _ul_show_records(self, records, note):
        """Show *records* (e.g. a bookmark group's log records) in this
        mode's table, with *note* as the status; no search is run."""
        if hasattr(self, "center_tabs"):
            self.center_tabs.setCurrentIndex(2)
        self.search_mode_combo.setCurrentIndex(self.search_mode_combo.findData("unified_log"))
        self._ul_reset_request()
        self._ul_feed = []
        self._ul_model.removeRows(0, self._ul_model.rowCount())
        self._ul_add_rows(list(records))
        self._ul_view.setSortingEnabled(True)
        self.search_status.setText(note)

    def _ul_show_saved(self, case_dir, result):
        if getattr(self, "_case_dir", None) != case_dir:
            return
        if result is None:
            self.search_status.setText("That kept search is no longer in this case.")
            self._ul_saved_shown(False)
            return
        meta, records = result
        self._ul_found = meta["record_count"]
        self._ul_term = meta["term"]
        self.search_field.setText(meta["term"])
        self.search_ul_quick.setChecked(not meta["exact"])
        run_at = datetime.fromtimestamp(meta["run_at"]).astimezone()
        note = (f"Kept search, run {run_at.strftime('%Y-%m-%d %H:%M')} "
                f"(this computer's time, UTC{run_at.strftime('%z')[:3]}:{run_at.strftime('%z')[3:]}): "
                f"{summary_text(meta)} · press Search to run it again")
        # in pieces, so a large kept search does not hold the window
        self._ul_feed = list(records)
        request = self._ul_request

        def feed():
            if request != self._ul_request:
                return
            if not self._ul_feed:
                self._ul_view.setSortingEnabled(True)
                self.search_status.setText(note)
                self._ul_saved_shown(True)
                return
            chunk, self._ul_feed = self._ul_feed[:BATCH], self._ul_feed[BATCH:]
            self._ul_add_rows(chunk)
            QTimer.singleShot(0, feed)

        feed()

    def _ul_saved_shown(self, ok):
        """A kept search has been shown (or was gone); Search All listens."""

    def _ul_record(self, index):
        source = self._ul_proxy.mapToSource(index)
        return self._ul_model.item(source.row(), 0).data(RECORD_ROLE)

    def _ul_show_record(self, index):
        record = self._ul_record(index)
        if not record:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Unified Log record")
        dialog.resize(900, 560)
        text = QPlainTextEdit(dialog)
        text.setReadOnly(True)
        ms = record_utc_ms(record)
        text.setPlainText("\n".join((
            f"Time:       {utc_text(ms)}",
            f"Process:    {record.get('process') or ''} (PID {record.get('pid')})",
            f"Type:       {record_type(record)}",
            f"Subsystem:  {record.get('subsystem') or ''}",
            f"Category:   {record.get('category') or ''}",
            f"Trace file: {record.get('source_path') or record.get('evidence') or ''}",
            "",
            record.get("message") or "",
        )))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(text)
        layout.addWidget(buttons)
        dialog.exec()

    def _ul_context_menu(self, pos):
        index = self._ul_view.indexAt(pos)
        if not index.isValid():
            return
        record = self._ul_record(index)
        if not record:
            return
        menu = QMenu(self._ul_view)
        ms = record_utc_ms(record)
        what = f"Unified Log search “{self._ul_term}”: {(record.get('process') or '').rsplit('/', 1)[-1]}"
        menu.addAction("Show record…").triggered.connect(lambda: self._ul_show_record(index))
        if ms is not None and hasattr(self, "_timeline_show_around"):
            menu.addAction("Show activity around this time (Timeline)").triggered.connect(
                lambda: self._timeline_show_around(ms, what))
        if record.get("source_path") and hasattr(self, "navigate_tree_to_path"):
            menu.addAction("Show trace file in File Browser").triggered.connect(
                lambda: self.navigate_tree_to_path(record["source_path"]))
        if hasattr(self, "_record_bookmark_submenu"):
            rows = sorted({ix.row() for ix in self._ul_view.selectionModel().selectedRows()} | {index.row()})

            def records():
                import bookmark_records
                picked = (self._ul_record(self._ul_proxy.index(r, 0)) for r in rows)
                return [bookmark_records.log_record(rec) for rec in picked if rec]
            menu.addSeparator()
            self._record_bookmark_submenu(menu, records)
        menu.addSeparator()
        menu.addAction("Copy message").triggered.connect(
            lambda: QApplication.clipboard().setText(record.get("message") or ""))
        menu.addAction("Copy row").triggered.connect(lambda: QApplication.clipboard().setText("\t".join((
            utc_text(ms), record.get("process") or "", str(record.get("pid") or ""), record_type(record),
            record.get("subsystem") or "", record.get("category") or "",
            (record.get("message") or "").replace("\n", " "), record.get("source_path") or "",
        ))))
        menu.exec(self._ul_view.viewport().mapToGlobal(pos))
