"""App usage events from Android's usagestats store.

The files under data/system_ce/<user>/usagestats/ (and the older
data/system/usagestats/<user>/) are interval protobufs. Package and class
names are tokens. The names live in the mappings file beside them. A stored
time is an offset from the interval file's numeric name, which is the
interval start in milliseconds. The offset can be negative: AOSP's
UsageStatsProtoV2.writeOffsetTimestamp keeps events up to one hour before
the interval start (rollover), and its reader always adds the offset to
the start (beginTime + stored).

The same event is written into the daily file and again into the weekly,
monthly, and yearly files. This report keeps one row, from the finest
interval that has it.

NOTIFICATION_SEEN and NOTIFICATION_INTERRUPTION record that an app's
notification was shown. They carry the package and, when stored, the
channel id. They do not carry the notification title or text.

SHORTCUT_INVOCATION stores the shortcut id (proto field 7) and
LOCUS_ID_SET stores the locus id (field 13), both as tokens in that
package's mappings list. For a messaging app that id is the chat. On
Google Messages it is conversations._id, the id Recent Message
Notifications shows. A notification row stores no chat id.
"""

from usage_events import EVENT_TYPES
from protobuf_fields import fields as _pb_fields, fields_at as _pb_fields_at

name = "Usage Stats"
description = (
    "App usage events from system_ce and system usagestats: when an activity "
    "came forward, and when a notification was seen or interrupted. Package "
    "names are read from the mappings file. The same event is stored in the "
    "daily, weekly, monthly, and yearly files; one row is kept, from the "
    "finest of those. Notification rows name the app and channel, not the "
    "message. Conversation id is the shortcut id on a shortcut row and the "
    "locus id on a locus row, as stored. For Google Messages that is the "
    "conversation's id in bugle_db. A notification row has no conversation id. "
    "DEVICE_SHUTDOWN is not the moment the phone went off. On a linked lab "
    "phone (29 October 2026) it was logged about 12 minutes before a "
    "controlled shutdown. On the Galaxy A53 image it was logged at 16:43:34 "
    "on 22 December 2025 while Messages kept posting notifications in People "
    "until 16:44:24, and Usage Stats holds nothing in between. Events in "
    "the last minutes before a shutdown can be missing. Recent events are "
    "held in memory and written later, so the last minutes before seizure "
    "can also be missing on a phone that was not shut down cleanly."
)
device_wide = True
existence_check_paths = ("/usagestats/",)
timestamp_fields = {"event_time": "ms"}
timeline_fields = {
    "event_time": {
        "meaning": "App or notification event recorded by Android Usage Stats",
        "app": "package", "event": "event_type",
        "detail": ["class_name", "notification_channel", "conversation_id"],
        "caution": ("A clock change of more than 2 s moves every earlier Usage Stats "
                    "time by the same amount. DEVICE_SHUTDOWN is not the moment the "
                    "phone went off; the last minutes before a shutdown can be missing."),
        # Timeline: hidden unless "Background events" is ticked. App or system
        # bookkeeping, not a user action, per Android's UsageEvents.Event
        # (AOSP): an app posted an interrupting notification, the system moved
        # the app's standby bucket, a foreground service ran, day rollover and
        # flush markers, slice pins, a component used by the system.
        "background_events": [
            "NOTIFICATION_INTERRUPTION", "STANDBY_BUCKET_CHANGED",
            "FOREGROUND_SERVICE_START", "FOREGROUND_SERVICE_STOP",
            "CONTINUING_FOREGROUND_SERVICE", "ROLLOVER_FOREGROUND_SERVICE",
            "END_OF_DAY", "CONTINUE_PREVIOUS_DAY", "FLUSH_TO_DISK",
            "SLICE_PINNED", "SLICE_PINNED_PRIV", "APP_COMPONENT_USED",
        ],
    },
}
core_fields = [
    "event_time",
    "package",
    "event_type",
    "conversation_id",
    "class_name",
    "notification_channel",
    "interval",
]
record_source = [
    {"label": "Usage stats", "ui_path_field": "source_path"},
]
hidden_fields = ["raw_offset", "raw_length"]

_INTERVAL_RANK = {"daily": 0, "weekly": 1, "monthly": 2, "yearly": 3}


def _i64(value: int) -> int:
    if value >= 1 << 63:
        return value - (1 << 64)
    return value


def _store_root(ui: str) -> str:
    marker = "/usagestats/"
    if marker in ui:
        return ui.split(marker, 1)[0] + "/usagestats"
    if ui.rstrip("/").endswith("/usagestats"):
        return ui.rstrip("/")
    return ""


def _interval(ui: str, root: str) -> str:
    rest = ui[len(root):].strip("/")
    parts = rest.split("/")
    for part in parts[:-1]:
        if part in _INTERVAL_RANK:
            return part
    return ""


def _event_type(value: int) -> str:
    return EVENT_TYPES.get(value, str(value))


def _token_text(packages: dict[int, list[str]], package_token: int, string_token: int = 0) -> str:
    """Package name when string_token is 0. Later tokens are 1-based indexes."""
    strings = packages.get(package_token) or []
    if not strings:
        return ""
    if not string_token:
        return strings[0]
    index = string_token - 1
    if 0 <= index < len(strings):
        return strings[index]
    return ""


def _extra_text(packages: dict[int, list[str]], package_token: int, string_token: int) -> str:
    if not string_token:
        return ""
    return _token_text(packages, package_token, string_token)


