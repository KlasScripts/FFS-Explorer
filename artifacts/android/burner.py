name = "Burner"
description = ("Messages from Burner's primary local message store "
              "(com.adhoclabs.burner.messages.db, table DbMessage), live rows "
              "only: deleted and changed records of this table and of "
              "burnerDatabase.db's MessageEntity (a separate store that, on "
              "the extraction this was built against, kept one message this "
              "database had lost) are in \"Burner — Deleted & Changed "
              "Records\" (2026-11-21). Field-by-field validated against "
              "documented ground truth; no known reliability issues."
              " Chat members (Chat Groups summary only, hidden in this report; 2026-10-24): everyone in each conversation, from always 1:1: the contact, or the burner number the message arrived on. This is membership as at extraction, not at the time of any message, so no message row claims who received it.")
app_path = "data/data/com.adhoclabs.burner"
files = {
    "messages": "databases/com.adhoclabs.burner.messages.db",
    "main": "databases/burnerDatabase.db",
}
optional_files = {
    # No WAL exists for either database on the extraction this was built
    # against, but recoverable_tables (below) needs these declared to have
    # anything to search on a different extraction where one does — a
    # WAL/SHM the runner never extracted can't be found by the recovery
    # pass, silently, no error.
    "messages_wal": "databases/com.adhoclabs.burner.messages.db-wal",
    "messages_shm": "databases/com.adhoclabs.burner.messages.db-shm",
}


# Lets the Artifact Viewer's Hex-panel "Record" mode jump straight to this
# row's own on-disk cell in com.adhoclabs.burner.messages.db (see
# ArtifactViewerMixin._art_load_record_hex / sqlite_carve.locate_live_row).
# "rowid_fields" tried in order: "raw_message_id" is this module's own
# run() output for a live row's DbMessage.id (already confirmed a genuine
# SQLite rowid alias, not a synthetic id, by the existing recoverable_tables
# carving pass above — carving backfills exactly this column from the
# cell's own rowid, which only works if it already IS one), "raw_rowid" is
# what a recoverable_tables-carved row carries instead
# (sqlite_carve.recover_deleted_rows) — carved rows resolve to nothing
# here today since locate_live_row only walks the CURRENT live b-tree, not
# freed space, which is the expected outcome for a genuinely deleted row,
# not a bug. Only the "messages" file/table is wired — burnerDatabase.db's
# BurnerEntity/ContactEntity (attached as main_db, looked up by phone
# number rather than by rowid above) aren't; a follow-up, not done here.
record_source = {
    "label":        "Burner Message",
    "file_key":     "messages",
    "table_field":  "source_table",
    "rowid_fields": ["raw_message_id", "raw_rowid"],
}

# Raw values (never a formatted string) so the Report table can display
# them per the case's timestamp-display setting.
timestamp_fields = {"timestamp": "ms"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'timestamp': {'meaning': 'Message time (Burner DbMessage.dateCreated)',
                                 'event': 'direction',
                                 'app_name': 'Burner',
                                 'detail': ['conversation', 'sender', 'message', 'event']}}


# Linked Report: the cached copy of a message's media (see run()).
link_fields = ["media_link"]
hidden_fields = ["chat_members", "media_link"]

# Artifact Viewer "Chat Groups": one entry per conversation, and a summary
# table of them (see ArtifactViewerMixin._art_chat_groups).
chat_groups = {"key": "conversation", "name": ["conversation"], "sent": ["Outgoing"], "media": ["media_link", "media_url"], "time": "timestamp", "participants": ["sender"], "members": "chat_members", "deleted": {}, "call_pattern": r"^Call\b", "call_field": "event", "type": "chat_type"}

