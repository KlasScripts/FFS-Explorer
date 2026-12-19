"""Reports reading more than one schema version (the SQLite recipe's list of
queries): each version gives the same rows the hand-written run() gave.
Written 2026-12-19 for the move to the recipe; the test images have no
Chrome downloads and only one Samsung Digital Wellbeing schema."""
import sqlite3

from artifact_runner import load_artifacts


def _report(name):
    return dict(load_artifacts('android')[0])[name]


def _db(path, sql):
    con = sqlite3.connect(path)
    con.executescript(sql)
    con.commit()
    con.close()
    return str(path)


_DL = """CREATE TABLE downloads (id INTEGER PRIMARY KEY, start_time INTEGER, end_time INTEGER,
    target_path TEXT, state INTEGER, danger_type INTEGER, interrupt_reason INTEGER,
    opened INTEGER, received_bytes INTEGER, total_bytes INTEGER{extra});"""


def test_chrome_downloads_newer_and_older_schemas(tmp_path):
    base = {'_zip_names': frozenset({'data/media/0/Download/a.pdf'})}
    new = _db(tmp_path / 'new', _DL.format(extra=', last_access_time INTEGER, tab_url TEXT') +
              "INSERT INTO downloads VALUES (3, 10, 20, '/storage/emulated/0/Download/a.pdf', 1, 0, 0,"
              " 1, 5, 5, 30, 'https://x/');"
              "INSERT INTO downloads VALUES (4, 11, 21, '/storage/emulated/0/Download/b.pdf', 9, 99, 40,"
              " 0, 1, 5, NULL, NULL);")
    rows = _report('chrome_downloads').run({**base, 'history': new})
    assert rows[0] == {'start_time': 10, 'end_time': 20, 'last_access_time': 30, 'tab_url': 'https://x/',
                       'target_path': '/storage/emulated/0/Download/a.pdf', 'state': 'Complete',
                       'danger_type': '', 'interrupt_reason': '', 'opened': True, 'received_bytes': 5,
                       'total_bytes': 5, 'raw_download_id': 3,
                       'download_link': 'data/media/0/Download/a.pdf'}
    assert (rows[1]['state'], rows[1]['danger_type'], rows[1]['interrupt_reason'], rows[1]['opened'],
            rows[1]['tab_url'], rows[1]['download_link']) == (
        '[unknown state: 9]', '[unknown danger_type: 99]', 'Canceled', False, None, '')
    old = _db(tmp_path / 'old', _DL.format(extra='') +
              "INSERT INTO downloads VALUES (3, 10, 20, '/x', 2, 0, 0, 0, 1, 2);")
    row = _report('chrome_downloads').run({**base, 'history': old})[0]
    assert (row['last_access_time'], row['tab_url'], row['state']) == (None, '', 'Canceled')


_DWB = """CREATE TABLE usageEvents (eventId INTEGER PRIMARY KEY, timeStamp INTEGER,
    eventType INTEGER, {cols});"""


def test_samsung_digital_wellbeing_package_by_id_and_on_the_row(tmp_path):
    by_id = _db(tmp_path / 'a', _DWB.format(cols='pkgId INTEGER, className TEXT, instanceId INTEGER') +
                "CREATE TABLE foundPackages (pkgId INTEGER, name TEXT);"
                "INSERT INTO foundPackages VALUES (7, 'com.example');"
                "INSERT INTO usageEvents VALUES (2, 200, 1, 7, 'Main', 9);"
                "INSERT INTO usageEvents VALUES (1, 100, 999, 8, NULL, NULL);")
    rows = _report('samsung_digital_wellbeing').run({'dwb': by_id})
    assert rows == [
        {'event_time': 100, 'package': '', 'event_type': '999', 'event_code': 999,
         'class_name': '', 'instance_id': None, 'raw_event_id': 1},
        {'event_time': 200, 'package': 'com.example', 'event_type': rows[1]['event_type'],
         'event_code': 1, 'class_name': 'Main', 'instance_id': 9, 'raw_event_id': 2}]
    assert rows[1]['event_type'] not in ('', '1')          # a named event type
    on_row = _db(tmp_path / 'b', _DWB.format(cols='pkgName TEXT') +
                 "INSERT INTO usageEvents VALUES (1, 100, 1, 'com.other');")
    row = _report('samsung_digital_wellbeing').run({'dwb': on_row})[0]
    assert (row['package'], row['class_name'], row['instance_id']) == ('com.other', '', None)


def test_samsung_digital_wellbeing_log(tmp_path):
    db = _db(tmp_path / 'l', "CREATE TABLE Logging (id INTEGER PRIMARY KEY, key TEXT, value TEXT, timeStamp INTEGER);"
             "INSERT INTO Logging VALUES (1, 'k', 'currentBootTime : 1700000000000', 0);"
             "INSERT INTO Logging VALUES (2, NULL, 'android.intent.action.TIME_SET', 5);")
    rows = _report('samsung_digital_wellbeing_log').run({'dwb': db})
    assert rows == [
        {'log_time': None, 'kind': 'Boot time', 'value': 'currentBootTime : 1700000000000',
         'boot_time': 1700000000000, 'key': 'k', 'raw_log_id': 1},
        {'log_time': 5, 'kind': 'Clock set (TIME_SET)', 'value': 'android.intent.action.TIME_SET',
         'boot_time': None, 'key': '', 'raw_log_id': 2}]


