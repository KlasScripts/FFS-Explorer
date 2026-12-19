from safari_shared import plist_entries, plist_utc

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


def run(paths):
    return [{"search_time": plist_utc(entry.get("Date")), "search_term": entry.get("SearchString")}
            for entry in plist_entries(paths["preferences"], "RecentWebSearches")]
