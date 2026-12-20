"""The JSON recipe: rows found by a key path with '*' levels or a '**'
descent, columns as the plist recipe's."""
import json

from artifact_runner import load_artifacts
from json_recipe import json_report_rows


def test_wildcards_keys_and_whole_file(tmp_path):
    p = tmp_path / 'Preferences'
    p.write_text(json.dumps({'p': {'ex': {'cookies': {'https://a,*': {'last_modified': '13300', 'setting': 1},
                                                      'https://b,*': 'not a row'},
                                          'popups': {}}}}))
    decl = {'json_file': 'f', 'files': {'f': 'Preferences'}, 'json_rows': 'p/ex/*/*',
            'json_columns': {'cat': 'key(1)', 'k': 'key(2)', 't': 'last_modified:int', 's': 'setting:json',
                             'file': 'path()', 'off': 'offset()', 'len': 'size()'}}
    rows = json_report_rows({'f': str(p), '_app_base_ui_path': 'base'}, decl)
    assert rows == [{'cat': 'cookies', 'k': 'https://a,*', 't': 13300, 's': '1', 'file': 'base/Preferences',
                     'off': 0, 'len': p.stat().st_size}]


def test_descent_with_ancestors_and_where(tmp_path):
    p = tmp_path / 'Bookmarks'
    p.write_text(json.dumps({'roots': {'bar': {'name': 'Bar', 'type': 'folder', 'children': [
        {'name': 'A', 'type': 'url'}, {'name': 'F', 'type': 'folder', 'children': [{'name': 'B', 'type': 'url'}]}]}}}))
    decl = {'json_file': 'f', 'json_rows': 'roots/*/children**', 'json_where': {'type': 'url'},
            'json_columns': {'name': 'name', 'folder': 'ancestors(name)'}}
    assert json_report_rows({'f': str(p)}, decl) == [{'name': 'A', 'folder': 'Bar'},
                                                     {'name': 'B', 'folder': 'Bar / F'}]


def test_not_json_is_missing(tmp_path):
    p = tmp_path / 'x'
    p.write_text('{nope')
    decl = {'json_file': 'f', 'json_rows': 'a', 'json_columns': {}}
    assert json_report_rows({'f': str(p)}, decl) == [] and json_report_rows({'f': str(p)}, decl, missing=None) is None


def test_chrome_bookmarks_is_declarations_only():
    mod = dict(load_artifacts('android')[0])['chrome_bookmarks']
    assert callable(mod.run) and mod.json_rows == 'roots/*/children**'
