name = "Chrome Favicons"
app_group_label = "Chrome"
group_sort_key = 9
description = (
    "Every page_url -> icon mapping in Chrome's own Favicons database "
    "(app_chrome/Default/Favicons -- a separate SQLite store from "
    "History, not a table inside it), one row per (page_url, icon "
    "bitmap) pair: icon_mapping.page_url joined through favicons (the "
    "icon's own url + icon_type) to favicon_bitmaps (the actual PNG "
    "bytes, plus last_updated/last_requested). icon_type is decoded "
    "from Chromium's own bitmask (favicon_base::IconType): FAVICON, "
    "TOUCH_ICON, TOUCH_PRECOMPOSED_ICON, WEB_MANIFEST_ICON, or a "
    "'+'-joined combination when more than one bit is set. Each icon "
    "bitmap is written out as a real .png (see the Attachment column) "
    "so the actual icon can be viewed, not just its byte length. "
    "page_url is asked for directly, without going through History at "
    "all -- prompted by a direct question: 'are there not sometimes "
    "google search captured with this artifact.' Confirmed on this "
    "case's own real data: yes -- icon_mapping.page_url includes both "
    "of Joshua Hickman's documented real Google searches in full, "
    "e.g. 'https://www.google.com/search?q=mobile+phone+forensics&...' "
    "(Chrome fetches/associates the Google search-results page's own "
    "favicon the same as any other page). On THIS case specifically "
    "that is NOT new information -- both searches are already fully "
    "recoverable via the separate 'Chrome Web History'/'Chrome Search' "
    "reports, since nothing here was cleared; the history_coverage "
    "column says exactly that for both of them ('Chrome History'), "
    "confirmed by automatic cross-reference rather than a one-off manual "
    "check (see _history_coverage in run() below) -- so an examiner can "
    "filter this report straight to 'Not in History/UKM' for the actual "
    "additional-value rows, per direct follow-up request, rather than "
    "re-deriving that by hand against the other two reports every time. "
    "The reason to still extract this as its own artifact regardless of "
    "history_coverage's result is structural: Favicons is a genuinely "
    "separate SQLite file from History, so 'Clear Browsing Data' "
    "clearing one doesn't guarantee the other is cleared through the "
    "identical code path or on the identical schedule -- a "
    "well-established general rationale in mobile forensics for "
    "extracting Favicons alongside History, not something invented "
    "here. That specific persistence-after-clearing behavior has NOT "
    "been field-tested against real data in THIS project the way "
    "chrome_web_history.py's Segmentation Platform (UKM) claim was "
    "(see that report's own description for the tested GTLAB clear-"
    "history run) -- stated as the standing rationale for keeping this "
    "report, not as a verified-on-this-case finding. "
    "Real, observed oddity worth stating plainly rather than silently "
    "passing through: every single favicon_bitmaps row in this case's "
    "own real database has last_requested = 0 -- last_updated (when "
    "the icon was actually fetched from the network) is the only "
    "reliably-populated timestamp here; last_requested is shown "
    "anyway, but don't read a 0 there as 'never requested.'"
)
warning = (
    "page_url here is an ASSOCIATION, not proof the page was actually "
    "browsed by a human at that moment -- Chrome can fetch/refresh a "
    "favicon mapping as a side effect of prefetching, a redirect chain, "
    "or a background tab, not only a page the user consciously visited. "
    "history_coverage cross-references it against Chrome History/"
    "Segmentation Platform (UKM) automatically -- see that column before "
    "treating a page_url found ONLY here as confirmed user activity."
)
app_path = "data/data/com.android.chrome"
files = {
    "favicons_db": "app_chrome/Default/Favicons",
}
optional_files = {
    "favicons_journal": "app_chrome/Default/Favicons-journal",
    # Read here ONLY to populate history_coverage below (page_url present
    # elsewhere or not) -- this parser never re-reports a History/UKM row
    # itself, that's chrome_web_history.py's job. Both genuinely optional:
    # a case can have Favicons survive with History/UKM gone entirely
    # (exactly the scenario this report exists for -- see description
    # above), and history_coverage says so plainly rather than treating a
    # missing comparison file as "not found" (see _history_coverage).
    "history": "app_chrome/Default/History",
    "history_journal": "app_chrome/Default/History-journal",
    "ukm_db": "app_chrome/segmentation_platform/ukm_db",
    "ukm_db_wal": "app_chrome/segmentation_platform/ukm_db-wal",
}

timestamp_fields = {"last_updated": "webkit_us", "last_requested": "webkit_us"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'last_updated': {'meaning': 'Site icon fetched or refreshed (Favicons '
                                               'last_updated)',
                                    'event_name': 'Site icon fetched',
                                    'app_name': 'Chrome',
                                    'detail': ['page_url'],
                                    'caution': 'Chrome refreshes icons on its own; a time is a '
                                               'lead to a visit, not proof of one.'}}
timeline_skip = {'last_requested': 'last_requested is 0 on the tested databases; last_updated is '
                                   'the stamp used'}
