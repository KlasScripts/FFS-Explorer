"""Header scan tiers: labels and coverage, the Tier 3 warning, the scan-folders window, candidate counts, the counts and stopped mark saved per case, and staleness. Moved from ffs-explorer.py."""
import json
import user_media_ignore_list
from adapters import FfsAdapter
from contextlib import closing
from db_utils import _open_results_db, load_case_setting, save_case_setting
from file_types import _get_file_type
from header_counts import _header_candidate_matches
from process_stages import _EXTRACTABLE_TYPES
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QTextBrowser, QVBoxLayout


# Single source of truth for the three tiers' own wording — used by
# CaseSettingsDialog's picker, ProcessDialog's upgrade picker, and
# FastZipBrowser's blue banner, so the three surfaces can never drift
# into describing the same tier differently. See TODO.md item 20.
_HEADER_SCAN_TIER_LABELS = {
    # Two choices since 2026-12-12 (owner: "a mesued approch to review all
    # and then only have the two header review option all or defult"):
    # Tier 1 read only unknown-extension files, so a picture renamed to
    # .txt/.db/.dat was never checked and never shown as User Media. It is
    # no longer offered; a case scanned with it still shows it, and the
    # views ask for Standard.
    1: "Tier 1 (older scan) — only files with an unknown extension, outside the folders left out",
    2: "Standard — every file except those in folders that hold no user data, whatever its extension",
    3: "Everything — every file in the extraction (can take a very long time)",
}


# Per-tier "checked" / "not checked" split, added 2026-09-22 for the
# Search Coverage dialog's own explicit checked/not-checked framing
# (built collaboratively with the user, who wanted the dialog to state
# what the CURRENT tier has and hasn't looked at, then what that
# omission actually means, rather than a single "Covers: ..." sentence).
# CaseSettingsDialog._update_tier_coverage_label reads the 'checked'
# half directly (bare module-global access — same module) instead of
# keeping its own separately-worded "Covers: ..." text, so this is a
# pure refactor of that pre-existing label, not a new fourth copy of
# the same content; re-exposed as a FastZipBrowser class attribute
# below (same dict object, not a copy) so a mixin method reached via
# `self` — e.g. KeywordSearchMixin._start_keyword_search, in
# app/keyword_search.py, which cannot see this module's bare globals
# since it's defined in a different module — can read the identical
# text. Tier 0 (never scanned) has no equivalent in
# _HEADER_SCAN_TIER_LABELS (that dict only covers the three PICKABLE
# radio options) but does need its own entry here, since the Search
# Coverage dialog can show BEFORE any scan has ever run.
_HEADER_SCAN_TIER_COVERAGE = {
    0: {
        'checked': "nothing — every file is typed by its extension alone, never checked against its real content.",
        'not_checked': "every file's actual content.",
    },
    1: {
        'checked': "unknown-extension files inside app/user-accessible areas only.",
        'not_checked': "files that already have a normal-looking extension (never re-verified against their real content), and anything outside app/user-accessible areas.",
    },
    2: {
        'checked': "every file in the extraction, whatever its extension, except the folders that hold no user data.",
        'not_checked': "the folders that hold no user data (app installs, the phone's system files: Folders Left Out…).",
    },
    3: {
        'checked': "every file in the entire archive, including the folders that hold no user data.",
        'not_checked': "nothing — this is the exhaustive choice.",
    },
}


