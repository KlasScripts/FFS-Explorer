name = "WhatsApp Messages (iOS)"
description = ("Messages from WhatsApp's local iOS store (ChatStorage.sqlite, "
              "a Core Data database — a different schema from the Android "
              "parser's msgstore.db, same app), table ZWAMESSAGE joined to "
              "ZWACHATSESSION for the conversation and ZWAGROUPMEMBER for "
              "the specific sender within a group chat. Live rows only: "
              "deleted and changed records are in \"WhatsApp — Deleted & "
              "Changed Records (iOS)\" (2026-11-21). A deletion is visible "
              "here without recovery, though: on the extraction this was "
              "built against, ZWAMESSAGE's Z_PK sequence has a gap of exactly "
              "one row (174, between live rows 173 and 175) whose timing "
              "matches the documented receive-then-delete window, the same "
              "signature used to confirm a deletion on Burner (Android). "
              "Message text for a handful of early "
              "rows (message types 5/6/10, all from the app's install/"
              "setup period with no ZTEXT at all) could not be identified "
              "against any documented WhatsApp Core Data enum and are "
              "surfaced generically rather than guessed; likewise type 59, "
              "which in this dataset appears immediately adjacent to every "
              "audio/video call mentioned in ground truth (a strong "
              "pattern) but isn't independently confirmed the way Apple's "
              "own documented iMessage reaction-type enum was for the SMS "
              "report."
              " Chat members (Chat Groups summary only, hidden in this report; 2026-10-24): everyone in each conversation, from ZWAGROUPMEMBER (\"(inactive)\" = ZISACTIVE 0); the owner's JID from incoming messages' ZTOJID. This is membership as at extraction, not at the time of any message, so no message row claims who received it."
              " Validation of the deletion / disappearing-messages fields (2026-10-24): [PUBLISHED + VERIFIED] chat_sort (ZSORT) is the message's position in its chat; a missing number means a message removed on this device with no placeholder (Belkasoft; matches the documented 'delete for me' on the IOS17 test image exactly). [PUBLISHED + OBSERVED] chat_issued (ZWACHATSESSION.ZMESSAGECOUNTER) is the number of messages ever numbered in the chat (Belkasoft: 'the number of messages exchanged'); it was not reduced by the IOS17 deletion. Behaviour after 'Clear chat' is NOT tested. [PUBLISHED + OBSERVED] disappears_at (ZWAMESSAGE.ZMESSAGEERRORSTATUS) is the message's expiry time when disappearing messages applied (Heath et al. 2023, Forensic Science International: Digital Investigation 46, Fig. 5; on CTF23 every message after the setting change expires exactly 90 days after it was sent). [COMMUNITY TOOL + OBSERVED] message type 14 is a 'deleted for everyone' placeholder (WhatsApp-Chat-Exporter; one CTF23 example followed by 'Sorry wrong pic'). [OBSERVED ONLY — NOT PUBLISHED] message type 28 is a disappearing-messages setting change, ZISFROMME on it says who made it, and field 36 of its media item's ZMETADATA is the timer in seconds: seen twice on CTF23 (90 days by the owner, 7 days by the contact), consistent with the expiry times and with the contact's later messages having expired before acquisition; no paper, blog, iLEAPP or ALEAPP decodes it, and a 'turned off' event has not been seen. In the Chat Groups summary, 'Missing Consistent With Timer' is certain for gaps (the surviving message after a gap bounds when the missing ones were sent) but only 'consistent with' for messages missing at the end, whose send time is unknown; 'Missing Not Explained' means no timer applied, i.e. removed on this device by other means.")
# WhatsApp's own container (Containers/Data/Application/<GUID>/…) does not
# hold ChatStorage.sqlite — it lives in the app's SHARED container instead
# (confirmed against a real extraction's guid_to_bundle map). This exact
# string is WhatsApp's App Group identifier, not its bundle id (that's
# net.whatsapp.WhatsApp, a different string) — see artifact_runner.py's
# docstring for how this gets resolved to this device's actual GUID.
app_group = "group.net.whatsapp.WhatsApp.shared"
files = {
    "chatstorage": "ChatStorage.sqlite",
}
optional_files = {
    "chatstorage_wal": "ChatStorage.sqlite-wal",
    "chatstorage_shm": "ChatStorage.sqlite-shm",
}

