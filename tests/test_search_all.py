"""Keyword Search ▸ Search All: the parts tree, its counts as each part's
results arrive, the Search button back once every part has ended, a part
click showing only its table; Keyword mode no longer matches names."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]


def test_parse_name_hit():
    from search_all import parse_name_hit
    assert parse_name_hit("[file name] a[bob]c.db") == ("File", "abobc.db")
    assert parse_name_hit("[folder name] [Bob]") == ("Folder", "Bob")


def _host(tmp_path):
    from PySide6.QtWidgets import QApplication, QWidget
    from keyword_search import KeywordSearchMixin

    QApplication.instance() or QApplication([])

    class Adapter:
        @staticmethod
        def ui_path_from_physical(name):
            return name.removeprefix("fs/")

    class Host(QWidget, KeywordSearchMixin):
        def _display_name(self, name):          # the window's: GUID -> bundle id
            return name

        def _display_path(self, path):
            return path

        def _strip_archive_prefix(self, name):
            return name

    host = Host()
    host.zip_path, host._case_dir, host._adapter = str(tmp_path / "t.zip"), str(tmp_path), Adapter()
    host.folder_map = {"Library/Bob": []}
    host._tab = host._setup_search_tab()          # kept: the widgets live in it
    return host


def test_search_all_tree_counts_and_parts(tmp_path):
    from PySide6.QtWidgets import QApplication
    host = _host(tmp_path)
    combo = host.search_mode_combo
    assert combo.itemData(combo.count() - 1) == "all"          # the last option
    combo.setCurrentIndex(combo.findData("all"))
    assert not host._sa_tree.isHidden()

    host._sa_begin("bob")
    top = host._sa_tree.topLevelItem(0)
    assert [top.child(i).text(0).split("  ")[0] for i in range(4)] == [
        "File & folder names", "File content", "Unified Log", "Reports"]
    # every part's table shows, each under its title
    for part in ("names", "content", "unified_log", "reports"):
        assert not host._sa_view(part).isHidden() and not host._sa_titles[part].isHidden()

    # the other three start when the content search has started; here
    # their results arrive by hand
    host._sa_state.update(names="running", unified_log="running", reports="running")
    host._sa_names_found_hits("fs/Library/Bob", [(0, "[folder name] [Bob]")])
    host._sa_names_found_hits("fs/Library/SMS/bob.db", [(0, "[file name] [bob].db")])
    host._sa_flush_names()
    assert host._sa_names_model.rowCount() == 2
    assert host._sa_names_model.item(0, 1).text() == "Folder"
    host._rs_add_rows([{"report": "SMS Messages", "time": 1722554452.0, "columns": ["Text"],
                        "match": "hi bob", "summary": "Bob · hi bob", "script": "sms", "rowid": 1}])
    host._rs_done(1, 3, "", False, 0.1)
    assert top.child(3).text(0) == "Reports  (1)"
    assert top.child(0).text(0) == "File & folder names  (2…)"
    assert not host.search_btn.isEnabled()                     # names, content, log still going

    class Done:
        was_stopped = False
    host._sa_names_finished(Done())
    host._ul_done(0, "", [], False, 0.2)
    host._search_file_hits.update({"a": [(1, "x")] * 3, "b": [(2, "y")] * 2})
    host._search_file_items.update({"a": None, "b": None})
    host._sa_content_done(False)
    assert top.child(1).text(0) == "File content  (5 hits in 2 files)"
    assert top.text(0) == "“bob”  (8)"                          # 2 names + 5 hits + 0 log + 1 row
    assert host.search_btn.isEnabled() and not host.search_stop_btn.isEnabled()

    # a part: only its table
    host._sa_item_clicked(top.child(3))
    assert not host._rs_view.isHidden()
    assert host._ul_view.isHidden() and host._sa_names_view.isHidden()
    assert host.search_results_view.isHidden() and host._sa_titles["reports"].isHidden()

    # open it in its own mode: the same rows are there
    host._sa_open_in_mode("reports")
    assert combo.currentData() == "reports" and host._rs_model.rowCount() == 1
    assert host._sa_tree.isHidden() and host._sa_names_view.isHidden()
    QApplication.processEvents()


def test_search_all_when_the_search_never_starts(tmp_path):
    host = _host(tmp_path)
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("all"))
    host._sa_begin("bob")
    host._sa_content_cancelled()                               # e.g. Process Case reminder taken
    top = host._sa_tree.topLevelItem(0)
    assert all(top.child(i).text(0).endswith("(not run)") for i in range(4))
    assert host.search_btn.isEnabled()
    # shown together, a part that did not run is its title alone
    assert host._rs_view.isHidden() and not host._sa_titles["reports"].isHidden()


def test_no_log_capture_is_not_a_failure(tmp_path):
    host = _host(tmp_path)
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("all"))
    host._sa_begin("bob")
    host._sa_state["unified_log"] = "running"
    host._ul_done(0, "No Unified Log capture was found", [], False, 0.1)
    assert host._sa_tree.topLevelItem(0).child(2).text(0) == "Unified Log  (not run: none in this extraction)"


def test_keyword_mode_does_not_match_names():
    """Names are their own part now (2026-12-11): the content run starts no
    name search unless the mode is Names & Paths."""
    import inspect
    import keyword_search
    run = inspect.getsource(keyword_search.KeywordSearchMixin._start_keyword_search_run)
    assert "if names_only:\n            worker = self._make_name_search_worker" in run
    assert "self.full_metadata or names_only" not in run


def test_recent_keeps_reports_and_search_all(tmp_path):
    from PySide6.QtWidgets import QApplication
    import search_all
    from artifact_db import write_artifact_results
    from contextlib import closing
    from db_utils import _open_results_db
    with closing(_open_results_db(str(tmp_path))) as db:
        write_artifact_results(db, "sms", [{"time": "1", "sender": "Bob", "text": "hi bob"}])
    host = _host(tmp_path)
    combo = host.search_mode_combo

    # Reports: the term is kept when its search ends in Reports mode
    combo.setCurrentIndex(combo.findData("reports"))
    host._rs_term = "bob"
    host._rs_done(1, 1, "", False, 0.1)
    assert [e["term"] for e in search_all.list_recent(str(tmp_path), "reports")] == ["bob"]
    host._rs_done(1, 1, "", False, 0.1)                       # once per term
    assert len(search_all.list_recent(str(tmp_path), "reports")) == 1

    # Search All: kept when every part has ended, with the content key
    combo.setCurrentIndex(combo.findData("all"))
    host._sa_begin("bob")
    from keyword_search import _encode_search_key
    host._current_search_db_key = _encode_search_key("bob", "All User Data, media metadata only")
    host._sa_state.update(names="done", unified_log="not run: none in this extraction",
                          reports="done")
    host._sa_content_done(False)
    kept = search_all.list_recent(str(tmp_path), "all")
    assert len(kept) == 1
    detail = kept[0]["detail"]
    assert kept[0]["term"] == "bob" and detail["content_key"] == host._current_search_db_key
    assert detail["states"]["unified_log"] == "not run: none in this extraction"

    # Recent lists it (filled off the window)
    host._refresh_search_recent_combo()
    for _ in range(200):
        QApplication.processEvents()
        if host.search_recent_combo.count() > 1:
            break
        import time
        time.sleep(0.01)
    assert host.search_recent_combo.itemText(1).startswith("bob · ")
    assert host.search_recent_combo.itemData(1)[0] == "all"
