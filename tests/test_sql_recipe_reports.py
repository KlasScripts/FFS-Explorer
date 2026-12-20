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


_GROUPME = """
    CREATE TABLE chats (_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT UNIQUE, name TEXT);
    CREATE TABLE groups (_id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT UNIQUE, name TEXT);
    CREATE TABLE members (group_id TEXT, user_id TEXT, nickname TEXT);
    CREATE TABLE messages (_id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT,
      message_id TEXT, created_at INT, sender_id TEXT, sender_type TEXT, name TEXT,
      message_text TEXT, is_system INT, favorited_by TEXT, photo_url TEXT, location_lat REAL,
      location_lng REAL, location_name TEXT, reply_id TEXT, deleted_at INT, deletion_actor TEXT,
      system_event_type TEXT, event TEXT);
"""


def test_groupme_owner_from_groups_only_and_tombstones(tmp_path):
    db = _db(tmp_path / 'groupme.db', _GROUPME + """
        INSERT INTO groups (group_id, name) VALUES ('g1', ''), ('g2', 'Team');
        INSERT INTO members VALUES ('g1', 'u1', 'Me1'), ('g1', 'u2', NULL), ('g2', 'u1', 'Me1');
        INSERT INTO messages (conversation_id, created_at, sender_id, name, message_text,
          favorited_by, photo_url, system_event_type, event, deleted_at, deletion_actor) VALUES
          ('g1', 1, 'u1', 'A', 'hi', 'u2,,u3', NULL, NULL, NULL, NULL, NULL),
          ('g2', 2, 'u1', '', NULL, NULL, 'http://p', NULL, NULL, 5, 'sender'),
          ('g2', 3, 'system', NULL, 'call', '', '', 'group.call.ended',
           '{"data":{"call_duration":98000}}', NULL, NULL),
          ('zz', 5, NULL, NULL, '?', NULL, NULL, NULL, NULL, NULL, NULL);
    """)
    rows = _report('android', 'groupme').run({'groupme': db})
    assert [(r['conversation'], r['sender'], r['chat_members'], r['direction'], r['event'],
             r['liked_by']) for r in rows] == [
        ('[group, raw group_id=g1]', 'A', 'Me (Me1), [user_id u2]', 'Outgoing', '',
         'raw user_id u2, raw user_id u3'),
        ('Team', '[no name — raw sender_id=u1]', 'Me (Me1), [group members not recorded]',
         'Outgoing', 'Photo', ''),
        ('Team', '[no name — raw sender_id=system]', 'Me (Me1), [group members not recorded]',
         'System', 'Call ended, 98.0 s', ''),
        ('[no chat/group record — raw conversation_id=zz]', '[no name — raw sender_id=None]',
         'Me (Me1), [group members not recorded]', 'Incoming', '', '')]
    assert (rows[1]['deleted_at'], rows[1]['deletion_actor']) == (5, 'sender')
    assert 'deleted_at' not in rows[0]
    assert rows[0]['recovered'] is False


def test_groupme_owner_from_a_dm(tmp_path):
    db = _db(tmp_path / 'groupme.db', _GROUPME + """
        INSERT INTO chats (user_id, name) VALUES ('u9', NULL);
        INSERT INTO groups (group_id, name) VALUES ('g1', 'G');
        INSERT INTO members VALUES ('g1', 'u1', 'Owner'), ('g1', 'u9', 'Nine');
        INSERT INTO messages (conversation_id, created_at, sender_id, name, message_text) VALUES
          ('u9', 1, 'u9', 'Nine', 'a'), ('u9', 2, 'u1', 'Own', 'b'), ('g1', 3, 'u9', 'Nine', 'c');
    """)
    rows = _report('android', 'groupme').run({'groupme': db})
    assert [(r['conversation'], r['chat_members'], r['chat_type'], r['direction']) for r in rows] == [
        ('G', 'Me (Owner), Nine', 'Group', 'Incoming'),
        ('[DM with raw user_id=u9]', 'Me (Owner), [DM with raw user_id=u9]', '1:1', 'Incoming'),
        ('[DM with raw user_id=u9]', 'Me (Owner), [DM with raw user_id=u9]', '1:1', 'Outgoing')]


