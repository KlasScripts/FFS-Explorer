"""The bookmark panel as a tree in the real window: group > Searches /
Artifacts > report / Files. A group click lists every bookmark in that
group on the Bookmarks tab; a child lists only that type. The folder
tree stays hidden there. Switching to the Media Browser after that does
not keep an unrelated selection."""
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


def _walk_items(tree):
    def walk(item):
        yield item
        for i in range(item.childCount()):
            yield from walk(item.child(i))
    for i in range(tree.topLevelItemCount()):
        yield from walk(tree.topLevelItem(i))


def _find_item(tree, pred):
    return next((item for item in _walk_items(tree) if pred(item)), None)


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
        return _find_item(tree, lambda item: item.data(m.Qt.ItemDataRole.UserRole) == group)
    assert _settle(app, lambda: group_item() is not None and group_item().childCount() == 3)
    parent = _find_item(tree, lambda item: item.text().startswith("All bookmarks"))
    assert parent is not None and parent.isExpanded()
    assert parent.text().startswith("All bookmarks  (3)")
    assert group_item().parent() is parent
    item = group_item()
    assert item.text().startswith("Evidence  (3)")                # 1 file + 1 row + 1 record
    assert [item.child(i).text() for i in range(3)] == ["Searches  (1)", "Artifacts  (1)", "Files  (1)"]
    artifacts = item.child(1)
    assert artifacts.child(0).text() == "SMS Messages  (1)"
    assert artifacts.child(0).data(m.Qt.ItemDataRole.UserRole) == ("bm", group, "artifacts", "sms")

    # the Bookmarks tab: every bookmark, not a page of the File Browser
    assert w._BOOKMARKS_TAB_INDEX == 5
    w.center_tabs.setCurrentIndex(w._BOOKMARKS_TAB_INDEX)
    assert w._file_stack.currentIndex() == 0
    assert w.tree_view.isHidden()
    assert w._folder_tree_bar.isHidden()
    assert w._selected_files_item.isHidden()
    assert _settle(app, lambda: w._bm_table.rowCount() == 3)
    assert sorted(w._bm_table.item(r, 1).text() for r in range(3)) == ["File", "Log record", "Report row"]
    assert {w._bm_table.item(r, 0).text() for r in range(3)} == {"Evidence"}
    assert w._bm_title.text() == "All bookmarks: 3"
    assert w.center_tabs.currentIndex() == w._BOOKMARKS_TAB_INDEX

    # one report: only its rows, still on the Bookmarks tab
    w._on_bookmark_item_clicked(tree.indexFromItem(artifacts.child(0)))
    assert w.center_tabs.currentIndex() == w._BOOKMARKS_TAB_INDEX
    assert w._file_stack.currentIndex() == 0
    assert _settle(app, lambda: w._bm_title.text() == "Evidence ▸ SMS Messages: 1")
    row = w._bm_row_at(0)
    assert row["record"]["source"] == "sms"
    jumps = []
    w._art_jump_to_report_row = lambda script, rowid: jumps.append((script, rowid))
    w._bm_go(row)
    assert jumps == [("sms", 1)]                                  # found again in the report

    # a click previews with the viewer that type already uses
    seen = []
    w._is_media_file = lambda path: str(path).endswith(".jpg")
    w._load_file_preview = lambda path: seen.append(("file", path))
    w._load_media_item_preview = lambda path: seen.append(("media", path))
    w._open_media_full_view = lambda path: seen.append(("full", path))
    w._bm_preview({"part": "files", "path": "cam/a.jpg", "name": "a.jpg"})
    w._bm_preview({"part": "files", "path": "notes/a.txt", "name": "a.txt"})
    assert ("media", "cam/a.jpg") in seen and ("full", "cam/a.jpg") in seen
    assert ("file", "notes/a.txt") in seen

    # a group: the Bookmarks tab, every bookmark in the group
    w._on_bookmark_item_clicked(tree.indexFromItem(group_item()))
    assert w.center_tabs.currentIndex() == w._BOOKMARKS_TAB_INDEX
    assert w.tree_view.isHidden() and w._selected_files_item.isHidden()
    assert _settle(app, lambda: w._bm_title.text() == "Evidence ▸ all bookmarks: 3")
    assert sorted(w._bm_table.item(r, 1).text() for r in range(3)) == ["File", "Log record", "Report row"]
    assert "Library/SMS/sms.db" not in w._checked_files

    # a child type: only that type, still on the Bookmarks tab
    files = next(group_item().child(i) for i in range(group_item().childCount())
                 if group_item().child(i).text().startswith("Files"))
    w._on_bookmark_item_clicked(tree.indexFromItem(files))
    assert w.center_tabs.currentIndex() == w._BOOKMARKS_TAB_INDEX
    assert w.tree_view.isHidden()
    assert _settle(app, lambda: w._bm_title.text() == "Evidence ▸ Files: 1")
    assert w._bm_table.item(0, 1).text() == "File"
    assert w._bookmark_media_hold

    # the Media Browser must not keep the previous, unrelated selection
    w._selected_media_path = "DCIM/unrelated.jpg"
    w._media_all_paths = ["DCIM/unrelated.jpg"]
    w._media_context = ("DCIM/unrelated.jpg",)
    w._pending_media_selection = "DCIM/unrelated.jpg"
    shown = []
    w._start_thumbnail_load = lambda paths, total=None, desc="", force_show_seen=False: shown.append(list(paths))
    w.center_tabs.setCurrentIndex(1)
    assert shown == [[]]
    assert w._selected_media_path != "DCIM/unrelated.jpg"
    assert w._media_context == ()

    # a picture's right-click can open it in the Media Browser
    w._bookmark_media_paths = ["cam/a.jpg"]
    w._bookmark_media_hold = True
    from bookmark_tree import OPEN_MEDIA
    w._bm_open_label({"part": "files", "path": "cam/a.jpg", "name": "a.jpg"}, OPEN_MEDIA)
    assert w.center_tabs.currentIndex() == 1
    assert shown[-1] == ["cam/a.jpg"]

    # a double-click does not leave the Bookmarks tab
    w._bm_show_summary(group, "artifacts")
    assert _settle(app, lambda: w._bm_table.rowCount() == 1)
    jumps.clear()
    w.center_tabs.setCurrentIndex(w._BOOKMARKS_TAB_INDEX)
    w._bm_table.doubleClicked.emit(w._bm_table.model().index(0, 0))
    app.processEvents()
    assert jumps == []
    assert w.center_tabs.currentIndex() == w._BOOKMARKS_TAB_INDEX

    # the parent lists every group again
    w._on_bookmark_item_clicked(tree.indexFromItem(parent))
    assert parent.isExpanded()
    assert _settle(app, lambda: w._bm_title.text() == "All bookmarks: 3")
    assert w.center_tabs.currentIndex() == w._BOOKMARKS_TAB_INDEX

    # a group with another type opens fully; every other group collapses
    other = _find_item(tree, lambda item: item.text().startswith("Interesting"))
    other.setExpanded(True)
    w._bm_expand_group(group)
    assert group_item().isExpanded()
    assert group_item().child(1).isExpanded()          # Artifacts, and its report
    assert not other.isExpanded()

    # one file: nothing ticked, that file shown in its folder
    from bookmark_tree import OPEN_CHAT, SHOW_REPORT_ROW
    cleared = []
    w._deselect_all_files = lambda: cleared.append("cleared")
    w._checked_files.add("keep/me.txt")
    navigated = []
    w.navigate_tree_to_path = lambda p: navigated.append(p)
    picked = []
    w._select_file_in_table = lambda p: picked.append(p)
    w._bm_go_file({"part": "files", "path": "Library/SMS/sms.db", "group_id": group})
    assert cleared == ["cleared"]
    assert "keep/me.txt" not in w._checked_files
    assert "Library/SMS/sms.db" not in w._checked_files
    assert navigated == ["Library/SMS"]
    assert w.center_tabs.currentIndex() == 0
    assert _settle(app, lambda: bool(picked) and picked[-1] == "Library/SMS/sms.db")

    # a search hit: the File Browser with that file selected, ticks left as they are
    w._checked_files.add("keep/me.txt")
    opened = []
    w._open_parent_folder_from_search = lambda path, shown="": opened.append((path, shown))
    w._bm_show_search_in_browser({
        "part": "searches",
        "record": {"kind": "search_hit", "source": "keyword", "data": {"path": "a/b.model"}},
    })
    assert opened == [("a/b.model", "a/b.model")]
    assert cleared == ["cleared"]
    assert "keep/me.txt" in w._checked_files

    # a LevelDB hit selects the record in its folder
    w._leveldb_folder_map = {"db/folder": {"record_vpaths": ["db/folder/rec-1"]}}
    w._bm_show_search_in_browser({
        "part": "searches",
        "record": {"kind": "search_hit", "data": {
            "leveldb_folder": "db/folder", "leveldb_record_index": 0}},
    })
    assert opened == [("a/b.model", "a/b.model")]
    assert navigated[-1] == "db/folder"
    assert _settle(app, lambda: picked[-1] == "db/folder/rec-1")

    # an artifact goes to the row in the report; a chat also offers the thread
    w._art_chat_key_column = lambda script: "raw_chat_id" if script == "sms" else None
    chats = []
    w._art_jump_to_chat_row = lambda script, rowid: chats.append((script, rowid))
    w._bm_open_label(row, OPEN_CHAT)
    assert chats == [("sms", 1)]
    jumps.clear()
    w._bm_open_label(row, SHOW_REPORT_ROW)
    assert jumps == [("sms", 1)]

    # files only: the File Browser, from any tab, same as Files ▸ Open in File Browser
    calls = []
    w._bm_show_files = lambda gid: calls.append(("files", gid)) or True
    w._bm_show_summary = lambda *args: calls.append(("summary", args))
    w.center_tabs.setCurrentIndex(w._BOOKMARKS_TAB_INDEX)
    w._bm_group_counts = lambda gid: (3, 0)
    w._bm_activate_group(7)
    assert calls == [("files", 7)]
    w.center_tabs.setCurrentIndex(1)
    w._bm_activate_group(7)
    assert calls[-1] == ("files", 7)
    w._bm_group_counts = lambda gid: (3, 1)
    w._bm_activate_group(8)
    assert calls[-1] == ("summary", (8,))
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


