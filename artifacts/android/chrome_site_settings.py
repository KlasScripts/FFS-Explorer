name = "Chrome Site Settings"
app_group_label = "Chrome"
group_sort_key = 16
description = (
    "Every per-origin entry across ALL of Chrome's content-setting "
    "categories (app_chrome/Default/Preferences, the big JSON file's "
    "own profile.content_settings.exceptions object) -- one row per "
    "(category, origin) pair, generically, rather than one hand-built "
    "schema per category: Chromium has ~60 possible categories "
    "(geolocation/notifications/camera/mic/popups/... -- see "
    "Chromium's own content_settings_pattern.cc) and adds more over "
    "time, so a fixed per-category column set would go stale; every "
    "category's own real setting payload is instead kept as a single "
    "JSON-text column (setting_json) rather than flattened. "
    "Real, verified on this project's own Android 14 JoshHickman case: "
    "only 8 of the ~60 possible categories are populated (most, "
    "including notifications/geolocation/camera/mic, are real checked-"
    "empty negatives, not a parsing gap). Of the populated ones, THREE "
    "are directly meaningful, not just Chrome-internal bookkeeping: "
    "site_engagement (a real usage score Chrome computed per origin "
    "from actual visits, e.g. wickr-guest-access-pro-prod..., "
    "www.google.com, www.mlb.com -- corroborates real use, not just a "
    "single page load), media_engagement (per-origin visit counts + "
    "whether media ever played, 11 real origins including "
    "cellebrite.com), and fedcm_idp_signin (confirms accounts.google.com "
    "was used as a federated sign-in identity provider -- direct, "
    "independent corroboration of Chrome Login Data's own federated "
    "Pinterest entry). The other five populated categories on this case "
    "(app_banner/client_hints/cookie_controls_metadata/formfill_metadata/"
    "http_allowed) are real but lower-value browser-internal state -- "
    "shown rather than hidden, since \"process everything\" was the "
    "direct instruction, but not claimed to be equally significant."
)
warning = (
    "The origin's OWN presence here reflects Chrome having recorded "
    "SOME interaction with it under this category -- not necessarily a "
    "full page the user consciously visited (media_engagement records a "
    "visit even with zero actual media playback; site_engagement scores "
    "accrue from background activity too, not only foreground taps). "
    "Cross-reference against Chrome Web History/Chrome Cache before "
    "treating an origin found ONLY here as confirmed user browsing."
)
app_path = "data/data/com.android.chrome"
files = {
    "preferences": "app_chrome/Default/Preferences",
}

timestamp_fields = {"last_modified": "webkit_us", "expiration": "webkit_us"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'last_modified': {'meaning': 'Site permission or setting changed (Preferences '
                                                'last_modified)',
                                     'event_name': 'Site setting changed',
                                     'app_name': 'Chrome',
                                     'detail': ['category', 'origin']}}
timeline_skip = {'expiration': 'when the setting expires (not an event)'}
core_fields = ["category", "origin", "last_modified"]

# A plain JSON file, not a SQLite table -- no per-row on-disk cell to jump
# to the way a SQL row has (every row here is one entry inside the SAME
# big Preferences file), so this uses the ui_path_field record_source
# shape (see artifacts/android/chrome_sessions.py, the first user of it)
# rather than table/rowid_fields: every row cites the whole file (offset
# 0, length = the real file's own size) -- selecting a row loads it into
# the Hex/Text preview panel, where the Text tab is the useful view (a
# JSON file's own bytes are already plain, readable text; Hex would just
# show illegible hex pairs for content that's human-readable as-is).
hidden_fields = ["raw_ui_path", "raw_offset", "raw_length"]
record_source = [
    {"label": "Preferences File", "ui_path_field": "raw_ui_path"},
]


def _clean_origin(key: str) -> str:
    """Chromium content-setting keys are "<primary_pattern>,<secondary_
    pattern>" -- secondary is almost always "*" (any embedding context);
    keep only the primary origin pattern, the meaningful part."""
    return key.split(",", 1)[0]


# Each content-setting exception: profile/content_settings/exceptions/
# <category>/<"primary,secondary" pattern>; times are WebKit microseconds
# in strings. The whole file is the row's Record hex span.
json_file = "preferences"
json_rows = "profile/content_settings/exceptions/*/*"
json_columns = {
    "category": "key(1)", "origin": "none()",
    "last_modified": "last_modified:int", "expiration": "expiration:int",
    "setting_json": "setting:json", "raw_key": "key(2)",
    "raw_ui_path": "path()", "raw_offset": "offset()", "raw_length": "size()",
}


def run(paths):
    from json_recipe import json_report_rows

    rows = json_report_rows(paths, globals())
    for row in rows:
        row["origin"] = _clean_origin(row["raw_key"])
    return rows
