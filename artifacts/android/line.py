name = "Line"
description = ("Messages from LINE's local database (naver_line, table "
              "chat_history), live rows only: deleted and changed records are "
              "in \"LINE — Deleted & Changed Messages\" (2026-11-21), and "
              "messages kept only in LINE's separate full-text-search index "
              "in \"LINE — Recovered (full-text search index)\". Field-by-"
              "field validated against documented ground truth; no known "
              "reliability issues on the fields this report does carry."
              " Chat members (Chat Groups summary only, hidden in this report; 2026-10-24): everyone in each conversation, from chat_member for groups; a 1:1 chat's id is the peer; the owner has no id in this database, so \"Me\". This is membership as at extraction, not at the time of any message, so no message row claims who received it."
              " A row with no content and no attachment (type 33, e.g. friend added) is Direction System: its from_mid is blank like a sent row, but nobody sent it. from_mid is shown as stored. Message is chat_history.content exactly as stored; calls, locations and images are named in Event.")
app_path = "data/data/jp.naver.line.android"
files = {
    "naver_line": "databases/naver_line",
}
optional_files = {
    # No WAL exists for naver_line on the extraction this was built against,
    # but recoverable_tables (below) needs this declared to have anything to
    # search on a different extraction where one does.
    "naver_line_wal": "databases/naver_line-wal",
    "naver_line_shm": "databases/naver_line-shm",
}


# Raw values (never a formatted string) so the Report table can display
# them per the case's timestamp-display setting. "timestamp" is
# chat_history.created_time, Unix epoch milliseconds.
timestamp_fields = {"timestamp": "ms"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'timestamp': {'meaning': 'Message time (LINE chat_history.created_time)',
                                 'event': 'direction',
                                 'app_name': 'LINE',
                                 'detail': ['conversation', 'sender', 'message', 'event']}}

# Checked directly against the real schema before declaring this (PRAGMA
# table_info), not assumed: chat_history.id IS a genuine
# INTEGER PRIMARY KEY AUTOINCREMENT (a real rowid alias) — "id" is also
# listed as a rowid_fields fallback since sqlite_carve dumps a recovered
# row's columns under the table's own names verbatim, not this parser's
# renamed "raw_message_id". chat.chat_id, by contrast, is a TEXT PRIMARY
# KEY — SQLite only aliases rowid for an INTEGER PRIMARY KEY, so chat_id's
# own value is NOT interchangeable with chat's real internal rowid; the
# Chat entry below points at raw_chat_rowid instead (chat's own real
# rowid, fetched separately in run() specifically to make this citation
# possible — chat_id alone could not have been used here without silently
# citing the wrong bytes).
hidden_fields = ["chat_members", "raw_chat_rowid"]
record_source = [
    {"label": "Message", "file_key": "naver_line", "table": "chat_history",
     "rowid_fields": ["raw_message_id", "id"]},
    {"label": "Chat", "file_key": "naver_line", "table": "chat",
     "rowid_fields": ["raw_chat_rowid"]},
]

# attachement_type values observed in this schema (no vendor documentation
# found; derived from cross-checking against ground-truth action labels).
_ATTACH_IMAGE = 1
_ATTACH_LOCATION = 15
_TYPE_CALL = 4


def _parse_call_params(parameter):
    # 'parameter' is flat tab-separated key\tvalue\tkey\tvalue...
    if not parameter:
        return {}
    parts = parameter.split("\t")
    return dict(zip(parts[0::2], parts[1::2]))


# Artifact Viewer "Chat Groups": one entry per conversation, and a summary
# table of them (see ArtifactViewerMixin._art_chat_groups).
chat_groups = {"key": "raw_chat_id", "name": ["conversation"], "sent": ["Outgoing"], "system": ["System"], "media": ["attachment", "image_uri"], "time": "timestamp", "participants": ["sender"], "members": "chat_members", "deleted": {"recovered": ["True"]}, "call_pattern": r"\bcall\b", "call_field": "event", "type": "chat_type"}


