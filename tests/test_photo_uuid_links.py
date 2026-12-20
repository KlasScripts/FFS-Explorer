"""B-102: reports naming a Photos asset by ZUUID link to its files through
the Photos Metadata report, read when the links are loaded."""
import os
import sqlite3
import sys

ROOT = os.path.join(os.path.dirname(__file__), '..')
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import db_utils
import photo_assets
from artifact_db import build_attachment_links


def _case(photos=True):
    con = sqlite3.connect(':memory:')
    con.execute('CREATE TABLE artifact_attachment_links (ui_path TEXT, script_name TEXT, '
                'row_id INTEGER, label TEXT, PRIMARY KEY (ui_path, script_name, row_id))')
    if photos:
        con.execute('CREATE TABLE artifact_photos_metadata (asset_path TEXT, attachment_path TEXT, '
                    'ZUUID TEXT, "Live Photo" TEXT)')
        con.executemany('INSERT INTO artifact_photos_metadata VALUES (?,?,?,?)', [
            ('DCIM/100APPLE/IMG_0003.HEIC', 'mobile/Media/DCIM/100APPLE/IMG_0003.HEIC',
             'cc2a5aaa-5811-44c8-8959-e24d71877cb4', 'Live Photo'),
            ('DCIM/100APPLE/IMG_0006.PNG', 'mobile/Media/DCIM/100APPLE/IMG_0006.PNG',
             '74D00FF8-830B-4E67-91BE-D7F575CF7DEC', ''),
        ])
    return con


def _save(con, script, rows, uuid_fields, media=None):
    links = build_attachment_links(script, rows, media, script, uuid_fields)
    db_utils.save_attachment_links(con, script, links)


def test_uuid_rows_link_to_the_asset_files_and_live_photo_video():
    con = _case()
    _save(con, 'biome_photos', [{'asset_identifier': 'CC2A5AAA-5811-44C8-8959-E24D71877CB4'},
                                {'asset_identifier': '74d00ff8-830b-4e67-91be-d7f575cf7dec'},
                                {'asset_identifier': None}], ['asset_identifier'])
    links = db_utils.load_attachment_links(con)
    assert [(x['script_name'], x['row_id']) for x in links['mobile/Media/DCIM/100APPLE/IMG_0003.HEIC']] \
        == [('biome_photos', 1)]
    assert [x['row_id'] for x in links['mobile/Media/DCIM/100APPLE/IMG_0006.PNG']] == [2]
    assert [x['row_id'] for x in links['mobile/Media/DCIM/100APPLE/IMG_0003.MOV']] == [1]
    assert db_utils.UNMATCHED_PHOTO_LINKS not in links
    assert not any(k.startswith(photo_assets.LINK_PREFIX) for k in links)


def test_a_path_and_a_uuid_for_the_same_row_are_one_link():
    con = _case()
    _save(con, 'airdrop_files', [{'media_path': 'mobile/Media/DCIM/100APPLE/IMG_0006.PNG',
                                  'asset_uuid': '74D00FF8-830B-4E67-91BE-D7F575CF7DEC'}],
          ['asset_uuid'], ['media_path'])
    links = db_utils.load_attachment_links(con)
    assert len(links['mobile/Media/DCIM/100APPLE/IMG_0006.PNG']) == 1


def test_without_photos_metadata_the_rows_are_counted_not_lost():
    con = _case(photos=False)
    _save(con, 'biome_photos', [{'asset_identifier': 'CC2A5AAA-5811-44C8-8959-E24D71877CB4'}],
          ['asset_identifier'])
    info = db_utils.load_attachment_links(con)[db_utils.UNMATCHED_PHOTO_LINKS][0]
    assert info == {'count': 1, 'photos_metadata': False}


def test_live_photo_video_paths():
    assert photo_assets.live_photo_videos('a/IMG_1.HEIC') == ['a/IMG_1.MOV', 'a/IMG_1.mov']
    assert photo_assets.live_photo_videos('a.b/noext') == []


def test_a_deleted_record_links_the_file_it_names_when_still_there():
    """B-102: stored_paths in a deleted_tables entry: a deleted record's
    attachment path becomes its archive file, the way the main report
    makes it; blank (never a guess) when the file is not there."""
    import types
    import artifact_runner as ar
    mod = types.SimpleNamespace(recovered_records=[
        {'table': 'message_media', 'stored_paths': {'media_path': {'base': 'data/media/0/WA'}}},
        {'table': 'parts', 'stored_paths': {
            'local_cache_path': {'after_marker': 'com.google.android.apps.messaging/'}}},
    ])
    paths = {'_zip_names': ['data/media/0/WA/Media/IMG-1.jpg',
                            'data/data/com.google.android.apps.messaging/cache/p_1.bin'],
             '_app_base_ui_path': 'data/data/com.google.android.apps.messaging'}
    rows = [{'source_table': 'message_media', 'media_path': 'Media/IMG-1.jpg'},
            {'source_table': 'message_media', 'media_path': 'Media/IMG-gone.jpg'},
            {'source_table': 'parts', 'local_cache_path':
             '/data/user/0/com.google.android.apps.messaging/cache/p_1.bin'},
            {'source_table': 'sync_deleted', 'media_path': 'Media/IMG-1.jpg'}]
    ar._link_stored_paths(mod, paths, rows)
    assert rows[0]['media_path_file'] == 'data/media/0/WA/Media/IMG-1.jpg'
    assert rows[1]['media_path_file'] == ''
    assert rows[2]['local_cache_path_file'] == \
        'data/data/com.google.android.apps.messaging/cache/p_1.bin'
    assert 'media_path_file' not in rows[3]           # another table's row


