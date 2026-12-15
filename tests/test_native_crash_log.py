"""A native crash or fatal Python error (startup_log): Python's own dump
holds full paths, so only a reduced copy reaches the shareable crash.log
at the next start: the headers with the reason, and code locations."""
import startup_log

DUMP = r'''Fatal Python error: PyEval_RestoreThread: the function must be called with the GIL held, but the GIL is released
Python runtime state: initialized

Thread 0x00001234 (most recent call first):
  File "C:\Users\someone\FFS\app\keyword_search.py", line 598 in _match_name_or_path
  File "<frozen runpy>", line 88 in _run_code

Fatal Python error: Aborted

Current thread 0x00005678 (most recent call first):
  File "C:\Users\someone\FFS\app\freeze_log.py", line 133 in beat
Windows fatal exception: access violation reading 'C:\Users\someone\secret.db' in <PyObject x>
'''


def test_the_shareable_copy_keeps_reasons_and_code_locations_only():
    out = startup_log.shareable_native_dump(DUMP)
    assert out == [
        'Fatal Python error: PyEval_RestoreThread: the function must be called with '
        'the GIL held, but the GIL is released',
        'Thread 0x00001234',
        '  keyword_search.py:598 _match_name_or_path',
        '  <frozen runpy>:88 _run_code',
        'Fatal Python error: Aborted',
        'Current thread 0x00005678',
        '  freeze_log.py:133 beat',
        'Windows fatal exception: access violation reading … in …',
    ]
    assert not any('someone' in line for line in out)


def test_a_path_in_a_reason_keeps_its_file_name_only():
    out = startup_log.shareable_native_dump(
        r'Fatal Python error: failed in C:\Users\someone\x\_internal\python312.dll now')
    assert out == ['Fatal Python error: failed in python312.dll now']


def _report_for(tmp_path, monkeypatch, raw_text):
    """What the next start writes to crash.log for this native dump file."""
    import faulthandler
    import io
    shareable = tmp_path / 'logs' / 'shareable'
    shareable.mkdir(parents=True)
    (tmp_path / 'logs' / 'native_crash.raw').write_text(raw_text, encoding='utf-8')
    crash = io.StringIO()
    monkeypatch.setattr(startup_log, '_crash_file', crash)
    monkeypatch.setattr(faulthandler, 'enable', lambda **_: None)
    monkeypatch.setattr(startup_log.crash_dump, 'install', lambda *a: True)   # not in pytest itself
    startup_log._enable_native_crash_dump(str(shareable))
    startup_log._native_file.close()
    return crash.getvalue()


HANDLED = r'''Windows fatal exception: code 0x8001010d

Current thread 0x00001cd0 (most recent call first):
  File "C:\Users\someone\FFS\ffs-explorer.py", line 5497 in _browse_case
'''


def test_an_exception_in_a_run_that_ended_normally_is_not_called_a_crash(tmp_path, monkeypatch):
    # Windows' folder dialog raises and handles a COM error (0x8001010d);
    # faulthandler dumps it, but the run went on and exited normally.
    out = _report_for(tmp_path, monkeypatch, HANDLED + f'\n{startup_log._EXIT_MARK}\n')
    assert 'native crash' not in out
    assert 'ended normally' in out
    assert 'ffs-explorer.py:5497 _browse_case' in out


def test_a_dump_with_no_normal_exit_is_a_crash(tmp_path, monkeypatch):
    out = _report_for(tmp_path, monkeypatch, HANDLED)
    assert 'The previous run ended in a native crash:' in out


def test_a_normal_run_with_nothing_dumped_reports_nothing(tmp_path, monkeypatch):
    assert _report_for(tmp_path, monkeypatch, f'\n{startup_log._EXIT_MARK}\n') == ''


CRASH = r'''--- run 20261215-070452-1234
Windows fatal exception: access violation

Current thread 0x00002bc8 (most recent call first):
  File "C:\Users\someone\FFS\ffs-explorer.py", line 7796 in _open_preferences
'''


def test_a_crash_is_kept_in_its_own_file_and_names_its_dump(tmp_path, monkeypatch):
    """crash.log is replaced at every start: each crash is also kept in
    shareable/crashes/, and the private dump of that run is named (not
    copied: it can hold case text)."""
    (tmp_path / 'logs').mkdir()
    (tmp_path / 'logs' / 'crash-20261215-070452-1234.dmp').write_bytes(b'MDMP')
    report = _report_for(tmp_path, monkeypatch, CRASH)
    assert 'crash-20261215-070452-1234.dmp' in report
    assert 'ffs-explorer.py:7796 _open_preferences' in report
    kept = tmp_path / 'logs' / 'shareable' / 'crashes' / 'crash-20261215-070452-1234.log'
    assert kept.read_text(encoding='utf-8').startswith('The previous run ended in a native crash:')
    assert not list((tmp_path / 'logs' / 'shareable').rglob('*.dmp'))
    # the next run's record starts with its own run mark
    raw = (tmp_path / 'logs' / 'native_crash.raw').read_text(encoding='utf-8')
    assert startup_log._run_stamp_of(raw)


def test_a_crash_with_no_dump_says_nothing_of_one(tmp_path, monkeypatch):
    report = _report_for(tmp_path, monkeypatch, CRASH)
    assert '.dmp' not in report
    assert (tmp_path / 'logs' / 'shareable' / 'crashes' / 'crash-20261215-070452-1234.log').exists()


def test_a_handled_exception_is_not_kept_as_a_crash(tmp_path, monkeypatch):
    _report_for(tmp_path, monkeypatch, CRASH + startup_log._EXIT_MARK + '\n')
    assert not (tmp_path / 'logs' / 'shareable' / 'crashes').exists()