def _viber(tmp_path, new):
    return _db(tmp_path / f'viber_{new}', f"""
        CREATE TABLE participants (_id INTEGER PRIMARY KEY, conversation_id INT, participant_info_id INT);
        CREATE TABLE participants_info (_id INTEGER PRIMARY KEY, contact_name TEXT, viber_name TEXT,
          number TEXT, member_id TEXT {', participant_type INT' if new else ''});
        CREATE TABLE messages (_id INTEGER PRIMARY KEY, conversation_id INT, participant_id INT,
          send_type INT, msg_date INT, body TEXT, extra_mime INT, extra_duration INT,
          location_lat INT, location_lng INT, likes_count INT, my_reaction INT, deleted INT
          {', extra_uri TEXT' if new else ''});
        INSERT INTO participants_info VALUES (1, NULL, '', '+1', 'm1' {', 0' if new else ''}),
          (2, 'Bob', NULL, NULL, NULL {', 1' if new else ''}), (3, NULL, NULL, NULL, NULL {', 1' if new else ''});
        INSERT INTO participants VALUES (10, 1, 1), (11, 1, 2), (12, 2, 1), (13, 2, 2), (14, 2, 3);
        INSERT INTO messages VALUES
          (1, 1, 10, 1, 100, 'outgoing_call', 1002, 125, NULL, NULL, 0, 0, 0 {', NULL' if new else ''}),
          (2, 1, 11, 0, 101, 'CONTENT://x', 0, NULL, 0, 10000000, 3, 0, 0 {', NULL' if new else ''}),
          (3, 2, 99, 7, 102, 'content://y', NULL, NULL, NULL, NULL, NULL, 0, 0 {', NULL' if new else ''}),
          (4, 9, 14, 1, 103, 'hi', 1002, 0, NULL, NULL, '', 0, 0 {', NULL' if new else ''});
    """)


def test_viber_newer_and_older_schemas(tmp_path):
    for new, owner, chat_type in ((True, 'Me (+1)', '1:1'), (False, 'Me, +1', 'Group')):
        rows = _report('android', 'viber').run({'viber_messages': _viber(tmp_path, new),
                                                '_zip_names': frozenset()})
        assert [(r['conversation'], r['sender'], r['direction'], r['event'], r['latitude'],
                 r['likes'], r['media_uri']) for r in rows] == [
            ('+1, Bob', '+1', 'Outgoing', 'Outgoing audio call, 2:05', None, '', ''),
            ('+1, Bob', 'Bob', 'Incoming', 'Location', 0.0, 3, ''),
            ('+1, Bob, [unresolved participant]', '[no participant record — raw participant_id=99]',
             7, 'Media', None, '', 'content://y'),
            ('[no participant records — raw conversation_id=9]', '[unresolved participant]',
             'Outgoing', 'Call', None, '', '')]
        assert (rows[0]['chat_members'], rows[0]['chat_type']) == (f'{owner}, Bob', chat_type)


def test_line_android_contacts_reactions_and_calls(tmp_path):
    db = _db(tmp_path / 'naver_line', """
        CREATE TABLE contacts (m_id TEXT PRIMARY KEY, name TEXT, server_name TEXT, custom_name TEXT);
        CREATE TABLE reactions (server_message_id INTEGER NOT NULL, member_id TEXT NOT NULL,
          chat_id TEXT, reaction_time_millis INT, reaction_type TEXT NOT NULL,
          PRIMARY KEY (server_message_id, member_id));
        CREATE TABLE chat (chat_id TEXT PRIMARY KEY, chat_name TEXT);
        CREATE TABLE chat_member (chat_id TEXT, mid TEXT, created_time TEXT);
        CREATE TABLE chat_history (id INTEGER PRIMARY KEY, server_id TEXT, type INT, chat_id TEXT,
          from_mid TEXT, content TEXT, created_time INT, attachement_type INT,
          attachement_local_uri TEXT, location_name TEXT, location_address TEXT,
          location_latitude INT, location_longitude INT, parameter TEXT);
        INSERT INTO contacts VALUES ('u1', '', 'Srv', NULL), ('u2', NULL, NULL, NULL), ('u3', 'Ann', NULL, NULL);
        INSERT INTO chat VALUES ('u1', ''), ('g1', 'Grp');
        INSERT INTO chat_member VALUES ('g1', 'u1', 1), ('g1', 'u3', 2), ('g1', '', 3), ('u1', 'u1', 1);
        INSERT INTO reactions VALUES (55, 'b', 'g1', 1, '2'), (55, 'a', 'g1', 2, '5'), (56, 'a', 'g1', 3, '1');
        INSERT INTO chat_history VALUES
          (1, '55', 1, 'g1', 'u3', 'hey', 10, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
          (2, '56', 4, 'u1', '', NULL, 11, NULL, NULL, NULL, NULL, NULL, NULL,
           'TYPE' || char(9) || 'V' || char(9) || 'RESULT' || char(9) || 'CANCELED' || char(9) || 'DURATION' || char(9) || '65000'),
          (3, NULL, 33, 'u1', NULL, NULL, 12, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
          (4, 'x', 1, 'zz', 'u2', '', 13, 15, NULL, 'Park', NULL, 59123456, 10654321, NULL);
    """)
    rows = _report('android', 'line').run({'naver_line': db})
    assert [(r['conversation'], r['sender'], r['chat_members'], r['chat_type'], r['direction'],
             r['event'], r['latitude'], r['reactions']) for r in rows] == [
        ('Grp', 'Ann', 'Me, Srv, Ann', 'Group', 'Incoming', '', None, '2, 5'),
        ('[no chat name — raw chat_id=u1]', '[local user]', 'Me, Srv', '1:1', 'Outgoing',
         'Outgoing video call, 1:05, result CANCELED', None, '1'),
        ('[no chat name — raw chat_id=u1]', '[local user]', 'Me, Srv', '1:1', 'System',
         'System event, type 33', None, ''),
        ('[no chat name — raw chat_id=zz]', '[no contact record — raw mid=u2]', 'Me, zz', '1:1',
         'Incoming', 'Location', 59.123456, '')]


