name = "Life360 — Messages (iOS)"
description = (
    "Life360 chat messages still in Messaging.sqlite (iOS), table ZCHATMESSAGE, with the "
    "sender's name and phone from ZCHATMEMBER (ZSENDER = Z_PK) and the circle's name from "
    "ZCHATCIRCLE through the thread (ZTHREAD -> ZCHATMESSAGETHREAD.ZCIRCLE). Direction is "
    "Outgoing when the sender is the member the app marks as the logged-in user "
    "(ZISLOGGEDINUSER = 1), as in the deleted report, where it was right on all 30 "
    "documented messages. deleted_in_app is the app's own deleted flag (ZISLOCALLYDELETED).\n\n"
    "Not checked on live rows: on the only test image (Josh Hickman iOS 17) the table held no "
    "live messages, every message was recovered from the WAL. The columns and joins are the "
    "ones the deleted report was checked with; this report lists nothing on that image. "
    "Deleted and changed messages are in its Deleted & changed report."
)

# Messaging.sqlite: Life360's own container (com.life360.safetymap),
# Library/Application Support/ (Core Data). Schema read 2026-12-18 on the
# Hickman iOS 17 copy: ZCHATMESSAGE.ZSENDER -> ZCHATMEMBER.Z_PK (one member
# row per person per circle), ZTHREAD -> ZCHATMESSAGETHREAD.Z_PK, whose
# ZCIRCLE -> ZCHATCIRCLE.Z_PK (ZNAME "Family", "Our DFiR Fam").
category = "Chats & Messaging"
app_bundle_id = "com.life360.safetymap"
files = {
    "messaging": "Library/Application Support/Messaging.sqlite",
}
# The -wal and -journal are extracted beside it by the runner (A-96).

timestamp_fields = {"timestamp": "cocoa_s"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'timestamp': {'meaning': 'Message time (Life360 ZMESSAGE.ZDATE)',
                                 'event': 'direction',
                                 'app_name': 'Life360',
                                 'detail': ['sender', 'message', 'circle'],
                                 'caution': 'Whether this is when the message was sent or when it '
                                            'reached this phone is not established.'}}
core_fields = ["timestamp", "direction", "sender", "message", "circle", "deleted_in_app"]
hidden_fields = ["raw_pk", "sender_id", "thread_pk", "source_table"]
record_source = {
    "label": "Message",
    "file_key": "messaging",
    "table": "ZCHATMESSAGE",
    "rowid_fields": ["raw_pk"],
}
chat_groups = {"key": "thread_pk", "name": ["circle"], "sent": ["Outgoing"],
               "time": "timestamp", "participants": ["sender"]}


def run(paths):
    from artifact_runner import open_db_readonly

    conn = open_db_readonly(paths["messaging"])
    try:
        rows = conn.execute("""
            SELECT m.Z_PK, m.ZDATE, m.ZMESSAGETEXT, m.ZMESSAGETYPE, m.ZISLOCALLYDELETED,
                   m.ZSENDER, m.ZTHREAD, m.ZMESSAGEID, m.ZCLIENTMESSAGEID,
                   s.ZFIRSTNAME, s.ZLASTNAME, s.ZPHONE, s.ZISLOGGEDINUSER,
                   t.ZTHREADID, c.ZNAME AS circle
            FROM ZCHATMESSAGE m
            LEFT JOIN ZCHATMEMBER s ON s.Z_PK = m.ZSENDER
            LEFT JOIN ZCHATMESSAGETHREAD t ON t.Z_PK = m.ZTHREAD
            LEFT JOIN ZCHATCIRCLE c ON c.Z_PK = t.ZCIRCLE
            ORDER BY m.ZDATE, m.Z_PK
        """).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        name = " ".join(p for p in (r["ZFIRSTNAME"], r["ZLASTNAME"]) if p)
        if r["ZSENDER"] is None or r["ZISLOGGEDINUSER"] is None:
            direction = ""          # no sender row: not guessed
        else:
            direction = "Outgoing" if r["ZISLOGGEDINUSER"] == 1 else "Incoming"
        flag = r["ZISLOCALLYDELETED"]
        out.append({
            "timestamp": r["ZDATE"],
            "direction": direction,
            "sender": name,
            "sender_phone": r["ZPHONE"],
            "message": r["ZMESSAGETEXT"],
            "message_type": r["ZMESSAGETYPE"],
            "circle": r["circle"],
            "deleted_in_app": {1: "Yes", 0: "No"}.get(flag, flag),
            "thread_id": r["ZTHREADID"],
            "life360_message_id": r["ZMESSAGEID"],
            "client_message_id": r["ZCLIENTMESSAGEID"],
            "sender_id": r["ZSENDER"],
            "thread_pk": r["ZTHREAD"],
            "raw_pk": r["Z_PK"],
            "source_table": "ZCHATMESSAGE",
        })
    return out


