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
