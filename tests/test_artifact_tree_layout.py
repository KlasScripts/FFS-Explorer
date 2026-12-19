"""The artifact tree: a deleted-records report sits under the report it came
from (one as "Deleted & changed", several in a folder of short names), and a
report under its app node drops the app's name. Photos Metadata is in the
Photos group and is what clicking Photos opens."""
import sqlite3
import types

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QTreeView

import artifact_categories
import artifact_viewer as av


def test_short_names():
    assert av.deleted_tree_label("Photos — Deleted & Changed Assets") == "Assets"
    assert av.deleted_tree_label("LINE — Deleted & Changed Messages (iOS)") == "Messages"
    assert av.deleted_tree_label("Chrome — Deleted History Visits") == "History visits"
    assert (av.deleted_tree_label("LINE — Recovered message text (full-text search index)")
            == "Recovered message text (full-text search index)")
    assert av.deleted_folder_label(["Photos — Deleted & Changed Assets"]) == "Deleted & changed"
    assert av.deleted_folder_label(["Chrome Autofill — Deleted Entries"]) == "Deleted"
    assert av.tree_label("Photos — Biome Activity", "Photos") == "Biome Activity"
    assert av.tree_label("Photos Metadata", "Photos") == "Photos Metadata"
    assert av.tree_label("Photos — Biome Activity", None) == "Photos — Biome Activity"
    assert av.tree_label("Chrome Web History", "Chrome", plain_prefix=True) == "Web History"
    assert av.tree_label("Chrome Web History", "Chrome") == "Chrome Web History"
    assert (av.tree_label("Google Messages (SMS/MMS/RCS)", "Google Messages", plain_prefix=True)
            == "Google Messages (SMS/MMS/RCS)")
    assert artifact_categories.tree_parent("android", "google_messages_deleted_conversations") == "google_messages"


def test_one_deleted_report_is_the_item_itself():
    it = av.deleted_tree_item([("sms_deleted", "SMS & iMessage — Deleted & Changed Messages")])
    assert it.text() == "Deleted & changed"
    assert it.data(Qt.ItemDataRole.UserRole) == av._ART_GROUP + "sms_deleted"
    assert it.rowCount() == 0


def test_several_deleted_reports_are_a_folder_that_opens_nothing():
    it = av.deleted_tree_item([("a", "Photos — Deleted & Changed Additional Attributes"),
                               ("b", "Photos — Deleted & Changed Assets")])
    assert it.text() == "Deleted & changed (2)"
    assert it.data(Qt.ItemDataRole.UserRole) is None
    assert [it.child(r).text() for r in range(it.rowCount())] == ["Additional attributes", "Assets"]
    assert it.child(1).data(Qt.ItemDataRole.UserRole) == av._ART_GROUP + "b"


def test_photos_metadata_opens_the_photos_group():
    mods = {
        "biome_photos": types.SimpleNamespace(name="Photos — Biome Activity", app_group_label="Photos",
                                              category="Media & Files"),
        "photos_deletion_history": types.SimpleNamespace(name="Photos — Deletion History",
                                                         app_group_label="Photos", category="Media & Files"),
        "photos_metadata": types.SimpleNamespace(name="Photos Metadata"),
    }
    cats = artifact_categories.arrange("ios", list(mods.items()))
    media = dict(cats)["Media & Files"]
    app, members = media[0]
    assert app == "Photos"
    assert [sn for sn, _m in members][0] == "photos_metadata"


def _texts(item, depth=0):
    out = []
    for r in range(item.rowCount()):
        c = item.child(r)
        out.append(("  " * depth) + c.text())
        out.extend(_texts(c, depth + 1))
    return out


def test_refresh_nests_deleted_reports_under_their_report(monkeypatch):
    import artifact_db
    import artifact_runner

    mods = {
        "biome_photos": types.SimpleNamespace(name="Photos — Biome Activity", app_group_label="Photos",
                                              category="Media & Files"),
        "photos_deletion_history": types.SimpleNamespace(name="Photos — Deletion History",
                                                         app_group_label="Photos", category="Media & Files"),
        "photos_metadata": types.SimpleNamespace(name="Photos Metadata"),
        "photos_deleted_assets": types.SimpleNamespace(
            name="Photos — Deleted & Changed Assets", deleted_of="photos_metadata",
            deleted_table_of="photos_metadata"),
        "photos_deleted_extended_attributes": types.SimpleNamespace(
            name="Photos — Deleted & Changed Extended Attributes", deleted_of="photos_metadata",
            deleted_table_of="photos_metadata"),
        "airdrop_files": types.SimpleNamespace(name="AirDrop", category="Media & Files"),
        # its main report did not make a table: listed on its own
        "sms_deleted": types.SimpleNamespace(name="SMS & iMessage — Deleted & Changed Messages",
                                             deleted_of="sms_messages", deleted_table_of="sms_messages"),
    }

    class Conn:
        def close(self):
            pass

    monkeypatch.setattr(av, "_open_results_db", lambda _case: Conn())
    monkeypatch.setattr(artifact_db, "list_completed_artifacts", lambda _conn: list(mods))
    monkeypatch.setattr(artifact_runner, "list_artifacts", lambda _platform: list(mods.items()))
    model = QStandardItemModel()
    view = QTreeView()
    view.setModel(model)
    host = types.SimpleNamespace(
        _art_tree_model=model, _art_tree_view=view, _art_thumb_pages=False, _case_dir="/tmp/case",
        _cancel_art_filter_worker=lambda: None, _art_reset_thumbnails=lambda pages: None,
        _clear_art_hex=lambda: None,
        _hex_record_source_combo=types.SimpleNamespace(setVisible=lambda _v: None),
        _hex_record_part_combo=types.SimpleNamespace(setVisible=lambda _v: None),
        _art_table_model=types.SimpleNamespace(clear=lambda: None),
        _art_stack=types.SimpleNamespace(setCurrentIndex=lambda _i: None),
        _is_android_archive=lambda: False, _art_extra=lambda *a, **k: None,
        _art_set_icons=lambda: None, _refresh_timeline_tab=lambda: None,
    )
    av.ArtifactViewerMixin._refresh_artifact_tab(host)
    tree = _texts(model.invisibleRootItem())
    i = tree.index("  Photos (3)")
    assert tree[i:i + 7] == [
        "  Photos (3)",
        "    Photos Metadata",
        "      Deleted & changed (2)",
        "        Assets",
        "        Extended attributes",
        "    Biome Activity",
        "    Deletion History",
    ]
    assert "  AirDrop" in tree
    assert any(t.strip() == "SMS & iMessage — Deleted & Changed Messages" for t in tree)


