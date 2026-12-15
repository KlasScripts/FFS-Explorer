"""App-wide preferences (QSettings): load/save, the worker counts set from them (_apply_worker_processes), and the recent-archive label formatting. Moved from ffs-explorer.py."""
import media_metadata_scan
import os
import process_stages
from datetime import datetime, timedelta, timezone
from PySide6.QtCore import QSettings as _QSettings


_SETTINGS_ORG = "KlasScripts"


_SETTINGS_APP = "FFS Explorer"


_DEFAULT_CASE_NAME_SLOTS = ['case_folder', 'make_model', 'os_version', 'ffs_path', 'ffs_size']


# Ordered list of (display label, pref key) for case-name slot dropdowns.
CASE_SLOT_OPTIONS = [
    ("Make & Model",     "make_model"),
    ("OS & Version",     "os_version"),
    ("Case Folder Name", "case_folder"),
    ("FFS File Size",    "ffs_size"),
    ("Full Path",        "ffs_path"),
    ("(not required)",   "none"),
]


def _load_prefs() -> dict:
    s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
    slots = [s.value(f'case_name_slot_{i}', _DEFAULT_CASE_NAME_SLOTS[i], type=str)
             for i in range(5)]
    return {
        'case_data_root':  s.value('case_data_root', '', type=str),
        'case_name_slots': slots,
        'case_sort_order': s.value('case_sort_order', 'recent', type=str),
        # AI access master switch (hides the feature entirely when off) and
        # the default model backend offered when enabling on a case.
        'ai_enabled':      s.value('ai_enabled', False, type=bool),
        'ai_backend':      s.value('ai_backend', 'local', type=str),
        'ai_dev_persist_credentials':
            s.value('ai_dev_persist_credentials', False, type=bool),
        # Media Browser pagination page size — added 2026-09-24, direct
        # question: "is 500 [too] small... should it be a software
        # preference the user can change?" A global (cross-case)
        # preference, same as everything else here, since it's a
        # per-examiner hardware/taste choice, not a per-case one.
        # Snapshotted once per folder load by MediaViewerMixin — read
        # directly via its own QSettings("KlasScripts", "FFS Explorer")
        # instance (app/ modules never import from ffs-explorer.py), not
        # through this function.
        'media_page_size': s.value('media_page_size', 500, type=int),
        # media_hide_seen is no longer here: it is the Media Browser's own
        # "Hide: Seen" tick (MediaViewerMixin, _media_hide_seen_pref).
        # Whether the "User Media" filter's right-click menu (and
        # Preferences' own "Manage Ignore List…" dialog) may ADD a new
        # entry to user_media_ignore_list.json — added 2026-09-27, direct
        # request, OFF by default: "the option to add new files and
        # folder[s] to ignore... is off by default[,] and when switch[ed]
        # on tell the user the risk [of] hid[ing] a folder... you should
        # only add if you know what you're doing." REMOVING an existing
        # entry is never gated by this — see user_media_ignore_list.py's
        # own docstring for why the two are treated differently.
        'user_media_ignore_editable':
            s.value('user_media_ignore_editable', False, type=bool),
        # 0 = automatic (_apply_worker_processes, worker_counts.py): CPU-heavy
        # stages (the key the one setting had before 2026-11-28) and
        # disk-heavy ones
        'worker_processes': s.value('worker_processes', 0, type=int),
        'disk_workers': s.value('disk_workers', 0, type=int),
        # stage_timing.tsv in the case folder (on by default, owner 2026-12-05)
        'performance_log': s.value('performance_log', True, type=bool),
        # the freeze logger (freeze_log.py): off unless turned on to look
        # into a hang or crash (owner, 2026-12-15)
        'freeze_log': s.value('freeze_log', False, type=bool),
    }


def _save_prefs(prefs: dict):
    s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
    s.setValue('case_data_root', prefs.get('case_data_root', ''))
    for i, slot in enumerate(prefs.get('case_name_slots', _DEFAULT_CASE_NAME_SLOTS)):
        s.setValue(f'case_name_slot_{i}', slot)
    s.setValue('case_sort_order', prefs.get('case_sort_order', 'recent'))
    s.setValue('ai_enabled', bool(prefs.get('ai_enabled', False)))
    s.setValue('ai_backend', prefs.get('ai_backend', 'local'))
    s.setValue('ai_dev_persist_credentials',
              bool(prefs.get('ai_dev_persist_credentials', False)))
    s.setValue('media_page_size', int(prefs.get('media_page_size', 500)))
    s.setValue('user_media_ignore_editable',
              bool(prefs.get('user_media_ignore_editable', False)))
    s.setValue('worker_processes', int(prefs.get('worker_processes', 0)))
    s.setValue('disk_workers', int(prefs.get('disk_workers', 0)))
    s.setValue('performance_log', bool(prefs.get('performance_log', True)))
    s.setValue('freeze_log', bool(prefs.get('freeze_log', False)))


# CPU-heavy worker processes (the zip index build here; the stages read
# process_stages.CPU_PROCESSES / DISK_PROCESSES): one CPU left for the GUI.
# Set with the others by _apply_worker_processes (worker_counts.py).
_EMBEDDED_MEDIA_PROCESSES = max(1, min(8, (os.cpu_count() or 2) - 1))