# Lets the Artifact Viewer's Hex-panel "Record" mode jump straight to the
# on-disk cell(s) a row was actually built from — a joined report like
# this one has more than one, so record_source is a LIST: this row's own
# ZWAMESSAGE cell, PLUS the three tables it LEFT JOINed in (chat session,
# group member, media item), each independently resolvable since a
# LEFT JOIN with no match just leaves that entry's rowid None/unresolvable
# (locate_live_row already handles a not-found rowid gracefully). All four
# share one file ("chatstorage" — everything here lives in the single
# ChatStorage.sqlite, unlike e.g. Android WhatsApp's separate msgstore.db/
# wa.db). "table_field" reads the source table's name from an OUTPUT field
# on the row (used for the main entry, matching both live and
# recoverable_tables-carved rows via "source_table"/"raw_rowid" — see
# below); a joined entry's table never varies per row, so it's given as a
# literal "table" string instead, needing no row lookup. "rowid_fields"
# are tried in order.
record_source = [
    {
        "label":        "Message",
        "file_key":     "chatstorage",
        "table_field":  "source_table",
        "rowid_fields": ["raw_message_id", "raw_rowid"],
    },
    {
        "label":        "Chat Session",
        "file_key":     "chatstorage",
        "table":        "ZWACHATSESSION",
        "rowid_fields": ["raw_chat_id"],
    },
    {
        "label":        "Group Member",
        "file_key":     "chatstorage",
        "table":        "ZWAGROUPMEMBER",
        "rowid_fields": ["raw_group_member_id"],
    },
    {
        "label":        "Media Item",
        "file_key":     "chatstorage",
        "table":        "ZWAMEDIAITEM",
        "rowid_fields": ["raw_media_item_id"],
    },
]

# raw_chat_id/raw_group_member_id/raw_media_item_id exist ONLY to feed
# record_source above — pure plumbing, never useful as report content (an
# examiner already sees the resolved conversation/sender/attachment
# columns) — so they're kept out of the Report table. raw_message_id and
# source_table stay visible: raw_message_id is the row's OWN id, not a
# joined table's, and source_table is a citation label, not a raw key.
hidden_fields = ["chat_members", "raw_chat_id", "raw_group_member_id", "raw_media_item_id", "thumbnail_link",
                 "chat_sort", "chat_issued"]
# Linked Report: the media file, and its separate .thumb file when the row
# also has a full-size file (ZXMPPTHUMBPATH; all 12 on IOS17 and 7 on CTF23
# exist in the archive, 2026-10-23).
link_fields = ["attachment_path", "thumbnail_link"]


# Raw values (never a formatted string) so the Report table can display
# them per the case's timestamp-display setting. "timestamp" is
# ZWAMESSAGE.ZMESSAGEDATE.
# Core Data TIMESTAMP columns are Cocoa/Mac epoch SECONDS (not iOS SMS's
# nanosecond variant — that's message.date specifically, not a general
# Core Data convention).
timestamp_fields = {"timestamp": "cocoa_s", "disappears_at": "cocoa_s"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'timestamp': {'meaning': 'Message time (WhatsApp ZWAMESSAGE.ZMESSAGEDATE)',
                                 'event': 'direction',
                                 'app_name': 'WhatsApp',
                                 'detail': ['conversation', 'sender', 'message', 'event'],
                                 'caution': 'For a received message, whether this is when it was '
                                            'sent or when it arrived is not established here.'}}
timeline_skip = {'disappears_at': 'when a disappearing message was due to vanish (a set expiry, '
                                  'not an event)'}

# "attachment_path" holds an archive ui_path (never a filesystem path) to
# the message's media file, painted as a thumbnail in the Report table and
# opened full-size/played on double-click — see app/artifact_media.py.
# ZWAMEDIAITEM.ZMEDIALOCALPATH is stored relative to a "Message/" folder
# under the App Group container, NOT directly under the container root —
# confirmed against a real extraction: ZMEDIALOCALPATH
# 'Media/<jid>/a/9/<uuid>.jpg' only resolves once "Message/" is prepended
# to the App Group base (mobile/Containers/Shared/AppGroup/<GUID>/Message/
# Media/<jid>/a/9/<uuid>.jpg — the bare .../AppGroup/<GUID>/Media/... path
# does not exist). A second, differently-sized copy of the same asset also
# exists under the app's own Data/Application container
# (Library/Caches/ChatMedia/<jid>/<uuid>.jpg, no jid subdirectory sharding)
# — not used here since that container isn't one this parser resolves, and
# ZWAMEDIAITEM.ZFILESIZE matches the App Group copy, not the cache copy.
media_fields = ["attachment_path"]

# WhatsApp's own message-type enum (ZWAMESSAGE.ZMESSAGETYPE). Only 0 and 1
# are asserted with confidence (0 = every row with ZTEXT populated and
# nothing else does; 1 = every row that also has a picture-send ground-
# truth action nearby, e.g. rows immediately following a "Sent/Received
# picture" GTD action). The rest are NOT a documented/verified enum —
# labeled generically rather than guessed, per this project's convention
# of not asserting false precision (contrast with iOS SMS's reaction-type
# table, drawn from Apple's own documented enum).
_MESSAGE_TYPE_LABELS = {
    1: "Media attachment — no caption text stored in this table",
    14: "Deleted for everyone — content not kept",
    59: "System event, type 59 — in this dataset always immediately "
        "adjacent to a call mentioned in ground truth, but not "
        "independently confirmed against a documented enum",
}