def test_google_photos_labels_grouped_by_type(tmp_path):
    db = _db(tmp_path / 'gphotos0.db', """
        CREATE TABLE local_media (_id INTEGER PRIMARY KEY, dedup_key TEXT, filepath TEXT,
          filename TEXT, mime_type TEXT, media_store_id INTEGER, utc_timestamp INTEGER);
        CREATE TABLE search_clusters (_id INTEGER PRIMARY KEY, type INTEGER, chip_id TEXT, label TEXT);
        CREATE TABLE search_results (search_cluster_id INTEGER, dedup_key TEXT);
        INSERT INTO local_media VALUES (1, 'k1', '/storage/emulated/0/DCIM/a.jpg', 'a.jpg',
          'image/jpeg', 5, 1700000000000), (2, 'k2', '/storage/emulated/0/b.png', 'b.png',
          'image/png', 6, 1700000001000);
        INSERT INTO search_clusters VALUES (1, 2, '/m/01xyhv', 'Suit'), (2, 16, 'AF1', 'Receipts'),
          (3, 1, '0x5f', 'Holly Springs'), (4, 4, NULL, NULL), (5, 0, '16777217', 'Ann'),
          (6, 14, '/m/01zbnw', 'Screenshots');
        INSERT INTO search_results VALUES (1, 'k1'), (3, 'k1'), (4, 'k1'), (5, 'k1'),
          (2, 'k2'), (6, 'k2');
    """)
    rows = _report('android', 'google_photos_labels').run({'photos': db})
    got = [{k: r[k] for k in ('path', 'things', 'thing_ids', 'documents', 'functional', 'places',
                              'people_groups', 'people_names', 'unknown_groups', 'caption', 'location_source')}
           for r in rows]
    assert got == [
        {'path': '/storage/emulated/0/DCIM/a.jpg', 'things': 'Suit', 'thing_ids': '/m/01xyhv',
         'documents': None, 'functional': None, 'places': 'Holly Springs', 'people_groups': 1,
         'people_names': 'Ann', 'unknown_groups': 1, 'caption': None,      # caption: an older schema
         'location_source': None},                                         # no remote_media: second query
        {'path': '/storage/emulated/0/b.png', 'things': None, 'thing_ids': None,
         'documents': 'Screenshots', 'functional': 'Receipts', 'places': None, 'people_groups': 0,
         'people_names': None, 'unknown_groups': 0, 'caption': None, 'location_source': None}]


