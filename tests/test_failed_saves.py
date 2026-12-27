"""A stage whose results could not be saved is never recorded as finished.

Until 2026-12-27 a failed save (a full disk) was ignored: duplicates, EXIF
and the embedded-media sweep were recorded as complete with nothing saved,
and the files swept were marked as scanned, so every later run skipped them.

The failures are real SQLite errors: a trigger refuses the write."""
import os
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import db_utils
import process_stages
import stage_host
from db_utils import (ResultsNotSaved, _open_cache_db, _open_results_db, load_case_setting,
                      load_last_run, save_case_setting)

DUPES = {p: {'md5': 'm', 'size': 5, 'group_size': 2} for p in ('a.jpg', 'b.jpg')}


def _refuse(open_db, case, table, op='INSERT'):
    with closing(open_db(case)) as db:
        db.execute(f"CREATE TRIGGER refuse_{table}_{op} BEFORE {op} ON {table} "
                   "BEGIN SELECT RAISE(ABORT, 'no space'); END")
        db.commit()


def _allow(open_db, case, table, op='INSERT'):
    with closing(open_db(case)) as db:
        db.execute(f'DROP TRIGGER refuse_{table}_{op}')
        db.commit()


def _count(open_db, case, table):
    with closing(open_db(case)) as db:
        return db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]


def _last(case, run_type):
    with closing(_open_results_db(case)) as db:
        return load_last_run(db, run_type)


def _hit(path, sha='x'):
    return dict(source_ui_path=path, source_kind='sqlite', location='t.b (rowid=1)',
                display_name='x.jpg', media_kind='image', extracted_path='x.jpg', sha256=sha,
                byte_length=1, recovered=0, recovery_source=None, http_wrapped=0,
                content_type_hint=None, scan_scope='everywhere')


@pytest.fixture
def case(tmp_path):
    return str(tmp_path)


@pytest.fixture
def archive(monkeypatch):
    """The stages' reading of an archive, replaced; their saving is real."""
    ps = process_stages
    monkeypatch.setattr(ps, '_cd_cache_load', lambda *a: [])
    monkeypatch.setattr(ps, 'CachedZipView', lambda *a: None)
    monkeypatch.setattr(ps, '_collect_duplicate_candidates', lambda *a: [])
    monkeypatch.setattr(ps.nested_archive, 'unpacked_duplicate_candidates', lambda c: [])
    monkeypatch.setattr(ps.duplicate_scan, 'find_duplicate_groups', lambda *a, **k: DUPES)
    monkeypatch.setattr(ps, '_collect_media_metadata_candidates', lambda *a, **k: ['a.jpg'])
    monkeypatch.setattr(ps.media_metadata_scan, 'scan_all',
                        lambda *a, **k: {'a.jpg': {'camera': 'X'}})
    monkeypatch.setattr(ps, '_collect_header_candidates', lambda *a, **k: ['a'])
    monkeypatch.setattr(ps, '_header_copy_map', lambda *a: {})
    monkeypatch.setattr(ps, '_scan_headers_once_per_copy', lambda *a, **k: {'a': 'Picture'})


def _duplicates(case):
    return process_stages.duplicates('x.zip', case, {}, SimpleNamespace(inode_trusted=False))


def _metadata(case):
    return process_stages.media_metadata('x.zip', case, {}, None, {}, [])


@pytest.mark.parametrize('stage, table, run_type', [
    (_duplicates, 'duplicate_files', process_stages.RUN_TYPE_DEDUP),
    (_metadata, 'media_metadata', process_stages.RUN_TYPE_MEDIA_METADATA)])
def test_a_failed_save_is_an_error_and_not_a_complete_run(case, archive, stage, table, run_type):
    _refuse(_open_cache_db, case, table)
    with pytest.raises(ResultsNotSaved, match='could not be saved .no space'):
        stage(case)
    assert not _last(case, run_type)['complete']
    _allow(_open_cache_db, case, table)
    stage(case)
    assert _last(case, run_type)['complete'] and _count(_open_cache_db, case, table) > 0


def test_a_failed_save_keeps_the_earlier_duplicates(case, archive):
    _duplicates(case)
    _refuse(_open_cache_db, case, 'duplicate_files')
    with pytest.raises(ResultsNotSaved):
        _duplicates(case)
    assert _count(_open_cache_db, case, 'duplicate_files') == 2


def test_a_failed_save_keeps_the_earlier_embedded_hits(case):
    with closing(_open_results_db(case)) as db:
        db_utils.replace_embedded_media_hits(db, ['a.sqlite'], [_hit('a.sqlite', 'old')])
    _refuse(_open_results_db, case, 'embedded_media_hits')
    with closing(_open_results_db(case)) as db, pytest.raises(db_utils.sqlite3.Error):
        db_utils.replace_embedded_media_hits(db, ['a.sqlite'], [_hit('a.sqlite', 'new')])
    with closing(_open_results_db(case)) as db:
        assert [h['sha256'] for h in db_utils.load_embedded_media_hits(db)] == ['old']


def test_header_types_that_were_not_saved_are_an_error(case, archive):
    _refuse(_open_cache_db, case, 'header_types')
    with pytest.raises(ResultsNotSaved, match='the file types found'):
        process_stages.header_scan('x.zip', case, {}, None)


