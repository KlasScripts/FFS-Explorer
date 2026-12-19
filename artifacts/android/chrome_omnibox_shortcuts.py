name = "Chrome Omnibox Shortcuts"
app_group_label = "Chrome"
group_sort_key = 14
description = (
    "Chrome's omnibox 'shortcuts' learning store (app_chrome/Default/"
    "Shortcuts, the `omni_box_shortcuts` table): text is what the user "
    "typed, url/contents/description is what they picked in response, "
    "last_access_time/number_of_hits is when and how often. Same "
    "typed-navigation category as 'Chrome Typed URLs (Network Action "
    "Predictor)' but a separate table/file with its own retention -- "
    "worth checking independently, not assumed redundant. "
    "This project's own Android 14 JoshHickman case has 0 rows here "
    "(checked directly, a real empty table, not a query failure) -- "
    "unlike this group's other parsers, this one's extraction logic is "
    "only schema-verified, not yet exercised against a real populated "
    "row; state that plainly if reporting from this specific case."
)
app_path = "data/data/com.android.chrome"
files = {
    "shortcuts_db": "app_chrome/Default/Shortcuts",
}
optional_files = {
    "shortcuts_db_journal": "app_chrome/Default/Shortcuts-journal",
}

timestamp_fields = {"last_access_time": "webkit_us"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'last_access_time': {'meaning': 'Address-bar suggestion last chosen (Shortcuts '
                                                   'omni_box_shortcuts.last_access_time)',
                                        'event_name': 'Address-bar suggestion chosen',
                                        'app_name': 'Chrome',
                                        'detail': ['text', 'url']}}
core_fields = ["text", "url", "last_access_time", "number_of_hits"]

# The SQLite recipe (sql_recipe): the shared code runs this query.
sql_file = "shortcuts_db"
sql_table = "omni_box_shortcuts"
sql_query = """
    SELECT text, fill_into_edit, url, contents, description, keyword,
           last_access_time, number_of_hits, rowid AS raw_rowid, id
    FROM omni_box_shortcuts
"""