def _confirm_tier3(parent) -> bool:
    """The Tier-3 confirm gate — shared by CaseSettingsDialog's own first-
    open picker and ProcessDialog's upgrade picker so the two surfaces
    never carry two different (and potentially differently-persuasive)
    warnings for the same choice. Custom button text ("Yes, Scan Every
    File" / "No, Use a Different Tier"), not a generic Yes/No, per direct
    instruction to make sure there's "enough in the dialog" that a click
    genuinely has to be a deliberate choice, not a reflexive one — a
    generic Yes/No pair is far easier to click through without reading.
    Defaults to the declining button. Returns True only if the examiner
    explicitly confirmed."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Scan Every File?")
    box.setText("Tier 3 scans <b>every file in the entire archive</b> — "
                "not just app/user-accessible areas.")
    box.setInformativeText(
        "This can take a very long time on a large or slow/network "
        "archive, for very little forensic benefit in most cases: the "
        "areas outside app/user-accessible folders are ones a suspect "
        "has no ordinary way to write into anyway. Tier 2 already "
        "catches a deliberately mislabeled file everywhere a suspect "
        "could actually reach.\n\n"
        "Only choose this if you have a specific, case-related reason to "
        "suspect something is hidden outside the normal app/user-"
        "accessible areas.")
    yes_btn = box.addButton("Yes, Scan Every File", QMessageBox.ButtonRole.AcceptRole)
    no_btn  = box.addButton("No, Use a Different Tier", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no_btn)   # Enter/Return activates the declining choice, not the expensive one
    box.exec()
    return box.clickedButton() is yes_btn


def _show_scan_folders_dialog(parent, adapter, android=None) -> None:
    """Folders That Aren't User Data: the scan rules' exclude rows, each
    path with its reason underneath (owner, 2026-12-13: "a button then when
    pressed showed the path then underneath the why it is not a user data
    path"). Everything else in the extraction is in scope for the header
    scan, zips, the embedded-media sweep, User Media, Web Cache Media and
    Keyword Search's All User Data. *android*: the open case's platform
    (None: both lists). Read-only: the examiner's own skips (apps) go on
    the shared ignore list. Shared by Preferences ▸ Media & Views and
    ProcessDialog's "Folders Left Out…" button."""
    import html
    import scan_rules
    platforms = ([('Android', 'android')] if android else [('iPhone', 'ios')]) \
        if android is not None else [('iPhone', 'ios'), ('Android', 'android')]
    dlg = QDialog(parent)
    dlg.setWindowTitle("Folders That Aren't User Data")
    dlg.setMinimumSize(640, 520)
    lay = QVBoxLayout(dlg)
    intro = QLabel(
        "Everything in the extraction is scanned and searched except the folders "
        "below: the header scan, zip unpacking, the embedded-media sweep, User Media, "
        "Web Cache Media and Keyword Search's \"All User Data\" all use this one "
        "list. Each folder was checked to hold no user data; the reason is under "
        "it. A folder not on this list is always included, so anything new an app "
        "or system update adds is scanned too. Apps you choose to skip go on the "
        "ignore list instead (Manage Ignore List…).")
    intro.setWordWrap(True)
    lay.addWidget(intro)
    parts = []
    for label, plat in platforms:
        rows = scan_rules.exclude_rules(plat)
        parts.append(f"<h3>{label} ({len(rows)} folders)</h3>")
        for path, why, checked in rows:
            parts.append(
                f"<p style='margin-bottom:10px'><b><code>{html.escape(path)}</code></b><br>"
                f"{html.escape(why)}"
                + (f"<br><span style='color:gray'>Checked: {html.escape(checked)}</span>"
                   if checked else "") + "</p>")
        if plat == 'ios' and adapter is not None and adapter.format == FfsAdapter.FORMAT_GRAYKEY:
            parts.append("<p style='color:gray'>GrayKey paths start with private/var/.</p>")
        em = scan_rules.embedded_media_exclude_rules(plat)
        if em:
            parts.append(f"<h3>{label}: left out of the embedded-media sweep only</h3>"
                         "<p>Still header-scanned, searched and in the Timeline; only "
                         "the search for pictures inside databases and plists skips them.</p>")
        for path, why, checked in em:
            parts.append(
                f"<p style='margin-bottom:10px'><b><code>{html.escape(path)}</code></b><br>"
                f"{html.escape(why)}"
                + (f"<br><span style='color:gray'>Checked: {html.escape(checked)}</span>"
                   if checked else "") + "</p>")
    view = QTextBrowser()
    view.setHtml("".join(parts))
    lay.addWidget(view)
    btn_row = QHBoxLayout()
    btn_row.addStretch()
    close_btn = QPushButton("Close")
    close_btn.clicked.connect(dlg.accept)
    btn_row.addWidget(close_btn)
    lay.addLayout(btn_row)
    dlg.exec()


def _count_header_candidates(ui_metadata: dict, ffs_adapter, tier: int = 1) -> int:
    """Count files that qualify for a header read under *tier* — no I/O,
    used for dialog display only (see _header_candidate_matches)."""
    scan_folders = tuple(ffs_adapter.scan_folders())
    excludes = tuple(ffs_adapter.scan_excludes())
    return sum(
        1 for ui_path in ui_metadata
        if _header_candidate_matches(ui_path, scan_folders, tier, excludes)
    )


# case_settings: '1' while the last header scan was stopped partway (its
# start cleared the earlier results, so no tier is complete); '0' once one
# finishes. Read by the header-scan banner.
HEADER_SCAN_STOPPED_KEY = 'header_scan_stopped'


def _save_ignore_list_used(db, stage: str, everything: bool = False) -> None:
    """Record the shared ignore list a stage just ran with (case_settings
    '<stage>_ignore_list'), so a view can tell when an entry has since been
    taken off it and the stage must run again for those folders
    (MediaViewerMixin._ignore_list_rerun_needed). Adding entries needs no
    rerun: the stage only read more than it now has to. *everything*: the
    stage ran unscoped (Tier 3, a sweep of everything), nothing left out."""
    try:
        used = [] if everything else user_media_ignore_list.load()
        save_case_setting(db, f'{stage}_ignore_list', json.dumps(used))
    except Exception:
        pass


def _save_header_scan_count(db, tier: int, tier_counts: dict | None,
                            ui_metadata: dict, ffs_adapter) -> None:
    """Store how many files *tier* covered, at the moment its scan finished
    (see _header_scan_staleness). 'header_scan_file_count' is the files
    count; 'header_scan_candidate_count' keeps its old meaning so an older
    version opening this case still reads a comparable number. Without the
    background counts yet, only the old key is written, counted here the
    old way; the next load upgrades it (_upgrade_header_scan_count).
    The shared ignore list does not limit the header scan (its files are
    still typed, so they stay reviewable), so none is recorded for it."""
    if tier_counts is not None and tier in tier_counts['files']:
        save_case_setting(db, 'header_scan_file_count', str(tier_counts['files'][tier]))
        save_case_setting(db, 'header_scan_candidate_count', str(tier_counts['legacy'][tier]))
        return
    save_case_setting(db, 'header_scan_candidate_count',
                      str(_count_header_candidates(ui_metadata, ffs_adapter, tier=tier)))


def _upgrade_header_scan_count(case_dir: str | None, tier_counts: dict | None) -> None:
    """A case scanned before 2026-11-01 has only the old count. When that
    old count shows no gap, store the files count alongside it, so later
    checks use files. A case with a gap keeps the old count (and its
    warning) until the tier is re-run, which stores both."""
    if not case_dir or tier_counts is None:
        return
    try:
        with closing(_open_results_db(case_dir)) as db:
            if load_case_setting(db, 'header_scan_file_count', ''):
                return
            staleness = _header_scan_staleness(case_dir, tier_counts)
            if staleness is None or staleness[1]:
                return
            save_case_setting(db, 'header_scan_file_count',
                              str(tier_counts['files'][staleness[0]]))
    except Exception:
        pass


def _header_scan_staleness(case_dir: str | None,
                           tier_counts: dict | None) -> tuple[int, bool, int, int] | None:
    """Returns (complete_tier, is_stale, current_file_count, gap_count)
    for whatever header-scan tier this case's own case_settings claims is
    COMPLETE — None if no case is open, the tier is 0 (nothing recorded,
    nothing to verify), or *tier_counts* (_header_tier_counts) aren't
    ready yet. gap_count is how many MORE candidates exist now than were
    recorded as scanned (0 when not stale; equals the current file count
    for a legacy case with no stored count at all, i.e. "treat the whole
    thing as unverified").

    Compared in files ('header_scan_file_count') when the case has that;
    otherwise in the old unit ('header_scan_candidate_count', folders
    included), so a gap in an older case is still caught. In the old unit
    the gap can include folders.

    Added 2026-10-10, direct report: a real case's 'header_scan_
    complete_tier' claimed Tier 1 while 38,141 of its real candidates —
    ordinary files already inside the main FFS zip, not anything to do
    with nested-archive/embedded-media content (confirmed separately:
    both of those already classify correctly at extraction time) — had
    never actually been scanned, with no way to tell from the old data
    alone. 'Stale' means the CURRENT candidate count for that tier
    (every file that genuinely qualifies right now) doesn't match
    'header_scan_candidate_count', the count persisted at the moment
    that tier's scan last genuinely finished (see both write sites:
    _on_header_scan_done, and ProcessDialog's own tier-upgrade
    completion path). A case from before this check existed has no such
    stored count at all — also treated as stale (unknown provenance),
    which is exactly the real case this was built for: there is no way
    to retroactively prove an old completion claim was ever accurate,
    so it isn't trusted by default."""
    if not case_dir or tier_counts is None:
        return None
    try:
        with closing(_open_results_db(case_dir)) as db:
            complete_tier = int(load_case_setting(db, 'header_scan_complete_tier', '0'))
            files_raw = load_case_setting(db, 'header_scan_file_count', '')
            legacy_raw = load_case_setting(db, 'header_scan_candidate_count', '')
    except Exception:
        return None
    if complete_tier not in tier_counts['files']:
        return None   # tier 0, or Tier 3 not counted yet
    files_now = tier_counts['files'][complete_tier]
    try:
        stored_files = int(files_raw)
    except (TypeError, ValueError):
        stored_files = None
    if stored_files is not None:
        gap = max(0, files_now - stored_files)
        return (complete_tier, gap > 0, files_now, gap)
    try:
        stored_legacy = int(legacy_raw)
    except (TypeError, ValueError):
        return (complete_tier, True, files_now, files_now)
    gap = max(0, tier_counts['legacy'][complete_tier] - stored_legacy)
    return (complete_tier, gap > 0, files_now, gap)


def _classify_header_scan_results(results: dict) -> tuple[int, int]:
    """Split a header scan's raw {ui_path: detected_type} results into
    (newly_identified, mismatch_found) — the two categories actually
    worth reporting, per direct instruction: a file whose extension
    ALREADY correctly predicted its real type is a confirmation, not
    news, and inflates the reported count with nothing actionable —
    genuinely possible only under Tier 2/3, which (unlike Tier 1)
    re-checks every file, not just unknown-extension ones. Tier 1's own
    candidates are ALWAYS 'Other'-typed by construction, so every one of
    its results already falls under 'newly_identified' with zero
    possible mismatches — unaffected by this split, same count as always.

      - newly_identified: extension gave no type at all ('Other') and
        the header check found a real one — same meaning this count
        always had.
      - mismatch_found: extension already implied a DIFFERENT type than
        what the file's real header content is — the actual signal a
        mislabeled-extension scan (Tier 2/3) exists to surface.

    'Archive' vs 'Compressed' is deliberately NOT counted as a mismatch —
    confirmed as a real trap before shipping this, not assumed: a
    correctly-named `.gz`/`.bz2`/`.xz` file is extension-classified as
    'Archive' (_EXT_TO_TYPE, via ARCHIVE_EXTENSIONS) but its real header
    content is 'Compressed' (header_scan.py's own signature table) —
    same broad kind of file, two different label vocabularies, not a
    mislabeled file. Reuses the exact same {'Archive', 'Compressed'}
    grouping _EXTRACTABLE_TYPES already treats as interchangeable
    elsewhere in this file, rather than inventing a second one."""
    new = mismatch = 0
    for ui_path, detected in results.items():
        if not detected:
            continue
        ext_type = _get_file_type(ui_path.rsplit('/', 1)[-1])
        if ext_type == 'Other':
            new += 1
        elif detected != ext_type and not {detected, ext_type} <= _EXTRACTABLE_TYPES:
            mismatch += 1
    return new, mismatch
