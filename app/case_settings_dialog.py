"""Case Settings window (CaseSettingsDialog). Moved from ffs-explorer.py."""
import os
import pathlib
from dialog_helpers import button_row
from path_change_check import _do_path_change_check
from PySide6.QtWidgets import QDialog, QFileDialog, QLabel, QLineEdit, QVBoxLayout


class CaseSettingsDialog(QDialog):
    """Shown the first time an FFS zip is opened.

    Lets the user choose the base folder that will hold the per-zip case folder.
    The case folder is created as  <base>/<zip_stem>/  and stores:
      • casedata.db    — thumbnails and search results
      • Export/        — extracted files

    SUPERSEDED DESIGN, 2026-09-25/26 (kept as history, not a current API to
    call into): this dialog used to also offer a header-scan tier picker
    and a "Look for zip archives to extract" checkbox, running a real
    background header scan the moment this dialog was accepted and
    auto-opening archive selection once it finished. Per direct follow-up
    instruction the SAME day ("instead of doing the head[er] scan in the
    background can we instead just[,] after the user has selected how
    they want to deal with the time and date[,] the ok should be tied to
    opening process case and the hash check should be checked[,] the
    tier one should be ticked, zip and embedded media[?]"), that whole
    background-scan mechanism was replaced: this dialog now asks ONLY for
    the case folder name, and the case-creation flow instead hands off
    entirely to Process Case (opened, pre-ticked but NOT auto-run, right
    after the first-load Timestamp Display dialog's OK — see
    FastZipBrowser._open_process_dialog_for_new_case and
    app/timestamp_display.py's _timestamp_display_dialog). See
    ProcessDialog's own tier-upgrade/embedded-media/nested-archive
    controls for where those choices now live."""

    def __init__(self, zip_path: str, base_folder: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Case Folder Settings")
        self.setModal(True)
        self.setMinimumWidth(620)

        self._accepted_dir: str | None = None
        self._base_folder = base_folder
        self._zip_path = zip_path

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # FFS path display — read-only, selectable so the user can copy exhibit references
        layout.addWidget(QLabel("<b>Archive path</b>"))
        hint = QLabel("Select and copy any part of the path to use as the case name below.")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        dir_edit = QLineEdit(zip_path)
        dir_edit.setReadOnly(True)
        dir_edit.setFrame(False)
        dir_edit.setStyleSheet("background: transparent;")
        layout.addWidget(dir_edit)

        layout.addSpacing(6)

        # Case folder name
        layout.addWidget(QLabel("<b>Case folder name</b>"))
        self._name_edit = QLineEdit()
        self._name_edit.setText(pathlib.Path(zip_path).stem)
        self._name_edit.textChanged.connect(self._on_name_changed)
        layout.addWidget(self._name_edit)

        layout.addStretch()

        # Buttons
        btn_row, _cancel_btn, self._save_btn = button_row(
            self, ok_text="Save Settings", on_ok=self._on_save)
        layout.addLayout(btn_row)

        self._on_name_changed()

    def _on_name_changed(self):
        self._save_btn.setEnabled(bool(self._name_edit.text().strip()))

    def _on_save(self):
        base = self._base_folder
        name = self._name_edit.text().strip()
        if not name:
            return
        if not base:
            # No global root set — ask user to pick a folder directly
            base = QFileDialog.getExistingDirectory(self, "Select Base Folder")
            if not base:
                return
            self._base_folder = base
        case_dir = os.path.join(base, name)
        if os.path.isdir(case_dir):
            from PySide6.QtWidgets import QMessageBox
            ans = QMessageBox.question(
                self,
                "Case Folder Already Exists",
                f"A folder named <b>{name}</b> already exists at this location.<br><br>"
                f"<b>{case_dir}</b><br><br>"
                "Use the existing folder? (Cache and exports will be shared.)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            if not _do_path_change_check(self, self._zip_path, case_dir):
                return
        self._accepted_dir = case_dir
        self.accept()

    @property
    def case_dir(self) -> str | None:
        return self._accepted_dir