sql_file = "messages"
sql_attach = {"main_db": "main"}
# burnerDatabase.db is attached read-only (its own file: URI: a read-only
# main connection does not make an attached database read-only, confirmed
# by direct testing). BurnerEntity.id is the internal burner uuid,
# phoneNumber the assigned number ("My Burner" in this data). Contact names
# are keyed by phone number: DbMessage.contactId is the raw phone number,
# no intermediate id layer; a number's ContactEntity row with a name (the
# last one, when it has several). The sender of an outgoing message is the
# burner number it went from; of an incoming one, the contact. message is
# DbMessage.text exactly as stored; a call or a media message is named in
# event. No call-duration column exists anywhere in this schema (Burner
# calls go through the native phone app); `state` (e.g. "CallCompleted")
# is passed through as stored. chat_members (Chat Groups summary only):
# always 1:1, the burner number used and the contact.
sql_query = """
    SELECT 'Me' || CASE WHEN COALESCE(b.phoneNumber, '') <> '' THEN ' (burner ' || b.phoneNumber || ')'
                        ELSE '' END
                || ', ' || COALESCE(m.contact_name, NULLIF(m.contactId, ''), '[unknown contact]')
               AS chat_members,
           '1:1' AS chat_type, NULL AS media_link,
           COALESCE(m.contact_name, m.contactId) AS conversation, m.dateCreated AS timestamp,
           CASE WHEN m.direction = 'Outbound'
                THEN COALESCE(b.phoneNumber, '[no burner record — raw burnerId=' || IFNULL(m.burnerId, 'None') || ']')
                ELSE COALESCE(m.contact_name, NULLIF(m.contactId, ''), '[unknown contact]') END AS sender,
           CASE m.direction WHEN 'Outbound' THEN 'Outgoing' WHEN 'Inbound' THEN 'Incoming'
                ELSE '[unrecognized direction: '
                     || CASE WHEN m.direction IS NULL THEN 'None' ELSE quote(m.direction) END
                     || ']' END AS direction,
           m.text AS message,
           CASE WHEN m.type = 'Voice' THEN 'Call' || CASE WHEN COALESCE(m.state, '') <> ''
                                                          THEN ', ' || m.state ELSE '' END
                WHEN COALESCE(m.mediaUrl, '') <> '' THEN 'Media' ELSE '' END AS event,
           COALESCE(m.mediaUrl, '') AS media_url, COALESCE(m.isRead, 0) <> 0 AS read,
           m.id AS raw_message_id, m.contactId AS raw_contact_id, 'DbMessage' AS source_table
    FROM (SELECT d.*, (SELECT c.contactName FROM main_db.ContactEntity c
                       WHERE c.phoneNumber = d.contactId AND c.contactName <> ''
                       ORDER BY c.rowid DESC LIMIT 1) AS contact_name
          FROM DbMessage d) m
    LEFT JOIN main_db.BurnerEntity b ON b.id = m.burnerId
    ORDER BY m.dateCreated
"""
sql_labels = {"read": ("read", {1: True, 0: False})}


def run(paths):
    import hashlib

    from artifact_runner import archive_has
    from sql_recipe import sql_report_rows

    rows = sql_report_rows(paths, globals())
    for r in rows:
        # The app's Glide image cache names each download by the SHA-256 of
        # its URL + ".0" (verified 2026-10-23 on Android 14 JoshHickman:
        # both media URLs have their PNG/JPEG there).
        if r["media_url"]:
            cached = (f"{paths.get('_app_base_ui_path', 'data/data/com.adhoclabs.burner')}"
                      f"/cache/image_manager_disk_cache/"
                      f"{hashlib.sha256(r['media_url'].encode('utf-8')).hexdigest()}.0")
            r["media_link"] = cached if archive_has(paths, cached) else ""
        else:
            r["media_link"] = ""
    return rows


