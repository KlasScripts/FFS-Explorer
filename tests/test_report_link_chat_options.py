"""File Browser / Media Browser "Show in Artifact Report" offers Go to Chat
and All messages for messaging (chat_groups) reports."""
import os
import sqlite3
import sys
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]


@pytest.fixture(scope="module")
def qt_app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _sms_mod():
    return SimpleNamespace(chat_groups={"key": "raw_chat_id", "name": ["conversation"]})


def _photos_mod():
    return SimpleNamespace(name="Photos")


def test_is_chat_report_for_known_parsers(monkeypatch):
    import artifact_runner
    import artifact_viewer as av

    monkeypatch.setattr(
        artifact_runner, "list_artifacts",
        lambda platform: [("sms_messages", _sms_mod()), ("photos_metadata", _photos_mod())],
    )
    win = SimpleNamespace(_is_android_archive=lambda: False)
    assert av.ArtifactViewerMixin._art_is_chat_report(win, "sms_messages") is True
    assert av.ArtifactViewerMixin._art_is_chat_report(win, "photos_metadata") is False
    assert av.ArtifactViewerMixin._art_is_chat_report(win, "no_such_parser") is False


def test_chat_key_for_row(tmp_path, monkeypatch):
    import artifact_runner
    import artifact_viewer as av

    monkeypatch.setattr(
        artifact_runner, "list_artifacts",
        lambda platform: [("sms_messages", _sms_mod())],
    )
    db_path = tmp_path / "caseresults.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE artifact_sms_messages "
        "(raw_chat_id TEXT, conversation TEXT, attachment_path TEXT)")
    conn.execute(
        "INSERT INTO artifact_sms_messages VALUES ('chat-7', 'Alice', 'a.jpg')")
    conn.execute(
        "INSERT INTO artifact_sms_messages VALUES (NULL, '', 'b.jpg')")
    conn.commit()
    conn.close()

    win = SimpleNamespace(
        _case_dir=str(tmp_path),
        _is_android_archive=lambda: False,
    )
    assert av.ArtifactViewerMixin._art_chat_key_for_row(win, "sms_messages", 1) == (
        "chat-7", "Alice")
    assert av.ArtifactViewerMixin._art_chat_key_for_row(win, "sms_messages", 2) == (
        "", "")
    assert av.ArtifactViewerMixin._art_chat_key_for_row(win, "sms_messages", 99) is None


def _load_add_report_link_actions():
    """Load only FastZipBrowser._add_report_link_actions without importing
    the whole ffs-explorer module (heavy optional deps)."""
    path = os.path.join(ROOT, "ffs-explorer.py")
    src = open(path, encoding="utf-8").read()
    start = src.index("    def _add_report_link_actions(self, menu, paths: list) -> bool:")
    end = src.index("\n    def _migrate_embedded_media_names(", start)
    # Method body expects QAction and partial in enclosing scope.
    from functools import partial
    from PySide6.QtGui import QAction
    ns = {"partial": partial, "QAction": QAction}
    exec("class _H:\n" + src[start:end], ns)
    return ns["_H"]._add_report_link_actions


def test_menu_offers_go_to_chat_and_all_messages_for_chat_report(qt_app):
    from PySide6.QtWidgets import QMenu

    add = _load_add_report_link_actions()
    called = []
    win = SimpleNamespace(
        _attachment_links={
            "a.jpg": [{"script_name": "sms_messages", "row_id": 3, "label": "SMS Messages"}],
        },
        _art_is_chat_report=lambda script: script == "sms_messages",
        _art_jump_to_chat_row=lambda s, r: called.append(("chat", s, r)),
        _art_jump_to_report_row=lambda s, r: called.append(("all", s, r)),
    )
    menu = QMenu()
    assert add(win, menu, ["a.jpg"]) is True
    texts = [a.text() for a in menu.actions()]
    assert texts == ["🔗 Show in Artifact Report (SMS Messages)"]
    sub = menu.actions()[0].menu()
    assert [a.text() for a in sub.actions()] == ["Go to Chat", "All messages"]
    sub.actions()[0].trigger()
    sub.actions()[1].trigger()
    assert called == [("chat", "sms_messages", 3), ("all", "sms_messages", 3)]


def test_menu_keeps_direct_jump_for_non_chat_report(qt_app):
    from PySide6.QtWidgets import QMenu

    add = _load_add_report_link_actions()
    called = []
    win = SimpleNamespace(
        _attachment_links={
            "p.jpg": [{"script_name": "photos_metadata", "row_id": 1, "label": "Photos"}],
        },
        _art_is_chat_report=lambda script: False,
        _art_jump_to_chat_row=lambda *a: called.append(("chat",) + a),
        _art_jump_to_report_row=lambda s, r: called.append(("all", s, r)),
    )
    menu = QMenu()
    assert add(win, menu, ["p.jpg"]) is True
    acts = menu.actions()
    assert len(acts) == 1
    assert acts[0].menu() is None
    assert acts[0].text() == "🔗 Show in Artifact Report (Photos)"
    acts[0].trigger()
    assert called == [("all", "photos_metadata", 1)]


def test_multi_link_submenu_mixes_chat_and_direct(qt_app):
    from PySide6.QtWidgets import QMenu

    add = _load_add_report_link_actions()
    win = SimpleNamespace(
        _attachment_links={
            "x.jpg": [
                {"script_name": "sms_messages", "row_id": 5, "label": "SMS Messages"},
                {"script_name": "photos_metadata", "row_id": 2, "label": "Photos"},
            ],
        },
        _art_is_chat_report=lambda script: script == "sms_messages",
        _art_jump_to_chat_row=lambda *a: None,
        _art_jump_to_report_row=lambda *a: None,
    )
    menu = QMenu()
    assert add(win, menu, ["x.jpg"]) is True
    top = menu.actions()[0].menu()
    names = [a.text() for a in top.actions()]
    assert names == ["SMS Messages — row 5", "Photos — row 2"]
    assert [a.text() for a in top.actions()[0].menu().actions()] == [
        "Go to Chat", "All messages"]
    assert top.actions()[1].menu() is None
