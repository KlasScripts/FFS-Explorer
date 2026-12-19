"""Run Artifact Parsers on worker processes (F-165, 2026-12-19): how a run's
reports are put into jobs, and the merge of a worker's table into
caseresults.db.

Checked on real cases (scratch harness, both ways on the same case folder):
every report table and the attachment links were identical, one at a time
and on worker processes.
"""
import os
import sqlite3
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]

import artifact_categories  # noqa: E402
import parallel_reports  # noqa: E402
from artifact_db import merge_artifact_table, write_artifact_results  # noqa: E402


def _mod(**kw):
    return SimpleNamespace(**kw)


def test_reports_that_belong_together_share_a_job(monkeypatch):
    options = {"cache_media": {"shares_work": "cache"}, "cache_pages": {"shares_work": "cache"},
               "log": {"run": "first"}}
    monkeypatch.setattr(artifact_categories, "run_options",
                        lambda platform, name, mod=None: options.get(name, {}))
    items = [("log", _mod()), ("airdrop", _mod(requires_report="log")),
             ("chat", _mod()), ("chat_deleted", _mod(deleted_of="chat")),
             ("cache_media", _mod()), ("sms", _mod()), ("cache_pages", _mod())]
    jobs = parallel_reports.plan_jobs("ios", items, {"sms": 1, "chat": 9, "chat_deleted": 1,
                                                     "cache_media": 30, "cache_pages": 50})
    assert [job.names for job in jobs] == [
        ["log", "airdrop"],                      # first, in run order
        ["cache_media", "cache_pages"],          # then longest first (80 s)
        ["chat", "chat_deleted"],
        ["sms"],
    ]
    assert [job.first for job in jobs] == [True, False, False, False]


def test_a_job_never_run_before_starts_first(monkeypatch):
    monkeypatch.setattr(artifact_categories, "run_options", lambda *a, **k: {})
    items = [("a", _mod()), ("b", _mod()), ("new", _mod())]
    jobs = parallel_reports.plan_jobs("android", items, {"a": 5, "b": 20})
    assert [job.names for job in jobs] == [["new"], ["b"], ["a"]]


def test_shipped_config_keeps_shared_work_together():
    assert artifact_categories.run_options("android", "chrome_cache_pages") == {"shares_work": "chrome_cache"}
    assert artifact_categories.run_options("ios", "safari_cache_media") == {"shares_work": "safari_cache"}
    assert artifact_categories.run_options("ios", "unified_log_important") == {"run": "first"}
    deleted = _mod(deleted_table_of="unified_log_important")
    assert artifact_categories.run_options("ios", "x_deleted", deleted) == {"run": "first"}


def test_merge_replaces_the_table_and_removes_the_part(tmp_path):
    case = sqlite3.connect(tmp_path / "caseresults.db")
    write_artifact_results(case, "sms", [{"a": "old"}] * 5)
    part_path = str(tmp_path / "sms.sqlite")
    part = sqlite3.connect(part_path)
    write_artifact_results(part, "sms", [{"a": "1", "b": 0}, {"a": "’", "b": None}])
    part.close()
    assert merge_artifact_table(case, "sms", part_path) == 2
    assert case.execute('SELECT * FROM "artifact_sms" ORDER BY rowid').fetchall() == [("1", "0"), ("’", "")]
    assert not os.path.exists(part_path)
    assert case.execute("PRAGMA database_list").fetchall()[-1][1] == "main"   # detached


def test_merging_no_rows_removes_the_old_table(tmp_path):
    case = sqlite3.connect(tmp_path / "caseresults.db")
    write_artifact_results(case, "sms", [{"a": "old"}])
    part_path = str(tmp_path / "sms.sqlite")
    part = sqlite3.connect(part_path)
    write_artifact_results(part, "sms", [])
    part.close()
    assert merge_artifact_table(case, "sms", part_path) == 0
    assert case.execute("SELECT name FROM sqlite_master WHERE name='artifact_sms'").fetchone() is None


def test_last_durations_reads_complete_runs(tmp_path):
    conn = sqlite3.connect(tmp_path / "r.db")
    conn.execute("CREATE TABLE run_log (id INTEGER PRIMARY KEY, run_type TEXT, run_at TEXT, "
                 "completed_at TEXT, complete INTEGER)")
    conn.executemany("INSERT INTO run_log (run_type, run_at, completed_at, complete) VALUES (?,?,?,?)", [
        ("artifact_sms", "2026-12-19T10:00:00", "2026-12-19T10:00:12", 1),
        ("artifact_chat", "2026-12-19T10:00:00", None, 0),
        ("header_scan", "2026-12-19T10:00:00", "2026-12-19T10:05:00", 1)])
    got = parallel_reports.last_durations(conn)
    assert set(got) == {"sms"} and abs(got["sms"] - 12) < 0.01
