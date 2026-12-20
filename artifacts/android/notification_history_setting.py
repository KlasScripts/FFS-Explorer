"""Whether notification history was switched on.

Reads notification_history_enabled from
data/system/users/0/settings_secure.xml. ALEAPP's
get_notificationHistory_status reads the same key: 1 is on, 0 is off.
This report also returns a row when the key is absent. An absent key is
not the same as off. Scoped to user 0, the same limit as Settings Secure.
"""

name = "Notification History Setting"
description = (
    "The notification_history_enabled value from user 0's settings_secure.xml. "
    "1 means notification history was on. 0 means it was off. A blank stored "
    "value means the key is not in the file, which is not proof that history "
    "was off. This does not contain notification text."
)
app_path = "data/system/users/0"
files = {
    "settings_secure": "settings_secure.xml",
}
core_fields = ["user", "stored_value", "status"]
# Record hex: the notification_history_enabled setting's own element.
record_source = [
    {"label": "Settings Secure", "ui_path_field": "raw_ui_path"},
]
hidden_fields = ["raw_offset", "raw_length"]


xml_file = "settings_secure"
xml_rows = ".//setting[@name='notification_history_enabled']"
xml_columns = {"stored_value": "@value"}


def run(paths):
    from xml_recipe import xml_report_rows

    found = xml_report_rows(paths, globals(), missing=None)
    if found is None:
        return []                       # the file does not parse: nothing is claimed
    if found:
        row = found[0]
        stored = row["stored_value"]
        status = {"1": "enabled", "0": "disabled"}.get(stored, "other")
    else:
        row = {"raw_ui_path": f"{paths['_app_base_ui_path']}/settings_secure.xml",
               "raw_offset": "", "raw_length": ""}
        stored, status = "", "not set"
    user = paths["_app_base_ui_path"].rstrip("/").rsplit("/", 1)[-1]
    return [{
        "user": user,
        "stored_value": stored,
        "status": status,
        "raw_ui_path": row["raw_ui_path"],
        "raw_offset": row["raw_offset"],
        "raw_length": row["raw_length"],
    }]
