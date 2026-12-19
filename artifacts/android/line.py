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
# them per the case's timestamp-display setting. "timestamp" is this
# module's own run() output for "created_time"; "created_time" is the same
# column's raw SQL name as it appears on a carved/recovered chat_history
# row instead (carving dumps the table's own column names verbatim). Both
# are Unix epoch milliseconds.
timestamp_fields = {"timestamp": "ms", "created_time": "ms"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'timestamp': {'meaning': 'Message time (LINE chat_history.created_time)',
                                 'event': 'direction',
                                 'app_name': 'LINE',
                                 'detail': ['conversation', 'sender', 'message', 'event']}}
timeline_skip = {'created_time': 'an older name for this value (deleted-records reports use it); '
                                 'not a column of this report'}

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
_LOC_SCALE = 1_000_000  # location_latitude/longitude are degrees * 1e6


def _parse_call_params(parameter):
    # 'parameter' is flat tab-separated key\tvalue\tkey\tvalue...
    if not parameter:
        return {}
    parts = parameter.split("\t")
    return dict(zip(parts[0::2], parts[1::2]))


# Artifact Viewer "Chat Groups": one entry per conversation, and a summary
# table of them (see ArtifactViewerMixin._art_chat_groups).
chat_groups = {"key": "raw_chat_id", "name": ["conversation"], "sent": ["Outgoing"], "system": ["System"], "media": ["attachment", "image_uri"], "time": "timestamp", "participants": ["sender"], "members": "chat_members", "deleted": {"recovered": ["True"]}, "call_pattern": r"\bcall\b", "call_field": "event", "type": "chat_type"}

def _line_chat_members(r, chat_members, chat_names, contact_names):
    """Everyone in the chat (Chat Groups summary only), as at extraction:
    "Me", then the 1:1 peer (chat_id is the peer's mid) or chat_member."""
    cid = r["chat_id"]
    members = [m for m in chat_members.get(cid, []) if m]
    if not members or members == [cid]:
        return f"Me, {chat_names.get(cid) or contact_names.get(cid) or cid}"
    return ", ".join(["Me"] + [contact_names.get(m) or m for m in members])