sql_file = "naver_line"
# chat.rowid is fetched alongside chat_id: chat_id is a TEXT PRIMARY KEY
# (confirmed via PRAGMA table_info, not assumed), so it is NOT chat's own
# rowid; record_source's "Chat" entry needs the genuine rowid.
# reactions.server_message_id -> chat_history.server_id (both text form of
# the same server-assigned message id); a message can have more than one
# reaction (one per member), all listed in that row's reactions column.
# message is chat_history.content exactly as stored. A call, a location,
# an image or a contentless system row is named in event (run()); the
# details go in their own columns, never into the text. "Image" is in
# attachment on an image row even when no local file path is stored (both
# image rows on the Android 14 test image), so Chat Groups still counts it
# as media. location_latitude/longitude are degrees * 1e6.
sql_query = """
    SELECT COALESCE(NULLIF(c.chat_name, ''), '[no chat name — raw chat_id=' || IFNULL(h.chat_id, 'None') || ']')
               AS conversation,
           h.created_time AS timestamp, NULL AS sender, NULL AS chat_members, NULL AS chat_type,
           NULL AS direction, h.content AS message, NULL AS event,
           COALESCE(h.from_mid, '') AS from_mid,
           CASE WHEN h.attachement_type = 1 THEN 'Image' ELSE '' END AS attachment,
           CASE WHEN h.attachement_type = 1 THEN COALESCE(h.attachement_local_uri, '') ELSE '' END AS image_uri,
           CASE WHEN h.attachement_type = 15 THEN COALESCE(h.location_name, '') ELSE '' END AS location_name,
           CASE WHEN h.attachement_type = 15 THEN COALESCE(h.location_address, '') ELSE '' END AS location_address,
           CASE WHEN h.attachement_type = 15 THEN h.location_latitude / 1000000.0 END AS latitude,
           CASE WHEN h.attachement_type = 15 THEN h.location_longitude / 1000000.0 END AS longitude,
           COALESCE((SELECT group_concat(rt, ', ') FROM
                        (SELECT CAST(x.reaction_type AS TEXT) AS rt FROM reactions x
                         WHERE CAST(x.server_message_id AS TEXT) = COALESCE(h.server_id, '')
                         ORDER BY x.rowid)), '') AS reactions,
           h.id AS raw_message_id, h.chat_id AS raw_chat_id, c.rowid AS raw_chat_rowid,
           0 AS recovered, 'chat_history' AS source_table,
           h.type AS _type, h.parameter AS _parameter, h.attachement_type AS _attachment_type,
           c.chat_name AS _chat_name
    FROM chat_history h
    LEFT JOIN chat c ON c.chat_id = h.chat_id
    ORDER BY h.chat_id, h.created_time, h.id
"""
sql_labels = {"recovered": ("recovered", {0: False})}

# contacts.m_id -> display name; empty on the extraction this was built
# against (no contacts synced), but joined for cases where it isn't.
_CONTACTS = {"sql_file": "naver_line", "sql_query": """
    SELECT m_id, COALESCE(NULLIF(name, ''), NULLIF(server_name, ''), NULLIF(custom_name, '')) AS name
    FROM contacts
    WHERE COALESCE(NULLIF(name, ''), NULLIF(server_name, ''), NULLIF(custom_name, '')) IS NOT NULL
"""}
# Recipients (2026-10-24): a 1:1 chat's chat_id IS the peer's mid; a
# group's members are chat_member (at extraction). The local user has no
# mid in this database (from_mid is blank on their messages), so "Me".
_CHAT_MEMBERS = {"sql_file": "naver_line", "sql_query": "SELECT chat_id, mid FROM chat_member"}


