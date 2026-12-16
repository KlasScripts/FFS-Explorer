"""Keyword Search ▸ Search All: a tab per part with its count as results
arrive, one part's results at a time (the first with results until a tab
is clicked), Tree / Table per tab, the Search button back once every part
has ended; Keyword mode no longer matches names."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT, os.path.join(ROOT, "tests")]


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


def _wait(until, seconds=5):
    """Run the event loop (off_window results arrive through it) until
    *until* is true or *seconds* pass."""
    import time
    from PySide6.QtWidgets import QApplication
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return until()


def _tabs(host):
    return [host._sa_tabs.tabText(i).replace("&&", "&") for i in range(host._sa_tabs.count())]


def _shown(host):
    """The one results widget shown in Search All."""
    widgets = {"names": host._sa_names_view, "names_tree": host._sa_trees["names"],
               "content": host.search_results_view, "unified_log": host._ul_view,
               "reports": host._rs_view, "reports_tree": host._sa_trees["reports"]}
    return [name for name, widget in widgets.items() if not widget.isHidden()]


def _report_hit(n, report="SMS Messages"):
    return {"report": report, "time": 1722554452.0 + n, "columns": ["Text"], "match": f"hi bob {n}",
            "summary": f"Bob · hi bob {n}", "script": "sms", "rowid": n}


def test_search_all_tabs_counts_and_first_with_results(tmp_path):
    """One tab per part with its count; one table at a time; the search
    shows the first part with results until a tab is clicked."""
    from PySide6.QtWidgets import QApplication
    host = _host(tmp_path)
    combo = host.search_mode_combo
    assert combo.itemData(combo.count() - 1) == "all"          # the last option
    combo.setCurrentIndex(combo.findData("all"))
    assert not host._sa_tabs.isHidden()

    host._sa_begin("bob")
    assert [t.split(" (")[0] for t in _tabs(host)] == [
        "File & folder names", "File content", "Unified Log", "Reports"]
    assert _shown(host) == ["names"]                           # nothing found yet

    # reports find something first: that tab is shown
    host._sa_state.update(names="running", unified_log="running", reports="running")
    host._rs_add_rows([_report_hit(1)])
    host._rs_done(1, 3, "", False, 0.1)
    assert _tabs(host)[3] == "Reports (1)"
    assert _shown(host) == ["reports"]
    # then names: an earlier part with results comes first
    host._sa_names_found_hits("fs/Library/Bob", [(0, "[folder name] [Bob]")])
    host._sa_names_found_hits("fs/Library/SMS/bob.db", [(0, "[file name] [bob].db")])
    host._sa_flush_names()
    assert _tabs(host)[0] == "File & folder names (2…)"
    assert _shown(host) == ["names"]
    assert not host.search_btn.isEnabled()                     # names, content, log still going

    # a tab clicked stays, whatever arrives after
    host._sa_tab_chosen(2)
    host._sa_tabs.setCurrentIndex(2)
    assert _shown(host) == ["unified_log"]

    class Done:
        was_stopped = False
    host._sa_names_finished(Done())
    host._ul_done(0, "", [], False, 0.2)
    host._search_file_hits.update({"a": [(1, "x")] * 3, "b": [(2, "y")] * 2})
    host._search_file_items.update({"a": None, "b": None})
    host._sa_content_done(False)
    assert _tabs(host)[1] == "File content (5 hits in 2 files)"
    assert _shown(host) == ["unified_log"]
    assert "“bob”" in host.search_status.text() and host.search_btn.isEnabled()

    # open a part in its own mode: the same rows are there
    host._sa_open_in_mode("reports")
    assert combo.currentData() == "reports" and host._rs_model.rowCount() == 1
    assert host._sa_tabs.isHidden() and host._sa_names_view.isHidden()
    QApplication.processEvents()


def test_tree_or_table_per_tab(tmp_path):
    """Tree / Table switches the tab shown: names grouped by folder,
    report rows by report; the Unified Log has no tree; content keeps
    Keyword mode's own choice (tree)."""
    host = _host(tmp_path)
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("all"))
    layout = host.search_layout_combo
    host._sa_begin("bob")
    host._sa_state.update(names="running", reports="running")
    host._sa_names_found_hits("fs/Library/Bob", [(0, "[folder name] [Bob]")])
    host._sa_names_found_hits("fs/Library/SMS/bob.db", [(0, "[file name] [bob].db")])
    host._sa_names_found_hits("fs/Library/SMS/bob2.db", [(0, "[file name] [bob]2.db")])
    host._sa_flush_names()

    class Done:
        was_stopped = False
    host._sa_names_finished(Done())
    host._rs_add_rows([_report_hit(1), _report_hit(2, "Notes"), _report_hit(3)])
    host._rs_done(3, 2, "", False, 0.1)

    # names: Table by default, Tree groups them under their folders
    assert _shown(host) == ["names"] and layout.currentText() == "Table" and layout.isEnabled()
    layout.setCurrentIndex(layout.findText("Tree"))
    assert _shown(host) == ["names_tree"]
    tree = host._sa_trees["names"].model()
    groups = {tree.item(r, 0).text(): [tree.item(r, 0).child(c, 0).text()
                                       for c in range(tree.item(r, 0).rowCount())]
              for r in range(tree.rowCount())}
    assert groups == {"Library  (1)": ["Bob"], "Library/SMS  (2)": ["bob.db", "bob2.db"]}
    opened = []
    host._sa_open_path = opened.append
    sms = tree.item(1, 0)
    host._sa_tree_open("names", sms.child(0, 0).index())
    assert opened == ["Library/SMS/bob.db"]

    # reports: its own choice, Table until changed
    host._sa_tab_chosen(3)
    host._sa_tabs.setCurrentIndex(3)
    assert _shown(host) == ["reports"] and layout.currentText() == "Table"
    layout.setCurrentIndex(layout.findText("Tree"))
    reports = host._sa_trees["reports"].model()
    assert [reports.item(r, 0).text() for r in range(reports.rowCount())] == ["Notes  (1)", "SMS Messages  (2)"]
    jumps = []
    host._art_jump_to_report_row = lambda script, rowid: jumps.append((script, rowid))
    host._sa_tree_open("reports", reports.item(1, 0).child(1, 0).index())
    assert jumps == [("sms", 3)]

    # names remembered Tree; the Unified Log has none; content is Keyword's tree
    host._sa_tabs.setCurrentIndex(0)
    assert _shown(host) == ["names_tree"] and layout.currentText() == "Tree"
    host._sa_tabs.setCurrentIndex(2)
    assert _shown(host) == ["unified_log"] and not layout.isEnabled()
    host._sa_tabs.setCurrentIndex(1)
    assert _shown(host) == ["content"] and layout.isEnabled() and layout.currentText() == "Tree"

    # a new search: the trees are built again from its own rows
    host._sa_begin("alice")
    host._sa_tabs.setCurrentIndex(0)
    assert host._sa_trees["names"].model().rowCount() == 0


