

def _closed(value):
    """BrowserState last_viewed_time in Unix seconds. iOS 27.2 wrote Unix
    seconds (1796105346 = the close in the gtlab test); Josh Hickman iOS 17
    holds Cocoa seconds (742060073 = 2024-07-07 15:47:53, as iLEAPP reads it).
    Told apart by size: below 1.2e9 is Cocoa (dates up to 2039), else Unix."""
    if not isinstance(value, (int, float)) or value <= 0:
        return {"closed_time": None, "closed_time_raw": value, "closed_time_unit": None}
    if value < 1.2e9:
        return {"closed_time": value + 978307200, "closed_time_raw": value, "closed_time_unit": "Cocoa seconds (by size)"}
    return {"closed_time": value, "closed_time_raw": value, "closed_time_unit": "Unix seconds (by size)"}

name = "Safari Tabs"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 4
description = ("Tab URLs and stored indicators from SafariTabs.db and BrowserState.db. "
               "Rows from each store retain their source. Private is based on an explicit "
               "Browser State flag or the tab's stored group ancestry. A tab row does not "
               "establish every page visited within that tab. "
               "Tab State: a SafariTabs.db row is an open tab (its group says which: Local, "
               "Private, pinned). In a controlled test (gtlab Simulator, iOS 27.2, 2026-12-01) "
               "closing a tab removed its SafariTabs.db row and wrote the tab into "
               "BrowserState.db, whose last_viewed_time was the moment of closing (0.1 s after "
               "the Close tap; Unix seconds there, Cocoa seconds on iOS 17, told apart by size): so a BrowserState.db row is listed as a closed "
               "tab. Not checked on other iOS versions; on Josh Hickman iOS 17 the one "
               "BrowserState.db row was also not among the open tabs. "
               "The tabs' own LastVisitTime value is not shown: in the same tests it was not "
               "a visit time (Safari Tabs notes).")
app_path = "mobile/Library/Safari"
files = {}
optional_files = {"safari_tabs": "SafariTabs.db", "browser_state": "BrowserState.db"}
core_fields = ["source", "tab_state", "url", "title", "browsing_mode", "tab_group", "closed_time"]
timestamp_fields = {"closed_time": "s"}
timeline_fields = {
    "closed_time": {
        "meaning": "A Safari tab was closed (BrowserState.db last_viewed_time of a closed tab)",
        "app_name": "Safari", "event_name": "Tab closed",
        "detail": ["title", "url"],
        "caution": "Closing time in one iOS 27.2 test; not checked on other iOS versions.",
    },
}
record_source = [
    {"label": "Safari Tabs", "file_key": "safari_tabs", "table": "bookmarks", "rowid_fields": ["safari_tab_id"]},
    {"label": "Browser State", "file_key": "browser_state", "table": "tabs", "rowid_fields": ["browser_tab_id"]},
]


def _group_names(row, by_id):
    names, seen = [], {row["id"]}
    root_name = ""
    parent = row["parent"]
    while parent is not None and parent not in seen:
        seen.add(parent)
        ancestor = by_id.get(parent)
        if ancestor is None:
            break
        if ancestor["title"]:
            names.append(ancestor["title"])
        parent = ancestor["parent"]
        if parent is None and ancestor["type"] == 1 and not ancestor["url"]:
            root_name = (ancestor["title"] or "").casefold()
    return names, root_name


# SafariTabs.db: open tabs are bookmarks rows under their tab group folders.
_SAFARI_TABS = {"sql_file": "safari_tabs", "sql_lookup": True, "sql_query": """
    SELECT b.id AS id, b.parent AS parent, b.title AS title, b.url AS url, OPTIONAL(b.type) AS type,
           OPTIONAL(b.deleted) AS deleted, OPTIONAL(b.date_closed) AS date_closed,
           OPTIONAL(b.external_uuid) AS external_uuid
    FROM bookmarks b
"""}
# BrowserState.db: tabs written there on closing (iOS 27.2 test).
_BROWSER_STATE = {"sql_file": "browser_state", "sql_lookup": True, "sql_query": """
    SELECT t.id AS id, OPTIONAL(t.title) AS title, t.url AS url,
           OPTIONAL(t.private_browsing) AS private_browsing, OPTIONAL(t.uuid) AS uuid,
           OPTIONAL(t.last_viewed_time) AS last_viewed_time
    FROM tabs t
"""}


def run(paths):
    from sql_recipe import sql_report_rows

    result = []
    if paths.get("safari_tabs"):
        rows = sql_report_rows(paths, _SAFARI_TABS)
        by_id = {row["id"]: row for row in rows}
        for row in rows:
            if not row["url"] or row["deleted"]:
                continue
            groups, root_name = _group_names(row, by_id)
            result.append({
                "source": "SafariTabs.db", "url": row["url"], "title": row["title"],
                "browsing_mode": ("Private" if root_name in {"private", "privatepinned"}
                                  else "Normal" if root_name in {"local", "localprofile", "public", "pinned"}
                                  else "Unknown"),
                "tab_state": "Open (SafariTabs.db)", "closed_time": None, "closed_time_raw": None,
                "closed_time_unit": None,
                "tab_group": " / ".join(reversed(groups)), "stored_date_closed": row["date_closed"],
                "tab_uuid": row["external_uuid"], "safari_tab_id": row["id"], "browser_tab_id": None,
            })
    if paths.get("browser_state"):
        rows = sql_report_rows(paths, _BROWSER_STATE)
        for row in rows:
            result.append({
                "source": "BrowserState.db", "url": row["url"], "title": row["title"],
                "tab_state": "Closed (written to BrowserState.db on closing; iOS 27.2 test)",
                **_closed(row["last_viewed_time"]),
                "browsing_mode": {0: "Normal", 1: "Private"}.get(row["private_browsing"], "Unknown"),
                "tab_group": None, "stored_date_closed": None, "tab_uuid": row["uuid"],
                "safari_tab_id": None, "browser_tab_id": row["id"],
            })
    return result
