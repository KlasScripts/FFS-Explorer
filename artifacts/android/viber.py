name = "Viber"
description = ("Messages from Viber's local database (viber_messages, table "
              "messages), live rows only: deleted and changed records are in "
              "\"Viber — Deleted & Changed Messages\" (2026-11-21). On the "
              "extraction this was built against a known 'sent, then deleted' "
              "test message is genuinely absent — not present as bytes anywhere "
              "in the main db, WAL, or SHM files, checked rather than assumed. "
              "Field-by-field validated against documented ground truth; no "
              "known reliability issues."
              " Chat members (Chat Groups summary only, hidden in this report; 2026-10-24): everyone in each conversation, from participants (participant_type 0 is the device owner). This is membership as at extraction, not at the time of any message, so no message row claims who received it.")
app_path = "data/data/com.viber.voip"
files = {
    "viber_messages": "databases/viber_messages",
    "viber_data": "databases/viber_data",
}
optional_files = {
    # Same basenames as on-device, same directory as viber_messages, so
    # sqlite3 picks them up automatically on connect() — WAL can hold the
    # most recent, not-yet-checkpointed messages.
    "viber_messages_wal": "databases/viber_messages-wal",
    "viber_messages_shm": "databases/viber_messages-shm",
}


# Raw values (never a formatted string) so the Report table can display
# them per the case's timestamp-display setting (UTC/handset/acquisition —
# see ffs-explorer.py's FastZipBrowser.format_ts). "timestamp" is
# messages.msg_date.
timestamp_fields = {"timestamp": "ms"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'timestamp': {'meaning': 'Message time (Viber messages.msg_date)',
                                 'event': 'direction',
                                 'app_name': 'Viber',
                                 'detail': ['conversation', 'sender', 'message', 'event']}}

# Checked directly against the real schema before declaring this (PRAGMA
# table_info), not assumed: messages._id and participants._id are both
# genuine INTEGER PRIMARY KEY AUTOINCREMENT columns (real rowid aliases).
# "_id" is also listed as a rowid_fields fallback for the Message entry
# since sqlite_carve dumps a recovered row's columns under the table's own
# names verbatim, not this parser's renamed "raw_message_id". No
# "Conversation" entry: conversation_id has no directly-queried table row
# in this script to cite (no `conversations` table is read here) — citing
# it would mean guessing at an unverified table, which this project's own
# standing rule says not to do. participants_info (contact_name/viber_name/
# number, already folded into the visible sender/conversation fields) is
# similarly not given its own entry — reaching it needs a second hop
# (participants.participant_info_id) not currently carried per output row.
hidden_fields = ["chat_members", "raw_participant_id", "media_link"]
# Linked Report: the media file a message refers to. messages.extra_uri is
# either a MediaStore URI or Viber's own internal_files URI wrapping one in
# base64; it is resolved to the file through MediaStore's database
# (artifact_runner.resolve_mediastore_uri). Verified 2026-10-23 on Android
# 14 JoshHickman: message 19 -> Download/Imgur/3qaBztA.png (Viber's own
# msg_info FileName for it), message 21 -> Pictures/Viber/IMG-...-V.jpg.
link_fields = ["media_link"]


def _media_uri(extra_uri):
    """The MediaStore/file URI inside messages.extra_uri, or ''."""
    import base64
    import re
    if not extra_uri:
        return ''
    if extra_uri.startswith(('content://media/', 'file://')):
        return extra_uri
    m = re.match(r'^content://com\.viber\.voip\.provider\.internal_files/message/\w+/([A-Za-z0-9_=-]+)', extra_uri)
    if m:
        token = m.group(1)
        try:
            inner = base64.urlsafe_b64decode(token + '=' * (-len(token) % 4)).decode('utf-8')
        except Exception:
            return ''
        if inner.startswith(('content://media/', 'file://')):
            return inner
    return ''

record_source = [
    {"label": "Message", "file_key": "viber_messages", "table": "messages",
     "rowid_fields": ["raw_message_id", "_id"]},
    {"label": "Participant", "file_key": "viber_messages", "table": "participants",
     "rowid_fields": ["raw_participant_id"]},
]

_MIME_CALL = 1002
_CALL_LABELS = {
    'outgoing_call': 'Outgoing audio call',
    'incoming_call': 'Incoming audio call',
    'missed_call': 'Missed audio call',
    'outgoing_call_video': 'Outgoing video call',
    'incoming_call_video': 'Incoming video call',
    'missed_call_video': 'Missed video call',
}


# Artifact Viewer "Chat Groups": one entry per conversation, and a summary
# table of them (see ArtifactViewerMixin._art_chat_groups).
chat_groups = {"key": "raw_conversation_id", "name": ["conversation"], "sent": ["Outgoing"], "media": ["media_link", "media_uri"], "time": "timestamp", "participants": ["sender"], "members": "chat_members", "deleted": {"recovered": ["True"]}, "call_pattern": r"^(Outgoing|Incoming|Missed) (audio|video) call|^Call\b", "call_field": "event", "type": "chat_type"}