def test_search_all_when_the_search_never_starts(tmp_path):
    host = _host(tmp_path)
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("all"))
    host._sa_begin("bob")
    host._sa_content_cancelled()                               # e.g. Process Case reminder taken
    assert all(text.endswith("(not run)") for text in _tabs(host))
    assert host.search_btn.isEnabled()
    assert _shown(host) == ["names"]


def test_no_log_capture_is_not_a_failure(tmp_path):
    host = _host(tmp_path)
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("all"))
    host._sa_begin("bob")
    host._sa_state["unified_log"] = "running"
    host._ul_done(0, "No Unified Log capture was found", [], False, 0.1)
    assert _tabs(host)[2] == "Unified Log (not present)"
    assert host._sa_tabs.tabToolTip(2) == "Unified Log (not present: no Unified Log in this extraction)"
    assert "unified log not present: no Unified Log in this extraction" in host.search_status.text()
    host._sa_state["reports"] = "failed: database is locked"
    host._sa_refresh()
    assert _tabs(host)[3] == "Reports (failed)"
    assert host._sa_tabs.tabToolTip(3) == "Reports (failed: database is locked)"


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
    assert _wait(lambda: [e["term"] for e in search_all.list_recent(str(tmp_path), "reports")] == ["bob"])
    host._rs_done(1, 1, "", False, 0.1)                       # once per term
    _wait(lambda: False, 0.3)
    assert len(search_all.list_recent(str(tmp_path), "reports")) == 1

    # Search All: kept when every part has ended, with the content key
    combo.setCurrentIndex(combo.findData("all"))
    host._sa_begin("bob")
    from keyword_search import _encode_search_key
    host._current_search_db_key = _encode_search_key("bob", "All User Data, media metadata only")
    host._sa_state.update(names="done", unified_log="not run: none in this extraction",
                          reports="done")
    host._sa_content_done(False)
    assert _wait(lambda: len(search_all.list_recent(str(tmp_path), "all")) == 1)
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


