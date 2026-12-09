"""Unified Log windows stay available while the Timeline applies filters."""
from contextlib import closing
from types import SimpleNamespace

import timeline
import timeline_viewer as viewer
from db_utils import _open_cache_db


def test_window_filters_keep_the_original_rows_and_boundaries(tmp_path):
    case = str(tmp_path)
    with closing(_open_cache_db(case)) as cache, cache:
        timeline.ensure_schema(cache)
        cache.execute("""INSERT INTO timeline_events
            (utc_ms, script, report_rowid, field, event) VALUES (15, 'photos', 1, 'timestamp', 'needle')""")
    rows, bounds = viewer._unified_window_rows(
        (
            {"timestamp_ms": 12, "timestamp": "start", "message": "not matching"},
            {"timestamp_ms": 17, "timestamp": "end", "message": "NEEDLE found"},
        ),
        10, 20,
    )
    window = {"rows": rows, "boundaries": bounds}

    def run(*, text, scripts=None, descending=False):
        worker = viewer.TimelineQueryWorker(case, 1, {
            "start": 10, "end": 20, "scripts": scripts, "app": None, "text": text,
            "center_ms": None, "desc": descending, "limit": 100, "log_window": window,
        })
        results = []
        worker.done.connect(results.append)
        worker.run()
        result, = results
        assert "error" not in result
        return result

    mixed = run(text="needle")
    assert mixed["log_count"] == 1 and mixed["total"] == 1
    assert [row[0] for row in mixed["rows"]] == [10, 15, 17, 20]
    log_only = run(text=None, scripts=[viewer._LOG_WINDOW], descending=True)
    assert log_only["log_count"] == 2 and log_only["total"] == 0
    assert [row[0] for row in log_only["rows"]] == [20, 17, 12, 10]
    empty = run(text="no hits")
    assert empty["log_count"] == 0 and empty["rows"] == list(bounds)
    assert len(window["rows"]) == 2


def test_changing_window_requires_confirmation(monkeypatch):
    current = {"center": 100}
    focused = []
    prompts = []

    def ask(*args):
        prompts.append(args)
        return viewer.QMessageBox.StandardButton.No

    monkeypatch.setattr(viewer.QMessageBox, "question", ask)
    target = SimpleNamespace(
        _case_dir="case", _tl_log_window=current, _tl_log_worker=None,
        _timeline_when_ready=lambda go: go(), _timeline_focus_log_window=focused.append,
    )
    viewer.TimelineViewerMixin._timeline_show_unified_window(target, 100)
    assert focused == [current] and prompts == []
    viewer.TimelineViewerMixin._timeline_show_unified_window(target, 200)
    assert len(prompts) == 1 and target._tl_log_window is current