def run(paths):
    from artifact_runner import missing_ref_label, open_db_readonly

    conn = open_db_readonly(paths["naver_line"])

    # rowid fetched explicitly alongside chat_id -- chat_id itself is a
    # TEXT PRIMARY KEY (confirmed via PRAGMA table_info, not assumed), so
    # it is NOT chat's own real rowid the way an INTEGER PRIMARY KEY would
    # be; record_source's "Chat" entry needs the genuine rowid to cite the
    # correct bytes, not a guess.
    chat_rows = conn.execute("SELECT rowid, chat_id, chat_name FROM chat").fetchall()
    chat_names = {r["chat_id"]: r["chat_name"] for r in chat_rows}
    # Recipients (2026-10-24): a 1:1 chat's chat_id IS the peer's mid; a
    # group's members are chat_member (at extraction). The local user has no
    # mid in this database (from_mid is blank on their messages), so "Me".
    chat_members = {}
    for cid, mid in conn.execute("SELECT chat_id, mid FROM chat_member"):
        chat_members.setdefault(cid, []).append(mid)
    chat_rowid_by_chat_id = {r["chat_id"]: r["rowid"] for r in chat_rows}
    # contacts.m_id -> display name; empty on the extraction this was built
    # against (no contacts synced), but joined for cases where it isn't.
    contact_names = {r["m_id"]: (r["name"] or r["server_name"] or r["custom_name"])
                     for r in conn.execute("SELECT m_id, name, server_name, custom_name FROM contacts")
                     if r["name"] or r["server_name"] or r["custom_name"]}
    # reactions.server_message_id -> chat_history.server_id (both text form
    # of the same server-assigned message id); a message can have more than
    # one reaction (one per member), all listed in that row's reactions column.
    reactions_by_server_id = {}
    for r in conn.execute("SELECT server_message_id, reaction_type FROM reactions"):
        reactions_by_server_id.setdefault(str(r["server_message_id"]), []).append(r["reaction_type"])

    rows = conn.execute("""
        SELECT id, server_id, type, chat_id, from_mid, content, created_time,
               attachement_type, attachement_local_uri,
               location_name, location_address, location_latitude, location_longitude,
               parameter
        FROM chat_history
        ORDER BY chat_id, created_time, id
    """).fetchall()

    out = []
    for r in rows:
        conversation = chat_names.get(r["chat_id"]) or missing_ref_label("chat name", "chat_id", r["chat_id"])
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
        sender = (contact_names.get(r["from_mid"], missing_ref_label("contact record", "mid", r["from_mid"]))
                 if incoming else "[local user]")

        # message is chat_history.content exactly as stored. A call, a
        # location, an image or a contentless system row is named in event;
        # the details go in their own columns, never into the text.
        lat = r["location_latitude"] / _LOC_SCALE if r["location_latitude"] is not None else None
        lng = r["location_longitude"] / _LOC_SCALE if r["location_longitude"] is not None else None
        if r["type"] == _TYPE_CALL:
            params = _parse_call_params(r["parameter"])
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
        elif r["attachement_type"] == _ATTACH_LOCATION:
            event = "Location"
        elif r["attachement_type"] == _ATTACH_IMAGE:
            event = "Image"
        elif not r["content"]:
            # type 33 rows (e.g. the friend-added system event) carry no
            # content and no attachment — surface rather than silently drop.
            # Their from_mid is blank like a sent row's, but nobody sent
            # them: Direction is System, never Outgoing.
            event = f"System event, type {r['type']}"
            direction = "System"
        else:
            event = ""
        is_location = r["attachement_type"] == _ATTACH_LOCATION
        reacts = reactions_by_server_id.get(r["server_id"] or "")

        out.append({
            "conversation": conversation,
            "timestamp": r["created_time"],
            "sender": sender,
            "chat_members": _line_chat_members(r, chat_members, chat_names, contact_names),
            "chat_type": ("Group" if [m for m in chat_members.get(r["chat_id"], []) if m]
                          not in ([], [r["chat_id"]]) else "1:1"),
            "direction": direction,
            "message": r["content"],
            "event": event,
            "from_mid": r["from_mid"] or "",
            # "Image" on an image row even when no local file path is stored
            # (both image rows on the Android 14 test image), so Chat Groups
            # still counts it as media.
            "attachment": "Image" if r["attachement_type"] == _ATTACH_IMAGE else "",
            "image_uri": (r["attachement_local_uri"] or "") if r["attachement_type"] == _ATTACH_IMAGE else "",
            "location_name": (r["location_name"] or "") if is_location else "",
            "location_address": (r["location_address"] or "") if is_location else "",
            "latitude": lat if is_location else None,
            "longitude": lng if is_location else None,
            "reactions": ", ".join(str(x) for x in reacts) if reacts else "",
            "raw_message_id": r["id"],
            "raw_chat_id": r["chat_id"],
            "raw_chat_rowid": chat_rowid_by_chat_id.get(r["chat_id"]),
            "recovered": False,
            "source_table": "chat_history",
        })
    return out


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
                 'created_time and delivered_time are Unix milliseconds, as in the Line '
                 'report.\n'
                 '\n'
                 'Checked 2026-11-21 on the Josh Hickman Android 14 image: 0 records. Found '
                 'earlier (carried over from the Line report): on the extraction it was built '
                 'against naver_line has no WAL and its live pages held nothing recoverable; '
                 'the one deleted message there survived only in the full-text-search index '
                 '(see LINE — Recovered (full-text search index)).',
  'timestamp_fields': {'created_time': 'ms', 'delivered_time': 'ms'},
  'timeline_fields': {'created_time': {'meaning': 'created_time of a deleted or older chat_history '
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
                  'created_time',
                  'message',
                  'attachment_type',
                  'changed_fields',
                  'message (now)',
                  'how_found',
                  'copies'],
  'file_key': 'naver_line',
  'table': 'chat_history',
  'label': 'Message',
  'fields': {'id': 'message_id',
             'server_id': 'server_id',
             'chat_id': 'chat_id',
             'from_mid': 'from_mid',
             'type': 'type',
             'content': 'message',
             'created_time': 'created_time',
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
