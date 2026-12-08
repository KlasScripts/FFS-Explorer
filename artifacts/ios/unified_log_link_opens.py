"""URL-action observations from the case's selected Unified Log records."""
from unified_log_case import matches_archive_entry, report_rows

name = "Link Opens — Unified Logs"
category = "Device & App Info"
requires_report = "unified_log_important"
description = (
    "URL actions sent to or received by app scenes, callback references, and "
    "unhandled URL schemes. The same records can arise from a command or service."
)
app_path = "db/diagnostics"
files = {}
core_fields = ["timestamp", "observation", "app_bundle", "url_scheme", "source_path"]
timestamp_fields = {"timestamp": "s"}
timeline_skip = {"timestamp": "System dispatch and app receipt can describe the same URL action"}
hidden_fields = ["log_record_id"]
unified_log_context = True
link_fields = ["source_path"]


def run(paths):
    return report_rows(paths, "link_opens")
