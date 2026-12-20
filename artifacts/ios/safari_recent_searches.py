name = "Safari Recent Web Searches"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 3
description = ("Search strings and dates stored in the RecentWebSearches array of Safari's "
               "preferences. This list is separate from visits to search-result URLs.")
app_bundle_id = "com.apple.mobilesafari"
files = {"preferences": "Library/Preferences/com.apple.mobilesafari.plist"}
timestamp_fields = {"search_time": "s"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'search_time': {'meaning': 'Safari recent search saved (RecentWebSearches Date)',
                                   'event_name': 'Safari search',
                                   'app_name': 'Safari',
                                   'detail': ['search_term']}}
core_fields = ["search_time", "search_term"]


# Each entry of the RecentWebSearches array: its Date and SearchString.
plist_file = "preferences"
plist_rows = "RecentWebSearches"
plist_columns = {"search_time": "Date:date", "search_term": "SearchString"}
