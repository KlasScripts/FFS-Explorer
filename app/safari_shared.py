"""Shared readers for Safari's iOS artifact reports."""

from datetime import datetime, timezone
from pathlib import Path
import base64
import plistlib
from urllib.parse import parse_qs, urlsplit


HISTORY_FILES = {"history": "History.db"}
HISTORY_TIME = {"visit_time": "cocoa_s"}


# Safari History.db visits, each with its page's URL and the URLs of the
# visits it was redirected from and to (history_visits.redirect_source /
# redirect_destination name other visits). Columns an older History.db
# lacks are empty; id, history_item and visit_time, and history_items' id
# and url, must be there. Declared by Safari History, Safari Search and
# Safari Page Activity (sql_query = HISTORY_VISITS_QUERY).
HISTORY_VISITS_QUERY = """
    SELECT v.visit_time AS visit_time, i.url AS url, OPTIONAL(v.title) AS title,
           OPTIONAL(v.load_successful) AS load_successful,
           OPTIONAL(rsi.url) AS redirect_from_url, OPTIONAL(rdi.url) AS redirect_to_url,
           OPTIONAL(v.origin) AS origin, OPTIONAL(v.http_non_get) AS http_non_get,
           OPTIONAL(v.synthesized) AS synthesized, v.id AS visit_id, v.history_item AS history_item_id,
           OPTIONAL(v.redirect_source) AS redirect_source_id,
           OPTIONAL(v.redirect_destination) AS redirect_destination_id
    FROM history_visits v
    LEFT JOIN history_items i ON i.id = v.history_item
    LEFT JOIN {history_visits?} rs ON rs.id = v.redirect_source
    LEFT JOIN {history_items?} rsi ON rsi.id = rs.history_item
    LEFT JOIN {history_visits?} rd ON rd.id = v.redirect_destination
    LEFT JOIN {history_items?} rdi ON rdi.id = rd.history_item
    ORDER BY v.visit_time, v.id
"""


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
