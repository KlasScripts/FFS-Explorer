from contextlib import closing

from artifact_runner import open_db_readonly
from safari_shared import google_search_term, google_token_time

name = "Safari Favicons"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 6
description = (
    "Pages Safari looked up a site icon for, from Favicons.db in Safari's container. "
    "Two tables, kept apart in the Source column. page_url: a page and the icon it "
    "uses; Icon Saved is when that icon was saved, shared by every page using the "
    "same icon, so it is not the time of this page's visit (on the gtlab Simulator "
    "run a Google search made at 18:35 showed 16:17, when Google's icon was first "
    "saved). rejected_resources: a page whose icon lookup failed; Icon Rejected was "
    "within 5 s after the page's own visit in all three checks made (Simulator "
    "control visit, Josh Hickman iOS 17 AirTag and digitalcorpora.org). iLEAPP's "
    "Safari favicons report does not read rejected_resources. "
    "Deleting a page from Safari History did not remove it here (Simulator run, "
    "iOS 27.2): a URL in this report and not in History may have been deleted from "
    "History, or never stored there; this report cannot tell which. "
    "Search Term is decoded from a Google /search URL's q= value; the page URL "
    "alone does not say how the query was entered. Google Token Time is decoded "
    "from the URL's ei=/sei= token: when Google issued the page, approximate, "
    "not a time Safari stored."
)
app_bundle_id = "com.apple.mobilesafari"
files = {"favicons": "Library/Image Cache/Favicons/Favicons.db"}
timestamp_fields = {"icon_saved": "cocoa_s", "icon_rejected": "cocoa_s",
                    "google_token_time": "s"}
timeline_fields = {
    "icon_rejected": {
        "meaning": "Safari failed to get this page's icon (Favicons.db rejected_resources)",
        "event_name": "Icon lookup failed",
        "detail": ["page_url"],
        "caution": "Within 5 s after the page visit in three checks; not a stored visit time.",
    },
}
timeline_skip = {
    "icon_saved": "when the site's icon was saved, shared by every page using that icon; not this page's visit",
    "google_token_time": "decoded from Google's URL token, approximate; not stored by Safari",
}
core_fields = ["source", "page_url", "search_term", "icon_saved", "icon_rejected"]
hidden_fields = ["icon_uuid", "page_rowid", "rejected_rowid"]
record_source = [
    {"label": "page_url", "file_key": "favicons", "table": "page_url",
     "rowid_fields": ["page_rowid"], "source_match": ["page_url"]},
    {"label": "rejected_resources", "file_key": "favicons", "table": "rejected_resources",
     "rowid_fields": ["rejected_rowid"], "source_match": ["rejected_resources"]},
]


def _columns(db, table):
    return {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}


def run(paths):
    rows = []
    with closing(open_db_readonly(paths["favicons"])) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "page_url" in tables:
            has_icons = "icon_info" in tables and {"uuid", "url", "timestamp"} <= _columns(db, "icon_info")
            size = ("i.width, i.height" if has_icons and {"width", "height"} <= _columns(db, "icon_info")
                    else "NULL, NULL")
            query = (f"SELECT p.rowid, p.url, p.uuid, i.url, i.timestamp, {size}, "
                     "(SELECT COUNT(*) FROM page_url q WHERE q.uuid = p.uuid) "
                     "FROM page_url p LEFT JOIN icon_info i ON i.uuid = p.uuid ORDER BY p.rowid"
                     if has_icons else
                     "SELECT p.rowid, p.url, p.uuid, NULL, NULL, NULL, NULL, "
                     "(SELECT COUNT(*) FROM page_url q WHERE q.uuid = p.uuid) FROM page_url p ORDER BY p.rowid")
            for rowid, url, uuid, icon_url, saved, width, height, sharing in db.execute(query):
                rows.append({
                    "source": "page_url", "page_url": url, "search_term": google_search_term(url),
                    "icon_url": icon_url, "icon_saved": saved, "icon_rejected": None,
                    "pages_sharing_icon": sharing, "icon_width": width, "icon_height": height,
                    "google_token_time": google_token_time(url),
                    "icon_uuid": uuid, "page_rowid": rowid, "rejected_rowid": None,
                })
        if "rejected_resources" in tables:
            for rowid, url, icon_url, when in db.execute(
                    "SELECT rowid, page_url, icon_url, timestamp FROM rejected_resources ORDER BY rowid"):
                rows.append({
                    "source": "rejected_resources", "page_url": url, "search_term": google_search_term(url),
                    "icon_url": icon_url, "icon_saved": None, "icon_rejected": when,
                    "pages_sharing_icon": None, "icon_width": None, "icon_height": None,
                    "google_token_time": google_token_time(url),
                    "icon_uuid": None, "page_rowid": None, "rejected_rowid": rowid,
                })
    return rows
