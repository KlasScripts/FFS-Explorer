"""Bookmarks for report rows and Unified Log records (bookmark_records)."""
import os
import sys
from contextlib import closing
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]

import bookmark_records as br  # noqa: E402


def _case(tmp_path):
    from artifact_db import write_artifact_results
    from db_utils import _open_results_db, get_or_create_bookmark_group
    db = _open_results_db(str(tmp_path))
    write_artifact_results(db, "sms", [
        {"time": "1764708837", "sender": "Bob’s iPhone", "text": "hello"},
        {"time": "1764708900", "sender": "Alice", "text": "see you"},
    ])
    return db, get_or_create_bookmark_group(db, "Evidence"), get_or_create_bookmark_group(db, "Other")


MOD = SimpleNamespace(name="SMS Messages", core_fields=["sender", "text"], timestamp_fields={"time": "s"})


def test_report_row_bookmark_keeps_a_copy_and_is_found_again(tmp_path):
    from artifact_db import write_artifact_results
    db, evidence, other = _case(tmp_path)
    with closing(db):
        row = dict(zip(("time", "sender", "text"), db.execute(
            'SELECT time, sender, text FROM artifact_sms WHERE rowid = 2').fetchone()))
        record = br.report_row_record("sms", MOD, row, rowid=2)
        assert (record["title"], record["record_time"], record["source_label"]) == (
            "Alice · see you", 1764708900.0, "SMS Messages")
        assert br.add(db, evidence, [record]) == 1
        assert br.add(db, evidence, [record]) == 0          # already in the group
        assert br.add(db, other, [record]) == 1             # another group: its own
        kept = br.load(db, evidence)
        assert kept[0]["data"] == row and kept[0]["locator"] == {"rowid": 2}
        # the report is run again with the rows in another order and a new column
        write_artifact_results(db, "sms", [
            {"time": "1764708900", "sender": "Alice", "text": "see you", "extra": "x"},
            {"time": "1764708837", "sender": "Bob’s iPhone", "text": "hello", "extra": "y"},
        ])
        assert br.find_report_row(db, "sms", kept[0]["data"]) == 1
        write_artifact_results(db, "sms", [{"time": "1", "sender": "Carol", "text": "new"}])
        assert br.find_report_row(db, "sms", kept[0]["data"]) is None   # gone: the copy remains
        assert br.find_report_row(db, "nonexistent", kept[0]["data"]) is None


def test_log_record_bookmark_and_counts(tmp_path):
    db, evidence, other = _case(tmp_path)
    with closing(db):
        rec = {"timestamp": "2024-08-01T23:20:52.745Z", "process": "/usr/libexec/sharingd", "pid": 94,
               "event_type": "Log", "message": "Sending to Bob’s iPhone\nmore", "evidence": "Special/1.tracev3",
               "source_path": "db/diagnostics/Special/1.tracev3"}
        log = br.log_record(rec)
        assert log["title"] == "sharingd: Sending to Bob’s iPhone"
        assert abs(log["record_time"] - 1722554452.745) < 0.001
        br.add(db, evidence, [log, br.report_row_record("sms", MOD, {"time": "1", "sender": "A", "text": "b"})])
        br.add(db, other, [log])
        assert br.counts(db) == {
            evidence: {"report_row": {"sms": ("SMS Messages", 1)}, "log_record": 1, "search_hit": 0},
            other: {"report_row": {}, "log_record": 1, "search_hit": 0},
        }
        assert [r["kind"] for r in br.load(db, evidence, kind="log_record")] == ["log_record"]
        br.remove(db, [r["id"] for r in br.load(db, evidence)])
        assert br.load(db, evidence) == []
        from db_utils import delete_bookmark_group
        delete_bookmark_group(db, other)                     # the group's records go with it
        assert db.execute("SELECT COUNT(*) FROM bookmark_records").fetchone()[0] == 0


def test_bookmarking_from_a_report_search_hit(tmp_path):
    import report_search
    from PySide6.QtWidgets import QApplication, QLabel, QWidget
    from bookmark_record_ui import RecordBookmarkMixin
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    db, evidence, _other = _case(tmp_path)
    db.close()
    hits = [h for h in report_search.search_reports(str(tmp_path), "ios", "bob") if "script" in h]
    records = report_search.report_row_records(str(tmp_path), "ios", hits)
    assert [(r["kind"], r["source"], r["data"]["sender"]) for r in records] == [("report_row", "sms", "Bob’s iPhone")]

    class Host(QWidget, RecordBookmarkMixin):
        pass
    host = Host()
    host._case_dir, host.search_status = str(tmp_path), QLabel()
    host._add_record_bookmarks(lambda: records, evidence, "Evidence")
    assert host.search_status.text() == "Bookmarked 1 row in “Evidence”."
    host._add_record_bookmarks(records, evidence, "Evidence")
    assert host.search_status.text() == "Bookmarked 0 rows in “Evidence” (1 already there)."
    from db_utils import _open_results_db
    with closing(_open_results_db(str(tmp_path))) as db2:
        assert [r["data"]["text"] for r in br.load(db2, evidence)] == ["hello"]


def test_search_hit_bookmark(tmp_path):
    db, evidence, _other = _case(tmp_path)
    with closing(db):
        hit = br.search_hit_record("bob", "Library/SMS/sms.db", "private/var/mobile/Library/SMS/sms.db",
                                   4096, "…from [bob] at…")
        assert hit["title"] == "sms.db · offset 4,096" and hit["locator"] == {"term": "bob"}
        same_place = br.search_hit_record("bo", "Library/SMS/sms.db", "private/var/mobile/Library/SMS/sms.db",
                                          4096, "…from [bob] at…")
        assert br.add(db, evidence, [hit, same_place]) == 1     # one place, one bookmark
        assert br.counts(db)[evidence]["search_hit"] == 1
        leveldb = br.search_hit_record("bob", "Library/x/IndexedDB", "", 12, "[bob]",
                                       leveldb_folder="Library/x/IndexedDB", leveldb_record_index=7)
        assert leveldb["title"] == "IndexedDB · record 7"
