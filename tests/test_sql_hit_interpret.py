"""sql_hit_interpret: which record a search hit is in, many hits per file.

The databases are built here, so the right answer for each offset is known
before the code runs (not taken from the code's own output)."""
import os
import shutil
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

import sql_hit_interpret as shi  # noqa: E402


def _db(tmp_path):
    path = tmp_path / "chat.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE msg (_id INTEGER PRIMARY KEY, body TEXT)")
    for i in range(1, 41):
        con.execute("INSERT INTO msg VALUES (?, ?)", (i, f"message {i:03d} " + "x" * 60 + f" MARK{i:03d}"))
    con.commit()
    con.close()
    return path.read_bytes()


def _offset(raw, text):
    at = raw.find(text.encode())
    assert at >= 0, text
    return at


def test_hits_in_live_rows_name_the_table_and_rowid(tmp_path):
    raw = _db(tmp_path)
    offsets = [_offset(raw, f"MARK{i:03d}") for i in (3, 17, 40)]
    out = shi.interpret_offsets(raw, offsets)
    for i, off in zip((3, 17, 40), offsets):
        r = out[off]
        assert r["kind"] == "live" and r["table"] == "msg" and r["rowid"] == i
        assert r["row"]["body"].endswith(f"MARK{i:03d}")


def test_header_offset_is_not_a_row(tmp_path):
    raw = _db(tmp_path)
    assert shi.interpret_offsets(raw, [10])[10]["kind"] == "unresolved"


def test_not_a_database():
    assert shi.interpret_offsets(b"just text " * 100, [5])[5] == {"kind": "not_sqlite"}


def test_unreadable_file_is_an_error_for_every_hit():
    out = shi.interpret_offsets(None, [1, 2])
    assert all(v["kind"] == "error" for v in out.values()) and set(out) == {1, 2}


def test_each_result_is_reported_as_it_is_done_and_cancel_stops(tmp_path):
    raw = _db(tmp_path)
    offsets = [_offset(raw, f"MARK{i:03d}") for i in range(1, 11)]
    seen = []
    out = shi.interpret_offsets(raw, offsets, on_result=lambda o, r: seen.append(o),
                                cancel=lambda: len(seen) >= 4)
    assert seen == offsets[:4] and list(out) == offsets[:4]


class _FakeIndex:
    """A report that holds msg rowid 17 only."""

    def find(self, table, rowid):
        if (table, rowid) == ("msg", 17):
            return {"kind": "report", "script_name": "chat", "report_name": "Chat",
                    "row": {"body": "x"}, "report_rowid": 5}
        return None


def test_a_row_a_report_covers_is_named_as_that_report(tmp_path):
    raw = _db(tmp_path)
    a, b = _offset(raw, "MARK017"), _offset(raw, "MARK018")
    out = shi.interpret_offsets(raw, [a, b], report_index=_FakeIndex())
    assert out[a]["kind"] == "report" and out[a]["report_rowid"] == 5
    assert out[b]["kind"] == "live" and out[b]["rowid"] == 18


def test_wal_hit_is_read_against_the_base_database_and_never_a_report(tmp_path):
    path = tmp_path / "w.db"
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE msg (_id INTEGER PRIMARY KEY, body TEXT)")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("INSERT INTO msg VALUES (7, 'only in the wal WALMARK')")
    con.commit()
    base = path.read_bytes()
    wal = open(str(path) + "-wal", "rb").read()
    con.close()
    off = _offset(wal, "WALMARK")
    out = shi.interpret_offsets(wal, [off], read_base=lambda: base, is_wal_path=True,
                                report_index=_FakeIndex())
    r = out[off]
    assert r["kind"] == "wal_row" and r["table"] == "msg" and r["rowid"] == 7


def test_a_wal_with_no_base_is_not_interpreted(tmp_path):
    wal = b"\x37\x7f\x06\x82" + b"\x00" * 100
    assert shi.interpret_offsets(wal, [40], is_wal_path=False)[40]["kind"] == "not_sqlite"
