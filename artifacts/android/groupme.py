name = "GroupMe"
description = ("Messages from GroupMe's local database (groupme.db, table "
              "messages), live rows only: deleted and changed records are in "
              "\"GroupMe — Deleted & Changed Messages\" (2026-11-21). "
              "Field-by-field validated against documented ground truth; no "
              "known reliability issues."
              " Chat members (Chat Groups summary only, hidden in this report; 2026-10-24): everyone in each conversation, from members (groups) and chats (DMs); the owner is the sender id seen in DMs. This is membership as at extraction, not at the time of any message, so no message row claims who received it.")
app_path = "data/data/com.groupme.android"
files = {
    "groupme": "databases/groupme.db",
}
optional_files = {
    "groupme_journal": "databases/groupme.db-journal",
    "groupme_wal": "databases/groupme.db-wal",
    "groupme_shm": "databases/groupme.db-shm",
}


# Raw values (never a formatted string) so the Report table can display
# them per the case's timestamp-display setting. "timestamp" is
# created_at. Both are Unix epoch SECONDS (not ms — confirmed by this
# table's own values).
timestamp_fields = {"timestamp": "s", "deleted_at": "s"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'timestamp': {'meaning': 'Message time (GroupMe created_at)',
                                 'event': 'direction',
                                 'app_name': 'GroupMe',
                                 'detail': ['conversation', 'sender', 'message', 'event']},
                   'deleted_at': {'meaning': 'Message deleted in GroupMe (deleted_at)',
                                  'event_name': 'GroupMe message deleted',
                                  'app_name': 'GroupMe',
                                  'detail': ['conversation', 'deletion_actor']}}

# Checked directly against the real schema before declaring this (PRAGMA
# table_info), not assumed: messages._id, chats._id, and groups._id are
# all genuine INTEGER PRIMARY KEY AUTOINCREMENT columns (real rowid
# aliases) — but messages.conversation_id itself matches chats.user_id or
# groups.group_id (see the comment in run() above), and NEITHER of those
# is its own table's rowid (both are plain TEXT UNIQUE columns) — the
# same trap as LINE's chat_id. The "Chat/Group" entry below therefore
# points at raw_conversation_rowid (each table's own real _id, fetched
# separately in run() specifically for this citation) rather than
# conversation_id itself, and conversation_table (set to "chats" or
# "groups" per row, since which table conversation_id resolved against
# varies per message) tells it which table to jump into.
hidden_fields = ["chat_members", "raw_conversation_rowid", "conversation_table"]
record_source = [
    {"label": "Message", "file_key": "groupme", "table": "messages",
     "rowid_fields": ["raw_message_id", "_id"]},
    {"label": "Chat/Group", "file_key": "groupme", "table_field": "conversation_table",
     "rowid_fields": ["raw_conversation_rowid"]},
]


# Artifact Viewer "Chat Groups": one entry per conversation, and a summary
# table of them (see ArtifactViewerMixin._art_chat_groups).
chat_groups = {"key": "raw_conversation_id", "name": ["conversation"], "sent": ["Outgoing"], "media": ["photo_url"], "time": "timestamp", "participants": ["sender"], "members": "chat_members", "system": ["System"], "deleted": {"recovered": ["True"], "deleted_at": "*"}, "call_pattern": r"^Call started", "call_field": "event", "type": "chat_type"}

