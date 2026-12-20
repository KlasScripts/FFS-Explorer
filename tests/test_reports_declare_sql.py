"""Reports follow the recipe (owner, 2026-12-19): a report declares its SQL
(sql_query, or a module dict of the same declarations) and the shared code
runs it (sql_recipe.sql_report_rows). No report script opens a database or
runs SQL itself, so what a report reads is always in its declarations and
every query gets the same handling (read-only open, schema versions,
schema markers, missing tables, one connection per database)."""
import ast
import glob
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = sorted(glob.glob(os.path.join(ROOT, 'artifacts', '*', '*.py')))

# Calls that open a database or run SQL.
_FORBIDDEN = {'open_db_readonly', 'open_archive_db', 'connect', 'execute', 'executescript',
              'executemany', 'query_rows'}


def _sql_calls(path):
    tree = ast.parse(open(path, encoding='utf-8').read())
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', None)
            if name in _FORBIDDEN:
                found.append(f"line {node.lineno}: {name}()")
    return found


@pytest.mark.parametrize('path', SCRIPTS, ids=[os.path.relpath(p, ROOT) for p in SCRIPTS])
def test_report_declares_its_sql(path):
    calls = _sql_calls(path)
    assert not calls, (f"{os.path.relpath(path, ROOT)} runs SQL itself ({', '.join(calls)}): "
                       "declare the query (sql_query or a module dict) and read it with "
                       "sql_recipe.sql_report_rows (see WRITING_ARTIFACT_PARSERS.md)")


# app/ modules reports import that may run SQL themselves, and why: the
# recipe itself, and infrastructure whose queries are no report's.
_SQL_ALLOWED = {
    'sql_recipe': 'the recipe: runs every declared query',
    'artifact_runner': 'opens databases for the recipe and the deleted-records reports',
    'unified_log_case': "the case's own store of decoded Unified Log entries",
    'app_intelligence': "counts rows in every table of an app's databases (no query of its own to declare)",
    'timeline': "the case's Timeline store (AirDrop imports only its time conversion)",
    'files_by_google_glide': 'to do: its MediaStore and Files by Google queries are steps of its Glide '
                             'linking engine, shared by three reports',
}


def _report_imported_app_modules():
    found = {}
    for path in SCRIPTS:
        for node in ast.walk(ast.parse(open(path, encoding='utf-8').read())):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
            for name in names:
                mod = name.split('.')[0]
                if os.path.exists(os.path.join(ROOT, 'app', mod + '.py')):
                    found.setdefault(mod, set()).add(os.path.relpath(path, ROOT))
    return found


def test_shared_modules_reports_use_declare_no_hidden_sql():
    """A report's query is not hidden in a shared module it calls (Safari
    History and Chrome Favicons once read History.db through safari_shared /
    chrome_shared helpers)."""
    hidden = {}
    for mod, users in _report_imported_app_modules().items():
        if mod in _SQL_ALLOWED:
            continue
        calls = _sql_calls(os.path.join(ROOT, 'app', mod + '.py'))
        if calls:
            hidden[mod] = (calls, sorted(users))
    assert not hidden, hidden