def test_chrome_autofill_synced_rows_point_at_their_own_file(tmp_path):
    """Record hex for a synced row reads Account Web Data, not Web Data
    (before 2026-12-19 it read the row with the same id in Web Data)."""
    sql = ("CREATE TABLE autofill (name TEXT, value TEXT, count INTEGER, date_created INTEGER,"
           " date_last_used INTEGER); INSERT INTO autofill VALUES ('email', '{}', 1, 5, 6);")
    m = _report('chrome_autofill')
    rows = m.run({'web_data': _db(tmp_path / 'w', sql.format('a@x')),
                  'account_web_data': _db(tmp_path / 's', sql.format('b@x'))})
    files = {r['value']: [s['file_key'] for s in m.record_source if r['source'] in s['source_match']]
             for r in rows}
    assert files == {'a@x': ['web_data'], 'b@x': ['account_web_data']}
    take = m.run({'web_data': _db(tmp_path / 'w2', sql.format('a@x')),
                  'account_web_data': _db(tmp_path / 's2', 'CREATE TABLE other (x);')})
    assert [r['value'] for r in take] == ['a@x']              # no autofill table: Web Data still read


def test_google_digital_wellbeing_older_events_schema(tmp_path):
    db = _db(tmp_path / 'g', """
        CREATE TABLE packages (_id INTEGER PRIMARY KEY, package_name TEXT);
        CREATE TABLE events (_id INTEGER PRIMARY KEY, timestamp INTEGER, type INTEGER, package_id INTEGER);
        INSERT INTO packages VALUES (1, 'com.a');
        INSERT INTO events VALUES (5, 300, 999, 1);
        CREATE TABLE components (_id INTEGER PRIMARY KEY, component_name TEXT, package_id INTEGER);
        CREATE TABLE component_events (_id INTEGER PRIMARY KEY, timestamp INTEGER, type INTEGER, component_id INTEGER);
        INSERT INTO components VALUES (2, 'com.a/.Main', 1);
        INSERT INTO component_events VALUES (6, 100, 999, 2);""")
    rows = _report('google_digital_wellbeing').run({'app_usage': db})
    assert rows == [
        {'event_time': 100, 'package': 'com.a', 'event_type': '999', 'event_code': 999,
         'component': 'com.a/.Main', 'instance_id': None, 'task_root_package': '',
         'source_table': 'component_events', 'raw_event_id': 6},
        {'event_time': 300, 'package': 'com.a', 'event_type': '999', 'event_code': 999,
         'component': '', 'instance_id': None, 'task_root_package': '',
         'source_table': 'events', 'raw_event_id': 5}]


def test_safari_favicons_without_icon_info(tmp_path):
    import importlib
    db = _db(tmp_path / 'f', """
        CREATE TABLE page_url (url TEXT, uuid TEXT);
        INSERT INTO page_url VALUES ('https://www.google.com/search?q=cats', 'U1');
        INSERT INTO page_url VALUES ('https://x/', 'U1');""")
    mod = dict(load_artifacts('ios')[0])['safari_favicons']
    rows = mod.run({'favicons': db})
    assert [(r['page_url'], r['icon_url'], r['pages_sharing_icon'], r['page_rowid'], r['source'])
            for r in rows] == [('https://www.google.com/search?q=cats', None, 2, 1, 'page_url'),
                               ('https://x/', None, 2, 2, 'page_url')]
    assert rows[0]['search_term'] == 'cats'


def test_chrome_search_keyword_and_pattern(tmp_path):
    db = _db(tmp_path / 'h', """
        CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER);
        CREATE TABLE keyword_search_terms (keyword_id INTEGER, url_id INTEGER, term TEXT, normalized_term TEXT);
        INSERT INTO urls VALUES (1, 'https://g/search?q=red+fox&x=1', 'r', 1, 10);
        INSERT INTO urls VALUES (2, 'https://g/other', 'o', 1, 11);
        INSERT INTO urls VALUES (3, 'https://g/search?q=a%20b', 'p', 2, 12);
        INSERT INTO urls VALUES (4, 'https://g/nothing', 'n', 1, 13);
        INSERT INTO keyword_search_terms VALUES (7, 1, 'red fox', 'red fox');
        INSERT INTO keyword_search_terms VALUES (7, 2, 'older', 'older');
        INSERT INTO keyword_search_terms VALUES (7, 2, 'typed', 'typed');""")
    rows = sorted(_report('chrome_search').run({'history': db}), key=lambda r: r['raw_url_id'])
    assert [(r['raw_url_id'], r['search_term'], r['confirmed_by'], r['keyword_id']) for r in rows] == [
        (1, 'red fox', 'Keyword + URL pattern', 7), (2, 'typed', 'Keyword bookkeeping', 7),
        (3, 'a b', 'URL pattern', None)]