sql_file = "groupme"
# Conversation label: no participant-indirection table is needed here —
# messages.name already carries the sender's display name denormalized on
# every row. DM conversations are keyed by the peer's user_id
# (chats.user_id), group conversations by groups.group_id;
# messages.conversation_id matches one or the other directly (not
# chats._id / groups._id, which are unrelated local autoincrement ids).
# ALEAPP's own groupMe.py (same author as this test image) only LEFT JOINs
# `groups`, never `chats` — every DM message in its report gets a blank
# conversation label; deliberately joining both here instead. Each
# table's own _id is fetched for record_source's "Chat/Group" entry:
# neither user_id nor group_id is its table's rowid (both plain TEXT
# UNIQUE columns, confirmed via PRAGMA table_info). message is
# message_text exactly as stored; location, photo and likes have their own
# columns. A deleted message survives as a tombstone: message_text is
# already overwritten by the app itself ("This message was deleted"), the
# original is not recoverable from this table; deleted_at and
# deletion_actor are shown on those rows. All times are Unix seconds.
sql_query = """
    SELECT COALESCE(
               CASE WHEN g._id IS NOT NULL THEN COALESCE(NULLIF(g.name, ''), '[group, raw group_id=' || g.group_id || ']') END,
               CASE WHEN c._id IS NOT NULL THEN COALESCE(NULLIF(c.name, ''), '[DM with raw user_id=' || c.user_id || ']') END,
               '[no chat/group record — raw conversation_id=' || IFNULL(m.conversation_id, 'None') || ']')
               AS conversation,
           m.created_at AS timestamp,
           COALESCE(NULLIF(m.name, ''), '[no name — raw sender_id=' || IFNULL(m.sender_id, 'None') || ']') AS sender,
           NULL AS chat_members,
           CASE WHEN c._id IS NOT NULL THEN '1:1' ELSE 'Group' END AS chat_type,
           NULL AS direction, m.message_text AS message, NULL AS event,
           COALESCE(m.photo_url, '') AS photo_url, COALESCE(m.location_name, '') AS location_name,
           m.location_lat AS latitude, m.location_lng AS longitude, NULL AS liked_by,
           m._id AS raw_message_id, m.conversation_id AS raw_conversation_id,
           COALESCE(g._id, c._id) AS raw_conversation_rowid,
           CASE WHEN g._id IS NOT NULL THEN 'groups' WHEN c._id IS NOT NULL THEN 'chats' END
               AS conversation_table,
           0 AS recovered, 'messages' AS source_table, m.deleted_at AS deleted_at,
           m.deletion_actor AS deletion_actor,
           m.sender_id AS _sender_id, m.system_event_type AS _system_event_type,
           m.event AS _event, m.favorited_by AS _favorited_by
    FROM messages m
    LEFT JOIN chats c ON c.user_id = m.conversation_id
    LEFT JOIN groups g ON g.group_id = m.conversation_id
    ORDER BY m.conversation_id, m.created_at, m._id
"""
sql_labels = {"recovered": ("recovered", {0: False})}

# Self (device owner) identification: no explicit "this is me" flag
# exists anywhere in this schema. A first attempt used "whichever
# sender_id appears across the most distinct conversations" — WRONG,
# caught by checking against ground truth: in a 1:1 DM both parties
# trivially appear in exactly that one conversation, so when the peer
# also happens to post in a shared group, the count ties and the query
# picks whichever the tie-break favors (the peer, in the case tested —
# would have mislabeled every DM's direction backwards).
#
# Reliable derivation instead: a DM conversation's conversation_id IS
# the peer's own user_id (confirmed against real data — chats.user_id
# equals the value found in messages.conversation_id for that DM), so
# within any DM, the sender who is NOT conversation_id is self, by
# construction rather than a population-count guess.
_SELF = {"sql_file": "groupme", "sql_query": """
    SELECT DISTINCT m.sender_id AS sender_id FROM messages m
    WHERE m.sender_id IS NOT NULL AND m.sender_id != 'system'
      AND m.conversation_id IN (SELECT user_id FROM chats) AND m.sender_id != m.conversation_id
"""}
# No DM to derive it from (e.g. groups only): the most-distinct-
# conversations heuristic; less reliable, but better than leaving every
# row unattributed.
_SELF_FALLBACK = {"sql_file": "groupme", "sql_query": """
    SELECT sender_id, COUNT(DISTINCT conversation_id) AS n
    FROM messages WHERE sender_id IS NOT NULL AND sender_id != 'system'
    GROUP BY sender_id ORDER BY n DESC LIMIT 1
"""}
# Recipients (2026-10-24): group members from `members` (at extraction;
# A14: DFIR Two, This Is DFIR, Liz Dehner), a DM's peer from `chats`.
_MEMBERS = {"sql_file": "groupme",
            "sql_query": "SELECT group_id, user_id, nickname FROM members"}


