"""Keyword Search ▸ "Unified Log" mode (F-185): search the decoded Unified Log
messages, one of the three ways into the log (known-value reports, around a
time, message search). The search runs in the native helper
(`unified_log_case.search_records`): a pre-scan of the decompressed trace
blocks picks the files that may hold the term and only those are decoded,
so the result equals a full decode for a term inside one value or inside the
fixed wording. "Decode all" decodes every file (for a term that spans
wording and a value). Results are a table of records; double-click shows
the whole record, the menu opens the Timeline around it or the trace file.
Finished searches are stored under Recent searches in caseresults.db
(`search_index` + `unified_log_search_results`) so the same rows can be
opened again without re-decoding.
"""

import json
import time
from contextlib import closing
from datetime import datetime, timezone

from PySide6.QtCore import QSortFilterProxyModel, Qt, QThread, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QDialogButtonBox, QMenu,
    QMessageBox, QPlainTextEdit, QTableView, QVBoxLayout,
)

COLUMNS = ("Time (UTC)", "Process", "PID", "Type", "Subsystem", "Category", "Message", "Trace File")
SORT_ROLE = Qt.ItemDataRole.UserRole + 1
RECORD_ROLE = Qt.ItemDataRole.UserRole + 2
SHOW_LIMIT = 50_000          # rows put in the table; the status says when more were found
BATCH = 500
# Scope labels in search_index (same \x00 encoding as keyword_search._SCOPE_SEP).
SCOPE = "Unified Log"
SCOPE_DECODE_ALL = "Unified Log, decode all"
_SCOPE_SEP = "\x00"


def scope_label(exact: bool) -> str:
    return SCOPE_DECODE_ALL if exact else SCOPE


def is_ul_scope(label: str) -> bool:
    return label == SCOPE or label == SCOPE_DECODE_ALL


def encode_search_key(term: str, exact: bool) -> str:
    return f"{term}{_SCOPE_SEP}{scope_label(exact)}"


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


def _clear_ul_results(db, db_key: str) -> None:
    """Drop saved Unified Log rows for *db_key* (search_index row stays)."""
    row = db.execute("SELECT id FROM search_index WHERE keyword=?", (db_key,)).fetchone()
    if row:
        db.execute("DELETE FROM unified_log_search_results WHERE term_id=?", (row[0],))


def _save_ul_results(db, db_key: str, records: list,
                     decoded: int, total_files: int, stopped: bool) -> None:
    """Write shown Unified Log rows and mark the search_index entry complete."""
    db.execute(
        "UPDATE search_index SET complete=?, files_searched=?, total_files=? WHERE keyword=?",
        (0 if stopped else 1, decoded, total_files, db_key),
    )
    term_row = db.execute("SELECT id FROM search_index WHERE keyword=?", (db_key,)).fetchone()
    if not term_row:
        return
    term_id = term_row[0]
    db.execute("DELETE FROM unified_log_search_results WHERE term_id=?", (term_id,))
    if records:
        db.executemany(
            "INSERT INTO unified_log_search_results (term_id, sort_ord, record_json) VALUES (?,?,?)",
            ((term_id, i, json.dumps(record, ensure_ascii=False, separators=(",", ":")))
             for i, record in enumerate(records)),
        )


class UnifiedLogSearchWorker(QThread):
    rows_found = Signal(list)
    stage = Signal(str)
    done = Signal(int, str, list, bool, float)      # count, error, summaries, stopped, seconds

    def __init__(self, zip_path, case_dir, adapter, term, exact, parent=None):
        super().__init__(parent)
        self._args = (zip_path, case_dir, adapter, term, exact)
        self._stopped = False

    def stop(self):
        self._stopped = True

    def run(self):
        import unified_log_case
        zip_path, case_dir, adapter, term, exact = self._args
        summaries, batch, count, error = [], [], 0, ""
        started = time.monotonic()
        try:
            for record in unified_log_case.search_records(
                    zip_path, case_dir, adapter, term, exact=exact,
                    cancelled=lambda: self._stopped,
                    on_summary=lambda _source, info: summaries.append(info),
                    on_stage=self.stage.emit):
                count += 1
                if count <= SHOW_LIMIT:
                    batch.append(record)
                    if len(batch) >= BATCH:
                        self.rows_found.emit(batch)
                        batch = []
        except Exception as exc:           # shown in the status line, never raised into Qt
            error = str(exc) or type(exc).__name__
        if batch:
            self.rows_found.emit(batch)
        self.done.emit(count, error, summaries, self._stopped, time.monotonic() - started)


