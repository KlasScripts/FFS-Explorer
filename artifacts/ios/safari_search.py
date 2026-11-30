from urllib.parse import parse_qs, urlsplit

from safari_shared import HISTORY_FILES, HISTORY_TIME, history_visits

name = "Safari Search URLs"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 2
description = ("Google query text decoded from the q parameter of recognized /search URLs "
               "in Safari History.db. The original URL is retained. A search URL alone "
               "does not establish how its query was entered.")
app_path = "mobile/Library/Safari"
files = HISTORY_FILES
timestamp_fields = HISTORY_TIME
core_fields = ["visit_time", "search_term", "url"]
record_source = [
    {"label": "Visit", "file_key": "history", "table": "history_visits", "rowid_fields": ["visit_id"]},
    {"label": "History Item", "file_key": "history", "table": "history_items", "rowid_fields": ["history_item_id"]},
]


def google_search_term(url):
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


def run(paths):
    return [{"search_term": term, **visit}
            for visit in history_visits(paths["history"])
            if (term := google_search_term(visit["url"]))]