# Which page, which icon, when it was last fetched, and whether it's
# ALREADY visible elsewhere -- the essentials; width/height/icon_url stay
# non-core (identify a specific bitmap variant, not needed for a first
# pass). history_coverage is core specifically so "filter to page_urls
# NOT already in History/UKM" (the whole point of adding it -- see its
# own comment in run() below) doesn't require digging through Columns
# first to find it.
core_fields = ["page_url", "icon_type_label", "last_updated", "history_coverage"]
media_fields = ["icon_image_path"]
# Linked Report: the icon as the embedded-media sweep shows it inside the
# Favicons database (favicon_bitmaps.image_data, rowid = bitmap id) — not
# icon_image_path, which is this parser's own decoded copy on disk.
link_fields = ["icon_link"]
hidden_fields = ["icon_link"]

record_source = {
    "label": "icon_mapping",
    "file_key": "favicons_db",
    "table": "icon_mapping",
    "rowid_fields": ["raw_mapping_id"],
}

_ICON_TYPE_BITS = [
    (1, "FAVICON"),
    (2, "TOUCH_ICON"),
    (4, "TOUCH_PRECOMPOSED_ICON"),
    (8, "WEB_MANIFEST_ICON"),
]


def _decode_icon_type(value) -> str:
    value = value or 0
    names = [name for bit, name in _ICON_TYPE_BITS if value & bit]
    return "+".join(names) if names else f"[unknown icon_type: {value}]"


def _history_coverage(page_url, history_urls, ukm_urls) -> str:
    """Whether *page_url* is ALSO visible via Chrome Web History/Chrome
    Search -- prompted directly: 'have a column ... not in history or
    searches ... filter the favicons for additional values.' Chrome
    Search's own rows are a subset of History's urls table (a keyword-
    search join or a "search?q=" URL match -- see chrome_search.py), so
    checking History's urls already covers "or searches" too; no separate
    search-specific check is needed. Three real outcomes, not two --
    "checked, not found" (the actual additional-value signal the examiner
    asked to filter for) is deliberately never conflated with "couldn't
    check" (History/UKM missing or unreadable), since a case where
    History/UKM is GONE and only Favicons survived is the single most
    forensically interesting state this report can be in, not a
    to-be-ignored gap."""
    in_history = history_urls is not None and page_url in history_urls
    in_ukm = ukm_urls is not None and page_url in ukm_urls
    if in_history and in_ukm:
        return "Chrome History + UKM"
    if in_history:
        return "Chrome History"
    if in_ukm:
        return "Segmentation Platform (UKM)"
    if history_urls is None and ukm_urls is None:
        return "History/UKM unavailable"
    return "Not in History/UKM"


sql_file = "favicons_db"
# One row per icon bitmap of each page's icon mapping. A mapping whose
# icon_id has no favicon_bitmaps row at all (bitmap since evicted, or never
# actually downloaded) is still listed, with no image: the page_url is
# real signal even with no image to show for it.
sql_query = """
    SELECT m.page_url AS page_url, f.url AS icon_url, NULL AS icon_type_label,
           b.width AS width, b.height AS height, b.last_updated AS last_updated,
           b.last_requested AS last_requested, NULL AS icon_image_path, NULL AS icon_link,
           NULL AS history_coverage, m.id AS raw_mapping_id,
           f.icon_type AS _icon_type, m.icon_id AS _icon_id, b.id AS _bitmap_id,
           b.image_data AS _image_data
    FROM icon_mapping m
    LEFT JOIN favicons f ON f.id = m.icon_id
    LEFT JOIN favicon_bitmaps b ON b.icon_id = m.icon_id
    ORDER BY m.rowid, b.rowid
"""
# Each bitmap saved as a file the report shows, and the File Browser link
# to the copy the embedded-media sweep extracts.
sql_blob_files = {"icon_image_path": ("_image_data", "icon_{_icon_id}_{_bitmap_id}.png")}
sql_media_links = {"icon_link": ("_image_data", "favicon_bitmaps", "image_data", "_bitmap_id")}


# Every URL Chrome History and Segmentation Platform (ukm_db) know, for
# history_coverage; None when the file is absent or cannot be read
# ("couldn't check", never "not found").
_HISTORY_URLS = {"sql_file": "history", "sql_query": "SELECT DISTINCT url FROM urls",
                 "sql_lookup": True, "sql_optional": True}
_UKM_URLS = {"sql_file": "ukm_db", "sql_query": "SELECT DISTINCT url FROM urls",
             "sql_lookup": True, "sql_optional": True}


def _url_set(paths, decl):
    from sql_recipe import sql_report_rows
    if not paths.get(decl["sql_file"]):
        return None
    rows = sql_report_rows(paths, decl, missing=None)
    return None if rows is None else {r["url"] for r in rows}


def run(paths):
    from sql_recipe import sql_report_rows, without_working_columns

    history_urls = _url_set(paths, _HISTORY_URLS)
    ukm_urls = _url_set(paths, _UKM_URLS)
    rows = sql_report_rows(paths, globals())
    for r in rows:
        r["icon_type_label"] = _decode_icon_type(r["_icon_type"])
        r["history_coverage"] = _history_coverage(r["page_url"], history_urls, ukm_urls)
    return without_working_columns(rows)
