"""Keyword Search ▸ Unified Log (F-185): launcher, record times, results table.

The native search itself is tested in native/unified_log (cargo test). The
quick check (pre-scan) misses values that are text only once decoded
(numbers, hashes, addresses, times): on CTF23 iOS 16.5, "4484797/2255126"
found 0 records quick and 1,648 with every file decoded, so a full decode is
the default since 2026-12-18 (tests/test_unified_log_in_place.py).
"""
import json
import os
import stat
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]

import unified_log_search as uls  # noqa: E402
from unified_log_events import iter_logarchive  # noqa: E402


def test_record_time_and_type():
    record = {"timestamp": "2023-06-09T17:00:12.340300800Z", "event_type": "Log", "log_type": "Info"}
    assert uls.record_utc_ms(record) == 1686330012340
    assert uls.utc_text(1686330012340) == "2023-06-09 17:00:12.340 UTC"
    assert uls.record_type(record) == "Log Info"
    assert uls.record_type({"event_type": "Statedump"}) == "Statedump"
    assert uls.record_utc_ms({"timestamp": None}) is None and uls.utc_text(None) == "(time unresolved)"
    assert uls.record_utc_ms({"timestamp_ms": 5, "timestamp": None}) is None
    assert uls.record_utc_ms({"timestamp_ms": 5}) is None
    assert uls.record_utc_ms({"timestamp_ms": 1686330012340, "timestamp": record["timestamp"]}) == 1686330012340


def test_launcher_passes_term_and_reads_summary(tmp_path):
    helper = tmp_path / "fake-helper"
    helper.write_text(
        "#!" + sys.executable + "\n"
        "import json, sys\n"
        "print(json.dumps({'argv': sys.argv[1:]}))\n"
        "print(json.dumps({'search': {'decoded_files': 2, 'trace_files': 9}}), file=sys.stderr)\n",
        encoding="utf-8")
    helper.chmod(helper.stat().st_mode | stat.S_IEXEC)
    if os.name == "nt":
        # Windows can't start a "#!" script: a .cmd runs it with this Python.
        script, helper = helper, tmp_path / "fake-helper.cmd"
        helper.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    lines = []
    rows = list(iter_logarchive(helper, tmp_path, workers=3, rule="search",
                                arguments=["Bob’s iPhone", "exact"], on_stderr=lines.append))
    assert rows == [{"argv": [str(tmp_path), "3", "search", "Bob’s iPhone", "exact"]}]
    # the stderr thread may finish just after stdout closes
    for _ in range(100):
        if lines:
            break
        import time
        time.sleep(0.01)
    assert json.loads(lines[0])["search"]["decoded_files"] == 2


def test_results_table_sorts_by_time_and_keeps_the_record(monkeypatch):
    from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTreeView, QVBoxLayout, QWidget
    QApplication.instance() or QApplication([])

    class Host(QWidget, uls.UnifiedLogSearchMixin):
        def __init__(self):
            super().__init__()
            self.search_mode_combo = QComboBox()
            self.search_field = QLineEdit()
            self.search_status = QLabel()
            self.search_btn, self.search_stop_btn = QPushButton(), QPushButton()
            self.search_results_view, self.search_scope_combo = QTreeView(), QComboBox()
            self.search_layout_combo = QComboBox()
            row, layout = QHBoxLayout(), QVBoxLayout(self)
            row.addWidget(self.search_mode_combo)
            layout.addLayout(row)
            self._ul_build_widgets(row, layout)

    host = Host()
    host._ul_mode_changed(True)
    assert not host._ul_view.isHidden() and host.search_results_view.isHidden()
    assert host.search_scope_combo.isHidden() and not host.search_ul_quick.isHidden()
    later = {"timestamp": "2024-08-02T20:20:35.746Z", "process": "/usr/libexec/rapportd", "pid": 94,
             "event_type": "Statedump", "message": "RPDaemon State\nBob’s iPhone", "source_path": "a/b.tracev3"}
    earlier = dict(later, timestamp="2024-08-01T10:00:00Z", pid=7, message="first")
    host._ul_add_rows([later, earlier])
    host._ul_view.sortByColumn(0, uls.Qt.SortOrder.AscendingOrder)
    first = host._ul_proxy.index(0, 0)
    assert host._ul_record(first)["message"] == "first"
    assert host._ul_proxy.index(1, 6).data() == "RPDaemon State"        # first line in the table
    assert host._ul_proxy.index(1, 1).data() == "rapportd"
    host._ul_add_rows([dict(later, timestamp=None, timestamp_ms=500000)])
    host._ul_view.sortByColumn(0, uls.Qt.SortOrder.AscendingOrder)
    assert host._ul_proxy.index(0, 0).data() == "(time unresolved)"
    host._ul_term = "bob"
    host._ul_done(2, "", [{"decoded_files": 3, "trace_files": 949, "in_format_strings": False}], False, 1.25)
    assert host.search_status.text() == "2 log records for “bob” · decoded 3 of 949 trace files · 1.2 s"
    host._ul_done(0, "No Unified Log capture was found", [], False, 0.1)
    assert host.search_status.text() == "Unified Log search failed: No Unified Log capture was found"


    # Queue results before clearing the view. Keep the worker alive until
    # after clear returns so a synchronous wait would fail this check.
    import threading

    import unified_log_case

    queued, release = threading.Event(), threading.Event()

    def records(*args, **kwargs):
        yield later
        queued.set()
        if not release.wait(3):
            raise RuntimeError("case clear waited for the worker")

    monkeypatch.setattr(uls, "BATCH", 1)
    monkeypatch.setattr(unified_log_case, "search_records", records)
    host._case_dir, host.zip_path, host._adapter = "case", "evidence.zip", None
    host._ul_start("bob")
    worker = host._ul_worker
    try:
        assert queued.wait(3)
        host._ul_clear()
        assert worker.isRunning()
    finally:
        release.set()
        assert worker.wait(3000)
    QApplication.processEvents()
    assert host._ul_model.rowCount() == 0


