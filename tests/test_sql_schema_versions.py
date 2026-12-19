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
