"""Real WebEngine checks for the Safari and Chrome Pages report filter.

Run synthetic checks with FFS_TEST_WEBENGINE=1 venv/bin/python -m pytest
tests/test_cache_page_validation.py on a desktop session. To check a GTD
archive, pass its ZIP and any known-good URL prefixes to the same harness:

    PYTHONPATH=app venv/bin/python tests/test_cache_page_validation.py ios cached ZIP URL
    PYTHONPATH=app venv/bin/python tests/test_cache_page_validation.py android response_date_epoch ZIP URL

Archive mode prints the decision and archive source path for every candidate.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# Use a fresh process so the replay scheme and offline settings are registered
# before QApplication, independent of the order in which Qt tests run.
@pytest.mark.skipif(os.environ.get('FFS_TEST_WEBENGINE') != '1',
                    reason='requires a desktop session with Qt WebEngine access')
@pytest.mark.parametrize('platform, time_field', [
    ('ios', 'cached'), ('android', 'response_date_epoch'),
])
def test_cache_page_filter(platform, time_field):
    subprocess.run(
        [sys.executable, __file__, platform, time_field],
        cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(ROOT / 'app')},
        check=True, timeout=60,
    )


def test_keep_content_and_inconclusive_results():
    from cache_page_validation import BLANK, PREVIEW, REPLAY, UNVERIFIED, apply_page_validation

    rows = [{'url': value} for value in ('preview', 'replay', 'blank', 'uncertain')]
    kept, inconclusive = apply_page_validation(rows, [PREVIEW, REPLAY, BLANK, UNVERIFIED])
    assert [row['url'] for row in kept] == ['preview', 'replay', 'uncertain']
    assert inconclusive == 1
    kept, inconclusive = apply_page_validation(rows, [BLANK])
    assert len(kept) == inconclusive == len(rows)
    assert all('preview_validation' not in row for row in rows)


def main():
    import tempfile

    import cache_replay
    import replay_store
    from chrome_cache import build_synthetic_mhtml

    cache_replay.prepare_web_engine()
    from PySide6.QtCore import QBuffer, QIODevice, QTimer
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from artifact_runner import load_artifacts
    from artifact_viewer import ArtifactRunnerWorker
    from cache_page_validation import PREVIEW, REPLAY, UNVERIFIED

    platform, time_field, *sample = sys.argv[1:]
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    script_name = 'safari_cache_pages' if platform == 'ios' else 'chrome_cache_pages'
    module = dict(load_artifacts(platform)[0])[script_name]
    assert module.replay_fields['time'] == time_field

    class FilterWorker(ArtifactRunnerWorker):
        def run(self):
            self.kept = self._filter_cache_pages(rows, module.replay_fields)

    image = QImage(80, 80, QImage.Format.Format_RGB32)
    image.fill(0xffe02010)
    buffer = QBuffer()
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, 'PNG')
    pixel = bytes(buffer.data())
    image_url = 'https://sample.test/photo.png'
    pages = {
        'text': b'<body>Hi</body>',
        'image': b'<body><img width="80" height="80" src="/photo.png"></body>',
        'replay': b"<body><script>setTimeout(() => document.body.append('Replay text'), 150)</script></body>",
        'blank': b'<head><title>Cached URL</title></head><body><div></div></body>',
        'uncertain': b'<body><iframe></iframe></body>',
        'failed': b'<body></body>',
    }
    with tempfile.TemporaryDirectory() as folder:
        if sample:
            from zip_cd_cache import CachedZipView, load, save
            from adapters.ffs import FfsAdapter, _build_guid_bundle_map
            from artifact_runner import run_artifact

            archive, *expected_urls = sample
            assert save(archive, folder)
            infos = load(archive, folder)
            view = CachedZipView(archive, infos)
            names = frozenset(info.filename for info in infos)
            adapter = FfsAdapter.detect(view, names)
            mapping = _build_guid_bundle_map(
                archive, names, z=view, container_prefix=adapter.resolve('mobile/Containers/'))
            rows, error = run_artifact(script_name, module, archive, adapter, folder,
                                       zip_obj=view, guid_to_bundle=mapping)
            assert not error, error
            assert rows, 'No reconstructed pages to validate'
            worker = FilterWorker([], '', None, None, platform)
            worker.log.connect(print)
            worker.finished.connect(app.quit)
            worker.start()
            app.exec()
            kept_by_id = {(r['url'], r['reconstructed_mhtml_path']): r['preview_validation']
                          for r in worker.kept}
            for row in rows:
                url = row['url']
                print(kept_by_id.get((url, row['reconstructed_mhtml_path']), 'Omitted'), url,
                      row.get('raw_ui_path', ''), sep='\t')
            for url_prefix in expected_urls:
                assert any(url.startswith(url_prefix) and status in (PREVIEW, REPLAY)
                           for (url, _), status in kept_by_id.items()), url_prefix
            return

        records = [{'url': f'https://sample.test/{key}', 'body': html, 'type': 'text/html'}
                   for key, html in pages.items() if key != 'failed']
        records.append({'url': image_url, 'body': pixel, 'type': 'image/png'})
        index = replay_store.write(folder, records, 'Synthetic cache')
        rows = []
        for key, html in pages.items():
            url = f'https://sample.test/{key}'
            path = Path(folder) / f'{key}.mhtml'
            path.write_bytes(build_synthetic_mhtml(url, html, {image_url: (pixel, 'image/png')}))
            rows.append({'url': url, 'replay_index': index, time_field: 1700000000,
                         'reconstructed_mhtml_path': str(path)})
        worker = FilterWorker([], '', None, None, platform)
        worker.finished.connect(app.quit)
        QTimer.singleShot(35000, app.quit)
        worker.start()
        app.exec()
        assert not worker.isRunning()
        actual = {r['url'].rsplit('/', 1)[-1]: r['preview_validation'] for r in worker.kept}
        assert actual == {'text': PREVIEW, 'image': PREVIEW, 'replay': REPLAY,
                          'uncertain': UNVERIFIED, 'failed': UNVERIFIED}, actual



def test_replay_is_blank_only_if_every_look_was():
    from cache_page_validation import replay_verdict
    assert replay_verdict(['blank'] * 5) == 'blank'
    assert replay_verdict(['blank', 'uncertain', 'blank']) == 'uncertain'
    assert replay_verdict(['blank', None, 'blank']) is None      # probe failed: kept
    assert replay_verdict([]) == 'blank'


def test_lanes_return_results_in_input_order(monkeypatch):
    """Pages finish in any order across lanes; the results come back in the
    rows' order, each row checked once, with progress after every row."""
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, QTimer
    from PySide6.QtWidgets import QApplication
    import cache_page_validation as cpv

    app = QApplication.instance() or QApplication([])
    checked = []

    class FakeLane(QObject):
        def __init__(self, owner, fields, stores):
            super().__init__(owner)
            self._owner = owner

        def check(self, index, row):
            checked.append(index)
            # later rows finish first, so lanes complete out of order
            QTimer.singleShot(30 - index, self,
                              lambda: self._owner._lane_done(self, index, f"r{row['n']}"))

    monkeypatch.setattr(cpv, '_PageCheck', FakeLane)
    rows = [{'n': n} for n in range(25)]
    validation = cpv.CachePageValidation(rows, {}, lanes=4)
    progress, done = [], []
    validation.progress.connect(lambda n, total: progress.append((n, total)))
    validation.finished.connect(done.append)
    validation.start()
    deadline = __import__('time').monotonic() + 5
    while not done and __import__('time').monotonic() < deadline:
        app.processEvents()
    assert done == [[f"r{n}" for n in range(25)]]
    assert sorted(checked) == list(range(25))
    assert progress == [(n, 25) for n in range(1, 26)]
    assert len(validation._lanes) == 4


def test_no_rows_finishes_at_once():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    import cache_page_validation as cpv
    QApplication.instance() or QApplication([])
    done = []
    validation = cpv.CachePageValidation([], {})
    validation.finished.connect(done.append)
    validation.start()
    assert done == [[]]

if __name__ == '__main__':
    main()