def test_context_menu_requires_resolved_time(monkeypatch):
    from types import SimpleNamespace

    actions = []

    class Menu:
        def __init__(self, parent):
            pass

        def addAction(self, text):
            actions.append(text)
            return SimpleNamespace(triggered=SimpleNamespace(connect=lambda _: None))

        def addSeparator(self):
            pass

        def exec(self, pos):
            pass

    monkeypatch.setattr(uls, "QMenu", Menu)
    index = SimpleNamespace(isValid=lambda: True)
    record = {"timestamp": None, "timestamp_ms": 42, "process": None}
    host = SimpleNamespace(
        _ul_record=lambda _: record,
        _ul_term="test",
        _ul_view=SimpleNamespace(indexAt=lambda _: index, viewport=lambda: SimpleNamespace(
            mapToGlobal=lambda pos: pos)),
        _timeline_show_around=lambda *_: None,
    )
    uls.UnifiedLogSearchMixin._ul_context_menu(host, None)
    assert "Show record…" in actions
    assert not any("Timeline" in action for action in actions)
    actions.clear()
    record["timestamp"] = "2023-06-09T17:00:12Z"
    uls.UnifiedLogSearchMixin._ul_context_menu(host, None)
    assert any("Timeline" in action for action in actions)


def test_search_button_uses_the_window_case_directory(monkeypatch, tmp_path):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication, QWidget
    from keyword_search import KeywordSearchMixin
    import unified_log_case

    app = QApplication.instance() or QApplication([])
    calls = []

    def search(archive, case_dir, adapter, term, **kwargs):
        calls.append((archive, case_dir, adapter, term))
        yield {"timestamp": "2026-12-02T20:53:57Z", "message": "test photo was trashed"}

    monkeypatch.setattr(unified_log_case, "search_records", search)

    class Host(QWidget, KeywordSearchMixin):
        pass

    host = Host()
    host.zip_path = str(tmp_path / "test.zip")
    host._case_dir = None
    host._adapter = object()
    tab = host._setup_search_tab()
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("unified_log"))
    host.search_field.setText("test photo")
    host.search_btn.click()
    assert host.search_status.text() == "Open an FFS case to search the Unified Log."
    assert not calls

    host._case_dir = str(tmp_path)
    host.search_btn.click()
    worker = host._ul_worker
    assert worker is not None
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    if worker.isRunning():
        QTimer.singleShot(3000, loop.quit)
        loop.exec()
    worker.wait()
    app.processEvents()

    assert calls == [(host.zip_path, host._case_dir, host._adapter, "test photo")]
    assert host._ul_model.rowCount() == 1
    assert "1 log record for" in host.search_status.text()
    tab.close()
    host.close()


def test_a_search_is_kept_and_reopened(monkeypatch, tmp_path):
    """Every Unified Log search is kept in caseresults.db and listed under
    Recent in this mode; choosing it shows the kept records without running
    the search again, and a new run of the same term and mode replaces it."""
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication, QWidget
    from keyword_search import KeywordSearchMixin
    import unified_log_case

    app = QApplication.instance() or QApplication([])
    runs = []

    def search(archive, case_dir, adapter, term, **kwargs):
        runs.append(term)
        yield {"timestamp": "2026-12-02T20:53:57.250Z", "timestamp_ms": 1764708837250,
               "process": "/usr/libexec/sharingd", "pid": 7, "event_type": "Log", "log_type": "Default",
               "message": f"Sending to Bob’s iPhone (run {len(runs)})", "source_path": "a/b.tracev3"}
        yield {"timestamp": None, "process": "/usr/libexec/sharingd", "message": "second"}

    monkeypatch.setattr(unified_log_case, "search_records", search)

    class Host(QWidget, KeywordSearchMixin):
        pass

    host = Host()
    host.zip_path, host._case_dir, host._adapter = str(tmp_path / "t.zip"), str(tmp_path), object()
    tab = host._setup_search_tab()
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("unified_log"))

    def run(term):
        host.search_field.setText(term)
        host.search_btn.click()
        worker = host._ul_worker
        loop = QEventLoop()
        worker.finished.connect(loop.quit)
        if worker.isRunning():
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
        worker.wait()
        app.processEvents()

    def settle(until):
        for _ in range(200):
            app.processEvents()
            if until():
                return
            import time
            time.sleep(0.01)

    run("bob’s iphone")
    run("bob’s iphone")                      # the same term and mode: replaces the first
    kept = uls.list_searches(host._case_dir)
    assert [(k["term"], k["record_count"], k["saved_count"], k["complete"]) for k in kept] == [
        ("bob’s iphone", 2, 2, 1)]
    settle(lambda: host.search_recent_combo.count() == 2)
    assert host.search_recent_combo.itemText(1) == "bob’s iphone · 2"

    host._ul_model.removeRows(0, host._ul_model.rowCount())
    host._on_search_recent_selected(1)
    settle(lambda: host._ul_model.rowCount() == 2 and "Kept search" in host.search_status.text())
    assert runs == ["bob’s iphone", "bob’s iphone"]        # opened, not run again
    messages = sorted(host._ul_model.item(r, 6).text() for r in range(2))
    assert messages == ["Sending to Bob’s iPhone (run 2)", "second"]
    assert "2 log records for “bob’s iphone”" in host.search_status.text()
    tab.close()
    host.close()