# Artifact Viewer "Chat Groups": one entry per conversation, and a summary
# table of them (see ArtifactViewerMixin._art_chat_groups).
chat_groups = {"key": "raw_chat_id", "name": ["conversation"], "sent": ["Sent"], "system": ["System"], "media": ["attachment_path"], "time": "timestamp", "participants": ["sender"], "members": "chat_members", "deleted": {"recovered": ["True"], "deleted_for_everyone": "*"}, "type": "chat_type",
               # deletion / disappearing-messages activity (see description: Validation)
               "sort": "chat_sort", "issued": "chat_issued", "expires": "disappears_at",
               "setting": "disappearing_setting", "deleted_for_everyone": "deleted_for_everyone"}


def _duration_label(seconds):
    if not seconds:
        return "Off"
    for n, unit in ((86400, "day"), (3600, "hour")):
        if seconds % n == 0:
            k = seconds // n
            return f"{k} {unit}{'s' if k != 1 else ''}"
    return f"{seconds} seconds"


def _metadata_field(blob, field):
    """Varint *field* from a ZMETADATA protobuf blob, or None."""
    if not isinstance(blob, (bytes, bytearray)):
        return None
    pos, end = 0, len(blob)

    def varint(p):
        v, shift = 0, 0
        while p < end:
            b = blob[p]; p += 1
            v |= (b & 0x7F) << shift
            if not b & 0x80:
                return v, p
            shift += 7
        raise ValueError
    try:
        while pos < end:
            tag, pos = varint(pos)
            num, wire = tag >> 3, tag & 7
            if wire == 0:
                v, pos = varint(pos)
                if num == field:
                    return v
            elif wire == 2:
                n, pos = varint(pos)
                pos += n
            elif wire == 1:
                pos += 8
            elif wire == 5:
                pos += 4
            else:
                return None
    except (ValueError, IndexError):
        return None
    return None

# Who a message went to, from ChatStorage itself (2026-10-24):
# - the device owner's own JID: the ZTOJID of incoming 1:1 messages
#   (most common value; 19195794674 on IOS17, 12065937224 on CTF23);
# - names: 1:1 sessions' ZPARTNERNAME by ZCONTACTJID, group members'
#   ZCONTACTNAME/ZFIRSTNAME, ZWAPROFILEPUSHNAME push names (a later source
#   wins);
# - members per session from ZWAGROUPMEMBER, with ZISACTIVE (membership
#   at extraction, NOT at the time of the message).
_OWNER = {"sql_file": "chatstorage", "sql_lookup": True, "sql_query": """
    SELECT m.ZTOJID FROM ZWAMESSAGE m JOIN ZWACHATSESSION c ON c.Z_PK = m.ZCHATSESSION
    WHERE m.ZISFROMME = 0 AND c.ZSESSIONTYPE = 0 AND m.ZTOJID IS NOT NULL
"""}
_PUSH_NAMES = {"sql_file": "chatstorage", "sql_lookup": True,
               "sql_query": "SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME"}
_GROUP_MEMBERS = {"sql_file": "chatstorage", "sql_lookup": True, "sql_query":
                  "SELECT ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME, ZFIRSTNAME, ZISACTIVE FROM ZWAGROUPMEMBER"}
_SESSIONS = {"sql_file": "chatstorage", "sql_lookup": True,
             "sql_query": "SELECT ZCONTACTJID, ZPARTNERNAME, ZSESSIONTYPE FROM ZWACHATSESSION"}


def _recipient_context(paths):
    """(owner JID, {jid: name}, {session: [(jid, active)]})."""
    import collections

    from sql_recipe import sql_report_rows
    owner = collections.Counter(r["ZTOJID"] for r in sql_report_rows(paths, _OWNER))
    owner_jid = owner.most_common(1)[0][0] if owner else None
    names = {}
    for r in sql_report_rows(paths, _PUSH_NAMES):      # none in an older app version
        if r["ZJID"] and r["ZPUSHNAME"]:
            names[r["ZJID"]] = r["ZPUSHNAME"]
    members = {}
    for r in sql_report_rows(paths, _GROUP_MEMBERS):
        jid, cname, fname = r["ZMEMBERJID"], r["ZCONTACTNAME"], r["ZFIRSTNAME"]
        if jid and (cname or fname):
            names[jid] = cname or fname
        if jid:
            members.setdefault(r["ZCHATSESSION"], []).append((jid, r["ZISACTIVE"]))
    for r in sql_report_rows(paths, _SESSIONS):
        if r["ZCONTACTJID"] and r["ZPARTNERNAME"] and r["ZSESSIONTYPE"] == 0:
            names[r["ZCONTACTJID"]] = r["ZPARTNERNAME"]
    return owner_jid, names, members


def _who(jid, names, fallback=None):
    """One form for a person in both the sender column and the chat member list:
    "Name (jid)" when a name is known, else the jid."""
    name = names.get(jid) or fallback
    if jid and name:
        return f"{name} ({jid})"
    return jid or name or ""


