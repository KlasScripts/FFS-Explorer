"""The bookmark panel as a tree in the real window: group > Searches /
Artifacts > report / Files; group click shows the summary in the File
Browser's place, Files shows the files, a file listing brings them back."""
import os
import sys
import time
from contextlib import closing

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]


def _main_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ffs_main_bm_tree", os.path.join(ROOT, "ffs-explorer.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _settle(app, until, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def test_bookmark_tree_branches_summary_and_files(tmp_path):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QApplication
    import bookmark_records as br
    from artifact_db import write_artifact_results
    from db_utils import _open_results_db, get_or_create_bookmark_group, save_bookmark_entries

    app = QApplication.instance() or QApplication([])
    case = str(tmp_path)
    with closing(_open_results_db(case)) as db:
        group = get_or_create_bookmark_group(db, "Evidence")
        get_or_create_bookmark_group(db, "Interesting")
        save_bookmark_entries(db, group, [("Library/SMS/sms.db", "sms.db")])
        write_artifact_results(db, "sms", [{"time": "1764708837", "sender": "Bob", "text": "hello"}])
        mod = SimpleNamespace(name="SMS Messages", core_fields=["sender", "text"], timestamp_fields={"time": "s"})
        br.add(db, group, [br.report_row_record("sms", mod, {"time": "1764708837", "sender": "Bob", "text": "hello"}, 1),
                           br.log_record({"timestamp": "2024-08-01T23:20:52Z", "process": "/usr/libexec/sharingd",
                                          "message": "Sending to Bob’s iPhone"})])

    m = _main_module()
    w = m.FastZipBrowser()
    w._case_dir = case
    w._refresh_bookmark_panel()
    tree = w._bookmark_list

    def group_item():
        for i in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(i)
            if item.data(m.Qt.ItemDataRole.UserRole) == group:
                return item
    assert _settle(app, lambda: group_item() is not None and group_item().childCount() == 3)
    item = group_item()
    assert item.text().startswith("Evidence  (3)")                # 1 file + 1 row + 1 record
    assert [item.child(i).text() for i in range(3)] == ["Searches  (1)", "Artifacts  (1)", "Files  (1)"]
    artifacts = item.child(1)
    assert artifacts.child(0).text() == "SMS Messages  (1)"
    assert artifacts.child(0).data(m.Qt.ItemDataRole.UserRole) == ("bm", group, "artifacts", "sms")

    # the group: summary of all three in the File Browser's place
    w._on_bookmark_item_clicked(tree.indexFromItem(item))
    assert w._file_stack.currentIndex() == 1
    assert _settle(app, lambda: w._bm_table.rowCount() == 3)
    assert sorted(w._bm_table.item(r, 0).text() for r in range(3)) == ["File", "Log record", "Report row"]
    assert w._bm_title.text() == "Evidence ▸ all bookmarks: 3"

    # one report: only its rows
    w._on_bookmark_item_clicked(tree.indexFromItem(artifacts.child(0)))
    assert _settle(app, lambda: w._bm_title.text() == "Evidence ▸ SMS Messages: 1")
    row = w._bm_row_at(0)
    assert row["record"]["source"] == "sms"
    jumps = []
    w._art_jump_to_report_row = lambda script, rowid: jumps.append((script, rowid))
    w._bm_go(row)
    assert jumps == [("sms", 1)]                                  # found again in the report

    # "Back to files" and a file listing show the file table again
    w._bm_hide_summary()
    assert w._file_stack.currentIndex() == 0

    # Files: ticked, the tree on "Selected" with "Only Show Selected" on
    w._on_bookmark_item_clicked(tree.indexFromItem(group_item().child(1)))   # summary again
    assert w._file_stack.currentIndex() == 1
    w._on_bookmark_item_clicked(tree.indexFromItem(group_item().child(2)))
    assert w._file_stack.currentIndex() == 0
    assert "Library/SMS/sms.db" in w._checked_files
    assert w._selected_only_mode and w._selected_only_chk.isChecked()
    chk = getattr(w, "_selected_only_filter_chk", None)          # made with a case's tree
    assert chk is None or chk.isChecked()
    assert w.center_tabs.currentIndex() == 0
    w.close()


def test_common_folder():
    from bookmark_tree import _common_folder
    fm = {"Library/SMS": [], "Media/DCIM": []}
    assert _common_folder(["Library/SMS/sms.db", "Library/SMS/a/b.png"], fm) == "Library/SMS"
    assert _common_folder(["Library/SMS/sms.db", "Media/DCIM/1.jpg"], fm) == ""
    assert _common_folder(["Media/DCIM"], fm) == "Media/DCIM"
    assert _common_folder(["/private/var/a/x", "/private/var/b/y"], {}) == "/private/var"


def test_keyword_hit_in_the_summary(tmp_path):
    import bookmark_records as br
    from bookmark_tree import load_group
    from db_utils import _open_results_db, get_or_create_bookmark_group
    with closing(_open_results_db(str(tmp_path))) as db:
        group = get_or_create_bookmark_group(db, "Hits")
        br.add(db, group, [br.search_hit_record("josh", "a/b.model", "private/var/a/b.model", 149381,
                                                "\nhi\x08 [josh]\x15")])
        assert br.counts(db)[group]["search_hit"] == 1
    name, rows = load_group(str(tmp_path), group)
    assert name == "Hits"
    (row,) = rows
    assert (row["part"], row["type"], row["name"], row["path"]) == (
        "searches", "Keyword hit", "b.model · offset 149,381", "a/b.model")
    assert row["detail"] == "“josh”: ·hi· [josh]·"          # control characters as ·
