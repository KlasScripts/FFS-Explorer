"""Unified Log captures read in place (no copy), the search progress dialog,
and the quick check's caution (2026-12-18).

The helper's ZIP reading is tested in native/unified_log (cargo test). On
CTF23 iOS 16.5 the in-place helper gave the same records as the copied
capture, record for record: search (full and quick), a Timeline window and
the Selected Records shared scan (949 trace files).
"""
import os
import sys
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]

import json  # noqa: E402

import unified_log_case  # noqa: E402
import unified_log_search as uls  # noqa: E402


def _opener(zip_path):
    # test fixture: a zip this test wrote itself
    with zipfile.ZipFile(zip_path) as archive:
        infos = {info.filename: info for info in archive.infolist()}

    def open_entry(name):
        raise AssertionError("an in-place capture must not be copied")
    open_entry.zip_path = str(zip_path)
    open_entry.info = infos.__getitem__
    return open_entry


def test_capture_is_described_not_copied(tmp_path):
    zip_path = tmp_path / "evidence.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("db/diagnostics/Persist/1.tracev3", b"trace" * 100, zipfile.ZIP_DEFLATED)
        archive.writestr("db/uuidtext/dsc/" + "A" * 32, b"strings", zipfile.ZIP_STORED)
    entries = {"Persist/1.tracev3": "db/diagnostics/Persist/1.tracev3",
               "dsc/" + "A" * 32: "db/uuidtext/dsc/" + "A" * 32}
    work = tmp_path / "work"
    work.mkdir()
    path = unified_log_case._log_input(work, "db", entries, _opener(zip_path))
    assert path.name == "capture.json" and not (work / "capture").exists()
    manifest = json.loads(path.read_text())
    assert manifest["zip"] == str(zip_path)
    rows = {row[0]: row for row in manifest["files"]}
    with zipfile.ZipFile(zip_path) as archive:
        info = archive.getinfo("db/diagnostics/Persist/1.tracev3")
    assert rows["Persist/1.tracev3"][1:] == [info.header_offset, info.compress_size, info.file_size, 8, info.CRC]
    assert rows["dsc/" + "A" * 32][4] == 0


def test_an_entry_the_helper_cannot_read_is_copied_instead(tmp_path):
    zip_path = tmp_path / "evidence.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("db/diagnostics/Persist/1.tracev3", b"trace" * 100, zipfile.ZIP_BZIP2)
    entries = {"Persist/1.tracev3": "db/diagnostics/Persist/1.tracev3"}
    copied = []

    def open_entry(name):
        import io
        copied.append(name)
        return io.BytesIO(b"trace" * 100)
    open_entry.zip_path, open_entry.info = _opener(zip_path).zip_path, _opener(zip_path).info
    work = tmp_path / "work"
    work.mkdir()
    folder = unified_log_case._log_input(work, "db", entries, open_entry)
    assert folder == work / "capture" and copied == ["db/diagnostics/Persist/1.tracev3"]
    assert (folder / "Persist/1.tracev3").read_bytes() == b"trace" * 100
    # an opener with no entry info (older callers, tests) copies too
    plain = lambda name: open_entry(name)  # noqa: E731
    other = tmp_path / "other"
    other.mkdir()
    assert unified_log_case._log_input(other, "db", entries, plain) == other / "capture"


def test_quick_search_says_what_it_misses():
    meta = {"term": "782135", "record_count": 3, "saved_count": 3, "complete": True,
            "trace_files": 949, "decoded_files": 3}
    assert uls.QUICK_CAUTION in uls.summary_text(dict(meta, exact=False))
    assert uls.QUICK_CAUTION in uls.summary_text(dict(meta, exact=0))      # kept before the change
    assert uls.QUICK_CAUTION not in uls.summary_text(dict(meta, exact=1))


def test_dialog_shows_files_records_and_time_left(monkeypatch):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    clock = [100.0]
    monkeypatch.setattr(uls.time, "monotonic", lambda: clock[0])
    dialog = uls.UnifiedLogSearchDialog("4484797", quick=False)
    dialog.add_step("Searching log capture 1 of 1…")
    info = {"files_done": 0, "files_total": 949, "bytes_done": 0, "bytes_total": 1000}
    dialog.update_progress(1, 1, info)
    assert "left" not in dialog._label.text()          # nothing to go on yet
    clock[0] = 102.0
    dialog.set_records(12)
    dialog.update_progress(1, 1, dict(info, files_done=200, bytes_done=250))
    text = dialog._label.text()
    assert "Decoded 200 / 949 trace files" in text and "12 records found" in text
    assert "about 6 s left" in text                    # 750 bytes at 125 a second
    assert dialog._bar.value() == 250
    stopped = []
    dialog.cancelled.connect(lambda: stopped.append(True))
    dialog._on_button()
    assert stopped == [True]
    dialog.finish("1,648 log records")
    assert dialog._button.text() == "Close" and dialog._label.text() == "1,648 log records"
    assert uls.eta_text(150) == "about 2 min left"


def test_search_all_shows_no_dialog_of_its_own(monkeypatch):
    from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit,
                                   QPushButton, QTreeView, QVBoxLayout, QWidget)
    QApplication.instance() or QApplication([])

    class Host(QWidget, uls.UnifiedLogSearchMixin):
        all_mode = False

        def __init__(self):
            super().__init__()
            self.search_mode_combo = QComboBox()
            self.search_field, self.search_status = QLineEdit(), QLabel()
            self.search_btn, self.search_stop_btn = QPushButton(), QPushButton()
            self.search_results_view, self.search_scope_combo = QTreeView(), QComboBox()
            self.search_layout_combo = QComboBox()
            row, layout = QHBoxLayout(), QVBoxLayout(self)
            row.addWidget(self.search_mode_combo)
            layout.addLayout(row)
            self._ul_build_widgets(row, layout)

        def _sa_active(self):
            return self.all_mode

    host = Host()
    host._ul_open_dialog("bob", exact=True)
    assert host._ul_dialog is not None and host._ul_dialog.isVisible()
    first = host._ul_dialog
    host.all_mode = True
    host._ul_open_dialog("bob", exact=True)
    assert host._ul_dialog is None and first._button.text() == "Close"


def test_decoder_threads_follow_cores_and_free_memory(monkeypatch):
    import psutil
    import worker_counts
    from types import SimpleNamespace
    monkeypatch.setattr(worker_counts, "physical_cores", lambda: 32)
    gib = 1024 ** 3
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=64 * gib))
    assert unified_log_case.decoder_workers() == 32          # no cap of 8 any more
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=int(3.5 * gib)))
    assert unified_log_case.decoder_workers() == 5           # (3.5 GB - 1.5 GB) / 400 MB
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=gib))
    assert unified_log_case.decoder_workers() == 1