def run(paths):
    from artifact_runner import missing_ref_label
    from sql_recipe import sql_report_rows, without_working_columns

    contact_names = {r["m_id"]: r["name"] for r in sql_report_rows(paths, _CONTACTS)}
    chat_members = {}
    for r in sql_report_rows(paths, _CHAT_MEMBERS):
        chat_members.setdefault(r["chat_id"], []).append(r["mid"])

    rows = sql_report_rows(paths, globals())
    for r in rows:
        cid = r["raw_chat_id"]
        # from_mid is populated with the peer's mid on a message the peer
        # sent, and left NULL/blank for anything the local user sent —
        # confirmed against ground truth on every call/message/location row
        # (e.g. every "Outgoing ... call" has from_mid blank, every
        # "Incoming ... call" has from_mid == chat_id).
        #
        # Deliberately not using chat_history.status for this, despite it
        # looking like the obvious direction column: on this extraction it
        # is 3 on all 30 rows, never the 1/2 ALEAPP's own line.py maps to
        # Incoming/Outgoing — that mapping produces the literal string "3"
        # for every message here. from_mid is the only field on this
        # extraction that actually varies with direction.
        incoming = bool(r["from_mid"])
        direction = "Incoming" if incoming else "Outgoing"
        r["sender"] = (contact_names.get(r["from_mid"], missing_ref_label("contact record", "mid", r["from_mid"]))
                       if incoming else "[local user]")
        if r["_type"] == _TYPE_CALL:
            params = _parse_call_params(r["_parameter"])
            kind = {"A": "audio", "V": "video"}.get(params.get("TYPE"), params.get("TYPE"))
            result = params.get("RESULT")
            dur_ms = params.get("DURATION")
            dur = f"{int(dur_ms) // 60000}:{(int(dur_ms) // 1000) % 60:02d}" if dur_ms else ""
            event = f"{direction} {kind} call" if kind else f"{direction} call"
            if dur:
                event = f"{event}, {dur}"
            if result and result != "NORMAL":
                # Only "NORMAL" was observed on this extraction (all 4 calls
                # completed) — pass any other value through literally rather
                # than inventing a missed/declined/failed label for it.
                event = f"{event}, result {result}"
        elif r["_attachment_type"] == _ATTACH_LOCATION:
            event = "Location"
        elif r["_attachment_type"] == _ATTACH_IMAGE:
            event = "Image"
        elif not r["message"]:
            # type 33 rows (e.g. the friend-added system event) carry no
            # content and no attachment — surface rather than silently drop.
            # Their from_mid is blank like a sent row's, but nobody sent
            # them: Direction is System, never Outgoing.
            event = f"System event, type {r['_type']}"
            direction = "System"
        else:
            event = ""
        r["direction"], r["event"] = direction, event
        members = [m for m in chat_members.get(cid, []) if m]
        r["chat_type"] = "Group" if members not in ([], [cid]) else "1:1"
        # Everyone in the chat (Chat Groups summary only), as at extraction:
        # "Me", then the 1:1 peer (chat_id is the peer's mid) or chat_member.
        if not members or members == [cid]:
            r["chat_members"] = f"Me, {r['_chat_name'] or contact_names.get(cid) or cid}"
        else:
            r["chat_members"] = ", ".join(["Me"] + [contact_names.get(m) or m for m in members])
    return without_working_columns(rows)