def test_recent_shows_kept_report_rows_without_searching_again(tmp_path):
    """Reports mode from Recent: the rows the search found, as they were,
    even after the report changed; no new search."""
    import search_all
    host = _host(tmp_path)
    combo = host.search_mode_combo
    combo.setCurrentIndex(combo.findData("reports"))
    host._rs_term = "bob"
    hits = [_report_hit(n) for n in range(1, 1201)]            # more than one batch
    host._rs_add_rows(hits)
    host._rs_done(1200, 2, "", False, 0.4)
    assert _wait(lambda: search_all.load_kept(str(tmp_path), "reports", "bob", "").get("reports"))

    host._rs_clear()
    started = []
    host._rs_start = lambda term: started.append(term)
    (entry,) = search_all.list_recent(str(tmp_path), "reports")
    host._sa_open_recent("reports", entry)
    assert _wait(lambda: host._rs_model.rowCount() == 1200 and "Kept search from" in host.search_status.text())
    assert started == []
    assert host._rs_hit(host._rs_proxy.index(0, 0))["rowid"] in range(1, 1201)
    assert "1,200 report rows for “bob”" in host.search_status.text()
    _wait(lambda: False, 0.3)
    assert len(search_all.list_recent(str(tmp_path), "reports")) == 1   # not kept a second time


def test_recent_shows_every_search_all_tab_as_it_was(tmp_path):
    """Search All from Recent: every tab with the rows and counts the search
    left, names and report rows from what it kept; nothing searched again."""
    import search_all
    host = _host(tmp_path)
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("all"))
    host._sa_begin("bob")
    host._sa_state.update(names="running", unified_log="running", reports="running")
    host._sa_names_found_hits("fs/Library/Bob", [(0, "[folder name] [Bob]")])
    host._sa_names_found_hits("fs/Library/SMS/bob.db", [(0, "[file name] [bob].db")])
    host._sa_flush_names()

    class Done:
        was_stopped = False
    host._sa_names_finished(Done())
    host._rs_add_rows([_report_hit(1), _report_hit(2, "Notes")])
    host._rs_done(2, 3, "", False, 0.1)
    host._ul_done(0, "No Unified Log capture was found", [], False, 0.1)
    host._sa_content_done(False)
    first = _tabs(host)
    names = [host._sa_names_model.item(r, 2).text() for r in range(host._sa_names_model.rowCount())]
    assert _wait(lambda: search_all.list_recent(str(tmp_path), "all"))
    assert _wait(lambda: set(search_all.load_kept(str(tmp_path), "all", "bob", "")) == {"names", "reports"})

    # another search, then the kept one from Recent
    host._sa_begin("alice")
    host._sa_content_cancelled()
    searched = []
    host._sa_start_names = lambda term: searched.append(("names", term))
    host._rs_start = lambda term: searched.append(("reports", term))
    host._load_search_from_db = lambda key: False             # its content was not kept here
    (entry,) = [e for e in search_all.list_recent(str(tmp_path), "all") if e["term"] == "bob"]
    host._sa_open_recent("all", entry)
    assert _wait(lambda: host._rs_model.rowCount() == 2 and host._sa_names_model.rowCount() == 2)
    _wait(lambda: False, 0.3)
    assert searched == []
    assert [host._sa_names_model.item(r, 2).text() for r in range(2)] == names
    tabs = _tabs(host)
    assert tabs[0] == first[0] and tabs[2] == first[2] and tabs[3] == first[3]
    assert tabs[0] == "File & folder names (2)" and tabs[2] == "Unified Log (not present)"
    assert tabs[3] == "Reports (2)"
    assert host.search_status.text().startswith("Kept search from ")


def _trim(hit):
    hit = list(hit)
    while hit and hit[-1] is None:
        hit.pop()
    return hit


