"""The plist recipe: a report declares its plist, where its rows are and
which values are its columns; plist_recipe reads them."""
import datetime
import plistlib

from artifact_runner import load_artifacts
from plist_recipe import plist_report_rows


def test_columns_alternatives_and_conversions(tmp_path):
    d = datetime.datetime(2024, 5, 1, 12, 0, 0)
    p = tmp_path / 'p.plist'
    p.write_bytes(plistlib.dumps({'Items': {
        'a': {'Name': b'Caf\xc3\xa9', 'Os': {'B': 'x'}, 'When': d, 'List': [1, 2], 'New': 0, 'Old': 5},
        'b': {'Name': b'\xff', 'Alt': True, 'New': None, 'Old': None},
        'c': 'not a row'}}, fmt=plistlib.FMT_BINARY))
    decl = {'plist_file': 'f', 'files': {'f': 'p.plist'}, 'plist_rows': 'Items', 'plist_columns': {
        'key': 'key()', 'name': 'Name:text', 'b': 'Os/B:empty', 'alt': 'Os/Alt|Alt:empty',
        'when': 'When:date', 'n': 'List:count', 'first': 'New|Old', 'filled': 'New||Old',
        'later': 'none()', 'file': 'path()'}}
    rows = plist_report_rows({'f': str(p), '_app_base_ui_path': 'base'}, decl)
    assert rows == [
        {'key': 'a', 'name': 'Café', 'b': 'x', 'alt': '', 'when': 1714564800.0, 'n': 2,
         'first': 0, 'filled': 5, 'later': None, 'file': 'base/p.plist'},
        {'key': 'b', 'name': 'ff', 'b': '', 'alt': True, 'when': None, 'n': 0,
         'first': None, 'filled': None, 'later': None, 'file': 'base/p.plist'}]


def test_not_a_plist_or_no_rows_is_missing(tmp_path):
    p = tmp_path / 'bad.plist'
    p.write_bytes(b'nope')
    decl = {'plist_file': 'f', 'plist_rows': 'X', 'plist_columns': {}}
    assert plist_report_rows({'f': str(p)}, decl) == []
    assert plist_report_rows({'f': str(p)}, decl, missing=None) is None


def test_declaration_only_reports_get_run():
    mods = dict(load_artifacts('ios')[0])
    for name in ('wifi_known_networks', 'safari_recent_searches'):
        assert callable(mods[name].run) and mods[name].plist_file