def run(paths):
    import json as _json

    from sql_recipe import sql_report_rows, without_working_columns

    found = sql_report_rows(paths, _SELF) or sql_report_rows(paths, _SELF_FALLBACK)
    self_id = found[0]["sender_id"] if found else None
    group_members = {}
    for r in sql_report_rows(paths, _MEMBERS):
        group_members.setdefault(r["group_id"], []).append(
            (r["user_id"], r["nickname"] or f"[user_id {r['user_id']}]"))
    me = next((f"Me ({nick})" for g in group_members.values() for uid, nick in g
               if uid == self_id), "Me")

    rows = sql_report_rows(paths, globals())
    for r in rows:
        # Everyone in the conversation (Chat Groups summary only), as at
        # extraction: the owner, then the DM peer or the group's members.
        if r["chat_type"] == "1:1":
            r["chat_members"] = f"{me}, {r['conversation']}"
        else:
            members = [n for u, n in group_members.get(r["raw_conversation_id"], []) if u != self_id]
            r["chat_members"] = ", ".join([me] + (members or ["[group members not recorded]"]))
        if r["_sender_id"] == "system":
            r["direction"] = "System"
        elif self_id is not None and r["_sender_id"] == self_id:
            r["direction"] = "Outgoing"
        else:
            r["direction"] = "Incoming"
        event = ""
        if r["_system_event_type"] in ("group.call.started", "group.call.ended"):
            # message_text is the app's own call line ("X started a call" /
            # "Call ended 1m 38s"). call_duration in the event JSON is
            # milliseconds. No audio-vs-video distinction is recoverable
            # from this table; do not claim one.
            dur_s = None
            if r["_event"]:
                try:
                    dur_s = _json.loads(r["_event"])["data"]["call_duration"] / 1000
                except Exception:
                    dur_s = None
            event = "Call started" if r["_system_event_type"] == "group.call.started" else "Call ended"
            if dur_s:
                event = f"{event}, {dur_s:.1f} s"
        elif r["latitude"] or r["longitude"]:
            event = "Location"
        elif r["photo_url"]:
            event = "Photo"
        r["event"] = event
        likers = [x for x in (r["_favorited_by"] or "").split(",") if x]
        r["liked_by"] = ", ".join(f"raw user_id {x}" for x in likers)
        if not r["deleted_at"]:         # shown only on a deleted message's tombstone
            del r["deleted_at"], r["deletion_actor"]
    return without_working_columns(rows)


# Deleted and changed records, one report per table (ASSUMPTIONS.md A-95:
# declared here, 2026-11-27). Each entry is its own report, named by
# "script", made by artifact_runner._deleted_table_module and run
# whenever this report runs, on the files it extracted. The keys are
# recovered_records keys (artifact_runner, above recovered_records_report)
# plus the report's own: name, description, core_fields, timestamp_fields.
# Never joined to other tables; links compare ids only.
deleted_tables = [{'script': 'groupme_deleted',
  'name': 'GroupMe — Deleted & Changed Messages',
  'description': 'Deleted and changed GroupMe messages from groupme.db (table messages: a '
                 "message's photo, video and location are in the same row). Live messages are "
                 'in GroupMe.\n'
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
                 'timestamp (created_at) and deleted_at are Unix seconds, as in the GroupMe report.\n'
                 '\n'
                 'Checked 2026-11-21 on the Josh Hickman Android 14 image: 0 records. Found '
                 'earlier (carried over from the GroupMe report): no WAL for this database, '
                 'and its live pages held nothing recoverable.',
  'timestamp_fields': {'timestamp': 's', 'deleted_at': 's'},
  'timeline_fields': {'timestamp': {'meaning': 'created_at of a deleted or older messages record '
                                                '(Message)',
                                     'event': 'status',
                                     'app_name': 'GroupMe',
                                     'caution': 'A recovered record: see its Status and How Found. '
                                                'What the column records is as in the main '
                                                'report.'},
                      'deleted_at': {'meaning': 'deleted_at of a deleted or older messages record '
                                                '(Message)',
                                     'event': 'status',
                                     'app_name': 'GroupMe',
                                     'caution': 'A recovered record: see its Status and How Found. '
                                                'What the column records is as in the main '
                                                'report.'}},
  'core_fields': ['status',
                  'timestamp',
                  'name',
                  'message',
                  'photo_url',
                  'changed_fields',
                  'message (now)',
                  'how_found',
                  'copies'],
  'file_key': 'groupme',
  'table': 'messages',
  'label': 'Message',
  'fields': {'_id': 'row_id',
             'message_id': 'message_id',
             'conversation_id': 'raw_conversation_id',
             'user_id': 'user_id',
             'sender_id': 'sender_id',
             'name': 'name',
             'created_at': 'timestamp',
             'message_text': 'message',
             'is_system': 'is_system',
             'photo_url': 'photo_url',
             'video_url': 'video_url',
             'location_lat': 'latitude',
             'location_lng': 'longitude',
             'location_name': 'location_name',
             'deleted_at': 'deleted_at',
             'deletion_actor': 'deletion_actor'},
  'version_fields': ['message_text',
                     'photo_url',
                     'video_url',
                     'user_id',
                     'deleted_at',
                     'deletion_actor'],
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