class UnifiedLogSearchMixin:
    """The Unified Log mode's widgets and run; KeywordSearchMixin calls the hooks."""

    def _ul_build_widgets(self, search_ctrl, layout):
        self.search_ul_exact = QCheckBox("Decode all")
        self.search_ul_exact.setToolTip(
            "Decode every trace file instead of only those whose blocks hold the term. "
            "Slower; finds a term that spans a message's fixed wording and a value.")
        self.search_ul_exact.setVisible(False)
        search_ctrl.insertWidget(search_ctrl.indexOf(self.search_mode_combo) + 1, self.search_ul_exact)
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
        self._ul_term = ""
        self._ul_db_key = ""
        self._ul_pending_records = []

    def _ul_mode_changed(self, active):
        self.search_ul_exact.setVisible(active)
        self._ul_view.setVisible(active)
        self.search_results_view.setVisible(not active)
        self.search_scope_combo.setVisible(not active)
        self.search_layout_combo.setVisible(not active)
        self.search_field.setPlaceholderText(
            "Name, GUID, bundle id or words in a log message…" if active else "Enter keyword…")

    def _ul_start(self, term):
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir:
            self.search_status.setText("Open an FFS case to search the Unified Log.")
            return
        self._ul_stop(wait=True)
        self._ul_model.removeRows(0, self._ul_model.rowCount())
        self._ul_term = term
        self._ul_pending_records = []
        exact = self.search_ul_exact.isChecked()
        db_key = encode_search_key(term, exact)
        self._ul_db_key = db_key
        self._current_search_db_key = db_key
        if hasattr(self, "_save_recent_search"):
            self._save_recent_search(db_key)
        # Clear any prior saved rows for this key before the new run writes.
        from keyword_search import _write_results_db
        _write_results_db(case_dir, lambda db: _clear_ul_results(db, db_key))
        worker = UnifiedLogSearchWorker(self.zip_path, case_dir, self._adapter, term, exact, parent=self)
        self._ul_worker = worker
        worker.rows_found.connect(lambda rows, w=worker: self._ul_add_rows(rows) if w is self._ul_worker else None)
        worker.stage.connect(lambda text, w=worker: self.search_status.setText(text) if w is self._ul_worker else None)
        worker.done.connect(lambda *result, w=worker: self._ul_done(*result) if w is self._ul_worker else None)
        self.search_btn.setEnabled(False)
        self.search_stop_btn.setEnabled(True)
        self.search_status.setText("Unified Log: preparing…")
        worker.start()

    def _ul_stop(self, wait=False):
        worker = getattr(self, "_ul_worker", None)
        if worker is not None and worker.isRunning():
            worker.stop()
            if wait:
                worker.wait()

    def _ul_add_rows(self, records):
        # Sorting stays off while rows arrive (a re-sort per batch paused the
        # window 258 ms at 20,000 rows) and is switched on when the search ends.
        self._ul_view.setSortingEnabled(False)
        self._ul_pending_records.extend(records)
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

    def _ul_done(self, count, error, summaries, stopped, seconds):
        self._ul_view.setSortingEnabled(True)
        self.search_btn.setEnabled(True)
        self.search_stop_btn.setEnabled(False)
        if error:
            self.search_status.setText(f"Unified Log search failed: {error}")
            return
        decoded = sum(s.get("decoded_files", 0) for s in summaries)
        total = sum(s.get("trace_files", 0) for s in summaries)
        parts = [f"{count:,} log records for “{self._ul_term}”"]
        if total:
            parts.append(f"decoded {decoded:,} of {total:,} trace files")
        if any(s.get("in_format_strings") for s in summaries):
            parts.append("the term is also in message templates, so every file was decoded")
        if count > SHOW_LIMIT:
            parts.append(f"showing the first {SHOW_LIMIT:,}: use a longer term")
        parts.append(f"{seconds:.1f} s")
        if stopped:
            parts.insert(0, "Stopped")
        self.search_status.setText(" · ".join(parts))
        case_dir = getattr(self, "_case_dir", None)
        db_key = getattr(self, "_ul_db_key", "") or encode_search_key(
            self._ul_term, self.search_ul_exact.isChecked())
        if case_dir and db_key:
            pending = list(self._ul_pending_records)
            from keyword_search import _write_results_db
            _write_results_db(
                case_dir,
                lambda db, key=db_key, rows=pending, dec=decoded, tot=total, stop=stopped:
                    _save_ul_results(db, key, rows, dec, tot, stop))

    def _ul_load_from_db(self, db_key: str) -> bool:
        """Restore a Unified Log search from caseresults.db. True if loaded."""
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir or not db_key:
            return False
        from keyword_search import _wait_results_db_writes, _decode_search_key
        from db_utils import _open_results_db
        _wait_results_db_writes()
        try:
            with closing(_open_results_db(case_dir)) as db:
                row = db.execute(
                    "SELECT id, complete, files_searched, total_files "
                    "FROM search_index WHERE keyword=?",
                    (db_key,),
                ).fetchone()
                if row is None:
                    return False
                term_id, complete, decoded, total_files = row
                records = [
                    json.loads(blob)
                    for blob, in db.execute(
                        "SELECT record_json FROM unified_log_search_results "
                        "WHERE term_id=? ORDER BY sort_ord",
                        (term_id,),
                    )
                ]
                (saved_count,) = db.execute(
                    "SELECT COUNT(*) FROM unified_log_search_results WHERE term_id=?",
                    (term_id,),
                ).fetchone()
        except Exception:
            return False

        term, label = _decode_search_key(db_key)
        if not complete:
            msg = QMessageBox(self)
            msg.setWindowTitle("Incomplete Unified Log search")
            msg.setText(
                f"The previous Unified Log search for “{term}” was stopped.\n\n"
                f"{saved_count:,} record{'s' if saved_count != 1 else ''} were kept. "
                f"Redo the search from the beginning?"
            )
            redo = msg.addButton("Redo Search", QMessageBox.ButtonRole.AcceptRole)
            msg.addButton("View Incomplete Results", QMessageBox.ButtonRole.RejectRole)
            msg.setDefaultButton(redo)
            msg.exec()
            if msg.clickedButton() == redo:
                self.search_ul_exact.setChecked(label == SCOPE_DECODE_ALL)
                self._ul_start(term)
                return True

        self._ul_stop(wait=True)
        self._ul_model.removeRows(0, self._ul_model.rowCount())
        self._ul_term = term
        self._ul_db_key = db_key
        self._ul_pending_records = []
        self._current_search_db_key = db_key
        if records:
            self._ul_add_rows(records)
        self._ul_view.setSortingEnabled(True)
        self.search_btn.setEnabled(True)
        self.search_stop_btn.setEnabled(False)
        parts = [f"{saved_count:,} log records for “{term}” (from cache)"]
        if total_files:
            parts.append(f"decoded {decoded:,} of {total_files:,} trace files")
        if not complete:
            parts.insert(0, "Incomplete")
        self.search_status.setText(" · ".join(parts))
        return True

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
        menu.addSeparator()
        menu.addAction("Copy message").triggered.connect(
            lambda: QApplication.clipboard().setText(record.get("message") or ""))
        menu.addAction("Copy row").triggered.connect(lambda: QApplication.clipboard().setText("\t".join((
            utc_text(ms), record.get("process") or "", str(record.get("pid") or ""), record_type(record),
            record.get("subsystem") or "", record.get("category") or "",
            (record.get("message") or "").replace("\n", " "), record.get("source_path") or "",
        ))))
        menu.exec(self._ul_view.viewport().mapToGlobal(pos))
