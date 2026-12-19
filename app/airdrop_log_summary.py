"""Plain-language AirDrop observations from scoped Unified Log records."""

import json
import re


_MODE_CHANGE = re.compile(r"Discoverable mode changed (?:from .+? to |to )(.+?)(?:, posting notification)?", re.I)
_MODE_EXPIRED = re.compile(r"Everyone mode expired - setting to (.+)", re.I)
_SCAN_MODE = re.compile(r"Scanning mode(?: changed to| set to| is|:)?(?=\s|:|$)\s*:?\s*(.*)", re.I)
_MODES = {
    "everyone": "Everyone",
    "everyone for 10 minutes": "Everyone for 10 minutes",
    "contacts only": "Contacts Only",
    "contactsonly": "Contacts Only",
    "receiving off": "Receiving Off",
    "off": "Receiving Off",
}

_CONTEXT = {
    "AirDrop identifier": "AirDrop identifier recorded",
    "Sharing daemon state snapshot": "Sharing daemon state snapshot",
    "AirDrop scanning mode": "Log mentions AirDrop scanning mode",
    "AirDrop Share Sheet activity": "AirDrop Share Sheet activation logged",
}

# The iLEAPP AirDrop format list documents these sharingd message prefixes.
# A milestone describes only the action in its own message.
_PREFIX_EVENTS = (
    (("startsending", "send statemachine start "), "Outgoing AirDrop started", "Send started"),
    (("airdrop sending to ",), "AirDrop logged that it was sending to a peer", "Sending to peer"),
    (("new incoming transfer ", "incoming transfer "), "Incoming AirDrop request recorded", "Incoming request"),
    (("airdrop received upload request", "received upload request ", "receiving first upload request "),
     "AirDrop upload request received", "Upload request received"),
    (("sending upload request ",), "AirDrop upload request sent", "Upload request sent"),
    (("canceling send transfer ",), "Outgoing AirDrop cancellation recorded", "Send cancellation"),
    (("canceling receive transfer ",), "Incoming AirDrop cancellation recorded", "Receive cancellation"),
    (("receiver cancelled transfer ",), "AirDrop logged that the receiver cancelled", "Receiver cancelled"),
    (("send statemachine failed ", "transfer failed ", "transfer with id ", "transfer connection failed "),
     "AirDrop reported a transfer or connection failure", "Transfer failure"),
    (("opening urls:",), "AirDrop logged opening a received item", "Received item opened"),
)


_PEER_FIELDS = re.compile(
    r'^[ \t]*(ReceiverComputerName|SenderComputerName|ReceiverID|SenderID)[ \t]*='
    r'[ \t]*(?:"((?:[^"\\\r\n]|\\.)*)"|([^;\r\n]+?))[ \t]*;[ \t]*\r?$',
    re.M,
)
_OUTBOUND_PROPERTIES = re.compile(r'^startSending(?: to: "[^"\r\n]*")?, validated\b', re.I)
_INBOUND_PROPERTIES = re.compile(
    r'^(?:\[Transfer: [^\r\n\]]+\]: )?(?:New incoming transfer\b|Incoming transfer\b'
    r'|(?:AirDrop )?Received ASK request\b)',
    re.I,
)
_UNKNOWN_PEER = {"", "<private>", "<redacted>", "<null>", "(null)", "<missing message data>"}


def airdrop_peer(process, subsystem, category, message):
    """Return explicitly named remote fields from one scoped transfer record."""
    if ((process or "").rsplit("/", 1)[-1] != "sharingd"
            or subsystem != "com.apple.sharing"
            or not (category or "").casefold().startswith("airdrop")):
        return {}
    text = (message or "").partition("\0")[0]
    if _OUTBOUND_PROPERTIES.match(text):
        role = "Receiver"
    elif _INBOUND_PROPERTIES.match(text):
        role = "Sender"
    else:
        return {}
    fields = {}
    for key, quoted, bare in _PEER_FIELDS.findall(text):
        value = (quoted or bare).strip()
        if value.casefold() not in _UNKNOWN_PEER:
            fields.setdefault(key, set()).add(value)
    names = fields.get(role + "ComputerName", set())
    if len(names) != 1:
        return {}
    identifiers = fields.get(role + "ID", set())
    return {
        "peer_role": role,
        "peer_device_name": next(iter(names)),
        "peer_airdrop_id": next(iter(identifiers)) if len(identifiers) == 1 else None,
    }


