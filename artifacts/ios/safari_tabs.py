from safari_shared import sqlite_rows

name = "Safari Tabs"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 4
description = ("Tab URLs and stored indicators from SafariTabs.db and BrowserState.db. "
               "Rows from each store retain their source. Private is based on an explicit "
               "Browser State flag or the tab's stored group ancestry. A tab row does not "
               "establish every page visited within that tab.")
app_path = "mobile/Library/Safari"
files = {}
optional_files = {"safari_tabs": "SafariTabs.db", "browser_state": "BrowserState.db"}
core_fields = ["source", "url", "title", "browsing_mode", "tab_group"]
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


def run(paths):
    result = []
    if paths.get("safari_tabs"):
        rows = sqlite_rows(paths["safari_tabs"], "bookmarks",
                           ("id", "parent", "title", "url", "type", "deleted", "date_closed", "external_uuid"),
                           required=("id", "parent", "title", "url"))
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
                "tab_group": " / ".join(reversed(groups)), "stored_date_closed": row["date_closed"],
                "tab_uuid": row["external_uuid"], "safari_tab_id": row["id"], "browser_tab_id": None,
            })
    if paths.get("browser_state"):
        rows = sqlite_rows(paths["browser_state"], "tabs",
                           ("id", "title", "url", "private_browsing", "uuid"),
                           required=("id", "url"))
        for row in rows:
            result.append({
                "source": "BrowserState.db", "url": row["url"], "title": row["title"],
                "browsing_mode": {0: "Normal", 1: "Private"}.get(row["private_browsing"], "Unknown"),
                "tab_group": None, "stored_date_closed": None, "tab_uuid": row["uuid"],
                "safari_tab_id": None, "browser_tab_id": row["id"],
            })
    return result
