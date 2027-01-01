"""Local App.InFocus events: the Biome recipe (segb_records.biome_report_rows)."""

name = "App Focus — Biome"
category = "Device & App Info"
description = (
    "Local Biome App.InFocus events. Foreground and Background describe changes "
    "in app focus. Unlabelled fields are shown as stored."
)
app_path = "mobile/Library/Biome"
files = {}
core_fields = ["start_time", "bundle_id", "action", "record_time", "record_state", "source_path"]
timestamp_fields = {"start_time": "cocoa_s", "record_time": "s"}
# What each time means on the Timeline (2026-12-19).
timeline_skip = {'record_time': 'when Biome wrote the record, not the app event (start_time is on '
                                'the Timeline)'}
timeline_fields = {
    "start_time": {
        "meaning": "Biome recorded a change in app focus",
        "app": "bundle_id", "event_name": "App focus",
        "detail": ["bundle_id", "action"],
    },
}
link_fields = ["source_path"]

# The Biome recipe: the shared code reads the stream (written and deleted
# records) and makes these columns from the built-in schema; record time,
# state, segment, file and offset come with every row.
biome_stream = "App.InFocus"
biome_records = ("Written", "Deleted")
biome_columns = {"start_time": "4", "bundle_id": "6", "action_code": "3",
                 "field_2": "2", "field_9": "9", "field_10": "10"}
biome_labels = {"action": ("action_code", {0: "Background", 1: "Foreground"})}