# Lines an iOS 18.4 iPhone 12 saved to disk (FFS, owner's lab 2026-12-08),
# each checked against the owner's test sheet (2026-12-19). iOS 16.5 and 17.3
# test images held none of them.
_METRIC = re.compile(r"^MetricEvent '([^']+)' : (\{.*\})\s*$", re.S)
# discoverabilityLevel is this phone's AirDrop receiving mode at the time,
# not a choice of who to send to (lab brief F-198, rule 5).
_DISCOVERABILITY = {1: "Contacts Only", 2: "Everyone"}


def _metric(message):
    match = _METRIC.match(message)
    if not match:
        return None, None
    try:
        # the logged JSON ends with a comma before the closing brace
        return match[1], json.loads(re.sub(r",\s*}\s*$", "}", match[2]))
    except ValueError:
        return match[1], None


def _size(value):
    return f"{value:,} bytes" if isinstance(value, int) and value > 0 else None


def _ios18_transfer(executable, subsystem, message):
    """The iOS 18.4 transfer lines, or None."""
    if executable == "AirDropUI" and subsystem == "com.apple.sharing.airdropUI" \
            and message == "User declined AirDrop":
        return "Incoming AirDrop declined on this device (Decline tapped)", "Declined on this device"
    if executable != "sharingd" or subsystem != "com.apple.sharing":
        return None
    if message.startswith("SDAirDropSendService.transfers ADD"):
        return "Outgoing AirDrop transfer started", "Send started"
    if message.startswith("SDAirDropReceiveService.transfers ADD"):
        return "Incoming AirDrop transfer started", "Incoming request"
    if message.startswith("Ask request END - Accept"):
        return "Incoming AirDrop accepted on this device", "Accepted on this device"
    if message.startswith("Receive StateMachine PostAccept SKIPPED"):
        # Ends a declined request and one never answered alike; only a decline
        # also logs "User declined AirDrop" (lab brief rule 11; on the iPhone 12
        # a request at 12:46:55 ended so without it).
        return ("Incoming AirDrop not accepted. A Decline tap is a separate row when "
                "there was one; without it the request was not answered or ended another way",
                "Not accepted")
    name, data = _metric(message)
    if name is None:
        return None
    if data is None:
        return "AirDrop metric logged (content unreadable)", "Transfer metric"
    if name == "com.apple.sharing.airdrop.send-finish":
        sub, result = data.get("failureSubType"), data.get("result")
        details = [part for part in (_size(data.get("size")),
                                     f"transport {data['transport']}" if data.get("transport") else None,
                                     f"type {data['type']}" if data.get("type") else None) if part]
        tail = (" · " + " · ".join(details)) if details else ""
        if result == 0 and sub in (None, "none"):
            return f"Outgoing AirDrop completed{tail}", "Send completed"
        if sub == "receiverDeclined":
            # On the iPhone 12 a receiver that never answered was logged so too
            # (12:35:07, the sheet's "do not accept"), as well as real declines.
            return (f"Outgoing AirDrop not accepted: receiver declined or did not answer "
                    f"(both are logged as receiverDeclined){tail}", "Send not accepted")
        if sub == "cancelled":
            return f"Outgoing AirDrop cancelled (as logged){tail}", "Send cancelled"
        return (f"Outgoing AirDrop did not complete (failureSubType {sub}, result {result}){tail}",
                "Send failed")
    if name == "com.apple.sharing.AirDrop.TransferResult":
        direction = {1: "Outgoing", 0: "Incoming"}.get(data.get("sender"), "AirDrop")
        outcome = "completed" if data.get("success") is True else "did not complete"
        level = data.get("discoverabilityLevel")
        details = [part for part in (
            f"size bucket {data['totalBytesBucket']}" if data.get("totalBytesBucket") else None,
            f"this device's AirDrop mode: {_DISCOVERABILITY[level]}" if level in _DISCOVERABILITY
            else (f"discoverabilityLevel {level}" if level is not None else None),
            f"app as logged: {data['bundleID']}" if data.get("bundleID") else None) if part]
        tail = (" · " + " · ".join(details)) if details else ""
        label = "Send completed" if direction == "Outgoing" else "Receive completed"
        if outcome != "completed":
            label = "Send failed" if direction == "Outgoing" else "Receive failed"
        return f"{direction} AirDrop {outcome} (transfer result){tail}", label
    return f"AirDrop metric logged: {name}", "Transfer metric"