def test_google_photos_location_source_codes(tmp_path):
    db = _db(tmp_path / 'gphotos0.db', """
        CREATE TABLE local_media (_id INTEGER PRIMARY KEY, dedup_key TEXT, filepath TEXT, filename TEXT,
          mime_type TEXT, media_store_id INTEGER, utc_timestamp INTEGER);
        CREATE TABLE search_clusters (_id INTEGER PRIMARY KEY, type INTEGER, chip_id TEXT, label TEXT);
        CREATE TABLE search_results (search_cluster_id INTEGER, dedup_key TEXT);
        CREATE TABLE remote_media (_id INTEGER PRIMARY KEY, dedup_key TEXT, latitude REAL, longitude REAL,
          inferred_latitude REAL, inferred_longitude REAL, location_source INTEGER);
        INSERT INTO local_media VALUES (1, 'k1', '/storage/emulated/0/a.jpg', 'a', 'image/jpeg', 1, 1),
          (2, 'k2', '/storage/emulated/0/b.jpg', 'b', 'image/jpeg', 2, 2),
          (3, 'k3', '/storage/emulated/0/c.jpg', 'c', 'image/jpeg', 3, 3);
        INSERT INTO remote_media (dedup_key, latitude, longitude, inferred_latitude, inferred_longitude,
          location_source) VALUES ('k1', 35.6, -78.7, 35.6, -78.7, 2), ('k2', NULL, NULL, 35.7, -78.8, 3),
          ('k3', 44.0, -73.0, NULL, NULL, 1);
    """)
    rows = _report('android', 'google_photos_labels').run({'photos': db})
    assert [(r['location_source'], r['latitude'], r['inferred_latitude']) for r in rows] == [
        ('EXIF', 35.6, 35.6), ('Inferred by Google', None, 35.7), ('Set by the user', 44.0, None)]


def test_media_store_source_worked_out_rules(tmp_path):
    db = _db(tmp_path / 'external.db', """
        CREATE TABLE files (_id INTEGER PRIMARY KEY, _data TEXT, _display_name TEXT, media_type INTEGER,
          mime_type TEXT, _size INTEGER, owner_package_name TEXT, date_added INTEGER, date_modified INTEGER,
          datetaken INTEGER, date_expires INTEGER, is_trashed INTEGER, is_pending INTEGER, is_favorite INTEGER,
          is_download INTEGER, download_uri TEXT, referer_uri TEXT, width INTEGER, height INTEGER,
          orientation INTEGER, duration INTEGER, latitude REAL, longitude REAL, relative_path TEXT,
          volume_name TEXT, generation_added INTEGER, generation_modified INTEGER, format INTEGER);
        INSERT INTO files (_id, _data, owner_package_name, download_uri, relative_path, format, is_download) VALUES
          (1, '/storage/emulated/0/DCIM/Restored/a.jpg', 'com.google.android.apps.photos',
              'https://lh3.googleusercontent.com/x', 'DCIM/Restored/', 0, 0),
          (2, '/storage/emulated/0/Download/b.jpg', 'com.discord', 'https://cdn.discordapp.com/b', 'Download/', 0, 1),
          (3, '/storage/emulated/0/DCIM/Camera/c.jpg', 'com.google.android.GoogleCamera', NULL, 'DCIM/Camera/', 0, 0),
          (4, '/storage/emulated/0/Pictures/Screenshots/d.png', 'com.android.systemui', NULL, 'Pictures/Screenshots/', 0, 0),
          (5, '/storage/emulated/0/DCIM/e.jpg', 'com.android.shell', NULL, 'DCIM/', 0, 0),
          (6, '/storage/emulated/0/Download/f.jpg', 'com.android.providers.downloads',
              'non-dwnldmngr-download-dont-retry2download', 'Download/', 0, 1),
          (7, '/storage/emulated/0/Android/media/com.whatsapp/g.jpg', 'com.whatsapp', NULL, 'Android/media/', 0, 0),
          (8, '/storage/emulated/0/Music/h.mp3', NULL, NULL, 'Music/', 0, 0),
          (9, '/storage/emulated/0/DCIM', NULL, NULL, 'DCIM/', 12289, 0);
    """)
    rows = _report('android', 'media_store').run({'external_db': db})
    assert [(r['media_store_id'], r['source_worked_out']) for r in rows] == [
        (1, 'Restored from the cloud (Google Photos)'), (2, 'Downloaded'), (3, 'Camera app on this device'),
        (4, 'Screenshot on this device'), (5, 'Written by the shell user (adb or a shell command)'),
        (6, 'Download manager (no source URL)'), (7, 'Saved by an app'), (8, 'Unknown')]   # 9: a folder, left out
    assert rows[1]['source_reasons'] == 'owner: com.discord; folder: Download/; download_uri: https://cdn.discordapp.com/b'
    assert rows[7]['source_reasons'] == 'owner: none recorded; folder: Music/'
    assert rows[1]['in_downloads'] == 'Yes' and rows[0]['in_downloads'] == ''


