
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
        "app_name": "Safari", "event_name": "Icon lookup failed",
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

# The SQLite recipe (sql_recipe): the shared code runs the first page_url
# query this Favicons.db has (icon_info, and its width/height, are not in
# every version; the run log says which ran), then rejected_resources;
# below, the Google search term and token time read from each page URL.
_PAGES = "(SELECT COUNT(*) FROM page_url q WHERE q.uuid = p.uuid) AS pages_sharing_icon"
_IDS = "p.uuid AS icon_uuid, p.rowid AS page_rowid, NULL AS rejected_rowid"
sql_file = "favicons"
sql_query = [
    f"""SELECT 'page_url' AS source, p.url AS page_url, NULL AS search_term, i.url AS icon_url,
               i.timestamp AS icon_saved, NULL AS icon_rejected, {_PAGES}, i.width AS icon_width,
               i.height AS icon_height, NULL AS google_token_time, {_IDS}
        FROM page_url p LEFT JOIN icon_info i ON i.uuid = p.uuid ORDER BY p.rowid""",
    f"""SELECT 'page_url' AS source, p.url AS page_url, NULL AS search_term, i.url AS icon_url,
               i.timestamp AS icon_saved, NULL AS icon_rejected, {_PAGES}, NULL AS icon_width,
               NULL AS icon_height, NULL AS google_token_time, {_IDS}
        FROM page_url p LEFT JOIN icon_info i ON i.uuid = p.uuid ORDER BY p.rowid""",
    f"""SELECT 'page_url' AS source, p.url AS page_url, NULL AS search_term, NULL AS icon_url,
               NULL AS icon_saved, NULL AS icon_rejected, {_PAGES}, NULL AS icon_width,
               NULL AS icon_height, NULL AS google_token_time, {_IDS}
        FROM page_url p ORDER BY p.rowid""",
]
_REJECTED = {"sql_file": "favicons", "sql_query": """
    SELECT 'rejected_resources' AS source, page_url, NULL AS search_term, icon_url,
           NULL AS icon_saved, timestamp AS icon_rejected, NULL AS pages_sharing_icon,
           NULL AS icon_width, NULL AS icon_height, NULL AS google_token_time,
           NULL AS icon_uuid, NULL AS page_rowid, rowid AS rejected_rowid
    FROM rejected_resources ORDER BY rowid
"""}


def run(paths):
    from sql_recipe import sql_report_rows

    rows = sql_report_rows(paths, globals()) + sql_report_rows(paths, _REJECTED)
    for r in rows:
        r["search_term"] = google_search_term(r["page_url"])
        r["google_token_time"] = google_token_time(r["page_url"])
    return rows
