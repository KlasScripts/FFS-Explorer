"""Bookmarks that are not files: report rows and Unified Log records.

A file bookmark names a path (bookmark_entries). A report row has no lasting
id (its rowid changes when the report is run again) and a log record has
none at all, so each bookmark here keeps its own copy of the values
(`data`, JSON) with a fingerprint of them; a report row is found again in the
current report by its values (`find_report_row`). Stored in caseresults.db
`bookmark_records`, in the same groups as file bookmarks. Qt-free.

Kinds and where the bookmark tree lists them:
  report_row  ->  Artifacts ▸ <report>     source = report script name
  log_record  ->  Searches                 source = "unified_log"
  search_hit  ->  Searches                 source = "keyword" (a Keyword Search
                                           content hit: file, offset, context)
"""

import hashlib
import json
import sqlite3

REPORT_ROW = "report_row"
LOG_RECORD = "log_record"
SEARCH_HIT = "search_hit"
_LOG_FIELDS = ("timestamp", "timestamp_ms", "process", "pid", "event_type", "log_type",
               "subsystem", "category", "message", "evidence", "source_path", "capture")


def fingerprint(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()


def report_row_record(script, mod, values: dict, rowid=None) -> dict:
    """A bookmark for one report row (*values*: column -> stored text)."""
    from report_search import row_time
    values = {k: ("" if v is None else str(v)) for k, v in values.items()}
    core = [values.get(c) for c in (getattr(mod, "core_fields", None) or [])[:3]]
    title = " · ".join(v[:80] for v in core if v) or next((v[:80] for v in values.values() if v), "")
    return {"kind": REPORT_ROW, "source": script,
            "source_label": getattr(mod, "name", script) if mod else script,
            "record_time": row_time(mod, values) if mod else None,
            "title": title, "data": values, "locator": {"rowid": rowid}}


def log_record(record: dict) -> dict:
    """A bookmark for one Unified Log record (as the search returns it)."""
    from unified_log_search import record_utc_ms
    data = {k: record.get(k) for k in _LOG_FIELDS}
    ms = record_utc_ms(record)
    process = (record.get("process") or "").rsplit("/", 1)[-1]
    first = (record.get("message") or "").split("\n", 1)[0][:120]
    return {"kind": LOG_RECORD, "source": "unified_log", "source_label": "Unified Log",
            "record_time": ms / 1000 if ms is not None else None,
            "title": f"{process}: {first}" if process else first, "data": data,
            "locator": {"evidence": record.get("evidence"), "source_path": record.get("source_path")}}


def search_hit_record(term, path, physical, offset, context, stored_path=None, entry_path=None,
                      leveldb_folder=None, leveldb_record_index=None) -> dict:
    """A bookmark for one Keyword Search content hit: the file (*path* as
    the File Browser shows it, *physical* as stored in the archive), where
    in it, and the text around it as the search showed it. The term is kept
    beside it (locator), not in the fingerprint: the same place found by
    two terms is one bookmark."""
    data = {"path": path, "physical": physical, "offset": offset, "context": context,
            "stored_path": stored_path, "entry_path": entry_path,
            "leveldb_folder": leveldb_folder, "leveldb_record_index": leveldb_record_index}
    name = (path or physical or "").rstrip("/").rsplit("/", 1)[-1]
    where = f"record {leveldb_record_index}" if leveldb_folder else f"offset {offset:,}" if offset is not None else ""
    return {"kind": SEARCH_HIT, "source": "keyword", "source_label": "Keyword Search",
            "record_time": None, "title": f"{name} · {where}" if where else name,
            "data": data, "locator": {"term": term}}


def add(conn: sqlite3.Connection, group_id: int, records: list[dict]) -> int:
    """Add *records* to the group; one already there is left as it is.
    Returns how many were new."""
    before = conn.total_changes
    with conn:
        conn.executemany(
            """INSERT OR IGNORE INTO bookmark_records
               (group_id, kind, source, source_label, record_time, title, data, locator, fingerprint)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [(group_id, r["kind"], r["source"], r.get("source_label"), r.get("record_time"),
              r.get("title"), json.dumps(r["data"], ensure_ascii=False, default=str),
              json.dumps(r.get("locator") or {}, ensure_ascii=False), fingerprint(r["data"]))
             for r in records])
    return conn.total_changes - before


def remove(conn: sqlite3.Connection, ids: list[int]) -> None:
    with conn:
        conn.executemany("DELETE FROM bookmark_records WHERE id = ?", [(i,) for i in ids])


def load(conn: sqlite3.Connection, group_id: int, kind: str | None = None,
         source: str | None = None) -> list[dict]:
    """The group's record bookmarks (optionally one kind / source), oldest first."""
    sql = "SELECT * FROM bookmark_records WHERE group_id = ?"
    args = [group_id]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    if source:
        sql += " AND source = ?"
        args.append(source)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY id", args)]
    finally:
        conn.row_factory = None
    for r in rows:
        r["data"] = json.loads(r["data"])
        r["locator"] = json.loads(r["locator"] or "{}")
    return rows


def counts(conn: sqlite3.Connection) -> dict:
    """{group_id: {"report_row": {source: (label, n)}, "log_record": n, "search_hit": n}}"""
    out: dict = {}
    for group_id, kind, source, label, n in conn.execute(
            """SELECT group_id, kind, source, MAX(source_label), COUNT(*) FROM bookmark_records
               GROUP BY group_id, kind, source"""):
        group = out.setdefault(group_id, {REPORT_ROW: {}, LOG_RECORD: 0, SEARCH_HIT: 0})
        if kind == REPORT_ROW:
            group[REPORT_ROW][source] = (label or source, n)
        elif kind in (LOG_RECORD, SEARCH_HIT):
            group[kind] += n
    return out


def find_report_row(conn: sqlite3.Connection, script: str, values: dict):
    """The current rowid of the report row holding *values*, or None (the
    report was not run again, was run again without that row, or its columns
    changed so no stored column matches). Compared on the columns the report
    still has; a value is compared as the stored text."""
    table = f"artifact_{script}"
    try:
        columns = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
    except sqlite3.Error:
        return None
    shared = [c for c in columns if c in values]
    if not shared:
        return None
    where = " AND ".join(f'"{c}" = ?' for c in shared)
    row = conn.execute(f'SELECT rowid FROM "{table}" WHERE {where} LIMIT 1',
                       [values[c] for c in shared]).fetchone()
    return row[0] if row else None