def test_life360_messages_reads_live_rows(tmp_path):
    import artifact_runner
    mods = dict(artifact_runner.list_artifacts("ios"))
    main = mods["life360_messages"]
    assert mods["life360_deleted_messages"].deleted_of == "life360_messages"
    db = tmp_path / "Messaging.sqlite"
    c = sqlite3.connect(db)
    c.executescript("""
        CREATE TABLE ZCHATMESSAGE (Z_PK INTEGER PRIMARY KEY, ZISLOCALLYDELETED INTEGER, ZSENDER INTEGER,
            ZTHREAD INTEGER, ZDATE TIMESTAMP, ZCLIENTMESSAGEID VARCHAR, ZMESSAGEID VARCHAR,
            ZMESSAGETEXT VARCHAR, ZMESSAGETYPE VARCHAR);
        CREATE TABLE ZCHATMEMBER (Z_PK INTEGER PRIMARY KEY, ZISLOGGEDINUSER INTEGER, ZFIRSTNAME VARCHAR,
            ZLASTNAME VARCHAR, ZPHONE VARCHAR);
        CREATE TABLE ZCHATMESSAGETHREAD (Z_PK INTEGER PRIMARY KEY, ZCIRCLE INTEGER, ZTHREADID VARCHAR);
        CREATE TABLE ZCHATCIRCLE (Z_PK INTEGER PRIMARY KEY, ZNAME VARCHAR);
        INSERT INTO ZCHATMEMBER VALUES (1, 1, 'This Is', 'DFIR', '+1'), (3, 0, 'Liz', 'D', '+2');
        INSERT INTO ZCHATCIRCLE VALUES (2, 'Our DFiR Fam');
        INSERT INTO ZCHATMESSAGETHREAD VALUES (5, 2, 't-1');
        INSERT INTO ZCHATMESSAGE VALUES (10, 0, 1, 5, 726000000, 'c', 'm1', 'hi', 'text'),
                                        (11, 1, 3, 5, 726000060, NULL, 'm2', 'bye', 'text'),
                                        (12, 0, 99, 5, 726000120, NULL, 'm3', 'who', 'text');
    """)
    c.commit()
    c.close()
    rows = main.run({"messaging": str(db)})
    assert [(r["direction"], r["sender"], r["circle"], r["deleted_in_app"]) for r in rows] == [
        ("Outgoing", "This Is DFIR", "Our DFiR Fam", "No"),
        ("Incoming", "Liz D", "Our DFiR Fam", "Yes"),
        ("", "", "Our DFiR Fam", "No"),        # no member row: not guessed
    ]


def test_clicking_a_report_opens_it_out_with_its_deleted_folder():
    from PySide6.QtGui import QStandardItem
    model = QStandardItemModel()
    view = QTreeView()
    view.setModel(model)
    report = av.report_tree_item("Photos Metadata", "photos_metadata", None, None)
    chats = QStandardItem("Chat Groups (1)")
    chats.setData(av._ART_CHATS + "photos_metadata", Qt.ItemDataRole.UserRole)
    chats.appendRow(QStandardItem("Ann (4)"))
    report.appendRow(chats)
    report.appendRow(av.deleted_tree_item([("a", "Photos — Deleted & Changed Assets"),
                                           ("b", "Photos — Deleted & Changed Extended Attributes")]))
    model.invisibleRootItem().appendRow(report)
    host = types.SimpleNamespace(_art_tree_view=view)
    av.ArtifactViewerMixin._art_expand_clicked(host, report.index())
    assert view.isExpanded(report.index())
    assert view.isExpanded(report.child(1).index())        # Deleted & changed
    assert not view.isExpanded(report.child(0).index())    # Chat Groups left shut


def test_short_tree_names_keep_the_browser_unless_under_it():
    assert artifact_categories.tree_name("ios", "safari_history") == "Safari History"
    assert av.tree_label("Safari History", "Safari", plain_prefix=True) == "History"
    assert artifact_categories.tree_name("android", "settings_secure") == "Secure Settings"
    plain = types.SimpleNamespace(name="Device Info")
    assert artifact_categories.tree_name("ios", "device_info", plain) == "Device Info"
