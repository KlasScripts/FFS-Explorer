from safari_shared import HISTORY_FILES, HISTORY_TIME, HISTORY_VISITS_QUERY, google_search_term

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
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'visit_time': {'meaning': 'Visit to a search results page (Safari History.db '
                                             'history_visits.visit_time)',
                                  'event_name': 'Safari search page visited',
                                  'app_name': 'Safari',
                                  'detail': ['search_term', 'url']}}
core_fields = ["visit_time", "search_term", "url"]
record_source = [
    {"label": "Visit", "file_key": "history", "table": "history_visits", "rowid_fields": ["visit_id"]},
    {"label": "History Item", "file_key": "history", "table": "history_items", "rowid_fields": ["history_item_id"]},
]


# The visits with their URLs (safari_shared.HISTORY_VISITS_QUERY); run()
# keeps the Google searches.
sql_file = "history"
sql_query = HISTORY_VISITS_QUERY


def run(paths):
    from sql_recipe import sql_report_rows
    return [{"search_term": term, **visit}
            for visit in sql_report_rows(paths, globals())
            if (term := google_search_term(visit["url"]))]