def _chat_members(r, owner_jid, names, members):
    """Everyone in the chat (for the Chat Groups summary only): the device
    owner, then the 1:1 partner or every ZWAGROUPMEMBER of the session
    ("(inactive)" = ZISACTIVE 0) — membership as at extraction, never a
    claim about who received a particular message."""
    me = f"Me ({owner_jid})" if owner_jid else "Me"
    if r["_session_type"] == 0:                      # 1:1
        partner = r["_contact_jid"] or r["_to_jid"]
        return ", ".join([me] + ([_who(partner, names)] if partner else []))
    listed = [(j, a) for j, a in members.get(r["raw_chat_id"], []) if j != owner_jid]
    if not listed:
        return f"{me}, [group members not recorded]" if r["_session_type"] == 1 else me
    return ", ".join([me] + [_who(j, names) + ("" if a else " (inactive)") for j, a in listed])


sql_file = "chatstorage"
# A column named as the report's is shown as stored (run() keeps it only
# where it says); the others ('_…') are read by run().
sql_query = """
    SELECT
        m.Z_PK          AS raw_message_id,
        m.ZCHATSESSION  AS raw_chat_id,
        m.ZISFROMME     AS is_from_me,
        m.ZMESSAGETYPE  AS _message_type,
        m.ZGROUPEVENTTYPE AS group_event_type,
        m.ZMESSAGEDATE  AS timestamp,
        m.ZSORT         AS chat_sort,
        m.ZMESSAGEERRORSTATUS AS disappears_at,
        c.ZMESSAGECOUNTER AS chat_issued,
        med.ZMETADATA   AS _media_metadata,
        m.ZFROMJID      AS _from_jid,
        m.ZTOJID        AS _to_jid,
        m.ZTEXT         AS message,
        c.ZSESSIONTYPE  AS _session_type,
        c.ZPARTNERNAME  AS _partner_name,
        c.ZCONTACTJID   AS _contact_jid,
        gm.ZCONTACTNAME AS _group_member_name,
        gm.ZMEMBERJID   AS _group_member_jid,
        m.ZGROUPMEMBER  AS raw_group_member_id,
        med.ZMEDIALOCALPATH AS _media_local_path,
        med.ZXMPPTHUMBPATH  AS _media_thumb_path,
        med.Z_PK        AS raw_media_item_id
    FROM ZWAMESSAGE m
    LEFT JOIN ZWACHATSESSION c ON c.Z_PK = m.ZCHATSESSION
    LEFT JOIN ZWAGROUPMEMBER gm ON gm.Z_PK = m.ZGROUPMEMBER
    LEFT JOIN ZWAMEDIAITEM med ON med.ZMESSAGE = m.Z_PK
    ORDER BY m.ZMESSAGEDATE
"""


def run(paths):
    from artifact_runner import first_nonempty, missing_ref_label
    from sql_recipe import sql_report_rows

    app_base = paths.get("_app_base_ui_path")
    owner_jid, jid_names, members = _recipient_context(paths)
    rows = sql_report_rows(paths, globals())

    out = []
    for r in rows:
        conversation = r["_partner_name"] or missing_ref_label("chat record", "chat_id", r["raw_chat_id"])

        if r["is_from_me"]:
            sender = "Me"
        elif r["_session_type"] == 1:   # group chat
            sender = (_who(r["_group_member_jid"], jid_names, r["_group_member_name"])
                      or "[group member unresolved]")
        else:
            sender = _who(r["_from_jid"] or r["_contact_jid"], jid_names) or "[unknown sender]"

        # message is ZTEXT exactly as stored. When there is no text, the
        # label for the row's type goes in event, never into the message.
        mtype = r["_message_type"]
        event = "" if r["message"] else _MESSAGE_TYPE_LABELS.get(
            mtype, f"No text — message type {mtype}")
        if mtype == 28:
            secs = _metadata_field(r["_media_metadata"], 36)
            event = (f"Disappearing messages {'turned off' if secs == 0 else 'set to ' + _duration_label(secs)}"
                     f" by {'me' if r['is_from_me'] else 'the other party'} — decoded, see Validation"
                     if secs is not None else "Disappearing-messages setting change — timer not decoded")

        # ZXMPPTHUMBPATH fallback: confirmed on a real extraction as a
        # genuine, complete JPEG under the same "Message/" base as the
        # full-size case (not a different location/format) — see
        # first_nonempty's own docstring for why this pattern exists.
        attachment_path = ''
        local_path = first_nonempty(r["_media_local_path"], r["_media_thumb_path"])
        if local_path and app_base:
            attachment_path = f"{app_base}/Message/{local_path}"

        entry = {
            "conversation": conversation,
            "timestamp": r["timestamp"],
            "sender": sender,
            "chat_members": _chat_members(r, owner_jid, jid_names, members),
            "chat_type": {0: "1:1", 1: "Group", 2: "Broadcast", 3: "Status"}.get(r["_session_type"], ""),
            # Type 6 is a group event (Belkasoft), not a message either party
            # sent: System, whatever ZISFROMME says. ZISFROMME stays visible.
            "direction": ("System" if mtype == 6
                          else "Sent" if r["is_from_me"] else "Received"),
            "is_from_me": r["is_from_me"],
            "message": r["message"],
            "event": event,
            "attachment_path": attachment_path,
            "thumbnail_link": (f"{app_base}/Message/{r['_media_thumb_path']}"
                               if app_base and r["_media_thumb_path"]
                               and r["_media_thumb_path"] != local_path else ""),
            # Deletion / disappearing-messages activity — validation status
            # of each field is in `description` (Validation section).
            "disappears_at": r["disappears_at"] if r["disappears_at"] else None,
            "disappearing_setting": (_duration_label(_metadata_field(r["_media_metadata"], 36) or 0)
                                     if mtype == 28 else ""),
            "deleted_for_everyone": ((f"Deleted for everyone (by {'me' if r['is_from_me'] else 'them'})")
                                     if mtype == 14 else ""),
            "chat_sort": r["chat_sort"],
            "chat_issued": r["chat_issued"],
            "raw_message_id": r["raw_message_id"],
            "raw_chat_id": r["raw_chat_id"],
            "raw_group_member_id": r["raw_group_member_id"],
            "raw_media_item_id": r["raw_media_item_id"],
            "recovered": False,
            "source_table": "ZWAMESSAGE",
        }
        if r["group_event_type"]:
            # Raw code surfaced for citation, not decoded — no verified
            # enum reference for this column (see description above).
            entry["group_event_type"] = r["group_event_type"]
        out.append(entry)
    return out


