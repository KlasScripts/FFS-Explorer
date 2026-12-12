"""Scoped observations for app-launch and URL-action artifact reports."""

import re


# The shared scan labels each record with the JSON rules in native/unified_log/rules/;
# every focused report owns one label prefix there. The report classifiers below
# decide what each labelled record actually establishes.
LABEL_PREFIXES = {
    "app_launches": "App launches: ",
    "link_opens": "URL opens: ",
}
ACTIVITY_FILTERS = {
    rule: f"""AND labels IS NOT NULL AND EXISTS (
        SELECT 1 FROM json_each(labels) WHERE substr(value, 1, {len(prefix)}) = '{prefix}'
    )"""
    for rule, prefix in LABEL_PREFIXES.items()
}


def airdrop_labels(labels):
    """The labels that came from airdrop.json, the only rules without a report prefix."""
    return [label for label in labels
            if not any(label.startswith(prefix) for prefix in LABEL_PREFIXES.values())]


AIRDROP_LABEL_FILTER = "".join(
    f" AND substr(value, 1, {len(prefix)}) != '{prefix}'" for prefix in LABEL_PREFIXES.values()
)

_SCENE_BUNDLE = re.compile(
    r"sceneID:([A-Za-z0-9_.-]+?)(?=-[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-"
    r"[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}|-default(?=[\s;\])]|$)|[\s;\])]|$)"
)
_ICON_TAP = re.compile(r"^Allowing tap for icon view '([A-Za-z0-9_.-]+)'")
_ICON_LAUNCH = re.compile(
    r"^Launching application ([A-Za-z0-9_.-]+) from icon (?:<[^>]*>|\S+), location: (\S+)"
)
_TRUSTED_OPEN = re.compile(r'^Received trusted open application request for "([A-Za-z0-9_.-]+)"')
# "Can execute transition request" repeats the same request just before it runs.
_OPEN_APPLICATION = re.compile(
    r"^Executing request: <SBMainWorkspaceTransitionRequest: [^;]*; "
    r"eventLabel: OpenApplication\(sceneID:[^)]*\)ForRequester\(([^)]*?)(?:\.(\d+))?\)"
)
_NOTIFICATION_CELL_TAP = re.compile(
    r"^(?:Notification cell tap performing default action|notification cell executing default action)",
    re.IGNORECASE,
)
_NOTIFICATION_LAUNCH = re.compile(
    r"^\[([A-Za-z0-9_.-]+)\] Launch application in foreground for notification response action (\S+)"
)
_NO_HANDLER = re.compile(
    r"^ERROR: There is no registered handler for URL scheme ([A-Za-z][A-Za-z0-9+.-]*)\.?$"
)
_URL_ACTION = re.compile(
    r"\b(Sending|Received) action\(s\) in (?:scene-create|update):[^\r\n]*\bUIOpenURLAction\b"
)


def _scene_bundle(message):
    match = _SCENE_BUNDLE.search(message)
    return match[1] if match else None


def _app_launch(row):
    message = row["message"]
    executable = (row["process"] or "").rsplit("/", 1)[-1].lower()
    if executable == "springboard":
        if match := _ICON_TAP.match(message):
            return dict(observation="SpringBoard allowed an icon tap", app_bundle=match[1])
        if match := _ICON_LAUNCH.match(message):
            return dict(observation="SpringBoard recorded a launch from an icon",
                        app_bundle=match[1], icon_location=match[2])
        if match := _TRUSTED_OPEN.match(message):
            return dict(observation="SpringBoard received an app open request", app_bundle=match[1])
        if match := _OPEN_APPLICATION.match(message):
            return dict(observation="SpringBoard executed an app open request",
                        app_bundle=_scene_bundle(message), requester=match[1],
                        requester_pid=int(match[2]) if match[2] else None)
        if _NOTIFICATION_CELL_TAP.match(message):
            return dict(observation="SpringBoard recorded a notification tap")
    if "com.apple.usernotifications" in (row["subsystem"] or "").lower() and "launch application" in message.lower():
        if match := _NOTIFICATION_LAUNCH.match(message):
            return dict(observation="App launched for a notification's response action", app_bundle=match[1],
                        notification_action=match[2])
        return dict(observation="UserNotifications logged an application launch message")
    return None


def _link_open(row):
    message = row["message"]
    if row["subsystem"] == "com.apple.launchservices" and row["category"] == "open":
        if match := _NO_HANDLER.fullmatch(message):
            return dict(observation="No registered handler for URL scheme", url_scheme=match[1])
    match = _URL_ACTION.search(message)
    app_bundle = _scene_bundle(message) if match else None
    if (match and app_bundle and row["subsystem"] == "com.apple.FrontBoard"
            and row["category"] == {"Sending": "Scene", "Received": "SceneClient"}[match[1]]):
        observation = {
            "Sending": "URL action sent to app scene",
            "Received": "URL action received by app scene",
        }[match[1]]
        return dict(observation=observation, app_bundle=app_bundle)
    if "openurlcontexts" in message.lower():
        return dict(observation="URL callback mentioned in log")
    if "uiopenurlaction" in message.lower():
        return dict(observation="URL action mentioned in log")
    return None


def activity_fields(rule, row):
    if not row["message"]:
        return None
    classifier = {"app_launches": _app_launch, "link_opens": _link_open}[rule]
    return classifier(row)
