"""Reports moved to the SQLite recipe whose edge cases no test image has:
each gives what its hand-written run() gave (checked against the old
scripts when written, 2026-12-20)."""
import sqlite3

from artifact_runner import load_artifacts


def _report(platform, name):
    return dict(load_artifacts(platform)[0])[name]


def _db(path, sql):
    con = sqlite3.connect(path)
    con.executescript(sql)
    con.commit()
    con.close()
    return str(path)


def test_life360_direction_and_sender_name(tmp_path):
    db = _db(tmp_path / 'm.sqlite', """
        CREATE TABLE ZCHATMESSAGE (Z_PK INTEGER PRIMARY KEY, ZDATE REAL, ZMESSAGETEXT TEXT,
          ZMESSAGETYPE TEXT, ZISLOCALLYDELETED INTEGER, ZSENDER INTEGER, ZTHREAD INTEGER,
          ZMESSAGEID TEXT, ZCLIENTMESSAGEID TEXT);
        CREATE TABLE ZCHATMEMBER (Z_PK INTEGER PRIMARY KEY, ZFIRSTNAME TEXT, ZLASTNAME TEXT,
          ZPHONE TEXT, ZISLOGGEDINUSER INTEGER);
        CREATE TABLE ZCHATMESSAGETHREAD (Z_PK INTEGER PRIMARY KEY, ZTHREADID TEXT, ZCIRCLE INTEGER);
        CREATE TABLE ZCHATCIRCLE (Z_PK INTEGER PRIMARY KEY, ZNAME TEXT);
        INSERT INTO ZCHATCIRCLE VALUES (1, 'Family');
        INSERT INTO ZCHATMESSAGETHREAD VALUES (1, 'th-1', 1);
        INSERT INTO ZCHATMEMBER VALUES (1, 'Ann', 'Lee', '+1555', 1), (2, NULL, 'Bo', NULL, 0),
          (3, '', '', NULL, NULL);
        INSERT INTO ZCHATMESSAGE VALUES (1, 700000000.5, 'hi', 'text', 0, 1, 1, 'm1', 'c1'),
          (2, 700000001, 'yo', 'text', 1, 2, 1, 'm2', NULL),
          (3, 700000002, NULL, 'photo', NULL, NULL, 9, NULL, NULL),
          (4, 700000003, 'x', 'text', 0, 3, 1, 'm4', NULL);
    """)
    rows = _report('ios', 'life360_messages').run({'messaging': db})
    assert rows[0] == {'timestamp': 700000000.5, 'direction': 'Outgoing', 'sender': 'Ann Lee',
                       'sender_phone': '+1555', 'message': 'hi', 'message_type': 'text',
                       'circle': 'Family', 'deleted_in_app': 'No', 'thread_id': 'th-1',
                       'life360_message_id': 'm1', 'client_message_id': 'c1', 'sender_id': 1,
                       'thread_pk': 1, 'raw_pk': 1, 'source_table': 'ZCHATMESSAGE'}
    assert [(r['direction'], r['sender'], r['deleted_in_app']) for r in rows[1:]] == [
        ('Incoming', 'Bo', 'Yes'), ('', '', None), ('', '', 'No')]


def test_google_messages_deleted_conversation_names(tmp_path):
    db = _db(tmp_path / 'bugle_db', """
        CREATE TABLE conversations (_id INTEGER PRIMARY KEY);
        CREATE TABLE participants (_id INTEGER PRIMARY KEY, display_destination TEXT,
          normalized_destination TEXT, full_name TEXT);
        CREATE TABLE participants_audit_log (_id INTEGER PRIMARY KEY, participant_id INT,
          operation_datetime INT, display_destination TEXT, normalized_destination TEXT,
          full_name TEXT);
        CREATE TABLE conversation_to_participants_audit_log (_id INTEGER PRIMARY KEY AUTOINCREMENT,
          conversation_id INT, participant_id INT, operation_datetime INT, operation_type INT);
        INSERT INTO conversations VALUES (1);
        INSERT INTO participants VALUES (5, '', '+155', ''), (6, NULL, NULL, NULL);
        INSERT INTO participants_audit_log VALUES (1, 7, 10, 'old7', NULL, NULL),
          (2, 7, 20, '', NULL, 'New7');
        INSERT INTO conversation_to_participants_audit_log
          (conversation_id, participant_id, operation_datetime, operation_type) VALUES
          (1, 5, 1, 1), (3, 7, 50, 1), (3, 5, 40, 1), (3, 6, 40, 3), (3, 9, 60, 3), (3, 5, 30, 3);
    """)
    rows = _report('android', 'google_messages_deleted_conversations').run({'bugle_db': db})
    assert len(rows) == 1
    row = rows[0]
    assert row['conversation_with'] == ('+155, [participant _id=6, no destination on file], New7, '
                                        '[participant _id=9, no surviving record]')
    assert (row['first_audit_event'], row['last_audit_event'], row['audit_event_count'],
            row['raw_first_audit_id'], row['raw_last_audit_id'], row['recovered']) == (
        30, 60, 5, 6, 5, True)


def test_burner_sender_direction_and_contact_names(tmp_path):
    messages = _db(tmp_path / 'messages.db', """
        CREATE TABLE DbMessage (id TEXT, burnerId TEXT, contactId TEXT, dateCreated INT,
          direction TEXT, type TEXT, state TEXT, isRead INT, mediaUrl TEXT, text TEXT);
        INSERT INTO DbMessage VALUES
          ('1', 'b1', '+1', 5, 'Outbound', 'Text', NULL, 1, NULL, 'hi'),
          ('2', 'bX', '+2', 6, 'Outbound', 'Voice', 'CallCompleted', 0, '', NULL),
          ('3', 'b2', '+3', 7, 'Inbound', 'Text', '', NULL, 'http://x/y.png', 'pic'),
          ('4', 'b1', NULL, 8, 'Sideways', 'Voice', '', 2, NULL, 'q');
    """)
    main = _db(tmp_path / 'main.db', """
        CREATE TABLE BurnerEntity (value TEXT, id TEXT PRIMARY KEY, phoneNumber TEXT NOT NULL);
        CREATE TABLE ContactEntity (value TEXT, burnerIds TEXT, contactName TEXT,
          id TEXT PRIMARY KEY, phoneNumber TEXT);
        INSERT INTO BurnerEntity VALUES ('', 'b1', '+999'), ('', 'b2', '');
        INSERT INTO ContactEntity VALUES ('', '', 'Al', 'c1', '+1'), ('', '', 'Al2', 'c2', '+1'),
          ('', '', '', 'c3', '+1');
    """)
    rows = _report('android', 'burner').run({'messages': messages, 'main': main,
                                             '_zip_names': frozenset()})
    assert [(r['chat_members'], r['conversation'], r['sender'], r['direction'], r['event'],
             r['read']) for r in rows] == [
        ('Me (burner +999), Al2', 'Al2', '+999', 'Outgoing', '', True),
        ('Me, +2', '+2', '[no burner record — raw burnerId=bX]', 'Outgoing',
         'Call, CallCompleted', False),
        ('Me, +3', '+3', '+3', 'Incoming', 'Media', False),
        ('Me (burner +999), [unknown contact]', None, '[unknown contact]',
         "[unrecognized direction: 'Sideways']", 'Call', True)]
    assert rows[2]['media_link'] == ''