# Path- or id-like output columns that are not linked, and why (B-102 audit).
# A new report with an unlinked path column fails the test below until it
# is linked (media_fields, link_fields, photo_uuid_fields, stored_paths) or
# listed here with its reason.
NOT_LINKED = {
    ('android/chrome_downloads.py', 'current_path'): "the phone's path as stored; download_link is the file",
    ('android/chrome_downloads.py', 'target_path'): "the phone's path as stored; download_link is the file",
    ('android/files_by_google_safe_folder.py', 'file_safe_folder_path'): "stored path; copy_link is the file",
    ('android/files_by_google_safe_folder.py', 'original_file_root_relative_path'): "stored path; copy_link is the file",
    ('android/files_by_google_safe_folder.py', 'original_path'): "where the file was before Safe Folder; not in the case",
    ('android/files_by_google_safe_folder.py', 'safe_folder_path'): "stored path; copy_link is the file",
    ('android/media_trash.py', 'current_path'): "stored path; file_link is the file",
    ('android/media_trash.py', 'original_path'): "where the file was before the trash; not in the case",
    ('android/media_trash.py', 'relative_path'): "stored path; file_link is the file",
    ('ios/safari_downloads.py', 'saved_path'): "the phone's path as stored; file_in_extraction is the file",
    ('android/chrome_offline_pages.py', 'file_path'): "the phone's path as stored; archive_ui_path is the file",
    ('android/whatsapp.py', 'media_path'): "relative path as stored; attachment_path is the file",
    ('android/whatsapp.py', 'file_path'): "a deleted table's source column, shown as media_path (stored_paths)",
    ('android/google_messages.py', 'local_cache_path'): "deleted parts: linked by stored_paths",
    ('ios/safari_cache_media.py', 'original_media_path'): "the cache's own name; decoded_media_path / raw_ui_path are the files",
    ('ios/photos_metadata.py', 'asset_path'): "relative to mobile/Media (the File Browser's join key); attachment_path is the file",
    ('android/chrome_local_storage.py', 'origin_file'): "a LevelDB file name only, not a path",
    ('android/chrome_app_tabs.py', 'tab_file'): "a file name only; raw_ui_path is the file",
    ('ios/safari_favicons.py', 'icon_uuid'): "a favicon id, not a Photos asset",
    ('ios/safari_tabs.py', 'tab_uuid'): "a tab id, not a file",
    ('ios/safari_page_activity.py', 'page_identifier'): "a page id, not a file",
    ('ios/sms_messages.py', 'chat_identifier'): "a phone number or chat id, not a file",
}


def test_every_path_column_is_linked_or_has_a_reason():
    import glob
    import importlib.util
    import re
    pat = re.compile(r'["\']([a-z][a-z0-9_]*(?:_path|_uuid|_identifier|uuid|_link|_links|_file))["\']\s*:')
    missing = []
    for path in sorted(glob.glob(os.path.join(ROOT, 'artifacts', '*', '*.py'))):
        rel = os.path.relpath(path, os.path.join(ROOT, 'artifacts')).replace(os.sep, '/')
        src = open(path, encoding='utf-8').read()
        spec = importlib.util.spec_from_file_location('audit_' + rel.replace('/', '_')[:-3], path)
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except Exception:
            continue
        declared = set()
        # sql_paths columns are linked by the SQLite recipe; "device_path" is
        # one of its (and stored_paths') rules and "sql_file" a declaration
        # (a second query's), not columns
        declared |= set(getattr(mod, 'sql_paths', None) or ()) | {'device_path', 'sql_file', 'sql_archive_file'}
        for attr in ('media_fields', 'link_fields', 'photo_uuid_fields'):
            declared |= set(getattr(mod, attr, None) or ())
        rs = getattr(mod, 'record_source', None) or []
        for e in ([rs] if isinstance(rs, dict) else rs):
            if 'ui_path_field' in e:
                declared.add(e['ui_path_field'])
        for entry in getattr(mod, 'deleted_tables', None) or ():
            declared |= set(entry.get('stored_paths') or ())
            declared |= set(entry.get('photo_uuid_fields') or ())
        for key in sorted(set(pat.findall(src)) - declared):
            if (rel, key) not in NOT_LINKED:
                missing.append((rel, key))
    assert not missing, missing