def _sweep(case, monkeypatch, closed=None):
    import embedded_media_scan as ems
    monkeypatch.setattr(process_stages, '_build_cached_zip_view', lambda *a: object())
    monkeypatch.setattr(process_stages.nested_archive, 'unpacked_file_index', lambda *a: {})
    monkeypatch.setattr(ems, 'enumerate_candidates', lambda *a: (['a.sqlite'], []))
    monkeypatch.setattr(ems, 'enumerate_cache_records', lambda *a: [])
    monkeypatch.setattr(process_stages, '_build_sweep_jobs', lambda *a: list(a[6]))

    def run(jobs, cancel_check):
        try:
            for _kind, path in jobs:
                yield path, [_hit(path)], [], []
        finally:
            if closed is not None:
                closed.append(True)
    monkeypatch.setattr(process_stages, 'run_sweep_jobs', run)
    return process_stages.embedded_media_sweep('x.zip', case, {}, {}, None)


def test_a_file_whose_hits_were_not_saved_is_swept_again(case, monkeypatch):
    _refuse(_open_results_db, case, 'embedded_media_hits')
    with pytest.raises(ResultsNotSaved, match='the embedded media found'):
        _sweep(case, monkeypatch)
    assert _count(_open_cache_db, case, 'processing_registry') == 0
    assert not process_stages.embedded_media_on_record(case)
    _allow(_open_results_db, case, 'embedded_media_hits')
    assert _sweep(case, monkeypatch)['total_hits'] == 1
    assert _count(_open_results_db, case, 'embedded_media_hits') == 1
    assert process_stages.embedded_media_on_record(case)


def test_a_failed_save_partway_ends_the_sweeps_workers(case, monkeypatch):
    clock = iter(range(0, 10_000, 100))       # every file is past the 15 s save interval
    monkeypatch.setattr(process_stages.time, 'monotonic', lambda: next(clock))
    _refuse(_open_results_db, case, 'embedded_media_hits')
    closed = []
    with pytest.raises(ResultsNotSaved) as failed:
        _sweep(case, monkeypatch, closed)
    assert closed == [True] and failed.value


# ── the reason reaches the window ───────────────────────────────────────────

def test_the_reason_crosses_from_the_stage_process(case):
    with closing(_open_results_db(case)) as db:
        save_case_setting(db, process_stages.EMBEDDED_MEDIA_COMPLETE_KEY, '1')
    _refuse(_open_results_db, case, 'case_settings')
    host = stage_host.StageHost.start({'cpu': 1, 'disk': 1})
    try:
        with pytest.raises(stage_host.StageFailed, match='could not be saved .no space'):
            host.call('embedded_media_sweep', dict(
                zip_path='x.zip', case_dir=case, ui_metadata={}, overrides={},
                ffs_adapter=None), {}, lambda: False)
    finally:
        host.close()


@pytest.fixture(scope='module')
def dialog():
    import process_dialog
    return process_dialog


class _Signal(list):
    def emit(self, *a):
        self.append(a)


def _header_dialog(dialog, case):
    PD, text = dialog.ProcessDialog, []
    fake = SimpleNamespace(
        _case_dir=case, _candidate_count=10, _scan_cancelled=False, _run_id=None,
        _scan_worker=SimpleNamespace(failed_text='', copies_read_once=0),
        _pending_upgrade_tier=2, _tier_counts={'files': {2: 1}, 'legacy': {2: 1}},
        _ui_metadata={}, _adapter=None, _RUN_TYPE='header_scan', _stage_failures=[],
        _status_label=SimpleNamespace(setText=text.append), _stage_begin=lambda n: None,
        header_scan_done=_Signal(), header_scan_tier_done=_Signal(), header_types_cleared=_Signal(),
        _chk_nested=SimpleNamespace(isChecked=lambda: False), continued=[],
        _record_no_header_tier=PD._record_no_header_tier)
    fake._continue_after_nested = lambda: fake.continued.append(1)
    fake._on_stage_failed = lambda *a, **k: PD._on_stage_failed(fake, *a, **k)
    fake._record_header_scan = lambda *a: PD._record_header_scan(fake, *a)
    return fake


def _complete_tier(case):
    with closing(_open_results_db(case)) as db:
        return load_case_setting(db, 'header_scan_complete_tier', None)


def test_header_scan_whose_end_was_not_saved_is_not_complete(dialog, case):
    with closing(_open_results_db(case)) as db:
        dialog.ProcessDialog._record_no_header_tier(db)
    # case_settings rows exist now: their update is what fails
    _refuse(_open_results_db, case, 'case_settings')
    fake = _header_dialog(dialog, case)
    dialog.ProcessDialog._on_header_done(fake, {'a': 'Picture'})
    assert _complete_tier(case) == '0'
    assert fake.header_scan_tier_done == [(0,)] and fake.continued
    assert 'no space' in fake._stage_failures[0]


def test_header_scan_that_cannot_be_recorded_keeps_the_earlier_types(dialog, case):
    with closing(_open_results_db(case)) as db:
        save_case_setting(db, 'header_scan_complete_tier', '2')
    with closing(_open_cache_db(case)) as db:
        db_utils.save_header_types(db, {'a': 'Picture'})
    _refuse(_open_results_db, case, 'case_settings')
    fake = _header_dialog(dialog, case)
    dialog.ProcessDialog._start_header_scan(fake)
    assert _count(_open_cache_db, case, 'header_types') == 1 and _complete_tier(case) == '2'
    assert not fake.header_types_cleared and fake.continued and fake._stage_failures