def _mappings(data: bytes) -> dict[int, list[str]]:
    packages: dict[int, list[str]] = {}
    for field, value in _pb_fields(data, fixed=False):
        if field != 2 or not isinstance(value, bytes):
            continue
        token = None
        strings = []
        for sub, raw in _pb_fields(value, fixed=False):
            if sub == 1 and isinstance(raw, int):
                token = raw
            elif sub == 2 and isinstance(raw, bytes):
                strings.append(raw.decode("utf-8", "replace"))
        if token is not None:
            packages[token] = strings
    return packages


def _event_time(stored: int, interval_begin: int) -> int:
    """Interval start plus the stored offset, as AOSP reads it. A negative
    offset is an event shortly before the interval start."""
    return interval_begin + _i64(stored)


def _events_from_proto(data: bytes, interval_begin: int, packages: dict[int, list[str]]) -> list[dict]:
    rows = []
    for field, value, offset, length in _pb_fields_at(data):
        if field != 22 or not isinstance(value, bytes):
            continue
        event = {sub: raw for sub, raw in _pb_fields(value, fixed=False) if isinstance(raw, int)}
        if 3 not in event:
            continue
        package_token = event.get(1, 0)
        conversation = (_extra_text(packages, package_token, event.get(7, 0))
                        or _extra_text(packages, package_token, event.get(13, 0)))
        rows.append({
            "event_time": _event_time(event[3], interval_begin),
            "package": _token_text(packages, package_token),
            "event_type": _event_type(event.get(5, 0)),
            "conversation_id": conversation,
            "class_name": _extra_text(packages, package_token, event.get(2, 0)),
            "notification_channel": _extra_text(
                packages, package_token, event.get(9, 0)),
            "raw_offset": offset,
            "raw_length": length,
        })
    return rows


def _events_from_xml(raw: bytes, interval_begin: int) -> list[dict]:
    from xml_spans import parse_with_spans, span_fields

    root, spans = parse_with_spans(raw)
    rows = []
    for node in root.iter("event-log"):
        for event in list(node):
            stored = event.get("time")
            if stored is None:
                continue
            rows.append({
                "event_time": _event_time(int(stored), interval_begin),
                "package": event.get("package") or "",
                "event_type": _event_type(int(event.get("type") or 0)),
                "conversation_id": event.get("shortcutId") or "",
                "class_name": event.get("class") or "",
                "notification_channel": event.get("notificationChannel") or "",
                **span_fields(spans, event),
            })
    return rows


def _read_events(raw: bytes, interval_begin: int, packages: dict[int, list[str]]) -> list[dict]:
    if raw.startswith(b"<") or raw.startswith(b"ABX\x00"):
        return _events_from_xml(raw, interval_begin)
    return _events_from_proto(raw, interval_begin, packages)


def _user(root: str) -> str:
    parts = root.split("/")
    if "system_ce" in parts:
        index = parts.index("system_ce")
        if index + 1 < len(parts):
            return parts[index + 1]
    if parts[-1:] == ["usagestats"] and len(parts) >= 2 and parts[-2].isdigit():
        return parts[-2]
    return ""


# Every Usage Stats store (one per user): its interval files and mappings.
_FILES = r"/usagestats(/|$)"


def run(paths):
    from artifact_runner import log_note

    read = paths.get("_read_zip_bytes")
    names = paths.get("_zip_names") or []
    if read is None:
        return []

    from artifact_runner import archive_files

    grouped: dict[str, list[str]] = {}
    ui_by_name = {}
    for ui, name in archive_files(paths, _FILES):
        root = _store_root(ui)
        if not root:
            continue
        ui_by_name[name] = ui
        grouped.setdefault(root, []).append(name)

    best: dict[tuple, dict] = {}
    for root, members in grouped.items():
        packages: dict[int, list[str]] = {}
        for name in members:
            ui = ui_by_name[name]
            if ui.rsplit("/", 1)[-1] != "mappings":
                continue
            try:
                packages = _mappings(read(name))
            except Exception as exc:
                packages = {}
                log_note(f"{ui}: mappings file could not be read ({exc}); "
                         f"package names under {root} are blank")
            break
        user = _user(root)
        for name in members:
            ui = ui_by_name[name]
            file_name = ui.rstrip("/").rsplit("/", 1)[-1]
            if not file_name.isdigit():
                continue
            interval = _interval(ui, root)
            try:
                events = _read_events(read(name), int(file_name), packages)
            except Exception as exc:
                log_note(f"{ui}: not read ({exc}); its events are not in this report")
                continue
            rank = _INTERVAL_RANK.get(interval, 9)
            for event in events:
                row = {
                    **event,
                    "interval": interval,
                    "user": user,
                    "source_path": ui,
                }
                key = (
                    row["event_time"],
                    row["package"],
                    row["event_type"],
                    row["conversation_id"],
                    row["class_name"],
                    row["notification_channel"],
                    row["user"],
                )
                current = best.get(key)
                if current is None or rank < current["_rank"]:
                    row["_rank"] = rank
                    best[key] = row

    rows = list(best.values())
    for row in rows:
        row.pop("_rank", None)
    rows.sort(key=lambda row: (
        row["event_time"] if isinstance(row["event_time"], int) else 0,
        row["package"],
        row["event_type"],
    ))
    return rows