def test_preview_go_and_media_hold_are_pure():
    """Filter and navigation without a window: which preview, which tab,
    and that a previous media selection is not treated as a bookmark."""
    from bookmark_tree import (
        OPEN_CHAT, OPEN_MEDIA, SHOW_FILE, SHOW_REPORT_ROW,
        bookmark_media_selection, branch_actions, group_expands_fully,
        insitu_jumps, media_paths, preview_kind, row_open_actions, show_files_in_browser,
    )
    is_media = lambda path: str(path).endswith(".jpg")
    is_chat = lambda script: script == "sms"
    file_row = {"part": "files", "path": "notes/a.txt"}
    media_row = {"part": "files", "path": "cam/a.jpg"}
    report = {"part": "artifacts", "record": {"kind": "report_row", "source": "photos"}}
    chat = {"part": "artifacts", "record": {"kind": "report_row", "source": "sms"}}
    log = {"part": "searches", "record": {"kind": "log_record", "data": {}}}
    log_file = {"part": "searches", "record": {"kind": "log_record",
                                               "data": {"source_path": "logs/a.tracev3"}}}
    hit = {"part": "searches", "record": {"kind": "search_hit", "data": {"path": "a/b.model"}}}
    assert preview_kind(file_row, is_media) == "file"
    assert preview_kind(media_row, is_media) == "media"
    assert preview_kind(report, is_media) == "report"
    assert preview_kind(log, is_media) == "log"
    assert preview_kind(hit, is_media) == "hit"
    assert row_open_actions(file_row, is_media) == [SHOW_FILE]
    assert row_open_actions(media_row, is_media) == [SHOW_FILE, OPEN_MEDIA]
    assert row_open_actions(report, is_media, is_chat) == [SHOW_REPORT_ROW]
    assert row_open_actions(chat, is_media, is_chat) == [SHOW_REPORT_ROW, OPEN_CHAT]
    assert row_open_actions(log, is_media) == []
    assert row_open_actions(log_file, is_media) == [SHOW_FILE]
    assert row_open_actions(hit, is_media) == [SHOW_FILE]
    assert row_open_actions({"part": "searches", "record": {"kind": "search_hit", "data": {}}}, is_media) == []
    assert branch_actions("files") == ["Open in File Browser", "Open in Media Browser"]
    assert branch_actions("searches") == []
    assert branch_actions("artifacts") == []
    assert branch_actions("artifacts", "sms") == ["Open report"]
    assert group_expands_fully(0) is False
    assert group_expands_fully(2) is True
    from bookmark_tree import open_bookmarks_tab
    assert open_bookmarks_tab(0, False) is False
    assert open_bookmarks_tab(0, True) is True
    assert open_bookmarks_tab(4, False) is True
    assert open_bookmarks_tab(None, False) is True
    assert show_files_in_browser(2, 0) is True
    assert show_files_in_browser(2, 1) is False
    assert show_files_in_browser(0, 0) is False
    assert media_paths([file_row, media_row, report], is_media) == ["cam/a.jpg"]
    assert bookmark_media_selection(["cam/a.jpg"], "DCIM/unrelated.jpg") is None
    assert bookmark_media_selection(["cam/a.jpg"], "cam/a.jpg") == "cam/a.jpg"
    assert bookmark_media_selection([], "DCIM/unrelated.jpg") is None
    assert insitu_jumps("notes/a.txt", is_media) == [("Show in Bookmarks", "bookmarks")]
    assert insitu_jumps("cam/a.jpg", is_media) == [
        ("Show in Bookmarks", "bookmarks"), ("Open in Media Browser", "media")]


