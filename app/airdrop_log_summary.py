"""Plain-language AirDrop observations from scoped Unified Log records."""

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


def _starts_phrase(text, phrase):
    """True when *phrase* begins *text* and the next character is not a letter or digit."""
    if not text.startswith(phrase):
        return False
    rest = text[len(phrase):]
    return not rest or not rest[0].isalnum()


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


def summarize_airdrop(process, subsystem, category, message, labels):
    """Return a description and rule label when the evidence supports one."""
    if not message:
        return None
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
        # iPhone 12, iOS 18.4 (8 Dec 2026): these two lines distinguish a
        # finished upload from an ask that sent nothing. The labels name the
        # line. They are not the words accepted or declined, and END alone
        # is not proof that nothing was sent.
        visible = text.partition("\0")[0]
        if _starts_phrase(visible, "finished sending upload"):
            return "AirDrop logged that the upload finished", "Upload finished"
        if _starts_phrase(visible, "send statemachine end"):
            return "AirDrop send state machine ended", "Send ended"
        # iPhone 12, iOS 18.4: "Ask open/move END - accepted" closed a prompt
        # about where a received item goes. Each START was logged after that
        # item's Photos import, and five ENDs came within 15 ms of each
        # other, so it is not the decision to accept the transfer.
        if _starts_phrase(visible, "ask open/move end"):
            return ("AirDrop open/move prompt for a received item ended "
                    "(as logged; not the transfer decision)", "Open/move prompt ended")
        for prefixes, summary, label in _PREFIX_EVENTS:
            if text.startswith(prefixes):
                if text.startswith("transfer with id ") and " failed with reason " not in text:
                    continue
                return summary, label
    for label in labels:
        if label in _CONTEXT:
            return _CONTEXT[label], label
    return None
