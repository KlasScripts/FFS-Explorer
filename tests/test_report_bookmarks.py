"""Bookmarks in an Artifact Viewer report (owner request 2026-12-16): a row
bookmarked itself or by its attachment is named in a Bookmarks column and
tinted with its group's colour; "Bookmarked only"; sort; the row a jump
landed on is marked until another report or chat opens."""
import os
import sqlite3
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]


def _case(tmp_path):
    from contextlib import closing
    import bookmark_records
    from artifact_db import write_artifact_results
    from db_utils import _open_results_db, get_or_create_bookmark_group, save_bookmark_entries
    case = str(tmp_path)
    rows = [{"chat": "c1", "text": f"message {n}", "path": f"att/{n}.jpg"} for n in range(1, 6)]
    with closing(_open_results_db(case)) as db:
        write_artifact_results(db, "chat_app", rows)
        a = get_or_create_bookmark_group(db, "Evidence")
        b = get_or_create_bookmark_group(db, "Interesting")
        db.execute("UPDATE bookmark_groups SET color = ? WHERE id = ?", ("#f58231", a))
        db.execute("UPDATE bookmark_groups SET color = ? WHERE id = ?", ("#911eb4", b))
        bookmark_records.add(db, a, [bookmark_records.report_row_record("chat_app", None, rows[1], 2)])
        bookmark_records.add(db, b, [bookmark_records.report_row_record("chat_app", None, rows[1], 2)])
        db.execute("INSERT INTO artifact_attachment_links VALUES ('att/4.jpg', 'chat_app', 4, 'Chat App')")
        save_bookmark_entries(db, b, [("att/4.jpg", "4.jpg")])
        db.commit()
    return case, a, b


def test_rows_bookmarked_themselves_and_by_attachment(tmp_path):
    from contextlib import closing
    from artifact_viewer import bookmarks_text, load_report_bookmarks
    from db_utils import _open_results_db
    case, a, b = _case(tmp_path)
    with closing(_open_results_db(case)) as db:
        bm = load_report_bookmarks(db, "chat_app")
    assert sorted(bm) == [2, 4]
    assert bookmarks_text(bm[2]) == "Evidence (row), Interesting (row)"
    assert bookmarks_text(bm[4]) == "Interesting (attachment)"
    assert [e[2] for e in bm[2]] == ["#f58231", "#911eb4"]
    with closing(_open_results_db(case)) as db:
        assert load_report_bookmarks(db, "other_report") == {}


def test_model_column_tint_only_sort_and_landed(tmp_path):
    from contextlib import closing
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from artifact_viewer import (BOOKMARK_COLORS_ROLE, LANDED_ROLE, ArtifactTableModel,
                                 load_report_bookmarks)
    from db_utils import _open_results_db
    QApplication.instance() or QApplication([])
    case, _a, _b = _case(tmp_path)
    with closing(_open_results_db(case)) as db:
        bm = load_report_bookmarks(db, "chat_app")
    conn = sqlite3.connect(os.path.join(case, "caseresults.db"))
    columns = [r[1] for r in conn.execute('PRAGMA table_info("artifact_chat_app")')]
    ids = [r[0] for r in conn.execute('SELECT rowid FROM "artifact_chat_app" ORDER BY rowid')]
    model = ArtifactTableModel()
    model.load_from_db(conn, "artifact_chat_app", columns, ids)
    base = model.columnCount()
    model.set_bookmarks(bm)
    col = model.columnCount() - 1
    assert col == base and model.headerData(col, Qt.Orientation.Horizontal) == "Bookmarks"
    assert model.index(1, col).data() == "Evidence (row), Interesting (row)"
    assert model.index(0, col).data() == ""
    # the row tinted (light) with its first group's colour; its own cell in bands
    tint = model.index(1, 0).data(Qt.ItemDataRole.BackgroundRole)
    assert tint.name() == "#f58231" and tint.alpha() < 255
    assert model.index(1, col).data(Qt.ItemDataRole.BackgroundRole) is None       # 2 colours: bands
    assert model.index(1, col).data(BOOKMARK_COLORS_ROLE) == ["#f58231", "#911eb4"]
    assert model.index(3, col).data(Qt.ItemDataRole.BackgroundRole).alpha() == 255
    assert model.index(0, 0).data(Qt.ItemDataRole.BackgroundRole) is None
    # Bookmarked only, kept through a filter
    model.set_bookmarked_only(True)
    model.clear_filter()
    assert model._rowids == [2, 4]
    model.set_bookmarked_only(False)
    model.clear_filter()
    assert model._rowids == ids
    # sort by the Bookmarks column: bookmarked rows first
    model.sort(col, Qt.SortOrder.AscendingOrder)
    assert model._rowids[:2] == [2, 4] and sorted(model._rowids) == ids
    # the landed row, until another report opens
    model.set_landed(4)
    assert model.index(model._rowids.index(4), 0).data(LANDED_ROLE) is True
    assert model.index(model._rowids.index(2), 0).data(LANDED_ROLE) is False
    model.load_from_db(sqlite3.connect(os.path.join(case, "caseresults.db")), "artifact_chat_app", columns, ids)
    assert model._landed is None and model.columnCount() == base
