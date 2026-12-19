"""A report's notes, script, zip source, exported files and validation
are its right-click menu. The tree shows the report and its chat groups.
A click on the report still opens the report."""
import types

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QTreeView

import artifact_viewer as av

_PAGE_LABELS = [
    "Report Notes/Warning",
    "Script",
    "Source in ZIP",
    "Exported Files",
    "Validation",
]


def _texts(item):
    out = []
    for row in range(item.rowCount()):
        child = item.child(row)
        out.append(child.text())
        out.extend(_texts(child))
    return out


def test_menu_uses_the_old_tree_labels():
    entries = av.report_menu_entries("sms")
    assert [label for label, _role in entries] == _PAGE_LABELS
    assert [role for _label, role in entries] == [
        av._ART_NOTES + "sms",
        av._ART_SCRIPT + "sms",
        av._ART_SOURCE + "sms",
        av._ART_FILES + "sms",
        av._ART_VALIDATION + "sms",
    ]


def test_a_report_with_no_chats_has_no_children():
    item = av.report_tree_item("Device Info", "device_info", None, None)
    assert item.text() == "Device Info"
    assert item.data(Qt.ItemDataRole.UserRole) == av._ART_GROUP + "device_info"
    assert item.rowCount() == 0
    assert _texts(item) == []


def test_refresh_keeps_chat_groups_and_drops_the_page_rows(monkeypatch):
    """The tree built for a finished parser run: chat groups stay, the five
    page rows do not."""
    import artifact_categories
    import artifact_db
    import artifact_runner

    sms = types.SimpleNamespace(name="WhatsApp Messages", chat_groups={"key": "jid"})
    plain = types.SimpleNamespace(name="Device Info")

    class Conn:
        def close(self):
            pass

    monkeypatch.setattr(av, "_open_results_db", lambda _case: Conn())
    monkeypatch.setattr(artifact_db, "list_completed_artifacts", lambda _conn: ["sms", "device_info"])
    monkeypatch.setattr(artifact_runner, "list_artifacts",
                        lambda _platform: [("sms", sms), ("device_info", plain)])
    monkeypatch.setattr(
        artifact_categories, "arrange",
        lambda _platform, _pairs: [("Messages", [
            ("WhatsApp", [("sms", sms)]),
            (None, [("device_info", plain)]),
        ])])

    model = QStandardItemModel()
    view = QTreeView()
    view.setModel(model)
    asked = []
    host = types.SimpleNamespace(
        _art_tree_model=model,
        _art_tree_view=view,
        _art_thumb_pages=False,
        _case_dir="/tmp/case",
        _cancel_art_filter_worker=lambda: None,
        _art_reset_thumbnails=lambda pages: None,
        _clear_art_hex=lambda: None,
        _hex_record_source_combo=types.SimpleNamespace(setVisible=lambda _v: None),
        _hex_record_part_combo=types.SimpleNamespace(setVisible=lambda _v: None),
        _art_table_model=types.SimpleNamespace(clear=lambda: None),
        _art_stack=types.SimpleNamespace(setCurrentIndex=lambda _i: None),
        _is_android_archive=lambda: False,
        _art_extra=lambda script, key, mod=None: asked.append((script, key)) or [("jid", "Ann", 4)],
        _art_set_icons=lambda: None,
        _refresh_timeline_tab=lambda: None,
    )
    av.ArtifactViewerMixin._refresh_artifact_tab(host)

    root = model.invisibleRootItem()
    assert root.rowCount() == 1
    names = _texts(root)
    assert "WhatsApp Messages" in names
    assert "Device Info" in names
    assert "Chat Groups (1)" in names
    assert "Ann (4)" in names
    assert not any(label in names for label in _PAGE_LABELS)
    # only the messaging report asks for a chat index
    assert asked == [("sms", "chat_index")]
    report = root.child(0).child(0).child(0)
    assert report.text() == "WhatsApp Messages"
    assert report.rowCount() == 1
    plain_item = root.child(0).child(1)
    assert plain_item.text() == "Device Info"
    assert plain_item.rowCount() == 0
    assert plain_item.data(Qt.ItemDataRole.UserRole) == av._ART_GROUP + "device_info"


