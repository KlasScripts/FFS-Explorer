"""process_results.py — ProcessResultsMixin (inherited by FastZipBrowser): what Process Case's results do to the open window — header types applied (in slices) and the header-scan indicator, nested archives and embedded media injected into the tree (and older embedded-media names renamed or migrated), media metadata, duplicates, attachment links from reports (and the File Browser's 'Show in Artifact Report' actions they feed), nested extraction applied. Moved verbatim from ffs-explorer.py (step 2m)."""
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from contextlib import closing
from db_utils import _open_cache_db
from db_utils import _open_results_db
from db_utils import load_attachment_links
from db_utils import load_case_setting
from db_utils import save_case_setting
from dialog_helpers import ACTIVE_COLOR
from dialog_helpers import ERROR_COLOR
from duplicate_scan import _duplicate_groups_for
from duplicate_scan import _split_duplicate_results
from file_table_model import _META_COL_HEADERS
from functools import partial
from header_scan_helpers import HEADER_SCAN_STOPPED_KEY
from header_scan_helpers import _HEADER_SCAN_TIER_COVERAGE
from header_scan_helpers import _header_scan_staleness
from header_scan_helpers import _save_header_scan_count
from itertools import islice
from process_stages import _disambiguated_names
from process_stages import _read_embedded_media
from process_stages import _read_nested_archives
from selection_state import _TREE_PLACEHOLDER
from zip_metadata_worker import _embedded_inject_plan
from zip_metadata_worker import _nested_inject_plan
import media_metadata_scan
import off_window
import os
import startup_log


def _set_metadata_many(metadata, items: dict, not_stored=None) -> None:
    """metadata.update(items): in one step on a FileList (add_new), with
    the keys not in its table worked out beforehand when given."""
    add_new = getattr(metadata, 'add_new', None)
    if add_new is not None:
        add_new(items, not_stored)
    else:
        metadata.update(items)


def _read_attachment_links(case_dir: str) -> dict:
    """The File Browser's "Linked Report" data from caseresults.db, for
    off_window (FastZipBrowser._on_attachment_links_changed). {} if it
    cannot be read, as before."""
    try:
        with closing(_open_results_db(case_dir)) as db:
            return load_attachment_links(db)
    except Exception:
        return {}