sql_file = "viber_messages"
# Sender resolution deliberately does NOT use messages.user_id: in this
# database user_id holds the *peer's* member_id on every row of a 1:1
# conversation regardless of direction (confirmed against real data —
# both "sent" and "received" rows in the same conversation carry the
# identical peer member_id). The only reliable sender is
# participant_id -> participants -> participants_info (run(), from
# _MEMBERS), which correctly alternates between the local user and the
# peer message-by-message.
#
# Direction comes from send_type (0=Incoming, 1=Outgoing) rather than
# from name-matching the resolved sender against a "self" identity —
# both signals agreed on every row tested, but send_type is the
# unambiguous one.
#
# No soft-delete handling here: a message deleted on-device (confirmed
# against a real "sent, then deleted" test message) is removed from this
# table outright — its _id is simply missing from the sequence, with no
# orphaned/flagged row to surface. `deleted` exists as a column but was
# 0 on every row observed, deleted or not; do not treat it as a delete
# flag without further verification against a case where it's actually
# set.
#
# message is messages.body exactly as stored (on a call row that is
# Viber's own token, such as "outgoing_call"). The call, location and
# media labels go in event (run()); details in their own columns. An
# older schema has no extra_uri.
_MESSAGES = """
    SELECT NULL AS conversation, m.msg_date AS timestamp, NULL AS sender, NULL AS chat_members,
           NULL AS chat_type,
           CASE m.send_type WHEN 0 THEN 'Incoming' WHEN 1 THEN 'Outgoing' ELSE m.send_type END
               AS direction,
           m.body AS message, NULL AS event, NULL AS latitude, NULL AS longitude,
           COALESCE(NULLIF(m.likes_count, 0), '') AS likes, m._id AS raw_message_id,
           m.conversation_id AS raw_conversation_id, m.participant_id AS raw_participant_id,
           NULL AS media_link,
           CASE WHEN substr(m.body, 1, 10) = 'content://' THEN m.body ELSE '' END AS media_uri,
           0 AS recovered, 'messages' AS source_table,
           m.extra_mime AS _extra_mime, m.extra_duration AS _extra_duration,
           m.location_lat AS _lat, m.location_lng AS _lng, {extra_uri} AS _extra_uri
    FROM messages m
    ORDER BY m.conversation_id, m.msg_date, m._id
"""
sql_query = [_MESSAGES.format(extra_uri="m.extra_uri"), _MESSAGES.format(extra_uri="NULL")]
sql_labels = {"recovered": ("recovered", {0: False})}

# All members of every conversation — used both to build a conversation
# label and to resolve each message's sender. An older schema has no
# participant_type.
_MEMBER_QUERY = """
    SELECT p.conversation_id AS conversation_id,
           p._id             AS participant_row_id,
           pi._id            AS info_id,
           {ptype}           AS participant_type,
           pi.contact_name, pi.viber_name, pi.number, pi.member_id
    FROM participants p
    JOIN participants_info pi ON pi._id = p.participant_info_id
"""
_MEMBERS = {"sql_file": "viber_messages",
            "sql_query": [_MEMBER_QUERY.format(ptype="pi.participant_type"),
                          _MEMBER_QUERY.format(ptype="NULL")]}


def run(paths):
    from artifact_runner import first_nonempty, missing_ref_label
    from sql_recipe import sql_report_rows, without_working_columns

    members_by_convo = {}
    name_by_participant_row = {}
    convo_others = {}
    owner_label = "Me"
    for r in sql_report_rows(paths, _MEMBERS):
        name = first_nonempty(r["contact_name"], r["viber_name"], r["number"],
                              r["member_id"], default="[unresolved participant]")
        members_by_convo.setdefault(r["conversation_id"], []).append(name)
        name_by_participant_row[r["participant_row_id"]] = name
        # Recipients (2026-10-24): conversation members from participants
        # (at extraction); participant_type 0 is the device owner (A14:
        # Liz Dehner, +19199282177 — the owner on this image's other apps too).
        if r["participant_type"] == 0:
            owner_label = f"Me ({r['number']})" if r["number"] else "Me"
        else:
            convo_others.setdefault(r["conversation_id"], {}).setdefault(r["info_id"], name)

    rows = sql_report_rows(paths, globals())
    for r in rows:
        cid = r["raw_conversation_id"]
        r["sender"] = name_by_participant_row.get(
            r["raw_participant_id"],
            missing_ref_label("participant record", "participant_id", r["raw_participant_id"]))
        convo_members = members_by_convo.get(cid, [])
        r["conversation"] = (", ".join(convo_members) if convo_members
                             else missing_ref_label("participant records", "conversation_id", cid))
        others = convo_others.get(cid, {})
        # everyone in the conversation (Chat Groups summary only), as at extraction
        r["chat_members"] = ", ".join([owner_label] + list(others.values()))
        r["chat_type"] = "Group" if len(others) > 1 else "1:1"
        has_location = bool(r["_lat"] or r["_lng"])
        if r["_extra_mime"] == _MIME_CALL:
            event = _CALL_LABELS.get(r["message"], "Call")
            dur = r["_extra_duration"] or 0
            if dur:
                event = f"{event}, {dur // 60}:{dur % 60:02d}"
        elif has_location:
            event = "Location"
        elif r["media_uri"]:
            event = "Media"
        else:
            event = ""
        r["event"] = event
        # location_lat/lng are stored as degrees * 1e7 (fixed-point int).
        r["latitude"] = r["_lat"] / 1e7 if has_location and r["_lat"] is not None else None
        r["longitude"] = r["_lng"] / 1e7 if has_location and r["_lng"] is not None else None
        r["media_link"] = _media_link(paths, r["_extra_uri"])
    return without_working_columns(rows)


