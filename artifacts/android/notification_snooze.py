"""Snoozed notifications from notification_policy.xml.

ALEAPP's get_notificationHistory_snoozed reads the same file. Each child
of snoozed-notifications is one row. time is when the notification is due
to come back. key is the platform's own notification key.
"""

name = "Snoozed Notifications"
description = (
    "Notifications the user snoozed, from data/system/notification_policy.xml. "
    "The reminder time is when the phone was going to show the notification "
    "again. The key is the platform notification key, not a message id. "
    "A notification that was not snoozed is not in this file."
)
app_path = "data/system"
files = {
    "notification_policy": "notification_policy.xml",
}
timestamp_fields = {"reminder_time": "ms"}
# What each time means on the Timeline (2026-12-19).
timeline_skip = {'reminder_time': 'when a snoozed notification was due to come back (a set time, '
                                  'possibly in the future)'}
core_fields = ["reminder_time", "notification_key", "element"]
# Record hex: the snoozed notification's own element in the file.
record_source = [
    {"label": "Notification policy", "ui_path_field": "raw_ui_path"},
]
hidden_fields = ["raw_offset", "raw_length"]


# Each snoozed notification: a child element of snoozed-notifications, its
# time attribute the reminder time (Unix ms) and key the notification key.
xml_file = "notification_policy"
xml_rows = ".//snoozed-notifications/*"
xml_columns = {"reminder_time": "@time:int", "notification_key": "@key", "element": "tag()",
               "other_attributes": "other(@time,@key)"}
