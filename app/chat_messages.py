"""chat_messages.py — a messaging report's chats as message lists.

load_chat_messages reads a chat_groups report (the parser's `chat_groups`
declaration) from caseresults.db, grouped exactly as the Chat Groups list
groups them, oldest message first. Used by the red flags (chat_flags) and
the chat views. Moved here unchanged from ai_summary.py when the local-AI
features (AI Summary, meaning check) were removed (owner, 2026-12-05).
Qt-free.
"""
import datetime
import os
import re
import sqlite3

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_JID_SUFFIX_RE = re.compile(r"^(.+?)\s+\([^()]*\)$")


def _to_epoch_seconds(value, unit_code):
    """Raw timestamp value + the unit_code convention (WRITING_ARTIFACT_PARSERS.md)
    -> Unix epoch seconds (float), or None if it is not a number."""
    try:
        secs = float(value)
    except (TypeError, ValueError):
        return None
    if unit_code == "ms":
        secs /= 1000
    elif unit_code == "cocoa_s":
        secs += 978307200
    elif unit_code == "cocoa_ns":
        secs = secs / 1e9 + 978307200
    elif unit_code == "webkit_us":
        secs = secs / 1e6 - 11644473600
    return secs


def _format_timestamp(value, unit_code):
    """One raw timestamp value -> "YYYY-MM-DD HH:MM:SS UTC". Always UTC,
    labelled. Returns the value unchanged if it doesn't convert cleanly."""
    secs = _to_epoch_seconds(value, unit_code)
    if secs is None:
        return value
    try:
        return datetime.datetime.fromtimestamp(secs, datetime.timezone.utc) \
            .strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        return value


def _short_speaker(value) -> str:
    """'Liz Dehner (19199282177@s.whatsapp.net)' -> 'Liz Dehner'."""
    s = str(value or "").strip()
    m = _JID_SUFFIX_RE.match(s)
    return m.group(1) if m else s


def load_chat_messages(case_dir: str, script_name: str, decl: dict, units: dict,
                       only_key=None) -> dict:
    """{chat_key: {'name', 'messages': [{'rowid', 'ts', 'time', 'speaker',
    'text', 'media'}]}} from the report table, grouped exactly as the
    Chat Groups list groups them (decl['key']), oldest message first.
    *only_key*: just that chat ("" = the rows with no chat key)."""
    import collections

    def _cols(v):
        return [v] if isinstance(v, str) else list(v or ())
    key_col = decl["key"]
    names = _cols(decl.get("name")) or [key_col]
    senders = _cols(decl.get("participants"))
    dir_col = decl.get("direction", "direction")
    sent = set(decl.get("sent", ("Sent", "Outgoing")))
    system = set(decl.get("system", ()))
    media_cols = _cols(decl.get("media"))
    prefixes = tuple(decl.get("media_prefixes", ()))
    msg_col = decl.get("message", "message")
    # The report's own label for a row (a call, a system line). Never part
    # of the text.
    event_col = decl.get("event", "event")
    time_col = decl.get("time")
    unit = units.get(time_col) if time_col else None
    path = os.path.join(case_dir, "caseresults.db")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        have = {r[1] for r in conn.execute(f'PRAGMA table_info("artifact_{script_name}")')}
        want = [c for c in dict.fromkeys([key_col, dir_col, msg_col, time_col, event_col,
                                          *names, *senders, *media_cols]) if c and c in have]
        where, args = "", ()
        if only_key is not None and key_col in have:
            where, args = ((f' WHERE "{key_col}" = ?', (only_key,)) if only_key != ""
                           else (f' WHERE ("{key_col}" IS NULL OR "{key_col}" = \'\')', ()))
        rows = conn.execute("SELECT rowid, " + ", ".join(f'"{c}"' for c in want)
                            + f' FROM "artifact_{script_name}"' + where, args).fetchall()
    finally:
        conn.close()
    at = {c: i + 1 for i, c in enumerate(want)}

    def get(r, c):
        return r[at[c]] if c in at else None
    chats: dict = {}
    for r in rows:
        key = get(r, key_col) or ""
        c = chats.setdefault(key, {"names": collections.Counter(), "messages": []})
        nm = next((get(r, n) for n in names if get(r, n)), None)
        if nm:
            c["names"][str(nm)] += 1
        direction = get(r, dir_col)
        if direction in sent:
            speaker = "Me"
        elif direction in system:
            speaker = "System"
        else:
            speaker = _short_speaker(next((get(r, s) for s in senders if get(r, s)), "")) \
                or "(unknown sender)"
        text = _CONTROL_CHARS_RE.sub("", str(get(r, msg_col) or ""))
        media = any(get(r, m) for m in media_cols) or (prefixes and text.startswith(prefixes))
        ts = _to_epoch_seconds(get(r, time_col), unit) if time_col else None
        c["messages"].append({"rowid": r[0], "ts": ts, "speaker": speaker, "text": text,
                              "event": str(get(r, event_col) or ""),
                              "media": bool(media),
                              "time": _format_timestamp(get(r, time_col), unit) if time_col else ""})
    out = {}
    for key, c in chats.items():
        msgs = sorted(c["messages"], key=lambda m: (m["ts"] is None, m["ts"] or 0, m["rowid"]))
        out[key] = {"name": c["names"].most_common(1)[0][0] if c["names"] else (key or "(no chat)"),
                    "messages": msgs}
    return out
