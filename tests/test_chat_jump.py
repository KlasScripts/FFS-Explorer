"""Report search results ▸ "Open row in its chat": generic for every
messaging report (its own chat_groups declaration names the chat column),
and the row stays selected once the chat's rows are in (2026-12-16)."""
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]


def test_every_messaging_report_names_its_chat_column():
    """No report needs code of its own: the option comes from chat_groups."""
    from artifact_runner import list_artifacts
    from artifact_viewer import ArtifactViewerMixin
    seen = {}
    for platform in ("ios", "android"):
        mods = dict(list_artifacts(platform))
        host = SimpleNamespace(_is_android_archive=lambda p=platform: p == "android")
        for script, mod in mods.items():
            key = ArtifactViewerMixin._art_chat_key_column(host, script)
            if getattr(mod, "chat_groups", None):
                assert key == mod.chat_groups["key"], script
                seen[f"{platform}/{script}"] = key
            else:
                assert key is None, script
    assert len(seen) >= 9                               # WhatsApp, LINE, SMS, Viber, ... on both platforms
    assert seen["ios/whatsapp"] == "raw_chat_id"


def test_row_selected_after_the_new_views_filter():
    """A filter this opening started (even one already finished, its result
    still queued) gets the row as a pending jump; with no new filter the
    row is selected at once."""
    from artifact_viewer import ArtifactViewerMixin
    picked = []
    host = SimpleNamespace(_art_pending_jump=None, _art_select_report_rowid=picked.append)
    old, new = object(), object()

    host._art_filter_worker = new                       # started by this opening
    ArtifactViewerMixin._art_select_once_shown(host, 11, old)
    assert host._art_pending_jump == 11 and picked == []

    host._art_pending_jump = None
    host._art_filter_worker = None                      # no filter needed
    ArtifactViewerMixin._art_select_once_shown(host, 11, old)
    assert host._art_pending_jump is None and picked == [11]

    picked.clear()
    host._art_filter_worker = old                       # the old one, not this opening's
    ArtifactViewerMixin._art_select_once_shown(host, 12, old)
    assert picked == [12]


def test_a_linked_file_offers_its_report_and_its_chat():
    """File Browser / Media Browser right-click on a file linked to report
    rows: the report for every row, and the chat for a messaging report's."""
    import importlib.util
    from PySide6.QtWidgets import QApplication, QMenu
    QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location("ffs_main_chatjump", os.path.join(ROOT, "ffs-explorer.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    jumps = []
    host = SimpleNamespace(
        _attachment_links={
            "a.jpg": [{"script_name": "whatsapp", "row_id": 22, "label": "WhatsApp Messages (iOS)"}],
            "b.jpg": [{"script_name": "whatsapp", "row_id": 5, "label": "WhatsApp Messages (iOS)"},
                      {"script_name": "photos", "row_id": 9, "label": "Photos"}]},
        _art_chat_key_column=lambda script: "raw_chat_id" if script == "whatsapp" else None,
        _art_jump_to_report_row=lambda script, row: jumps.append(("report", script, row)),
        _art_jump_to_chat_row=lambda script, row: jumps.append(("chat", script, row)))
    one = QMenu()
    assert m.FastZipBrowser._add_report_link_actions(host, one, ["a.jpg"])
    assert [a.text() for a in one.actions()] == [
        "🔗 Show in Artifact Report (WhatsApp Messages (iOS))", "💬 Show in its Chat (WhatsApp Messages (iOS))"]
    one.actions()[1].trigger()
    assert jumps == [("chat", "whatsapp", 22)]

    several = QMenu()
    m.FastZipBrowser._add_report_link_actions(host, several, ["b.jpg"])
    actions = several.actions()            # kept: a temporary list lets PySide drop the submenu
    sub = actions[0].menu()
    assert [a.text() for a in sub.actions()] == [
        "WhatsApp Messages (iOS) — row 5", "WhatsApp Messages (iOS) — row 5, in its chat", "Photos — row 9"]