class ProcessResultsMixin:
    def _on_header_scan_progress(self, remaining: int):
        if remaining > 0:
            self.status_bar.showMessage(f"Scanning headers: {remaining:,} files remaining…")

    def _on_header_types_cleared(self):
        """Called before a rescan — clear in-memory overrides and refresh.

        Also re-populates any already-decoded LevelDB folder's own
        record Type overrides (_reapply_leveldb_type_overrides,
        app/leveldb_viewer.py) — a real gap found 2026-09-19: this
        clear has no way to distinguish a LevelDB-derived override from
        a real file's own magic-byte scan result, and a header rescan
        never touches LevelDB records at all (they're synthetic, not
        real archive entries), so without this every decoded record's
        Type would silently revert to 'Other' after any header rescan."""
        self._header_type_overrides.clear()
        self._reapply_leveldb_type_overrides()
        self._refresh_folder_view()
        self._refresh_view_counts()   # the User Media count depends on these types

    def _on_header_scan_done(self, results: dict, tier: int | None = None):
        """*tier* is only passed by the fresh-case-open path (the worker
        knows its own header_scan_tier at construction time) — left None
        for ProcessDialog's own generic header_scan_done, which is also
        reused for two unrelated events (nested-archive type updates,
        gzip detection) that are NOT a header-scan tier run at all, so
        guessing a tier there would mislabel the banner. (ProcessDialog's
        own tier upgrades persist and signal through the separate,
        narrowly-scoped header_scan_tier_done instead — see
        _open_process_dialog's own connection.)

        This firing at all means the scan genuinely finished — the
        creation-time worker's header-scan call has no cancel/interrupt
        path (confirmed directly in ZipMetadataWorker.run()) — so this is
        also the ONE place that's safe to mark 'header_scan_complete_tier'
        for the creation-time path, distinct from 'header_scan_tier'
        (written earlier, the moment the tier was CHOSEN, before this
        scan even started — see _get_or_ask_case_dir's own comment on
        why). Conflating the two was a real bug: anything reading the
        chosen-but-not-yet-scanned tier as if it meant "this case's data
        is actually complete for this tier" — ProcessDialog's own
        available-upgrades list and _show_archive_selection's unscoped
        discovery — would silently trust incomplete data while a large
        Tier 3 scan was still running in the background."""
        if tier is not None and self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    save_case_setting(db, 'header_scan_tier', str(tier))
                    save_case_setting(db, 'header_scan_complete_tier', str(tier))
                    # Snapshot of how many files qualified as Tier-*tier*
                    # candidates AT THIS MOMENT — see _header_scan_staleness's
                    # own docstring for why this is stored at all (without
                    # it, a later genuine growth in the candidate set is
                    # indistinguishable from "this was always fully covered").
                    _save_header_scan_count(db, tier, self._header_tier_counts,
                                            self.full_metadata, self._adapter)
            except Exception:
                pass
            self._refresh_header_scan_indicator()
        if not results:
            return
        # saved already by the thread that found them (_save_header_types_now)
        self._apply_header_types(results, then=self._after_header_types_applied)

    def _after_header_types_applied(self):
        self._refresh_current_file_view(preserve_filter=True)
        self._refresh_view_counts()   # the User Media count depends on these types

    _HEADER_TYPES_SLICE = 20_000

    def _apply_header_types(self, results: dict, then=None) -> None:
        """Merge *results* into _header_type_overrides in place, in slices
        across turns of the event loop (A-101: one update over a whole
        Tier 3 scan's results held the window), in arrival order; *then*
        runs after this batch's last slice. In place, on the window thread,
        as before: every holder of the dict sees the new types."""
        from collections import deque
        queue_ = getattr(self, '_header_types_queue', None)
        if queue_ is None:
            queue_ = self._header_types_queue = deque()
        queue_.append([iter(results.items()), then])   # the worker's dict, not changed after
        if len(queue_) == 1:
            QTimer.singleShot(0, self._apply_header_types_slice)

    def _apply_header_types_slice(self) -> None:
        from itertools import islice
        queue_ = self._header_types_queue
        if not queue_:
            return
        items, then = queue_[0]
        chunk = list(islice(items, self._HEADER_TYPES_SLICE))
        self._header_type_overrides.update(chunk)
        if len(chunk) < self._HEADER_TYPES_SLICE:
            queue_.popleft()
            if then is not None:
                then()
        if queue_:
            QTimer.singleShot(0, self._apply_header_types_slice)

    _HEADER_SCAN_TIER_TEXT = {
        0: "Header scan: Off (extension-based typing only)",
        1: "Header scan: Tier 1 (older scan) — unknown-extension files only",
        2: "Header scan: Standard — every file except folders that hold no user data",
        3: "Header scan: Everything — every file in the extraction",
    }

    # Same dict object as the module-level _HEADER_SCAN_TIER_COVERAGE
    # above, re-exposed as a class attribute purely so a mixin method
    # (defined in a different module, e.g. app/keyword_search.py) can
    # reach it via `self._HEADER_SCAN_TIER_COVERAGE` — a bare module
    # global isn't visible from another module's own functions, but an
    # attribute lookup through `self` always resolves via this class's
    # MRO regardless of which file the accessing method lives in (the
    # same technique already used for _HEADER_SCAN_TIER_TEXT above).
    _HEADER_SCAN_TIER_COVERAGE = _HEADER_SCAN_TIER_COVERAGE


    def _refresh_header_scan_indicator(self):
        """Updates the blue header-scan-tier banner — see TODO.md item 20.
        A different colour from the timestamp banner's own orange
        (_refresh_timestamp_mode_indicator) so the two independent,
        unrelated settings are never mistaken for one another at a glance.
        Always states the tier explicitly, including "Off" — same
        "never silently omit an active default" convention the timestamp
        banner already established — rather than hiding when nothing was
        chosen. Hidden entirely until a case is open, since no tier is
        meaningful before then.

        Reads BOTH 'header_scan_tier' (requested — written the moment a
        tier is chosen, before its scan starts) and
        'header_scan_complete_tier' (written only once that scan actually
        finishes — see ProcessDialog._load_current_header_tier's own
        comment on the real race this split was built to fix) so a large
        Tier 3 scan still running in the background reads honestly as
        "in progress," never silently as if it had already finished."""
        if not self._case_dir:
            self._header_scan_banner.setVisible(False)
            self._refresh_banner_seps()
            return
        tier = complete_tier = 0
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                tier = int(load_case_setting(db, 'header_scan_tier', '0'))
                complete_tier = int(load_case_setting(db, 'header_scan_complete_tier', '0'))
        except Exception:
            pass
        stopped = False
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                stopped = load_case_setting(db, HEADER_SCAN_STOPPED_KEY, '0') == '1'
        except Exception:
            pass
        if stopped and complete_tier == 0:
            full = ("Header scan stopped partway: the earlier results were cleared "
                    "when it started, so no tier is complete. Run Standard again "
                    "(Process Case…).")
            self._set_header_banner(self._header_scan_banner,
                                    "Header scan: stopped partway ⚠ rerun needed",
                                    full, ERROR_COLOR)
            return
        text = self._HEADER_SCAN_TIER_TEXT.get(tier, self._HEADER_SCAN_TIER_TEXT[0])
        in_progress = tier > complete_tier
        if in_progress:
            text += " — scan in progress…"
        # Stale-completion check — added 2026-10-10, direct report: a
        # case's own 'complete' flag can claim a tier is done while most
        # of its real candidates were never actually scanned (see
        # _header_scan_staleness's own docstring for the real case this
        # was built from). Never checked while a scan is already known
        # to be in progress — that's a separate, already-handled state,
        # and the candidate count would be a moving target anyway.
        # Until the background count lands (_start_header_tier_count, which
        # calls this again) the stale check is skipped, not guessed.
        stale = False
        if not in_progress:
            staleness = _header_scan_staleness(self._case_dir, self._header_tier_counts)
            if staleness is not None:
                _, stale, _current_count, gap_count = staleness
                if stale:
                    text += (f" ⚠ {gap_count:,} candidate file(s) may never have been "
                             "scanned under this tier — rerun recommended (Process Case…).")
        short = text.split(" — ")[0].split(" (")[0]
        if in_progress:
            short += " · scanning…"
        elif stale:
            short += " ⚠ rerun recommended"
        self._set_header_banner(self._header_scan_banner, short, text,
                                ERROR_COLOR if stale else ACTIVE_COLOR)

    def _inject_nested_archives(self):
        """Inject extracted nested-archive entries into folder_map and full_metadata
        so each archive appears as a navigable folder in the tree and file list.

        Flat layout: every entry in the archive becomes a direct child of the
        archive node.  The full relative path within the archive (e.g. subdir/file.txt)
        is stored in _display_name so the file browser can show it as the entry name.
        """
        if not self._case_dir:
            return
        prefetched = self.__dict__.pop('_prefetched_nested_archives', None)
        plan = self.__dict__.pop('_prefetched_nested_plan', None) if prefetched is not None else None
        if plan is None:
            archives = (prefetched if prefetched is not None
                        else _read_nested_archives(self._case_dir))
            plan = _nested_inject_plan(archives, self.full_metadata)
        if plan is None:
            return

        # Reset all virtual state before rebuilding.
        self._nested_local_counts = {}
        self._nested_archive_map    = plan['archive_map']
        self._nested_virtual_paths  = frozenset()
        self._nested_virtual_folders = frozenset()
        # one step, the file-table lookups done beforehand (B-93)
        _set_metadata_many(self.full_metadata, plan['meta'], plan['not_stored'])
        self._header_type_overrides.update(plan['overrides'])
        for ui_path, children in plan['folders']:
            # Register archive as a navigable folder with its entries as children.
            self.folder_map[ui_path] = children
            self._auto_tick_new_tree_entries(ui_path, children)

        self._nested_virtual_paths = plan['virtual']

    def _inject_embedded_media(self):
        """Inject recorded embedded-media hits (see app/embedded_media_scan.py
        and EmbeddedMediaScanWorker above) into folder_map/full_metadata so
        each container (a SQLite db or plist file that had ≥1 hit) becomes
        a navigable folder, its found media as children — SAME
        folder_map/full_metadata/_nested_virtual_paths machinery
        _inject_nested_archives above and leveldb_viewer.py's own LevelDB
        injection already share ("one shared set, multiple real sources",
        per _load_virtual_entry_preview's own docstring) — added
        2026-09-22, direct follow-up request after shipping the scan
        itself: "in the file browser are the children of the container
        file?" (they weren't yet) plus a confirmed per-source-type naming
        scheme (see embedded_media_scan.compute_display_name).

        Called at case load (right after _rescan_decoded_leveldb_folders,
        before reload_tree_entirely — so the tree is built correctly from
        scratch with no live-upgrade dance needed) and again right after
        EmbeddedMediaScanWorker finishes (see _on_embedded_media_finished's
        own tree-insertion handling, mirroring _on_nested_extraction_done).
        Name collisions within one container (e.g. two "carved" hits from
        the same db, or two plist fields both named "photo") are
        disambiguated here — not in compute_display_name, which only
        knows one hit at a time — via a plain "name (2)", "name (3)"...
        suffix before the extension, the same convention any OS's own
        file manager already uses for a duplicate name."""
        self._embedded_media_containers = frozenset()
        if not self._case_dir:
            return
        prefetched = self.__dict__.pop('_prefetched_embedded_media', None)
        plan = self.__dict__.pop('_prefetched_embedded_plan', None) if prefetched is not None else None
        # made at case open from the snapshot's metadata: not valid for a
        # container whose metadata the LevelDB rescan has changed since
        if plan is not None and any(c in self._leveldb_folder_map for c in plan['containers']):
            plan = None
        if plan is None:
            read = prefetched if prefetched is not None else _read_embedded_media(self._case_dir)
            if read is None:
                return
            hits, cache_sources = read
            if not hits:
                return
            self._rename_outdated_embedded_media(hits)
            plan = _embedded_inject_plan(hits, cache_sources, self.full_metadata.get,
                                         self.full_metadata)

        # one step, the file-table lookups done beforehand (B-98)
        _set_metadata_many(self.full_metadata, plan['meta'], plan['not_stored'])
        overrides = self._header_type_overrides
        for vpath, ft in plan['overrides'].items():
            overrides.setdefault(vpath, ft)
        for container, children in plan['folders']:
            self.folder_map[container] = children
            self._auto_tick_new_tree_entries(container, children)

        self._embedded_media_containers = plan['containers']
        self._nested_virtual_paths = self._nested_virtual_paths | plan['virtual']
        self._cache_media_children = plan['cache_children']
        # files that only hold a cache record's body (a Firefox entry, a
        # WebKit -blob and its Blobs/ copy): shown as the record's child,
        # so not counted again as the user's own media
        self._cache_body_files = plan.get('cache_body_files', frozenset())
        # Only the entries injected here can add a column (e.g. a cache
        # record's "Source URL"): checking them, not all 830k entries again,
        # was a 0.55-1.2 s window freeze at every IOS17 open (2026-11-03).
        have = set(getattr(self, '_meta_col_keys', ()) or ())
        have.update(plan['meta_keys'])
        self._meta_col_keys = tuple(k for k in _META_COL_HEADERS if k in have)

    def _rename_outdated_embedded_media(self, hits) -> None:
        """Live SQLite hits saved under an older name get
        '<db>-<table>-<column>-<rowid>' (2026-10-23), once; anything keyed
        by their path (bookmarks, Not Relevant, seen, cached
        thumbnails/EXIF) is moved to the new path in the same step. Changes
        *hits* in place."""
        import embedded_media_scan as _ems
        renamed = []
        for h in hits:
            if h['source_kind'] == 'sqlite' and not h['recovered']:
                new = _ems.live_sqlite_display_name(
                    h['source_ui_path'], h['location'], os.path.splitext(h['display_name'])[1])
                if new and new != h['display_name']:
                    h['_old_display_name'] = h['display_name']
                    h['display_name'] = new
                    renamed.append(h)
        if not renamed:
            return
        by_container: dict[str, list] = {}
        for h in hits:
            by_container.setdefault(h['source_ui_path'], []).append(h)
        moves = {}
        for container, container_hits in by_container.items():
            old = _disambiguated_names(container_hits, lambda h: h.get('_old_display_name') or h['display_name'])
            new = _disambiguated_names(container_hits, lambda h: h['display_name'])
            for a, b in zip(old, new):
                if a != b:
                    moves[f"{container}/{a}"] = f"{container}/{b}"
        self._migrate_embedded_media_names(renamed, moves)

    def _add_report_link_actions(self, menu, paths: list) -> bool:
        """Add "🔗 Show in Artifact Report" (and, for a messaging report,
        "💬 Show in its Chat") to *menu* for every report row linked to any
        of *paths* (File Browser: the clicked file; Media
        Browser: the clicked item and, with Hide Duplicates on, its hidden
        copies). One link jumps directly; several open a submenu naming
        each. Returns True if anything was added."""
        links, seen = [], set()
        for p in paths:
            for link in self._attachment_links.get(p) or ():
                key = (link['script_name'], link['row_id'])
                if key not in seen:
                    seen.add(key)
                    links.append(link)
        if not links:
            return False
        # a messaging report's row can also be opened in its own chat
        # (Chat Groups), as from Keyword Search; any report that declares
        # chats has it (_art_chat_key_column), none needs code of its own
        chats = {link['script_name'] for link in links
                 if self._art_chat_key_column(link['script_name'])}
        if len(links) == 1:
            link = links[0]
            act = QAction(f"🔗 Show in Artifact Report ({link['label']})", menu)
            act.triggered.connect(
                partial(self._art_jump_to_report_row, link['script_name'], link['row_id']))
            menu.addAction(act)
            if link['script_name'] in chats:
                act = QAction(f"💬 Show in its Chat ({link['label']})", menu)
                act.triggered.connect(
                    partial(self._art_jump_to_chat_row, link['script_name'], link['row_id']))
                menu.addAction(act)
        else:
            sub = menu.addMenu("🔗 Show in Artifact Report")
            for link in links:
                act = sub.addAction(f"{link['label']} — row {link['row_id']}")
                act.triggered.connect(
                    partial(self._art_jump_to_report_row, link['script_name'], link['row_id']))
                if link['script_name'] in chats:
                    act = sub.addAction(f"{link['label']} — row {link['row_id']}, in its chat")
                    act.triggered.connect(
                        partial(self._art_jump_to_chat_row, link['script_name'], link['row_id']))
        return True

    def _migrate_embedded_media_names(self, renamed: list, moves: dict) -> None:
        """Save the new names of *renamed* hits and move every path-keyed
        record from the old child path to the new one (*moves*: old -> new).
        UPDATE OR IGNORE: if a record already exists under the new path it
        is kept, and the old one stays where it was."""
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                db.executemany('UPDATE embedded_media_hits SET display_name=? WHERE id=?',
                               [(h['display_name'], h['id']) for h in renamed])
                for old, new in moves.items():
                    db.execute('UPDATE OR IGNORE bookmark_entries SET ui_path=?, display_name='
                               'CASE WHEN display_name=? THEN ? ELSE display_name END '
                               'WHERE ui_path=?', (new, old.rsplit('/', 1)[-1],
                                                   new.rsplit('/', 1)[-1], old))
                    for table in ('media_seen', 'search_scope_files', 'artifact_attachment_links'):
                        db.execute(f'UPDATE OR IGNORE {table} SET ui_path=? WHERE ui_path=?', (new, old))
                db.commit()
            with closing(_open_cache_db(self._case_dir)) as db:
                for old, new in moves.items():
                    for table in ('thumbnails', 'header_types', 'media_metadata', 'duplicate_files'):
                        db.execute(f'UPDATE OR IGNORE {table} SET ui_path=? WHERE ui_path=?', (new, old))
                db.commit()
            startup_log.message('warning',
                f"Renamed {len(renamed)} embedded database image(s) to include the "
                f"table ({len(moves)} path(s) moved, with their bookmarks/marks).")
        except Exception as exc:
            startup_log.message('error', f"Renaming embedded database images failed: {exc}")

    def _on_embedded_media_scan_injected(self):
        """Runs when ProcessDialog's embedded-media scan finishes (see
        EmbeddedMediaScanWorker/ProcessDialog.embedded_media_scan_done) —
        re-injects the (now larger) hit set and, mirroring
        _on_nested_extraction_done's own exact approach, upgrades any
        newly-found container's tree item from a plain leaf to an
        expandable folder wherever its parent happens to already be
        visible in this session (a container whose parent isn't currently
        expanded needs no special handling — the next real expansion
        builds its children from folder_map correctly regardless, and a
        case reopen always does via _inject_embedded_media's own case-load
        call site)."""
        before = self._embedded_media_containers
        self._inject_embedded_media()
        self._refresh_embedded_media_button()
        new_containers = self._embedded_media_containers - before
        # each parent folder looked up once: one lookup per container was a
        # 0.55 s window freeze after the IOS17 sweep (v0.50.150 test)
        by_parent: dict[str, list] = {}
        for ui_path in sorted(new_containers):
            parent_path = ui_path.rsplit('/', 1)[0] if '/' in ui_path else ''
            by_parent.setdefault(parent_path, []).append((ui_path, Qt.CheckState.Unchecked))
        for parent_path, items in by_parent.items():
            parent_item = self._find_tree_item(parent_path)
            if parent_item is not None:
                self._insert_tree_folder_items(parent_item, items)
        if new_containers:
            self._rebuild_file_view_from_checked(preserve_filter=True)
        # the Views list's "Web Cache Media (N · M to review)" counts the
        # cache media just injected; it said "(none on this case)" until
        # the case was reopened (v0.50.150 test, 2026-12-14)
        self._refresh_view_counts()

    @staticmethod
    def _exif_other_cell(path, fields) -> str:
        """The "Other Metadata (EXIF)" cell; a file just scanned carries its
        full '_text' list, turned into the cell once and then dropped (the
        values are saved in casecache.db)."""
        cell = fields.get('_other')
        if cell is None:
            cell = media_metadata_scan.other_summary(fields.pop('_text', ()) or ())
            fields['_other'] = cell
        return cell

    def _on_media_metadata_scan_done(self, results: dict) -> None:
        """Runs when ProcessDialog's media-metadata scan finishes (see
        MediaMetadataScanWorker/ProcessDialog.media_metadata_scan_done)
        and refreshes the current view so the new "(EXIF)" columns appear
        immediately. *results* is what the worker just saved; merged in,
        not re-read from casecache.db on the GUI thread. Same as a re-read:
        the save is INSERT OR REPLACE per file, so the table holds the old
        rows with exactly these files' rows replaced."""
        # Merged off the window (A-101: 300k files); a key per call, so a
        # second scan's merge never drops this one.
        base, case_dir = self._media_exif, self._case_dir

        def apply(merged):
            if self._media_exif is not base:     # replaced meanwhile: merge onto that
                self._on_media_metadata_scan_done(results)
                return
            self._media_exif = merged
            self._refresh_current_file_view(preserve_filter=True)
        off_window.run(f'media exif {id(results)}', off_window.merged_chunked, base, results,
                       done=apply, still_valid=lambda: self._case_dir == case_dir)

    def _has_attachment_links(self) -> bool:
        """Any file linked from a report (not only unmatched photo links)."""
        from db_utils import UNMATCHED_PHOTO_LINKS
        links = self._attachment_links or {}
        return len(links) > (1 if UNMATCHED_PHOTO_LINKS in links else 0)

    def _note_unmatched_photo_links(self, links: dict) -> None:
        """Report rows that name a Photos asset only by its ZUUID link to its
        files through the Photos Metadata report (B-102): say so when that
        report has not been run, rather than showing no link."""
        from db_utils import UNMATCHED_PHOTO_LINKS
        info = (links or {}).get(UNMATCHED_PHOTO_LINKS)
        if info and not info[0]['photos_metadata']:
            self.status_bar.showMessage(
                f"{info[0]['count']:,} report row(s) name a Photos asset: run the "
                "Photos Metadata report to link them to their files (Linked Report).", 15000)

    def _on_attachment_links_changed(self) -> None:
        """Runs when ArtifactRunnerDialog's parsers_completed fires (see
        artifact_viewer.ArtifactRunnerWorker._register_attachment_links)
        — reloads the File Browser's "Linked Report" column data from
        caseresults.db and refreshes the current view so it appears
        immediately, same "reload then repaint" shape
        _on_media_metadata_scan_done/_on_photo_index_changed already use
        for their own analogous cases. Opens caseresults.db (NOT
        casecache.db) since artifact_attachment_links lives alongside
        the artifact_<script> report tables it points into — see
        db_utils.py's own _open_results_db.

        Read off the window (off_window): on the iOS 16.5 case, after
        Safari Cache Media and Pages linked 2,078 files, this read froze
        the window 1.44 s (v0.50.154 test, 2026-12-15)."""
        case_dir = self._case_dir
        if not case_dir:
            self._attachment_links = {}
            self._refresh_current_file_view(preserve_filter=True)
            return

        def apply(links):
            self._attachment_links = links
            self._note_unmatched_photo_links(links)
            self._refresh_current_file_view(preserve_filter=True)
        off_window.run('attachment links', _read_attachment_links, case_dir, done=apply,
                       still_valid=lambda: self._case_dir == case_dir)

    def _on_duplicate_detection_done(self, results: dict) -> None:
        """Runs when ProcessDialog's duplicate_detection_done fires (see
        ProcessDialog._on_dedup_done) with the results the worker just
        saved — the whole table, since save_duplicate_files replaces it —
        so nothing is re-read from casecache.db on the GUI thread; then
        refreshes the File Browser's "Duplicate Count"/"MD5" columns."""
        # Split and grouped off the window (A-101: 300k files).
        case_dir = self._case_dir

        def apply(split):
            self._duplicate_files, self._possible_duplicates, self._duplicate_groups = split
            self._refresh_current_file_view(preserve_filter=True)
            self._refresh_bookmark_panel()   # "User Media (N · M to review)"
        off_window.run('duplicate results', _split_duplicate_results, results, done=apply,
                       still_valid=lambda: self._case_dir == case_dir)

    def _recompute_duplicate_groups(self) -> None:
        """Rebuild self._duplicate_groups (md5 -> every member ui_path,
        sorted) from self._duplicate_files — called wherever
        self._duplicate_files itself is (re)loaded. Used by the Media
        Browser's "Hide Duplicates" (media_viewer._recompute_media_all_paths
        collapses each group to one thumbnail, and
        _get_media_paths_for_bookmark expands a bookmarked one back out
        to every copy). The File Browser itself never hides duplicates —
        direct correction, 2026-10-17: "in the file bowser... you would
        see all files and duplicates are not hiden the hiding only
        happends when view the selected files in the media browser."""
        self._duplicate_groups = _duplicate_groups_for(self._duplicate_files)

    def _on_nested_extraction_done(self):
        """Process Case unpacked archives: add them to the tree and file
        list. Their records are read and the plan made off the window
        thread, as at case open (_nested_inject_plan); only applying it runs
        here. Read here, they froze the window 1.2 s after unpacking on
        IOS17 (v0.50.133 exe, 2026-12-08)."""
        case_dir, metadata = self._case_dir, self.full_metadata
        if not case_dir:
            return

        def work():
            archives = _read_nested_archives(case_dir)
            return archives, _nested_inject_plan(archives, metadata)

        def done(result):
            archives, plan = result
            if self._case_dir != case_dir:
                return
            if self.full_metadata is metadata and plan is not None:
                self._prefetched_nested_archives, self._prefetched_nested_plan = archives, plan
            # else: the file list changed meanwhile: worked out again here
            self._apply_nested_extraction()

        def failed(_msg):
            if self._case_dir == case_dir:
                self._apply_nested_extraction()
        off_window.run('nested archives injected', work, done=done, failed=failed)

    def _apply_nested_extraction(self):
        saved_checked = set(self._checked_folders)
        before = set(self._nested_archive_map.keys())

        self._inject_nested_archives()

        new_archives = set(self._nested_archive_map.keys()) - before

        # Insert newly-extracted archive folders into the tree where their
        # parent is already visible, and auto-tick them when their parent
        # was checked so children appear in the aggregate file view.
        # Each parent looked up, and its existing children read, once: per
        # archive it was quadratic in a folder's size (1.5 s on the window
        # thread after Process Case on IOS17, 2026-12-08).
        parents = {}
        pending: dict[str, list] = {}
        for ui_path in sorted(new_archives):
            parent_path = ui_path.rsplit('/', 1)[0] if '/' in ui_path else ''
            if parent_path not in parents:
                parent_item = self._find_tree_item(parent_path)
                auto_tick = False
                if parent_item is not None and parent_path in saved_checked:
                    # Auto-tick when the parent was ticked AND every child it
                    # had before these were added was ticked (vacuously true
                    # when there were none). Before, an archive added earlier
                    # in this loop counted as an unticked sibling, so only the
                    # first new archive of a ticked folder was ticked.
                    auto_tick = True
                    if not self._item_has_placeholder(parent_item):
                        for row in range(parent_item.rowCount()):
                            cp = parent_item.child(row).data(Qt.ItemDataRole.UserRole)
                            if cp and cp != _TREE_PLACEHOLDER and cp not in saved_checked:
                                auto_tick = False
                                break
                parents[parent_path] = (parent_item, auto_tick)
            parent_item, auto_tick = parents[parent_path]
            if parent_item is None:
                continue
            if auto_tick:
                self._checked_folders.add(ui_path)
            check_state = (Qt.CheckState.Checked if auto_tick
                           else Qt.CheckState.Unchecked)
            pending.setdefault(parent_path, []).append((ui_path, check_state))
        for parent_path, items in pending.items():
            self._insert_tree_folder_items(parents[parent_path][0], items)

        if new_archives:
            self._rebuild_file_view_from_checked(preserve_filter=True)
