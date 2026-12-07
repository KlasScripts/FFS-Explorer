"""Safari page records in the Biome App.Activity stream, matched to History.db."""
import io
import logging
import re
import sqlite3
import struct
from datetime import timezone
from urllib.parse import unquote, urlsplit

import blackboxprotobuf
from google.protobuf.message import DecodeError

from ccl_segb.ccl_segb import read_segb_stream
from ccl_segb.ccl_segb_common import EntryState
from safari_shared import history_visits

name = "Safari — Page Activity (Biome)"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 2
description = (
    "Safari page records (NSUserActivity web-browsing donations) in the Biome App.Activity "
    "stream: record time, page title and URL. Each row is matched by exact URL to the visits "
    "in the acquired Safari History.db. A record is not a visit count. On the iOS 18.0 CTF25 "
    "image, 4 of 6 records followed a History visit of the same URL by 4.1 to 5.6 seconds, 1 "
    "URL was not in History.db, and 1 URL got a second record a day after its only visit. "
    "Not tested on a controlled device: the iOS Simulator has no App.Activity stream."
)
app_path = "mobile/Library/Safari"
files = {}
optional_files = {"history": "History.db", "history_wal": "History.db-wal",
                  "history_shm": "History.db-shm"}
core_fields = ["record_time", "title", "url", "history_match", "nearest_visit",
               "page_identifier", "segment", "source_path"]
timestamp_fields = {"record_time": "s", "nearest_visit": "cocoa_s"}
timeline_fields = {
    "record_time": {
        "meaning": "Safari donated this page to the system (Biome App.Activity)",
        "event_name": "Safari page activity",
        "app_name": "Safari",
        "detail": ["title", "url"],
        "caution": "A page record, not a History visit; see History Match.",
    },
}
link_fields = ["source_path"]

STREAM = "App.Activity"
SAFARI = "com.apple.mobilesafari"
MATCH_WINDOW_S = 60
_FIELDS = {key: {"type": "str", "name": ""} for key in ("1", "8", "14", "16", "17", "18")}
_PAYLOAD = re.compile(r"v1\.0/([^/]+)/t='(.*)'&url='(.*)'\Z", re.S)
_ERRORS = (DecodeError, ValueError, TypeError, KeyError, IndexError, struct.error)
_COCOA = 978307200
_LOG = logging.getLogger(__name__)


def segment_kind(path):
    """'local' or 'tombstone' for a segment file of the App.Activity stream, else None."""
    parts = path.split("/")
    for i in range(len(parts) - 4):
        if (parts[i].lower() == "biome" and parts[i + 1] == "streams"
                and parts[i + 2] in {"public", "restricted"} and parts[i + 3] == STREAM
                and parts[i + 4] == "local"):
            rest = parts[i + 5:]
            if len(rest) == 1 and rest[0] and not rest[0].startswith("."):
                return "local"
            if len(rest) == 2 and rest[0] == "tombstone" and rest[1] and not rest[1].startswith("."):
                return "tombstone"
    return None


def matches_archive_entry(path):
    return segment_kind(path) is not None


def _text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else None


def parse_payload(payload):
    """(activity type, title, URL) from a 'v1.0/<type>/t=..&url=..' payload, else None."""
    m = _PAYLOAD.match(payload or "")
    if not m:
        return None
    return m.group(1), unquote(m.group(2)), unquote(m.group(3))


def _records(data, path, kind, adapter):
    version, records = read_segb_stream(io.BytesIO(data))
    for record in records:
        if not record.data or SAFARI.encode() not in record.data:
            continue
        try:
            fields, _ = blackboxprotobuf.decode_message(bytes(record.data), _FIELDS)
        except _ERRORS as error:
            _LOG.warning("Could not decode %s record at offset %s: %s", path, record.data_start_offset, error)
            continue
        if _text(fields.get("1")) != SAFARI:
            continue
        payload = _text(fields.get("14"))
        parsed = parse_payload(payload)
        if parsed is None:
            continue
        activity_type, title, url = parsed
        identifier = _text(fields.get("8")) or ""
        profile, _, page_id = identifier.partition(".")
        yield {
            "record_time": record.timestamp1.replace(tzinfo=timezone.utc).timestamp(),
            "title": title, "url": url, "host": urlsplit(url).hostname,
            "activity_type": activity_type,
            "profile": profile or None, "page_identifier": page_id or identifier or None,
            "source_as_stored": _text(fields.get("16")),
            "record_state": "Written" if record.state == EntryState.Written else record.state.name,
            "segment": kind,
            "source_path": adapter.ui_path_from_physical(path),
            "archive_entry": path, "offset": record.data_start_offset, "segb_version": version,
        }


def _history(path):
    if not path:
        return None
    try:
        visits = history_visits(path)
    except (sqlite3.Error, ValueError) as error:
        _LOG.warning("Could not read Safari History.db for matching: %s", error)
        return None
    by_url = {}
    for visit in visits:
        if visit["url"] and visit["visit_time"] is not None:
            by_url.setdefault(visit["url"], []).append(visit["visit_time"])
    return by_url


def _match(row, by_url):
    if by_url is None:
        row.update(history_match="History.db not available", nearest_visit=None, seconds_after_visit=None)
        return
    times = by_url.get(row["url"])
    if not times:
        row.update(history_match="URL not in History.db", nearest_visit=None, seconds_after_visit=None)
        return
    record_cocoa = row["record_time"] - _COCOA
    nearest = min(times, key=lambda t: abs(record_cocoa - t))
    delta = round(record_cocoa - nearest, 1)
    row.update(nearest_visit=nearest, seconds_after_visit=delta,
               history_match=(f"Visit {delta:+g} s" if abs(delta) <= MATCH_WINDOW_S
                              else f"URL in History.db, nearest visit {delta:+g} s"))


def run(paths):
    rows = []
    read = paths["_read_zip_bytes"]
    for path in paths["_zip_names"]:
        kind = segment_kind(path)
        if kind is None:
            continue
        data = read(path)
        if not data:
            continue
        try:
            rows.extend(_records(data, path, kind, paths["_adapter"]))
        except (OSError, OverflowError, ValueError, struct.error) as error:
            _LOG.warning("Could not read remaining SEGB records in %s: %s", path, error)
    by_url = _history(paths.get("history"))
    for row in rows:
        _match(row, by_url)
    return sorted(rows, key=lambda row: row["record_time"], reverse=True)