# Media still in WhatsApp's folder that no message names (B-14, 2026-12-20):
# made by artifact_runner from this declaration, listed under this report.
unreferenced_files = [{
    'script': 'whatsapp_unreferenced_media',
    'name': 'WhatsApp — Media With No Message (iOS)',
    'description': (
        "Files in WhatsApp's Message/Media folder (the shared app group) that no message in "
        "WhatsApp Messages names, as its attachment or thumbnail: media still on the phone with "
        "no ZWAMEDIAITEM row pointing at it. Chat is the folder WhatsApp filed the file under "
        "(the chat's JID: @s.whatsapp.net a person, @g.us a group). Why the message is gone is "
        "not established here: deleted for me, disappearing messages, or a row never written "
        "all leave a file like this. Its times and contents are in the File Browser (the path "
        "is a link). Checked 2026-12-20: 3 such files on the CTF23 iOS 16.5 image (none of them "
        "in ChatStorage, live or recovered), none on the Josh Hickman iOS 17 image."),
    'folder': 'Message/Media',
    'path_columns': ['attachment_path', 'thumbnail_link'],
    'path_fields': {'chat': r'^([^/]+)/'},
    'core_fields': ['file_path', 'chat', 'file_name'],
}]


# Deleted and changed records, one report per table (ASSUMPTIONS.md A-95:
# declared here, 2026-11-27). Each entry is its own report, named by
# "script", made by artifact_runner._deleted_table_module and run
# whenever this report runs, on the files it extracted. The keys are
# recovered_records keys (artifact_runner, above recovered_records_report)
# plus the report's own: name, description, core_fields, timestamp_fields.
# Never joined to other tables; links compare ids only.
deleted_tables = [{'script': 'whatsapp_deleted',
  'name': 'WhatsApp — Deleted & Changed Messages (iOS)',
  'description': 'Deleted and changed WhatsApp messages from ChatStorage.sqlite (table '
                 'ZWAMESSAGE; Core Data: Z_PK is the row id). Live messages are in WhatsApp '
                 'Messages (iOS); deleted and changed media records (ZWAMEDIAITEM) are in '
                 'WhatsApp — Deleted & Changed Media (iOS).\n'
                 '\n'
                 'Each row is one record as found in ZWAMESSAGE, never joined to another table '
                 '(ASSUMPTIONS.md A-95): ids are the stored ids. Status says Deleted (no '
                 'longer in the table), Changed (an earlier version of a row still there, '
                 'listed only when one of the columns that matter changed, with the current '
                 'value beside it as "(now)") or an unfinished write/delete under a hot '
                 'journal. How found says how each record was recovered and how sure that is; '
                 'a record found by pattern has no row id. Values are as stored: no code is '
                 'turned into a word here unless it was checked against a test image.\n'
                 '\n'
                 'Dates are Cocoa seconds, as in WhatsApp Messages (iOS).\n'
                 '\n'
                 "linked_media: where this message's media record was found. "
                 'ZWAMESSAGE.ZMEDIAITEM holds the Z_PK of its ZWAMEDIAITEM row, so the link is '
                 'made by comparing the two, in the table now (live) and in the records '
                 'WhatsApp — Deleted & Changed Media (iOS) finds (recovered, with its row id); '
                 '"no media id" for a message with none. The media row also names its message '
                 '(ZWAMEDIAITEM.ZMESSAGE); on the test image both ways agree for all 19 pairs '
                 '(2026-11-27). Only ids are compared: no value of the media row is brought '
                 "in. How the link can be wrong: Z_PK comes from Core Data's own counter "
                 '(Z_PRIMARYKEY.Z_MAX; checked 2026-11-27 on the Josh Hickman iOS 17 image: '
                 'the highest Z_PK of each table is its Z_MAX), so an id is not normally '
                 'handed out again, but a store rebuilt from a backup or a migration can put a '
                 'different record under an old id; an earlier version found in the WAL and a '
                 'live row with the same id were stored at different times; a record found by '
                 'pattern has no row id and cannot be linked to; several copies of one record '
                 'can carry the same id.\n'
                 '\n'
                 'linked_chat: the chat this message names in ZCHATSESSION, live or in '
                 'WhatsApp — Deleted & Changed Chats (iOS). Only ids are compared, as above.\n'
                 '\n'
                 'Checked 2026-11-21 on the Josh Hickman iOS 17 image: 0 records. Found '
                 'earlier (carried over from WhatsApp Messages (iOS)): ChatStorage.sqlite has '
                 'PRAGMA secure_delete = FAST; carving found nothing for a documented deleted '
                 'message, and a byte search of the file for its text found no trace. The '
                 'deletion itself shows as a one-row gap in ZWAMESSAGE.Z_PK (see that report).',
  'timestamp_fields': {'timestamp': 'cocoa_s', 'sent_date': 'cocoa_s'},
  'timeline_fields': {'timestamp': {'meaning': 'ZMESSAGEDATE of a deleted or older ZWAMESSAGE '
                                                  'record (Message)',
                                       'event': 'status',
                                       'app_name': 'WhatsApp',
                                       'caution': 'A recovered record: see its Status and How '
                                                  'Found. What the column records is as in the '
                                                  'main report.'},
                      'sent_date': {'meaning': 'ZSENTDATE of a deleted or older ZWAMESSAGE record '
                                               '(Message)',
                                    'event': 'status',
                                    'app_name': 'WhatsApp',
                                    'caution': 'A recovered record: see its Status and How Found. '
                                               'What the column records is as in the main report.'}},
  'core_fields': ['status',
                  'timestamp',
                  'message',
                  'linked_media',
                  'linked_chat',
                  'changed_fields',
                  'message (now)',
                  'how_found',
                  'copies'],
  'file_key': 'chatstorage',
  'table': 'ZWAMESSAGE',
  'label': 'Message',
  'fields': {'Z_PK': 'raw_message_id',
             'ZCHATSESSION': 'raw_chat_id',
             'ZGROUPMEMBER': 'raw_group_member_id',
             'ZISFROMME': 'is_from_me',
             'ZMESSAGEDATE': 'timestamp',
             'ZSENTDATE': 'sent_date',
             'ZTEXT': 'message',
             'ZMESSAGETYPE': 'message_type',
             'ZFROMJID': 'from_jid',
             'ZTOJID': 'to_jid',
             'ZPUSHNAME': 'push_name',
             'ZMEDIAITEM': 'media_item_id',
             'ZSTANZAID': 'stanza_id',
             'ZMESSAGESTATUS': 'message_status',
             'ZSTARRED': 'starred'},
  'version_fields': ['ZTEXT',
                     'ZMESSAGETYPE',
                     'ZCHATSESSION',
                     'ZFROMJID',
                     'ZTOJID',
                     'ZISFROMME',
                     'ZMEDIAITEM'],
  'links': [{'name': 'linked_media',
             'what': 'media',
             'column': 'ZMEDIAITEM',
             'table': 'ZWAMEDIAITEM',
             'key': 'Z_PK',
             'report': 'whatsapp_deleted_media'},
            {'name': 'linked_chat',
             'what': 'chat',
             'column': 'ZCHATSESSION',
             'table': 'ZWACHATSESSION',
             'key': 'Z_PK',
             'report': 'whatsapp_deleted_chats'}]},
 {'script': 'whatsapp_deleted_media',
  'name': 'WhatsApp — Deleted & Changed Media (iOS)',
  'description': 'Deleted and changed WhatsApp media records from ChatStorage.sqlite (table '
                 'ZWAMEDIAITEM; Core Data: Z_PK is the row id, ZMESSAGE the message it belongs '
                 'to). Live media are in WhatsApp Messages (iOS); deleted and changed messages '
                 '(ZWAMESSAGE) are in WhatsApp — Deleted & Changed Messages (iOS).\n'
                 '\n'
                 'Each row is one record as found in ZWAMEDIAITEM, never joined to another '
                 'table (ASSUMPTIONS.md A-95): ids are the stored ids. Status says Deleted (no '
                 'longer in the table), Changed (an earlier version of a row still there, '
                 'listed only when one of the columns that matter changed, with the current '
                 'value beside it as "(now)") or an unfinished write/delete under a hot '
                 'journal. How found says how each record was recovered and how sure that is; '
                 'a record found by pattern has no row id. Values are as stored: no code is '
                 'turned into a word here unless it was checked against a test image.\n'
                 '\n'
                 'media_url_date is Cocoa seconds, as in WhatsApp Messages (iOS).\n'
                 '\n'
                 'linked_message: where the message this media belongs to was found. ZMESSAGE '
                 'holds the Z_PK of its ZWAMESSAGE row, so the link is made by comparing the '
                 'two, in the table now (live: the message is in WhatsApp Messages (iOS)) and '
                 'in the records WhatsApp — Deleted & Changed Messages (iOS) finds (recovered, '
                 'with its row id). The message also names its media (ZWAMESSAGE.ZMEDIAITEM); '
                 'on the test image both ways agree for all 19 pairs (2026-11-27). Only ids '
                 'are compared: no value of the message is brought in. How the link can be '
                 "wrong: Z_PK comes from Core Data's own counter (Z_PRIMARYKEY.Z_MAX; checked "
                 '2026-11-27 on the Josh Hickman iOS 17 image: the highest Z_PK of each table '
                 'is its Z_MAX), so an id is not normally handed out again, but a store '
                 'rebuilt from a backup or a migration can put a different record under an old '
                 'id; an earlier version found in the WAL and a live row with the same id were '
                 'stored at different times; a record found by pattern has no row id and '
                 'cannot be linked to; several copies of one record can carry the same id.\n'
                 '\n'
                 'Also listed: live ZWAMEDIAITEM rows whose message is gone (status Orphaned): '
                 'not deleted, so not recovered, and not in the main report, which lists a row '
                 'only with its message. linked_message says whether that message was '
                 'recovered. None on the test image checked (2026-11-21).\n'
                 '\n'
                 'Checked 2026-11-21 on the Josh Hickman iOS 17 image: 0 records. '
                 'ChatStorage.sqlite has PRAGMA secure_delete = FAST (carried over from '
                 'WhatsApp Messages (iOS)).',
  'timestamp_fields': {'media_url_date': 'cocoa_s'},
  'timeline_fields': {'media_url_date': {'meaning': 'ZMEDIAURLDATE of a deleted or older '
                                                    'ZWAMEDIAITEM record (Media)',
                                         'event': 'status',
                                         'app_name': 'WhatsApp',
                                         'caution': 'A recovered record: see its Status and How '
                                                    'Found. What the column records is as in the '
                                                    'main report.'}},
  'core_fields': ['status',
                  'media_path',
                  'title',
                  'linked_message',
                  'changed_fields',
                  'media_path (now)',
                  'how_found',
                  'copies'],
  'file_key': 'chatstorage',
  'table': 'ZWAMEDIAITEM',
  'label': 'Media',
  'fields': {'Z_PK': 'raw_media_item_id',
             'ZMESSAGE': 'message_id',
             'ZMEDIALOCALPATH': 'media_path',
             'ZTHUMBNAILLOCALPATH': 'thumbnail_path',
             'ZMEDIAURL': 'media_url',
             'ZTITLE': 'title',
             'ZFILESIZE': 'file_size',
             'ZMOVIEDURATION': 'duration',
             'ZLATITUDE': 'latitude',
             'ZLONGITUDE': 'longitude',
             'ZAUTHORNAME': 'author_name',
             'ZVCARDNAME': 'vcard_name',
             'ZMEDIAURLDATE': 'media_url_date'},
  'orphan_of': {'column': 'ZMESSAGE', 'in': ['ZWAMESSAGE', 'Z_PK']},
  'version_fields': ['ZMEDIALOCALPATH', 'ZTITLE', 'ZMEDIAURL', 'ZLATITUDE', 'ZLONGITUDE'],
  'links': [{'name': 'linked_message',
             'what': 'message',
             'column': 'ZMESSAGE',
             'table': 'ZWAMESSAGE',
             'key': 'Z_PK',
             'report': 'whatsapp_deleted'}]},
 {'script': 'whatsapp_deleted_chats',
  'name': 'WhatsApp — Deleted & Changed Chats (iOS)',
  'description': 'Deleted and changed WhatsApp chat records from ChatStorage.sqlite (table '
                 'ZWACHATSESSION): who the chat is with (ZCONTACTJID), the name WhatsApp '
                 "showed (ZPARTNERNAME, a group subject for a group), the last message's text "
                 'and date, and how many messages were ever numbered in it (ZMESSAGECOUNTER). '
                 'A deleted chat is a conversation that existed; an earlier ZLASTMESSAGETEXT '
                 'can be the text of a message since removed. Live chats are in WhatsApp '
                 'Messages (iOS), as the chat of each message.\n'
                 '\n'
                 'Each row is one record as found in the ZWACHATSESSION table, never joined to '
                 'another table (ASSUMPTIONS.md A-95): ids are the stored ids. Status says '
                 'Deleted (no longer in the table), Changed (an earlier version of a row still '
                 'there, listed only when one of the columns that matter changed, with the '
                 'current value beside it as "(now)") or an unfinished write/delete under a '
                 'hot journal. How found says how each record was recovered and how sure that '
                 'is; a record found by pattern has no row id. Values are as stored: no code '
                 'is turned into a word here unless it was checked against a test image.\n'
                 '\n'
                 'Dates are Cocoa seconds, as in WhatsApp Messages (iOS). ZREMOVED and '
                 'ZSESSIONTYPE are shown as stored.\n'
                 '\n'
                 'linked_last_message: where the message ZLASTMESSAGE names was found, live or '
                 'in the records WhatsApp — Deleted & Changed Messages (iOS) finds. A message '
                 'names its chat in ZCHATSESSION, so the link from a message to its chat is on '
                 'the message report (linked_chat). How the link can be wrong: '
                 'ZWACHATSESSION.Z_PK and ZWAMESSAGE.Z_PK are each a Core Data Z_PK (checked '
                 '2026-11-28 on the Josh Hickman iOS 17 image): Core Data takes the next id '
                 'from Z_PRIMARYKEY.Z_MAX and does not hand one out again, but a store rebuilt '
                 'from a backup or a migration can renumber; an earlier version found in the '
                 'WAL and a live row with the same id were stored at different times; a record '
                 'found by pattern has no row id and cannot be linked; several copies of one '
                 'record can carry the same id.\n'
                 '\n'
                 'Checked 2026-11-28 on the Josh Hickman iOS 17 image: no deleted or changed '
                 'chat record found. Z_PRIMARYKEY says 9 chat ids were handed out and 8 chats '
                 'are live: one chat was deleted, and nothing of it is left in the file '
                 '(ChatStorage.sqlite zeroes freed bytes, see WhatsApp — Deleted & Changed '
                 'Messages (iOS)).',
  'timestamp_fields': {'ZLASTMESSAGEDATE': 'cocoa_s', 'ZLOCATIONSHARINGENDDATE': 'cocoa_s'},
  'timeline_fields': {'ZLASTMESSAGEDATE': {'meaning': 'ZLASTMESSAGEDATE of a deleted or older '
                                                      'ZWACHATSESSION record (Chat)',
                                           'event': 'status',
                                           'app_name': 'WhatsApp',
                                           'caution': 'A recovered record: see its Status and How '
                                                      'Found. What the column records is as in the '
                                                      'main report.'},
                      'ZLOCATIONSHARINGENDDATE': {'meaning': 'ZLOCATIONSHARINGENDDATE of a deleted '
                                                             'or older ZWACHATSESSION record '
                                                             '(Chat)',
                                                  'event': 'status',
                                                  'app_name': 'WhatsApp',
                                                  'caution': 'A recovered record: see its Status '
                                                             'and How Found. What the column '
                                                             'records is as in the main report.'}},
  'core_fields': ['status',
                  'ZLASTMESSAGEDATE',
                  'ZPARTNERNAME',
                  'ZCONTACTJID',
                  'ZLASTMESSAGETEXT',
                  'linked_last_message',
                  'changed_fields',
                  'ZLASTMESSAGETEXT (now)',
                  'how_found',
                  'copies'],
  'file_key': 'chatstorage',
  'table': 'ZWACHATSESSION',
  'label': 'Chat',
  'fields': {'Z_PK': 'chat_id',
             'ZCONTACTJID': 'ZCONTACTJID',
             'ZPARTNERNAME': 'ZPARTNERNAME',
             'ZLASTMESSAGETEXT': 'ZLASTMESSAGETEXT',
             'ZLASTMESSAGEDATE': 'ZLASTMESSAGEDATE',
             'ZLASTMESSAGE': 'last_message_id',
             'ZMESSAGECOUNTER': 'chat_issued',
             'ZSESSIONTYPE': 'ZSESSIONTYPE',
             'ZARCHIVED': 'ZARCHIVED',
             'ZHIDDEN': 'ZHIDDEN',
             'ZREMOVED': 'ZREMOVED',
             'ZUNREADCOUNT': 'ZUNREADCOUNT',
             'ZGROUPINFO': 'group_info_id',
             'ZCONTACTIDENTIFIER': 'ZCONTACTIDENTIFIER',
             'ZSAVEDINPUT': 'ZSAVEDINPUT',
             'ZLOCATIONSHARINGENDDATE': 'ZLOCATIONSHARINGENDDATE'},
  'version_fields': ['ZCONTACTJID',
                     'ZPARTNERNAME',
                     'ZLASTMESSAGETEXT',
                     'ZSESSIONTYPE',
                     'ZARCHIVED',
                     'ZHIDDEN',
                     'ZREMOVED',
                     'ZSAVEDINPUT'],
  'links': [{'name': 'linked_last_message',
             'what': 'message',
             'column': 'ZLASTMESSAGE',
             'table': 'ZWAMESSAGE',
             'key': 'Z_PK',
             'report': 'whatsapp_deleted'}]}]