def test_open_report_menu_shows_the_report(tmp_path):
    """Open report is a menu action. Its checked flag must not become the
    group id: the Artifact Viewer shows that report's rows. The Files child
    offers the File Browser and the Media Browser, and nothing else."""
    from types import SimpleNamespace
    from PySide6.QtWidgets import QApplication, QMenu
    import bookmark_records as br
    from artifact_db import write_artifact_results
    from db_utils import _open_results_db, get_or_create_bookmark_group

    app = QApplication.instance() or QApplication([])
    case = str(tmp_path)
    with closing(_open_results_db(case)) as db:
        group = get_or_create_bookmark_group(db, "Evidence")
        write_artifact_results(db, "sms", [
            {"time": "1764708837", "sender": "Bob", "text": "hello"},
            {"time": "2", "sender": "Ann", "text": "yo"},
        ])
        mod = SimpleNamespace(name="SMS Messages", core_fields=["sender", "text"], timestamp_fields={"time": "s"})
        br.add(db, group, [br.report_row_record(
            "sms", mod, {"time": "1764708837", "sender": "Bob", "text": "hello"}, 1)])

    m = _main_module()
    w = m.FastZipBrowser()
    w._case_dir = case
    w.center_tabs.setCurrentIndex(w._BOOKMARKS_TAB_INDEX)
    menu = QMenu()
    w._bm_branch_menu(menu, ("bm", group, "artifacts", "sms"))
    act = next(a for a in menu.actions() if a.text() == "Open report")
    act.trigger()
    assert _settle(app, lambda: w.center_tabs.currentIndex() == 3 and w._art_table_model.rowCount() == 2)
    selected = w._art_report_view.currentIndex()
    assert selected.isValid()
    assert w._art_table_model._rowids[selected.row()] == 1

    calls = []
    w._bm_show_files = lambda gid: calls.append(("file", gid)) or True
    w._bm_open_group_media = lambda gid: calls.append(("media", gid))
    files = QMenu()
    w._bm_branch_menu(files, ("bm", group, "files", None))
    assert [a.text() for a in files.actions()] == ["Open in File Browser", "Open in Media Browser"]
    assert "Show in Bookmarks tab" not in [a.text() for a in files.actions()]
    for action in files.actions():
        action.trigger()
    assert calls == [("file", group), ("media", group)]
    w.close()


