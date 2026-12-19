"""Timeline noise (2026-12-19): background events a report declares and
file-write bursts are kept and counted, hidden only on request."""
import sqlite3
import types

import timeline
from artifact_db import write_artifact_results


def _dbs():
    res = sqlite3.connect(':memory:')
    res.execute('CREATE TABLE run_log (id INTEGER PRIMARY KEY, run_type TEXT)')
    return res, sqlite3.connect(':memory:')


def test_declared_background_events_are_kept_and_hidden_on_request():
    res, cache = _dbs()
    mod = types.SimpleNamespace(name='Usage', timestamp_fields={'t': 's'}, timeline_fields={
        't': {'meaning': 'App event', 'event': 'event_type',
              'background_events': ['NOTIFICATION_INTERRUPTION']}})
    write_artifact_results(res, 'usage', [
        {'t': 1_700_000_000, 'event_type': 'ACTIVITY_RESUMED'},
        {'t': 1_700_000_001, 'event_type': 'NOTIFICATION_INTERRUPTION'},
        {'t': 1_700_000_002, 'event_type': 'UNDECLARED_THING'}])
    timeline.build(res, cache, {'usage': mod})
    assert timeline.count(cache) == 3                                   # nothing dropped
    assert timeline.count(cache, hidden=(timeline.KIND_BACKGROUND,)) == 2
    rows, _ = timeline.query(cache, hidden=(timeline.KIND_BACKGROUND,))
    assert [r[4] for r in rows] == ['ACTIVITY_RESUMED', 'UNDECLARED_THING']   # undeclared stays in
    assert timeline.kind_counts(cache) == {'': 2, timeline.KIND_BACKGROUND: 1}


def _file_event(ms, path, field='mtime'):
    return (ms, timeline.FILES_SCRIPT, 0, field, '', 'file', 'Modified (file system)',
            timeline.FILES_SOURCE, '', path.rsplit('/', 1)[-1], path, '', '', path)


def test_file_write_bursts_become_one_row_with_every_file_kept():
    burst = [_file_event(1_700_000_000_000 + i, f'a/cache/{i}.png') for i in range(6)]
    lone = [_file_event(1_700_000_000_500, 'a/other/x.jpg'),
            _file_event(1_700_000_005_000, 'a/cache/late.png')]         # another second
    out = timeline.collapse_bursts(burst + lone)
    kinds = [e[-1] for e in out]
    assert kinds.count(timeline.KIND_BURST_MEMBER) == 6
    assert kinds.count('') == 2
    summary = [e for e in out if e[-1] == timeline.KIND_BURST]
    assert len(summary) == 1
    s = summary[0]
    assert s[0] == 1_700_000_000_000 and s[13] == 'a/cache'
    assert s[9].startswith('6 files written in cache') and '+1 more' in s[10]


def test_fewer_than_burst_min_files_stay_as_they_are():
    few = [_file_event(1_700_000_000_000, f'a/c/{i}.png') for i in range(timeline.BURST_MIN - 1)]
    assert [e[-1] for e in timeline.collapse_bursts(few)] == [''] * len(few)
