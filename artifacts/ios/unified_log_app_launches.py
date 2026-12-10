"""App-open observations from the case's selected Unified Log records."""
from unified_log_case import matches_archive_entry, report_rows

name = "App Launches — Unified Logs"
category = "Device & App Info"
requires_report = "unified_log_important"
description = (
    "SpringBoard icon and app-open records, plus notification launch messages. "
    "A recorded request or launch does not establish that the examiner can "
    "attribute the action to a person."
)
app_path = "db/diagnostics"
files = {}
core_fields = ["timestamp", "observation", "app_bundle", "icon_location", "source_path"]
timestamp_fields = {"timestamp": "s"}
timeline_skip = {"timestamp": "An open request and an icon launch can describe the same app event"}
hidden_fields = ["log_record_id"]
unified_log_context = True
link_fields = ["source_path"]


def run(paths):
    return report_rows(paths, "app_launches")
