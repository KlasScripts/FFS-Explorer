name = "Google Messages — Recovered (deleted conversations)"
description = ("Google Messages (bugle_db) hard-deletes a conversation by "
              "cascading through messages/parts, and on the case this was "
              "built against those tables' freed bytes are actively zeroed "
              "at delete time (PRAGMA secure_delete = FAST, confirmed by "
              "inspecting the freed page ranges directly) — message CONTENT "
              "is not recoverable, and this report does not attempt to "
              "carve any (see the main \"Google Messages (SMS/MMS/RCS)\" "
              "report's notes). What does survive is conversation-level "
              "metadata: conversation_to_participants_audit_log and "
              "conversation_participants_audit_log are plain audit tables "
              "with no cascade foreign key to conversations, so they still "
              "hold every conversation_id that ever existed, including ones "
              "now gone from the live conversations table. This report "
              "lists exactly that gap — conversation_ids present in the "
              "audit trail but absent from conversations — with who the "
              "conversation was with (resolved from the live participants "
              "table, still present since participants aren't cascade-"
              "deleted) and the first/last audit timestamps. Row count is "
              "expected to be 0 on a case with no deleted conversations; a "
              "0-row report here is a checked negative, not a skipped "
              "check. This is a different recovery mechanism from the "
              "freeblock/WAL/header-signature carving used for other "
              "apps' companion reports (Burner, LINE) — it reconstructs "
              "from surviving relational rows in the live database, not "
              "from raw page bytes, so it has no recoverable_tables "
              "declaration and does not go through sqlite_carve.")
app_path = "data/data/com.google.android.apps.messaging"
files = {
    "bugle_db": "databases/bugle_db",
}
optional_files = {
    "bugle_db_wal": "databases/bugle_db-wal",
    "bugle_db_shm": "databases/bugle_db-shm",
}

# Raw values (never a formatted string) so the Report table can display
# them per the case's timestamp-display setting. Both are this module's
# own fields (no carving/recoverable_tables involved here at all — see
# description above), Unix epoch milliseconds.
timestamp_fields = {"first_audit_event": "ms", "last_audit_event": "ms"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'first_audit_event': {'meaning': 'First audit record of a conversation that is '
                                                    'no longer in the database',
                                         'event_name': 'Deleted conversation: first audit record',
                                         'app_name': 'Google Messages',
                                         'detail': ['conversation_with', 'message_content'],
                                         'caution': "From the app's own audit log; what each audit "
                                                    'record marks is described in the report '
                                                    'notes.'},
                   'last_audit_event': {'meaning': 'Last audit record of a conversation that is no '
                                                   'longer in the database',
                                        'event_name': 'Deleted conversation: last audit record',
                                        'app_name': 'Google Messages',
                                        'detail': ['conversation_with', 'message_content']}}

# Checked directly against the real schema before declaring this (PRAGMA
# table_info), not assumed: conversation_to_participants_audit_log._id is
# a genuine INTEGER PRIMARY KEY AUTOINCREMENT column (a real rowid alias).
# One report row here summarizes potentially MANY real audit-log rows for
# one conversation_id (audit_event_count) -- there is no single row that
# "is" the conversation the way a live message row is one row of one
# table, so this cites the two audit rows the report's own visible
# first_audit_event/last_audit_event fields already correspond to,
# directly and non-arbitrarily, rather than an arbitrary "first"
# participant the way google_messages.py's Part entry does (there is no
# single obviously-representative participant here — parties is a real
# list of however many people were ever on the conversation).
hidden_fields = ["raw_first_audit_id", "raw_last_audit_id"]
record_source = [
    {"label": "First Audit Event", "file_key": "bugle_db",
     "table": "conversation_to_participants_audit_log",
     "rowid_fields": ["raw_first_audit_id"]},
    {"label": "Last Audit Event", "file_key": "bugle_db",
     "table": "conversation_to_participants_audit_log",
     "rowid_fields": ["raw_last_audit_id"]},
]


sql_file = "bugle_db"
# One row per conversation_id in the audit trail but not in conversations:
# its first and last audit records (by time, then _id), how many there
# are, and who it was with: each participant, by _id, named from the live
# participants table, else from its own latest audit record.
#
# operation_type 1/3 line up with join/leave in every case checked on this
# extraction (paired 1-then-3 per participant, and a conversation missing
# its own follow-up "1" after the last "3" is exactly the set that's
# actually gone), but this is inferred from the audit table's own column
# names (rcs_group_join_status) and observed pairing, not a documented
# enum, so it's reported as "first/last audit event" rather than asserted
# as create/delete.
sql_query = """
    WITH gone AS (
        SELECT * FROM conversation_to_participants_audit_log
        WHERE conversation_id NOT IN (SELECT _id FROM conversations)
    ),
    ends AS (
        SELECT conversation_id, COUNT(*) AS audit_event_count,
               (SELECT _id FROM gone f WHERE f.conversation_id = g.conversation_id
                ORDER BY f.operation_datetime, f._id LIMIT 1) AS first_id,
               (SELECT _id FROM gone l WHERE l.conversation_id = g.conversation_id
                ORDER BY l.operation_datetime DESC, l._id DESC LIMIT 1) AS last_id
        FROM gone g GROUP BY conversation_id
    ),
    parties AS (
        SELECT DISTINCT a.conversation_id, a.participant_id,
               CASE WHEN p._id IS NOT NULL THEN
                        COALESCE(NULLIF(p.full_name, ''), NULLIF(p.display_destination, ''),
                                 NULLIF(p.normalized_destination, ''),
                                 '[participant _id=' || a.participant_id || ', no destination on file]')
                    ELSE COALESCE(
                        (SELECT COALESCE(NULLIF(h.full_name, ''), NULLIF(h.display_destination, ''),
                                         NULLIF(h.normalized_destination, ''))
                         FROM participants_audit_log h WHERE h.participant_id = a.participant_id
                         ORDER BY h.operation_datetime DESC LIMIT 1),
                        '[participant _id=' || a.participant_id || ', no surviving record]')
               END AS party
        FROM gone a LEFT JOIN participants p ON p._id = a.participant_id
    )
    SELECT e.conversation_id AS conversation_id,
           (SELECT group_concat(party, ', ') FROM
                (SELECT party FROM parties WHERE parties.conversation_id = e.conversation_id
                 ORDER BY participant_id)) AS conversation_with,
           f.operation_datetime AS first_audit_event, l.operation_datetime AS last_audit_event,
           e.audit_event_count AS audit_event_count,
           '[not recoverable — secure_delete zeroed the freed bytes, see report description]'
               AS message_content,
           1 AS recovered, 'conversation_to_participants_audit_log' AS source_table,
           e.first_id AS raw_first_audit_id, e.last_id AS raw_last_audit_id
    FROM ends e
    JOIN gone f ON f._id = e.first_id
    JOIN gone l ON l._id = e.last_id
"""
sql_labels = {"recovered": ("recovered", {1: True})}
