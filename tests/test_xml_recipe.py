"""The XML recipe: a report declares its file, its rows (an ElementTree
path) and its columns; xml_recipe reads them with each element's bytes."""
from artifact_runner import load_artifacts
from xml_recipe import xml_report_rows

XML = (b"<?xml version='1.0'?>\n<policy><snoozed-notifications>"
       b"<notification time='17' key='a' extra='x' /><n2 time='bad' key='b' />"
       b"</snoozed-notifications></policy>")


def test_rows_columns_and_positions(tmp_path):
    p = tmp_path / 'p.xml'
    p.write_bytes(XML)
    decl = {'xml_file': 'f', 'files': {'f': 'p.xml'}, 'xml_rows': './/snoozed-notifications/*',
            'xml_columns': {'time': '@time:int', 'key': '@key', 'el': 'tag()', 'rest': 'other(@time,@key)'}}
    rows = xml_report_rows({'f': str(p), '_app_base_ui_path': 'data/system'}, decl)
    assert [(r['time'], r['key'], r['el'], r['rest']) for r in rows] == [(17, 'a', 'notification', 'extra=x'),
                                                                         ('', 'b', 'n2', '')]
    assert rows[0]['raw_ui_path'] == 'data/system/p.xml'
    assert XML[rows[0]['raw_offset']:rows[0]['raw_offset'] + rows[0]['raw_length']].startswith(b'<notification')


def test_unparsable_file_is_missing(tmp_path):
    p = tmp_path / 'bad.xml'
    p.write_bytes(b'not xml <')
    decl = {'xml_file': 'f', 'files': {'f': 'bad.xml'}, 'xml_rows': './/x', 'xml_columns': {}}
    paths = {'f': str(p), '_app_base_ui_path': 'data'}
    assert xml_report_rows(paths, decl) == [] and xml_report_rows(paths, decl, missing=None) is None


def test_a_declaration_only_report_gets_run():
    mod = dict(load_artifacts('android')[0])['notification_snooze']
    assert callable(mod.run) and mod.xml_rows == './/snoozed-notifications/*'
