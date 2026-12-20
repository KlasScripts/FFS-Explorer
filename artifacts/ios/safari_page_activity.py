"""Safari page records in the Biome App.Activity stream, matched to History.db."""
import logging
import re
from urllib.parse import unquote, urlsplit

from safari_shared import HISTORY_VISITS_QUERY
from segb_records import biome_report_rows, biome_segment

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
# What each time means on the Timeline (2026-12-19).
timeline_skip = {'nearest_visit': 'the History.db visit nearest this record, shown for comparison '
                                  '(that visit is in Safari History)'}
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

# The Biome recipe (segb_records.biome_report_rows) reads the stream, live
# and deleted (tombstone) segments, every record state, Safari's records only;
# the payload and the History.db match are worked out below.
biome_stream = "App.Activity"
biome_segments = ("local", "tombstone")
biome_records = ("Written", "Deleted", "Unknown")
biome_typedef = {key: {"type": "str", "name": ""} for key in ("1", "8", "14", "16", "17", "18")}
biome_columns = {"_bundle": "1", "_identifier": "8", "_payload": "14", "source_as_stored": "16"}
biome_where = {"_bundle": "com.apple.mobilesafari"}

_MATCH_WINDOW_S = 60
_PAYLOAD = re.compile(r"v1\.0/([^/]+)/t='(.*)'&url='(.*)'\Z", re.S)
_COCOA = 978307200
_LOG = logging.getLogger(__name__)


def segment_kind(path):
    """'local' or 'tombstone' for a segment file of the App.Activity stream, else None."""
    return biome_segment(path, (biome_stream,))


def parse_payload(payload):
    """(activity type, title, URL) from a 'v1.0/<type>/t=..&url=..' payload, else None."""
    m = _PAYLOAD.match(payload or "")
    if not m:
        return None
    return m.group(1), unquote(m.group(2)), unquote(m.group(3))


# Safari History.db's visits (safari_shared.HISTORY_VISITS_QUERY), to match
# each page activity to a visit; a History.db this cannot read is "not
# available" (the run log says why).
_HISTORY = {"sql_file": "history", "sql_query": HISTORY_VISITS_QUERY,
            "sql_lookup": True, "sql_optional": True}


def _history(paths):
    from sql_recipe import sql_report_rows
    if not paths.get("history"):
        return None
    visits = sql_report_rows(paths, _HISTORY, missing=None)
    if visits is None:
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
               history_match=(f"Visit {delta:+g} s" if abs(delta) <= _MATCH_WINDOW_S
                              else f"URL in History.db, nearest visit {delta:+g} s"))


def run(paths):
    rows = []
    for row in biome_report_rows(paths, globals()):
        parsed = parse_payload(row.pop("_payload"))
        identifier = row.pop("_identifier") or ""
        row.pop("_bundle")
        if parsed is None:
            continue
        activity_type, title, url = parsed
        profile, _, page_id = identifier.partition(".")
        row.update(title=title, url=url, host=urlsplit(url).hostname, activity_type=activity_type,
                   profile=profile or None, page_identifier=page_id or identifier or None)
        rows.append(row)
    by_url = _history(paths)
    for row in rows:
        _match(row, by_url)
    return rows