def test_media_files_origin_camera_not_indexed_and_google_photos(tmp_path):
    cols = ("_id INTEGER PRIMARY KEY, _data TEXT, _display_name TEXT, media_type INTEGER, mime_type TEXT, "
            "_size INTEGER, owner_package_name TEXT, date_added INTEGER, date_modified INTEGER, datetaken INTEGER, "
            "date_expires INTEGER, is_trashed INTEGER, is_pending INTEGER, is_favorite INTEGER, is_download INTEGER, "
            "download_uri TEXT, referer_uri TEXT, width INTEGER, height INTEGER, orientation INTEGER, "
            "duration INTEGER, latitude REAL, longitude REAL, relative_path TEXT, volume_name TEXT, "
            "generation_added INTEGER, generation_modified INTEGER, format INTEGER")
    ext = _db(tmp_path / 'external.db', f"""
        CREATE TABLE files ({cols});
        INSERT INTO files (_id, _data, media_type, owner_package_name, relative_path, format) VALUES
          (1, '/storage/emulated/0/DCIM/Camera/a.jpg', 1, 'com.google.android.GoogleCamera', 'DCIM/Camera/', 0),
          (2, '/storage/emulated/0/Download/b.jpg', 1, 'com.google.android.gm', 'Download/', 0),
          (3, '/storage/emulated/0/Pictures/c.png', 1, 'com.android.systemui', 'Pictures/', 0),
          (4, '/storage/emulated/0/DCIM/d.jpg', 1, 'com.whatsapp', 'DCIM/', 0),
          (5, '/storage/emulated/0/Music/e.mp3', 2, NULL, 'Music/', 0);
    """)
    gp = _db(tmp_path / 'gphotos0.db', """
        CREATE TABLE local_media (_id INTEGER PRIMARY KEY, dedup_key TEXT, media_store_id INTEGER);
        CREATE TABLE remote_media (_id INTEGER PRIMARY KEY, dedup_key TEXT);
        INSERT INTO local_media VALUES (1, 'k1', 1), (2, 'k2', 2);
        INSERT INTO remote_media VALUES (1, 'k1');
    """)
    case = tmp_path / 'case'
    case.mkdir()
    _db(case / 'caseresults.db', """
        CREATE TABLE device_info (field_name TEXT PRIMARY KEY, data TEXT, source TEXT);
        INSERT INTO device_info VALUES ('Make', 'Google', 'UFD'), ('Model', 'Pixel 7a', 'UFD');
    """)
    _db(case / 'casecache.db', """
        CREATE TABLE media_metadata (ui_path TEXT PRIMARY KEY, taken TEXT, camera TEXT, gps TEXT,
          taken_offset TEXT);
        CREATE TABLE header_types (ui_path TEXT PRIMARY KEY, detected_type TEXT);
        INSERT INTO media_metadata VALUES
          ('data/media/0/DCIM/Camera/a.jpg', '2024-01-27 13:56:38', 'Google Pixel 7a', '35.6,-78.7', NULL),
          ('data/media/0/Download/b.jpg', '2024-05-20 08:44:56', 'samsung Galaxy S23', NULL, NULL),
          ('data/media/0/Pictures/c.png', NULL, NULL, NULL, NULL),
          ('data/media/0/.hidden/x.jpg', NULL, 'Google Pixel 6', NULL, NULL);
        INSERT INTO header_types VALUES ('data/media/0/DCIM/Camera/a.jpg', 'Picture'),
          ('data/media/0/.hidden/x.jpg', 'Picture'), ('data/media/0/Android/data/app/y.jpg', 'Picture'),
          ('data/media/0/.hidden/notes.txt', 'Text');
    """)
    rows = _report('android', 'media_store').run({'external_db': ext, 'gphotos': gp, '_case_dir': str(case)})
    got = [(r['path'], r['source_worked_out'], r['camera_worked_out'], r['google_photos']) for r in rows]
    assert got == [
        ('/storage/emulated/0/DCIM/Camera/a.jpg', 'Camera app on this device',
         'Same make and model as this device', "Also in Google Photos' cloud list"),
        ('/storage/emulated/0/Download/b.jpg', 'Saved by an app', 'Different camera',
         'In Google Photos, on the phone only'),
        ('/storage/emulated/0/Pictures/c.png', 'Screenshot on this device', "No camera in the file's metadata",
         'Not in Google Photos'),
        ('/storage/emulated/0/DCIM/d.jpg', 'Saved by an app', 'EXIF not read (Process Case media metadata)',
         'Not in Google Photos'),
        ('/storage/emulated/0/Music/e.mp3', 'Unknown', '', 'Not in Google Photos'),
        # header scan found it, MediaStore did not; Android/data and non-media left out
        ('/storage/emulated/0/.hidden/x.jpg', 'Not in Media Store', 'Same make, model differs', 'Not in Google Photos')]
    assert rows[0]['this_device'] == 'Google Pixel 7a' and rows[0]['exif_gps'] == '35.6,-78.7'
    assert rows[5]['source_reasons'].startswith('header scan type: Picture')


