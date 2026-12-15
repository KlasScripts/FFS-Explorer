"""Preferences window (PreferencesDialog). Moved from ffs-explorer.py."""
import embedded_media_skip_list
import freeze_log
import off_window
import stage_timing
import startup_log
import user_media_ignore_list
from app_prefs import CASE_SLOT_OPTIONS, _DEFAULT_CASE_NAME_SLOTS, _apply_worker_processes, _format_archive_entry, _load_prefs, _save_prefs
from contextlib import closing
from db_utils import _open_results_db, load_case_setting
from dialog_helpers import NOTE_STYLE, WARNING_STYLE, button_row, note_label
from functools import partial
from header_scan_helpers import _HEADER_SCAN_TIER_LABELS, _show_scan_folders_dialog
from media_list_dialogs import UserMediaIgnoreListDialog
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget


class PreferencesDialog(QDialog):
    """Global (cross-case) application preferences."""

    # The tabs (2026-12-12, owner: "the preferance need to be update to have
    # tabs so there is a cleaner view of what is being down i want the user
    # to understnat ever step")
    TAB_GENERAL, TAB_PERFORMANCE, TAB_MEDIA, TAB_AI = range(4)

    def __init__(self, parent=None, example_archive: dict | None = None,
                 start_tab: int | None = None):
        super().__init__(parent)
        self.setWindowTitle("Preferences")
        self.setModal(True)
        self.setMinimumWidth(640)
        prefs = _load_prefs()

        # Example archive used for the live preview; fall back to placeholder.
        self._example_archive = example_archive or {
            'path':     '/case_data/MyCase/extraction.zip',
            'case_dir': '/case_data/MyCase',
            'label':    'Apple iPhone 14 · iOS 17.4',
        }

        outer = QVBoxLayout(self)
        self._tabs = QTabWidget()
        outer.addWidget(self._tabs, 1)

        def new_tab(title: str) -> QVBoxLayout:
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setSpacing(8)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(page)
            self._tabs.addTab(scroll, title)
            return lay

        layout = new_tab("General")

        # ── Case Data Root ────────────────────────────────────────────────────
        layout.addWidget(QLabel("<b>Case Data Root</b>"))
        layout.addWidget(QLabel(
            "New archives will store their cache and exports inside a subfolder here. "
            "Leave blank to be prompted each time."
        ))
        ssd_note = QLabel(
            "<i>Tip: Use an SSD for this location. The cache involves many small random "
            "reads and writes — an SSD will significantly improve load and scan times.</i>"
        )
        ssd_note.setWordWrap(True)
        layout.addWidget(ssd_note)

        root_row = QHBoxLayout()
        self._root_edit = QLineEdit(prefs.get('case_data_root', ''))
        self._root_edit.setPlaceholderText("Not set — will ask each time")
        root_row.addWidget(self._root_edit, 1)
        browse_btn = QPushButton("Browse…")
        browse_btn.setFixedWidth(80)
        browse_btn.clicked.connect(self._browse)
        root_row.addWidget(browse_btn)
        layout.addLayout(root_row)

        # ── Case Menu Display ─────────────────────────────────────────────────
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(sep)
        layout.addWidget(QLabel("<b>Case Menu Display</b>"))
        layout.addWidget(QLabel(
            "Choose up to five pieces of information to show for each case. "
            "Slots are joined left to right; empty slots are skipped."
        ))

        slots_grid = QGridLayout()
        slots_grid.setColumnStretch(1, 1)
        current_slots = prefs.get('case_name_slots', _DEFAULT_CASE_NAME_SLOTS)
        self._slot_combos: list[QComboBox] = []
        for i in range(5):
            slots_grid.addWidget(QLabel(f"Slot {i + 1}:"), i, 0)
            combo = QComboBox()
            for display, key in CASE_SLOT_OPTIONS:
                combo.addItem(display, userData=key)
            target = current_slots[i] if i < len(current_slots) else 'none'
            idx = next((j for j, (_, k) in enumerate(CASE_SLOT_OPTIONS) if k == target),
                       len(CASE_SLOT_OPTIONS) - 1)
            combo.setCurrentIndex(idx)
            combo.currentIndexChanged.connect(self._update_preview)
            slots_grid.addWidget(combo, i, 1)
            self._slot_combos.append(combo)
        layout.addLayout(slots_grid)

        sort_row = QHBoxLayout()
        sort_row.addWidget(QLabel("Sort order:"))
        self._sort_combo = QComboBox()
        self._sort_combo.addItem("Most Recent First", userData="recent")
        self._sort_combo.addItem("Alphabetical",      userData="alphabetical")
        self._sort_combo.setCurrentIndex(
            0 if prefs.get('case_sort_order', 'recent') == 'recent' else 1)
        sort_row.addWidget(self._sort_combo)
        sort_row.addStretch()
        layout.addLayout(sort_row)

        layout.addWidget(QLabel("Preview:"))
        self._preview_label = QLabel()
        self._preview_label.setWordWrap(True)
        self._preview_label.setStyleSheet(
            "background:#f5f5f5; border:1px solid #ccc; border-radius:4px; padding:4px 8px;")
        layout.addWidget(self._preview_label)
        self._update_preview()

        layout.addStretch()

        # ── Performance ──────────────────────────────────────────────────────
        layout = new_tab("Performance")
        layout.addWidget(QLabel("<b>Performance</b>"))
        import worker_counts
        cores = worker_counts.logical_cores()
        phys = worker_counts.physical_cores()
        perf_grid = QGridLayout()
        perf_grid.addWidget(QLabel("CPU-heavy stages:"), 0, 0)
        self._worker_spin = QSpinBox()
        self._worker_spin.setRange(0, cores)
        self._worker_spin.setSpecialValueText(f"Automatic ({worker_counts.auto_cpu()})")
        self._worker_spin.setValue(min(cores, int(prefs.get(worker_counts.CPU_PREF, 0))))
        perf_grid.addWidget(self._worker_spin, 0, 1)
        perf_grid.addWidget(QLabel("Disk-heavy stages:"), 1, 0)
        self._disk_spin = QSpinBox()
        self._disk_spin.setRange(0, cores)
        self._disk_spin.setSpecialValueText(f"Automatic ({worker_counts.auto_disk()})")
        self._disk_spin.setValue(min(cores, int(prefs.get(worker_counts.DISK_PREF, 0))))
        perf_grid.addWidget(self._disk_spin, 1, 1)
        cores_text = (f"{phys} cores" if phys == cores
                      else f"{phys} cores, {cores} threads")
        perf_grid.addWidget(QLabel(f"workers ({cores_text})"), 0, 2, 2, 1)
        perf_grid.setColumnStretch(3, 1)
        layout.addLayout(perf_grid)
        layout.addWidget(note_label(
            "CPU-heavy: the embedded-media sweep, the media metadata stage "
            "and LevelDB indexing. They keep getting faster with more "
            "workers until every core is busy; automatic is one per core, "
            "one left for the window. Disk-heavy: Keyword Search, duplicate "
            "checking and the header scan. They read the whole archive or "
            "much of it; past some number of readers the disk is the limit. "
            "Workers run below normal priority, so the window stays "
            "responsive. Applies to the next stage started."))
        self._perf_log_check = QCheckBox(
            "Record a performance log (stage_timing.tsv in the case folder)")
        self._perf_log_check.setChecked(bool(prefs.get('performance_log', True)))
        layout.addWidget(self._perf_log_check)
        self._freeze_log_check = QCheckBox(
            "Log window freezes (turn on to look into a hang or crash)")
        self._freeze_log_check.setChecked(bool(prefs.get('freeze_log', False)))
        layout.addWidget(self._freeze_log_check)
        layout.addWidget(note_label(
            "Off by default. When on, every time the window stops responding "
            "for more than half a second, the log (Tools > Open Log Folder) "
            "records where the app's code was, code locations only, never "
            "case data. To do that it briefly holds every thread's place in "
            "the code, which can get in the way of the app's own work, so "
            "leave it off unless you are tracking down a problem. Applies "
            "at once."))

        layout.addStretch()

        # ── Media Browser ────────────────────────────────────────────────────
        layout = new_tab("Media && Views")
        self._build_media_views_explainer(layout, parent)
        layout.addWidget(QLabel("<b>Media Browser</b>"))
        page_size_row = QHBoxLayout()
        page_size_row.addWidget(QLabel("Thumbnails per page:"))
        self._media_page_size_spin = QSpinBox()
        self._media_page_size_spin.setRange(50, 5000)
        self._media_page_size_spin.setSingleStep(50)
        self._media_page_size_spin.setValue(
            int(prefs.get('media_page_size', 500)))
        page_size_row.addWidget(self._media_page_size_spin)
        page_size_row.addStretch()
        layout.addLayout(page_size_row)
        layout.addWidget(note_label(
            "A folder with more media files than this is split into "
            "pages — the current page decodes eagerly, and the next "
            "page's own thumbnails are already being prepared in the "
            "background while you look at this one. A larger number "
            "means fewer pages to click through, at the cost of a "
            "longer wait for the LAST thumbnail on each page to "
            "finish (earlier ones still appear as soon as they're "
            "ready) and more memory held at once. Takes effect the "
            "next time a folder (or the Embedded Media button) is "
            "loaded — not for a page already open."))


        # "User Media" filter's own ignore-list edit permission — added
        # 2026-09-27, direct request, OFF by default. See
        # user_media_ignore_list.py's own docstring for the full design.
        ignore_row = QHBoxLayout()
        self._user_media_ignore_check = QCheckBox(
            "Allow adding to the ignore list")
        self._user_media_ignore_check.setChecked(
            bool(prefs.get('user_media_ignore_editable', False)))
        self._user_media_ignore_check.toggled.connect(
            self._on_user_media_ignore_toggled)
        ignore_row.addWidget(self._user_media_ignore_check)
        ignore_row.addStretch()
        manage_list_btn = QPushButton("Manage Ignore List…")
        manage_list_btn.clicked.connect(self._show_user_media_ignore_dialog)
        ignore_row.addWidget(manage_list_btn)
        layout.addLayout(ignore_row)
        layout.addWidget(note_label(
            "⚠ An entry on the ignore list is left out of User Media, Web "
            "Cache Media, zip unpacking, EXIF and the embedded-media "
            "sweep (the header scan still reads it): it can hide genuine evidence if used carelessly (including "
            "entries someone else already added, if this list came from a "
            "shared repo). Only add an entry once you've confirmed it holds "
            "nothing worth seeing. Removing an entry is always allowed; the "
            "views then ask for Process Case to read what it left out.",
            style=WARNING_STYLE))

        # This case's "Not Relevant" review (moved here 2026-12-12 from the
        # User Media bookmark row's right-click menu): the dialog closes
        # and the window runs it (FastZipBrowser._open_preferences).
        self.case_action: str | None = None
        has_case = bool(getattr(parent, '_case_dir', None))
        case_row = QHBoxLayout()
        case_row.addWidget(QLabel("This case:"))
        for label, action, tip in (
                ("Show Media Marked \"Not Relevant\"", 'seen',
                 "The User Media files marked \"Not Relevant\", to check them."),
                ("Show Media Excluded by Ignore List", 'ignored',
                 "The User Media files the ignore list leaves out, to check it."),
                ("Reset \"Not Relevant\" Marks…", 'reset',
                 "Un-mark every file marked \"Not Relevant\" in this case, "
                 "and select them again.")):
            btn = QPushButton(label)
            btn.setToolTip(tip if has_case else "Open a case first.")
            btn.setEnabled(has_case)
            btn.clicked.connect(partial(self._choose_case_action, action))
            case_row.addWidget(btn)
        case_row.addStretch()
        layout.addLayout(case_row)

        layout.addStretch()

        # ── AI Access ─────────────────────────────────────────────────────────
        layout = new_tab("AI")
        layout.addWidget(QLabel("<b>AI Access</b>"))
        self._ai_check = QCheckBox(
            "Allow AI access features (adds a Tools menu to share processed "
            "case data with an AI client — always off per case until "
            "explicitly enabled)")
        self._ai_check.setChecked(bool(prefs.get('ai_enabled', False)))
        layout.addWidget(self._ai_check)
        ai_row = QHBoxLayout()
        ai_row.addWidget(QLabel("Default model backend:"))
        self._ai_backend_combo = QComboBox()
        self._ai_backend_combo.addItem(
            "Local model (LM Studio) — case data stays on this machine", "local")
        self._ai_backend_combo.addItem(
            "Claude (Anthropic cloud) — case data leaves this machine", "claude")
        self._ai_backend_combo.setCurrentIndex(
            1 if prefs.get('ai_backend', 'local') == 'claude' else 0)
        self._ai_backend_combo.setEnabled(self._ai_check.isChecked())
        self._ai_check.toggled.connect(self._ai_backend_combo.setEnabled)
        ai_row.addWidget(self._ai_backend_combo, 1)
        layout.addLayout(ai_row)

        self._ai_dev_check = QCheckBox(
            "Developer mode: reuse a fixed port + token across restarts")
        self._ai_dev_check.setChecked(bool(prefs.get('ai_dev_persist_credentials', False)))
        self._ai_dev_check.setEnabled(self._ai_check.isChecked())
        self._ai_check.toggled.connect(self._ai_dev_check.setEnabled)
        layout.addWidget(self._ai_dev_check)
        layout.addWidget(note_label(
            "⚠ Normally the port and bearer token are regenerated every "
            "time AI access starts, so an external client's saved "
            "credential goes stale the moment the server restarts. This "
            "instead writes them in PLAINTEXT to dev_mcp_credentials.json "
            "and reuses them every time, so a tool like Claude Code only "
            "needs `claude mcp add` run once. Anyone who can read that "
            "file (or the process's memory) on this machine can reach the "
            "server for as long as it stays valid. Leave off outside your "
            "own dev machine.",
            style=WARNING_STYLE))

        layout.addStretch()

        # ── Buttons ───────────────────────────────────────────────────────────
        btn_row, _cancel_btn, _save_btn = button_row(self, ok_text="Save", on_ok=self._on_save)
        outer.addLayout(btn_row)
        if start_tab is not None:
            self._tabs.setCurrentIndex(start_tab)
        self.resize(self.width(), 700)

    def _build_media_views_explainer(self, layout, win) -> None:
        """The Media & Views tab's account of what the User Media and Web
        Cache Media views show and what they leave out, for the open case
        when there is one (owner, 2026-12-12: "i am really consered that
        after the user has viewed all files they have in really done so...
        what is media file view. what folders are included and what are
        spesificly exscluded. and the same for web chae... how are media
        files defined"). Read-only: the controls are further down."""
        adapter = getattr(win, '_adapter', None) if getattr(win, '_case_dir', None) else None
        heading = lambda t: layout.addWidget(QLabel(f"<b>{t}</b>"))

        heading("The two views")
        layout.addWidget(note_label(
            "<b>User Media</b>: every picture and video anywhere the phone and its "
            "apps keep what the user made, received or looked at, i.e. everywhere "
            "but the folders that hold no user data: app data, the camera roll, message attachments (iMessage, SMS, MMS, "
            "chat apps), mail, notes, iCloud Drive, contact photos, notification "
            "pictures, recent-app screenshots, and the same for every other user "
            "or work profile on the phone.<br><br>"
            "<b>Web Cache Media</b>: pictures a browser or app downloaded to show "
            "a web page, found inside web cache records by Process Case's "
            "embedded-media sweep. They were on the user's screen, but the user "
            "didn't necessarily choose or save them, so they are not in User Media "
            "and have a view of their own."))

        heading("How a file counts as a picture or video")
        layout.addWidget(note_label(
            "By its extension (.jpg, .heic, .png, .mp4…), or by its content: "
            "the header scan reads the start of every file in scope (below), "
            "whatever its extension (Standard), so a picture renamed to .txt, "
            ".db or with no extension is still found. Files unpacked from zip "
            "files are checked the same way. Pictures stored inside databases "
            "and property lists are found by the embedded-media sweep and listed "
            "inside their database. Empty (0-byte) files are left out."))
        if adapter is not None:
            try:
                with closing(_open_results_db(win._case_dir)) as db:
                    tier = int(load_case_setting(db, 'header_scan_complete_tier', '0') or 0)
            except Exception:
                tier = 0
            if tier >= 2:
                state = f"This case: {_HEADER_SCAN_TIER_LABELS[tier]}: done."
                style = NOTE_STYLE
            else:
                state = ("This case: " + ("no header scan yet" if tier == 0
                                          else _HEADER_SCAN_TIER_LABELS[1])
                         + ". Files with a known extension have not been checked; "
                           "opening a view offers to run the Standard scan.")
                style = WARNING_STYLE
            layout.addWidget(note_label(state, style=style))

        heading("Where they look")
        import scan_rules
        try:
            android = win._is_android_archive() if adapter is not None else None
        except Exception:
            android = None
        plats = ['android'] if android else ['ios'] if android is not None else ['ios', 'android']
        n_out = sum(len(scan_rules.exclude_rules(p)) for p in plats)
        layout.addWidget(note_label(
            "Everywhere in the extraction except the folders that hold no user data "
            f"({n_out}: app installs, the phone's own system files, files Apple or "
            "Google downloads to every phone, and second views of folders already "
            "scanned). The same for the header scan, zip unpacking, the embedded-media "
            "sweep and Keyword Search's \"All User Data\" (one list, "
            "config/scan_rules_ios.json and scan_rules_android.json). A folder not "
            "on the list is always included, so a new one an app or update adds "
            "is never missed."))
        out_row = QHBoxLayout()
        out_btn = QPushButton("Folders That Aren't User Data…")
        out_btn.setToolTip("Each left-out folder, with the reason it holds no user data.")
        out_btn.clicked.connect(lambda: _show_scan_folders_dialog(self, adapter, android))
        out_row.addWidget(out_btn)
        out_row.addStretch()
        layout.addLayout(out_row)

        heading("Apps and folders you skip: the ignore list")
        layout.addWidget(note_label(
            "Entries here are left out of User Media, Web Cache Media, zip "
            "unpacking, EXIF and the embedded-media sweep, e.g. an app whose "
            "pictures are never relevant (a streaming app's posters). The header "
            "scan still reads them, so they keep their type and can be reviewed "
            "with \"Show Media Excluded by Ignore List\". App folders are stored "
            "by app id, so an entry applies to every case. Counts are the "
            "pictures and videos each entry leaves out of User Media in this "
            "case."))
        self._ignore_counts_list = QListWidget()
        self._ignore_counts_list.setMaximumHeight(140)
        layout.addWidget(self._ignore_counts_list)
        self._fill_ignore_counts(win, adapter)
        ign_row = QHBoxLayout()
        ign_btn = QPushButton("Manage Ignore List…")
        ign_btn.setToolTip("Apps and folders you choose to skip, on top of the folders "
                           "that hold no user data.")
        ign_btn.clicked.connect(self._show_user_media_ignore_dialog)
        ign_row.addWidget(ign_btn)
        ign_row.addStretch()
        layout.addLayout(ign_row)

        heading("Also left out")
        skip_n = len(embedded_media_skip_list.load(win._skip_list_platform())) \
            if adapter is not None and hasattr(win, '_skip_list_platform') else None
        layout.addWidget(note_label(
            "• Hide: Duplicates (ticked) shows one copy of each set of identical "
            "files; the copies are still bookmarked with it.<br>"
            "• Hide: Seen (ticked) leaves out files marked \"Not Relevant\"; the "
            "\"This case\" buttons below show them.<br>"
            "• The embedded-media sweep also skips the databases on its own skip "
            "list" + (f" ({skip_n} for this platform)" if skip_n is not None else "")
            + " (Process Case ▸ View/Edit List)."))

    def _fill_ignore_counts(self, win, adapter) -> None:
        """The ignore list's entries (app name, folder), each with how many
        User Media pictures and videos it leaves out of the open case
        (counted off the window); the reason is the row's tooltip."""
        rules = user_media_ignore_list.rules()
        lst = self._ignore_counts_list
        lst.clear()
        if not rules:
            QListWidgetItem("(empty)", lst)
            return

        def label(r):
            if r['platform']:
                plat = 'iPhone' if r['platform'] == 'ios' else 'Android'
                where = 'whole app' if r['folder'] == '/' else r['folder']
                return f"{r['name']} ({plat}) — {where}"
            return r['name']
        for r in rules:
            item = QListWidgetItem(label(r) + ("" if adapter is None else "  —  counting…"), lst)
            item.setToolTip("\n".join(x for x in (r['entry'], r['why'],
                                                   ("Still included: " + r['kept']) if r['kept'] else "") if x))
        metadata = getattr(win, 'full_metadata', None)
        if adapter is None or not metadata or not hasattr(win, '_user_media_candidate_paths'):
            return
        keys = metadata.copy() if hasattr(metadata, 'table') else list(metadata)
        cache = list(getattr(win, '_cache_media_children', ()) or ())

        def count():
            cands = win._user_media_candidate_paths(keys) + cache
            return [sum(1 for p in cands if adapter.ignore_test(r['matches'], keep=False)(p)) for r in rules]

        def done(counts):
            try:
                for i, (r, n) in enumerate(zip(rules, counts)):
                    lst.item(i).setText(f"{label(r)}  —  {n:,}")
            except RuntimeError:
                pass           # the dialog closed first
        off_window.run('prefs_ignore_counts', count, done=done)

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Case Data Root",
                                                  self._root_edit.text())
        if folder:
            self._root_edit.setText(folder)

    def _update_preview(self):
        slots = [combo.currentData() for combo in self._slot_combos]
        text  = _format_archive_entry(self._example_archive, {'case_name_slots': slots})
        self._preview_label.setText(text or "<i>(empty — select at least one slot)</i>")

    def _choose_case_action(self, action: str) -> None:
        if action == 'reset' and QMessageBox.question(
                self, "Reset \"Not Relevant\" Marks",
                "Un-mark every file marked \"Not Relevant\" in this case and "
                "select them all again?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.case_action = action
        self._on_save()           # closes the dialog, keeping any other change made

    def _on_user_media_ignore_toggled(self, checked: bool):
        """Warn before enabling — see the checkbox's own note_label text
        for the full risk statement; reverting a decline is a normal,
        reliable QCheckBox operation (unlike the exclusive-QButtonGroup
        radio-button case documented elsewhere in this file)."""
        if not checked:
            return
        ans = QMessageBox.question(
            self, "Allow Adding to the User Media Ignore List?",
            "Adding a folder or file here makes it silently stop "
            "appearing in the Media Browser's \"User Media\" filter from "
            "then on.\n\n"
            "Only enable this if you understand that risk and know "
            "exactly what you're excluding — a careless addition can "
            "hide genuine evidence from that view.\n\n"
            "Enable it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if ans != QMessageBox.StandardButton.Yes:
            self._user_media_ignore_check.blockSignals(True)
            self._user_media_ignore_check.setChecked(False)
            self._user_media_ignore_check.blockSignals(False)

    def _show_user_media_ignore_dialog(self):
        UserMediaIgnoreListDialog(
            allow_add=self._user_media_ignore_check.isChecked(), parent=self).exec()

    def _on_save(self):
        slots = [combo.currentData() for combo in self._slot_combos]
        _save_prefs({
            'case_data_root':  self._root_edit.text().strip(),
            'case_name_slots': slots,
            'case_sort_order': self._sort_combo.currentData(),
            'ai_enabled':      self._ai_check.isChecked(),
            'ai_backend':      self._ai_backend_combo.currentData(),
            'ai_dev_persist_credentials': self._ai_dev_check.isChecked(),
            'media_page_size': self._media_page_size_spin.value(),
            'user_media_ignore_editable': self._user_media_ignore_check.isChecked(),
            'worker_processes': self._worker_spin.value(),
            'disk_workers': self._disk_spin.value(),
            'performance_log': self._perf_log_check.isChecked(),
            'freeze_log': self._freeze_log_check.isChecked(),
        })
        _apply_worker_processes(self._worker_spin.value(), self._disk_spin.value())
        stage_timing.ENABLED = self._perf_log_check.isChecked()
        if self._freeze_log_check.isChecked() != freeze_log.ENABLED:
            startup_log.set_freeze_logging(self._freeze_log_check.isChecked())
        self.accept()
