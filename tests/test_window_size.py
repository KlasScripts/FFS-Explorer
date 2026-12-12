"""Only the examiner sizes the main window: nothing shown inside it may
grow it (2026-12-11: SMS Messages' "Live rows only…" line, one line
2,783 px wide, made the window 3,364 px, off the screen)."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT, os.path.join(ROOT, "tests")]


def test_a_long_line_does_not_grow_the_window():
    from PySide6.QtWidgets import QApplication, QLabel
    from test_bookmark_tree import _main_module, _settle
    app = QApplication.instance() or QApplication([])
    w = _main_module().FastZipBrowser()
    w.resize(1280, 800)
    w.show()
    _settle(app, lambda: False, 0.3)
    long_text = "Live rows only. " + "Deleted and changed records: none found; " * 60

    # the report's deleted-records line wraps
    w._art_deleted_link.setText(long_text)
    w._art_deleted_link.setVisible(True)
    assert w._art_deleted_link.minimumSizeHint().width() < 400

    # and any one-line label anywhere still leaves the window as it was
    stray = QLabel(long_text)
    w.centralWidget().layout().addWidget(stray)
    _settle(app, lambda: False, 0.3)
    assert stray.minimumSizeHint().width() > 2000
    assert (w.width(), w.height()) == (1280, 800)

    # a one-line label made later, anywhere in the window, gives way too
    path = QLabel("mobile/Containers/Data/Application/" + "E81161FB-2689-4" * 40)
    w._file_stack.parentWidget().layout().addWidget(path)
    _settle(app, lambda: False, 0.3)
    assert path.minimumWidth() == 1 and path.minimumSizeHint().width() > 1000
    w.close()


def test_header_row_is_short():
    import os_coverage
    from adapters.graykey import missing_ut_short
    full = os_coverage.warning("iOS", "18.0")
    assert full and len(full) > 200
    assert os_coverage.short_warning("iOS", "18.0") == "⚠ Locations not checked on iOS 18.0"
    assert os_coverage.short_warning("iOS", "") == "⚠ Locations not checked: iOS version unknown"
    lo, _hi = os_coverage.CHECKED["iOS"]
    assert os_coverage.short_warning("iOS", f"{lo}.1") is None
    assert missing_ut_short(1234) == "⚠ 1,234 file(s) with no UT time" and missing_ut_short(0) is None
