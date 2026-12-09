"""Keyword Search ▸ Unified Log (F-185): launcher, record times, results table.

The native search itself (pre-scan, oversize links, equality with a full
decode) is tested in native/unified_log (cargo test) and was compared record
for record against a full decode on Josh Hickman iOS 17.3 and CTF23 iOS 16.5.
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


def test_results_table_sorts_by_time_and_keeps_the_record():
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
    assert host.search_scope_combo.isHidden() and not host.search_ul_exact.isHidden()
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
