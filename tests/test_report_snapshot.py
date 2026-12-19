"""scripts/report_snapshot.py compare: unchanged reports are counted, a
changed one is listed with the rows gone and new."""
import importlib.util
import json
import os

ROOT = os.path.join(os.path.dirname(__file__), '..')
spec = importlib.util.spec_from_file_location('report_snapshot', os.path.join(ROOT, 'scripts', 'report_snapshot.py'))
snap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snap)


def _write(d, rows_by_report, errors=None):
    os.makedirs(d, exist_ok=True)
    summary = {'_platform': 'ios', '_load_errors': []}
    for name, rows in rows_by_report.items():
        lines = sorted(json.dumps(r, sort_keys=True) for r in rows)
        open(os.path.join(d, f"{name}.jsonl"), 'w').write('\n'.join(lines) + ('\n' if lines else ''))
        import hashlib
        summary[name] = {'rows': len(lines), 'error': (errors or {}).get(name, ''),
                         'sha256': hashlib.sha256('\n'.join(lines).encode()).hexdigest()[:16]}
    json.dump(summary, open(os.path.join(d, 'summary.json'), 'w'))


def test_compare_lists_only_what_changed(tmp_path, capsys):
    a, b = str(tmp_path / 'a'), str(tmp_path / 'b')
    _write(a, {'same': [{'x': 1}], 'changes': [{'x': 1}, {'x': 2}]})
    _write(b, {'same': [{'x': 1}], 'changes': [{'x': 1}, {'x': 3}]})
    assert snap.compare(a, b) is True
    out = capsys.readouterr().out
    assert 'changes: rows 2 -> 2; 1 gone, 1 new' in out and 'same:' not in out
    assert '1 of 2 reports unchanged' in out
    assert snap.compare(a, a) is False


def test_order_puts_needed_reports_first_and_deleted_after_main():
    import types
    d = types.ModuleType('main_deleted')
    main = types.SimpleNamespace(deleted_reports=[d])
    needer = types.SimpleNamespace(requires_report='base')
    mods = [('zz_needer', needer), ('main', main), ('main_deleted', d), ('base', types.SimpleNamespace())]
    order = snap._order(mods)
    assert order.index('base') < order.index('zz_needer')
    assert order.index('main') + 1 == order.index('main_deleted')