def _apply_worker_processes(n: int | None = None, disk: int | None = None) -> int:
    """Set how many workers each stage starts (Preferences ▸ Performance;
    worker_counts.py says why there are two settings). CPU-heavy: the
    embedded-media sweep, the media metadata stage, LevelDB indexing.
    Disk-heavy: Keyword Search, duplicate hashing and the header scan's
    readers (threads). 0 = automatic. Read when a stage starts, so a change applies
    to the next one. Returns the CPU count."""
    global _EMBEDDED_MEDIA_PROCESSES
    import keyword_search
    import worker_counts
    import zip_reader
    prefs = {}
    if n is None or disk is None:
        try:
            prefs = _load_prefs()
        except Exception:
            prefs = {}
    cpu, dsk = worker_counts.resolve(
        prefs.get(worker_counts.CPU_PREF, 0) if n is None else n,
        prefs.get(worker_counts.DISK_PREF, 0) if disk is None else disk)
    keyword_search.SEARCH_PROCESSES = dsk          # reads the whole archive: disk-heavy (owner, 2026-11-28)
    media_metadata_scan.METADATA_PROCESSES = cpu
    import jp2_decode
    jp2_decode.PROCESSES = cpu                     # JPEG 2000 decoding: CPU-heavy
    import video_decode
    video_decode.PROCESSES = cpu                   # video thumbnails: CPU-heavy (B-86)
    import thumb_decode
    thumb_decode.PROCESSES = cpu                   # all thumbnails (F-177): CPU-heavy
    _EMBEDDED_MEDIA_PROCESSES = cpu
    process_stages.CPU_PROCESSES = cpu    # sweep, LevelDB indexing
    process_stages.DISK_PROCESSES = dsk   # duplicate hashing
    zip_reader.THREAD_WORKERS = dsk
    return cpu


def _worker_setting_text() -> str:
    """Preferences ▸ Performance as set, and the counts in use, for
    stage_timing.tsv: 'cpu auto=9, disk auto=4'."""
    import worker_counts
    try:
        prefs = _load_prefs()
    except Exception:
        prefs = {}
    c = int(prefs.get(worker_counts.CPU_PREF, 0) or 0)
    d = int(prefs.get(worker_counts.DISK_PREF, 0) or 0)
    import zip_reader
    return (f"cpu {'auto' if c <= 0 else 'set'}={_EMBEDDED_MEDIA_PROCESSES}, "
            f"disk {'auto' if d <= 0 else 'set'}={zip_reader.THREAD_WORKERS}")


# Formatted archive sizes, keyed by path.  Stat-ing every archive on each
# dropdown/menu rebuild blocks the GUI when archives live on network shares,
# and forensic archives never change size — so cache the first result.
_FFS_SIZE_CACHE: dict = {}


def _slot_value(entry: dict, slot_key: str) -> str:
    """Return the display string for one slot key from an archive entry dict."""
    label = entry.get('label', '')
    match slot_key:
        case '' | None | 'none':
            return ''
        case 'case_folder':
            cd = entry.get('case_dir', '')
            return os.path.basename(cd) if cd else ''
        case 'ffs_size':
            path = entry.get('path', '')
            if not path:
                return ''
            cached = _FFS_SIZE_CACHE.get(path)
            if cached is None:
                try:
                    cached = f"{os.path.getsize(path) / 1_073_741_824:.2f} GB"
                except OSError:
                    return '? GB'
                _FFS_SIZE_CACHE[path] = cached
            return cached
        case 'ffs_path':
            return entry.get('path', '')
        case 'make_model':
            return label.split(' · ')[0].strip() if ' · ' in label else label.strip()
        case 'os_version':
            parts = label.split(' · ', 1)
            return parts[1].strip() if len(parts) > 1 else ''
        case _:
            return ''


def _format_archive_entry(entry: dict, prefs: dict) -> str:
    """Format a case menu entry using the slot preferences."""
    slots  = prefs.get('case_name_slots', _DEFAULT_CASE_NAME_SLOTS)
    parts  = [v for slot in slots if (v := _slot_value(entry, slot))]
    return '  —  '.join(parts) if parts else (entry.get('path') or entry.get('case_dir') or '?')


def _format_tool_ts_local(iso_str: str) -> str:
    """Format a stored UTC ISO timestamp ('%Y-%m-%dT%H:%M:%S', no offset)
    as local time for display, with the UTC offset shown explicitly.

    For TOOL-PROVENANCE timestamps only (run_log, integrity checks,
    bookmarks — when the examiner did something with this app on this
    machine), never for evidence. Storage stays UTC (sortable,
    unambiguous, no migration needed for existing rows); only the display
    layer converts. Evidence timestamps must stay UTC end-to-end — see
    app/timestamp_display.py's _format_ts_cached and CLAUDE.md's
    Conventions section. (A different concern from that module — tool
    provenance, never evidence — so it stays here rather than moving with
    it; see that module's own docstring.)
    """
    if not iso_str:
        return ''
    try:
        dt_utc = datetime.strptime(iso_str, '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)
    except ValueError:
        return iso_str.replace('T', ' ')  # unparsable — show as-is rather than hide it
    local  = dt_utc.astimezone()
    offset = local.utcoffset() or timedelta(0)
    sign   = '+' if offset >= timedelta(0) else '-'
    hh, mm = divmod(abs(offset).seconds // 60, 60)
    return f"{local:%Y-%m-%d %H:%M:%S} (UTC{sign}{hh:02d}:{mm:02d})"