def test_files_only_group_stays_collapsed(tmp_path):
    """A files-only group stays collapsed. A group with any other type
    opens fully, and the files-only group collapses."""
    from PySide6.QtWidgets import QApplication
    from db_utils import _open_results_db, get_or_create_bookmark_group, save_bookmark_entries
    import bookmark_records as br
    from types import SimpleNamespace
    from artifact_db import write_artifact_results

    app = QApplication.instance() or QApplication([])
    case = str(tmp_path)
    with closing(_open_results_db(case)) as db:
        files_only = get_or_create_bookmark_group(db, "Photos")
        mixed = get_or_create_bookmark_group(db, "Evidence")
        save_bookmark_entries(db, files_only, [("Media/DCIM/1.jpg", "1.jpg")])
        save_bookmark_entries(db, mixed, [("Library/SMS/sms.db", "sms.db")])
        write_artifact_results(db, "sms", [{"sender": "Bob", "text": "hello"}])
        mod = SimpleNamespace(name="SMS Messages", core_fields=["sender", "text"])
        br.add(db, mixed, [br.report_row_record("sms", mod, {"sender": "Bob", "text": "hello"}, 1)])

    m = _main_module()
    w = m.FastZipBrowser()
    w._case_dir = case
    w._refresh_bookmark_panel()
    tree = w._bookmark_list

    def named(prefix):
        return _find_item(tree, lambda item: item.text().startswith(prefix))

    assert _settle(app, lambda: named("Photos") is not None and named("Evidence") is not None
                   and named("Evidence").childCount() == 3)
    photos, evidence = named("Photos"), named("Evidence")
    w._on_bookmark_item_clicked(tree.indexFromItem(photos))
    assert not photos.isExpanded()
    assert not evidence.isExpanded()
    w._on_bookmark_item_clicked(tree.indexFromItem(evidence))
    assert evidence.isExpanded()
    artifacts = evidence.child(1)
    assert artifacts.text().startswith("Artifacts")
    assert artifacts.isExpanded()
    assert artifacts.childCount() == 1
    assert not photos.isExpanded()
    w.close()