def test_samsung_media_provider_scene_ocr_tags_faces(tmp_path):
    db = _db(tmp_path / 'media.db', """
        CREATE TABLE files (_id INTEGER PRIMARY KEY, _data TEXT, _display_name TEXT, mime_type TEXT, _size INTEGER,
          owner_package_name TEXT, captured_app TEXT, captured_url TEXT, cam_model TEXT, datetaken INTEGER,
          date_added INTEGER, date_modified INTEGER, date_restored INTEGER, original_file_hash TEXT,
          latitude REAL, longitude REAL, addr TEXT, is_hide INTEGER, is_favorite INTEGER, is_trashed INTEGER,
          sef_file_type INTEGER, bucket_display_name TEXT);
        CREATE TABLE scene (_id INTEGER PRIMARY KEY, sec_media_id INTEGER, scene_name TEXT,
          scene_qr_barcode_info TEXT, ocr_tags TEXT);
        CREATE TABLE usertag (_id INTEGER PRIMARY KEY, sec_media_id INTEGER, tag TEXT, timestamp INTEGER);
        CREATE TABLE faces (_id INTEGER PRIMARY KEY, sec_media_id INTEGER, person_id INTEGER);
        INSERT INTO files (_id, _data, owner_package_name, captured_app, captured_url, cam_model, datetaken,
          latitude, longitude, is_hide) VALUES
          (10, '/storage/emulated/0/DCIM/Screenshots/s.jpg', 'com.android.systemui', 'com.android.chrome',
               'https://example.com/page', NULL, 1, 0, 0, 0),
          (11, '/storage/emulated/0/DCIM/Camera/c.jpg', 'com.sec.android.app.camera', NULL, NULL,
               'samsung;SM-S536DL', 2, 44.4, -73.1, 1);
        INSERT INTO scene (sec_media_id, scene_name, scene_qr_barcode_info, ocr_tags) VALUES
          (10, 'cap_others', NULL, 'Menu' || char(31) || 'Burger'), (11, 'Dog', 'https://qr.example', NULL),
          (11, 'Park', NULL, NULL);
        INSERT INTO usertag (sec_media_id, tag, timestamp) VALUES (11, 'evidence', 3);
        INSERT INTO faces (sec_media_id, person_id) VALUES (11, 1), (11, 2);
    """)
    rows = _report('android', 'samsung_media_provider').run({'media': db})
    got = [{k: r[k] for k in ('path', 'captured_app', 'captured_url', 'camera', 'scene_labels', 'qr_barcode',
                              'ocr_text', 'user_tags', 'faces', 'hidden', 'latitude')} for r in rows]
    assert got == [
        {'path': '/storage/emulated/0/DCIM/Screenshots/s.jpg', 'captured_app': 'com.android.chrome',
         'captured_url': 'https://example.com/page', 'camera': None, 'scene_labels': 'cap_others',
         'qr_barcode': None, 'ocr_text': 'Menu | Burger', 'user_tags': None, 'faces': 0, 'hidden': '',
         'latitude': None},                                       # 0/0 is no location
        {'path': '/storage/emulated/0/DCIM/Camera/c.jpg', 'captured_app': None, 'captured_url': None,
         'camera': 'samsung SM-S536DL', 'scene_labels': 'Dog; Park', 'qr_barcode': 'https://qr.example',
         'ocr_text': None, 'user_tags': 'evidence', 'faces': 2, 'hidden': 'Yes', 'latitude': 44.4}]