# Deleted and changed records, one report per table (ASSUMPTIONS.md A-95:
# declared here, 2026-11-27). Each entry is its own report, named by
# "script", made by artifact_runner._deleted_table_module and run
# whenever this report runs, on the files it extracted. The keys are
# recovered_records keys (artifact_runner, above recovered_records_report)
# plus the report's own: name, description, core_fields, timestamp_fields.
# Never joined to other tables; links compare ids only.
deleted_tables = [{'script': 'line_deleted',
  'name': 'LINE — Deleted & Changed Messages',
  'description': 'Deleted and changed LINE messages from naver_line (table chat_history: the '
                 'message and its attachment fields are in the same row). Live messages are in '
                 "Line; messages kept only in LINE's full-text search index are in LINE — "
                 'Recovered (full-text search index).\n'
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
                 'timestamp (created_time) and delivered_time are Unix milliseconds, as in the Line '
                 'report.\n'
                 '\n'
                 'Checked 2026-11-21 on the Josh Hickman Android 14 image: 0 records. Found '
                 'earlier (carried over from the Line report): on the extraction it was built '
                 'against naver_line has no WAL and its live pages held nothing recoverable; '
                 'the one deleted message there survived only in the full-text-search index '
                 '(see LINE — Recovered (full-text search index)).',
  'timestamp_fields': {'timestamp': 'ms', 'delivered_time': 'ms'},
  'timeline_fields': {'timestamp': {'meaning': 'created_time of a deleted or older chat_history '
                                                  'record (Message)',
                                       'event': 'status',
                                       'app_name': 'LINE',
                                       'caution': 'A recovered record: see its Status and How '
                                                  'Found. What the column records is as in the '
                                                  'main report.'},
                      'delivered_time': {'meaning': 'delivered_time of a deleted or older '
                                                    'chat_history record (Message)',
                                         'event': 'status',
                                         'app_name': 'LINE',
                                         'caution': 'A recovered record: see its Status and How '
                                                    'Found. What the column records is as in the '
                                                    'main report.'}},
  'core_fields': ['status',
                  'timestamp',
                  'message',
                  'attachment_type',
                  'changed_fields',
                  'message (now)',
                  'how_found',
                  'copies'],
  'file_key': 'naver_line',
  'table': 'chat_history',
  'label': 'Message',
  'fields': {'id': 'raw_message_id',
             'server_id': 'server_id',
             'chat_id': 'raw_chat_id',
             'from_mid': 'from_mid',
             'type': 'type',
             'content': 'message',
             'created_time': 'timestamp',
             'delivered_time': 'delivered_time',
             'status': 'message_status',
             'attachement_type': 'attachment_type',
             'attachement_local_uri': 'attachment_local_uri',
             'location_name': 'location_name',
             'location_latitude': 'location_latitude',
             'location_longitude': 'location_longitude'},
  'version_fields': ['content', 'from_mid', 'chat_id', 'type', 'attachement_local_uri'],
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
                    'copy_locations']},
 {'script': 'line_fts',
  'name': 'LINE — Recovered message text (full-text search index)',
  'description': "Deleted and changed message texts in LINE's full-text-search index (table "
                 'fts_message_content: docid, the message id, and its text). Which '
                 'conversation each belongs to is in LINE — Recovered message conversations '
                 '(full-text search index).\n'
                 '\n'
                 "LINE's separate full-text-search index of message bodies "
                 '(unencrypted_test_full_text_search_message.db) is independent of the '
                 'chat_history table the "Line" report reads. The index keeps only message '
                 'text and which conversation it belongs to: no time, no sender, no direction; '
                 'do not infer those for a row here, they are not in this source.\n'
                 '\n'
                 'Each row is one record as found in one table, never joined (ASSUMPTIONS.md '
                 'A-95). How found says how each record was recovered and how sure that is; '
                 'damaged says why a record is not whole.\n'
                 '\n'
                 'linked_conversation: where the message_chat_relation row for this message id '
                 'was found: live, recovered (with its row id) or not found.\n'
                 'The two index tables share an id: fts_message_content.docid = '
                 'message_chat_relation.message_id = chat_history.id in naver_line. Only ids '
                 'are compared: no value of the other row is brought in. How the link can be '
                 "wrong: the id is LINE's own message id, written by the app, not a counter of "
                 'this database, and whether LINE ever reuses one was not checked; an earlier '
                 'version found in the WAL and a live row with the same id were stored at '
                 'different times; a record found by pattern has no row id and cannot be '
                 'linked.\n'
                 '\n'
                 'Checked on the Josh Hickman Android 14 image (carried over): one message '
                 'deleted from chat_history (no trace left there) is still here, from the '
                 "index's WAL history (its text in fts_message_content, its conversation in "
                 'message_chat_relation); a row-level match confirmed the text and '
                 'conversation id line up exactly with the gap in chat_history. Deleted '
                 'messages from chat_history itself are in LINE — Deleted & Changed Messages.',
  'files': {'main': 'databases/unencrypted_test_full_text_search_message.db'},
  'core_fields': ['status',
                  'message_id',
                  'message',
                  'linked_conversation',
                  'changed_fields',
                  'message (now)',
                  'damaged',
                  'how_found',
                  'copies'],
  'file_key': 'main',
  'table': 'fts_message_content',
  'label': 'Message text (index)',
  'fields': {'docid': 'message_id', 'c0formatted_message': 'message'},
  'version_fields': ['c0formatted_message'],
  'links': [{'name': 'linked_conversation',
             'what': 'conversation',
             'column': 'docid',
             'table': 'message_chat_relation',
             'key': 'message_id',
             'report': 'line_fts_chat_relation'}]},
 {'script': 'line_fts_chat_relation',
  'name': 'LINE — Recovered message conversations (full-text search index)',
  'description': 'Deleted and changed records of which conversation a message belongs to, in '
                 "LINE's full-text-search index (table message_chat_relation: message_id and "
                 'chat_id). The message texts are in LINE — Recovered message text (full-text '
                 'search index).\n'
                 '\n'
                 "LINE's separate full-text-search index of message bodies "
                 '(unencrypted_test_full_text_search_message.db) is independent of the '
                 'chat_history table the "Line" report reads. The index keeps only message '
                 'text and which conversation it belongs to: no time, no sender, no direction; '
                 'do not infer those for a row here, they are not in this source.\n'
                 '\n'
                 'Each row is one record as found in one table, never joined (ASSUMPTIONS.md '
                 'A-95). How found says how each record was recovered and how sure that is; '
                 'damaged says why a record is not whole.\n'
                 '\n'
                 'linked_text: where the fts_message_content row for this message id was '
                 'found: live, recovered (with its row id) or not found.\n'
                 'The two index tables share an id: fts_message_content.docid = '
                 'message_chat_relation.message_id = chat_history.id in naver_line. Only ids '
                 'are compared: no value of the other row is brought in. How the link can be '
                 "wrong: the id is LINE's own message id, written by the app, not a counter of "
                 'this database, and whether LINE ever reuses one was not checked; an earlier '
                 'version found in the WAL and a live row with the same id were stored at '
                 'different times; a record found by pattern has no row id and cannot be '
                 'linked.\n'
                 '\n'
                 'Checked on the Josh Hickman Android 14 image (carried over): one message '
                 'deleted from chat_history (no trace left there) is still here, from the '
                 "index's WAL history (its text in fts_message_content, its conversation in "
                 'message_chat_relation); a row-level match confirmed the text and '
                 'conversation id line up exactly with the gap in chat_history. Deleted '
                 'messages from chat_history itself are in LINE — Deleted & Changed Messages.',
  'files': {'main': 'databases/unencrypted_test_full_text_search_message.db'},
  'core_fields': ['status',
                  'message_id',
                  'chat_id',
                  'linked_text',
                  'changed_fields',
                  'damaged',
                  'how_found',
                  'copies'],
  'file_key': 'main',
  'table': 'message_chat_relation',
  'label': "Message's conversation (index)",
  'fields': {'message_id': 'message_id', 'chat_id': 'chat_id'},
  'version_fields': ['chat_id'],
  'links': [{'name': 'linked_text',
             'what': 'message text',
             'column': 'message_id',
             'table': 'fts_message_content',
             'key': 'docid',
             'report': 'line_fts'}]}]
