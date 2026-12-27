"""A stage stopped partway is never recorded as finished (owner report,
2026-12-12: "if it was not complete i do not want it to be recorded as
complete").

- Embedded-media sweep: finished only when a run reaches its last file
  (case_settings 'embedded_media_complete'); before, one swept file made
  the views treat the sweep as done.
- Header scan: a stopped scan leaves no tier complete, since its start
  cleared the earlier results (ProcessDialog._on_header_done)."""
import importlib.util
import os
import sys
from contextlib import closing

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import process_stages
from db_utils import (_open_cache_db, _open_results_db, load_case_setting,
                      save_case_setting, save_processing_registry_entries)


def _fake_sweep(monkeypatch, paths):
    import embedded_media_scan as ems
    import nested_archive
    monkeypatch.setattr(process_stages, '_build_cached_zip_view', lambda *a: object())
    monkeypatch.setattr(nested_archive, 'unpacked_file_index', lambda *a: {})
    monkeypatch.setattr(ems, 'enumerate_candidates', lambda *a: (list(paths), []))
    monkeypatch.setattr(ems, 'enumerate_cache_records', lambda *a: [])
    monkeypatch.setattr(process_stages, '_build_sweep_jobs', lambda *a: list(a[6]))
    swept = []

    def run(jobs, cancel_check):
        for _kind, p in jobs:
            if cancel_check():
                return
            swept.append(p)
            yield p, [], [], []
    monkeypatch.setattr(process_stages, 'run_sweep_jobs', run)
    return swept


def _sweep(case, cancel_after=None, swept=None):
    calls = {'n': 0}

    def cancel():
        return cancel_after is not None and len(swept) >= cancel_after
    return process_stages.embedded_media_sweep(
        'x.zip', case, {}, {}, None, cancel_check=cancel)


def test_sweep_stopped_partway_is_not_on_record(tmp_path, monkeypatch):
    case = str(tmp_path)
    swept = _fake_sweep(monkeypatch, ['a/1.sqlite', 'a/2.sqlite', 'a/3.sqlite'])
    summary = _sweep(case, cancel_after=1, swept=swept)
    assert summary['complete'] is False and swept == ['a/1.sqlite']
    assert process_stages.embedded_media_ever_run(case)
    assert not process_stages.embedded_media_on_record(case)
    # a later stage that goes by it re-ticks the sweep
    assert process_stages.STAGE_EMBEDDED_MEDIA in process_stages.due_after_unpacking(case)
    # the next run reads only what it did not reach, and then it is finished
    summary = _sweep(case, swept=swept)
    assert summary['complete'] is True and swept[1:] == ['a/2.sqlite', 'a/3.sqlite']
    assert process_stages.embedded_media_on_record(case)


def test_a_stopped_rerun_takes_away_the_earlier_finish(tmp_path, monkeypatch):
    case = str(tmp_path)
    swept = _fake_sweep(monkeypatch, ['a/1.sqlite'])
    _sweep(case, swept=swept)
    assert process_stages.embedded_media_on_record(case)
    swept = _fake_sweep(monkeypatch, ['a/1.sqlite', 'b/new.sqlite', 'b/new2.sqlite'])
    _sweep(case, cancel_after=1, swept=swept)
    assert not process_stages.embedded_media_on_record(case)


def test_a_case_swept_before_the_mark_is_offered_again(tmp_path):
    """Registry rows but no mark: it can't be told whether that sweep
    finished, so it is not taken as finished."""
    case = str(tmp_path)
    with closing(_open_cache_db(case)) as db:
        save_processing_registry_entries(db, 'embedded_media_scan', [('a/1.sqlite', 'v', 0)])
    assert process_stages.embedded_media_ever_run(case)
    assert not process_stages.embedded_media_on_record(case)


# ── header scan ─────────────────────────────────────────────────────────────

@pytest.fixture(scope='module')
def main():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    spec = importlib.util.spec_from_file_location('ffs_explorer_main', os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class _Sig:
    def __init__(self):
        self.sent = []

    def emit(self, *a):
        self.sent.append(a)


class _Label:
    t = ''

    def setText(self, t):
        self.t = t


class _Chk:
    def __init__(self, v=False):
        self.v = v

    def isChecked(self):
        return self.v

    def setChecked(self, v):
        self.v = v


def _header_dialog(main, case, cancelled):
    PD = main.ProcessDialog
    attrs = dict(
        _case_dir=case, _candidate_count=10, _scan_cancelled=cancelled,
        _scan_worker=type('W', (), {'failed_text': '', 'copies_read_once': 0})(),
        _run_id=None, _pending_upgrade_tier=2, _tier_counts=None, _ui_metadata={},
        _adapter=None, header_scan_done=_Sig(), header_scan_tier_done=_Sig(),
        _chk_nested=_Chk(False), _cancel_all=False, _status_label=_Label(),
        continued=0)
    for name in ('_on_header_done', '_record_header_scan', '_on_stage_failed'):
        attrs[name] = getattr(PD, name)
    attrs['_stage_failures'] = []
    attrs['_record_no_header_tier'] = staticmethod(PD._record_no_header_tier)
    attrs['_continue_after_nested'] = lambda self: setattr(self, 'continued', self.continued + 1)
    attrs['_stage_checkbox'] = lambda self, st: _Chk()
    return type('FakePD', (), attrs)()


def _settings(case):
    with closing(_open_results_db(case)) as db:
        return {k: load_case_setting(db, k, None) for k in
                ('header_scan_tier', 'header_scan_complete_tier', 'header_scan_stopped')}


def test_stopped_header_scan_leaves_no_tier_complete(main, tmp_path, monkeypatch):
    case = str(tmp_path)
    with closing(_open_results_db(case)) as db:            # an earlier Tier 1
        save_case_setting(db, 'header_scan_tier', '1')
        save_case_setting(db, 'header_scan_complete_tier', '1')
    d = _header_dialog(main, case, cancelled=True)
    with closing(_open_results_db(case)) as db:
        d._record_no_header_tier(db)       # _start_header_scan, before it clears
    d._on_header_done({'a': 'Picture'})
    assert _settings(case) == {'header_scan_tier': '0', 'header_scan_complete_tier': '0',
                               'header_scan_stopped': '1'}
    assert d.header_scan_tier_done.sent == [(0,)]
    assert 'stopped partway' in d._status_label.t and d.continued == 1


def test_finished_header_scan_clears_the_stopped_mark(main, tmp_path, monkeypatch):
    case = str(tmp_path)
    with closing(_open_results_db(case)) as db:
        save_case_setting(db, 'header_scan_stopped', '1')
    import process_dialog   # ProcessDialog calls it from its own module
    monkeypatch.setattr(process_dialog, '_save_header_scan_count', lambda *a, **k: None)
    monkeypatch.setattr(main.process_stages, 'due_after_header_upgrade', lambda c: [])
    d = _header_dialog(main, case, cancelled=False)
    d._on_header_done({'a': 'Picture'})
    assert _settings(case) == {'header_scan_tier': '2', 'header_scan_complete_tier': '2',
                               'header_scan_stopped': '0'}
    assert d.header_scan_tier_done.sent == [(2,)]