def test_downloads_codes_headers_and_older_schema(tmp_path):
    cols = ("_id INTEGER PRIMARY KEY, uri TEXT, referer TEXT, notificationpackage TEXT, _data TEXT, title TEXT, "
            "description TEXT, mimetype TEXT, total_bytes INTEGER, current_bytes INTEGER, status INTEGER, "
            "destination INTEGER, deleted INTEGER, lastmod INTEGER, is_visible_in_downloads_ui INTEGER, "
            "useragent TEXT, etag TEXT, mediastore_uri TEXT, errorMsg TEXT")
    rows_sql = """INSERT INTO downloads (_id, uri, notificationpackage, _data, status, destination, deleted, lastmod)
          VALUES (1, 'https://files.slack.com/x', 'com.Slack', '/storage/emulated/0/Download/a.jpg', 200, 4, 0, 5),
                 (2, 'non-dwnldmngr-download-dont-retry2download', NULL, '/storage/emulated/0/Download/b.jpg',
                  200, 6, 1, 3),
                 (3, 'https://play.example/apk', 'com.android.vending', NULL, 190, 4, 0, 9);"""
    db = _db(tmp_path / 'downloads.db', f"""
        CREATE TABLE downloads ({cols});
        CREATE TABLE request_headers (id INTEGER PRIMARY KEY, download_id INTEGER, header TEXT, value TEXT);
        {rows_sql}
        INSERT INTO request_headers (download_id, header, value) VALUES (1, 'Authorization', 'Bearer t'),
          (1, 'Accept', '*/*');
    """)
    rows = _report('android', 'downloads').run({'downloads': db})
    assert [(r['download_id'], r['status'], r['destination'][:22], r['deleted'], r['request_headers'])
            for r in rows] == [
        (2, 'Success', 'Registered by an app (', 'Yes', None),
        (1, 'Success', 'File chosen by the app', '', 'Authorization: Bearer t | Accept: */*'),
        (3, 'Pending', 'File chosen by the app', '', None)]
    old = _db(tmp_path / 'old.db', f"CREATE TABLE downloads ({cols}); {rows_sql}")
    assert len(_report('android', 'downloads').run({'downloads': old})) == 3     # no request_headers table


def test_media_files_origin_download_manager_url_makes_it_downloaded(tmp_path):
    ext = _db(tmp_path / 'external.db', """
        CREATE TABLE files (_id INTEGER PRIMARY KEY, _data TEXT, _display_name TEXT, media_type INTEGER,
          mime_type TEXT, _size INTEGER, owner_package_name TEXT, date_added INTEGER, date_modified INTEGER,
          datetaken INTEGER, date_expires INTEGER, is_trashed INTEGER, is_pending INTEGER, is_favorite INTEGER,
          is_download INTEGER, download_uri TEXT, referer_uri TEXT, width INTEGER, height INTEGER,
          orientation INTEGER, duration INTEGER, latitude REAL, longitude REAL, relative_path TEXT,
          volume_name TEXT, generation_added INTEGER, generation_modified INTEGER, format INTEGER);
        INSERT INTO files (_id, _data, media_type, owner_package_name, relative_path, format) VALUES
          (1, '/storage/emulated/0/Download/a.jpg', 1, 'com.example.chat', 'Download/', 0),
          (2, '/storage/emulated/0/DCIM/Camera/b.jpg', 1, 'com.sec.android.app.camera', 'DCIM/Camera/', 0);
    """)
    dl = _db(tmp_path / 'downloads.db', """
        CREATE TABLE downloads (_id INTEGER PRIMARY KEY, uri TEXT, notificationpackage TEXT, _data TEXT,
          lastmod INTEGER);
        INSERT INTO downloads VALUES (1, 'https://old.example/a.jpg', 'com.example.chat',
          '/storage/emulated/0/Download/a.jpg', 1), (2, 'https://cdn.example/a.jpg', 'com.example.chat',
          '/storage/emulated/0/Download/a.jpg', 5);
    """)
    rows = _report('android', 'media_store').run({'external_db': ext, 'downloads': dl})
    assert [(r['media_store_id'], r['source_worked_out'], r['dm_source_url'], r['dm_requested_by']) for r in rows] == [
        (1, 'Downloaded', 'https://cdn.example/a.jpg', 'com.example.chat'),     # the latest download to that path
        (2, 'Camera app on this device', None, None)]
    assert rows[0]['source_reasons'].endswith('; Download Manager: https://cdn.example/a.jpg (requested by com.example.chat)')