def test_kept_keyword_search_has_nested_and_leveldb_hits(tmp_path):
    """A Keyword search kept for Recent has every hit it showed: before
    2026-12-16 only hits in archive files were saved, so reopening it left
    out every hit inside an unpacked archive or a LevelDB record (18,190 of
    51,812 for "whatsapp" on IOS17)."""
    from contextlib import closing
    from db_utils import _open_results_db
    from keyword_search import _encode_search_key, _wait_results_db_writes
    from PySide6.QtWidgets import QApplication
    from test_bookmark_tree import _main_module
    QApplication.instance() or QApplication([])
    host = _main_module().FastZipBrowser()                  # the real window: the tree's own state
    host._case_dir, host.zip_path = str(tmp_path), str(tmp_path / "t.zip")
    key = _encode_search_key("bob", "All User Data")
    with closing(_open_results_db(str(tmp_path))) as db:
        db.execute("INSERT INTO search_index (keyword) VALUES (?)", (key,))
        db.commit()
    host._current_search_db_key = key
    host._on_search_results("fs/Library/SMS/sms.db", [(10, "…bob…"), (99, "…Bob…")])
    host._on_nested_search_result("Library/a.zip/inner/notes.txt", 5, "…bob…",
                                  "Library/a.zip", "inner/notes.txt")
    host._on_leveldb_search_result("Library/WebKit/IndexedDB/x", 7, 3, "…bob…",
                                   "https://example.com/bob", "text")
    _wait(lambda: not host._live_hit_buffer and not host._live_hit_flush_scheduled)
    def hits_of(store):            # a loaded archive hit carries empty detail fields
        return {name: sorted(repr(tuple(_trim(h))) for h in hits) for name, hits in store.items()}
    live = hits_of(host._search_file_hits)
    assert len(live) == 3 and host._search_total_hits() == 4
    host._finalize_search_results_now(4, 1, 1, False)
    _wait_results_db_writes()
    with closing(_open_results_db(str(tmp_path))) as db:
        assert db.execute("SELECT count(*) FROM search_results").fetchone()[0] == 4

    host._search_reset_hit_store()
    host._search_file_items.clear()
    assert host._load_search_from_db(key)
    assert _wait(lambda: host._search_total_hits() == 4 and not host._live_hit_buffer
                 and not host._db_loader.isRunning(), 10)
    _wait(lambda: False, 0.3)
    again = hits_of(host._search_file_hits)
    assert again == live                                       # the same hits, details included


def test_tabs_say_when_a_search_was_cut_at_its_limit(tmp_path, monkeypatch):
    """The Unified Log table holds the first 50,000 records and Reports stop
    at 50,000 rows: the tab says so, with the Unified Log's true total."""
    import report_search
    host = _host(tmp_path)
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("all"))
    host._sa_begin("error")
    host._sa_state.update(unified_log="running", reports="running")
    record = {"timestamp": "2024-08-01T23:20:52Z", "timestamp_ms": 1722554452000, "process": "sharingd",
              "pid": 1, "event_type": "log", "log_type": "Default", "subsystem": "", "category": "",
              "message": "an error", "evidence": "", "source_path": "a.tracev3", "capture": "c"}
    host._ul_add_rows([dict(record) for _ in range(3)])
    host._ul_done(825_510, "", [], False, 9.0)             # 825,510 found, 3 in the table
    assert _tabs(host)[2] == "Unified Log (3 of 825,510 shown)"

    monkeypatch.setattr(report_search, "SHOW_LIMIT", 2)
    host._rs_add_rows([_report_hit(1), _report_hit(2)])
    host._rs_done(2, 4, "", False, 0.1)
    assert _tabs(host)[3] == "Reports (first 2, search stopped at the limit)"
    assert "unified log 3 of 825,510 shown" in host.search_status.text()


def test_a_reopened_log_search_says_it_was_cut(tmp_path):
    """From Recent too: the kept search's own total, not the rows kept."""
    host = _host(tmp_path)
    host.search_mode_combo.setCurrentIndex(host.search_mode_combo.findData("all"))
    host._sa_begin("error")
    host._sa_state["unified_log"] = "running"
    record = {"timestamp": "2024-08-01T23:20:52Z", "timestamp_ms": 1722554452000, "process": "sharingd",
              "pid": 1, "event_type": "log", "log_type": "Default", "subsystem": "", "category": "",
              "message": "an error", "evidence": "", "source_path": "a.tracev3", "capture": "c"}
    meta = {"term": "error", "exact": 0, "run_at": 1765900000, "complete": 1, "record_count": 825_510,
            "saved_count": 3, "decoded_files": 949, "trace_files": 949, "in_format_strings": 0, "seconds": 9.0}
    host._ul_show_saved(host._case_dir, (meta, [dict(record) for _ in range(3)]))
    assert _wait(lambda: host._ul_model.rowCount() == 3 and host._sa_state["unified_log"] == "done")
    assert _tabs(host)[2] == "Unified Log (3 of 825,510 shown)"
