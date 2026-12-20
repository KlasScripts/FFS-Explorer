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