# Deleted and changed messages (ASSUMPTIONS.md A-95). Was its own script,
# life360_deleted_messages.py, while there was no live report; the script
# name, columns and recovery are unchanged.
# Messaging.sqlite: Life360's own container (com.life360.safetymap),
# Library/Application Support/ (Core Data). Checked 2026-11-17 on the Josh
# Hickman iOS 17 image against his documented actions
# (test_data/josh_hickman_ios17):
#   - ZCHATMESSAGE holds no live rows; 247 records recovered from WAL frames
#     are 33 messages under 46 distinct ZMESSAGEID values (13 records of
#     sent messages hold the client id, ZCLIENTMESSAGEID, before the
#     server's id replaces it).
#   - ZDATE is a Core Data time (seconds since 2001): the messages fall on
#     the documented dates; 30 of 31 documented sent/received messages are
#     recovered at their documented minute (not: the last one, 09:57).
#   - Direction: Outgoing when ZSENDER is a ZCHATMEMBER row with
#     ZISLOGGEDINUSER = 1 (one such member per circle): right on all 30.
#   - ZISLOCALLYDELETED = 1 is the app's deleted flag: it is set in a later
#     version of exactly the two messages documented as deleted (received
#     15:54 deleted 15:56, received 09:46 deleted 09:50, US Eastern) and of
#     no other message.
deleted_tables = [{'script': 'life360_deleted_messages',
  'name': 'Life360 — Deleted & Changed Messages (iOS)',
  'description': 'Life360 chat messages recovered from Messaging.sqlite (iOS) that are no longer '
                 'in its message table, or that changed after they were stored. On the test image '
                 'the table held no live messages at all: every message is recovered, from WAL '
                 'frames. So "Deleted" here means not in the table now, which is not by itself '
                 "proof that the user deleted it; the app's own deleted flag (deleted_in_app) is "
                 'what marks a message the app recorded as deleted, and both documented deletions '
                 'carry it. Each row is the record as found, not joined to members or threads: '
                 'sender_id and thread_id are the stored ids. Direction is Outgoing when the '
                 'sender is a member the app marks as the logged-in user.\n'
                 '\n'
                 'Live messages are in Life360 — Messages (iOS). Checked against documented '
                 'actions on a test image; see the notes page.',
  'timestamp_fields': {'timestamp': 'cocoa_s'},
  'timeline_fields': {'timestamp': {'meaning': 'ZDATE of a deleted or older ZCHATMESSAGE record '
                                               '(Message)',
                                    'event': 'status',
                                    'app_name': 'Life360',
                                    'caution': 'A recovered record: see its Status and How Found. '
                                               'What the column records is as in the main report.'}},
  'core_fields': ['status',
                  'timestamp',
                  'direction',
                  'message',
                  'deleted_in_app',
                  'changed_fields',
                  'how_found',
                  'copies'],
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
                    'copy_locations'],
  'file_key': 'messaging',
  'table': 'ZCHATMESSAGE',
  'label': 'Message',
  'fields': {'ZDATE': 'timestamp',
             'ZMESSAGETEXT': 'message',
             'ZISLOCALLYDELETED': 'deleted_in_app',
             'ZMESSAGETYPE': 'message_type',
             'ZSENDER': 'sender_id',
             'ZTHREAD': 'thread_id',
             'ZPHOTO': 'photo_id',
             'ZLOCATION': 'location_id',
             'ZACTION': 'action',
             'ZMESSAGEID': 'life360_message_id',
             # the app's own id before the server's: a message's records can
             # carry either (13 of the 46 ids on the test image are these)
             'ZCLIENTMESSAGEID': 'client_message_id'},
  # A version matters when the text, the sender, the thread, the kind or
  # the app's deleted flag changed. Not ZISREAD / ZSENTSTATUSASINTEGER: they
  # change as a message is read and sent.
  'version_fields': ['ZMESSAGETEXT', 'ZSENDER', 'ZTHREAD', 'ZMESSAGETYPE', 'ZISLOCALLYDELETED'],
  'labels': {'ZISLOCALLYDELETED': {1: 'Yes', 0: 'No'}},
  'derived': {'direction': {'from': 'ZSENDER',
                            'in': {'table': 'ZCHATMEMBER',
                                   'column': 'Z_PK',
                                   'where': 'ZISLOGGEDINUSER = 1'},
                            'then': 'Outgoing',
                            'else': 'Incoming'}}}]