def test_no_bookmarks_keeps_the_current_view(tmp_path):
    """A case with groups but nothing bookmarked stays on the open view.
    Choosing the Bookmarks tab still shows the empty list."""
    from PySide6.QtWidgets import QApplication
    from db_utils import _open_results_db, get_or_create_bookmark_group

    app = QApplication.instance() or QApplication([])
    case = str(tmp_path)
    with closing(_open_results_db(case)) as db:
        group = get_or_create_bookmark_group(db, "Evidence")
    m = _main_module()
    w = m.FastZipBrowser()
    w._case_dir = case
    w.center_tabs.setCurrentIndex(0)
    w._refresh_bookmark_panel()
    tree = w._bookmark_list
    assert _settle(app, lambda: _find_item(
        tree, lambda item: item.text().startswith("All bookmarks  (0)")) is not None)
    parent = _find_item(tree, lambda item: item.text().startswith("All bookmarks"))
    group_item = _find_item(tree, lambda item: item.data(m.Qt.ItemDataRole.UserRole) == group)

    w._on_bookmark_item_clicked(tree.indexFromItem(parent))
    app.processEvents()
    assert w.center_tabs.currentIndex() == 0
    assert w.status_bar.currentMessage() == "No bookmarks."

    w._on_bookmark_item_clicked(tree.indexFromItem(group_item))
    app.processEvents()
    assert w.center_tabs.currentIndex() == 0

    w.center_tabs.setCurrentIndex(1)
    w._on_bookmark_item_clicked(tree.indexFromItem(parent))
    app.processEvents()
    assert w.center_tabs.currentIndex() == 1

    w.center_tabs.setCurrentIndex(w._BOOKMARKS_TAB_INDEX)
    assert _settle(app, lambda: w._bm_title.text() == "All bookmarks: 0")
    assert w.center_tabs.currentIndex() == w._BOOKMARKS_TAB_INDEX
    w.close()


def test_load_all_tags_every_group(tmp_path):
    from bookmark_tree import load_all
    from db_utils import _open_results_db, get_or_create_bookmark_group, save_bookmark_entries
    with closing(_open_results_db(str(tmp_path))) as db:
        evidence = get_or_create_bookmark_group(db, "Evidence")
        other = get_or_create_bookmark_group(db, "Interesting")
        save_bookmark_entries(db, evidence, [("Library/SMS/sms.db", "sms.db")])
        save_bookmark_entries(db, other, [("Media/DCIM/1.jpg", "1.jpg")])
    rows = load_all(str(tmp_path))
    assert {(r["group"], r["path"]) for r in rows} == {
        ("Evidence", "Library/SMS/sms.db"), ("Interesting", "Media/DCIM/1.jpg")}