# Kind column (owner, 2026-12-19): Transfer rows say what was sent or
# received and what became of it; the rest is Background (scans, settings,
# snapshots, Share Sheet activity), kept, never hidden.
TRANSFER_LABELS = frozenset({
    "Send started", "Sending to peer", "Incoming request", "Upload request received",
    "Upload request sent", "Send cancellation", "Receive cancellation", "Receiver cancelled",
    "Transfer failure", "Received item opened", "Server transaction completed",
    "Server transaction ended", "Transfer accepted", "Transfer declined", "Peer details recorded",
    "Declined on this device", "Accepted on this device", "Not accepted", "Send completed",
    "Send not accepted", "Send cancelled", "Send failed", "Receive completed", "Receive failed",
    "Transfer metric",
})


def row_kind(rule_label):
    return "Transfer" if rule_label in TRANSFER_LABELS else "Background"


def summarize_airdrop(process, subsystem, category, message, labels):
    """Return a description and rule label when the evidence supports one."""
    if not message:
        return None
    if (event := _ios18_transfer((process or "").rsplit("/", 1)[-1], subsystem, message)) is not None:
        return event
    executable = (process or "").rsplit("/", 1)[-1]
    air_category = (category or "").casefold().startswith("airdrop")
    sharingd = executable == "sharingd"
    text = message.casefold()
    if subsystem == "com.apple.sharing":
        if air_category and (mode := _MODE_CHANGE.fullmatch(message)):
            value = mode[1].strip()
            shown = _MODES.get(value.casefold(), value)
            return f"AirDrop discoverability changed to {shown}", "Discoverability changed"
        if sharingd and category == "Daemon" and (mode := _MODE_EXPIRED.fullmatch(message)):
            value = mode[1].strip()
            shown = _MODES.get(value.casefold(), value)
            return f"AirDrop Everyone mode expired. New setting: {shown}", "Everyone mode expired"
        if air_category and executable == "AirDropUI" and text.startswith("accept transfer for transfer identifier: "):
            return "AirDrop acceptance recorded on this device", "Transfer accepted"
    # Some existing lifecycle rules allow an absent subsystem. Preserve
    # their scope, but only infer a milestone from sharingd's AirDrop category.
    if sharingd and air_category and subsystem in ("com.apple.sharing", None, ""):
        if scan := _SCAN_MODE.fullmatch(message.splitlines()[0]):
            mode = (scan[1] or "").strip()
            if not mode or mode.casefold() in {"<private>", "<redacted>"}:
                return "AirDrop scanning mode unavailable in log", "Scanning mode"
            return f"AirDrop scanning mode: {mode}", "Scanning mode"
        if text in {"started scanning for airdrop", "starting to scan for airdrop"}:
            return "Device logged starting an AirDrop scan", "Scan started"
        if match := re.fullmatch(r"AirDrop server transaction end \((-?\d+)\)", message, re.I):
            status = match[1]
            if status == "0":
                return "AirDrop server transaction completed (status 0)", "Server transaction completed"
            return f"AirDrop server transaction ended with status {status}", "Server transaction ended"
        if text.startswith("notifying ") and text.endswith(" was accepted") and " clients that transfer " in text:
            return "AirDrop logged that a transfer was accepted", "Transfer accepted"
        if text.startswith("notifying ") and text.endswith(" was declined") and " clients that transfer " in text:
            return "AirDrop logged that a transfer was declined", "Transfer declined"
        if text.startswith("[transfer: ") and "]: new incoming transfer " in text:
            return "Incoming AirDrop request recorded", "Incoming request"
        for prefixes, summary, label in _PREFIX_EVENTS:
            if text.startswith(prefixes):
                if text.startswith("transfer with id ") and " failed with reason " not in text:
                    continue
                return summary, label
    for label in labels:
        if label in _CONTEXT:
            return _CONTEXT[label], label
    return None
