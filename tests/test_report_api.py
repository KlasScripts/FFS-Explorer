"""Every declaration a report uses is in app/report_api.py, and every
report attribute the app reads is listed there: the reports' API is one
known list (owner, 2026-12-19). A name or key the app does not read is a
typo or dead code, and fails here."""
import ast
import glob
import os
import re

import pytest

import report_api
from artifact_runner import load_artifacts

ROOT = os.path.join(os.path.dirname(__file__), '..')
SCRIPTS = sorted(glob.glob(os.path.join(ROOT, 'artifacts', '*', '*.py')))


@pytest.mark.parametrize('path', SCRIPTS, ids=lambda p: os.path.relpath(p, ROOT))
def test_module_level_names_are_declarations(path):
    """A public module-level name is a declaration from the list; a report's
    own constants start with '_'. Public functions other than run and
    matches_archive_entry are helpers sibling reports import."""
    tree = ast.parse(open(path, encoding='utf-8').read())
    unknown = []
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
        unknown += [t for t in targets if not t.startswith('_') and t not in report_api.DECLARATIONS]
    assert not unknown, f"not in app/report_api.py DECLARATIONS (typo, or prefix '_' for a constant): {unknown}"


def _check(kind, keys, allowed, where, bad):
    extra = set(keys) - set(allowed)
    if extra:
        bad.append(f"{where}: {kind} keys {sorted(extra)}")


@pytest.mark.parametrize('platform', ['ios', 'android'])
def test_nested_declaration_keys_are_known(platform):
    mods, errors = load_artifacts(platform)
    assert not errors, errors
    bad = []
    for name, mod in mods:
        rs = getattr(mod, 'record_source', None) or []
        for e in ([rs] if isinstance(rs, dict) else rs):
            _check('record_source', e, report_api.RECORD_SOURCE_KEYS, name, bad)
        for spec in (getattr(mod, 'timeline_fields', None) or {}).values():
            _check('timeline_fields', spec, report_api.TIMELINE_KEYS, name, bad)
        if isinstance(getattr(mod, 'chat_groups', None), dict):
            _check('chat_groups', mod.chat_groups, report_api.CHAT_GROUPS_KEYS, name, bad)
        for e in getattr(mod, 'deleted_tables', None) or []:
            _check('deleted_tables', e, report_api.DELETED_TABLE_KEYS, name, bad)
        for e in getattr(mod, 'recovered_records', None) or []:
            _check('recovered_records', e, report_api.RECOVERED_RECORDS_KEYS, name, bad)
    assert not bad, bad


# getattr(<a report module>, '<name>') in the app: variable names it uses for one
_MODULE_VARS = r"(?:mod|module|main|m|sm\[1\]|self\._art_current_mod|_m)"
# read with one of those variable names but not from a report module
_NOT_REPORT = {'working'}           # the File Browser table model's flag


def test_every_attribute_the_app_reads_is_listed():
    known = set(report_api.DECLARATIONS) | set(report_api.APP_SET)
    unknown = set()
    for path in glob.glob(os.path.join(ROOT, 'app', '*.py')) + [os.path.join(ROOT, 'ffs-explorer.py')]:
        src = open(path, encoding='utf-8').read()
        for m in re.finditer(r"(?:getattr|hasattr)\(" + _MODULE_VARS + r"\s*,\s*['\"]([a-zA-Z_]+)['\"]", src):
            name = m.group(1)
            if not name.startswith('__') and name not in known and name not in _NOT_REPORT:
                unknown.add(f"{os.path.basename(path)}: {name}")
    assert not unknown, f"read by the app but not in app/report_api.py: {sorted(unknown)}"


def test_every_listed_declaration_has_a_meaning():
    for table in (report_api.DECLARATIONS, report_api.APP_SET, report_api.TIMELINE_KEYS,
                  report_api.RECORD_SOURCE_KEYS):
        assert all(v.strip() for v in table.values())
