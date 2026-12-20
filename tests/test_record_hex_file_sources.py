"""B-103: reports built from protobuf, XML and SQLite files record where
each row is, so Record hex can open its bytes."""
import importlib.util
import os
import sqlite3
import sys

HERE = os.path.dirname(__file__)
ROOT = os.path.join(HERE, '..')
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import protobuf_fields


def _load(rel):
    spec = importlib.util.spec_from_file_location(rel.replace('/', '_'), os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _field(num, value):
    if isinstance(value, int):
        return _varint(num << 3) + _varint(value)
    return _varint(num << 3 | 2) + _varint(len(value)) + value


def test_notification_history_records_each_notification():
    mod = _load('artifacts/android/notification_history.py')
    notes = [_field(9, 1_700_000_000_000 + i) + _field(10, f'title {i}'.encode()) for i in range(3)]
    data = _field(2, 1) + b''.join(_field(3, n) for n in notes)
    rows = mod._rows_from_proto(data, 'data/system_ce/0/notification_history/history/1')
    assert [r['title'] for r in rows] == ['title 0', 'title 1', 'title 2']
    for r, note in zip(rows, notes):
        piece = data[r['raw_offset']:r['raw_offset'] + r['raw_length']]
        assert piece == _field(3, note)
        assert protobuf_fields.fields_at(piece)[0][0] == 3


def test_notification_snooze_records_each_element(tmp_path):
    from artifact_runner import load_artifacts
    mod = dict(load_artifacts('android')[0])['notification_snooze']     # run() from the XML recipe
    raw = (b'<?xml version="1.0"?><notification-policy><snoozed-notifications>'
           b'<notification key="k1" time="1700000000000" />'
           b'<notification key="k2" time="1700000001000"></notification>'
           b'</snoozed-notifications></notification-policy>')
    f = tmp_path / 'notification_policy.xml'
    f.write_bytes(raw)
    rows = mod.run({'notification_policy': str(f), '_app_base_ui_path': 'data/system'})
    assert [raw[r['raw_offset']:r['raw_offset'] + r['raw_length']] for r in rows] == [
        b'<notification key="k1" time="1700000000000" />',
        b'<notification key="k2" time="1700000001000"></notification>']


def test_gboard_clipboard_uses_the_table_row(tmp_path):
    from artifact_runner import load_artifacts
    mod = dict(load_artifacts('android')[0])['gboard_clipboard']     # as the app loads it
    db = tmp_path / 'gboard_clipboard.db'
    con = sqlite3.connect(db)
    con.execute('CREATE TABLE clips (_id INTEGER PRIMARY KEY, timestamp INTEGER, text TEXT, '
                'html_text TEXT, uri TEXT, item_type INTEGER, entity_type INTEGER)')
    con.execute("INSERT INTO clips VALUES (5, 1700000000000, 'copied', '', '', 0, 0)")
    uri = 'content://com.google.android.inputmethod.latin.fileprovider/clipboard_image/{}?x=1'
    con.execute("INSERT INTO clips VALUES (6, 1700000000001, NULL, NULL, ?, 1, 0)", (uri.format('a.png'),))
    con.execute("INSERT INTO clips VALUES (7, 1700000000002, NULL, NULL, ?, 1, 0)", (uri.format('b.png'),))
    con.commit(); con.close()
    base = 'data/data/com.google.android.inputmethod.latin'
    rows = mod.run({'clipboard_db': str(db), '_app_base_ui_path': base,
                    '_zip_names': frozenset({f'{base}/files/clipboard_image/a.png'})})
    assert rows[0]['raw_rowid'] == 5 and rows[0]['text'] == 'copied'
    assert (rows[0]['image_path'], rows[0]['image_missing'], rows[0]['html_text']) == ('', '', '')
    assert (rows[1]['image_path'], rows[1]['image_missing']) == (f'{base}/files/clipboard_image/a.png', '')
    assert (rows[2]['image_path'], rows[2]['image_missing']) == (
        '', f'not in extraction: {base}/files/clipboard_image/b.png')
    rs = mod.record_source[0]
    assert rs['table'] == 'clips' and rs['file_key'] == 'clipboard_db'


def _overflow_db(tmp_path, wal):
    path = tmp_path / ('w.db' if wal else 'm.db')
    con = sqlite3.connect(path)
    con.execute('PRAGMA page_size=1024')
    if wal:
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA wal_autocheckpoint=0')
    con.execute('CREATE TABLE m (id INTEGER PRIMARY KEY, t TEXT)')
    big = 'ABCDEFGHIJ' * 500
    con.execute('INSERT INTO m VALUES (7, ?)', (big,))
    con.commit()
    main = path.read_bytes()
    walb = (tmp_path / (path.name + '-wal')).read_bytes() if wal else None
    con.close() if not wal else None
    return main, walb, big, con


def test_overflow_parts_hold_the_whole_record(tmp_path):
    """B-08: the cell plus its overflow pages are the whole record, read
    from the main file or, for a row only in the WAL, from the WAL."""
    import sqlite_carve as sc
    import sqlite_recovery as sr
    for wal in (False, True):
        main, walb, big, con = _overflow_db(tmp_path, wal)
        loc = (sr.locate_committed_row(main, walb, 'm', 7) if wal
               else sc.locate_live_row(main, 'm', 7))
        assert loc['overflows']
        file = loc.get('file', 'main')
        buf = {'main': main, 'wal': walb}
        parts, status = sr.overflow_parts(main, walb, file, loc['abs_offset'])
        assert status == 'complete' and len(parts) >= 4
        assert all(p['file'] == ('wal' if wal else 'main') for p in parts)
        cell = buf[file][loc['abs_offset']:loc['abs_offset'] + loc['length'] - 4]
        joined = cell + b''.join(buf[p['file']][p['abs_offset'] + 4:p['abs_offset'] + p['length']]
                                 for p in parts)
        plen, c1 = sc.read_varint(joined, 0)
        _rid, c2 = sc.read_varint(joined, c1)
        assert sc.decode_record(joined[c1 + c2:c1 + c2 + plen])[1] == big
        if wal:
            con.close()


def test_plist_top_level_spans():
    import datetime
    import plistlib
    import plist_spans
    d = {'wifi.network.ssid.Home': {'SSID': b'Home', 'AddedAt': datetime.datetime(2024, 1, 1)},
         'wifi.network.ssid.Café': {'Hidden': False}}
    raw = plistlib.dumps(d, fmt=plistlib.FMT_BINARY)
    for key, (off, n) in plist_spans.top_level_spans(raw).items():
        assert raw[off] & 0xF0 == 0xD0 and raw[off] & 0x0F == len(d[key])
        assert n == 1 + 2 * len(d[key])            # one-byte references here
    raw = plistlib.dumps(d, fmt=plistlib.FMT_XML)
    spans = plist_spans.top_level_spans(raw)
    off, n = spans['wifi.network.ssid.Café']
    assert raw[off:off + n].startswith(b'<dict>') and raw[off:off + n].endswith(b'</dict>')
    assert plist_spans.top_level_spans(b'not a plist') == {}


def test_every_file_sourced_report_says_where_its_rows_are():
    """B-103: a report whose Record hex points at a file (plist, XML,
    protobuf...) rather than a database row must also say where in the file
    each row is: a plist_key_field (the viewer finds the entry), or the
    offset it stores (the shared helpers xml_spans / protobuf_fields.
    fields_at give it). Without one, Record hex can only say "not recorded",
    as it did for eight reports until 2026-12-19."""
    import glob
    missing = []
    for path in sorted(glob.glob(os.path.join(ROOT, 'artifacts', '*', '*.py'))):
        src = open(path, encoding='utf-8').read()
        if 'ui_path_field' not in src or 'record_source' not in src:
            continue
        mod = _load(os.path.relpath(path, ROOT))
        rs = getattr(mod, 'record_source', None)
        for entry in ([rs] if isinstance(rs, dict) else list(rs or [])):
            if 'ui_path_field' not in entry or 'plist_key_field' in entry:
                continue
            field = entry.get('offset_field', 'raw_offset')
            if not (f'"{field}"' in src or f"'{field}'" in src or 'span_fields' in src
                    or ('_offset' in field and ('xml_spans' in src or 'xml_rows' in src))
                    or 'xml_rows' in src):     # the XML recipe gives each element's bytes
                missing.append((os.path.basename(path), entry.get('label')))
    assert not missing, missing