def test_bookmarks_tab_keeps_nothing_across_cases_or_lists(tmp_path):
    """Codex review of the Bookmarks tab (2026-12-15): after opening another
    case the previous case's bookmark rows stayed on the tab, and changing
    from an artifact bookmark to a Files list kept the artifact's preview."""
    from types import SimpleNamespace
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    import bookmark_records as br
    import zipfile
    from artifact_db import write_artifact_results
    from db_utils import _open_results_db, get_or_create_bookmark_group, save_bookmark_entries

    app = QApplication.instance() or QApplication([])

    def make_case(name, group_name, with_report):
        zp = str(tmp_path / f"{name}.zip")
        with zipfile.ZipFile(zp, "w") as z:
            z.writestr("Dump/data/a.txt", b"a")
            z.writestr("Dump/data/b.txt", b"b")
        case = str(tmp_path / f"{name}_case")
        os.makedirs(case)
        with closing(_open_results_db(case)) as db:
            group = get_or_create_bookmark_group(db, group_name)
            save_bookmark_entries(db, group, [("Dump/data/a.txt", "a.txt")])
            if with_report:
                write_artifact_results(db, "sms", [{"time": "1764708837", "sender": "Bob", "text": "hi"}])
                mod = SimpleNamespace(name="SMS Messages", core_fields=["sender", "text"],
                                      timestamp_fields={"time": "s"})
                br.add(db, group, [br.report_row_record(
                    "sms", mod, {"time": "1764708837", "sender": "Bob", "text": "hi"}, 1)])
        return zp, case, group

    zp_a, case_a, group_a = make_case("a", "Case A group", True)
    zp_b, case_b, _ = make_case("b", "Case B group", False)
    cases = {zp_a: case_a, zp_b: case_b}

    m = _main_module()
    w = m.FastZipBrowser()
    w._get_or_ask_case_dir = lambda zp: cases[zp]
    w._open_process_dialog_for_new_case = lambda *a, **k: None
    closer = QTimer()
    closer.timeout.connect(lambda: QApplication.activeModalWidget() and QApplication.activeModalWidget().reject())
    closer.start(200)

    def open_case(zp):
        w.start_loading(zp)
        assert _settle(app, lambda: w._case_dir == cases[zp] and w.full_metadata is not None
                       and not getattr(w, "_case_locked", True), 60)

    open_case(zp_a)
    w.center_tabs.setCurrentIndex(w._BOOKMARKS_TAB_INDEX)
    assert _settle(app, lambda: w._bm_table.rowCount() == 2)

    # an artifact bookmark previewed, then the group's Files list
    w._bm_show_summary(group_a, "artifacts")
    assert _settle(app, lambda: w._bm_title.text().endswith("Artifacts: 1"))
    w._bm_preview(w._bm_row_at(0))
    assert w._bm_last_row["part"] == "artifacts"
    cleared = []
    real_clear = w._clear_hex_preview
    w._clear_hex_preview = lambda *a, **k: (cleared.append(1), real_clear(*a, **k))
    w._bm_show_summary(group_a, "files")
    assert _settle(app, lambda: w._bm_title.text().endswith("Files: 1"))
    assert w._bm_last_row is None and cleared          # forgotten, and the preview emptied
    w._clear_hex_preview = real_clear

    # another case: nothing of case A's list or previewed row is kept, and
    # the tab lists case B's bookmarks when it is shown again
    w._bm_preview(w._bm_row_at(0))
    open_case(zp_b)
    assert w._bm_last_row is None and w._bm_summary_key is None
    assert w._bm_table.rowCount() == 0 and w._bm_title.text() == ""
    w.center_tabs.setCurrentIndex(0)
    w.center_tabs.setCurrentIndex(w._BOOKMARKS_TAB_INDEX)
    assert _settle(app, lambda: w._bm_title.text() == "All bookmarks: 1", 30)
    assert [w._bm_table.item(r, 0).text() for r in range(w._bm_table.rowCount())] == ["Case B group"]
    closer.stop()
    w.close()
