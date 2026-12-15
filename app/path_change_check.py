"""Running a slow job off the window thread with a wait message (_wait_off_window), and the check that the archive path a case points at still holds the same archive (_do_path_change_check). Moved from ffs-explorer.py."""
from contextlib import closing
from db_utils import _open_results_db, complete_run_log, start_run_log
from zip_cd_cache import extract_cd_hash as _cd_extract_hash, sidecar_hash as _cd_sidecar_hash
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QMessageBox


def _wait_off_window(parent, text: str, fn, *args):
    """fn(*args) on a worker thread, for a caller that needs the answer
    before it goes on: a small modal note stays painted and the window keeps
    drawing meanwhile (no busy cursor). The archive fingerprint read froze
    the window 3.5 s in Process Case > Browse (v0.50.150 test, 2026-12-14).
    An exception in *fn* is raised here, as if it ran in place."""
    import threading
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QProgressDialog
    box: dict = {}

    def work():
        try:
            box['result'] = fn(*args)
        except BaseException as exc:          # handed back to the caller
            box['error'] = exc

    thread = threading.Thread(target=work, name='wait-off-window', daemon=True)
    thread.start()
    thread.join(0.05)                         # quick answers show no note
    if thread.is_alive():
        note = QProgressDialog(text, None, 0, 0, parent)
        note.setWindowTitle("Please Wait")
        note.setWindowModality(Qt.WindowModality.WindowModal)
        note.setMinimumDuration(0)
        note.show()
        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: None if thread.is_alive() else loop.quit())
        timer.start(50)
        loop.exec()
        timer.stop()
        note.close()
        note.deleteLater()
    thread.join()
    if 'error' in box:
        raise box['error']
    return box.get('result')


def _fingerprints(sidecar_lookup: str, case_dir: str, zip_path: str):
    """(the case folder's stored fingerprint, the archive's own), the
    archive's read only when the case folder has one (worker thread)."""
    trusted = _cd_sidecar_hash(sidecar_lookup, case_dir)
    return trusted, (_cd_extract_hash(zip_path) if trusted else None)


def _do_path_change_check(
    parent,
    zip_path: str,
    case_dir: str,
    old_zip_path: str | None = None,
) -> bool:
    """Verify zip_path belongs to case_dir after a user-initiated path change.

    Compares the .zcd sidecar hash (trusted fingerprint already in case_dir)
    against a fresh CD extraction from zip_path.  Called only when the user
    relocates an archive or picks a different case folder — never on ordinary opens.

    old_zip_path: the previous archive path, used to locate the sidecar when
                  the archive file has been moved (sidecar is named after the
                  original basename).

    Returns True if the check passes or is inconclusive (no sidecar present,
    or archive is unreadable).  Shows an error dialog and returns False on mismatch.
    """
    sidecar_lookup = old_zip_path if old_zip_path else zip_path
    # Both fingerprints read on a worker: the case folder's .zcd copy is a
    # full read too (3.3 s on the window in Process Case > Browse on a
    # network-share case, v0.50.152 test, 2026-12-15).
    trusted, new_hash = _wait_off_window(
        parent, "Checking this archive matches the case folder…",
        _fingerprints, sidecar_lookup, case_dir, zip_path)
    if not trusted:
        return True   # no sidecar in this case folder — nothing to compare
    if new_hash is None:
        return True   # archive unreadable — allow

    passed = trusted == new_hash
    try:
        with closing(_open_results_db(case_dir)) as db:
            run_id = start_run_log(db, 'cd_integrity_check', total=1, notes=new_hash)
            complete_run_log(db, run_id, processed=1, output_rows=1 if passed else 0)
    except Exception:
        pass

    if not passed:
        QMessageBox.critical(
            parent, "Archive Mismatch",
            "The selected archive does not match this case folder's stored "
            "fingerprint.  They may belong to different extractions.\n\n"
            f"Case folder fingerprint: {trusted[:24]}…\n"
            f"New archive fingerprint: {new_hash[:24]}…\n\n"
            "Please create a new case folder for this archive.",
        )
    return passed
