"""Keyword Search ▸ Reports: search the rows of every report run in the case."""
import os
import sys
from contextlib import closing

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]

import report_search as rs  # noqa: E402


def _case(tmp_path):
    from artifact_db import write_artifact_results
    from db_utils import _open_results_db
    with closing(_open_results_db(str(tmp_path))) as db:
        write_artifact_results(db, "test_messages", [
            {"time": "1764708837", "sender": "Bob’s iPhone", "text": "100% sure"},
            {"time": "1764708900", "sender": "Alice", "text": "see you at 5"},
            {"time": "", "sender": "BOB'S IPAD", "text": "x_y"},
        ])
        write_artifact_results(db, "test_notes", [{"title": "nothing here"}])
    return str(tmp_path)


def _hits(case_dir, term, **kwargs):
    out = list(rs.search_reports(case_dir, "ios", term, **kwargs))
    return out[:-1], out[-1]


def test_case_and_apostrophe_forms_and_literal_like_characters(tmp_path):
    case_dir = _case(tmp_path)
    hits, summary = _hits(case_dir, "bob's")
    assert summary == {"reports": 2, "rows": 2}
    assert sorted(h["match"] for h in hits) == ["BOB'S IPAD", "Bob’s iPhone"]
    assert {h["script"] for h in hits} == {"test_messages"}
    assert [h["columns"] for h in hits] == [["sender"], ["sender"]]
    assert _hits(case_dir, "100%")[1]["rows"] == 1          # % is a character, not a wildcard
    assert _hits(case_dir, "x_y")[1]["rows"] == 1
    assert _hits(case_dir, "x%y")[1]["rows"] == 0
    assert _hits(case_dir, "nothing")[0][0]["report"] == "test_notes"   # no module: the script name
    assert _hits(case_dir, "e", limit=2)[1]["rows"] == 2   # the cap stops the search


def test_excerpt_and_like_pattern():
    import re
    value = "a" * 100 + "Bob’s iPhone" + "b" * 100
    m = rs.term_pattern("bob's iphone").search(value)
    assert rs.excerpt(value, m, 5) == "…aaaaaBob’s iPhonebbbbb…"
    assert rs.like_pattern("bob’s 5%_") == r"%bob_s 5\%\_%"
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC", rs.utc_text(1764708837))


def test_reports_mode_in_the_search_tab(tmp_path):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication, QWidget
    from keyword_search import KeywordSearchMixin

    app = QApplication.instance() or QApplication([])
    jumps = []

    class Host(QWidget, KeywordSearchMixin):
        def _art_jump_to_report_row(self, script, rowid):
            jumps.append((script, rowid))

    host = Host()
    host.zip_path, host._case_dir, host._adapter = str(tmp_path / "t.zip"), _case(tmp_path), None
    tab = host._setup_search_tab()
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("reports"))
    assert not host._rs_view.isHidden() and host.search_results_view.isHidden()
    assert host._ul_view.isHidden() and host.search_scope_combo.isHidden()
    host.search_field.setText("bob’s")
    host.search_btn.click()
    worker = host._rs_worker
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    if worker.isRunning():
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
    worker.wait()
    app.processEvents()
    assert host._rs_model.rowCount() == 2
    assert host.search_status.text().startswith("2 report rows for “bob’s” · in 1 of 2 reports")
    host._rs_view.sortByColumn(3, rs.Qt.SortOrder.AscendingOrder)
    host._rs_open_row(host._rs_proxy.index(0, 0))
    assert jumps == [("test_messages", 3)]          # BOB'S IPAD is the third row
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("keyword"))
    assert host._rs_view.isHidden() and not host.search_results_view.isHidden()
    tab.close()
    host.close()
