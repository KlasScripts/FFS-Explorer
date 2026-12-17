"""A folder jump must not leave the Media Browser on the previous
folder's selection. The next visit shows that folder."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]


def test_media_carry_drops_another_folders_selection():
    from media_viewer import media_carry_after_folder_jump

    media, file_path, pending, context = media_carry_after_folder_jump(
        "DCIM/100APPLE",
        "Pictures/old.jpg",
        "Pictures/old.jpg",
        "Pictures/old.jpg",
        ("Pictures/old.jpg", "Pictures/other.jpg"),
    )
    assert (media, file_path, pending, context) == (None, None, None, None)

    # a file already in the folder that was opened stays
    kept = media_carry_after_folder_jump(
        "DCIM/100APPLE",
        "DCIM/100APPLE/IMG_0001.jpg",
        "DCIM/100APPLE/IMG_0001.jpg",
        "DCIM/100APPLE/IMG_0001.jpg",
        ("DCIM/100APPLE/IMG_0001.jpg",),
    )
    assert kept == (
        "DCIM/100APPLE/IMG_0001.jpg",
        "DCIM/100APPLE/IMG_0001.jpg",
        "DCIM/100APPLE/IMG_0001.jpg",
        ("DCIM/100APPLE/IMG_0001.jpg",),
    )


def test_timeline_folder_then_media_browser_shows_the_folder():
    """Timeline → the folder that holds the files, then Media Browser:
    the previous selection is not what the grid shows."""
    from PySide6.QtWidgets import QApplication
    import importlib.util

    app = QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location(
        "ffs_main_media_folder", os.path.join(ROOT, "ffs-explorer.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    w = m.FastZipBrowser()
    w._selected_only_scope = {"Pictures/old.jpg"}
    w._selected_media_path = "Pictures/old.jpg"
    w._selected_file_path = "Pictures/old.jpg"
    w._pending_media_selection = "Pictures/old.jpg"
    w._media_context = ("Pictures/old.jpg",)
    w._media_all_paths = ["Pictures/old.jpg"]
    w._media_showing_user_only = True
    applied = []
    loaded = []
    w._apply_selected_only = lambda on: applied.append(on)
    w._file_browser_settling = lambda: False
    w._file_model_media = lambda: (("DCIM/100APPLE/IMG_0001.jpg",), 1)
    w._load_media_from_file_model = lambda: loaded.append("folder")

    w._note_folder_for_media("DCIM/100APPLE")
    assert w._selected_media_path is None
    assert w._selected_file_path is None
    assert w._pending_media_selection is None
    assert w._media_context is None
    assert w._media_showing_user_only is False
    assert w._media_opened_folder == "DCIM/100APPLE"

    w.center_tabs.setCurrentIndex(1)
    assert applied == []
    assert loaded == ["folder"]
    assert w._media_opened_folder is None

    # a later visit, with no new folder jump, may use the selection again
    w.center_tabs.setCurrentIndex(0)
    w.center_tabs.setCurrentIndex(1)
    assert True in applied
    w.close()
    app.processEvents()