def test_clicking_a_report_still_opens_it():
    opened = []

    def data(role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.UserRole:
            return av._ART_GROUP + "sms"
        return "WhatsApp Messages"

    index = types.SimpleNamespace(data=data)
    host = av.ArtifactViewerMixin()
    host._clear_art_hex = lambda: opened.append("clear")
    host._art_chat_summary = "left open"
    host._art_show_report = lambda name: opened.append(("report", name))
    av.ArtifactViewerMixin._on_art_tree_clicked(host, index)
    assert opened == ["clear", ("report", "sms")]
    assert host._art_chat_summary is None

    def chat_data(role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.UserRole:
            return av._ART_CHAT + "sms\x1fann"
        return "Ann (4)"

    host._art_show_chat = lambda script, key, label: opened.append(("chat", script, key, label))
    av.ArtifactViewerMixin._on_art_tree_clicked(host, types.SimpleNamespace(data=chat_data))
    assert opened[-1] == ("chat", "sms", "ann", "Ann (4)")


def test_right_click_offers_the_pages_and_opens_the_chosen_one(monkeypatch):
    menus = []

    class Menu:
        def __init__(self, parent=None):
            menus.append(self)
            self.actions = []
            self.shown = None

        def addAction(self, text):
            holder = {}
            action = types.SimpleNamespace(
                triggered=types.SimpleNamespace(connect=lambda fn, box=holder: box.__setitem__("fn", fn)))
            self.actions.append((text, holder))
            return action

        def exec(self, pos):
            self.shown = pos

    monkeypatch.setattr(av, "QMenu", Menu)
    opened = []
    selected = []
    index = types.SimpleNamespace(
        isValid=lambda: True,
        data=lambda role: av._ART_GROUP + "sms",
    )
    host = av.ArtifactViewerMixin()
    host._art_tree_view = types.SimpleNamespace(
        indexAt=lambda _pos: index,
        setCurrentIndex=selected.append,
        viewport=lambda: types.SimpleNamespace(mapToGlobal=lambda pos: ("at", pos)),
    )
    host._clear_art_hex = lambda: opened.append("clear")
    host._art_show_notes = lambda name: opened.append(("notes", name))
    host._art_show_script = lambda name: opened.append(("script", name))
    host._art_goto_source = lambda name: opened.append(("source", name))
    host._art_show_files = lambda name: opened.append(("files", name))
    host._art_show_validation = lambda name: opened.append(("validation", name))
    host._art_show_report = lambda name: opened.append(("report", name))
    av.ArtifactViewerMixin._on_art_tree_context_menu(host, "pos")
    assert selected == [index]
    assert len(menus) == 1
    assert [text for text, _holder in menus[0].actions] == _PAGE_LABELS
    assert menus[0].shown == ("at", "pos")
    for text, holder in menus[0].actions:
        holder["fn"](False)
    assert opened == [
        "clear", ("notes", "sms"),
        "clear", ("script", "sms"),
        "clear", ("source", "sms"),
        "clear", ("files", "sms"),
        "clear", ("validation", "sms"),
    ]


def test_other_rows_have_no_page_menu(monkeypatch):
    made = []

    class Menu:
        def __init__(self, *args, **kwargs):
            made.append(self)
            self.actions = []

        def addAction(self, text):
            self.actions.append(text)
            return types.SimpleNamespace(triggered=types.SimpleNamespace(connect=lambda fn: None))

        def exec(self, pos):
            pass

    monkeypatch.setattr(av, "QMenu", Menu)

    def menu_for(role, valid=True):
        made.clear()
        index = types.SimpleNamespace(isValid=lambda: valid, data=lambda _role: role)
        host = types.SimpleNamespace(
            _art_tree_view=types.SimpleNamespace(indexAt=lambda _pos: index),
        )
        av.ArtifactViewerMixin._on_art_tree_context_menu(host, "pos")
        assert made == []

    menu_for(av._ART_CHAT + "sms\x1fann")
    menu_for(av._ART_CHATS + "sms")
    menu_for(av._ART_APP_GROUP + "sms")
    menu_for(None)
    menu_for(av._ART_GROUP + "sms", valid=False)