# Deleted and changed records, one report per table (ASSUMPTIONS.md A-95:
# declared here, 2026-11-27). Each entry is its own report, named by
# "script", made by artifact_runner._deleted_table_module and run
# whenever this report runs, on the files it extracted. The keys are
# recovered_records keys (artifact_runner, above recovered_records_report)
# plus the report's own: name, description, core_fields, timestamp_fields.
# Never joined to other tables; links compare ids only.
deleted_tables = [{'script': 'burner_deleted_dbmessage',
  'name': 'Burner — Deleted & Changed Messages (DbMessage)',
  'description': 'Deleted and changed Burner messages from com.adhoclabs.burner.messages.db '
                 "(table DbMessage, Burner's primary message store, shown live in the "
                 '"Burner" report). Deleted and changed records of the other store, '
                 'burnerDatabase.db (MessageEntity), are in Burner — Deleted & Changed '
                 'Messages (MessageEntity).\n'
                 '\n'
                 'Each row is one record as found in this table, never joined to another table '
                 '(ASSUMPTIONS.md A-95). Status says Deleted, Changed (an earlier version of a '
                 'row still there, listed only when one of the columns that matter changed, '
                 'the current value beside it as "(now)") or an unfinished write/delete. How '
                 'found says how each record was recovered and how sure that is; damaged says '
                 'why a record is not whole.\n'
                 '\n'
                 'The other Burner store keeps the same messages under the same text id '
                 '(checked 2026-11-27 on the Josh Hickman Android 14 image: the one '
                 'MessageEntity id is also a DbMessage id). The two are separate databases, so '
                 'no link column is made: compare raw_message_id with the other report\'s message_id by hand.\n'
                 '\n'
                 'What was found before (2026-11-21; carried over): on the extraction this was '
                 'built against, DbMessage had nothing recoverable (no WAL, and carving its '
                 'live pages found nothing).\n'
                 '\n'
                 'timestamp is Unix milliseconds, as in the Burner report.',
  'core_fields': ['status',
                  'timestamp',
                  'message',
                  'direction',
                  'changed_fields',
                  'message (now)',
                  'damaged',
                  'how_found',
                  'copies'],
  'timestamp_fields': {'timestamp': 'ms'},
  'timeline_fields': {'timestamp': {'meaning': 'dateCreated of a deleted or older DbMessage '
                                                 'record (Message (DbMessage))',
                                      'event': 'status',
                                      'app_name': 'Burner',
                                      'caution': 'A recovered record: see its Status and How '
                                                 'Found. What the column records is as in the main '
                                                 'report.'}},
  'file_key': 'messages',
  'table': 'DbMessage',
  'label': 'Message (DbMessage)',
  'fields': {'id': 'raw_message_id',
             'burnerId': 'burner_id',
             'contactId': 'raw_contact_id',
             'dateCreated': 'timestamp',
             'direction': 'direction',
             'type': 'type',
             'state': 'state',
             'isRead': 'isRead',
             'mediaUrl': 'media_url',
             'text': 'message'},
  # id: the message's text id, never reused; SQLite can give a deleted
  # row's rowid to a new message (2026-12-18).
  'stable_id': ['id'],
  'version_fields': ['text', 'direction', 'type', 'mediaUrl', 'contactId']},
 {'script': 'burner_messageentity',
  'name': 'Burner — Deleted & Changed Messages (MessageEntity)',
  'description': 'Deleted and changed Burner records from burnerDatabase.db (table '
                 'MessageEntity, a separate store that keeps each message as one JSON object '
                 'in its value column, shown here split into value.<key> fields). Deleted and '
                 'changed records of the primary store (DbMessage) are in Burner — Deleted & '
                 'Changed Messages (DbMessage).\n'
                 '\n'
                 'Each row is one record as found in this table, never joined to another table '
                 '(ASSUMPTIONS.md A-95). Status says Deleted, Changed (an earlier version of a '
                 'row still there, listed only when one of the columns that matter changed, '
                 'the current value beside it as "(now)") or an unfinished write/delete. How '
                 'found says how each record was recovered and how sure that is; damaged says '
                 'why a record is not whole.\n'
                 '\n'
                 'The other Burner store keeps the same messages under the same text id '
                 '(checked 2026-11-27 on the Josh Hickman Android 14 image: the one '
                 'MessageEntity id is also a DbMessage id). The two are separate databases, so '
                 'no link column is made: compare message_id with the other report\'s raw_message_id by hand.\n'
                 '\n'
                 'Burner rewrites a message here by delete + insert under a new row id, so '
                 'most "Deleted" records are earlier copies of a message that is still there, '
                 'not deletions: identical copies are one row with their number in copies '
                 '(A-95; on the Josh Hickman Android 14 image 99 rows for 17 messages, 18 once '
                 'collapsed, the 18th a real change, the read flag). A record whose message id '
                 'is still live is a rewrite.\n'
                 '\n'
                 'What was found before (2026-11-21; carried over): on the extraction this was '
                 'built against, MessageEntity kept, via WAL history, a message the primary '
                 'store had already lost entirely. The same message captured at two points of '
                 'the WAL history is kept as two rows: a field changing between captures (a '
                 "read flag) is real signal. KNOWN ISSUE: MessageEntity's own direction is "
                 'unreliable for Text messages. Cross-checked against DbMessage.direction '
                 '(validated against ground truth) for every message in both databases: right '
                 'on all 3 Voice/Call rows, wrong on all 6 confirmed-Incoming Text rows '
                 '(always "Outbound"). Each row says so in value_caveat; do not treat its '
                 'direction as fact without corroboration.\n'
                 '\n'
                 'value.dateCreated is Unix milliseconds, as in the Burner report.',
  'core_fields': ['status',
                  'value.dateCreated',
                  'value.text',
                  'value.direction',
                  'value_caveat',
                  'changed_fields',
                  'damaged',
                  'how_found',
                  'copies'],
  'timestamp_fields': {'value.dateCreated': 'ms'},
  'timeline_fields': {'value.dateCreated': {'meaning': 'value.dateCreated of a deleted or older '
                                                       'MessageEntity record (Message '
                                                       '(MessageEntity))',
                                            'event': 'status',
                                            'app_name': 'Burner',
                                            'caution': 'A recovered record: see its Status and How '
                                                       'Found. What the column records is as in '
                                                       'the main report.'}},
  'file_key': 'main',
  'table': 'MessageEntity',
  'label': 'Message (MessageEntity)',
  'fields': {'id': 'message_id',
             'burnerId': 'burner_id',
             'contactId': 'contact_id',
             'value': 'value'},
  # id: the message's text id. SQLite gave a deleted call's rowid (326) to a
  # later text, so it showed as Changed (Hickman Android 14, 2026-12-18).
  'stable_id': ['id'],
  'version_fields': ['value'],
  'json_fields': ['value'],
  'field_notes': {'value': 'This row\'s "direction" is unreliable for Text messages — '
                           'confirmed by cross-checking against the other database. Do not '
                           'depend on it.'}}]