def _media_link(paths, extra_uri):
    from artifact_runner import device_path_to_ui_path, resolve_mediastore_uri
    uri = _media_uri(extra_uri)
    if uri.startswith('content://media/'):
        return resolve_mediastore_uri(paths, uri)
    return device_path_to_ui_path(uri)


# Deleted and changed records, one report per table (ASSUMPTIONS.md A-95:
# declared here, 2026-11-27). Each entry is its own report, named by
# "script", made by artifact_runner._deleted_table_module and run
# whenever this report runs, on the files it extracted. The keys are
# recovered_records keys (artifact_runner, above recovered_records_report)
# plus the report's own: name, description, core_fields, timestamp_fields.
# Never joined to other tables; links compare ids only.
deleted_tables = [{'script': 'viber_deleted',
  'name': 'Viber — Deleted & Changed Messages',
  'description': 'Deleted and changed Viber messages from viber_messages (table messages: a '
                 "message's media fields are in the same row). Live messages are in Viber.\n"
                 '\n'
                 'Each row is one record as found in one table, never joined to another table '
                 '(ASSUMPTIONS.md A-95): ids are the stored ids, and a message and its media '
                 'are separate rows. Status says Deleted (no longer in the table), Changed (an '
                 'earlier version of a row still there, listed only when one of the columns '
                 'that matter changed, with the current value beside it as "(now)") or an '
                 'unfinished write/delete under a hot journal. How found says how each record '
                 'was recovered and how sure that is; a record found by pattern has no row id. '
                 'Values are as stored: no code is turned into a word here unless it was '
                 'checked against a test image.\n'
                 '\n'
                 'timestamp (msg_date) is Unix milliseconds, as in the Viber report.\n'
                 '\n'
                 'Checked 2026-11-21 on the Josh Hickman Android 14 image: 3 deleted message '
                 'records, each found by a rebuilt record header (no row id: How found says '
                 'so; treat them as weaker than a record with a row id). Found earlier '
                 "(carried over from the Viber report): a known 'sent, then deleted' test "
                 'message on the extraction it was built against is not present as bytes '
                 'anywhere in the main database, WAL or SHM.',
  'timestamp_fields': {'timestamp': 'ms'},
  'timeline_fields': {'timestamp': {'meaning': 'msg_date of a deleted or older messages record '
                                              '(Message)',
                                   'event': 'status',
                                   'app_name': 'Viber',
                                   'caution': 'A recovered record: see its Status and How Found. '
                                              'What the column records is as in the main report.'}},
  'core_fields': ['status',
                  'timestamp',
                  'message',
                  'extra_mime',
                  'changed_fields',
                  'message (now)',
                  'how_found',
                  'copies'],
  'file_key': 'viber_messages',
  'table': 'messages',
  'label': 'Message',
  'fields': {'_id': 'raw_message_id',
             'conversation_id': 'raw_conversation_id',
             'participant_id': 'raw_participant_id',
             'msg_date': 'timestamp',
             'send_type': 'send_type',
             'body': 'message',
             'description': 'description',
             'extra_uri': 'extra_uri',
             'extra_mime': 'extra_mime',
             'location_lat': 'location_lat',
             'location_lng': 'location_lng',
             'deleted': 'deleted',
             'token': 'token',
             'message_global_id': 'message_global_id'},
  'version_fields': ['body',
                     'send_type',
                     'participant_id',
                     'conversation_id',
                     'extra_uri',
                     'deleted'],
  'hidden_fields': ['recovered',
                    'recovery_method',
                    'recovery_version',
                    'source_table',
                    'source_file_key',
                    'raw_rowid',
                    'raw_page',
                    'raw_file',
                    'raw_offset',
                    'raw_length',
                    'source',
                    'table_certain',
                    'copy_locations']}]
