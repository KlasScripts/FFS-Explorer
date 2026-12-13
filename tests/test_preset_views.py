"""Presets as Filters and Views (app/file_browser_presets.py): the built-in
User Media / Web Cache Media views, kinds, and the stages a view needs."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]

import file_browser_presets as fbp


def _store(tmp_path, monkeypatch, presets=None):
    path = tmp_path / "file_browser_presets.json"
    if presets is not None:
        path.write_text(json.dumps({"version": 1, "presets": presets}))
    monkeypatch.setattr(fbp, "store_path", lambda: str(path))
    fbp._cache.update(stat=None, data=None)
    return path


def test_old_store_gets_builtin_views_and_keeps_filters(tmp_path, monkeypatch):
    old = fbp.default_presets() + [{"name": "Mine", "date_filters": [], "type_filter": None,
                                    "text_filters": [], "sort": []}]
    _store(tmp_path, monkeypatch, old)
    assert [p["name"] for p in fbp.filters()] == ["Pictures", "Videos", "Graphics", "Mine"]
    views = fbp.views()
    assert [v["name"] for v in views] == ["User Media", "Web Cache Media"]
    assert [fbp.view_source(v) for v in views] == ["user_media", "web_cache"]
    assert all(v["hide_duplicates"] and v["hide_seen"] for v in views)


def test_new_store_seeds_filters_and_views(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch)
    assert [p["name"] for p in fbp.load()] == [
        "Pictures", "Videos", "Graphics", "User Media", "Web Cache Media"]


def test_builtin_view_can_change_ticks_not_source_and_is_not_deleted(tmp_path, monkeypatch):
    _store(tmp_path, monkeypatch, fbp.default_presets())
    um = dict(fbp.find("User Media"), hide_seen=False,
              source={"type": "folders", "folders": ["x"]}, kind="filter")
    fbp.upsert(um)
    um = fbp.find("User Media")
    assert um["hide_seen"] is False                       # kept
    assert fbp.is_view(um) and fbp.view_source(um) == "user_media"
    fbp.delete("User Media")
    assert fbp.find("User Media") is not None


def test_required_stages():
    um, wc = fbp.builtin_views()
    assert fbp.required_stages(um) == ["header_scan", "embedded_media", "duplicates"]
    assert fbp.required_stages(wc) == ["embedded_media", "duplicates"]
    folders = {"kind": "view", "source": {"type": "folders", "folders": ["a"]},
               "type_filter": None, "hide_duplicates": False}
    assert fbp.required_stages(folders) == []
    folders["type_filter"] = {"types": ["Picture"]}
    assert fbp.required_stages(folders) == ["header_scan"]


def test_window_views_replace_the_bookmark_rows(tmp_path, monkeypatch):
    """The Bookmarks panel no longer has User Media / Web Cache Media rows;
    they are the Media Browser's Views and the File Browser's Views."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    from PySide6.QtWidgets import QApplication
    from test_bookmark_tree import _main_module, _settle
    _store(tmp_path, monkeypatch, fbp.default_presets())
    app = QApplication.instance() or QApplication([])
    m = _main_module()
    w = m.FastZipBrowser()
    w._case_dir = str(tmp_path / "case")
    os.makedirs(w._case_dir)
    w._refresh_bookmark_panel()
    _settle(app, lambda: False, 0.3)
    tree = w._bookmark_list
    texts = [tree.topLevelItem(i).text() for i in range(tree.topLevelItemCount())]
    assert not any(t.startswith(("User Media", "Web Cache")) for t in texts)
    combo = w._media_view_combo
    assert [combo.itemData(i) for i in range(combo.count())] == [None, "User Media", "Web Cache Media"]
    pc = w.preset_combo
    names = [pc.itemText(i) for i in range(pc.count())]
    assert names.index("Views") > names.index("Graphics")
    assert pc.model().item(names.index("Views")).isEnabled() is False   # a heading
    # a view not processed yet asks first; "Not Now" leaves everything as it was
    asked = []
    w._ask_process_for_view = lambda view, missing: asked.append(missing) or False
    w._open_view_by_name("User Media")
    assert asked == [["header_scan", "embedded_media", "duplicates"]]
    assert w._active_view is None
    # the Web Cache Media view's list and its dropdown count
    w._cache_media_children = frozenset({"cache/rec/1.jpg", "cache/rec/2.png"})
    assert w._web_cache_media_paths() == ["cache/rec/1.jpg", "cache/rec/2.png"]
    w._refresh_view_counts()
    assert _settle(app, lambda: "2 · 2 to review" in combo.itemText(2), 5)
    # the review actions are in Preferences
    dlg = m.PreferencesDialog(parent=w)
    assert dlg.case_action is None
    w.close()
