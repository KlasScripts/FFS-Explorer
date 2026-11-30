"""Shared readers for Safari's iOS artifact reports."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import plistlib
import sqlite3

from artifact_runner import open_db_readonly

HISTORY_FILES = {"history": "History.db"}
HISTORY_TIME = {"visit_time": "cocoa_s"}


def sqlite_rows(path, table, fields, *, required=(), where="", order=""):
    """Read named columns, retaining NULL for optional columns on older schemas."""
    with closing(open_db_readonly(path)) as db:
        columns = {r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}
        missing = set(required) - columns
        if missing:
            raise ValueError(f"{Path(path).name}: {table} missing {', '.join(sorted(missing))}")
        select = ", ".join(f'"{field}"' if field in columns else f'NULL AS "{field}"'
                           for field in fields)
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(f'SELECT {select} FROM "{table}" {where} {order}')]


def history_visits(path):
    fields = ("id", "history_item", "visit_time", "title", "load_successful",
              "redirect_source", "redirect_destination", "origin", "http_non_get", "synthesized")
    visits = sqlite_rows(path, "history_visits", fields,
                         required=("id", "history_item", "visit_time"), order="ORDER BY visit_time, id")
    items = sqlite_rows(path, "history_items", ("id", "url"), required=("id", "url"))
    urls = {item["id"]: item["url"] for item in items}
    visit_urls = {visit["id"]: urls.get(visit["history_item"]) for visit in visits}
    return [{
        "visit_time": visit["visit_time"], "url": visit_urls[visit["id"]],
        "title": visit["title"], "load_successful": visit["load_successful"],
        "redirect_from_url": visit_urls.get(visit["redirect_source"]),
        "redirect_to_url": visit_urls.get(visit["redirect_destination"]),
        "origin": visit["origin"], "http_non_get": visit["http_non_get"],
        "synthesized": visit["synthesized"], "visit_id": visit["id"],
        "history_item_id": visit["history_item"], "redirect_source_id": visit["redirect_source"],
        "redirect_destination_id": visit["redirect_destination"],
    } for visit in visits]


def plist_entries(path, key):
    with open(path, "rb") as stream:
        data = plistlib.load(stream)
    entries = data.get(key, [])
    if not isinstance(entries, list):
        raise ValueError(f"{Path(path).name}: {key} is not an array")
    return (entry for entry in entries if isinstance(entry, dict))


def plist_utc(value):
    if not isinstance(value, datetime):
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()
