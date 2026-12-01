"""Shared readers for Safari's iOS artifact reports."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import base64
import plistlib
import sqlite3
from urllib.parse import parse_qs, urlsplit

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


def google_search_term(url):
    """The q= text of a Google /search URL on google.com or google.co.uk,
    else None. The query alone does not say how it was entered."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").removeprefix("www.")
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or parts.path != "/search":
        return None
    if host not in ("google.com", "google.co.uk"):
        return None
    terms = parse_qs(parts.query).get("q", ())
    return terms[0] if len(terms) == 1 else None


def google_token_time(url):
    """Unix seconds decoded from a Google URL's ei= or sei= token, else None.

    The token's first four bytes are a little-endian Unix time and the next
    varint its microseconds. It is the time Google issued the page, not a
    time Safari stored: on the gtlab Simulator run (2026-11-30) it was 0.1 s
    before Safari's visit time; on real iOS 16.5 images 13 s to 83 min
    earlier (safari_history.notes.md). Values outside 2009-2100 are refused."""
    if not url:
        return None
    try:
        query = parse_qs(urlsplit(url).query)
    except ValueError:
        return None
    for key in ("ei", "sei"):
        values = query.get(key, ())
        if len(values) != 1:
            continue
        token = values[0]
        try:
            raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        except (ValueError, TypeError):
            continue
        if len(raw) < 5:
            continue
        seconds = int.from_bytes(raw[:4], "little")
        micros, shift, i = 0, 0, 4
        while i < len(raw):
            micros |= (raw[i] & 0x7F) << shift
            if not raw[i] & 0x80:
                break
            shift += 7
            i += 1
        if micros >= 1_000_000 or not 1230768000 <= seconds <= 4102444800:
            continue
        return seconds + micros / 1_000_000
    return None
