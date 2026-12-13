import sys
import os
# Startup log before anything heavy is imported: on one Windows 11 PC
# (build 26300, 2026-10-23) the exe sat in Task Manager with no window and
# no log at all, because setup() only ran after every import below. Not in
# a spawned worker (it re-runs this file with --multiprocessing-fork).
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app'))
import startup_log
if __name__ == '__main__' and '--multiprocessing-fork' not in sys.argv:
    startup_log.setup()
    startup_log.step('loading modules')
import re
import io
import gc
import heapq
import time
import atexit
import zipfile
import gzip
import zlib
import json
import hashlib
import threading
import traceback
import struct
import plistlib
import xml.dom.minidom
import pathlib
import subprocess
import configparser
import shutil
import warnings
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from functools import partial
from itertools import chain, compress, islice
from operator import itemgetter

_APP_DIR             = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app')    # adapters, db_utils, etc.
_CONFIG_DIR          = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config') # JSON config files
FFS_ARCHIVES_FILE    = os.path.join(_CONFIG_DIR, 'ffs_archives.json')                     # recently opened archives
HARDWARE_MODELS_FILE = os.path.join('config', 'hardware_models.json')                      # device make/model lookup tables (relative — used with resource_path() for PyInstaller)
sys.path.insert(0, _APP_DIR)

from adapters import FfsAdapter
from adapters.graykey import missing_ut_warning as _gk_missing_ut_warning
from adapters.graykey import missing_ut_short as _gk_missing_ut_short
from db_utils import (_open_cache_db, _open_results_db, OldSchemaError,
                      check_cache_schema, check_results_schema,
                      save_blob, load_blob, open_blob,
                      save_header_types, load_header_types, clear_header_types,
                      save_media_metadata, load_media_metadata, load_media_metadata_other, clear_media_metadata,
                      save_duplicate_files, load_duplicate_files, count_duplicate_groups,
                      load_possible_duplicates,
                      load_attachment_links,
                      load_guid_bundle_map,
                      save_folder_counts, load_folder_data,
                      save_device_info, load_device_info,
                      save_case_setting, load_case_setting,
                      upsert_device_info_field,
                      start_run_log, complete_run_log, load_last_run,
                      load_run_history,
                      load_nested_archives, load_nested_archive_entries,
                      load_bookmark_groups, save_bookmark_group,
                      save_bookmark_entries, load_bookmark_entries,
                      delete_bookmark_group, load_all_bookmarked_paths,
                      update_bookmark_group_color, load_bookmark_colors,
                      load_bookmark_colors_multi,
                      get_or_create_bookmark_group,
                      BOOKMARK_COLOR_PALETTE,
                      mark_media_seen, unmark_media_seen, load_seen_media_paths,
                      indexed_leveldb_folders,
                      save_embedded_media_hits, load_embedded_media_hits,
                      replace_embedded_media_hits,
                      save_cache_record_sources, load_cache_record_sources,
                      clear_embedded_media_hits,
                      save_processing_registry_entries, processed_ui_paths,
                      processing_registry_entry)
import header_scan
import nested_archive
import media_metadata_scan
import duplicate_scan
import stage_timing
import evidence_shortcuts
import os_coverage
import embedded_media_skip_list
import user_media_ignore_list
import file_browser_presets
import spreadsheet_import
from hex_viewer import HexViewerMixin
from media_viewer import MediaViewerMixin
from keyword_search import KeywordSearchMixin, format_byte_size
from bookmark_tree import BookmarkItem, BookmarkTree, BookmarkViewMixin
from artifact_viewer import ArtifactViewerMixin
from timeline_viewer import TimelineViewerMixin, TIMELINE_TAB_INDEX
from sqlite_viewer import SqliteViewerMixin, _SQLITE_MAGIC
from segb_viewer import SegbViewerMixin, is_segb
from leveldb_viewer import LevelDbViewerMixin, _looks_like_leveldb_dir
from timestamp_display import TimestampDisplayMixin
import startup_log
from dialog_helpers import (FlowLayout, button_row, error_label, note_label, show_item_checkboxes,
                            WARNING_STYLE, NOTE_STYLE, ACTIVE_COLOR, ERROR_COLOR)
import research_store as _research
from artifact_db import load_artifact_results
from zip_reader import read_nested_entry
from zip_cd_cache import (CachedZipView, is_valid as _cd_cache_valid,
                          matches_archive as _cd_matches_archive,
                          save as _cd_cache_save, load as _cd_cache_load,
                          compute_data_offsets as _compute_data_offsets,
                          sidecar_hash as _cd_sidecar_hash,
                          extract_cd_hash as _cd_extract_hash)
from ffs_metadata import (_build_folder_tree, _find_missing_plists,
                          _UUID_RE, parse_archive_metadata, persist_result,
                          _parse_child as _ffs_parse_child,
                          _folder_file_counts,
                          unpack_snapshot, frozenset_in_steps,
                          SNAPSHOT_KEY as _SNAPSHOT_KEY,
                          SNAPSHOT_VERSION as _SNAPSHOT_VERSION)
from datetime import datetime, timedelta, timezone
from PySide6.QtWidgets import (QApplication, QMainWindow, QLayout, QWidgetAction, QTreeView, QTableView, QVBoxLayout,
                              QHBoxLayout, QGridLayout, QWidget, QHeaderView, QPushButton,
                              QFileDialog, QProgressBar, QMenu, QDialog,
                              QComboBox, QSplitter, QStatusBar, QFrame, QScrollArea,
                              QLineEdit, QLabel,
                              QTabWidget, QSizePolicy,
                              QMessageBox, QCheckBox, QAbstractItemView,
                              QTreeWidget, QTreeWidgetItem, QTextEdit,
                              QListWidget, QListWidgetItem, QDateEdit,
                              QRadioButton, QButtonGroup, QInputDialog, QSpinBox,
                              QColorDialog, QStyleFactory,
                              QTableWidget, QTableWidgetItem, QFormLayout, QGroupBox,
                              QStyledItemDelegate, QTextBrowser)
from PySide6.QtGui import (QStandardItemModel, QStandardItem, QAction, QFont,
                           QColor, QIcon, QShortcut, QKeySequence, QCursor, QPixmap,
                           QBrush, QDesktopServices)
from PySide6.QtCore import (Qt, QThread, Signal, QSortFilterProxyModel, QIdentityProxyModel, QTimer, QDate, QUrl,
                             QModelIndex, QPersistentModelIndex, QAbstractTableModel,
                             qInstallMessageHandler, QtMsgType, QEvent, QObject)
from PySide6.QtCore import QSettings as _QSettings
from file_table import fields_of as _ft_fields_of, any_set as _ft_any_set, ZipPaths as _ft_ZipPaths
from file_table import count_flag as _ft_count_flag
import file_table
import off_window
import selection_state
startup_log.step('Qt and app modules loaded')

FRAME_BUDGET_SECS = 0.016   # max seconds per UI batch — keeps the interface responsive at 60 fps while the tree builds

# Shared pool for small fire-and-forget background jobs (cache DB writes,
# zip pre-opening) — replaces creating a throwaway ThreadPoolExecutor per call.
# All I/O-bound (zip/network reads, sqlite — each task opens its own
# connection, nothing shared across threads), so sized well above core
# count rather than for CPU parallelism. 4, not 2 (raised 2026-08-22): at
# case-load, _zip_open_future (zip reopen) and _start_case_meta_load's
# background load (header overrides + photo index + timezone detection,
# which also gates the proactive Timestamp Display dialog) can both be in
# flight within moments of each other, with folder-count precompute
# following shortly after — 2 workers meant the others queued behind
# whichever was already running, worst on a slow/network-hosted archive
# where the zip-reopen alone could occupy a slot for a long time.
_BG_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix='ffs-bg')
# The case-open jobs (archive index, header-scan counts, empty folders, file
# types and case results), one at a time. On _BG_POOL they ran together and
# beside the tree build: ~4 s of work took ~12 s on IOS17 and froze the window
# for up to 1.3 s at a time, all of them contending for the GIL (2026-11-03).
_CASE_OPEN_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ffs-caseopen')

# CPU-heavy worker processes (the zip index build here; the stages read
# process_stages.CPU_PROCESSES / DISK_PROCESSES): one CPU left for the GUI.
# Set with the others by _apply_worker_processes (worker_counts.py).
_EMBEDDED_MEDIA_PROCESSES = max(1, min(8, (os.cpu_count() or 2) - 1))


# Parse children still finishing after reporting done (they count the
# header-scan tiers then), by case folder; wait_for_parse_tail joins one.
_PARSE_TAILS: dict = {}


def wait_for_parse_tail(case_dir, timeout: float = 300) -> None:
    """Wait (off the GUI thread) until the case's parse child has saved
    its header-scan tier counts and ended."""
    proc = _PARSE_TAILS.pop(case_dir, None)
    if proc is None:
        return
    try:
        proc.join(timeout)
        if proc.is_alive():
            proc.terminate()
    except Exception:
        pass


# Load-snapshot cache: the complete result of a first archive load, stored in
# casecache.db so re-opens skip the CD parse, metadata read, and derivations.
# _SNAPSHOT_KEY / _SNAPSHOT_VERSION are imported from ffs_metadata (single
# source of truth, shared with the subprocess parser).

_TREE_PLACEHOLDER  = "__placeholder__"
_BM_ROOT           = "__bookmarks__"
_BM_GROUP_PREFIX   = "__bm_group_"
_SELECTED_ROOT_MARKER = "__selected_only_root__"   # UserRole data for the "Selected Only" synthetic tree root
# UserRole data for the synthetic "Selected Files" bookmark-panel entry
# (added 2026-10-01) — a LIVE mirror of the current tick-based
# selection, never a real row in bookmark_groups; distinguishes it from
# a real group's own integer id in _on_bookmark_item_clicked/
# _show_bookmark_panel_menu.
_SELECTED_FILES_SENTINEL = "__selected_files__"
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


# Minimum tree column width (px).  The column always fills the panel, but never
# shrinks below this so deeply-indented items can be reached via horizontal scroll.
_TREE_COL_MIN = 1000

# _SYSTEM_METADATA_NAMES and _UUID_RE now live in ffs_metadata.py (Qt-free,
# shared with the subprocess parser).  _UUID_RE is imported back above.

# The jump menu's iOS locations now live in evidence_shortcuts.py (each
# with its per-version candidates; see EVIDENCE_LOCATIONS.md).
FORENSIC_SHORTCUTS = evidence_shortcuts.IOS_SHORTCUTS

# The extension sets, the extension -> type table and _get_file_type live in
# app/file_types.py (the first-open parse process needs them too).
from file_types import (  # noqa: E402
    PICTURE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    DATABASE_EXTENSIONS,
    LOG_EXTENSIONS,
    DOCUMENT_EXTENSIONS,
    AUDIO_EXTENSIONS,
    ARCHIVE_EXTENSIONS,
    APPLICATION_EXTENSIONS,
    JSON_EXTENSIONS,
    XML_EXTENSIONS,
    WEB_DATA_EXTENSIONS,
    CERTIFICATE_EXTENSIONS,
    _EXT_TO_TYPE,
    _WEB_CACHE_NAME,
    _get_file_type, _ext,
)

import process_stages
import stage_host
from process_stages import (  # noqa: E402  (moved there in phase 1, 2026-12-07)
    _build_cached_zip_view, _copy_metadata, _save_header_types_now,
    _EXTRACTABLE_TYPES, _is_extractable, _classify_archive,
    _discover_all_archives, _collect_nested_archive_candidates,
    _resolve_file_candidates, _collect_header_candidates, _header_copy_map,
    _scan_headers_once_per_copy,
    _collect_media_metadata_candidates, _collect_duplicate_candidates,
    _gzip_archive_types, _read_nested_archives, _read_embedded_media,
    _disambiguated_names, _leveldb_index_rows_version, _LEVELDB_ROWS_VERSION_KEY,
)




def resource_path(relative):
    """Works both in development and when bundled by PyInstaller."""
    base = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)


_TEXT_RENDERABLE_EXTENSIONS = frozenset({
    'json', 'xml', 'plist', 'html', 'htm', 'xhtml',
    'txt', 'log', 'csv', 'md', 'yaml', 'yml', 'ini', 'conf', 'cfg',
    'js', 'ts', 'css', 'py', 'java', 'kt', 'swift', 'm', 'h', 'c', 'cpp',
})






def _load_json_file(path, default):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


_hw = _load_json_file(resource_path(HARDWARE_MODELS_FILE), {})
_HW_BOARD_NAMES: dict   = _hw.get('apple_board_ids', {})
_HW_MODEL_NAMES: dict   = _hw.get('apple_model_ids', {})
_HW_ANDROID_MODELS: dict = _hw.get('android_model_ids', {})


def _read_text_from_zip(z, names: frozenset, *candidates) -> str:
    """Return the text content of the first matching candidate path, or ''."""
    for path in candidates:
        if path in names:
            try:
                return z.open(path).read().decode('utf-8', errors='replace')
            except Exception:
                pass
    return ''


def _parse_build_prop(content: str) -> dict:
    """Parse an Android build.prop file and return a key→value dict."""
    props = {}
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if '=' in line:
            k, _, v = line.partition('=')
            props[k.strip()] = v.strip()
    return props


def _read_plist_from_zip(z, names: frozenset, *candidates) -> dict:
    """Try each candidate path in the zip and return the first successfully
    parsed plist as a dict, or {} if none found.

    z.open(path).read(), not z.read(path) -- the convenience method
    zipfile.ZipFile has but CachedZipView deliberately doesn't duplicate;
    .open() alone lets *z* be either."""
    for path in candidates:
        if path in names:
            try:
                return plistlib.loads(z.open(path).read())
            except Exception:
                pass
    return {}


def _plist_find(d, key, _depth=0):
    """Recursively search a plist dict for the first occurrence of key."""
    if not isinstance(d, dict) or _depth > 6:
        return None
    if key in d:
        v = d[key]
        return v if isinstance(v, str) and v else None
    for v in d.values():
        result = _plist_find(v, key, _depth + 1)
        if result:
            return result
    return None


def _read_device_info_from_ufd(zip_path: str) -> tuple[list[tuple[str,str,str]], str]:
    """Return (fields, label) from a companion .ufd file, or ([], '') if none.

    fields — [(field_name, data, source), ...] where source is 'UFD'.
    label  — short display string suitable for the archive dropdown.
    """
    ufd_path = os.path.splitext(zip_path)[0] + '.ufd'
    if not os.path.isfile(ufd_path):
        return [], ''
    try:
        cp = configparser.ConfigParser(strict=False)
        cp.read(ufd_path, encoding='utf-8-sig')

        def _get(*args):
            for section, key in args:
                try:
                    v = cp.get(section, key).strip()
                    if v:
                        return v
                except (configparser.NoSectionError, configparser.NoOptionError):
                    pass
            return ''

        vendor   = _get(('DeviceInfo', 'Vendor'),  ('General', 'Vendor'))
        os_str   = _get(('DeviceInfo', 'OS'),       ('General', 'OS'))
        friendly = _get(('General', 'FullName'), ('DeviceInfo', 'DeviceModel'),
                        ('General', 'Model'))
        hw_id    = _get(('DeviceInfo', 'Model'), ('General', 'Model'))

        if not os_str:
            return [], ''

        is_android = os_str.lower().startswith('android')
        if is_android:
            version  = os_str[len('android'):].strip() or os_str
            os_field = 'Android Version'
            platform = 'Android'
        else:
            version  = os_str.split()[0]   # "17.5.1 (21F90)" → "17.5.1"
            os_field = 'iOS Version'
            platform = 'iOS'

        make  = vendor.title() if vendor else ''
        model = friendly or hw_id

        fields: list[tuple[str,str,str]] = []
        if make:    fields.append(('Make',        make,    'UFD'))
        if model:   fields.append(('Model',       model,   'UFD'))
        if version: fields.append((os_field,      version, 'UFD'))
        if hw_id:   fields.append(('Hardware ID', hw_id,   'UFD'))

        label = _build_label(f'{make} {model}'.strip(), version, platform)
        return fields, label
    except Exception:
        return [], ''


_MG_PLIST_SUFFIX = ('containers/Shared/SystemGroup/'
                    'systemgroup.com.apple.mobilegestaltcache/Library/Caches/'
                    'com.apple.MobileGestalt.plist')


def _lookup_hw_id(hw_id: str) -> tuple[str, str]:
    """Return (make, model) for an Apple board or model identifier, or ('', hw_id) if unknown."""
    entry = _HW_BOARD_NAMES.get(hw_id) or _HW_MODEL_NAMES.get(hw_id)
    if entry:
        return entry[0], entry[1]
    return '', hw_id if hw_id else ''


def _build_label(model_name: str, version: str, platform: str) -> str:
    """Return a short display label e.g. 'Apple iPhone 14 Pro · iOS 17.4'."""
    if model_name and version:
        return f'{model_name} · {platform} {version}'
    return model_name or (f'{platform} {version}' if version else '')


def _read_ios_info(z: zipfile.ZipFile, names: frozenset, ffs_adapter) -> tuple[list[tuple[str,str,str]], str]:
    """Extract iOS device info from MobileGestalt, SystemVersion, and preferences plists.

    Returns (fields, label) where fields are (field_name, data, source) triples.
    Returns ([], '') if no usable data is found.
    """
    mg_plist = _read_plist_from_zip(z, names, *ffs_adapter.user_candidates(_MG_PLIST_SUFFIX))

    ios_version = _plist_find(mg_plist, 'ProductVersion') or ''
    ios_version_source = 'MobileGestalt.plist' if ios_version else ''
    if not ios_version:
        sv = _read_plist_from_zip(z, names,
            *ffs_adapter.system_candidates('System/Library/CoreServices/SystemVersion.plist'),
            *ffs_adapter.user_candidates('run/SystemVersion.plist'),
        )
        ios_version = sv.get('ProductVersion', '')
        if ios_version:
            ios_version_source = 'SystemVersion.plist'

    pref = _read_plist_from_zip(z, names,
        *ffs_adapter.user_candidates('preferences/SystemConfiguration/preferences.plist'))

    hw_id        = ''
    hw_id_source = ''
    if pref.get('Model'):
        hw_id        = pref['Model']
        hw_id_source = 'preferences.plist'
    elif _plist_find(mg_plist, 'ProductType'):
        hw_id        = _plist_find(mg_plist, 'ProductType')
        hw_id_source = 'MobileGestalt.plist'
    elif _plist_find(mg_plist, 'HardwareModel'):
        hw_id        = _plist_find(mg_plist, 'HardwareModel')
        hw_id_source = 'MobileGestalt.plist'

    make, model = _lookup_hw_id(hw_id) if hw_id else ('', '')
    model_name  = f'{make} {model}'.strip()
    label       = _build_label(model_name, ios_version, 'iOS')
    if not label:
        return [], ''

    hw_db_src = f'HW DB ({hw_id} via {hw_id_source})' if hw_id else 'Hardware model database'
    fields: list[tuple[str,str,str]] = []
    if make:        fields.append(('Make',        make,        hw_db_src))
    if model:       fields.append(('Model',       model,       hw_db_src))
    if ios_version: fields.append(('iOS Version', ios_version, ios_version_source))
    if hw_id:       fields.append(('Hardware ID', hw_id,       hw_id_source))
    return fields, label


def _read_android_info(z: zipfile.ZipFile, names: frozenset, ffs_adapter) -> tuple[list[tuple[str,str,str]], str]:
    """Extract Android device info by merging system/vendor/product build.prop files.

    Returns (fields, label) where fields are (field_name, data, source) triples.
    Returns ([], '') if no usable data is found.
    """
    bp: dict[str, tuple[str, str]] = {}   # key → (value, source_file)
    for prop_file in ('system/build.prop', 'vendor/build.prop', 'product/build.prop'):
        content = _read_text_from_zip(z, names, *ffs_adapter.system_candidates(prop_file))
        if content:
            for k, v in _parse_build_prop(content).items():
                if v and k not in bp:
                    bp[k] = (v, prop_file)
    if not bp:
        return [], ''

    def _first(*keys: str) -> tuple[str, str]:
        for k in keys:
            v, src = bp.get(k, ('', ''))
            if v:
                return v, src
        return '', ''

    raw_model, raw_model_src = _first(
        'ro.product.model', 'ro.product.vendor.model', 'ro.product.system.model')
    version, version_src = _first(
        'ro.build.version.release', 'ro.vendor.build.version.release')

    hw_entry = _HW_ANDROID_MODELS.get(raw_model)
    if hw_entry:
        make, model = hw_entry[0], hw_entry[1]
        hw_db_src = f'HW DB ({raw_model} via {raw_model_src})'
        make_src  = hw_db_src
        model_src = hw_db_src
    else:
        raw_make, make_src = _first(
            'ro.product.manufacturer', 'ro.product.vendor.manufacturer',
            'ro.product.system.manufacturer', 'ro.product.brand',
            'ro.product.system.brand')
        make      = raw_make.title() if raw_make else ''
        model     = raw_model
        model_src = raw_model_src

    model_name = f'{make} {model}'.strip()
    label      = _build_label(model_name, version, 'Android')
    if not label:
        return [], ''

    fields: list[tuple[str,str,str]] = []
    if make:    fields.append(('Make',            make,    make_src))
    if model:   fields.append(('Model',           model,   model_src))
    if version: fields.append(('Android Version', version, version_src))
    return fields, label


def _read_device_info(zip_path: str, case_dir: str | None = None,
                      adapter=None) -> tuple[list[tuple[str,str,str]], str]:
    """Return (fields, label) extracted from the FFS zip.

    fields — [(field_name, data, source), ...]
    label  — short display string like 'Apple iPhone 14 Pro · iOS 17.4.1'
    Returns ([], '') on failure.

    Reads via the local .zcd central-directory cache only — never a raw
    zipfile.ZipFile on the main archive (this project's own standing
    Convention has no exception for this case, even for a
    metadata-only central-directory parse). Returns ([], '') rather than
    falling back to a network central-directory read when *case_dir* is
    missing or the cache isn't built yet — the one real caller only ever
    invokes this after the case has fully loaded, so .zcd is already
    guaranteed present by then.
    """
    fields, label = _read_device_info_from_ufd(zip_path)
    if fields:
        return fields, label
    if not case_dir:
        return [], ''
    try:
        infos = _cd_cache_load(zip_path, case_dir)
        if infos is None:
            return [], ''
        with CachedZipView(zip_path, infos) as z:
            if adapter is not None:
                # The case's own adapter and one index lookup per name: a set
                # of every name (2.5 million) and a second format detection
                # ran beside the case-open jobs on a first open (2026-11-22).
                # The readers only ask whether a name is there.
                names, ffs_adapter = z._by_name, adapter
            else:
                names = frozenset(z.namelist())
                ffs_adapter = FfsAdapter.detect(z, names)
            result = _read_ios_info(z, names, ffs_adapter)
            if not result[0]:
                result = _read_android_info(z, names, ffs_adapter)
            return result
    except Exception:
        return [], ''


def _compute_photo_flags(rules: dict, labels_str: str, face_ages_str: str) -> str:
    """Map a photo's raw labels to triage flag categories (Weapon,
    Document, …).  A face estimated Baby/Child adds 'Minor (face)' as a
    review prompt.  Returns a compact comma-joined string, '' if none."""
    label_set = {l.strip().lower()
                 for l in (labels_str or '').split(',') if l.strip()}
    hits = [flag for flag, terms in rules.items() if label_set & terms]
    fa = (face_ages_str or '').lower()
    if 'baby' in fa or 'child' in fa:
        hits.append('Minor (face)')
    return ', '.join(hits)


def _build_photo_index(case_dir: str, rules: dict) -> dict:
    """Build {asset_path: photo column values} from the photos_metadata
    artifact table.  Module-level and Qt-free so it can run on the
    background pool — on a large case this loads 100k+ rows."""
    index: dict = {}
    try:
        with closing(_open_results_db(case_dir)) as db:
            columns, rows = load_artifact_results(db, 'photos_metadata')
    except Exception:
        return index
    if not rows or 'asset_path' not in columns:
        return index
    idx = {c: i for i, c in enumerate(columns)}

    def get(r, col):
        i = idx.get(col)
        return (r[i] or '') if i is not None else ''

    for r in rows:
        key = get(r, 'asset_path')
        if not key:
            continue
        status = ', '.join(x for x in (get(r, 'Favorite'),
                                       get(r, 'Hidden'),
                                       get(r, 'Trashed')) if x)
        flags = _compute_photo_flags(rules, get(r, 'Labels'), get(r, 'Face Ages'))
        index[key] = [
            flags, get(r, 'Taken'), get(r, 'Added'), get(r, 'Original Name'),
            get(r, 'Album'), get(r, 'Labels'), get(r, 'Origin'),
            get(r, 'Camera'), get(r, 'Place'), get(r, 'GPS'),
            get(r, 'Faces'), get(r, 'Face Ages'), status,
        ]
    return index


# Characters NTFS rejects in a path segment (plus control bytes), and the
# reserved DOS device names Windows refuses regardless of extension.
_WIN_BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
_WIN_RESERVED  = frozenset(
    ['CON', 'PRN', 'AUX', 'NUL']
    + [f'COM{i}' for i in range(1, 10)]
    + [f'LPT{i}' for i in range(1, 10)])


def _sanitize_export_rel(rel_path: str) -> str:
    """Make an archive-relative path safe to create on the local filesystem.

    The filename keeps the leading-dot rename (exports must not produce
    hidden files).  On Windows, every segment also gets illegal characters
    replaced with '_', trailing dots/spaces trimmed (Windows strips them
    silently, causing collisions), and reserved device names prefixed —
    iOS paths regularly contain segments NTFS would otherwise reject.
    """
    segments = [s for s in re.split(r'[\\/]+', rel_path) if s not in ('', '.', '..')]
    if not segments:
        return '_'
    if segments[-1].startswith('.'):
        segments[-1] = '_' + segments[-1][1:]
    if sys.platform == 'win32':
        segments = [
            ('_' + s if s.split('.', 1)[0].upper() in _WIN_RESERVED else s) or '_'
            for s in (_WIN_BAD_CHARS.sub('_', seg).rstrip(' .') for seg in segments)
        ]
    return os.path.join(*segments)


def _fs_path(path: str) -> str:
    r"""Long-path-safe form of *path* for open()/makedirs() on Windows.

    Deep iOS container paths + a destination folder easily exceed MAX_PATH
    (260); the \\?\ prefix lifts the limit without requiring the registry
    long-path opt-in.  Returns *path* unchanged elsewhere."""
    if sys.platform != 'win32':
        return path
    path = os.path.abspath(path)
    if path.startswith('\\\\?\\'):
        return path
    if path.startswith('\\\\'):          # UNC share → \\?\UNC\server\share\…
        return '\\\\?\\UNC' + path[1:]
    return '\\\\?\\' + path


class ExtractorWorker(QThread):
    file_count = Signal(int)          # total files, emitted once before loop
    progress   = Signal(int, int)     # (current, total)
    status     = Signal(str)
    finished   = Signal(bool, str, str)

    def __init__(self, zip_path, export_tasks, dest_dir, folder_map, path_resolver,
                 case_dir=None):
        super().__init__()
        self.zip_path = zip_path
        self.export_tasks = export_tasks
        self.dest_dir = dest_dir
        self.folder_map = folder_map
        self.path_resolver = path_resolver
        self.case_dir = case_dir
        self._cancelled = False
        self._used_dest_paths: set[str] = set()
        self._collision_count = 0

    def cancel(self):
        self._cancelled = True

    def _dedupe_dest(self, dest_path: str) -> str:
        """Guarantee dest_path is unique within this export run.

        _sanitize_export_rel can map distinct source names to the same
        sanitized name (hidden-file rename, illegal-char substitution, case
        folding on case-insensitive filesystems) — without this, the second
        file silently overwrites the first with no warning. On collision,
        append ' (2)', ' (3)', … before the extension instead.
        """
        if dest_path not in self._used_dest_paths:
            self._used_dest_paths.add(dest_path)
            return dest_path
        self._collision_count += 1
        base, ext = os.path.splitext(dest_path)
        n = 2
        while True:
            candidate = f"{base} ({n}){ext}"
            if candidate not in self._used_dest_paths:
                self._used_dest_paths.add(candidate)
                return candidate
            n += 1

    def run(self):
        _CHUNK = 1024 * 1024  # 1 MB copy buffer
        try:
            self.status.emit("Initializing extraction...")

            # ZipInfo for every real entry comes from the local .zcd
            # central-directory cache ONLY — never a raw zipfile.ZipFile
            # on the main archive (this project's own standing Convention
            # has no exception for this case). Raises (caught by this
            # method's own outer except, producing the normal "Export
            # Failed: ..." message) rather than falling back to a network
            # central-directory read when the cache isn't available — an
            # export only ever runs on an already-loaded case, so .zcd is
            # already guaranteed present by then in practice.
            infos = _cd_cache_load(self.zip_path, self.case_dir) if self.case_dir else None
            if infos is None:
                raise RuntimeError("Local .zcd cache not available for export")
            info_by_name = {i.filename: i for i in infos}

            final_queue = []
            for ui_logical_path, base_parent in self.export_tasks:
                if ui_logical_path in self.folder_map:
                    children = self._get_all_children(ui_logical_path)
                    for child in children:
                        rel = os.path.relpath(child, start=base_parent)
                        final_queue.append((child, rel))
                else:
                    rel = os.path.basename(ui_logical_path)
                    final_queue.append((ui_logical_path, rel))

            total = len(final_queue)
            if total == 0:
                self.finished.emit(False, "No files found to export.", "")
                return

            zip_infos = {}
            for ui_path, _ in final_queue:
                phys = self.path_resolver(ui_path)
                info = info_by_name.get(phys)
                if info is not None:
                    zip_infos[phys] = info

            self.file_count.emit(total)

            # Data offsets for every STORED entry in this export, resolved
            # in ONE batched pass (zip_cd_cache.compute_data_offsets) --
            # the exact same offset math ZipEntry itself uses (seek to the
            # local-header's own filename/extra lengths, add them to
            # header_offset+30), written once rather than hand-rolled
            # again here per file.
            stored_infos = [i for i in zip_infos.values()
                            if i.compress_type == zipfile.ZIP_STORED]
            data_offsets = _compute_data_offsets(self.zip_path, stored_infos) if stored_infos else {}

            # CachedZipView (backed by the SAME infos already loaded above)
            # only for the rare compressed-entry fallback -- STORED entries
            # (confirmed the overwhelming majority in real FFS archives)
            # never touch it at all, going straight through raw_f below.
            # infos is guaranteed non-None here (the raise above already
            # returned otherwise), so this is never None either -- no
            # raw-zipfile fallback object needed or created.
            cached_view = CachedZipView(self.zip_path, infos)
            pace = off_window.Pace()

            try:
                with open(self.zip_path, 'rb') as raw_f:
                    for i, (ui_path, rel_path) in enumerate(final_queue):
                        if self._cancelled:
                            self.finished.emit(False, "Export cancelled.", "")
                            return

                        physical_path = self.path_resolver(ui_path)
                        sanitized_rel = _sanitize_export_rel(rel_path)
                        dest_path = _fs_path(os.path.join(self.dest_dir, sanitized_rel))
                        dest_path = self._dedupe_dest(dest_path)
                        os.makedirs(os.path.dirname(dest_path), exist_ok=True)

                        if i % 50 == 0 or i == total - 1:
                            self.status.emit(sanitized_rel)

                        zinfo = zip_infos.get(physical_path)
                        if zinfo is None:
                            continue

                        try:
                            if zinfo.compress_type == zipfile.ZIP_STORED:
                                raw_f.seek(data_offsets[physical_path])
                                remaining = zinfo.file_size
                                with open(dest_path, 'wb') as target:
                                    while remaining > 0:
                                        chunk = raw_f.read(min(_CHUNK, remaining))
                                        if not chunk:
                                            break
                                        target.write(chunk)
                                        remaining -= len(chunk)
                            else:
                                with cached_view.open(physical_path) as source, \
                                     open(dest_path, 'wb') as target:
                                    while chunk := source.read(_CHUNK):
                                        target.write(chunk)
                        except KeyError:
                            continue

                        if pace.due(i + 1, total):
                            self.progress.emit(i + 1, total)
            finally:
                pass   # CachedZipView holds no real handle of its own to close

            msg = f"Successfully exported {total} items."
            if self._collision_count:
                msg += (f" {self._collision_count} filename collision"
                        f"{'s' if self._collision_count != 1 else ''} resolved "
                        "by appending '(2)', '(3)', … — check the export folder "
                        "if two source files were expected to share a name.")
            self.finished.emit(True, msg, self.dest_dir)
        except Exception as e:
            self.finished.emit(False, f"Export Failed: {str(e)}", "")

    def _get_all_children(self, path, visited=None):
        if visited is None:
            visited = set()
        if path in visited:
            return []
        visited.add(path)
        children = []
        if path in self.folder_map:
            for sub_path in self.folder_map[path]:
                if sub_path in self.folder_map:
                    children.extend(self._get_all_children(sub_path, visited))
                else:
                    children.append(sub_path)
        else:
            children.append(path)
        return children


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


# Header-scan tier counts live in app/header_counts.py (the first-open parse
# process counts and saves them).
from header_counts import (  # noqa: E402
    _header_candidate_matches, _header_tier_counts, _header_tier_counts_cached,
    _add_tier_counts, _TIER_COUNTS_KEY, _TIER_COUNTS_VERSION,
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


# File-browser columns appended for images matched in the Photos Metadata
# artifact results (Hidden and Trashed are merged into 'Status' to keep the
# browser compact).
_PHOTO_HEADERS = ['Flags', 'Taken', 'Added', 'Original Name', 'Album', 'Labels',
                  'Origin', 'Camera', 'Place', 'GPS', 'Faces',
                  'Face Ages', 'Status']

# File Browser columns for app/media_metadata_scan.py's EXIF/video-
# container metadata — added 2026-10-11, direct request ("get all the
# exif and add it as ad[d]itional columns"). "(EXIF)" suffix on every
# one — direct choice when this overlap was flagged: iOS's Photos.sql
# already provides Taken/Camera/GPS (the _PHOTO_HEADERS above) for
# Photos-indexed images specifically; these columns instead come from
# the file's OWN bytes directly and apply to every Picture/Graphic/
# Video file in scope, Photos-indexed or not — keeping the existing
# names unchanged (never renamed to disambiguate) avoids touching
# anything already shipped/saved in a report or column layout.
_EXIF_HEADERS = ['Taken (EXIF)', 'Camera (EXIF)', 'GPS (EXIF)',
                 'Duration (EXIF)', 'Dimensions (EXIF)', 'Software (EXIF)',
                 'Orientation (EXIF)', 'Other Metadata (EXIF)']

# File Browser <-> Artifact Report cross-reference — added 2026-10-12,
# direct request: "i want to be able to link together the artifact
# view and the file browser if a[n] messaging report ha[s] a[n]
# attachment... you could filter for sms in that column and get all
# the atacha[t]ment for sms." One column, conditionally shown the same
# way as _EXIF_HEADERS/_PHOTO_HEADERS — see app/artifact_db.py's
# build_attachment_links for where the underlying rows come from.
_LINKED_REPORT_HEADER = 'Linked Report'


def _format_attachment_links(links: list) -> str:
    """[{script_name, row_id, label}, ...] -> one display string for the
    "Linked Report" cell — grouped by *label* (a report's own display
    name is the same for every link from it, by design — see
    build_attachment_links) so a file referenced by several rows of
    the SAME report (a group-MMS attachment shared across multiple
    message rows is the common real case) shows one entry with a
    count, e.g. "SMS Messages (×3)", rather than three near-duplicate
    ones. A file referenced by two DIFFERENT reports (rarer, but not
    assumed impossible) shows both, comma-joined."""
    if not links:
        return ''
    counts: dict[str, int] = {}
    for link in links:
        counts[link['label']] = counts.get(link['label'], 0) + 1
    parts = [f"{label} (×{n})" if n > 1 else label
            for label, n in counts.items()]
    return ', '.join(parts)

# "Inode" column — added 2026-10-16, direct request after confirming (inode,
# devID) reliably identifies same-file-different-path entries on GrayKey
# archives (real bind-mount/hardlink aliases found and cross-checked against
# CRC32+size with zero false positives). GrayKey-only: Cellebrite's zip_extras
# format (Android) never carries inode, and Cellebrite's metadata.msgpack
# format (iOS) carries inode but with no device qualifier — confirmed ~23%
# of its same-inode groups are coincidental collisions between unrelated
# files, so it is deliberately NOT shown there. Display-only, filterable by
# the user — NOT used anywhere to drive automatic duplicate detection.
_INODE_HEADER = 'Inode'


def _format_inode(meta: dict) -> str:
    """'<inode>:<devid>' for a GrayKey entry (devid disambiguates Android's
    several mount filesystems); bare '<inode>' for Cellebrite iOS user-
    partition entries, which have no devid key at all but were confirmed
    (metadata2/metadata.msgpack, new-layout archives only) to carry inode
    numbers that don't collide within that one partition. '' when absent."""
    inode = meta.get('inode') or 0
    if not inode:
        return ''
    if 'devid' in meta:
        return f"{inode}:{meta.get('devid') or 0}"
    return str(inode)

# "Link Count" column — added 2026-10-16, direct request, same batch as
# Accessed above. Named "Link Count" rather than plain "Links" to avoid
# confusion with the existing "Linked Report" column (File Browser <->
# Artifact Report cross-reference, an unrelated feature). Real (non-None)
# only on Cellebrite's metadata.msgpack format (both old- and new-layout —
# unlike Inode, a plain hardlink count isn't subject to the cross-
# partition collision problem, so no old_layout gating needed here);
# GrayKey never stores it (always None, confirmed in graykey.py's own
# docstring). Gated on real sampled data (self._has_link_count_data, set
# in on_metadata_ready), not a format check — "only want the column
# present if the data is present."
_LINK_COUNT_HEADER = 'Link Count'


def _format_link_count(meta: dict) -> str:
    links = meta.get('links')
    return str(links) if links is not None else ''

# "Duplicate Count" and "MD5" columns — added 2026-10-16, direct request,
# surfacing app/duplicate_scan.py's size+CRC32+MD5 duplicate detection
# (a new optional Process Case stage) in the File Browser. Unlike Inode/
# Link Count/Accessed above, this isn't per-archive-format metadata — it's
# a precomputed result dict (self._duplicate_files, keyed by ui_path,
# loaded from casecache.db) that genuinely is empty until the examiner
# runs the stage, so "only present if data present" here just means
# `bool(self._duplicate_files)`, no sampling needed. A file absent from
# that dict has no duplicate on record — both columns blank, not '0'/'1
# group', since "not checked yet" and "checked, no duplicate found" are
# not actually distinguishable from this dict alone (see its own
# docstring) and blank reads honestly as "nothing to report" either way.
_DUPLICATE_COUNT_HEADER = 'Duplicate Count'
_MD5_HEADER = 'MD5'


def _format_duplicate_cols(dup_info: dict | None) -> tuple[str, str]:
    """The digest is a real MD5 (32 hex chars) unless the group was
    matched on GrayKey's recorded SHA-256 (64) — that one shows in the
    "SHA-256 (GrayKey)" column instead, never under an "MD5" header."""
    if not dup_info:
        return '', ''
    digest = dup_info['md5']
    if duplicate_scan.is_possible(digest):
        # same size + CRC32 only, not read to confirm (Process Case's
        # "Confirm only groups with a picture or video")
        return f"possible {dup_info['group_size']}", ''
    return str(dup_info['group_size']), digest if len(digest) == 32 else ''

# Acquisition-time hashes recorded by GrayKey for every file (not folders) —
# added 2026-10-20, direct request: hashes "without any work", e.g. for a
# Project VIC export. Parsed by app/adapters/graykey.py from the S2/S1/MD
# extra-field blocks (ASSUMPTIONS.md A-73). "(GrayKey)" in each header keeps
# them apart from duplicate detection's own computed "MD5" column. Each is
# shown only when this archive carries it (self._meta_col_keys, set in
# on_metadata_ready) — CTF26 records SHA-256 only, IOS18 all three.
_ACQ_HASH_HEADERS = {'sha256': 'SHA-256 (GrayKey)', 'sha1': 'SHA-1 (GrayKey)',
                     'md5': 'MD5 (GrayKey)'}

# Columns shown straight from a per-file metadata key, each only when this
# archive has it (self._meta_col_keys, set in on_metadata_ready). "Capture"
# (added 2026-10-20, ASSUMPTIONS.md A-72): "1 of 2" / "2 of 2" on every copy
# of a path GrayKey wrote more than once; the earlier copies also carry
# "[capture k of n]" in their name (zip_cd_cache.capture_alias).
# "Notes" (2026-11-19): short facts about how the tool found or read a file,
# one column for all of them instead of a column per fact; each source sets
# 'notes' on its own entries ('; ' between notes). So far: embedded-media
# hits (embedded_media_hits.notes, e.g. a plist image referenced in several
# places). Tool-written and rebuilt with the case, never the examiner's own.
_META_COL_HEADERS = {'capture': 'Capture', **_ACQ_HASH_HEADERS,
                     'source_url': 'Source URL',   # media extracted from a web cache record
                     'notes': 'Notes'}


def _meta_col_keys_for(data: dict) -> tuple:
    """Which _META_COL_HEADERS keys *data* carries. A full scan of every
    entry (~0.4 s on an 830k-entry archive), so ZipMetadataWorker runs it
    before metadata_ready instead of the GUI thread (see _ui_extras)."""
    return tuple(k for k in _META_COL_HEADERS if _ft_any_set(data, k))


def _duplicate_groups_for(duplicate_files: dict) -> dict:
    """{md5: every member ui_path, sorted} from {ui_path: {'md5': ...}}.
    Qt-free so the case-open load can build it off the GUI thread
    (IOS17: 170k files, 0.06-0.15 s of frozen window, 2026-11-03)."""
    groups: dict[str, list[str]] = {}
    for ui_path, info in duplicate_files.items():
        groups.setdefault(info['md5'], []).append(ui_path)
    return {m: sorted(ps) for m, ps in groups.items()}


def _without_hidden_captures(duplicates: dict, listed) -> dict:
    """Saved duplicate rows without the earlier GrayKey captures the index no
    longer lists (identical copies, A-72), each group's size recounted and a
    group left with one file dropped. Rows saved before the hiding still
    name those copies. Only earlier-capture names are checked: an unpacked
    or carved file may join the list after this runs. Qt-free."""
    from zip_cd_cache import is_capture_alias
    gone = {p for p in duplicates if is_capture_alias(p) and p not in listed}
    if not gone:
        return duplicates
    kept = {p: v for p, v in duplicates.items() if p not in gone}
    sizes: dict[str, int] = {}
    for v in kept.values():
        sizes[v['md5']] = sizes.get(v['md5'], 0) + 1
    return {p: {**v, 'group_size': sizes[v['md5']]} for p, v in kept.items() if sizes[v['md5']] > 1}


def _split_duplicate_results(results: dict) -> tuple[dict, dict, dict]:
    """(confirmed, possible, groups) from a duplicate run's whole table:
    confirmed duplicates for every feature, possible ones (same size + CRC32,
    not read) only for the File Browser's columns. Qt-free, off the window."""
    confirmed: dict = {}
    possible: dict = {}
    for p, v in results.items():
        (possible if duplicate_scan.is_possible(v['md5']) else confirmed)[p] = v
    return confirmed, possible, _duplicate_groups_for(confirmed)


def _recover_nested_records(case_dir: str, ui_metadata: dict,
                            zip_path: str | None = None, adapter=None) -> None:
    """Re-record unpacked nested archives whose casecache.db rows were lost
    at a cache rebuild (nested_archive.recover_missing_records), and log
    what was done in run_log. Never raises."""
    try:
        res = nested_archive.recover_missing_records(case_dir, ui_metadata, _get_file_type,
                                                     zip_path=zip_path, adapter=adapter)
    except Exception as exc:
        res = {'recovered': 0, 'unmatched': [], 'error': f"{type(exc).__name__}: {exc}"}
    if not (res.get('recovered') or res.get('error')):
        return     # nothing done (an unmatched file alone is not re-logged every open)
    note = (f"{res['recovered']} unpacked archive(s) re-recorded after a cache rebuild"
            + (f"; {len(res['unmatched'])} stored file(s) match no archive in this "
               f"extraction: {', '.join(res['unmatched'][:10])}" if res.get('unmatched') else '')
            + (f"; error: {res['error']}" if res.get('error') else ''))
    try:
        with closing(_open_results_db(case_dir)) as db:
            run_id = start_run_log(db, 'nested_archive_recovery', notes=note)
            complete_run_log(db, run_id, processed=res.get('recovered', 0),
                             output_rows=res.get('recovered', 0), notes=note)
    except Exception:
        pass


# A File Browser cell counts as "no data" when blank, or '---' (a timestamp
# that isn't set). '0' is real data (e.g. a zero-byte file's size).
_NO_DATA_VALUES = frozenset(('', '---'))


def _selected_only_plan(scope, folder_map, container_paths, media_only_paths):
    """(top scope paths, chain, full_expand, past_landmark) for the "Selected
    Only" branch, off the window (FastZipBrowser._rebuild_selected_only_
    children): *chain* maps each synthetic ancestor to its chain children in
    order; *full_expand* holds the scope folders that get a real lazy
    placeholder (they have subfolders); *past_landmark* every path at or
    below an app-id or media-folder landmark (left collapsed)."""
    chain: dict = {}
    full_expand: set = set()
    past_landmark: set = set()
    seen_paths: set = {''}
    top = _top_scope_paths(scope)
    if top == ['']:
        return top, chain, full_expand, past_landmark
    has_children = getattr(folder_map, 'has_children', None) or (
        lambda p: bool(folder_map.get(p)))
    for scope_path in sorted(top, key=lambda p: p.count('/')):
        parts = [p for p in scope_path.split('/') if p]
        cur_path = ''
        skip_rest = False
        for part in parts:
            parent_path = cur_path
            cur_path = f"{cur_path}/{part}" if cur_path else part
            if parent_path in full_expand:
                # An ancestor already has a real placeholder — this and
                # everything below it is reachable by ordinary expansion.
                skip_rest = True
                break
            if cur_path not in seen_paths:
                seen_paths.add(cur_path)
                chain.setdefault(parent_path, []).append(cur_path)
            if (parent_path in past_landmark
                    or cur_path in media_only_paths
                    or parent_path in container_paths):
                past_landmark.add(cur_path)
        if not skip_rest and has_children(scope_path):
            full_expand.add(scope_path)
    return top, chain, full_expand, past_landmark


def _top_scope_paths(scope) -> list:
    """The paths of *scope* with no other scope path above them. The
    "Selected Only" tree rebuild (_rebuild_selected_only_children) skips
    every path under one it has already expanded, so these give the same
    tree; ticking a folder puts every folder under it in the scope too,
    and sorting and splitting all 475,533 of them for the root took
    1.5-1.9 s of frozen window (2026-11-21). Each folder above a path is
    looked at once (memo)."""
    if '' in scope:
        return ['']
    covered: dict = {}

    def is_covered(p):
        stack = []
        while True:
            parent = p.rsplit('/', 1)[0] if '/' in p else ''
            if parent in covered:
                ans = covered[parent] or parent in scope
                break
            if parent in scope:
                ans = True
                break
            if parent == '':
                ans = False
                break
            stack.append(parent)
            p = parent
        # every folder walked through has the same answer for what is under it
        for q in stack:
            covered[q] = ans
        return ans
    return [p for p in scope if not is_covered(p)]


def _count_selected_files(checked_folders, checked_files, folder_map: dict,
                          is_folder) -> int:
    """How many distinct real files a tick selection resolves to: every
    file at any depth under each ticked folder, plus each ticked file.
    Reads folder_map only through .get() (no dict iteration). The work is
    _count_selected_files_steps, run here to the end."""
    steps = _count_selected_files_steps(checked_folders, checked_files, folder_map, is_folder)
    while True:
        try:
            next(steps)
        except StopIteration as stop:
            return stop.value


def _count_selected_files_steps(checked_folders, checked_files, folder_map: dict,
                                is_folder):
    """Generator form of _count_selected_files, for _run_in_slices on the
    window thread (FastZipBrowser._refresh_selected_files_panel_label):
    yields every few thousand entries, returns the count. On a worker
    thread the count competed with the window for Python's lock and
    doubled every tick step's time: untick pauses 0.24 -> 0.48 s with
    340,485 ticked folders (2026-11-29)."""
    seen: set[str] = set()
    work = 0
    # Only folders with no ticked folder above them: every other ticked
    # folder lies inside one of these, so its files are already found.
    # Walking all of them counted each file once per ticked folder above
    # it — a 16 s frozen window after ticking the root of IOS17
    # (179,351 folders, 830,298 entries).
    for folder in checked_folders:
        p = folder
        while p:
            p = p.rsplit('/', 1)[0] if '/' in p else ''
            if p in checked_folders:
                break
        else:
            visited = {folder}
            stack = [folder]
            while stack:
                kids = folder_map.get(stack.pop(), [])
                for child in kids:
                    if child in visited:
                        continue
                    visited.add(child)
                    if is_folder(child):
                        stack.append(child)
                    else:
                        seen.add(child)
                work += len(kids) + 1
                if work >= 2048:
                    work = 0
                    yield
        work += 1
        if work >= 2048:
            work = 0
            yield
    seen.update(checked_files)
    return len(seen)


def _android_user_data_for(folder_map: dict) -> str:
    """The parent path of the DCIM folder, or '' if not found. Skips paths
    under private/, which are iOS-specific."""
    for path in folder_map:
        if path.startswith('private/'):
            continue
        if path == 'DCIM' or path.endswith('/DCIM'):
            return path.rsplit('/DCIM', 1)[0] if '/' in path else ''
    return ''

# Cocoa/Mac epoch (2001-01-01) -> Unix epoch, seconds. photos_metadata.py's
# Taken/Added (timestamp_fields unit "cocoa_s") store the raw value in this
# unit; _build_entry_row converts to Unix seconds before calling format_ts.
_APPLE_COCOA_EPOCH_OFFSET = 978307200

# Triage flags derived from the photo Labels (Apple's scene/object classes).
# A clean overlay over the messy raw label list — sortable/filterable.  These
# are review-prioritisation aids, never detection: Apple does not classify
# drugs or abuse material.  Overridable via config/photo_flags.json.
_DEFAULT_PHOTO_FLAGS: dict = {
    'Weapon':   {'firearm', 'gun', 'pistol', 'revolver', 'rifle', 'shotgun',
                 'ammunition', 'bullet', 'cartridge', 'knife', 'blade',
                 'sword', 'holster', 'weapon'},
    'Document': {'document', 'receipt', 'ticket', 'passport', 'license plate',
                 'identity document', 'credit card', 'id card'},
    'Vehicle':  {'car', 'truck', 'motorcycle', 'motor home', 'sportscar',
                 'vehicle', 'license plate'},
    'People':   {'people', 'crowd', 'person'},
    'Drug':     {'pill', 'tablet', 'syringe', 'needle', 'cannabis',
                 'marijuana', 'bong', 'pipe', 'powder', 'drug'},
}


def _photo_flags_path() -> str:
    """User-editable photo_flags.json location.

    In a frozen build it sits next to the .exe so investigators can find and
    edit it (and edits survive app restarts, unlike anything inside the
    PyInstaller bundle).  In dev it stays in config/ beside the source."""
    if getattr(sys, 'frozen', False):
        return os.path.join(os.path.dirname(sys.executable), 'photo_flags.json')
    return os.path.join(_CONFIG_DIR, 'photo_flags.json')


def _seed_photo_flags(path: str) -> None:
    """Create photo_flags.json on first run so the user has something to edit.

    Copies the template bundled in the exe; if that's missing, writes the
    built-in defaults.  Never overwrites an existing (possibly edited) file."""
    if os.path.exists(path):
        return
    try:
        template = resource_path(os.path.join('config', 'photo_flags.json'))
        if os.path.exists(template) and os.path.abspath(template) != os.path.abspath(path):
            shutil.copyfile(template, path)
        else:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({k: sorted(v) for k, v in _DEFAULT_PHOTO_FLAGS.items()},
                          f, indent=2)
    except OSError as e:
        # Was silently swallowed — falls back to built-in defaults with zero
        # indication that photo-flag customizations will never persist (e.g.
        # exe installed to a protected directory like Program Files).
        print(f"[photo_flags] Could not seed {path!r}: {e}. "
              f"Photo-flag customizations will not be saved this run.")


def _load_photo_flag_rules() -> dict:
    """Return {flag_name: frozenset(lowercased terms)} from the user-editable
    photo_flags.json (next to the exe), falling back to the built-in defaults."""
    rules = {k: set(v) for k, v in _DEFAULT_PHOTO_FLAGS.items()}
    path = _photo_flags_path()
    _seed_photo_flags(path)
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        loaded = {k: {str(t).lower() for t in v}
                  for k, v in data.items()
                  if not k.startswith('_') and isinstance(v, list)}
        if loaded:
            rules = loaded
    except (OSError, ValueError):
        pass
    return {k: frozenset(v) for k, v in rules.items()}


def _android_package(ui_path: str) -> str:
    """Return the package name from a data/data/<package>/... path."""
    parts = ui_path.split('/')
    if len(parts) >= 3 and parts[0] == 'data' and parts[1] == 'data':
        return parts[2]
    return ''


def _android_media_parts(ui_path: str) -> tuple[str, str]:
    """Return (volume_label, subfolder) for a data/media/<volume>/[subfolder]/... path."""
    parts = ui_path.split('/')
    if len(parts) < 3:
        return 'Internal Storage', '(root)'
    volume = parts[2]
    volume_label = 'Internal Storage' if volume == '0' else f'SD Card ({volume})'
    subfolder = parts[3] if len(parts) > 3 else '(root)'
    return volume_label, subfolder


# A parse child's errors that say the child could not work (a module missing
# from the build, memory, the file system), not that the archive's data
# could not be parsed: only these are retried in the window's process.
_CHILD_ONLY_ERRORS = ('ImportError', 'ModuleNotFoundError', 'MemoryError', 'OSError',
                      'PermissionError', 'EOFError', 'BrokenPipeError')


class _OpenCancelled(Exception):
    """The open was cancelled: a newer open replaced it (_retire_worker) or
    the window is closing. ZipMetadataWorker.run ends without a tree and
    without saving."""


def _end_process_tree(proc, grace: float = 2.0) -> None:
    """End a child process and every process it started. Terminating only
    the child leaves its worker pool running on its own: a spawned
    ProcessPoolExecutor's workers outlived their terminated owner (checked
    2026-11-28, review of the first open), and they are then no longer
    the app's. The child is paused first, so it cannot start another while
    its processes are listed (psutil); without psutil only the child is
    ended."""
    kids = []
    try:
        import psutil
        p = psutil.Process(proc.pid)
        try:
            p.suspend()
        except Exception:
            pass
        kids = p.children(recursive=True)
    except Exception:
        pass
    for k in kids:
        try:
            k.kill()
        except Exception:
            pass
    try:
        if proc.is_alive():
            proc.kill()
        proc.join(grace)
    except Exception:
        pass
    if kids:
        try:
            import psutil
            psutil.wait_procs(kids, timeout=grace)
        except Exception:
            pass


class ZipMetadataWorker(QThread):
    """Background thread that loads and processes an FFS archive. Steps:
      1. Open the zip
      2. Detect the archive format (Graykey / Cellebrite iOS / Cellebrite Android)
      3. Load the GUID→bundle-ID map from cache or build it from the archive
      4. Build ui_metadata (path → timestamps/size dict) via the format adapter
      5. Build the folder tree hierarchy
      6. Identify UUID app-container folders with missing plist metadata
      7. Compute folder sizes (from cache if available, otherwise calculated)
      8. Emit metadata_ready so the UI tree can appear immediately
      9. Persist GUID map and folder sizes to the SQLite case database
    The parse itself is ffs_metadata.parse_archive_metadata (child process,
    or this thread if the child cannot run); the header scan runs from
    Process Case, not here.
    """
    status_update        = Signal(str)    # message
    # All `object`, never `dict`: PySide6 turns a `dict` signal argument
    # into a QVariantMap, deep-copying ui_metadata (830k entries on
    # IOS17) to C++ on emit and back on delivery. Measured in the frozen
    # exe with py-spy: ~8 s on this thread holding the GIL, then ~10 s on
    # the GUI thread (the reopen's two longest freezes). `object` hands over
    # the same Python objects, so every emit site below must stop using
    # (or pass a copy of) anything it still reads after emitting.
    metadata_ready       = Signal(object, object, object, object, object, object, object, object, object)  # ui_metadata, folder_map, guid_to_bundle, zip_names, adapter, missing_plist_paths, folder_sizes, zip_ui_paths, metadata_only_folders
    # (result dict | None, is_new): ios_system_check's result for this case
    # (None = not iOS / not checkable); is_new when it was made this open.
    system_check_ready   = Signal(object, bool)
    system_check_finished = Signal()    # the check thread ended (with or without a result)
    # the zip at this path is not the one the case was made from
    # (zip_cd_cache.matches_archive): the message to show; the open ends
    archive_mismatch     = Signal(str)

    def __init__(self, zip_path: str, case_dir: str | None = None):
        super().__init__()
        self.zip_path = zip_path
        self.case_dir = case_dir

    def _stop_if_cancelled(self) -> None:
        if self.isInterruptionRequested():
            raise _OpenCancelled()

    def _build_zip_index(self) -> None:
        """Build the zip index in a child process when the case has none
        (or an older one), saying so; everything after only opens it. If
        the child cannot run, the first open_index builds it here as
        before."""
        import zip_cd_cache
        import zip_index
        path = zip_index.index_path(self.zip_path, self.case_dir)
        try:
            if zip_index.is_current(path, require_offsets=True) and os.path.getmtime(path) >= os.path.getmtime(
                    zip_cd_cache.cache_path(self.zip_path, self.case_dir)):
                return
        except OSError:
            pass
        self.status_update.emit("Indexing the archive's file list (once per case; "
                                "on a big extraction this takes a minute)…")
        try:
            import multiprocessing as mp
            # Not a daemon: the child reads the directory on worker
            # processes of its own (zip_index.parse_directory), which a
            # daemon process may not start. It is stopped on cancel below
            # and ends by itself within seconds otherwise.
            proc = mp.get_context('spawn').Process(
                target=zip_cd_cache.build_index_child,
                args=(self.zip_path, self.case_dir, _EMBEDDED_MEDIA_PROCESSES), daemon=False)
            proc.start()
            while proc.is_alive():
                proc.join(0.2)
                if self.isInterruptionRequested():
                    # with the workers it started; the open stops here (the
                    # caller tells an early parse child to stop)
                    _end_process_tree(proc)
                    raise _OpenCancelled()
            if proc.exitcode != 0:
                # The index write is atomic, so nothing half-written is
                # left; the first open_index builds it here instead. Said,
                # not silent.
                msg = (f"The archive index child process ended with code {proc.exitcode}; "
                       "indexing in this process instead…")
                startup_log.message('warning', msg)
                self.status_update.emit(msg)
        except _OpenCancelled:
            raise
        except Exception as exc:
            self.status_update.emit(f"Indexing in this process instead ({exc})…")

    def _update_case_names(self) -> None:
        """Bring a case made by an older version up to the file-name rule
        (ASSUMPTIONS.md A-80; case_names.py). Once per case; before the
        saved folder tree is used, since that tree holds the old names."""
        import case_names
        import zip_cd_cache
        try:
            summary = case_names.migrate(
                self.zip_path, self.case_dir,
                lambda: zip_cd_cache.open_index(self.zip_path, self.case_dir))
        except Exception as exc:
            self.status_update.emit(f"Warning: could not update this case's file names: {exc}")
            return
        if summary:
            n = sum(summary["paths_changed"].values())
            self.status_update.emit(
                f"Updated {len(summary['names']):,} file names from an older version "
                f"({n:,} stored paths; see the run log). Rebuilding the folder tree…")

    def _start_system_check(self) -> None:
        """_run_system_check on its own thread, beside the parse instead of
        before it: on a first open the parse waited ~4 s for it (synthetic
        iPhone, 2026-11-18), and its result is not used by the parse. Says
        system_check_finished when it ends; Process Case on a new case waits
        for that, so the notice still comes first."""
        def _run():
            try:
                self._run_system_check()
            finally:
                try:
                    self.system_check_finished.emit()
                except RuntimeError:
                    pass          # this load's worker is gone (a newer load)
        threading.Thread(target=_run, name='ffs-systemcheck', daemon=True).start()

    def _run_system_check(self) -> None:
        """Signs of jailbreaking or sideloading, and how much of the iOS
        system partition (not included, A-82) this extraction holds
        (ios_system_check.py, A-83). Once per case: a stored result is
        handed over as it is. Needs the case's zip index, so it runs once
        the .zcd exists."""
        import ios_system_check
        if getattr(self, '_system_check_done', False):
            return
        self._system_check_done = True
        try:
            with closing(_open_results_db(self.case_dir)) as db:
                stored = ios_system_check.load(db)
            if stored is not None:
                self.system_check_ready.emit(stored, False)
                return
            # In a child process (ios_system_check.run_for_case), which saves
            # the result; this thread only waits for it.
            try:
                import multiprocessing as mp
                proc = mp.get_context('spawn').Process(
                    target=ios_system_check.run_for_case,
                    args=(self.zip_path, self.case_dir), daemon=True)
                proc.start()
                while proc.is_alive():
                    proc.join(0.2)
                    if self.isInterruptionRequested():
                        proc.terminate()
                        return
                ran = proc.exitcode == 0
            except Exception:
                ran = False
            if ran:
                with closing(_open_results_db(self.case_dir)) as db:
                    stored = ios_system_check.load(db)
                self.system_check_ready.emit(stored, stored is not None)
                return
            # No child: the same body here (slower for the window, same result)
            result = ios_system_check.run_and_save(self.zip_path, self.case_dir)
            self.system_check_ready.emit(result, result is not None)
        except Exception as exc:
            self.status_update.emit(f"Warning: the iOS system check could not run: {exc}")

    def _set_ui_extras(self, ui_metadata: dict, folder_map: dict,
                       folder_counts: dict | None = None, adapter=None) -> None:
        """Work on_metadata_ready needs that is too slow for the GUI thread,
        done here before metadata_ready is emitted (read back there from
        self.worker._ui_extras, the same hand-over as _local_extra_delta).
        In the frozen exe on IOS17 these cost ~0.7 s of frozen window:
        a scan of every entry for the metadata columns, and a second read
        of the 23 MB folder_data blob for the folder counts."""
        if folder_counts is None:
            folder_counts = {}
            if self.case_dir:
                try:
                    with closing(_open_cache_db(self.case_dir)) as db:
                        folder_counts, _ = load_folder_data(db)
                except Exception:
                    folder_counts = {}
        fresh_counts = False
        if len(folder_counts) < len(folder_map):
            # first open (or a re-parse): counted here, not on the GUI thread
            folder_counts = _folder_file_counts(folder_map, dict(folder_counts))
            fresh_counts = True
        self._ui_extras = {
            'file_counts':       folder_counts,
            'file_counts_fresh': fresh_counts,
            'meta_col_keys':     _meta_col_keys_for(ui_metadata),
            'android_user_data': _android_user_data_for(folder_map),
        }
        if self.case_dir:
            # Read here, applied by on_metadata_ready (0.27 + 0.1 s of
            # frozen window on IOS17 when read there).
            _recover_nested_records(self.case_dir, ui_metadata, self.zip_path, adapter)
            self._ui_extras['nested_archives'] = _read_nested_archives(self.case_dir)
            self._ui_extras['embedded_media'] = _read_embedded_media(self.case_dir)
            # and what injecting them adds, worked out here too, so the
            # window only applies it (B-93, B-98: ~2 s of frozen window)
            try:
                nested = _nested_inject_plan(self._ui_extras['nested_archives'], ui_metadata)
                self._ui_extras['nested_plan'] = nested
                read = self._ui_extras['embedded_media']
                if read is not None and read[0] and not _embedded_names_outdated(read[0]):
                    nested_meta = nested['meta'] if nested else {}

                    def meta_of(p):
                        m = nested_meta.get(p)
                        return m if m is not None else ui_metadata.get(p)
                    self._ui_extras['embedded_plan'] = _embedded_inject_plan(
                        read[0], read[1], meta_of, ui_metadata)
            except Exception:
                self._ui_extras.pop('nested_plan', None)
                self._ui_extras.pop('embedded_plan', None)

    def _try_load_from_snapshot(self, first_load: bool = False) -> bool:
        """Fast re-open: restore the previous load's full result from casecache.db.

        Skips the .zcd parse, format detection, metadata read (msgpack /
        extra fields), folder-tree build, and metadata-only scan.  Returns
        True if the snapshot was emitted, False to fall back to a full load.

        first_load only changes the status wording: right after the child
        process parsed the archive, "from local cache" reads as if the parse
        was thrown away.
        """
        # No garbage-collection passes while the snapshot's millions of
        # objects are made: each full pass walked all of them with the GIL
        # held (30-80 ms window stalls on IOS17, 2026-11-03). Switched back
        # on by on_metadata_ready right after gc.freeze() has moved them out
        # of later passes, or by _on_load_worker_finished / start_loading if
        # that never runs; here on any failure.
        gc.disable()
        if not self._try_load_from_snapshot_body(first_load):
            gc.enable()
            return False
        return True

    def _try_load_from_snapshot_body(self, first_load: bool) -> bool:
        try:
            with closing(_open_cache_db(self.case_dir)) as db:
                # Cheap existence/version probe first, so the status message
                # only appears once we know the snapshot will actually be used
                # (and before the heavy reads it describes, not after).
                blob = open_blob(db, _SNAPSHOT_KEY, _SNAPSHOT_VERSION)
                if blob is None:
                    return False
                with closing(blob):
                    folder_counts, folder_sizes = load_folder_data(db)
                    guid_to_bundle  = load_guid_bundle_map(db)
                    if not folder_sizes:
                        return False   # sizes are required downstream — full load
                    self.status_update.emit(
                        "Loading parsed metadata…" if first_load
                        else "Loading archive metadata from local cache…")
                    # Streamed, chunked deserialize: the blob feeds the
                    # unpacker directly (no second in-memory copy of a
                    # hundreds-of-MB snapshot), and the GIL is yielded
                    # between chunks so the GUI keeps animating.
                    snap = unpack_snapshot(blob, yield_cb=lambda: time.sleep(0),
                                           case_dir=self.case_dir)
            fmt, user_pfx, sys_pfx, old_layout = snap['adapter']
            ffs_adapter = FfsAdapter(fmt, user_pfx, sys_pfx, bool(old_layout))
            self._local_extra_delta = snap['delta']
            step = lambda: time.sleep(0)
            zip_names = frozenset_in_steps(snap['zip_names'], step)
            zui = snap['zip_ui_paths']
            if zui is None or isinstance(zui, (set, frozenset, _ft_ZipPaths)):
                zip_ui_paths = zui      # the file table's in-zip bits: no set made
            else:
                zip_ui_paths = frozenset_in_steps(zui, step)
            ui_metadata = snap['ui_metadata']
            folder_map  = snap['folder_map']
            metadata_only_folders = set(snap['metadata_only'])
        except Exception:
            # Still "no snapshot" (the archive is parsed again), but said:
            # a bad snapshot looked like a first open.
            import traceback
            startup_log.message('warning', "the case snapshot could not be read; "
                                f"parsing the archive again:\n{traceback.format_exc()}")
            return False

        # The saved map is the first parse's (plists + LaunchServices);
        # it is not repaired on later opens (ffs-notes review, B-76).
        missing_plist_paths = _find_missing_plists(folder_map, ffs_adapter, guid_to_bundle)
        self._set_ui_extras(ui_metadata, folder_map, folder_counts, adapter=ffs_adapter)
        # worked out when the snapshot was packed (None in an older snapshot)
        # (a set made here, in chunks: made on the window it took 57 ms of
        # frozen window at case open on 2.5 million entries)
        known = snap.get('empty_folders')
        self._ui_extras['empty_folders'] = (None if known is None
                                            else off_window.set_chunked(known))
        ldb = snap.get('leveldb_dirs')
        if ldb is None:
            # a snapshot from before they were kept (v0.50.47): worked out
            # here on the worker, not by the GUI thread at Process Case
            from ffs_metadata import _leveldb_dirs
            ldb = _leveldb_dirs(folder_map)
        self._ui_extras['leveldb_dirs'] = ldb
        self.metadata_ready.emit(
            ui_metadata, folder_map, guid_to_bundle, zip_names,
            ffs_adapter, missing_plist_paths, folder_sizes, zip_ui_paths,
            metadata_only_folders)
        return True

    def _run_parse_offloaded(self) -> bool:
        """Parse the archive and emit metadata_ready.

        Tries a child process first — true parallelism, GUI stays responsive.
        The child persists its result to casecache.db, so on success we simply
        load it back through the tested snapshot fast-path.  If the subprocess
        is unavailable for any reason, we compute in this thread instead
        (correct, just less responsive).  Returns True if metadata was emitted,
        False if parsing failed entirely (the error is on the status line;
        the open ends there).
        """
        self._parse_child_error = None
        if self._parse_in_subprocess():
            if self._try_load_from_snapshot(first_load=True):
                return True
            # Child reported done but the snapshot is unusable — fall through
            # to an in-thread parse rather than leaving the user with nothing.
        elif self._parse_child_error:
            last = self._parse_child_error.strip().splitlines()[-1]
            if not last.startswith(_CHILD_ONLY_ERRORS):
                # The parse itself failed on this archive: the same code on
                # the same data here would fail the same way, after minutes
                # of pure Python beside the window (8 s freezes on 2.9
                # million entries, 2026-12-05). Retried here only when the
                # child itself could not work (_CHILD_ONLY_ERRORS), could
                # not start, or died without a word.
                self.status_update.emit(f"Metadata parse error: {last}")
                return False
            self.status_update.emit("Parser process failed — retrying in-process.")

        self.status_update.emit("Parsing archive metadata…")
        try:
            result = parse_archive_metadata(
                self.zip_path, self.case_dir,
                status_cb=self.status_update.emit)
        except Exception as exc:
            self.status_update.emit(f"Metadata parse error: {exc}")
            return False
        try:
            self._emit_and_persist_result(result)
        except Exception as exc:
            self.status_update.emit(f"Metadata parse error: {exc}")
            return False
        return True

    def _spawn_parse_child(self, early: bool = False):
        """Start the parse child: (process, its message end, the end to tell
        it the index is ready, or None). *early*: started beside the index
        build; it unpacks the extraction's metadata meanwhile and waits for
        'go' (ffs_metadata._parse_child; owner request 2026-11-28). None if
        it cannot start."""
        try:
            # Cover the spawn gap: in a frozen exe, starting the child means
            # relaunching the executable (bootloader + interpreter + imports),
            # which can take seconds with no message of its own.
            self.status_update.emit("Starting parser process…")
            import multiprocessing as mp
            ctx = mp.get_context('spawn')
            recv_conn, send_conn = ctx.Pipe(duplex=False)
            ready_recv = ready_send = None
            if early:
                ready_recv, ready_send = ctx.Pipe(duplex=False)
            proc = ctx.Process(
                target=_ffs_parse_child,
                args=(send_conn, self.zip_path, self.case_dir, ready_recv),
                daemon=True,
            )
            proc.start()
            send_conn.close()   # parent only receives
            if ready_recv is not None:
                ready_recv.close()
            return proc, recv_conn, ready_send
        except Exception as exc:
            self.status_update.emit(f"Could not start parser process: {exc}")
            return None

    def _release_early_parse(self, go: bool) -> None:
        """Tell the early parse child to go on (the index is ready) or stop."""
        early = getattr(self, '_early_parse', None)
        if early is None or early[2] is None:
            return
        try:
            early[2].send('go' if go else 'stop')
            early[2].close()
        except Exception:
            pass
        self._early_parse = (early[0], early[1], None)
        if not go:
            self._early_parse = None
            try:
                early[0].join(timeout=2)
                if early[0].is_alive():
                    _end_process_tree(early[0])
                early[1].close()
            except Exception:
                pass

    def _parse_in_subprocess(self) -> bool:
        """Run the parse in a child process which persists to casecache.db.
        Returns True if it finished successfully, False on any failure (so the
        caller can fall back to an in-process parse)."""
        started = getattr(self, '_early_parse', None)
        self._early_parse = None
        if started is None:
            started = self._spawn_parse_child()
            if started is None:
                return False
        proc, recv_conn, _ready = started

        done = cancelled = False
        try:
            while True:
                if self.isInterruptionRequested():
                    cancelled = True     # a newer open, or the window closing
                    break
                if not recv_conn.poll(0.2):
                    if not proc.is_alive():
                        break       # died without reporting
                    continue
                try:
                    msg = recv_conn.recv()
                except EOFError:
                    break
                tag = msg[0]
                if tag == 'status':
                    self.status_update.emit(msg[1])
                elif tag == 'done':
                    done = True
                    break
                elif tag == 'error':
                    self._parse_child_error = str(msg[1])
                    print(f"[ffs parse subprocess]\n{msg[1]}")
                    # also in the log file: the console is not there in a
                    # frozen build, and this was invisible (2026-11-17)
                    try:
                        startup_log.message('error', f"first-open parse process failed:\n{msg[1]}")
                    except Exception:
                        pass
                    break
        finally:
            recv_conn.close()
            if done:
                # still counting the header-scan tiers (ffs_metadata
                # _parse_child): not waited for here; the tier count waits
                _PARSE_TAILS[self.case_dir] = proc
            elif cancelled:
                _end_process_tree(proc)
            else:
                proc.join(timeout=10)
                if proc.is_alive():
                    _end_process_tree(proc)
        if cancelled:
            # not False: that would start the parse again in this thread
            raise _OpenCancelled()
        return done

    def _emit_and_persist_result(self, result: dict):
        """Emit metadata_ready from an in-thread parse result, then persist the
        snapshot / guid map / folder sizes to the case DB."""
        fmt, user_pfx, sys_pfx, old_layout = result['adapter_args']
        ffs_adapter = FfsAdapter(fmt, user_pfx, sys_pfx, bool(old_layout))
        self._local_extra_delta = result['delta']
        zip_names    = frozenset(result['zip_names'])
        zip_ui_paths = result['zip_ui_paths']
        ui_metadata  = result['ui_metadata']
        folder_map   = result['folder_map']
        guid_to_bundle = result['guid_to_bundle']
        folder_sizes   = result['folder_sizes']
        missing_plist_paths = _find_missing_plists(
            folder_map, ffs_adapter, guid_to_bundle)

        # Emit first — the UI tree appears immediately; DB writes follow.
        # persist_result still reads guid_to_bundle/folder_sizes after this
        # emit (the snapshot itself is already packed), so the GUI gets its
        # own shallow copies of those two (str/int values only).
        self._set_ui_extras(ui_metadata, folder_map, adapter=ffs_adapter)
        self.metadata_ready.emit(
            ui_metadata, folder_map, dict(guid_to_bundle), zip_names,
            ffs_adapter, missing_plist_paths, dict(folder_sizes), zip_ui_paths,
            set(result['metadata_only']))
        try:
            persist_result(self.case_dir, result)
        except Exception as exc:
            # said, never swallowed: an unsaved snapshot means every later
            # open of this case parses the archive again
            import traceback
            try:
                startup_log.message('error', "saving the case snapshot failed (the next open "
                                    f"will parse the archive again):\n{traceback.format_exc()}")
            except Exception:
                pass
            self.status_update.emit(f"Could not save the case snapshot ({type(exc).__name__}: {exc}); "
                                    "the next open will parse the archive again.")

    def run(self):
        try:
            self.status_update.emit("Opening Archive...")
            self._local_extra_delta: int | None = None

            if self.case_dir:
                try:
                    check_cache_schema(self.case_dir)
                except OldSchemaError:
                    self.status_update.emit(
                        "Old casecache.db detected — rebuilding cache database…")
                    try:
                        os.remove(os.path.join(self.case_dir, 'casecache.db'))
                    except OSError:
                        pass
                try:
                    check_results_schema(self.case_dir)
                except OldSchemaError as e:
                    self.status_update.emit(
                        f"Warning: {e}")

            # Before anything of the case is used: is the zip at this path
            # still the one the case was made from? (owner review
            # 2026-11-28: a re-export saved under the same name opened as
            # the old case.) Compared by content, not by date modified;
            # about 128 KiB of reads, nothing written.
            if (self.case_dir and _cd_cache_valid(self.zip_path, self.case_dir)
                    and _cd_matches_archive(self.zip_path, self.case_dir) is False):
                msg = ("The archive at this path is not the one this case folder was made "
                       f"from:\n\n{self.zip_path}\n\nIts file list differs from the copy saved in "
                       f"the case folder ({self.case_dir}). Nothing was opened. Open it with a "
                       "new case folder, or put the original archive back at this path.")
                try:
                    startup_log.message('error', 'archive mismatch on open: ' + msg.replace('\n', ' '))
                except Exception:
                    pass
                self.status_update.emit("Error: the archive does not match this case folder; "
                                        "nothing was opened.")
                self.archive_mismatch.emit(msg)
                return

            if self.case_dir and _cd_cache_valid(self.zip_path, self.case_dir):
                self._build_zip_index()
                self._update_case_names()
                self._start_system_check()
            self._stop_if_cancelled()

            # Fast path: a previous load of this archive left a snapshot in the
            # cache DB — re-emit it and skip all archive I/O and derivations.
            if self.case_dir and self._try_load_from_snapshot():
                return

            # ── Open the archive ──────────────────────────────────────────────
            if self.case_dir:
                # Ensure local .zcd exists — copy on first open, always use local copy
                if not _cd_cache_valid(self.zip_path, self.case_dir):
                    self.status_update.emit(
                        "Copying central directory to case folder (first open — may be slow on network)…")
                    _t0 = time.monotonic()
                    _saved = _cd_cache_save(
                        self.zip_path, self.case_dir,
                        progress_cb=lambda done, total: self.status_update.emit(
                            f"Copying central directory… {done / max(total, 1):.0%}"),
                    )
                    if not _saved:
                        raise RuntimeError(
                            "Failed to read the archive's central directory — "
                            "the zip file may be corrupted or truncated.")
                    _elapsed = time.monotonic() - _t0
                    self.status_update.emit(
                        f"Central directory copied to case folder in {_elapsed:.1f}s.")
                    # The parse starts now, beside the index build: it reads
                    # the extraction's own metadata (one C unpack, 0.7 s on
                    # IOS17, 3.3 s on 2.19 million entries) while the index
                    # is built, and goes on once the index and the case
                    # names are done (2026-11-28).
                    self._early_parse = self._spawn_parse_child(early=True)
                    try:
                        self._build_zip_index()
                        self._update_case_names()
                        self._stop_if_cancelled()
                    except BaseException:
                        self._release_early_parse(False)
                        raise
                    self._release_early_parse(True)
                    self._start_system_check()
                self._stop_if_cancelled()

                # The one parse, parse_archive_metadata: in a child process
                # (its own interpreter, so the window stays responsive), or in
                # this thread if the child cannot run. If both fail, the error
                # is already on the status line and the open ends here: there
                # is no second, older parse (ffs-notes case-creation review,
                # 2026-11-26).
                self._run_parse_offloaded()
                return
            # No case folder: unreachable from the UI (start_loading returns
            # before building this worker without one).
            raise RuntimeError("ZipMetadataWorker requires a case_dir")
        except _OpenCancelled:
            # nothing shown, nothing saved: the parse child and the index
            # build were ended with the processes they started
            early, self._early_parse = getattr(self, '_early_parse', None), None
            if early is not None:          # told to go just before the cancel
                _end_process_tree(early[0])
            self.status_update.emit("Open cancelled.")
        except Exception as e:
            self.status_update.emit(f"Error: {str(e)}")



_FILTER_CHUNK = 8000   # rows processed per frame during incremental filter

_HEADER_TOOLTIPS: dict[str, str] = {
    'Created': 'btime — file birth time (when first created)',
    'Changed': 'ctime — last metadata change (permissions, ownership, or content write)',
    'Modified': 'mtime — last content write',
    'Taken':         'Photos.sqlite — when the photo was taken (ZDATECREATED; from EXIF, not a filesystem date)',
    'Added':         'Photos.sqlite — when the photo was added to this device\'s library (ZADDEDDATE); a large gap from Taken means it was received/imported, not captured here',
    'Original Name': 'Photos.sqlite — filename before any rename by the Photos library',
    'Album':         'Photos.sqlite — album(s) containing this asset',
    'Flags':         'Triage categories derived from Labels (Weapon, Document, Vehicle…) plus Minor (face) from the face-age estimate. A review aid for prioritising images — NOT detection; Apple does not classify drugs or abuse material. Edit photo_flags.json (next to the app) to customise.',
    'Labels':        'psi.sqlite — Apple\'s scene/object classification (e.g. Dog, Beach, Receipt)',
    'Origin':        'Photos.sqlite ZIMPORTEDBY — how the photo entered this library, naming the source: Back/Front Camera = captured on this device; an app name (WhatsApp, Instagram…), AirDrop, Messages, Safari or Screenshot = arrived another way',
    'Camera':        'Photos.sqlite — EXIF camera make and model; a model differing from the device suggests an imported/received photo',
    'Place':         'Photos.sqlite — reverse-geocoded location recorded by Apple',
    'GPS':           'Photos.sqlite — latitude, longitude (blank if no GPS data)',
    'Faces':         'Photos.sqlite — number of faces Apple detected in the image',
    'Face Ages':     'Photos.sqlite — Apple\'s age estimate per detected face (e.g. Adult ×2, Child)',
    'Status':        'Photos.sqlite — Favorite, Hidden and/or Recently Deleted (in trash, not yet purged) state',
}


def _sorted_chunked(items: list) -> list:
    """sorted(items), for a background thread (off_window.sorted_chunked:
    one sort of 475,000 paths held Python's lock, freezing the window)."""
    return off_window.sorted_chunked(items)


def _sorted_rows_and_lists(all_rows: list, rows: list, steps, flags: dict):
    """_sorted_rows, plus FileTableModel's flagged-rows state
    ([flagged file paths, file count] of the visible rows) and visible
    path list in the new order, all on the background thread."""
    new_all, new_rows = _sorted_rows(all_rows, rows, steps)
    files = [r for r in new_rows if r[2] < 0]
    flag_state = [[r[1] for r in files if flags.get(r[1])], len(files)]
    return new_all, new_rows, flag_state, [r[1] for r in new_rows]


def _sorted_rows(all_rows: list, rows: list, steps) -> tuple[list, list]:
    """(all_rows, rows) sorted by *steps* [(key, descending)], least
    significant first, each stable: the same order list.sort gives. Run on
    a background thread (FileTableModel._start_sort): the keys are made in
    Python, and the sort is off_window.sorted_chunked, so Python's lock is
    never held for long (one list.sort of
    1.56 million rows holds it the whole time). *rows* (the visible ones,
    a subsequence of *all_rows* in the same order) come out in the new
    order of all_rows."""
    order = list(range(len(all_rows)))
    for key, rev in steps:
        keys = [key(all_rows[i]) for i in order]
        merged = off_window.sorted_chunked(range(len(keys)), key=keys.__getitem__, reverse=rev)
        order = [order[j] for j in merged]
    new_all = [all_rows[i] for i in order]
    if len(rows) == len(all_rows):
        return new_all, list(new_all)
    visible = {id(r) for r in rows}
    return new_all, [r for r in new_all if id(r) in visible]


class FileTableModel(QAbstractTableModel):
    """Lightweight table model backed by a plain Python list.
    Dramatically faster than QStandardItemModel for large row counts:
    no per-cell QStandardItem allocation, sort() runs as a native
    Python list sort, and filtering is incremental (chunked per frame)
    so the visible row count decreases live while filtering runs."""

    filter_progress = Signal(int, int)   # (visible, total)
    filter_done     = Signal(int, int)   # (visible, total)
    # (ui_path, is_folder, checked) — the new far-left tickbox column's own
    # checkbox toggle, added 2026-09-26 (see the class-level _checked_paths
    # docstring below); FastZipBrowser._on_file_row_check_toggled is the
    # one connected slot, in _set_file_model.
    check_toggled   = Signal(str, bool, bool)
    sort_busy       = Signal(bool)       # a background sort started / ended

    _GREY_COLOR        = QColor(Qt.GlobalColor.darkGray)
    _BOLD_FONT         = QFont("Arial", weight=QFont.Weight.ExtraBold)
    _BOLD_ITALIC_FONT  = QFont("Arial", weight=QFont.Weight.ExtraBold, italic=True)

    # Research-status styling callbacks (ui_path -> QColor|None / str|None),
    # injected by _set_file_model so every model construction site gets them.
    _research_fg  = None
    _research_tip = None
    # A nested archive's DOS-only time (nested_archive.MDATE_LOCAL): local,
    # zone unknown. Shown orange with a tooltip, sorted after real times.
    _local_time_tip = None
    _LOCAL_TIME_COLOR = QColor('#e07b00')

    # {ui_path: ["#rrggbb", ...]} for the Name column's own background
    # tint — every group color a file belongs to, in group-id order
    # (db_utils.load_bookmark_colors_multi), injected by _set_file_model
    # the same way as the research callbacks above. Added 2026-09-26,
    # direct request: "can the filename cell for the bookmarked file in
    # backgroud be the colour of the bookmark[?] so when you look at the
    # files in the folder you can see the bookmark against the other
    # files" — the right-click "Select Bookmarked Files" action (see that
    # method's own docstring) selects a bookmark's CONTAINING folder(s),
    # not the individual files, so browsing into one of those folders
    # shows the bookmarked file mixed in with every other real file
    # there; this is what lets it still stand out. A single-color list
    # renders as a plain tint; 2+ colors render as hard-edged equal
    # bands (see the BackgroundRole branch below) — added 2026-10-07,
    # direct report after a file bookmarked into two groups silently
    # only showed its EARLIEST group's color, making the other
    # membership invisible at a glance.
    _bookmark_colors: dict = {}

    def __init__(self, headers, parent=None):
        super().__init__(parent)
        self._headers  = list(headers)
        self._all_rows = []   # all rows, never modified by filtering
        self._rows     = []   # currently visible (filtered) rows
        # Bumped whenever _rows changes (rows added, filtered, sorted), so a
        # list worked out from the visible rows (cached()) is reused until
        # then: on 2.19 million rows the Media Browser's tab-switch check
        # took 10 s every switch (2026-11-21).
        self._rows_version = 0
        self._derived: dict = {}
        self._sort_gen = 0           # the newest sort (_start_sort)
        # A per-row flag (the Media Browser's "is this media"), worked out as
        # rows are added, so a tab switch only reads it (set_row_flagger).
        self._row_flagger = None
        self._row_flags_key = None
        self._row_flags: dict = {}
        # The visible flagged paths and file count, kept as rows are added or
        # filtered in (_note_visible_added); None after a sort or a new flag
        # key, worked out again on the next read (flagged_rows).
        self._flag_state = None
        # The visible rows' paths in order, kept the same way, for
        # row_of_path: building it on the first lookup took 2 s on 1.56
        # million rows (2026-11-21). None after a sort.
        self._path_list = []
        # Columns (index into _headers, 'Name' never) with no real value in
        # any row added so far — kept up to date per batch in
        # append_rows_batch, the only way rows enter _all_rows, so
        # FastZipBrowser._empty_columns needn't rescan every row at the end.
        self._no_data_cols = {i for i, h in enumerate(self._headers) if h != 'Name'}
        self._files_col = self._headers.index('Files') if 'Files' in self._headers else -1
        self._size_col  = self._headers.index('Size (Bytes)') if 'Size (Bytes)' in self._headers else -1
        self._filter_gen = 0  # bump to cancel an in-flight filter
        self._sort_col: int = -1
        self._sort_order: Qt.SortOrder = Qt.SortOrder.AscendingOrder
        self._show_files   = True
        self._show_folders = True
        # {ui_path} currently ticked in the new far-left tickbox column —
        # added 2026-09-26, direct request: "is it possible that the
        # folder[s] are shown in the selected view because a single file
        # is selected[?] lets have a column at the far left that is a
        # tick box so a single file can be selected." Deliberately a
        # SYNTHETIC column (columnCount() = len(_headers) + 1, real
        # headers shifted +1) rather than a real entry in self._headers —
        # keeps it permanently pinned at the far left, unhideable and
        # unhidden-from the Columns dialog, with no special-case exclusion
        # logic needed in every column-management method. Pushed here by
        # FastZipBrowser._refresh_file_checked_paths (set_checked_paths)
        # any time self._checked_folders/_checked_files changes, and once
        # on every model swap — this set is display-only, never the
        # authoritative selection state itself.
        self._checked_paths: set = set()
        # Folder rows rendered half-ticked — added 2026-10-02 alongside
        # the folder-checkbox 2/3-click cycle (_advance_folder_tick_state)
        # so a folder whose own direct files are checked, but the folder
        # itself isn't, shows PartiallyChecked here too — matching the
        # tree's own pre-existing half-tick, not just a binary
        # checked/unchecked this table rendered before. Display-only,
        # same as _checked_paths — mirrors FastZipBrowser._partial_folders.
        self._partial_paths: set = set()
        # Fallback for a FILE row that was never individually added to
        # _checked_paths, but whose containing folder (at ANY depth
        # above it) is fully checked — added 2026-10-02, alongside
        # per-file exclusion (_exclude_from_full_ancestor): without
        # this, browsing into a fully-ticked folder showed every one of
        # its own files as Unchecked, even though they genuinely ARE
        # part of the selection — leaving nothing visibly "checked" to
        # click in order to exclude one specifically. A plain callable
        # (FastZipBrowser._ancestor_checked_state), not a precomputed
        # set — scoped naturally to whatever's actually rendered,
        # rather than walking the whole archive up front.
        self._ancestor_check_fn = None

    def set_checked_paths(self, paths, partial=(), ancestor_check_fn=None) -> None:
        """Update which rows render their far-left checkbox as ticked
        (or half-ticked) and repaint that column. Both are display-only
        state — the real selection lives in FastZipBrowser.
        _checked_folders/_checked_files/_partial_folders; this only
        controls what CheckStateRole returns. *partial* only ever
        matters for a FOLDER row (a file can't be half of itself).
        *ancestor_check_fn* is the fallback described on
        self._ancestor_check_fn's own docstring above."""
        self._checked_paths = set(paths)
        self._partial_paths = set(partial)
        self._ancestor_check_fn = ancestor_check_fn
        if self._rows:
            top = self.index(0, 0)
            bottom = self.index(len(self._rows) - 1, 0)
            self.dataChanged.emit(top, bottom, [Qt.ItemDataRole.CheckStateRole])

    # ── required overrides ──────────────────────────────────────────────────

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()):
        # +1 for the synthetic far-left tickbox column — see _checked_paths.
        return 0 if parent.isValid() else len(self._headers) + 1

    def flags(self, index: QModelIndex | QPersistentModelIndex):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0:
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        row = self._rows[index.row()]
        col = index.column()
        # UserRole/UserRole+1 are column-independent by design (many call
        # sites read them via .index(row, 0) regardless of which column is
        # actually visible/checked) — resolved before the col==0 branch so
        # the new checkbox column doesn't break any of them.
        if role == Qt.ItemDataRole.UserRole:
            return row[1]
        if role == Qt.ItemDataRole.UserRole + 1:
            return row[2]
        if col == 0:
            if role == Qt.ItemDataRole.CheckStateRole:
                if row[1] in self._checked_paths:
                    return Qt.CheckState.Checked
                if row[1] in self._partial_paths:
                    return Qt.CheckState.PartiallyChecked
                if self._ancestor_check_fn is not None:
                    return self._ancestor_check_fn(row[1])
                return Qt.CheckState.Unchecked
            return None
        real_col = col - 1
        if role == Qt.ItemDataRole.DisplayRole:
            cols = row[0]
            return cols[real_col] if real_col < len(cols) else None
        if role == Qt.ItemDataRole.ForegroundRole:
            cols = row[0]
            if real_col < len(cols) and isinstance(cols[real_col], str) \
                    and cols[real_col].endswith(nested_archive.MDATE_LOCAL):
                return self._LOCAL_TIME_COLOR
            if self._research_fg is not None:
                c = self._research_fg(row[1])
                if c is not None:
                    return c
            return self._GREY_COLOR if row[4] else None
        if role == Qt.ItemDataRole.BackgroundRole and real_col == 0 and self._bookmark_colors:
            colors = self._bookmark_colors.get(row[1])
            if not colors:
                return None
            # Only the plain single-color case is handled here — a flat
            # QColor paints correctly through the normal BackgroundRole
            # path. 2+ colors are handled entirely by
            # BookmarkSplitColorDelegate (installed on this column)
            # instead — see that class's own docstring for why a delegate
            # was used rather than a QLinearGradient brush returned from
            # here.
            if len(colors) == 1:
                # Translucent, not the group's own full-saturation color —
                # same "tint, don't paint over" convention this project's
                # own sqlite_viewer.py WAL-diff/segb_viewer.py deleted-
                # record highlighting already use, so filenames stay
                # readable in both light and dark mode regardless of
                # which bookmark color a group happens to use.
                c = QColor(colors[0])
                c.setAlpha(70)
                return c
            return None
        if role == Qt.ItemDataRole.ToolTipRole:
            cols = row[0]
            if (self._local_time_tip is not None and real_col < len(cols)
                    and isinstance(cols[real_col], str)
                    and cols[real_col].endswith(nested_archive.MDATE_LOCAL)):
                return self._local_time_tip(row[1])
            return self._research_tip(row[1]) if self._research_tip else None
        if role == Qt.ItemDataRole.FontRole:
            if row[3]:
                return self._BOLD_ITALIC_FONT if (len(row) > 5 and row[5]) else self._BOLD_FONT
            return None
        return None

    def setData(self, index: QModelIndex | QPersistentModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if (not index.isValid() or role != Qt.ItemDataRole.CheckStateRole
                or index.column() != 0 or index.row() >= len(self._rows)):
            return False
        row = self._rows[index.row()]
        try:
            state = Qt.CheckState(value)
        except (TypeError, ValueError):
            state = value
        checked = state == Qt.CheckState.Checked
        if checked:
            self._checked_paths.add(row[1])
        else:
            self._checked_paths.discard(row[1])
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        self.check_toggled.emit(row[1], row[2] >= 0, checked)
        return True

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if orientation != Qt.Orientation.Horizontal:
            return None
        if section == 0:
            if role == Qt.ItemDataRole.ToolTipRole:
                return 'Tick to select this file (or folder) for "Selected only"'
            return None
        real_section = section - 1
        if 0 <= real_section < len(self._headers):
            if role == Qt.ItemDataRole.DisplayRole:
                return self._headers[real_section]
            if role == Qt.ItemDataRole.ToolTipRole:
                # Modified/Changed can carry a " (handset: ...)"-style
                # suffix when a non-UTC timestamp-display mode is active —
                # strip it so the lookup still matches the bare key.
                header = self._headers[real_section].split(' (', 1)[0]
                return _HEADER_TOOLTIPS.get(header)
        return None

    # ── bulk mutation ────────────────────────────────────────────────────────

    def append_rows_batch(self, rows):
        """Append rows to _all_rows; only add to _rows those passing the type filter."""
        if not rows:
            return
        if self._no_data_cols:
            cells = [r[0] for r in rows]
            for i in list(self._no_data_cols):
                if not _NO_DATA_VALUES.issuperset(map(str, map(itemgetter(i), cells))):
                    self._no_data_cols.discard(i)
        self._all_rows.extend(rows)
        if self._row_flagger is not None:
            flag, flags = self._row_flagger, self._row_flags
            for r in rows:
                flags[r[1]] = flag(r)
        visible = [r for r in rows if (self._show_folders if r[2] >= 0 else self._show_files)]
        if visible:
            first = len(self._rows)
            last  = first + len(visible) - 1
            self.beginInsertRows(QModelIndex(), first, last)
            self._rows.extend(visible)
            self._rows_version += 1
            self._note_visible_added(visible)
            self.endInsertRows()

    def _note_visible_added(self, rows) -> None:
        if self._path_list is not None:
            self._path_list.extend(r[1] for r in rows)
        st = self._flag_state
        if st is not None:
            flags = self._row_flags
            files = [r for r in rows if r[2] < 0]
            st[0].extend(r[1] for r in files if flags.get(r[1]))
            st[1] += len(files)

    def cached(self, name: str, key, compute):
        """compute() over the visible rows, reused while they and *key*
        are unchanged (see _rows_version)."""
        hit = self._derived.get(name)
        if hit is not None and hit[0] == (self._rows_version, key):
            return hit[1]
        value = compute()
        self._derived[name] = ((self._rows_version, key), value)
        return value

    def set_row_flagger(self, flag, key) -> None:
        """flag(row) -> bool for every row, worked out as rows are added
        (append_rows_batch) and here for rows already in; a new *key* (what
        the flag depends on changed) works them all out again."""
        if key != self._row_flags_key or self._row_flagger is None:
            self._row_flags = {r[1]: flag(r) for r in self._all_rows}
            self._row_flags_key = key
            # from the rows already visible (none, or one folder's, when a
            # model is installed); kept up to date as rows come in after
            flags = self._row_flags
            files = [r for r in self._rows if r[2] < 0]
            self._flag_state = [[r[1] for r in files if flags.get(r[1])], len(files)]
        self._row_flagger = flag

    def flagged_rows(self) -> tuple[tuple, int]:
        """(paths of the visible flagged rows in order, number of visible
        files): only reads the flags, so a sort or filter costs one pass of
        lookups, not a check of every file."""
        flags = self._row_flags
        if self._flag_state is None:
            files = [r for r in self._rows if r[2] < 0]
            self._flag_state = [[r[1] for r in files if flags.get(r[1])], len(files)]
        st = self._flag_state
        return self.cached('flagged', self._row_flags_key, lambda: (tuple(st[0]), st[1]))

    def row_of_path(self, ui_path: str) -> int:
        """The visible row of *ui_path*, or -1: one C-level search of the
        visible paths (kept per version), not a Python loop through the
        model's data() calls row by row."""
        if self._path_list is None:
            self._path_list = [r[1] for r in self._rows]
        paths = self._path_list
        try:
            return paths.index(ui_path)
        except ValueError:
            return -1

    # ── filtering ────────────────────────────────────────────────────────────

    def _filter_predicate(self, text, col=-1, text_cols=None,
                          date_col=-1, date_from='', date_to='',
                          type_col=-1, types=None,
                          extra_date_filters=None, extra_text_filters=None):
        """(row_ok(row) -> bool, trivial) for set_filter's arguments (see
        there); trivial when only the files/folders choice applies. Shared
        by FileTableModel.set_filter and LazySelectionModel.set_filter, so
        both keep exactly the same rows."""
        needle = text.casefold()
        ncols  = self.columnCount()
        if text_cols is not None:
            check_cols = [c for c in text_cols if c < ncols]
        else:
            check_cols = list(range(ncols)) if col < 0 else [col]
        show_files   = self._show_files
        show_folders = self._show_folders

        def _row_ok(r):
            is_folder = r[2] >= 0  # fc == -1 for files, >= 0 for folders
            if not (show_folders if is_folder else show_files):
                return False
            cols = r[0]
            if date_col >= 0:
                v = cols[date_col] if date_col < len(cols) else ''
                if not v or not (date_from <= v[:10] <= date_to):
                    return False
            if types is not None:
                tv = cols[type_col] if 0 <= type_col < len(cols) else ''
                if (tv or '') not in types:
                    return False
            if needle:
                if not any(needle in cols[c].casefold()
                           for c in check_cols if c < len(cols) and cols[c]):
                    return False
            if extra_date_filters:
                for ef in extra_date_filters:
                    c = ef['col']
                    v = cols[c] if c < len(cols) else ''
                    if not v or not (ef['from'] <= v[:10] <= ef['to']):
                        return False
            if extra_text_filters:
                for tf in extra_text_filters:
                    if not any(c < len(cols) and cols[c]
                               and file_browser_presets.match_text(cols[c], tf['mode'], tf['values'])
                               for c in tf['cols']):
                        return False
            return True
        trivial = (not needle and date_col < 0 and types is None
                   and not extra_date_filters and not extra_text_filters)
        return _row_ok, trivial

    def set_filter(self, text, col=-1, text_cols=None,
                   date_col=-1, date_from='', date_to='',
                   type_col=-1, types=None,
                   extra_date_filters=None, extra_text_filters=None):
        """Start an incremental filter. Clears visible rows immediately, then
        adds matching rows in chunks so the UI count updates live.

        text/text_cols — substring match across the given columns (all if None
                         and col < 0, the single column if col >= 0).
        date_col/from/to — keep rows whose 'YYYY-MM-DD …' cell date is within
                           [date_from, date_to] (inclusive, 'YYYY-MM-DD').
        type_col/types — keep rows whose type cell is in the *types* set
                         (None = no type filtering).

        extra_date_filters/extra_text_filters — added 2026-10-11 for the
        File Browser's preset dropdown (see app/file_browser_presets.py),
        which can need several independent date ranges and/or several
        independent column criteria ANDed together, something the single
        date_col/text_cols pair above (designed for the plain filter bar,
        which only ever has ONE of each) can't express. Each is a list:
          extra_date_filters: [{'col': int, 'from': 'YYYY-MM-DD', 'to': 'YYYY-MM-DD'}, ...]
          extra_text_filters: [{'cols': [int, ...], 'mode': 'contains'|'ends_with'|'equals',
                                'values': [str, ...]}, ...]
        — every list entry is ANDed with the others and with the plain
        text/date_col/type_col checks above; within one text entry,
        'values' is OR'd (see file_browser_presets.match_text) and so are
        the columns in 'cols'. Plain filter-bar callers never pass these
        (default None), so existing behavior is unchanged."""
        self._filter_gen += 1
        my_gen = self._filter_gen
        _row_ok, trivial = self._filter_predicate(
            text, col, text_cols, date_col, date_from, date_to, type_col, types,
            extra_date_filters, extra_text_filters)
        total  = len(self._all_rows)

        # Clear visible rows immediately
        self.beginResetModel()
        self._rows = []
        self._rows_version += 1
        self._path_list = []
        if self._flag_state is not None:
            self._flag_state = [[], 0]
        self.endResetModel()

        if trivial:
            visible = [r for r in self._all_rows if _row_ok(r)]
            if visible:
                # beginInsertRows(0, -1) is an invalid range per Qt docs —
                # only call it when there's at least one row to insert.
                self.beginInsertRows(QModelIndex(), 0, len(visible) - 1)
                self._rows = visible
                self._rows_version += 1
                self._note_visible_added(visible)
                self.endInsertRows()
            else:
                self._rows = visible
                self._rows_version += 1
            self.filter_done.emit(len(visible), total)
            return

        source = self._all_rows
        idx = [0]

        def _chunk():
            if self._filter_gen != my_gen:
                return  # superseded
            end = min(idx[0] + _FILTER_CHUNK, total)
            matched = [r for r in source[idx[0]:end] if _row_ok(r)]
            if matched:
                first = len(self._rows)
                last  = first + len(matched) - 1
                self.beginInsertRows(QModelIndex(), first, last)
                self._rows.extend(matched)
                self._rows_version += 1
                self._note_visible_added(matched)
                self.endInsertRows()
            idx[0] = end
            self.filter_progress.emit(len(self._rows), total)
            if idx[0] < total:
                QTimer.singleShot(0, _chunk)
            else:
                self.filter_done.emit(len(self._rows), total)

        QTimer.singleShot(0, _chunk)

    def distinct_values(self, header: str) -> list[str]:
        """Sorted distinct cell values for the given header across all rows."""
        try:
            col = self._headers.index(header)
        except ValueError:
            return []
        seen = {r[0][col] for r in self._all_rows
                if col < len(r[0]) and r[0][col]}
        return sorted(seen)

    def set_type_filter(self, show_files: bool, show_folders: bool, **filter_args):
        self._show_files   = show_files
        self._show_folders = show_folders
        self.set_filter(**filter_args)

    # ── sorting ──────────────────────────────────────────────────────────────

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        """Sort both _all_rows and _rows so sort survives re-filtering.
        column is the real QTableView/model column (checkbox column 0
        included) — shifted back down to _headers/cols space below."""
        if column == 0:
            return  # the tickbox column isn't sortable
        real_column = column - 1
        self._sort_col = column
        self._sort_order = order
        reverse = (order == Qt.SortOrder.DescendingOrder)
        self._start_sort([(self._sort_key_for_column(real_column), reverse)])

    def _sort_key_for_column(self, real_column):
        """A sort key callable for one real _headers-space column index
        (no checkbox-column offset) — shared by sort() (view-column
        space, offset applied by its own caller) and sort_multi() below."""
        if real_column == self._files_col:
            return itemgetter(2)   # C-level accessor — faster than a lambda on large row lists
        if real_column == self._size_col:
            return lambda r: int(r[0][real_column].replace(',', '')) if real_column < len(r[0]) and r[0][real_column] else 0
        local = nested_archive.MDATE_LOCAL.lower()

        def key(r):
            v = r[0][real_column].lower() if real_column < len(r[0]) and r[0][real_column] else ''
            # A local, zone-unknown time can't be ordered against UTC times:
            # its own group, after them, in its own written order.
            return '\uffff' + v if v.endswith(local) else v
        return key

    def sort_multi(self, levels: list) -> None:
        """Excel-style multi-level sort for the File Browser's preset
        dropdown (app/file_browser_presets.py) — *levels* is
        [(real_column, descending), ...] in priority order, first =
        primary key. Unlike sort(), *real_column* is a plain index into
        self._headers with NO checkbox-column offset, since callers only
        ever have header names (preset JSON), never a view column.

        list.sort() is Python's own stable sort — sorting once per
        level, from LEAST to MOST significant, means each pass's
        relative row order survives untouched among rows the next (more
        senior) pass treats as equal, which is exactly a real composite
        sort with an independent ascending/descending per level, without
        needing a single combined tuple key (which couldn't give each
        level its own direction anyway when some are numeric-descending
        and others string-ascending)."""
        if not levels:
            return
        self._sort_col = -1   # no single header arrow applies to a multi-sort
        self._start_sort([(self._sort_key_for_column(real_column), descending)
                          for real_column, descending in reversed(levels)])

    # Below this many rows a sort is done at once, as it always was.
    _BACKGROUND_SORT_MIN = 20000

    def _start_sort(self, steps) -> None:
        """Sort _all_rows and _rows by *steps* [(key, descending)], least
        significant first, each a stable sort (the same order as
        list.sort). A big table is sorted on a background thread
        (_sorted_rows) and the order swapped in when it is ready, the old
        order staying on show meanwhile: on the window thread, sorting
        1.56 million rows held it for seconds (2026-11-21). If the rows
        change meanwhile (rows added, filtered), it sorts again."""
        self._sort_gen += 1
        gen = self._sort_gen
        if len(self._all_rows) < self._BACKGROUND_SORT_MIN:
            self.layoutAboutToBeChanged.emit()
            for key, rev in steps:
                self._all_rows.sort(key=key, reverse=rev)
                self._rows.sort(key=key, reverse=rev)
            self._sorted_applied()
            return
        version = self._rows_version
        flags = self._row_flags
        fut = _BG_POOL.submit(_sorted_rows_and_lists, list(self._all_rows), list(self._rows),
                              steps, flags)
        self.sort_busy.emit(True)

        def poll():
            if gen != self._sort_gen:
                return                      # a newer sort superseded this one
            if not fut.done():
                QTimer.singleShot(30, poll)
                return
            if self._rows_version != version:
                self._start_sort(steps)     # rows changed while it sorted
                return
            try:
                new_all, new_rows, flag_state, path_list = fut.result()
            except Exception:
                self.sort_busy.emit(False)
                return
            self.layoutAboutToBeChanged.emit()
            self._all_rows, self._rows = new_all, new_rows
            self._sorted_applied()
            # the media flags and the path list in the new order, made with
            # the sort: worked out again on the window thread, the first
            # Media Browser switch after sorting 1.56 million rows held it
            # 2.18 s (2026-11-21). Kept only if the flags are unchanged.
            if self._row_flags is flags:
                self._flag_state = flag_state
            self._path_list = path_list
            self.sort_busy.emit(False)
        QTimer.singleShot(30, poll)

    def _sorted_applied(self) -> None:
        self._rows_version += 1
        self._flag_state = None
        self._path_list = None
        self.layoutChanged.emit()


class _LazyRows:
    """Rows for a list of row numbers, each built when read
    (LazySelectionModel): len() and the order are the numbers', so a count
    or a loop over every row still covers the whole selection."""
    __slots__ = ('ids', 'row')

    def __init__(self, ids, row):
        self.ids, self.row = ids, row

    def __len__(self):
        return len(self.ids)

    def __bool__(self):
        return bool(self.ids)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self.row(j) for j in self.ids[i]]
        return self.row(self.ids[i])

    def __iter__(self):
        return map(self.row, self.ids)


class _PathCells:
    """A row's cells as LazySelectionModel._cheap_row gives them: a column
    with a path function (_path_cols) is worked out from the path, any
    other one from the built row (built then, and kept). Read by
    _filter_predicate and the sort keys like a list of cells."""
    __slots__ = ('model', 'i', 'path')

    def __init__(self, model, i, path):
        self.model, self.i, self.path = model, i, path

    def __len__(self):
        return len(self.model._headers)

    def __getitem__(self, c):
        fn = self.model._path_cols.get(c)
        if fn is not None:
            return fn(self.path)
        return self.model._row(self.i)[0][c]


class _PathsOf:
    """The paths of a list of row numbers, in order (FileTableModel's
    _path_list, for row_of_path), without a second list of strings."""
    __slots__ = ('ids', 'paths')

    def __init__(self, ids, paths):
        self.ids, self.paths = ids, paths

    def __len__(self):
        return len(self.ids)

    def __iter__(self):
        return map(self.paths.__getitem__, self.ids)

    def __getitem__(self, i):
        return self.paths[self.ids[i]]

    def index(self, path):
        # paths are unique: its number, then where that number is shown
        return self.ids.index(self.paths.index(path))


def _run_in_slices(steps, alive, done) -> None:
    """Run the generator *steps* on the window thread, about one frame
    (FRAME_BUDGET_SECS) per event-loop turn, then done(its return value).
    Stops silently once alive() is False. On the window thread, not a
    worker thread: a Python thread doing row work made each of the
    window's many re-entries into Python (every cell drawn, every timer)
    wait up to 5 ms for Python's lock, 2.5 s pauses on 1.25 million rows
    (prototype, 2026-11-28)."""
    def turn():
        if not alive():
            return
        deadline = time.monotonic() + FRAME_BUDGET_SECS
        try:
            while time.monotonic() < deadline:
                next(steps)
        except StopIteration as stop:
            # in a turn of its own: not on top of this turn's frame of work
            value = stop.value
            QTimer.singleShot(0, lambda: done(value) if alive() else None)
            return
        QTimer.singleShot(0, turn)
    QTimer.singleShot(0, turn)


_SLICE = 2048         # items between yields of a sliced job


def _sorted_in_slices(items, chunk: int = 20000, piece: int = 8192):
    """Generator returning sorted(items) (the same order as list.sort), a
    slice at a time for _run_in_slices: chunks sorted, then merged a piece
    at a time, with a yield after each, so no one call sorts the whole
    list on the window thread."""
    items = items if isinstance(items, list) else list(items)
    chunks = []
    for lo in range(0, len(items), chunk):
        chunks.append(sorted(items[lo:lo + chunk]))
        yield
    if len(chunks) <= 1:
        return chunks[0] if chunks else []
    out, it = [], heapq.merge(*chunks)
    while True:
        part = list(islice(it, piece))
        if not part:
            return out
        out.extend(part)
        yield


def _sorted_order_in_slices(rows, steps, progress=None):
    """Generator returning the positions of *rows* in the order
    _sorted_rows(rows, rows, steps) gives (stable; keys made in Python,
    chunks sorted, merged by heapq.merge), yielding between small pieces.
    progress(done, total), if given, is called now and then while the
    keys are made, the slow part (B-80: a sort of 1.56 million rows ran
    15 s or more with nothing on screen saying so)."""
    n = len(rows)
    order = range(n)
    builds_rows = isinstance(rows, _LazyRows)
    total = n * len(steps)
    for step_no, (key, rev) in enumerate(steps):
        keys = []
        for lo in range(0, n, _SLICE // 4):
            keys.extend(key(rows[i]) for i in order[lo:lo + _SLICE // 4])
            if (lo // (_SLICE // 4)) % 16 == 15:
                if builds_rows:
                    gc.freeze()
                if progress is not None:
                    progress(step_no * n + lo, total)
            yield
        chunks = []
        for lo in range(0, n, 20000):
            chunks.append(sorted(range(lo, min(lo + 20000, n)), key=keys.__getitem__, reverse=rev))
            yield
        if len(chunks) > 1:
            merged = []
            it = heapq.merge(*chunks, key=keys.__getitem__, reverse=rev)
            while True:
                piece = list(islice(it, 4096))
                if not piece:
                    break
                merged.extend(piece)
                yield
        else:
            merged = chunks[0] if chunks else []
        new = []
        for lo in range(0, n, 8 * _SLICE):
            new.extend(map(order.__getitem__, merged[lo:lo + 8 * _SLICE]))
            yield
        order = new
    return order


class LazySelectionModel(FileTableModel):
    """The File Browser's recursive selection view (2026-11-28; the only
    one since 2026-11-29): holds the selected paths and a list
    of row numbers, not the rows. A row is built
    (FastZipBrowser._build_entry_row, the same as FileTableModel's) when
    it is drawn or read, and kept. Sorting and filtering run in slices
    (_run_in_slices) over every selected path, and only the newest
    request's result is shown; the filtered rows are the ones
    FileTableModel.set_filter keeps (_filter_predicate). The paths are set
    whole (set_paths), after a first page that is their start
    (complete=False)."""

    # a sort or filter is under way: (what, done, total), and its end
    # (B-80: the window shows it, so a long one never looks like an empty
    # result)
    work_progress = Signal(str, int, int)
    work_finished = Signal()
    flags_done = Signal()       # the media flags are in (_start_flags)

    def __init__(self, headers, build_row, is_folder, parent=None, *,
                 path_type=None, path_size=None, path_text=None,
                 path_cols=None, path_count=None):
        super().__init__(headers, parent)
        self._path_text = path_text or {}    # heading -> its cell from the path alone
        # column index -> its cell from the path alone, and the row's file
        # count (-1 for a file): filter, sort and the date range read
        # these (_cheap_row) and build a row only for any other column
        self._path_cols = path_cols or {}
        self._path_count = path_count
        self.working = False
        self._build_row = build_row
        self._is_folder = is_folder
        self._path_type = path_type
        self._path_size = path_size
        self._paths: list = []           # in listing order; a row number indexes it
        self._built: list = []           # row number -> its row, or None
        self._ids: list = []             # every row number, in the current order
        self._vis: list = []             # the shown ones, in the same order
        self._all_rows = _LazyRows(self._ids, self._row)
        self._rows = _LazyRows(self._vis, self._row)
        self._path_list = _PathsOf(self._vis, self._paths)
        self.complete = False
        self._job_gen = 0
        self._sel_gen = 0
        self._sort_steps = None          # the newest sort (least significant first)
        self._sorted_by = None           # the sort _ids is already in
        self._filter_args = None         # the newest filter's set_filter arguments
        self._no_data_cols = set()       # _hide_media_cols
        self._flags = self._dirs = None  # row number -> media flag / is a folder
        self._path_flag = None
        self._flag_gen = 0

    def _row(self, i):
        r = self._built[i]
        if r is None:
            r = self._built[i] = self._build_row(self._paths[i])
        return r

    def _cheap_row(self, i):
        """Row number *i* as a filter or sort key reads it: the built row if
        there is one, else (cells, path, file count) whose cells come from
        the path (_PathCells), building the row only if a column with no
        path function is read. Same values as the built row (F-177)."""
        r = self._built[i]
        if r is not None or not self._path_cols or self._path_count is None:
            return r if r is not None else self._row(i)
        path = self._paths[i]
        return (_PathCells(self, i, path), path, self._path_count(path))

    def _cheap_rows_of(self, ids) -> list:
        if not self._path_cols or self._path_count is None:
            return self._rows_of(ids)
        return list(map(self._cheap_row, ids))

    def _rows_of(self, ids) -> list:
        """The rows of *ids*, in order: one C-level pass over the built
        rows, building only the missing ones."""
        rs = list(map(self._built.__getitem__, ids))
        if None in rs:
            row = self._row
            rs = [r if r is not None else row(i) for i, r in zip(ids, rs)]
        return rs

    # ── the selection ────────────────────────────────────────────────────
    def set_paths(self, paths: list, complete: bool, dirs=None, flags=None, flag_key=None) -> None:
        """*dirs*/*flags*: is-folder and the media flag per path, worked out
        while listing (FastZipBrowser._selection_paths); flags count only
        if made with the current path flagger (*flag_key*)."""
        n_old = len(self._paths)
        if paths[:n_old] != self._paths:          # not a longer list of the same start
            n_old = 0
            self._built = []
        self._built.extend([None] * (len(paths) - n_old))
        self._paths = paths
        self._sel_gen += 1
        self.complete = complete
        ids = range(len(paths))
        self._sorted_by = None
        self._flag_gen = getattr(self, '_flag_gen', 0) + 1
        if flags is not None and dirs is not None and flag_key == getattr(self, '_path_flag_key', None):
            self._flags, self._dirs = flags, dirs
            self._hide_media_cols()
        else:
            self._flags = self._dirs = None
            if complete:
                self._start_flags()
        if (self._sort_steps is None and self._filter_args is None
                and ((self._show_files and self._show_folders) or len(ids) <= _SLICE)):
            self._show(ids, self._type_visible(ids))
            return
        self._ids = ids
        self._schedule()

    def _type_visible(self, ids):
        if self._show_files and self._show_folders:
            return ids          # the lists are never changed in place, only replaced
        isf, sf, sd, paths = self._is_folder, self._show_files, self._show_folders, self._paths
        return [i for i in ids if (sd if isf(paths[i]) else sf)]

    def _install(self, ids, vis) -> None:
        self._ids, self._vis = ids, vis
        self._all_rows = _LazyRows(ids, self._row)
        self._rows = _LazyRows(vis, self._row)
        self._path_list = _PathsOf(vis, self._paths)

    def _show(self, ids, vis) -> None:
        self.beginResetModel()
        self._install(ids, vis)
        self._rows_version += 1
        self._flag_state = None
        self.endResetModel()

    def append_rows_batch(self, rows):
        raise RuntimeError('LazySelectionModel: rows come from set_paths')

    # ── filter and sort: one sliced job, the newest wins ─────────────────
    def set_filter(self, text, col=-1, text_cols=None, date_col=-1, date_from='', date_to='',
                   type_col=-1, types=None, extra_date_filters=None, extra_text_filters=None):
        self._filter_gen += 1
        self._filter_args = (text, col, text_cols, date_col, date_from, date_to, type_col,
                             types, extra_date_filters, extra_text_filters)
        # cleared at once, as FileTableModel.set_filter does: never the old
        # rows under the new filter
        self._show(self._ids, [])
        self._schedule()

    def _start_sort(self, steps) -> None:
        self._sort_gen += 1
        self._sort_steps = steps
        self._schedule()

    def cancel_pending_work(self) -> None:
        self._job_gen += 1
        self._sel_gen += 1
        self._flag_gen += 1
        if self.working:
            self.working = False
            self.work_finished.emit()

    def _schedule(self) -> None:
        self._job_gen += 1
        gen = self._job_gen
        ids = self._ids
        steps = self._sort_steps if self._sort_steps is not self._sorted_by else None
        if self._filter_args is not None:
            row_ok, trivial = self._filter_predicate(*self._filter_args)
        else:
            row_ok, trivial = None, True
        isf, sf, sd, paths = self._is_folder, self._show_files, self._show_folders, self._paths
        rows_of = self._cheap_rows_of
        # a sort key from the path alone, where there is one: no row built
        path_key = None
        if steps and self._sort_col > 0:
            text = self._path_text.get(self._headers[self._sort_col - 1])
            if self._sort_col - 1 == self._size_col:
                path_key = self._path_size
            elif text is not None:
                def path_key(p):
                    return text(p).lower()
        filter_types = None
        if self._path_type is not None and self._filter_args is not None:
            text, _, _, date_col, _, _, type_col, types, extra_dates, extra_text = self._filter_args
            if (not text and date_col < 0 and not extra_dates and not extra_text
                    and types is not None and 0 <= type_col < len(self._headers)
                    and self._headers[type_col] == 'Type'):
                filter_types = types
        if steps:
            self.sort_busy.emit(True)
        self.working = True
        n_ids = len(ids)
        self.work_progress.emit('Sorting' if steps else 'Filtering', 0, n_ids)

        def sort_progress(done, total):
            self.work_progress.emit('Sorting', done, total)

        def job():
            out = ids
            if steps:
                if path_key is not None:
                    order = yield from _sorted_order_in_slices(
                        ids, [(lambda i: path_key(paths[i]), steps[0][1])], sort_progress)
                else:
                    order = yield from _sorted_order_in_slices(
                        _LazyRows(ids, self._cheap_row), steps, sort_progress)
                if row_ok is not None or not (sf and sd):
                    self.work_progress.emit('Filtering', 0, n_ids)
                out = []
                for lo in range(0, len(order), 8 * _SLICE):
                    out.extend(map(ids.__getitem__, order[lo:lo + 8 * _SLICE]))
                    yield
            if trivial:
                if sf and sd:
                    vis = out   # never changed in place, only replaced
                else:
                    vis = []
                    for lo in range(0, len(out), _SLICE):
                        vis.extend(i for i in out[lo:lo + _SLICE] if (sd if isf(paths[i]) else sf))
                        yield
            elif filter_types is not None:
                vis = []
                for lo in range(0, len(out), _SLICE):
                    for i in out[lo:lo + _SLICE]:
                        path = paths[i]
                        folder = isf(path)
                        if (sd if folder else sf) and self._path_type(path, folder) in filter_types:
                            vis.append(i)
                    yield
            else:
                vis = []
                for lo in range(0, len(out), _SLICE):
                    piece = out[lo:lo + _SLICE]
                    vis.extend(compress(piece, map(row_ok, rows_of(piece))))
                    if (lo // _SLICE) % 16 == 15:
                        gc.freeze()     # rows built here: out of later collections
                        self.filter_progress.emit(len(vis), len(out))
                        self.work_progress.emit('Filtering', lo, len(out))
                    yield
            return out, vis

        def done(res):
            out, vis = res
            self.working = False
            if steps:
                self.layoutAboutToBeChanged.emit()
                self._install(out, vis)
                self._sorted_by = steps
                self._sorted_applied()
                self._path_list = _PathsOf(vis, self._paths)
                self.sort_busy.emit(False)
            else:
                self._show(out, vis)
            # only for the whole selection: a filter over the first page
            # said "0 of 2,000 items (filtered)" as if it were the answer
            # (B-80); set_paths(complete=True) runs it again over every path
            if self._filter_args is not None and self.complete:
                self.filter_done.emit(len(vis), len(out))
            self.work_finished.emit()

        _run_in_slices(job(), lambda: gen == self._job_gen, done)

    # ── columns hidden as empty ──────────────────────────────────────────
    def _hide_media_cols(self) -> None:
        """Hide the media-only columns when the list holds no media. Finding
        every empty column built every row after each load: 12.7 s of
        window-thread work and 1.2 GB for 1.56 million files, to hide one
        column (owner, 2026-12-03: check for the file types instead)."""
        self._no_data_cols = (set() if self._flags is None or any(self._flags) else
                              {i for i, h in enumerate(self._headers) if h in _EXIF_HEADERS})

    def set_row_flagger(self, flag, key) -> None:
        # the media flag comes from set_path_flagger (no row built)
        self._row_flagger, self._row_flags_key = flag, key
        self._flag_state = None

    def set_path_flagger(self, flag, key) -> None:
        """flag(path, is_folder) -> the same bool as the row flagger's
        (MediaViewerMixin._install_media_flagger), worked out for every
        path in slices once they are all in (_start_flags)."""
        same = key == getattr(self, '_path_flag_key', None) and self._path_flag is not None
        self._path_flag, self._path_flag_key = flag, key
        if same:
            return      # called before every media read: only a new key works them out again
        self._flags = self._dirs = None
        self._flag_gen = getattr(self, '_flag_gen', 0) + 1
        self._rows_version += 1          # what flagged_rows kept is out of date
        if self.complete:
            self._start_flags()

    def _flags_for(self, lo, hi):
        isf, pf, paths = self._is_folder, self._path_flag, self._paths
        dirs = [isf(p) for p in paths[lo:hi]]
        return list(map(pf, paths[lo:hi], dirs)), dirs

    def _start_flags(self) -> None:
        if getattr(self, '_path_flag', None) is None:
            return
        gen, sel, n = self._flag_gen, self._sel_gen, len(self._paths)

        def job():
            flags, dirs = [], []
            for lo in range(0, n, _SLICE):
                f, d = self._flags_for(lo, min(lo + _SLICE, n))
                flags.extend(f)
                dirs.extend(d)
                yield
            return flags, dirs

        def done(res):
            self._flags, self._dirs = res
            self._hide_media_cols()
            self.flags_done.emit()
        _run_in_slices(job(), lambda: gen == self._flag_gen and sel == self._sel_gen, done)

    def flags_pending(self) -> bool:
        """The media flags of a big list are still being worked out in
        slices: reading flagged_rows() now would do them all at once."""
        return (self._path_flag is not None and self._flags is None
                and len(self._paths) > 10 * _SLICE)

    def flagged_rows(self) -> tuple[tuple, int]:
        """As FileTableModel's: (paths of the shown media files in order,
        number of shown files), kept until the shown rows change."""
        def compute():
            flags, dirs = self._flags, self._dirs
            if flags is None or len(flags) != len(self._paths):
                # asked before the sliced pass is done: the rest now
                # (path checks only, no rows built)
                flags, dirs = self._flags_for(0, len(self._paths)) \
                    if getattr(self, '_path_flag', None) is not None \
                    else ([False] * len(self._paths), [False] * len(self._paths))
                self._flags, self._dirs = flags, dirs
            paths, vis = self._paths, self._vis
            return (tuple(paths[i] for i in vis if flags[i]),
                    len(vis) - sum(map(dirs.__getitem__, vis)))
        return self.cached('flagged', getattr(self, '_path_flag_key', None), compute)

    def distinct_values(self, header: str) -> list[str]:
        try:
            col = self._headers.index(header)
        except ValueError:
            return []
        return sorted({c for r in _LazyRows(self._ids, self._cheap_row)
                       if col < len(r[0]) and (c := r[0][col])})

    def date_range_steps(self, col: int):
        """Generator for _run_in_slices: the (oldest, newest) 'YYYY-MM-DD'
        of column *col* over the shown rows (all rows if none are shown),
        or None; cells from the path where it can (_cheap_row), so a big
        selection builds no rows (B-98: the date filter's autofill built
        every row on the window thread, 15 s)."""
        ids = self._vis or self._ids
        lo = hi = None
        for a in range(0, len(ids), _SLICE):
            for r in map(self._cheap_row, ids[a:a + _SLICE]):
                cells = r[0]
                if col < len(cells):
                    v = cells[col]
                    if v and v[:1].isdigit():
                        d = v[:10]
                        if lo is None or d < lo:
                            lo = d
                        if hi is None or d > hi:
                            hi = d
            yield
        return (lo, hi) if lo is not None else None


class BookmarkSplitColorDelegate(QStyledItemDelegate):
    """Paints the File Browser's Name column background as exact,
    pixel-precise equal-width bands when a file is bookmarked into 2+
    groups — one band per group's own color, hard-edged, left to right
    in group-id order. The single-color case (one group, or no
    bookmark) is left to FileTableModel's own plain BackgroundRole —
    only installed on the Name column; every other column paints
    normally via the superclass.

    Added 2026-10-07 — a first attempt returned a
    QLinearGradient(ObjectBoundingMode) QBrush straight from
    BackgroundRole instead of using a delegate at all. A direct report
    ("colour are not taking up an equal proportion") prompted pixel-
    sampling the real rendered view to check it — that first sampling
    pass itself had a bug (grabbing the whole QTableView, which includes
    its column-header row, while reading coordinates from visualRect(),
    which excludes it — so the sampled y values actually landed in the
    HEADER, not the data row being checked) and wrongly suggested the
    gradient wasn't dividing evenly at all. Once that offset was fixed,
    corrected sampling showed the gradient version actually DID land on
    exact pixel boundaries (131/262 for a 2-color split, 87/174/262 for
    3 colors). Kept this delegate anyway, now confirmed correct the same
    rigorous way (exact boundary pixels, not a visual guess): filling
    each band's own literal QRect is simpler to reason about and doesn't
    depend on how a particular Qt paint pipeline interprets a gradient's
    coordinate mode, which is one less thing to get subtly wrong again."""

    def __init__(self, get_colors, parent=None):
        super().__init__(parent)
        self._get_colors = get_colors   # callable(ui_path) -> list[str] | None

    def paint(self, painter, option, index):
        ui_path = index.data(Qt.ItemDataRole.UserRole)
        colors = self._get_colors(ui_path) if ui_path else None
        if not colors or len(colors) < 2:
            super().paint(painter, option, index)
            return
        self.initStyleOption(option, index)
        rect = option.rect
        n = len(colors)
        painter.save()
        painter.setClipRect(rect)
        for i, color_hex in enumerate(colors):
            c = QColor(color_hex)
            c.setAlpha(70)   # same translucent "tint, don't paint over" convention as the single-color case
            x0 = rect.left() + round(rect.width() * i / n)
            x1 = rect.left() + round(rect.width() * (i + 1) / n)
            painter.fillRect(x0, rect.top(), x1 - x0, rect.height(), c)
        painter.restore()
        # Background bands are already down — the base style must not
        # paint over them. Blank backgroundBrush (not None — initStyleOption
        # already resolved it from BackgroundRole, which is None in the
        # 2+-color case per FileTableModel's own data(), but setting it
        # explicitly here documents the dependency rather than relying on
        # that silently staying true) so only selection highlight/icon/text
        # draw on top.
        option.backgroundBrush = QBrush(Qt.BrushStyle.NoBrush)
        super().paint(painter, option, index)


class MultiColumnFilterProxy(QIdentityProxyModel):
    """Passes the File Browser's model through and hands it sorting and
    filtering, which FileTableModel does itself. A QSortFilterProxyModel
    here checked every row again at each model swap (a third of a click on
    a bookmark group beside busy threads, B-86)."""

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):
        src = self.sourceModel()
        if src is not None:
            src.sort(column, order)

    def sort_multi(self, levels: list) -> None:
        src = self.sourceModel()
        if src is not None:
            assert isinstance(src, FileTableModel)
            src.sort_multi(levels)

    def set_filter(self, *args, **kwargs):
        src = self.sourceModel()
        if src is not None:
            assert isinstance(src, FileTableModel)
            src.set_filter(*args, **kwargs)


class ImportBookmarksWorker(QThread):
    """Runs one "Import Bookmarks…" pass in the background: for every
    spreadsheet row, normalizes the path/hash columns, looks the path up
    in the FFS, re-hashes the FILE'S OWN BYTES from the archive, and only
    bookmarks it when that hash matches the spreadsheet's — the row's own
    hash column is evidence to VERIFY against, never trusted as a label.
    Added 2026-10-07, direct request to import a spreadsheet of known
    hashes+paths (e.g. a ProjectVic CAID differences/export report) and
    bookmark whichever rows genuinely verify against this archive.

    Owns its own independent CachedZipView (never the GUI's shared
    self._zip_handle) — same standing convention every other background
    worker in this file already follows (EmbeddedMediaScanWorker,
    KeywordSearchWorker, ...).

    Group-per-bookmark-value, not a single imported group — direct
    choice when this was scoped: each distinct value from the chosen
    bookmark-value column (or the one fixed value, if that mode was
    picked instead) becomes/reuses its own bookmark group (via
    get_or_create_bookmark_group), so results land organized the same
    way the source spreadsheet already organized them (e.g. a ProjectVic
    STATUS column's distinct values). A row whose value column is blank
    falls back to *default_group_name* rather than being silently
    dropped — a verified hash match is real evidence; a missing label
    shouldn't be the reason it never gets bookmarked.

    REAL BUG fixed 2026-10-10, direct report ("worked great" with a
    combined path+filename column, "did not work" with them separate —
    confirmed against a real Griffeye case-analysis export, whose own
    "File Path" column holds only the containing directory): the
    matching ui_path used to come from filepath_col ALONE — filename_col
    was only ever read for display_name. With filename_col set, the two
    are now joined (spreadsheet_import.combine_filepath_and_filename)
    BEFORE normalization, so the path actually points at the file being
    verified, not its containing folder."""
    progress      = Signal(int, int, str)   # (index, total, current ui_path or '')
    finished_import = Signal(dict)          # summary — see run()'s own tail

    def __init__(self, zip_path: str, case_dir: str, ffs_adapter, rows: list,
                archive_basename: str, hash_col: int, hash_algo: str,
                filepath_col: int, filename_col: int | None,
                bookmark_col: int | None, fixed_bookmark_value: str,
                default_group_name: str, allowed_values: set | None = None,
                strip_parent_folder: bool = False, parent=None):
        super().__init__(parent)
        self._zip_path = zip_path
        self._case_dir = case_dir
        self._adapter = ffs_adapter
        self._rows = rows
        self._archive_basename = archive_basename
        self._hash_col = hash_col
        self._hash_algo = hash_algo
        self._filepath_col = filepath_col
        self._filename_col = filename_col
        self._bookmark_col = bookmark_col
        self._fixed_bookmark_value = fixed_bookmark_value.strip()
        self._default_group_name = default_group_name
        self._strip_parent_folder = strip_parent_folder
        # Restricts which bookmark-column VALUES get imported at all —
        # e.g. only "Evidence - Videos" out of several distinct values
        # present in the column — direct request, 2026-10-07. None (the
        # common case) means no filtering, every verified match gets
        # bookmarked. Only ever set in "From a column" mode — a fixed
        # value has nothing to filter between.
        self._allowed_values = allowed_values

    def run(self):
        import spreadsheet_import as si

        z = _build_cached_zip_view(self._zip_path, self._case_dir)
        if z is None:
            self.finished_import.emit({'error': 'Local .zcd cache not available'})
            return

        total = len(self._rows)
        groups: dict[str, list[tuple[str, str]]] = {}
        n_matched = n_hash_mismatch = n_not_found = n_missing_data = n_group_excluded = 0
        pace = off_window.Pace()

        for i, row in enumerate(self._rows):
            if self.isInterruptionRequested():
                break
            raw_hash = row[self._hash_col] if self._hash_col < len(row) else ''
            raw_path = row[self._filepath_col] if self._filepath_col < len(row) else ''
            expected_hash = si.normalize_hash(raw_hash)
            if not expected_hash or not raw_path.strip():
                n_missing_data += 1
                if pace.due():
                    self.progress.emit(i, total, '')
                continue
            if self._filename_col is not None and self._filename_col < len(row):
                raw_path = si.combine_filepath_and_filename(raw_path, row[self._filename_col])
            ui_path = si.normalize_ffs_path(raw_path, self._archive_basename,
                                            strip_parent_folder=self._strip_parent_folder)
            if pace.due():
                self.progress.emit(i, total, ui_path)
            if not ui_path:
                n_missing_data += 1
                continue
            if self._bookmark_col is not None and self._bookmark_col < len(row) and row[self._bookmark_col].strip():
                bookmark_value = row[self._bookmark_col].strip()
            else:
                bookmark_value = self._fixed_bookmark_value or self._default_group_name
            # Checked BEFORE the archive read/hash below — skipping an
            # excluded row early avoids hashing a (possibly large) file
            # the examiner has already said they don't want bookmarked.
            if self._allowed_values is not None and bookmark_value not in self._allowed_values:
                n_group_excluded += 1
                continue
            # Try the straightforward normalized path first, then any
            # iOS-specific fallback shape (see ios_path_candidates' own
            # docstring — a real tool's raw path can spell out
            # "private/var/mobile/..." literally, which this app's own
            # ui_path convention already collapses to "mobile/...").
            # Whichever candidate actually resolves is what gets
            # bookmarked — ui_path is updated to match, so the saved
            # entry points at the path this app itself recognizes, not
            # whichever guess happened to be tried first.
            data = None
            for candidate in si.ios_path_candidates(ui_path):
                try:
                    physical = self._adapter.resolve(candidate)
                    data = z.open(physical).read()
                except Exception:
                    data = None
                if data is not None:
                    ui_path = candidate
                    break
            if data is None:
                n_not_found += 1
                continue
            actual_hash = si.compute_hash(data, self._hash_algo)
            if actual_hash != expected_hash:
                n_hash_mismatch += 1
                continue
            n_matched += 1
            if self._filename_col is not None and self._filename_col < len(row) and row[self._filename_col].strip():
                display_name = row[self._filename_col].strip()
            else:
                display_name = os.path.basename(ui_path)
            groups.setdefault(bookmark_value, []).append((ui_path, display_name))

        self.progress.emit(total, total, '')

        group_summaries = []
        if groups and self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    for name, entries in groups.items():
                        group_id = get_or_create_bookmark_group(db, name)
                        save_bookmark_entries(db, group_id, entries)
                        group_summaries.append({'name': name, 'count': len(entries)})
            except Exception as e:
                self.finished_import.emit({'error': f'Could not save bookmarks: {e}'})
                return

        self.finished_import.emit({
            'total': total, 'matched': n_matched,
            'hash_mismatch': n_hash_mismatch, 'not_found': n_not_found,
            'missing_data': n_missing_data, 'group_excluded': n_group_excluded,
            'groups': group_summaries,
        })


class ImportBookmarksDialog(QDialog):
    """"Import Bookmarks…" — pick a CSV/XLSX hash list, map its columns
    (hash + algorithm, filepath, optional separate filename, bookmark
    value), preview the mapping against the file's own first few rows,
    then run ImportBookmarksWorker. See that class's own docstring for
    the matching/bookmarking design."""

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import Bookmarks…")
        self.setMinimumWidth(640)
        self._window = window
        self._file_path: str | None = None
        self._headers: list[str] = []
        self._rows: list[list[str]] = []
        self._worker: ImportBookmarksWorker | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        file_row = QHBoxLayout()
        self._file_label = QLabel("No file selected.")
        self._file_label.setWordWrap(True)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse)
        file_row.addWidget(self._file_label, 1)
        file_row.addWidget(browse_btn)
        layout.addLayout(file_row)
        layout.addWidget(note_label(
            "Each row is matched by filepath, then CONFIRMED by re-hashing "
            "that file's own bytes from this archive — only a verified "
            "match is bookmarked. CSV or XLSX only."))

        # Saved column-mapping presets, by spreadsheet "type" (e.g.
        # "Griffeye") — added 2026-10-10, direct request: re-selecting
        # the same columns every time for a tool that always exports the
        # same shape is pure repetition. Stored by COLUMN NAME, not
        # index/position, under QSettings key 'import_bookmarks_presets'
        # (same JSON-in-QSettings convention as folder_column_configs) —
        # see _apply_preset/_save_preset for the full read/write/apply
        # logic, and _browse for the auto-apply-on-load behavior.
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Preset:"))
        self._preset_combo = QComboBox()
        self._preset_combo.addItem("(None)")
        self._preset_combo.currentIndexChanged.connect(self._on_preset_combo_changed)
        preset_row.addWidget(self._preset_combo, 1)
        self._preset_save_btn = QPushButton("Save As Preset…")
        self._preset_save_btn.setEnabled(False)
        self._preset_save_btn.clicked.connect(self._save_preset)
        preset_row.addWidget(self._preset_save_btn)
        self._preset_delete_btn = QPushButton("Delete Preset")
        self._preset_delete_btn.setEnabled(False)
        self._preset_delete_btn.clicked.connect(self._delete_preset)
        preset_row.addWidget(self._preset_delete_btn)
        layout.addLayout(preset_row)
        self._refresh_preset_combo()

        self._mapping_box = QGroupBox("Column Mapping")
        self._mapping_box.setEnabled(False)
        form = QFormLayout(self._mapping_box)

        self._hash_combo = QComboBox()
        form.addRow("Hash column:", self._hash_combo)
        self._hash_type_combo = QComboBox()
        self._hash_type_combo.addItems(list(spreadsheet_import.HASH_ALGORITHMS.keys()))
        form.addRow("Hash type:", self._hash_type_combo)
        self._filepath_combo = QComboBox()
        form.addRow("Filepath column:", self._filepath_combo)
        self._strip_parent_folder_check = QCheckBox("Remove parent folder from Filepath")
        self._strip_parent_folder_check.setToolTip(
            "Some tools (e.g. Griffeye) prefix every path with the folder "
            "the FFS zip itself was sitting in on disk, on top of the "
            "zip's own filename — e.g. \"CaseFolder\\EXTRACTION_FFS.zip\\"
            "data\\...\". Check this to strip that extra leading folder "
            "too. The preview below updates live so you can confirm the "
            "result before running.")
        self._strip_parent_folder_check.toggled.connect(self._update_preview)
        form.addRow("", self._strip_parent_folder_check)

        filename_row = QHBoxLayout()
        self._filename_check = QCheckBox("Filename is its own column:")
        self._filename_check.toggled.connect(self._on_filename_toggled)
        self._filename_combo = QComboBox()
        self._filename_combo.setEnabled(False)
        filename_row.addWidget(self._filename_check)
        filename_row.addWidget(self._filename_combo, 1)
        form.addRow(filename_row)
        form.addRow(note_label(
            "Unchecked: the filename is read from the end of the filepath column."))

        self._bookmark_col_radio = QRadioButton("From a column:")
        self._bookmark_fixed_radio = QRadioButton("One fixed value for every row:")
        self._bookmark_fixed_radio.setChecked(True)
        bm_group = QButtonGroup(self)
        bm_group.addButton(self._bookmark_col_radio)
        bm_group.addButton(self._bookmark_fixed_radio)
        self._bookmark_col_combo = QComboBox()
        self._bookmark_col_combo.setEnabled(False)
        self._bookmark_col_radio.toggled.connect(self._bookmark_col_combo.setEnabled)
        self._bookmark_fixed_edit = QLineEdit("Imported")
        self._bookmark_fixed_radio.toggled.connect(self._bookmark_fixed_edit.setEnabled)
        bm_col_row = QHBoxLayout()
        bm_col_row.addWidget(self._bookmark_col_radio)
        bm_col_row.addWidget(self._bookmark_col_combo, 1)
        bm_fixed_row = QHBoxLayout()
        bm_fixed_row.addWidget(self._bookmark_fixed_radio)
        bm_fixed_row.addWidget(self._bookmark_fixed_edit, 1)
        form.addRow("Bookmark group name:", bm_col_row)
        form.addRow("", bm_fixed_row)
        form.addRow(note_label(
            "Each distinct value becomes (or reuses) its own bookmark group."))

        # Which distinct values (from the bookmark column) to actually
        # import — only meaningful in "From a column" mode, since "One
        # fixed value" only ever has the one value. Added 2026-10-07,
        # direct request: import only specific groups (e.g. only
        # "Evidence - Videos" out of several distinct STATUS/CATEGORY
        # values present in the sheet), not an all-or-nothing run.
        self._group_values_box = QGroupBox("Which values to import")
        self._group_values_box.setEnabled(False)
        gv_layout = QVBoxLayout(self._group_values_box)
        gv_btn_row = QHBoxLayout()
        gv_select_all = QPushButton("Select All")
        gv_select_all.clicked.connect(lambda: self._set_all_group_values_checked(True))
        gv_select_none = QPushButton("Select None")
        gv_select_none.clicked.connect(lambda: self._set_all_group_values_checked(False))
        gv_btn_row.addWidget(gv_select_all)
        gv_btn_row.addWidget(gv_select_none)
        gv_btn_row.addStretch()
        gv_layout.addLayout(gv_btn_row)
        self._group_values_list = QListWidget()
        show_item_checkboxes(self._group_values_list)
        self._group_values_list.setMaximumHeight(120)
        gv_layout.addWidget(self._group_values_list)
        form.addRow(self._group_values_box)

        for combo in (self._hash_combo, self._filepath_combo, self._filename_combo,
                     self._bookmark_col_combo):
            combo.currentIndexChanged.connect(self._update_preview)
        self._bookmark_col_combo.currentIndexChanged.connect(self._refresh_group_values_list)
        self._bookmark_col_radio.toggled.connect(self._refresh_group_values_list)

        layout.addWidget(self._mapping_box)

        layout.addWidget(QLabel("Preview (first 5 rows):"))
        self._preview_table = QTableWidget(0, 4)
        self._preview_table.setHorizontalHeaderLabels(
            ["Hash", "Filepath", "Filename", "Bookmark Group"])
        self._preview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._preview_table.setMaximumHeight(160)
        layout.addWidget(self._preview_table)

        self._progress_label = QLabel("")
        layout.addWidget(self._progress_label)
        self._progress_bar = QProgressBar()
        self._progress_bar.setVisible(False)
        layout.addWidget(self._progress_bar)

        btn_row, self._cancel_btn, self._run_btn = button_row(
            self, ok_text="Run Import", on_ok=self._run_import)
        self._run_btn.setEnabled(False)
        layout.addLayout(btn_row)

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Spreadsheet", "", "Spreadsheets (*.csv *.xlsx)")
        if not path:
            return
        try:
            headers, rows = spreadsheet_import.read_spreadsheet(path)
        except Exception as e:
            QMessageBox.critical(self, "Import Bookmarks", f"Couldn't read this file:\n{e}")
            return
        if not headers or not rows:
            QMessageBox.critical(self, "Import Bookmarks",
                                 "This file has no header row, or no data rows.")
            return
        self._file_path = path
        self._headers = headers
        self._rows = rows
        self._file_label.setText(f"{os.path.basename(path)} — {len(rows):,} rows")
        self._bookmark_fixed_edit.setText(f"Imported — {os.path.basename(path)}")
        for combo in (self._hash_combo, self._filepath_combo, self._filename_combo,
                     self._bookmark_col_combo):
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(headers)
            combo.blockSignals(False)
        self._mapping_box.setEnabled(True)
        self._run_btn.setEnabled(True)
        self._preset_save_btn.setEnabled(True)
        self._refresh_group_values_list()
        self._update_preview()
        # Auto-apply a saved preset when exactly one of them is a clean
        # fit for this file's own headers — e.g. opening another
        # Griffeye export after having saved a "Griffeye" preset once
        # already. More than one fit, or none, leaves column mapping as
        # freshly reset (every combo defaults to its first item) and the
        # preset combo on "(None)", same as before this feature existed
        # — ambiguous auto-selection would be worse than just asking.
        presets = self._load_presets()
        fitting = [name for name, cfg in presets.items() if self._preset_fits_headers(cfg)]
        if len(fitting) == 1:
            idx = self._preset_combo.findText(fitting[0])
            if idx >= 0:
                self._preset_combo.setCurrentIndex(idx)   # triggers _on_preset_combo_changed

    def _on_filename_toggled(self, checked: bool):
        self._filename_combo.setEnabled(checked)
        self._update_preview()

    def _refresh_group_values_list(self):
        """Repopulate the "Which values to import" checklist with every
        distinct, non-blank value currently in the chosen bookmark
        column — only when "From a column" mode is selected; cleared and
        disabled otherwise, since "One fixed value" has nothing to
        choose between. Previously-checked values are preserved across a
        refresh (e.g. switching to a different column and back) by
        name, not position."""
        previously_checked = {
            self._group_values_list.item(i).text()
            for i in range(self._group_values_list.count())
            if self._group_values_list.item(i).checkState() == Qt.CheckState.Checked
        }
        had_any_items = self._group_values_list.count() > 0
        self._group_values_list.clear()
        if not self._bookmark_col_radio.isChecked() or not self._rows:
            self._group_values_box.setEnabled(False)
            return
        self._group_values_box.setEnabled(True)
        bm_i = self._bookmark_col_combo.currentIndex()
        if bm_i < 0:
            return
        values = sorted({row[bm_i].strip() for row in self._rows
                        if bm_i < len(row) and row[bm_i].strip()})
        for value in values:
            item = QListWidgetItem(value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            checked = value in previously_checked if had_any_items else True
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self._group_values_list.addItem(item)

    def _set_all_group_values_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self._group_values_list.count()):
            self._group_values_list.item(i).setCheckState(state)

    # ── Saved presets ────────────────────────────────────────────────

    def _load_presets(self) -> dict:
        s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        raw = s.value('import_bookmarks_presets', '', type=str)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_presets(self, presets: dict) -> None:
        s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        s.setValue('import_bookmarks_presets', json.dumps(presets))

    def _refresh_preset_combo(self) -> None:
        presets = self._load_presets()
        self._preset_combo.blockSignals(True)
        self._preset_combo.clear()
        self._preset_combo.addItem("(None)")
        self._preset_combo.addItems(sorted(presets.keys()))
        self._preset_combo.blockSignals(False)

    def _preset_fits_headers(self, cfg: dict) -> bool:
        """True when every column name this preset needs is actually
        present in self._headers — the test used both for auto-applying
        a preset on file load (_browse) and for deciding whether a
        manually-picked preset can actually be applied at all."""
        required = [cfg.get('hash_col', ''), cfg.get('filepath_col', '')]
        if cfg.get('filename_separate'):
            required.append(cfg.get('filename_col', ''))
        if cfg.get('bookmark_mode') == 'column':
            required.append(cfg.get('bookmark_col', ''))
        return all(name and name in self._headers for name in required)

    def _apply_preset(self, cfg: dict) -> None:
        """Applies a saved preset's column mapping to the current combos
        — BY COLUMN NAME, not index/position, since the whole point is
        reusing a mapping across different files of the same "type"
        whose columns may not be in the same order every export. A
        column name the preset expects but this file doesn't have is
        silently left at whatever that combo already showed — best-
        effort, not an error, since _preset_fits_headers already gates
        whether this gets called at all for the auto-apply path; a
        manually-picked preset that doesn't fully fit still applies
        whatever DOES match rather than refusing outright."""
        def _set_combo_by_name(combo: QComboBox, name: str) -> None:
            idx = combo.findText(name)
            if idx >= 0:
                combo.setCurrentIndex(idx)

        _set_combo_by_name(self._hash_combo, cfg.get('hash_col', ''))
        _set_combo_by_name(self._hash_type_combo, cfg.get('hash_type', ''))
        _set_combo_by_name(self._filepath_combo, cfg.get('filepath_col', ''))
        self._filename_check.setChecked(bool(cfg.get('filename_separate')))
        if cfg.get('filename_separate'):
            _set_combo_by_name(self._filename_combo, cfg.get('filename_col', ''))
        self._strip_parent_folder_check.setChecked(bool(cfg.get('strip_parent_folder')))
        if cfg.get('bookmark_mode') == 'column':
            self._bookmark_col_radio.setChecked(True)
            _set_combo_by_name(self._bookmark_col_combo, cfg.get('bookmark_col', ''))
        else:
            self._bookmark_fixed_radio.setChecked(True)
            if cfg.get('bookmark_fixed'):
                self._bookmark_fixed_edit.setText(cfg['bookmark_fixed'])
        self._refresh_group_values_list()
        self._update_preview()

    def _current_mapping_as_preset_dict(self) -> dict:
        return {
            'hash_col': self._hash_combo.currentText(),
            'hash_type': self._hash_type_combo.currentText(),
            'filepath_col': self._filepath_combo.currentText(),
            'filename_separate': self._filename_check.isChecked(),
            'filename_col': (self._filename_combo.currentText()
                            if self._filename_check.isChecked() else ''),
            'strip_parent_folder': self._strip_parent_folder_check.isChecked(),
            'bookmark_mode': 'column' if self._bookmark_col_radio.isChecked() else 'fixed',
            'bookmark_col': (self._bookmark_col_combo.currentText()
                            if self._bookmark_col_radio.isChecked() else ''),
            'bookmark_fixed': (self._bookmark_fixed_edit.text()
                               if self._bookmark_fixed_radio.isChecked() else ''),
        }

    def _on_preset_combo_changed(self, index: int) -> None:
        name = self._preset_combo.currentText()
        self._preset_delete_btn.setEnabled(index > 0)
        if index <= 0 or not self._headers:
            return
        presets = self._load_presets()
        cfg = presets.get(name)
        if cfg is not None:
            self._apply_preset(cfg)

    def _save_preset(self) -> None:
        if not self._headers:
            return
        name, ok = QInputDialog.getText(
            self, "Save As Preset", "Preset name (e.g. the tool that exported this sheet):")
        name = name.strip()
        if not ok or not name:
            return
        presets = self._load_presets()
        presets[name] = self._current_mapping_as_preset_dict()
        self._save_presets(presets)
        self._refresh_preset_combo()
        idx = self._preset_combo.findText(name)
        if idx >= 0:
            self._preset_combo.blockSignals(True)
            self._preset_combo.setCurrentIndex(idx)
            self._preset_combo.blockSignals(False)
            self._preset_delete_btn.setEnabled(True)

    def _delete_preset(self) -> None:
        name = self._preset_combo.currentText()
        if self._preset_combo.currentIndex() <= 0:
            return
        if QMessageBox.question(
                self, "Delete Preset", f'Delete the saved preset "{name}"?'
                ) != QMessageBox.StandardButton.Yes:
            return
        presets = self._load_presets()
        presets.pop(name, None)
        self._save_presets(presets)
        self._refresh_preset_combo()

    def _update_preview(self):
        if not self._rows:
            return
        archive_basename = os.path.basename(self._window.zip_path) if self._window.zip_path else ''
        hash_i = self._hash_combo.currentIndex()
        path_i = self._filepath_combo.currentIndex()
        name_i = self._filename_combo.currentIndex() if self._filename_check.isChecked() else -1
        bm_i = self._bookmark_col_combo.currentIndex() if self._bookmark_col_radio.isChecked() else -1
        strip_parent = self._strip_parent_folder_check.isChecked()
        preview_rows = self._rows[:5]
        self._preview_table.setRowCount(len(preview_rows))
        for r, row in enumerate(preview_rows):
            h = spreadsheet_import.normalize_hash(row[hash_i]) if 0 <= hash_i < len(row) else ''
            raw_path = row[path_i] if 0 <= path_i < len(row) else ''
            if name_i >= 0 and name_i < len(row):
                raw_path = spreadsheet_import.combine_filepath_and_filename(raw_path, row[name_i])
            ui_path = (spreadsheet_import.normalize_ffs_path(
                raw_path, archive_basename, strip_parent_folder=strip_parent)
                if raw_path else '')
            if name_i >= 0 and name_i < len(row) and row[name_i].strip():
                fname = row[name_i].strip()
            else:
                fname = os.path.basename(ui_path) if ui_path else ''
            if bm_i >= 0 and bm_i < len(row) and row[bm_i].strip():
                bm = row[bm_i].strip()
            else:
                bm = self._bookmark_fixed_edit.text().strip()
            for col, text in enumerate((h, ui_path, fname, bm)):
                self._preview_table.setItem(r, col, QTableWidgetItem(text))

    def _run_import(self):
        if not self._window.zip_path:
            QMessageBox.critical(self, "Import Bookmarks", "No archive is loaded.")
            return
        hash_i = self._hash_combo.currentIndex()
        path_i = self._filepath_combo.currentIndex()
        name_i = self._filename_combo.currentIndex() if self._filename_check.isChecked() else None
        bm_i = self._bookmark_col_combo.currentIndex() if self._bookmark_col_radio.isChecked() else None
        hash_algo = spreadsheet_import.HASH_ALGORITHMS[self._hash_type_combo.currentText()]
        archive_basename = os.path.basename(self._window.zip_path)
        default_group_name = self._bookmark_fixed_edit.text().strip() or "Imported"

        # Only filter by the checklist when the examiner has actually
        # narrowed it down (unchecked at least one value) — if every
        # listed value is still checked (the untouched default), import
        # everything unfiltered, same as before this feature existed.
        # Otherwise a row whose bookmark-column cell is BLANK (which
        # falls back to default_group_name, a name that can never appear
        # in this checklist) would start silently getting skipped the
        # moment the sheet has any blank cells at all, even though the
        # examiner never asked to narrow anything down.
        allowed_values = None
        if bm_i is not None and self._group_values_list.count() > 0:
            checked = {self._group_values_list.item(i).text()
                      for i in range(self._group_values_list.count())
                      if self._group_values_list.item(i).checkState() == Qt.CheckState.Checked}
            if len(checked) < self._group_values_list.count():
                allowed_values = checked

        self._mapping_box.setEnabled(False)
        self._run_btn.setEnabled(False)
        self._cancel_btn.setText("Cancel")
        self._progress_bar.setVisible(True)
        self._progress_bar.setRange(0, len(self._rows))

        self._worker = ImportBookmarksWorker(
            self._window.zip_path, self._window._case_dir, self._window._adapter,
            self._rows, archive_basename, hash_i, hash_algo, path_i, name_i,
            bm_i, self._bookmark_fixed_edit.text() if bm_i is None else '',
            default_group_name, allowed_values,
            self._strip_parent_folder_check.isChecked(), parent=self)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_import.connect(self._on_finished)
        self._cancel_btn.clicked.disconnect()
        self._cancel_btn.clicked.connect(self._worker.requestInterruption)
        self._worker.start()

    def _on_progress(self, i: int, total: int, ui_path: str):
        self._progress_bar.setValue(i)
        self._progress_label.setText(f"Checking {i:,} of {total:,} — {ui_path}")

    def _on_finished(self, summary: dict):
        self._progress_bar.setValue(self._progress_bar.maximum())
        if 'error' in summary:
            QMessageBox.critical(self, "Import Bookmarks", summary['error'])
            self.reject()
            return
        lines = [
            f"Bookmarked: {summary['matched']:,}",
            f"Hash didn't match: {summary['hash_mismatch']:,}",
            f"Not found in this archive: {summary['not_found']:,}",
            f"Blank hash/path cell: {summary['missing_data']:,}",
        ]
        if summary.get('group_excluded'):
            lines.append(f"Skipped (group not selected): {summary['group_excluded']:,}")
        if summary['groups']:
            lines.append("")
            lines.append("Groups:")
            for g in summary['groups']:
                lines.append(f"  {g['name']} — {g['count']:,}")
        QMessageBox.information(self, "Import Bookmarks Complete", "\n".join(lines))
        self._window._refresh_bookmark_panel()
        self.accept()

    def reject(self):
        if self._worker is not None and self._worker.isRunning():
            self._worker.requestInterruption()
            self._worker.wait()
        super().reject()


class ExportProgressDialog(QDialog):
    cancel_requested = Signal()

    def __init__(self, dest_dir: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Exporting Files")
        self.setMinimumWidth(540)
        self.setWindowFlags(
            self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint
        )
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self._running = True

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 16, 16, 16)

        dest_label = QLabel(f"<b>Destination:</b> {dest_dir}")
        dest_label.setWordWrap(True)
        layout.addWidget(dest_label)

        self._count_label = QLabel("Preparing export…")
        layout.addWidget(self._count_label)

        self._bar = QProgressBar()
        self._bar.setRange(0, 0)   # indeterminate until file_count arrives
        layout.addWidget(self._bar)

        self._status_label = QLabel()
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)

        btn_row, self._cancel_btn, self._ok_btn = button_row(self, on_cancel=self._on_cancel)
        self._ok_btn.setVisible(False)   # shown only once the export finishes
        layout.addLayout(btn_row)

    # --- slots wired to ExtractorWorker signals ---

    def on_file_count(self, total: int):
        self._count_label.setText(f"Exporting {total:,} files…")
        self._bar.setRange(0, total)

    def on_progress(self, current: int, total: int):
        self._bar.setValue(current)
        self._count_label.setText(f"Exporting {current:,} of {total:,} files…")

    def on_status(self, msg: str):
        self._status_label.setText(msg)

    def on_finished(self, success: bool, message: str, _dest: str):
        self._running = False
        self._bar.setRange(0, max(self._bar.maximum(), 1))
        self._bar.setValue(self._bar.maximum())
        self._cancel_btn.setVisible(False)
        self._ok_btn.setVisible(True)
        if success:
            self._count_label.setText(f"Export complete — {message}")
            self._status_label.setText(
                "Note: Any hidden files whose names began with '.' have been "
                "renamed with a leading '_' so they remain visible on all platforms."
            )
        else:
            self._count_label.setText(message)
            self._status_label.setText("")

    def _on_cancel(self):
        self._cancel_btn.setEnabled(False)
        self._count_label.setText("Cancelling…")
        self._status_label.setText("")
        self.cancel_requested.emit()

    def reject(self):
        # Block Esc / window-close while export is in progress
        if self._running:
            self._on_cancel()
        else:
            super().reject()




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
        })
        _apply_worker_processes(self._worker_spin.value(), self._disk_spin.value())
        stage_timing.ENABLED = self._perf_log_check.isChecked()
        self.accept()


def _run_stage(host, fn: str, kwargs: dict, events: dict | None = None, cancel_check=None):
    """process_stages.<fn>(**kwargs) in Process Case's stage process
    (*host*, stage_host.StageHost) or, with no host or one that could not
    start, on this thread as before (logged). *events*: the stage's
    callbacks by keyword. stage_host.StageFailed (the stage raised, or its
    process ended) is left to the caller: never run again here."""
    events = dict(events or {})
    if host is not None:
        try:
            return host.call(fn, kwargs, events, cancel_check)
        except stage_host.HostUnavailable as exc:
            startup_log.message('warning', f"Process Case: no stage process ({exc}); "
                                           "this stage runs in the window's process")
    if fn not in stage_host._NO_CANCEL:
        events['cancel_check'] = cancel_check
    return getattr(process_stages, fn)(**kwargs, **events)


class _StageThread(QThread):
    """A Process Case stage's thread: waits for the stage process (*host*)
    or runs the stage itself. *failed_text* says why the stage ended
    without its result (stage_host.StageFailed); stage_failed carries it."""
    stage_failed = Signal(str)

    def __init__(self, parent=None, host=None):
        super().__init__(parent)
        self._host = host
        self.failed_text = ''

    def _stage(self, fn: str, kwargs: dict, events: dict | None = None, cancel_check=None):
        """Any error becomes StageFailed: a stage thread that raised used to
        end without its done signal, and the dialog waited for it forever."""
        try:
            return _run_stage(self._host, fn, kwargs, events,
                              cancel_check or self.isInterruptionRequested)
        except (stage_host.StageFailed, process_stages.StageSkipped):
            raise
        except Exception as exc:
            tb = traceback.extract_tb(exc.__traceback__)[-3:]
            at = ' <- '.join(f'{os.path.basename(f.filename)}:{f.lineno} {f.name}'
                             for f in reversed(tb))
            raise stage_host.StageFailed(f'{type(exc).__name__} at {at}') from exc

    def _stage_failed_with(self, exc) -> None:
        self.failed_text = str(exc) or type(exc).__name__
        startup_log.message('warning', f"Process Case stage failed: {self.failed_text}")
        self.stage_failed.emit(self.failed_text)


class HeaderScanWorker(_StageThread):
    """The header scan (process_stages.header_scan) on a thread: re-running
    a header scan after the case is loaded."""
    progress = Signal(int)   # remaining count
    done     = Signal(object)  # {ui_path: detected_type}, saved (object: off_window, no Qt copy)

    def __init__(self, zip_path, ui_metadata, ffs_adapter, delta=None, case_dir=None, tier: int = 1,
                 host=None):
        super().__init__(host=host)
        self._zip_path        = zip_path
        self._ui_metadata     = ui_metadata
        self._adapter         = ffs_adapter
        self._delta           = delta
        self._case_dir        = case_dir
        self.tier              = tier
        self.copies_read_once = 0

    def run(self):
        try:
            results, self.copies_read_once = self._stage('header_scan', dict(
                zip_path=self._zip_path, case_dir=self._case_dir,
                ui_metadata=self._ui_metadata, ffs_adapter=self._adapter,
                delta=self._delta, tier=self.tier), {'progress': self.progress.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            results = {}
        self.done.emit(results)


class SingleFileScanWorker(QThread):
    """Scan file headers for a specific list of ui_paths (not just 'Other' files)."""
    done = Signal(object)   # {ui_path: detected_type}

    def __init__(self, zip_path, ui_paths, ffs_adapter, delta=None, case_dir=None):
        super().__init__()
        self._zip_path        = zip_path
        self._ui_paths        = ui_paths
        self._ffs_adapter     = ffs_adapter
        self._delta           = delta
        self._case_dir        = case_dir

    def run(self):
        # A real .zcd-backed CachedZipView, never a raw zipfile.ZipFile —
        # previously missing entirely (case_dir was never threaded
        # through to this worker at all), so _resolve_file_candidates'
        # own former internal fallback was ALWAYS exercised for every
        # single-file rescan. .zcd is already guaranteed present by the
        # time this worker can run (only reachable from an already-loaded
        # case), so this is never actually a loss of real coverage.
        infos = _cd_cache_load(self._zip_path, self._case_dir) if self._case_dir else None
        z = CachedZipView(self._zip_path, infos) if infos is not None else None
        candidates = _resolve_file_candidates(
            self._zip_path, self._ui_paths, self._ffs_adapter,
            z=z, delta=self._delta,
        )
        if not candidates:
            self.done.emit({})
            return
        results = header_scan.scan_entries(self._zip_path, candidates)
        _save_header_types_now(self._case_dir, results, 'header rescan')
        self.done.emit(results)


class NestedArchiveWorker(_StageThread):
    """Unpacks Archive-type files from the FFS zip into
    case_dir/nested_archives/ and records each in casecache.db
    (process_stages.unpack_archives) on a thread."""

    progress      = Signal(int, int, str) # (done, total, ui_path currently being processed)
    item_done     = Signal(str, bool)    # (ui_path, success)
    item_error    = Signal(str, str)     # (ui_path, error_message)
    types_updated = Signal(object)       # {ui_path: "JSON — gzip", ...}, saved
    finished      = Signal(int, int, int)  # (success_count incl. already done, error_count, newly extracted)

    def __init__(self, zip_path, case_dir, candidates, ui_metadata,
                 ffs_adapter, delta=None, parent=None, host=None):
        super().__init__(parent, host=host)
        self._zip_path        = zip_path
        self._case_dir        = case_dir
        self._candidates      = candidates      # list of ui_path strings
        self._ui_metadata     = ui_metadata
        self._adapter         = ffs_adapter
        self._delta           = delta

    def run(self):
        try:
            res = self._stage('unpack_archives', dict(
                zip_path=self._zip_path, case_dir=self._case_dir, candidates=self._candidates,
                ui_metadata=self._ui_metadata, ffs_adapter=self._adapter),
                {'progress': self.progress.emit, 'item_done': self.item_done.emit,
                 'item_error': self.item_error.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            res = {'ok': 0, 'err': 0, 'new': 0, 'gzip_types': {}}
        if res['gzip_types']:
            self.types_updated.emit(res['gzip_types'])
        self.finished.emit(res['ok'], res['err'], res['new'])


_SHA256_HEX_RE = re.compile(rb'[0-9a-fA-F]{64}')


def _integrity_sidecar_path(zip_path: str, ffs_adapter) -> tuple:
    """Return (sidecar_path | None, kind_label, candidate_names) for the
    capture record file.

    Cellebrite extractions ship a .ufd named like the FFS zip.  GrayKey
    ships a .pdf report named after the bare device UDID — the zip adds a
    suffix (e.g. 00008110-0008196A2299401E_files_full.zip comes with
    00008110-0008196A2299401E.pdf) — so the stem truncated at the first
    underscore is also tried."""
    base = os.path.splitext(zip_path)[0]
    if ffs_adapter.format == FfsAdapter.FORMAT_GRAYKEY:
        # 1. Hash sidecar shipped with the extraction: <name>.zip.sha256
        candidates = [zip_path + ext for ext in ('.sha256', '.SHA256')]
        for path in candidates:
            if os.path.isfile(path):
                return path, 'SHA256 hash file', candidates
        # 2. PDF report named after the device UDID
        folder, stem = os.path.split(base)
        stem = stem.split('_', 1)[0]
        pdf_candidates = [os.path.join(folder, stem + ext)
                          for ext in ('.pdf', '.PDF')]
        candidates += pdf_candidates
        for path in pdf_candidates:
            if os.path.isfile(path):
                return path, 'GrayKey PDF report', candidates
        # The report's serial does not always match the zip's, but the model
        # prefix before the dash (e.g. '00008110-') is shared — look for a
        # PDF starting with it, then fall back to a lone PDF in the folder.
        try:
            pdfs = [os.path.join(folder, n) for n in os.listdir(folder)
                    if n.lower().endswith('.pdf')]
        except OSError:
            pdfs = []
        if '-' in stem:
            prefix = stem.split('-', 1)[0] + '-'
            prefixed = [p for p in pdfs
                        if os.path.basename(p).startswith(prefix)]
            if len(prefixed) == 1:
                return prefixed[0], 'GrayKey PDF report', candidates
        if len(pdfs) == 1:
            return pdfs[0], 'GrayKey PDF report', candidates
        return None, 'GrayKey capture record (.sha256 or PDF report)', candidates
    kind = 'Cellebrite UFD file'
    candidates = [base + ext for ext in ('.ufd', '.UFD')]
    for path in candidates:
        if os.path.isfile(path):
            return path, kind, candidates
    return None, kind, candidates


_PDF_ESCAPES = {0x6e: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12,
                0x28: 0x28, 0x29: 0x29, 0x5c: 0x5c}


def _pdf_unescape(b: bytes) -> bytes:
    """Resolve backslash escapes (\\(, \\), \\\\, \\n, octal…) in a PDF string."""
    out, i = bytearray(), 0
    while i < len(b):
        c = b[i]
        if c == 0x5c and i + 1 < len(b):
            n = b[i + 1]
            if n in _PDF_ESCAPES:
                out.append(_PDF_ESCAPES[n])
                i += 2
                continue
            if 0x30 <= n <= 0x37:           # octal escape, 1-3 digits
                j, digits = i + 1, b''
                while j < len(b) and len(digits) < 3 and 0x30 <= b[j] <= 0x37:
                    digits += bytes([b[j]])
                    j += 1
                out.append(int(digits, 8) & 0xFF)
                i = j
                continue
        out.append(c)
        i += 1
    return bytes(out)


def _extract_sidecar_hashes(path: str) -> set:
    """Return every 64-hex-digit string in the sidecar file, lowercased.

    For PDFs, FlateDecode streams are decompressed and the text-show
    strings unescaped.  GrayKey/VeraKey reports encode text as UTF-16BE
    (each character preceded by a NUL byte), so a null-stripped variant
    of the text is scanned as well.  Over-collecting is harmless: a stray
    candidate can never equal the zip's real SHA256 by accident."""
    with open(path, 'rb') as f:
        raw = f.read()
    hashes = {m.group(0).lower().decode() for m in _SHA256_HEX_RE.finditer(raw)}
    if path.lower().endswith('.pdf'):
        string_re = re.compile(rb'\(((?:[^()\\]|\\.)*)\)')
        for m in re.finditer(rb'stream\r?\n(.*?)endstream', raw, re.DOTALL):
            try:
                data = zlib.decompress(m.group(1))
            except zlib.error:
                continue
            segs = [_pdf_unescape(s.group(1))
                    for s in string_re.finditer(data)]
            for text in (data,
                         b'\n'.join(segs),                       # one string per cell
                         b''.join(segs),                         # hash split across strings
                         b'\n'.join(segs).replace(b'\x00', b''),  # UTF-16BE text
                         b''.join(segs).replace(b'\x00', b'')):
                hashes.update(h.group(0).lower().decode()
                              for h in _SHA256_HEX_RE.finditer(text))
    return hashes


class IntegrityCheckWorker(_StageThread):
    """Computes the SHA256 of the FFS zip in a background thread
    (process_stages.integrity_hash)."""
    # 'qint64' — a plain int signal is 32-bit in C++ and overflows past 2 GB
    progress = Signal('qint64', 'qint64')   # (bytes_done, bytes_total)
    done     = Signal(str)                  # computed hex digest, '' on cancel/error

    def __init__(self, zip_path: str, parent=None, host=None):
        super().__init__(parent, host=host)
        self._zip_path = zip_path

    def run(self):
        try:
            digest = self._stage('integrity_hash', dict(zip_path=self._zip_path),
                                 {'progress': self.progress.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            digest = ''
        self.done.emit(digest)


class EmbeddedMediaScanWorker(_StageThread):
    """The embedded-media sweep (process_stages.embedded_media_sweep: the
    design, the processing registry and the known-noise skip list are
    described there and in app/embedded_media_scan.py) on a thread. Owns
    its own archive reader, never the window's. *skip_entries* is the skip
    list already loaded by the caller, None when it is off for this run."""
    discovery_done = Signal(int, int, int, int, int)   # (n_databases, n_plists, n_already_scanned, n_skip_listed, n_cache_records)
    progress       = Signal(int, int, str, int, object)  # (index, total, ui_path, file_size, counts)
    finished_scan  = Signal(dict)               # summary dict (process_stages.embedded_media_sweep)

    def __init__(self, zip_path, case_dir, ui_metadata, header_type_overrides,
                 ffs_adapter, delta=None, scan_folders=None, skip_entries=None,
                 guid_to_bundle=None, folder_map=None, parent=None, host=None):
        super().__init__(parent, host=host)
        self._zip_path        = zip_path
        self._case_dir        = case_dir
        self._ui_metadata     = ui_metadata
        self._overrides       = header_type_overrides
        self._adapter         = ffs_adapter
        self._delta           = delta
        self._scan_folders    = scan_folders   # None = everywhere
        self._skip_entries    = skip_entries   # None = skip-list feature off
        # a candidate's GUID → bundle id before the skip-list check
        # (FfsAdapter.canonical_app_path, 2026-10-10)
        self._guid_to_bundle  = guid_to_bundle or {}
        self._folder_map      = folder_map

    def run(self):
        try:
            summary = self._stage('embedded_media_sweep', dict(
                zip_path=self._zip_path, case_dir=self._case_dir,
                ui_metadata=self._ui_metadata, overrides=self._overrides,
                ffs_adapter=self._adapter, delta=self._delta, scan_folders=self._scan_folders,
                skip_entries=self._skip_entries, guid_to_bundle=self._guid_to_bundle,
                folder_map=self._folder_map),
                {'discovery': self.discovery_done.emit, 'progress': self.progress.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            summary = {'error': self.failed_text}
        self.finished_scan.emit(summary)


class MediaMetadataScanWorker(_StageThread):
    """EXIF/video-container metadata (process_stages.media_metadata) on a
    thread: the main archive's pictures and videos in scan_folders()
    (_collect_media_metadata_candidates), plus *local_candidates*
    [(ui_path, source, ext)] for unpacked and embedded files (None: read
    from the case folder on this thread,
    process_stages.local_media_metadata_candidates). *header_type_overrides*
    None: read on this thread."""
    progress = Signal(int)   # remaining count (combined, both sources)
    done     = Signal(object)  # {ui_path: {field: value, ...}}, already saved

    def __init__(self, zip_path, case_dir, ui_metadata, ffs_adapter,
                 header_type_overrides, local_candidates, delta=None, run_type=None,
                 host=None):
        super().__init__(host=host)
        self._zip_path = zip_path
        self._case_dir = case_dir
        self._ui_metadata = ui_metadata
        self._adapter = ffs_adapter
        self._overrides = header_type_overrides
        self._local_candidates = local_candidates
        self._delta = delta
        self._run_type = run_type    # run_log entry; ProcessDialog's next open reads it

    def run(self):
        kwargs = dict(zip_path=self._zip_path, case_dir=self._case_dir,
                      ui_metadata=self._ui_metadata, ffs_adapter=self._adapter,
                      overrides=self._overrides, local_candidates=self._local_candidates,
                      delta=self._delta)
        if self._run_type is not None:
            kwargs['run_type'] = self._run_type
        try:
            results = self._stage('media_metadata', kwargs, {'progress': self.progress.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            results = {}
        self.done.emit(results)


class DuplicateDetectionWorker(_StageThread):
    """Duplicate detection (process_stages.duplicates: size+CRC32, MD5 to
    confirm, A-69–A-71) on a thread. *confirm_group*: duplicate_scan's,
    None reads every group."""
    progress = Signal(int, int)    # done, total (total = real candidates only, after the free size+CRC32 filter AND the inode shortcut)
    collected = Signal(int)        # number of files considered, once found
    skipped  = Signal(str)         # reason the stage could not run at all
    done     = Signal(object, bool)  # {ui_path: {'md5':, 'size':, 'group_size':}} (already saved), complete

    def __init__(self, zip_path, case_dir, ui_metadata, ffs_adapter, run_type,
                 confirm_group=None, host=None):
        super().__init__(host=host)
        self._zip_path = zip_path
        self._case_dir = case_dir
        self._ui_metadata = ui_metadata
        self._adapter = ffs_adapter
        self._run_type = run_type
        self._confirm_group = confirm_group
        self.n_groups = 0

    def run(self):
        try:
            results, complete, self.n_groups = self._stage('duplicates', dict(
                zip_path=self._zip_path, case_dir=self._case_dir,
                ui_metadata=self._ui_metadata, ffs_adapter=self._adapter,
                run_type=self._run_type, confirm_group=self._confirm_group),
                {'collected': self.collected.emit, 'progress': self.progress.emit})
        except process_stages.StageSkipped as exc:
            self.skipped.emit(str(exc))
            return
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            results, complete = {}, False
        self.done.emit(results, complete)


class LevelDbIndexWorker(_StageThread):
    """Decodes planned LevelDB/IndexedDB folders for Keyword Search and
    saves their rows (process_stages.leveldb_index) on a thread. Each job
    comes from LevelDbViewerMixin.plan_leveldb_search_index, made on the
    GUI thread."""
    progress       = Signal(int, int)    # (folders done, total)
    finished_index = Signal(list, bool)  # ([(ui_path, reason)] not indexed, cancelled)

    def __init__(self, case_dir: str, jobs: list, version: str,
                 failed: list | None = None, cancel_check=None, parent=None):
        super().__init__(parent)      # on this thread: its jobs hold open archive handles
        self._case_dir = case_dir
        self._jobs = jobs
        self._version = version
        self._failed = list(failed or [])     # folders that failed while planning
        self._cancel_check = cancel_check

    def _stopping(self) -> bool:
        return self.isInterruptionRequested() or bool(
            self._cancel_check and self._cancel_check())

    def run(self):
        try:
            failed, cancelled = self._stage('leveldb_index', dict(
                case_dir=self._case_dir, jobs=self._jobs, version=self._version,
                failed=self._failed), {'progress': self.progress.emit}, self._stopping)
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            failed = list(self._failed) + [(j.get('ui_path', '?'), self.failed_text)
                                           for j in self._jobs]
            cancelled = False
        self.finished_index.emit(failed, cancelled)


class SingleFileEmbeddedMediaWorker(QThread):
    """Manual, single-file "Search for Embedded Media" context-menu
    action — added 2026-09-23, direct request: "can we make it that for
    the 3 file types that we are looking for embedded that we can
    manually look for embedded files right click any file search for
    embedded media. it will check the header even if typed just in case
    wrong ext then if supported will look for media."

    Always re-checks the file's REAL magic bytes via
    embedded_media_scan.classify_container_type, regardless of its
    current Type label — the whole point of a manual per-file check is
    not trusting the label. Owns its own independent CachedZipView
    reader, same convention as EmbeddedMediaScanWorker (and every other
    worker in this file).

    **`processing_registry` check-first, added 2026-09-23** — same
    generic tracker EmbeddedMediaScanWorker's bulk sweep now uses (see
    its own docstring). Unless `force_rescan=True`, a file already
    scanned under the current embedded_media_scan.py logic version
    emits `already_processed` (with the prior entry's info) instead of
    silently redoing the work — the dialog offers a "Scan Anyway" button
    rather than deciding for the examiner."""
    unsupported       = Signal(str)   # the real detected type, for the message
    already_processed = Signal(dict) # prior processing_registry entry
    started_scan      = Signal(int)   # file_size, once classified as supported
    finished_scan     = Signal(dict)  # {'total_hits':, 'live_pictures':, ...} or {'error':}

    def __init__(self, zip_path, case_dir, ui_path, ffs_adapter,
                 force_rescan=False, parent=None):
        super().__init__(parent)
        self._zip_path     = zip_path
        self._case_dir     = case_dir
        self._ui_path      = ui_path
        self._adapter      = ffs_adapter
        self._force_rescan = force_rescan

    def run(self):
        import embedded_media_scan as ems

        z = _build_cached_zip_view(self._zip_path, self._case_dir)
        if z is None:
            self.finished_scan.emit({'error': 'Local .zcd cache not available'})
            return
        try:
            physical = self._adapter.resolve(self._ui_path)
            raw = z.open(physical).read()
        except Exception:
            self.finished_scan.emit({'error': 'Could not read this file from the archive'})
            return

        kind = ems.classify_container_type(raw)
        if kind is None and ems.cache_record_format(self._ui_path) in ('webkit', 'firefox'):
            kind = 'cache'          # no magic of its own: named by its path
        if kind is None:
            # A best-effort, honest label for what this file's real
            # content actually is (reusing the same magic-byte
            # classifier the Type column itself uses) — "not supported"
            # alone doesn't tell the examiner anything they didn't
            # already suspect; naming what WAS found does.
            detected = header_scan.classify_magic(raw[:16]) or 'Unrecognized content'
            self.unsupported.emit(detected)
            return

        current_version = ems.scan_logic_version()
        if not self._force_rescan and self._case_dir:
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    entry = processing_registry_entry(
                        db, 'embedded_media_scan', self._ui_path)
            except Exception:
                entry = None
            if entry and entry['logic_version'] == current_version:
                self.already_processed.emit(entry)
                return

        self.started_scan.emit(len(raw))

        wal_bytes = journal_bytes = None
        if kind == 'sqlite':
            try:
                wal_bytes = z.open(self._adapter.resolve(self._ui_path + '-wal')).read()
            except Exception:
                wal_bytes = None
            try:
                journal_bytes = z.open(self._adapter.resolve(self._ui_path + '-journal')).read()
            except Exception:
                journal_bytes = None

        partner = None
        if kind == 'cache' and self._ui_path.endswith('_s'):
            # a sparse cache file's Content-Type is in its '_0' record
            try:
                partner = z.open(self._adapter.resolve(self._ui_path[:-2] + '_0')).read()
            except Exception:
                partner = None
        elif kind == 'cache' and ems.cache_record_format(self._ui_path) == 'webkit':
            # a WebKit record's body, when not inline
            try:
                partner = z.open(self._adapter.resolve(self._ui_path + '-blob')).read()
            except Exception:
                partner = None

        scan_dir = os.path.join(self._case_dir, 'embedded_media')
        os.makedirs(scan_dir, exist_ok=True)
        rows = ems.scan_container(kind, self._ui_path, raw, scan_dir,
                                  'manual_single_file', wal_bytes=wal_bytes,
                                  partner_bytes=partner, journal_bytes=journal_bytes)

        counts = {'live_pictures': 0, 'live_videos': 0,
                 'recovered_pictures': 0, 'recovered_videos': 0}
        for r in rows:
            bucket = ('recovered' if r['recovered'] else 'live') + '_' + \
                    ('pictures' if r['media_kind'] == 'image' else 'videos')
            counts[bucket] += 1

        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    replace_embedded_media_hits(db, [self._ui_path], rows)
                    sources = [(r['source_ui_path'], r.get('source_url'), r.get('content_type_hint'))
                               for r in rows if r.get('source_kind') == 'cache']
                    if sources:
                        save_cache_record_sources(db, sources)
            except Exception:
                pass

        if self._case_dir:
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    save_processing_registry_entries(
                        db, 'embedded_media_scan',
                        [(self._ui_path, current_version, len(rows))])
            except Exception:
                pass

        self.finished_scan.emit({
            'container_type': kind, 'total_hits': len(rows), **counts,
        })


class SingleFileEmbeddedMediaDialog(QDialog):
    """Progress/result dialog for the manual, single-file "Search for
    Embedded Media" context-menu action — a small, dedicated dialog,
    deliberately NOT ProcessDialog (that one is for the bulk, whole-
    archive sweep with its own scope/checkbox controls that make no
    sense for "just this one file"). All actual work happens in
    SingleFileEmbeddedMediaWorker; this dialog only ever reflects its
    signals.

    **"Scan Anyway" — added 2026-09-23** alongside the worker's own
    processing_registry check-first behavior: `show_already_processed`
    surfaces the prior result and offers `scan_anyway_requested` rather
    than silently either redoing or refusing the work — the caller
    (ffs-explorer.py's `_search_embedded_media_for_file`) reconnects to
    it and restarts with `force_rescan=True`."""
    scan_anyway_requested = Signal()

    def __init__(self, ui_path: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Search for Embedded Media")
        self.setMinimumWidth(480)
        self._ui_path = ui_path
        self._worker: 'SingleFileEmbeddedMediaWorker | None' = None
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self._label = QLabel(f"Checking {ui_path.rsplit('/', 1)[-1]}…")
        self._label.setWordWrap(True)
        layout.addWidget(self._label)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._scan_anyway_btn = QPushButton("Scan Anyway")
        self._scan_anyway_btn.setVisible(False)
        self._scan_anyway_btn.clicked.connect(self.scan_anyway_requested.emit)
        btn_row.addWidget(self._scan_anyway_btn)
        self._close_btn = QPushButton("Close")
        self._close_btn.setEnabled(False)
        self._close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

    def _is_running(self) -> bool:
        return bool(self._worker and self._worker.isRunning())

    def closeEvent(self, event):
        # Same "can't close mid-scan" guard ProcessDialog already uses —
        # the Close button is itself disabled while running (see
        # show_unsupported/show_result, the only two places that enable
        # it), but the window's own [x] button reaches closeEvent
        # directly, bypassing that.
        if self._is_running():
            event.ignore()
        else:
            super().closeEvent(event)

    def reject(self):
        if self._is_running():
            return
        super().reject()

    def show_unsupported(self, detected_type: str):
        self._scan_anyway_btn.setVisible(False)
        name = self._ui_path.rsplit('/', 1)[-1]
        self._label.setText(
            f"\"{name}\" is not a supported file type for embedded media "
            f"recovery.\n\n"
            f"Its real content was checked directly (not just its name or "
            f"extension) and identified as: {detected_type}.\n\n"
            f"Embedded media recovery supports SQLite databases, property "
            f"lists (binary or XML) and web cache records.")
        self._close_btn.setEnabled(True)

    def show_already_processed(self, entry: dict):
        name = self._ui_path.rsplit('/', 1)[-1]
        count = entry.get('result_count', 0)
        found_msg = (f"found {count:,} item(s)" if count
                    else "found nothing")
        self._label.setText(
            f"\"{name}\" was already scanned for embedded media on "
            f"{entry.get('processed_at', 'an earlier date')} "
            f"({found_msg}), using the current recovery logic — "
            f"nothing has changed since, so it was not scanned again.\n\n"
            f"Choose \"Scan Anyway\" to run it again regardless.")
        self._scan_anyway_btn.setVisible(True)
        self._close_btn.setEnabled(True)

    def show_scanning(self, file_size: int):
        self._scan_anyway_btn.setVisible(False)
        self._label.setText(
            f"Scanning {self._ui_path.rsplit('/', 1)[-1]} "
            f"({format_byte_size(file_size)}) for embedded media…\n\n"
            f"This includes checking for content recovered from deleted "
            f"rows, which can take longer for a larger file.")

    def show_result(self, summary: dict):
        self._scan_anyway_btn.setVisible(False)
        if summary.get('error'):
            self._label.setText(f"Search failed: {summary['error']}")
            self._close_btn.setEnabled(True)
            return
        total = summary.get('total_hits', 0)
        pictures = summary.get('live_pictures', 0) + summary.get('recovered_pictures', 0)
        videos = summary.get('live_videos', 0) + summary.get('recovered_videos', 0)
        recovered = summary.get('recovered_pictures', 0) + summary.get('recovered_videos', 0)
        if total == 0:
            msg = f"No embedded media found in {self._ui_path.rsplit('/', 1)[-1]}."
        else:
            msg = (f"Found {total:,} item(s) in "
                  f"{self._ui_path.rsplit('/', 1)[-1]}: "
                  f"{pictures:,} picture(s), {videos:,} video(s).")
            if recovered:
                msg += f"\n{recovered:,} recovered from deleted content."
            msg += ("\n\nThis file now appears as a folder in the File "
                   "Browser, with the found media as its contents.")
        self._label.setText(msg)
        self._close_btn.setEnabled(True)


def _ask_skip_reason(parent, entry: str):
    """Ask why *entry* goes on the embedded-media skip list (required) and
    what it was checked against; (why, checked), or None when cancelled.
    Since 2026-12-13 every entry carries its reason, shown in View/Edit
    List, so an examiner can always see why a database was not searched."""
    import html
    from PySide6.QtWidgets import QDialogButtonBox, QPlainTextEdit
    dlg = QDialog(parent)
    dlg.setWindowTitle("Why Skip This Database?")
    dlg.setMinimumWidth(560)
    lay = QVBoxLayout(dlg)
    lay.addWidget(note_label(
        f"<b>{html.escape(entry)}</b><br>will be left out of the embedded-media sweep "
        "on every case of this platform. Say why, so whoever reads the case can "
        "see it: what the database holds and why no picture in it matters."))
    lay.addWidget(QLabel("Why it is skipped (required):"))
    why = QPlainTextEdit()
    why.setPlaceholderText("e.g. Google Maps vector map tiles; no pictures of the "
                           "user's own, only map data.")
    why.setFixedHeight(80)
    lay.addWidget(why)
    lay.addWidget(QLabel("What you checked (optional):"))
    checked = QLineEdit()
    checked.setPlaceholderText("e.g. Opened it on this case: 852 tiles, no images found")
    lay.addWidget(checked)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    ok = buttons.button(QDialogButtonBox.Ok)
    ok.setText("Add to Skip List")
    ok.setEnabled(False)
    why.textChanged.connect(lambda: ok.setEnabled(bool(why.toPlainText().strip())))
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    lay.addWidget(buttons)
    if dlg.exec() != QDialog.Accepted:
        return None
    return why.toPlainText().strip(), checked.text().strip()


class EmbeddedMediaSkipListDialog(QDialog):
    """View/edit the known-noise skip list (app/embedded_media_skip_list.py)
    — added 2026-09-24, direct request: "make it that the user can [use]
    this feature and be able to view the list. probably via a button."

    A global (cross-case), hand-maintained list — nothing here is ever
    added automatically. Two ways an entry gets added: this dialog's own
    "Add…" button (a free-form entry, for a fragment the examiner already
    knows), or a file's right-click "Add to Embedded-Media Skip List"
    context-menu action (see FastZipBrowser._toggle_embedded_media_skip_list),
    which is the more natural workflow this feature was actually built
    for — an examiner reviewing a big database decides right there that
    it's not worth ever scanning again. Both write to the SAME store, so
    either path is immediately reflected in the other.

    **One list per platform — added 2026-09-24**, direct follow-up: "i
    want to split for the user as when they view the skip list it will
    confuse them if there [are] ios [entries] when looking at android."
    This dialog always shows/edits exactly ONE platform's own store
    (`platform`, 'android' or 'ios') — never both at once — so opening it
    from an Android case never shows an iOS entry and vice versa."""

    def __init__(self, platform: str, ui_metadata: dict | None = None,
                 adapter=None, guid_to_bundle: dict | None = None,
                 folder_map: dict | None = None, parent=None):
        super().__init__(parent)
        self._platform = platform
        self.setWindowTitle(f"Embedded-Media Skip List ({platform.capitalize()})")
        self.setMinimumSize(980, 560)
        # For "Add…"'s own validation, below — the currently open
        # archive's real ui_paths, so a typo or wrong path gets caught
        # immediately rather than silently matching nothing forever.
        # None (no archive open, or this dialog opened from a context
        # with no metadata handy) simply skips that check.
        self._ui_metadata = ui_metadata
        # For canonicalizing each candidate path (GUID → bundle id)
        # before running the SAME validation against a bundle-id-scoped
        # entry — added 2026-10-10, see FfsAdapter.canonical_app_path().
        # None (adapter unavailable) just skips canonicalization, same
        # graceful degradation as _ui_metadata being None above.
        self._adapter = adapter
        self._guid_to_bundle = guid_to_bundle or {}
        self._folder_map = folder_map
        layout = QVBoxLayout(self)
        layout.addWidget(note_label(
            f"Showing the {platform.capitalize()} list only — a separate, "
            f"independent list exists for the other platform, so an "
            f"entry from one never shows or applies while working on a "
            f"case for the other.\n\n"
            "Files matching an entry here are excluded from the "
            "embedded-media sweep (when its own \"Skip databases/property "
            "lists on the known-noise list\" box is checked) — a database "
            "confirmed to hold no embedded media at all, or only ever "
            "app/UI graphics with no evidentiary value.\n\n"
            "A right-click \"Add to Skip List\" on a file inside an app's "
            "own container adds an entry scoped to that ONE app (e.g. "
            "\"com.example.app/cache/icons.db\") — a same-named file in a "
            "different app is never accidentally excluded too. For a "
            "file OUTSIDE any app (a general OS/system path), the full "
            "path is added instead — those paths are consistent across "
            "cases on their own, so no scoping is needed.\n\n"
            "Typing a plain filename here yourself instead (e.g. "
            "\"map_cache.db\", with no '/') matches that name in EVERY "
            "app — only do this once you've confirmed the file is "
            "equally irrelevant everywhere it appears (a bundled "
            "third-party SDK cache, say)."))

        # each entry with why it is skipped and what it was checked
        # against (2026-12-13)
        self._list = QTableWidget(0, 3)
        self._list.setHorizontalHeaderLabels(("Entry", "Why it is skipped", "Checked"))
        self._list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._list.setSelectionMode(QAbstractItemView.SingleSelection)
        self._list.setWordWrap(True)
        self._list.verticalHeader().setVisible(False)
        hdr = self._list.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.Interactive)
        self._list.setColumnWidth(0, 300)
        self._list.setColumnWidth(2, 240)
        hdr.sectionResized.connect(lambda *_: self._list.resizeRowsToContents())
        self._fill()
        layout.addWidget(self._list, 1)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("Add…")
        add_btn.clicked.connect(self._on_add)
        remove_btn = QPushButton("Remove Selected")
        remove_btn.clicked.connect(self._on_remove)
        btn_row.addWidget(add_btn)
        btn_row.addWidget(remove_btn)
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def _on_add(self):
        text, ok = QInputDialog.getText(
            self, "Add to Skip List",
            "Filename (e.g. map_cache.db) or path fragment "
            "(e.g. com.example.app/cache/icons.db):")
        if not ok or not text.strip():
            return
        text = text.strip()
        candidate_paths = self._ui_metadata
        if candidate_paths is not None and self._adapter is not None:
            candidate_paths = [
                self._adapter.canonical_app_path(p, self._guid_to_bundle, self._folder_map)
                for p in candidate_paths
            ]
        if candidate_paths is not None and not embedded_media_skip_list.entry_matches_any_path(
                text, candidate_paths):
            proceed = QMessageBox.question(
                self, "No Match in Current Archive",
                f"\"{text}\" doesn't match any file in the currently open "
                f"archive — check for a typo, or that it's really meant "
                f"to apply to a different case's own layout.\n\n"
                f"Add it to the skip list anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if proceed != QMessageBox.StandardButton.Yes:
                return
        reason = _ask_skip_reason(self, text)
        if reason is None:
            return
        embedded_media_skip_list.add_entry(text, self._platform, *reason)
        self._refresh_list()

    def _on_remove(self):
        row = self._list.currentRow()
        item = self._list.item(row, 0) if row >= 0 else None
        if item is None:
            return
        embedded_media_skip_list.remove_entry(item.data(Qt.UserRole), self._platform)
        self._refresh_list()

    def _fill(self):
        rules = embedded_media_skip_list.rules(self._platform)
        self._list.setRowCount(len(rules))
        for r, rule in enumerate(rules):
            entry = QTableWidgetItem(rule["entry"])
            entry.setData(Qt.UserRole, rule["entry"])
            why = QTableWidgetItem(rule["why"] or "No reason recorded")
            if not rule["why"]:
                why.setForeground(QColor("gray"))
                f = why.font(); f.setItalic(True); why.setFont(f)
            checked = QTableWidgetItem(rule["checked"])
            checked.setForeground(QColor("gray"))
            for c, it in enumerate((entry, why, checked)):
                it.setToolTip(rule["why"] or "")
                self._list.setItem(r, c, it)
        self._list.resizeRowsToContents()

    def showEvent(self, event):
        super().showEvent(event)
        self._list.resizeRowsToContents()

    def _refresh_list(self):
        self._fill()


class UserMediaIgnoreListDialog(QDialog):
    """View/edit the shared ignore list (app/user_media_ignore_list.py),
    from Preferences' "Manage Ignore List…" buttons; the File Browser's
    right-click menu adds and removes paths without opening it.

    Since 2026-12-13 (owner: "the app name then the subfolder being
    excluded, if all just /, then a description of why and if not all
    files then info on that. make that a user can add") each row is an app
    rule: app, platform, folder ('/' = the whole app), why, and what is
    still included; paths and '*' patterns are listed after the apps.
    REMOVING is always allowed; adding is gated by the "allow adding"
    preference, since an entry hides pictures from review."""

    _COLS = ("App", "Platform", "Folder skipped", "Why", "Still included")

    def __init__(self, allow_add: bool, parent=None):
        super().__init__(parent)
        self._allow_add = allow_add
        self.setWindowTitle("Ignore List")
        self.setMinimumSize(980, 520)
        layout = QVBoxLayout(self)
        layout.addWidget(note_label(
            "Apps and folders whose pictures are never worth reviewing (a streaming "
            "app's posters, an app's own artwork). They are left out of User Media, "
            "Web Cache Media, zip unpacking, EXIF and the embedded-media sweep; the "
            "header scan and Keyword Search still read them. Folder \"/\" skips the "
            "whole app. Only skip an app the user can't message or send media with; "
            "for any other app skip just the folder of its own artwork and say what "
            "is still included.\n\nRemoving an entry always works. Adding " +
            ("is on." if allow_add else
             "is turned off: tick \"Allow adding to the ignore list\" in "
             "Preferences ▸ Media Browser first.")))
        self._table = QTableWidget(0, len(self._COLS))
        self._table.setHorizontalHeaderLabels(self._COLS)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._table.setWordWrap(True)
        self._table.verticalHeader().setVisible(False)
        hdr = self._table.horizontalHeader()
        for i, w in enumerate((150, 80, 230)):
            self._table.setColumnWidth(i, w)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        self._table.setColumnWidth(4, 260)
        # row heights follow the wrapped text at the columns' real widths
        hdr.sectionResized.connect(lambda *_: self._table.resizeRowsToContents())
        layout.addWidget(self._table, 1)
        btn_row = QHBoxLayout()
        self._add_app_btn = QPushButton("Add App…")
        self._add_app_btn.setEnabled(allow_add)
        self._add_app_btn.clicked.connect(self._on_add_app)
        btn_row.addWidget(self._add_app_btn)
        self._add_btn = QPushButton("Add Path or Pattern…")
        self._add_btn.setEnabled(allow_add)
        self._add_btn.clicked.connect(self._on_add)
        btn_row.addWidget(self._add_btn)
        remove_btn = QPushButton("Remove Selected")
        remove_btn.clicked.connect(self._on_remove)
        btn_row.addWidget(remove_btn)
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)
        self._refresh_list()

    def _refresh_list(self):
        rules = user_media_ignore_list.rules()
        t = self._table
        t.setRowCount(len(rules))
        for row, r in enumerate(rules):
            plat = {'ios': 'iPhone', 'android': 'Android'}.get(r['platform'], '—')
            folder = ('/ (whole app)' if r['folder'] == '/' else r['folder']) if r['platform'] else r['entry']
            vals = (r['name'] + (f"\n{r['app_id']}" if r['app_id'] else ''), plat, folder,
                    r['why'] or '(no reason recorded)',
                    r['kept'] or ('—' if r['folder'] == '/' or not r['platform'] else ''))
            for col, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setToolTip(v)
                item.setData(Qt.UserRole, r['entry'])
                t.setItem(row, col, item)
        t.resizeRowsToContents()

    def showEvent(self, event):
        super().showEvent(event)
        self._table.resizeRowsToContents()

    def _on_add_app(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Add App to the Ignore List")
        dlg.setMinimumWidth(560)
        form = QFormLayout(dlg)
        name = QLineEdit()
        plat = QComboBox()
        plat.addItem("iPhone", 'ios')
        plat.addItem("Android", 'android')
        app_id = QLineEdit()
        app_id.setPlaceholderText("com.netflix.Netflix (iPhone bundle id) or com.netflix.mediaclient (Android package)")
        folder = QLineEdit("/")
        folder.setToolTip("\"/\" skips the whole app; otherwise a folder inside the app's "
                          "container, e.g. /Library/Caches/skins")
        why = QTextEdit()
        why.setPlaceholderText("Why its pictures are never relevant, and that the user "
                               "can't message or send media with it (whole app)")
        why.setFixedHeight(70)
        kept = QTextEdit()
        kept.setPlaceholderText("Only when a folder is skipped: what is still included "
                                "(databases, messages, downloads…)")
        kept.setFixedHeight(60)
        form.addRow("App name:", name)
        form.addRow("Platform:", plat)
        form.addRow("App id:", app_id)
        form.addRow("Folder skipped:", folder)
        form.addRow("Why:", why)
        form.addRow("Still included:", kept)
        err = QLabel("")
        err.setStyleSheet(f"color: {ERROR_COLOR};")
        err.setWordWrap(True)
        form.addRow(err)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(dlg.reject)
        ok = QPushButton("Add")
        ok.setDefault(True)
        row.addWidget(cancel)
        row.addWidget(ok)
        form.addRow(row)

        def accept():
            try:
                user_media_ignore_list.add_app_rule(
                    name.text(), plat.currentData(), app_id.text(), folder.text(),
                    why.toPlainText(), kept.toPlainText())
            except ValueError as exc:
                err.setText(str(exc))
                return
            dlg.accept()
        ok.clicked.connect(accept)
        if dlg.exec():
            self._refresh_list()

    def _on_add(self):
        text, ok = QInputDialog.getText(
            self, "Add Path or Pattern",
            "Folder or file path (e.g. mobile/Containers/Data/Application/<bundle>/"
            "Library/Caches/icons), or a '*' pattern:")
        if not ok or not text.strip():
            return
        user_media_ignore_list.add_entries([text.strip()])
        self._refresh_list()

    def _on_remove(self):
        item = self._table.currentItem()
        if item is None:
            return
        user_media_ignore_list.remove_entry(item.data(Qt.UserRole))
        self._refresh_list()


class FilterSortPresetDialog(QDialog):
    """Create/edit one File Browser filter+sort preset (app/
    file_browser_presets.py) — added 2026-10-11, direct request for "a
    dropdown in the filebrowser view that let the user uses, edit and
    creat the filter,sorts... for the edit and new i want to be able to
    filter by multiple column so i select the column and then for most
    column there is a text box where i put the value and then i can
    click add... for time and data and file type i want it to look like
    it does in the gui currently... grouped into the 3 column types t
    and d, filetype and other... then there need to be a sort section...
    sort by one column after another and select[] if it is ascending or
    desending."

    Three independent, ANDed filter groups (Time & Date / File Type /
    Other Columns), each editable one row at a time — the first two
    mirror the plain filter bar's own widgets (QDateEdit range pickers,
    the Type checklist) instead of a generic text box, per that same
    direct request, rather than reinventing them — plus a Sort section
    with its own add-one-level-at-a-time list, the same Excel-style
    multi-sort the request describes (list.sort()'s own stability is
    what makes that work — see FileTableModel.sort_multi's docstring).

    *headers* — the current file model's real column headers (no
    checkbox column). *type_values* — this view's own distinct 'Type'
    values for the File Type checklist (fine if empty — e.g. editing a
    preset before any case is loaded). *existing* — the preset dict
    being edited, or None for a brand-new one (the caller asks for its
    name separately before even showing this dialog for a new preset —
    see FastZipBrowser._new_preset)."""

    _TIME_HEADERS = ('Created', 'Changed', 'Modified')
    _MODE_LABELS = (("contains", "Contains"), ("ends_with", "Ends With"),
                   ("equals", "Equals"))

    def __init__(self, headers: list, type_values: list,
                existing: dict | None, parent=None,
                current_folder: str | None = None, ticked_folders=(),
                folder_exists=None, new_kind: str = file_browser_presets.KIND_FILTER):
        super().__init__(parent)
        self._existing = dict(existing) if existing else None
        self._current_folder = current_folder
        self._ticked_folders = sorted(ticked_folders or ())
        self._folder_exists = folder_exists or (lambda _p: True)
        self._open_requested = False
        self._headers = list(headers)
        self._other_headers = [h for h in headers
                               if h not in self._TIME_HEADERS and h != 'Type']
        self._date_headers = [h for h in headers if h in self._TIME_HEADERS]
        self.setWindowTitle("Edit Preset" if existing else "New Preset")
        self.setMinimumSize(640, 680)
        self._deleted = False

        self._date_filters = [dict(d) for d in (existing or {}).get('date_filters', [])]
        self._text_filters = [dict(t) for t in (existing or {}).get('text_filters', [])]
        self._sort_levels  = [dict(s) for s in (existing or {}).get('sort', [])]
        _tf = (existing or {}).get('type_filter')
        self._initial_types = set(_tf['types']) if _tf else set()

        layout = QVBoxLayout(self)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("Name:"))
        self.name_edit = QLineEdit(existing['name'] if existing else '')
        name_row.addWidget(self.name_edit, 1)
        layout.addLayout(name_row)

        # Filter or View (owner 2026-12-12): a filter narrows what is listed
        # now; a view also says where to look, and selects what it finds.
        builtin = bool(existing and existing.get('builtin'))
        is_view = file_browser_presets.is_view(existing) if existing else (
            new_kind == file_browser_presets.KIND_VIEW)
        kind_row = QHBoxLayout()
        self.kind_filter_radio = QRadioButton("Filter: narrows the files listed now")
        self.kind_view_radio = QRadioButton("View: selects the files in chosen places, then filters them")
        (self.kind_view_radio if is_view else self.kind_filter_radio).setChecked(True)
        kind_row.addWidget(self.kind_filter_radio)
        kind_row.addWidget(self.kind_view_radio)
        kind_row.addStretch()
        layout.addLayout(kind_row)

        self.view_box = QGroupBox("Where the view looks")
        view_v = QVBoxLayout(self.view_box)
        src = file_browser_presets.view_source(existing) if is_view and existing else (
            file_browser_presets.SOURCE_FOLDERS)
        self._view_source = src
        self.view_folder_list = QListWidget()
        self.view_folder_list.setMaximumHeight(90)
        folder_btns = QHBoxLayout()
        if src == file_browser_presets.SOURCE_FOLDERS:
            for f in ((existing or {}).get('source') or {}).get('folders') or []:
                self._add_view_folder(f)
            view_v.addWidget(self.view_folder_list)
            add_open = QPushButton("Add Folder Open Now")
            add_open.setEnabled(bool(current_folder))
            add_open.setToolTip(current_folder or "No folder is open.")
            add_open.clicked.connect(lambda: self._add_view_folder(self._current_folder))
            add_ticked = QPushButton("Add Ticked Folders")
            add_ticked.setEnabled(bool(self._ticked_folders))
            add_ticked.clicked.connect(lambda: [self._add_view_folder(f) for f in self._ticked_folders])
            rm = QPushButton("Remove Selected")
            rm.clicked.connect(lambda: self.view_folder_list.takeItem(self.view_folder_list.currentRow()))
            for b in (add_open, add_ticked, rm):
                folder_btns.addWidget(b)
            folder_btns.addStretch()
            view_v.addLayout(folder_btns)
        else:
            view_v.addWidget(QLabel(
                "Built in: the User Media locations for this case's platform, "
                "less the ignore list." if src == file_browser_presets.SOURCE_USER_MEDIA
                else "Built in: the media found inside web cache records "
                     "(Process Case's embedded media sweep)."))
        hide_row = QHBoxLayout()
        hide_row.addWidget(QLabel("In the Media Browser, hide:"))
        self.view_hide_dup_chk = QCheckBox("Duplicates")
        self.view_hide_dup_chk.setChecked(bool((existing or {}).get('hide_duplicates', True)))
        self.view_hide_seen_chk = QCheckBox("Seen")
        self.view_hide_seen_chk.setChecked(bool((existing or {}).get('hide_seen', True)))
        hide_row.addWidget(self.view_hide_dup_chk)
        hide_row.addWidget(self.view_hide_seen_chk)
        hide_row.addStretch()
        view_v.addLayout(hide_row)
        layout.addWidget(self.view_box)
        self.kind_view_radio.toggled.connect(self.view_box.setVisible)
        self.view_box.setVisible(is_view)
        if builtin:
            self.name_edit.setReadOnly(True)
            self.kind_filter_radio.setEnabled(False)
            self.kind_view_radio.setEnabled(False)

        # ── Time & Date ──────────────────────────────────────────────
        date_box = QGroupBox("Time && Date")
        date_v = QVBoxLayout(date_box)
        self.date_list = QListWidget()
        self.date_list.setMaximumHeight(90)
        date_v.addWidget(self.date_list)
        date_add_row = QHBoxLayout()
        self.date_col_combo = QComboBox()
        self.date_col_combo.addItems(self._date_headers)
        self.date_from = QDateEdit(QDate(2000, 1, 1))
        self.date_to   = QDateEdit(QDate.currentDate())
        for de in (self.date_from, self.date_to):
            de.setDisplayFormat("yyyy-MM-dd")
            de.setCalendarPopup(True)
        date_add_row.addWidget(self.date_col_combo)
        date_add_row.addWidget(self.date_from)
        date_add_row.addWidget(QLabel("–"))
        date_add_row.addWidget(self.date_to)
        date_add_btn = QPushButton("Add")
        date_add_btn.clicked.connect(self._on_add_date)
        date_add_row.addWidget(date_add_btn)
        date_rm_btn = QPushButton("Remove Selected")
        date_rm_btn.clicked.connect(self._on_remove_date)
        date_add_row.addWidget(date_rm_btn)
        date_v.addLayout(date_add_row)
        layout.addWidget(date_box)

        # ── File Type ────────────────────────────────────────────────
        type_box = QGroupBox("File Type")
        type_v = QVBoxLayout(type_box)
        self.type_list = QListWidget()
        show_item_checkboxes(self.type_list)
        self.type_list.setMaximumHeight(110)
        for v in sorted(type_values):
            item = QListWidgetItem(v)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if v in self._initial_types
                               else Qt.CheckState.Unchecked)
            self.type_list.addItem(item)
        type_v.addWidget(self.type_list)
        type_btn_row = QHBoxLayout()
        type_all_btn = QPushButton("Select All")
        type_all_btn.clicked.connect(partial(self._set_all_type_checks, True))
        type_none_btn = QPushButton("Select None")
        type_none_btn.clicked.connect(partial(self._set_all_type_checks, False))
        type_btn_row.addWidget(type_all_btn)
        type_btn_row.addWidget(type_none_btn)
        type_btn_row.addStretch()
        type_v.addLayout(type_btn_row)
        layout.addWidget(type_box)

        # ── Other Columns ────────────────────────────────────────────
        other_box = QGroupBox("Other Columns")
        other_v = QVBoxLayout(other_box)
        self.text_list = QListWidget()
        self.text_list.setMaximumHeight(90)
        other_v.addWidget(self.text_list)
        other_add_row = QHBoxLayout()
        self.text_col_combo = QComboBox()
        self.text_col_combo.addItems(self._other_headers)
        self.text_mode_combo = QComboBox()
        for value, label in self._MODE_LABELS:
            self.text_mode_combo.addItem(label, value)
        self.text_value_edit = QLineEdit()
        self.text_value_edit.setPlaceholderText(
            "Value — comma-separated for \"matches any of\"")
        other_add_row.addWidget(self.text_col_combo)
        other_add_row.addWidget(self.text_mode_combo)
        other_add_row.addWidget(self.text_value_edit, 1)
        text_add_btn = QPushButton("Add")
        text_add_btn.clicked.connect(self._on_add_text)
        other_add_row.addWidget(text_add_btn)
        other_v.addLayout(other_add_row)
        text_rm_btn = QPushButton("Remove Selected")
        text_rm_btn.clicked.connect(self._on_remove_text)
        other_v.addWidget(text_rm_btn)
        layout.addWidget(other_box)

        # ── Sort ─────────────────────────────────────────────────────
        sort_box = QGroupBox("Sort")
        sort_v = QVBoxLayout(sort_box)
        self.sort_list = QListWidget()
        self.sort_list.setMaximumHeight(90)
        sort_v.addWidget(self.sort_list)
        sort_add_row = QHBoxLayout()
        self.sort_col_combo = QComboBox()
        self.sort_col_combo.addItems(self._headers)
        self.sort_dir_combo = QComboBox()
        self.sort_dir_combo.addItem("Ascending", False)
        self.sort_dir_combo.addItem("Descending", True)
        sort_add_row.addWidget(self.sort_col_combo)
        sort_add_row.addWidget(self.sort_dir_combo)
        sort_add_btn = QPushButton("Add Level")
        sort_add_btn.clicked.connect(self._on_add_sort)
        sort_add_row.addWidget(sort_add_btn)
        sort_v.addLayout(sort_add_row)
        sort_btn_row = QHBoxLayout()
        sort_up_btn = QPushButton("Move Up")
        sort_up_btn.clicked.connect(partial(self._move_sort, -1))
        sort_down_btn = QPushButton("Move Down")
        sort_down_btn.clicked.connect(partial(self._move_sort, 1))
        sort_rm_btn = QPushButton("Remove Selected")
        sort_rm_btn.clicked.connect(self._on_remove_sort)
        sort_btn_row.addWidget(sort_up_btn)
        sort_btn_row.addWidget(sort_down_btn)
        sort_btn_row.addWidget(sort_rm_btn)
        sort_btn_row.addStretch()
        sort_v.addLayout(sort_btn_row)
        layout.addWidget(sort_box)

        self._refresh_date_list()
        self._refresh_text_list()
        self._refresh_sort_list()

        # ── Save / Cancel / Delete ───────────────────────────────────
        btn_row = QHBoxLayout()
        self.delete_btn = QPushButton("Delete Preset")
        self.delete_btn.setVisible(existing is not None and not builtin)
        self.delete_btn.clicked.connect(self._on_delete)
        btn_row.addWidget(self.delete_btn)
        btn_row.addStretch()
        self.open_btn = QPushButton("Save && Open View")
        self.open_btn.setToolTip("Save, then open the view: its files are selected.")
        self.open_btn.clicked.connect(self._on_save_and_open)
        self.open_btn.setVisible(is_view)
        self.kind_view_radio.toggled.connect(self.open_btn.setVisible)
        btn_row.addWidget(self.open_btn)
        save_btn = QPushButton("Save")
        save_btn.clicked.connect(self._on_save)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

    # ── Time & Date ──────────────────────────────────────────────────

    def _refresh_date_list(self):
        self.date_list.clear()
        for d in self._date_filters:
            self.date_list.addItem(f"{d['column']}: {d['from']} → {d['to']}")

    def _on_add_date(self):
        if not self._date_headers:
            return
        self._date_filters.append({
            'column': self.date_col_combo.currentText(),
            'from': self.date_from.date().toString('yyyy-MM-dd'),
            'to': self.date_to.date().toString('yyyy-MM-dd'),
        })
        self._refresh_date_list()

    def _on_remove_date(self):
        row = self.date_list.currentRow()
        if row >= 0:
            del self._date_filters[row]
            self._refresh_date_list()

    # ── File Type ────────────────────────────────────────────────────

    def _set_all_type_checks(self, checked: bool):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.type_list.count()):
            self.type_list.item(i).setCheckState(state)

    def _checked_types(self) -> list:
        return [self.type_list.item(i).text() for i in range(self.type_list.count())
               if self.type_list.item(i).checkState() == Qt.CheckState.Checked]

    # ── Other Columns ────────────────────────────────────────────────

    def _refresh_text_list(self):
        self.text_list.clear()
        labels = dict(self._MODE_LABELS)
        for t in self._text_filters:
            cols = '/'.join(t['columns'])
            vals = ', '.join(t['values'])
            self.text_list.addItem(
                f"{cols} {labels.get(t['mode'], t['mode']).lower()} \"{vals}\"")

    def _on_add_text(self):
        if not self._other_headers:
            return
        raw = self.text_value_edit.text().strip()
        values = [v.strip() for v in raw.split(',') if v.strip()]
        if not values:
            return
        self._text_filters.append({
            'columns': [self.text_col_combo.currentText()],
            'mode': self.text_mode_combo.currentData(),
            'values': values,
        })
        self.text_value_edit.clear()
        self._refresh_text_list()

    def _on_remove_text(self):
        row = self.text_list.currentRow()
        if row >= 0:
            del self._text_filters[row]
            self._refresh_text_list()

    # ── Sort ─────────────────────────────────────────────────────────

    def _refresh_sort_list(self):
        self.sort_list.clear()
        for s in self._sort_levels:
            arrow = '↓' if s['descending'] else '↑'
            self.sort_list.addItem(f"{s['column']} {arrow}")

    def _on_add_sort(self):
        if not self._headers:
            return
        self._sort_levels.append({
            'column': self.sort_col_combo.currentText(),
            'descending': bool(self.sort_dir_combo.currentData()),
        })
        self._refresh_sort_list()

    def _on_remove_sort(self):
        row = self.sort_list.currentRow()
        if row >= 0:
            del self._sort_levels[row]
            self._refresh_sort_list()

    def _move_sort(self, delta: int):
        row = self.sort_list.currentRow()
        new_row = row + delta
        if row < 0 or not (0 <= new_row < len(self._sort_levels)):
            return
        self._sort_levels[row], self._sort_levels[new_row] = \
            self._sort_levels[new_row], self._sort_levels[row]
        self._refresh_sort_list()
        self.sort_list.setCurrentRow(new_row)

    # ── Save / Delete ────────────────────────────────────────────────

    def _on_delete(self):
        if QMessageBox.question(
                self, "Delete Preset",
                "Delete this preset? This cannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._deleted = True
        self.accept()

    def _add_view_folder(self, folder: str | None) -> None:
        if not folder:
            return
        folder = folder.rstrip('/')
        have = {self.view_folder_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.view_folder_list.count())}
        if folder in have:
            return
        item = QListWidgetItem(folder if self._folder_exists(folder)
                               else f"{folder}   (not on this case)")
        item.setData(Qt.ItemDataRole.UserRole, folder)
        self.view_folder_list.addItem(item)

    def _view_folders(self) -> list:
        return [self.view_folder_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.view_folder_list.count())]

    def _on_save(self):
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Name Required", "Enter a name for this preset.")
            return
        if (self.kind_view_radio.isChecked()
                and self._view_source == file_browser_presets.SOURCE_FOLDERS
                and not self._view_folders()):
            QMessageBox.warning(self, "Folders Required",
                                "Add at least one folder for the view to look in.")
            return
        self._deleted = False
        self.accept()

    def _on_save_and_open(self):
        self._open_requested = True
        self._on_save()
        if self.result() != QDialog.DialogCode.Accepted:
            self._open_requested = False

    def open_requested(self) -> bool:
        return self._open_requested and self.kind_view_radio.isChecked()

    def was_deleted(self) -> bool:
        return self._deleted

    def result_preset(self) -> dict:
        """Call after exec() returns Accepted and was_deleted() is False."""
        checked = self._checked_types()
        out = {
            'name': self.name_edit.text().strip(),
            'date_filters': list(self._date_filters),
            'type_filter': {'types': checked} if checked else None,
            'text_filters': list(self._text_filters),
            'sort': list(self._sort_levels),
        }
        if self.kind_view_radio.isChecked():
            src = ({"type": file_browser_presets.SOURCE_FOLDERS, "folders": self._view_folders()}
                   if self._view_source == file_browser_presets.SOURCE_FOLDERS
                   else {"type": self._view_source})
            out.update(kind=file_browser_presets.KIND_VIEW, source=src,
                       hide_duplicates=self.view_hide_dup_chk.isChecked(),
                       hide_seen=self.view_hide_seen_chk.isChecked())
            if self._existing and self._existing.get('builtin'):
                out['builtin'] = True
        return out


class ProcessDialog(QDialog):
    """Lets the user view header-scan history and re-run the file header scan."""
    header_scan_done       = Signal(object)
    header_scan_tier_done  = Signal(int)   # a tier upgrade run finished (its tier), or stopped partway (0) — see _on_header_done
    header_types_cleared   = Signal()   # emitted before a rescan so the main window can reset
    nested_extraction_done = Signal()   # emitted after NestedArchiveWorker finishes
    embedded_media_scan_done = Signal()   # emitted after EmbeddedMediaScanWorker finishes
    media_metadata_scan_done = Signal(object)   # MediaMetadataScanWorker's saved results
    leveldb_indexing_started = Signal()   # emitted right before the LevelDB indexing stage starts
    leveldb_indexing_done    = Signal()   # emitted once it finishes (or is skipped as "nothing to do")
    duplicate_detection_done = Signal(object)   # DuplicateDetectionWorker's saved results

    _RUN_TYPE           = 'header_scan'
    _RUN_TYPE_INTEGRITY = 'integrity_check'
    _RUN_TYPE_DEDUP      = 'duplicate_detection'
    _RUN_TYPE_MEDIA_METADATA = 'media_metadata'

    def __init__(self, zip_path, case_dir, ffs_adapter, ui_metadata,
                 delta=None, preselect_nested=False,
                 auto_archive_selection=False,
                 preselect_header_scan=False, preselect_embedded_media=False,
                 is_android=False, guid_to_bundle=None, folder_map=None,
                 leveldb_coverage_fn=None, leveldb_index_fn=None,
                 tier_counts=None, request_tier3_count_fn=None,
                 load_jobs_running_fn=None, parent=None):
        super().__init__(parent)
        # () -> names of the main window's case-open jobs still running
        # (FastZipBrowser._load_jobs_running). Run waits for them first.
        self._load_jobs_running_fn = load_jobs_running_fn
        # _header_tier_counts' result, built once per case in the background
        # by the main window; None until it arrives (set_tier_counts). Never
        # counted here: counting at open was the pause before this dialog
        # appeared. Tier 3 is counted only on request (picking it).
        self._tier_counts = tier_counts
        self._request_tier3_count_fn = request_tier3_count_fn
        # Both callables only — FastZipBrowser owns the real engine
        # (_leveldb_search_coverage/_index_leveldb_folders_batched)
        # since resolving each folder's files uses the GUI's own zip
        # handle (see _index_leveldb_folders_batched's own docstring; the
        # reading and decoding run on LevelDbIndexWorker since 2026-11-05).
        # Moved into an explicit, checked-by-default stage 2026-10-12,
        # direct request: "the leveldb processing that is do[ne] is
        # started after the data is loaded into the gui and at the same
        # time that the process dialog opens[;] can we instead have it
        # as an option in the process case and have [it] ticked on...
        # like media data processing."
        self._leveldb_coverage_fn = leveldb_coverage_fn
        self._leveldb_index_fn = leveldb_index_fn
        self._leveldb_indexing_active = False
        self._media_metadata_worker: MediaMetadataScanWorker | None = None
        # Needed to canonicalize a candidate's GUID → bundle id before
        # checking it against embedded_media_skip_list.py's own entries
        # — see FfsAdapter.canonical_app_path()'s docstring, added
        # 2026-10-10 as a real fix for bundle-id-scoped entries that
        # never matched anything before this.
        self._guid_to_bundle = guid_to_bundle or {}
        self._folder_map     = folder_map
        # preselect_header_scan/preselect_embedded_media (added 2026-09-26) are
        # for FastZipBrowser._open_process_dialog_for_new_case — the
        # first-load flow that hands off from the Timestamp Display
        # dialog straight to here with sensible defaults pre-ticked
        # (never auto-run — see that method's own docstring for why).
        # Which platform's own embedded-media skip list applies to this
        # case — see embedded_media_skip_list.py's own "one list per
        # platform" entry, 2026-09-24.
        self._skip_list_platform = 'android' if is_android else 'ios'
        self.setWindowTitle("Process Case")
        self.setModal(True)
        # Widened/heightened 2026-09-22 to accommodate the embedded-media
        # controls (checkbox + scope radios + coverage label) added the
        # same day, and the longer per-file progress line that scan emits
        # (e.g. "Embedded-media sweep: 1,487 / 1,490 — map_cache.db —
        # found so far: 1,552 picture(s), 0 video(s)") — the previous
        # 620px width wrapped that onto multiple lines, and the dialog
        # had no reserved height for the new controls beyond auto-sizing.
        self.setMinimumSize(820, 640)
        self._zip_path        = zip_path
        self._case_dir        = case_dir
        self._adapter         = ffs_adapter
        self._ui_metadata     = ui_metadata
        self._delta           = delta
        self._candidate_count      = 0   # recomputed once an upgrade tier is actually picked
        self._pending_upgrade_tier = 0   # set by _run_operations right before a scan actually starts
        self._scan_worker:      HeaderScanWorker     | None = None
        self._nested_worker:    NestedArchiveWorker  | None = None
        self._integrity_worker: IntegrityCheckWorker | None = None
        self._embedded_media_worker: EmbeddedMediaScanWorker | None = None
        self._dedup_worker: DuplicateDetectionWorker | None = None
        self._host = None             # the run's stage process (stage_host), while it runs
        self._stage_failures: list[str] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        layout.addWidget(QLabel(f"<b>Archive:</b> {os.path.basename(zip_path)}"))

        # Case folder row
        case_row = QHBoxLayout()
        case_row.addWidget(QLabel("Case folder:"))
        self._case_edit = QLineEdit(case_dir or "")
        self._case_edit.setReadOnly(True)
        case_row.addWidget(self._case_edit, 1)
        browse_btn = QPushButton("Browse…")
        browse_btn.setFixedWidth(80)
        browse_btn.clicked.connect(self._browse_case)
        case_row.addWidget(browse_btn)
        layout.addLayout(case_row)

        self._chk_integrity = QCheckBox("Check data integrity")
        self._chk_integrity.setToolTip(
            "Computes the SHA256 of the FFS zip and compares it against the "
            "value recorded at capture\n(the .ufd file for Cellebrite, the "
            ".pdf report for GrayKey, next to the zip).\n"
            "A mismatch means the data has changed since acquisition.")
        # Ticked by default for a fresh case; once a check is on record it
        # starts unticked so a huge zip isn't re-hashed on every Run.
        self._chk_integrity.setChecked(
            self._load_last_integrity_run() is None)
        layout.addWidget(self._chk_integrity)

        integrity_row = QHBoxLayout()
        integrity_row.setContentsMargins(22, 0, 0, 0)   # align under checkbox text
        self._integrity_label = QLabel()
        self._integrity_label.setWordWrap(True)
        integrity_row.addWidget(self._integrity_label, 1)
        self._integrity_hist_btn = QPushButton("Full History…")
        self._integrity_hist_btn.clicked.connect(self._show_integrity_history)
        integrity_row.addWidget(self._integrity_hist_btn)
        layout.addLayout(integrity_row)

        layout.addWidget(QLabel("<hr><b>Operations</b>"))

        # Header scan: UPGRADE-ONLY — no downgrade and no re-running an
        # already-done tier (a fresh case may genuinely sit at Tier 0,
        # never scanned at all — case creation no longer auto-runs a scan
        # of its own; this dialog is opened pre-ticked to Tier 1 instead,
        # see FastZipBrowser._open_process_dialog_for_new_case — so Tier 0
        # is an ordinary starting state here, not just a legacy-case
        # edge case). See TODO.md item 20.
        layout.addWidget(QLabel("<b>Header scan</b>"))
        header_status_row = QHBoxLayout()
        self._header_status_label = QLabel()
        self._header_status_label.setWordWrap(True)
        header_status_row.addWidget(self._header_status_label, 1)
        scan_folders_btn = QPushButton("Folders Left Out…")
        scan_folders_btn.setToolTip(
            "Standard reads every file except those in folders that hold no user "
            "data (app installs, the phone's system files): this shows each one "
            "with the reason. Files there keep their extension-based type unless "
            "Everything is used. User Media and Search use the same list.")
        scan_folders_btn.clicked.connect(self._show_scan_folders)
        header_status_row.addWidget(scan_folders_btn)
        layout.addLayout(header_status_row)

        # A real QButtonGroup/QRadioButton set — added 2026-09-26, direct
        # request: "the process case dialog should have a radiobutton
        # group for the 3 tiers and default to tier 1 if not already
        # run[;] a user can then decide to upgrade." Previously this was
        # a set of manually-exclusive QCheckBoxes with NO default
        # selection, per a real Qt quirk found and worked around at the
        # time: an exclusive-group radio button couldn't be reliably
        # programmatically unchecked back to "nothing selected" from
        # within its own click handler (confirmed by direct testing —
        # QButtonGroup.checkedId() kept reporting the just-clicked id
        # regardless, even deferred via QTimer.singleShot). That quirk
        # only mattered because the old design needed a genuine "nothing
        # chosen yet" state; this new design never does — there is
        # ALWAYS a default selection (the lowest tier not yet run, Tier 1
        # for a fresh case), so a real radio group works cleanly:
        # switching the checked button to a DIFFERENT valid tier (as
        # opposed to unchecking to nothing) is a normal, reliable
        # QButtonGroup operation. All three tiers are always shown, not
        # just the remaining upgrades — one already run is disabled and
        # labeled "(already run)" for context, rather than disappearing,
        # so the group reads as the case's whole progression at a glance.
        self._tier_radios_container = QVBoxLayout()
        layout.addLayout(self._tier_radios_container)
        self._tier_button_group = QButtonGroup(self)
        self._tier_button_group.setExclusive(True)
        self._tier_radios: dict[int, QRadioButton] = {}
        self._selected_upgrade_tier = 0
        self._current_tier = 0
        self._rebuild_tier_upgrade_ui()

        self._chk_nested = QCheckBox("Unpack archives (zip, gzip) in the review locations")
        self._chk_nested.setChecked(False)
        self._chk_nested.setToolTip(
            "Finds archive files in app containers, iCloud/Files, Mail and SMS "
            "locations\nand unpacks every one, so search, parsers and the media "
            "stages see their files.\nLeft packed: app developer content (Lottie "
            "animations, Android libraries), listed in the log.\n"
            "An archive that would unpack to over 20 GB, or over 1000 times its size, "
            "or fill the case drive, is not unpacked and is listed as failed.\n"
            "Archives with a wrong or missing extension are found by the "
            "header scan, which runs first. Folders on the ignore list are "
            "not unpacked.")
        layout.addWidget(self._chk_nested)

        # Embedded-media sweep (added 2026-09-22, see app/embedded_media_scan.py
        # and CLAUDE.md's own "Embedded-media sweep" Conventions entry).
        # Placed here, right after archive extraction, and run LAST in the
        # operation chain (_continue_after_nested) per direct instruction —
        # so a database or plist that only existed inside a nested archive
        # just extracted above is already visible to this scan by the time
        # it runs, never missed because it ran first.
        self._chk_embedded_media = QCheckBox(
            "Scan databases, property lists and web cache records for embedded media")
        self._chk_embedded_media.setChecked(False)
        self._chk_embedded_media.setToolTip(
            "Finds image/video content embedded inside SQLite BLOB cells and "
            "plist NSData values, across every SQLite database and plist file "
            "in the archive (or just app/user-accessible areas, per the scope "
            "below) — including content recovered from freed pages, in-page "
            "freeblocks, and WAL history, not just what's currently live.\n"
            "Also opens browser web cache records (Chrome and other Chromium "
            "apps: <hash>_0 and <hash>_s files) and shows the cached picture "
            "or video as a child of the record, with its Source URL.\n"
            "Runs AFTER archive extraction above, so a database or plist that "
            "only existed inside a nested archive is included too.")
        layout.addWidget(self._chk_embedded_media)

        embedded_scope_row = QHBoxLayout()
        embedded_scope_row.setContentsMargins(22, 0, 0, 0)
        self._embedded_scope_group = QButtonGroup(self)
        self._rb_embedded_scope_app = QRadioButton("App/user-accessible areas only")
        self._rb_embedded_scope_all = QRadioButton("Whole user partition (exhaustive)")
        self._rb_embedded_scope_app.setChecked(True)
        self._embedded_scope_group.addButton(self._rb_embedded_scope_app, 0)
        self._embedded_scope_group.addButton(self._rb_embedded_scope_all, 1)
        embedded_scope_row.addWidget(self._rb_embedded_scope_app)
        embedded_scope_row.addWidget(self._rb_embedded_scope_all)
        embedded_scope_row.addStretch()
        layout.addLayout(embedded_scope_row)

        self._embedded_scope_label = QLabel()
        self._embedded_scope_label.setWordWrap(True)
        self._embedded_scope_label.setStyleSheet("color: grey; padding-left: 22px;")
        layout.addWidget(self._embedded_scope_label)

        # Known-noise skip list — added 2026-09-24, direct request: "we
        # are reviewing some big db and it can take a while to check
        # them but there are some db that either have no media file and
        # are unlikely to ever have any... [or] will never be of use...
        # i would like a list of sqlite db that are not worth looking
        # at." See app/embedded_media_skip_list.py for the store itself
        # (a global, hand-editable list — an examiner builds it up over
        # time from real casework, it's never auto-populated). Checked
        # by default since the whole point is to save time on a database
        # already confirmed not worth scanning.
        embedded_skip_row = QHBoxLayout()
        embedded_skip_row.setContentsMargins(22, 0, 0, 0)
        self._chk_embedded_media_skip_list = QCheckBox(
            "Skip databases/property lists on the known-noise list")
        self._chk_embedded_media_skip_list.setChecked(True)
        self._chk_embedded_media_skip_list.setToolTip(
            "Excludes any file matching an entry you've added to the "
            "known-noise list — a database confirmed to either hold no "
            "embedded media at all, or only ever app/UI graphics (icons, "
            "launcher art) with no evidentiary value. Uncheck to scan "
            "everything regardless of this list.")
        embedded_skip_row.addWidget(self._chk_embedded_media_skip_list)
        self._embedded_skip_list_btn = QPushButton("View/Edit List…")
        self._embedded_skip_list_btn.clicked.connect(self._show_embedded_media_skip_list_dialog)
        embedded_skip_row.addWidget(self._embedded_skip_list_btn)
        embedded_skip_row.addStretch()
        layout.addLayout(embedded_skip_row)

        for rb in (self._rb_embedded_scope_app, self._rb_embedded_scope_all):
            rb.toggled.connect(self._update_embedded_scope_label)
        self._chk_embedded_media.toggled.connect(self._on_embedded_media_toggled)
        self._on_embedded_media_toggled(False)   # scope controls start hidden

        # LevelDB/IndexedDB indexing for Keyword Search — moved
        # 2026-10-12 from an automatic QTimer.singleShot fired right
        # after case load into this explicit, checked-by-default stage
        # — direct request: "the leveldb processing that is do[ne] is
        # started after the data is loaded into the gui and at the same
        # time that the process dialog opens[;] can we instead have it
        # as an option in the process case and have [it] ticked on...
        # like media [meta]data processing." It used to race the
        # Process Case dialog opening for a brand-new case, competing
        # for the same CPU/UI thread as whatever the examiner just
        # asked that dialog to do. Runs FIRST among the new/moved
        # stages (before the header scan) — unlike media metadata,
        # nothing else in this chain needs it to have run first, and it
        # doesn't need anything else to have run first either.
        self._chk_leveldb = QCheckBox(
            "Index LevelDB/IndexedDB folders for Keyword Search")
        # Ticked only until a complete indexing pass is on record (owner
        # request, 2026-11-01: a stage done once starts unticked; tick it to
        # redo). Re-ticked by a run that unpacks new archives.
        self._chk_leveldb.setChecked(not self._leveldb_index_on_record())
        self._chk_leveldb.setToolTip(
            "Indexes every LevelDB/IndexedDB folder (Chrome/WebKit local "
            "storage, app caches, etc.) not already covered so Keyword "
            "Search can find records inside them. Unticking this just "
            "means Keyword Search runs with whatever coverage this case "
            "already has — run it again later from here at any time.")
        layout.addWidget(self._chk_leveldb)

        # Media metadata (EXIF / video info) — added 2026-10-11, direct
        # request: "i kind of think i should just do a media pass after
        # the header check via type i.e. pic[t]ure, png and video[,] get
        # all the exif and add it as ad[d]itional columns in the
        # browser." Runs LAST (after header scan, nested-archive
        # extraction, and the embedded-media sweep above — "for the zips
        # and embe[d]ded it should be done as part of the process like
        # the header review"), scoped the SAME in-scope-for-processing
        # way the header scan already is (see
        # _collect_media_metadata_candidates — direct correction: "we
        # are only doing this in the [folders] that are marked as place
        # to include"). Checked by default — direct instruction ("lets
        # make it that it is a[u]tomat[ic]ly tick[ed] but the user can
        # untick it if they want") — real cost confirmed low (benchmarked
        # against real archive data before shipping this: ~0.6ms/image,
        # ~12ms/video, and a lazy zip-slice reader so a large video's
        # metadata read touches only the bytes it actually needs, not
        # the whole file).
        self._chk_media_metadata = QCheckBox(
            "Extract media metadata (EXIF / video info) into new File Browser columns")
        # Same rule as LevelDB above: ticked until a complete run is on record.
        self._chk_media_metadata.setChecked(not self._media_metadata_on_record())
        self._chk_media_metadata.setToolTip(
            "Reads EXIF (photos) and container metadata (videos) — taken "
            "date, camera, GPS, duration, dimensions, software — for "
            "every Picture/Graphic/Video file in the folders marked for "
            "processing (same scope as the header scan), plus any "
            "already-extracted nested-archive and embedded-media files. "
            "Shown as new \"(EXIF)\" columns in the File Browser.")
        layout.addWidget(self._chk_media_metadata)

        # Duplicate detection (app/duplicate_scan.py) — added 2026-10-16,
        # direct request, runs as the new LAST stage (after media
        # metadata — see DuplicateDetectionWorker's own docstring for
        # why appending was simplest). Checked by default, same
        # "automatically ticked but the user can untick it" convention
        # as media metadata above — real cost is low because size+CRC32
        # (both free, already parsed from the central directory) filter
        # the archive down to real candidates BEFORE any file is
        # actually read; MD5 only ever runs on that much smaller set.
        self._chk_dedup = QCheckBox(
            "Detect duplicate files (size + CRC32, MD5-confirmed) into new File Browser columns")
        # Ticked for a fresh case; starts unticked once a COMPLETE run's
        # results are on record — same convention as "Check data
        # integrity" above. Direct request, 2026-10-20: the archive never
        # changes, so a later Process Case run (e.g. a header-scan tier
        # upgrade) shouldn't silently redo it. See
        # _dedup_results_on_record for why the run log alone isn't enough.
        self._chk_dedup.setChecked(not self._dedup_results_on_record())
        # Only groups holding a picture or video are read to confirm (what
        # Hide Duplicates, the User Media count, bookmarks and the Timeline
        # use); the others are listed as possible duplicates. 2026-11-22:
        # IOS17 16,678 files to read instead of 161,934.
        self._chk_dedup_media_only = QCheckBox(
            "    Confirm only groups with a picture or video (faster; the rest are shown as possible duplicates)")
        self._chk_dedup_media_only.setChecked(True)
        self._chk_dedup_media_only.setToolTip(
            "Files with the same size and CRC32 are possible duplicates. Reading them to confirm\n"
            "takes time; the duplicate features (Hide Duplicates, User Media count, bookmarks,\n"
            "Timeline) only use pictures and videos. Untick to confirm every group.")
        self._chk_dedup.toggled.connect(self._chk_dedup_media_only.setEnabled)
        self._chk_dedup_media_only.setEnabled(self._chk_dedup.isChecked())
        self._chk_dedup.setToolTip(
            "Groups files by size and CRC32 (free — already read from the "
            "zip's own central directory) across the WHOLE archive, then "
            "MD5-hashes only the files inside a multi-member group to "
            "confirm they are genuinely byte-identical (CRC32 alone can "
            "coincidentally collide between unrelated files). On GrayKey "
            "archives (and new-layout Cellebrite iOS), files already "
            "proven identical by a shared inode skip the MD5 read "
            "entirely — a real hardlink IS the same file, no hash needed. "
            "On GrayKey archives, files whose SHA-256 GrayKey recorded at "
            "acquisition are grouped on that hash with no reads at all. "
            "Shown as new \"Duplicate Count\" and \"MD5\" columns in the "
            "File Browser, present only for files confirmed to have a "
            "real duplicate elsewhere in the archive.")
        layout.addWidget(self._chk_dedup)
        layout.addWidget(self._chk_dedup_media_only)

        # Stats block
        self._stats_label = QLabel()
        self._stats_label.setWordWrap(True)
        layout.addWidget(self._stats_label)

        # Progress / status. Word-wrap added 2026-09-22 alongside the
        # wider/taller dialog above — the embedded-media scan's own
        # per-file progress line (file name + running picture/video
        # tally) routinely runs longer than a single line comfortably
        # fits, and this label previously had no wrap at all.
        # The integrity check runs beside the other stages
        # (_start_integrity_check), so it has its own line.
        self._integrity_label = QLabel()
        self._integrity_label.setWordWrap(True)
        self._integrity_label.setVisible(False)
        layout.addWidget(self._integrity_label)
        # Duplicate detection runs beside the stages after unpacking
        # (_start_dedup_beside), so it has its own line too.
        self._dedup_label = QLabel()
        self._dedup_label.setWordWrap(True)
        self._dedup_label.setVisible(False)
        layout.addWidget(self._dedup_label)
        self._dedup_pending = False
        self._dedup_beside = False
        self._finish_after_dedup = False
        self._status_label = QLabel()
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)
        self._finish_after_integrity = False
        self._integrity_pending = False    # started, its done() not handled yet

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._run_btn = QPushButton("Run")
        self._run_btn.clicked.connect(self._run_operations)
        btn_row.addWidget(self._run_btn)
        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.setVisible(False)
        self._cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(self._cancel_btn)
        self._close_btn = QPushButton("Close")
        self._close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

        self._refresh_stats()
        if preselect_nested:
            self._chk_nested.setChecked(True)
        if auto_archive_selection and self._scan_complete():
            # Came from keyword search with the scan already done — jump
            # straight to the archive-selection step.
            self._chk_integrity.setChecked(False)
            self._chk_nested.setChecked(True)
            QTimer.singleShot(0, self._run_operations)
        # preselect_header_scan/preselect_embedded_media — the new-case flow's
        # own defaults (see FastZipBrowser._open_process_dialog_for_new_case)
        # — tick the boxes but deliberately never auto-run; the examiner
        # reviews and clicks Run themselves.
        if preselect_header_scan and 2 in self._tier_radios and self._tier_radios[2].isEnabled():
            self._tier_radios[2].setChecked(True)
        if preselect_embedded_media:
            self._chk_embedded_media.setChecked(True)

    # ── Stats display ─────────────────────────────────────────────────────────

    def _load_last_run(self) -> dict | None:
        if not self._case_dir:
            return None
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return load_last_run(db, self._RUN_TYPE)
        except Exception:
            return None

    def _load_last_integrity_run(self) -> dict | None:
        if not self._case_dir:
            return None
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return load_last_run(db, self._RUN_TYPE_INTEGRITY)
        except Exception:
            return None

    def _load_integrity_history(self) -> list[dict]:
        if not self._case_dir:
            return []
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return load_run_history(db, self._RUN_TYPE_INTEGRITY)
        except Exception:
            return []

    def _refresh_integrity_status(self):
        last = self._load_last_integrity_run()
        if last is None:
            self._integrity_label.setText(
                "<i>No data integrity check recorded.</i>")
            self._integrity_hist_btn.setVisible(False)
            return
        run_at  = _format_tool_ts_local(last['run_at'])
        passed  = (last['output_rows'] or 0) > 0
        verdict = ("<span style='color:#2e7d32'>Passed</span>" if passed else
                   "<span style='color:#c62828'>⚠ FAILED — data may be "
                   "compromised</span>")
        self._integrity_label.setText(
            f"<b>Last check:</b> {run_at} — {verdict}")
        self._integrity_hist_btn.setVisible(True)

    def _show_scan_folders(self):
        try:
            android = self._adapter.is_android(self._folder_map)
        except Exception:
            android = None
        _show_scan_folders_dialog(self, self._adapter, android)

    def _show_integrity_history(self):
        history = self._load_integrity_history()
        dlg = QDialog(self)
        dlg.setWindowTitle("Data Integrity Check History")
        dlg.setMinimumSize(620, 280)
        lay = QVBoxLayout(dlg)
        tree = QTreeWidget()
        tree.setHeaderLabels(["Checked At", "Result", "Computed SHA256"])
        tree.setRootIsDecorated(False)
        tree.setAlternatingRowColors(True)
        for run in history:
            passed = (run['output_rows'] or 0) > 0
            notes  = run['notes'] or ''
            sha    = ''
            m = re.search(r'sha256=([0-9a-f]{64})', notes)
            if m:
                sha = m.group(1)
            item = QTreeWidgetItem([
                _format_tool_ts_local(run['run_at']),
                "Passed" if passed else "FAILED",
                sha,
            ])
            if not passed:
                item.setForeground(1, QColor('#c62828'))
            tree.addTopLevelItem(item)
        for col in range(3):
            tree.resizeColumnToContents(col)
        lay.addWidget(tree)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)
        dlg.exec()

    def _load_nested_archives_summary(self) -> list[dict]:
        if not self._case_dir:
            return []
        try:
            with closing(_open_cache_db(self._case_dir)) as db:
                return load_nested_archives(db)
        except Exception:
            return []

    def _refresh_stats(self):
        if not hasattr(self, '_stats_label'):
            # _rebuild_tier_upgrade_ui's own initial call (from __init__)
            # now programmatically selects a default tier radio — added
            # 2026-09-26 — which fires _on_process_tier_toggled ->
            # _refresh_stats before _stats_label exists yet (it's built
            # later in __init__). Harmless no-op here: __init__'s own
            # final _refresh_stats() call, after every widget exists,
            # renders the correct state either way.
            return
        last = self._load_last_run()

        lines = []
        if self._selected_upgrade_tier > 0:
            if self._candidate_count is None:
                lines.append("<b>Files this upgrade will scan:</b> counting…")
            else:
                lines.append(f"<b>Files this upgrade will scan:</b> {self._candidate_count:,}")

        if last is None:
            lines.append("No previous header scan recorded.")
        else:
            run_at   = _format_tool_ts_local(last['run_at'])
            scanned  = last['processed'] or 0
            changed  = last['output_rows'] or 0
            lines.append(
                f"<b>Header scan:</b> {run_at} — "
                f"{scanned:,} scanned, {changed:,} types identified"
            )
            if not last['complete']:
                lines.append(
                    "<i>⚠ Previous scan was incomplete. "
                    "Re-running will clear previous results and start fresh.</i>"
                )

        self._refresh_integrity_status()

        nested = self._load_nested_archives_summary()
        if nested:
            last_at = max(r['processed_at'] for r in nested).replace('T', ' ')
            lines.append(
                f"<b>Nested archives extracted:</b> {len(nested):,} — "
                f"last run {last_at}"
            )
            # Set by a run that unpacked new archives (_on_nested_done); the
            # progress line it was first shown on is overwritten by later stages.
            if getattr(self, '_unpacked_check_line', ''):
                lines.append(self._unpacked_check_line)
        else:
            lines.append("No nested archives extracted yet.")

        # Duplicate detection status — added 2026-10-16, direct request:
        # "again at the bottom of this dialog i want a bit of text to
        # indicate that it is done or not." Same shape as the header-scan
        # block above (last['complete'] drives the same "re-running will
        # start fresh" warning).
        dedup_last = self._load_last_dedup_run()
        if dedup_last is None:
            lines.append("No duplicate detection recorded yet.")
        else:
            run_at = _format_tool_ts_local(dedup_last['run_at'])
            n_files = dedup_last['output_rows'] or 0
            n_groups = re.search(r'(\d+) group', dedup_last['notes'] or '')
            n_groups = n_groups.group(1) if n_groups else '0'
            lines.append(
                f"<b>Duplicate detection:</b> {run_at} — "
                f"{n_files:,} file(s) in {n_groups} group(s) confirmed"
            )
            if not dedup_last['complete']:
                lines.append(
                    "<i>⚠ Previous duplicate detection was cancelled before "
                    "finishing. Re-running will clear previous results and "
                    "start fresh.</i>"
                )
            elif dedup_last.get('later_cancelled'):
                lines.append(
                    "<i>A later run was cancelled and saved nothing; these are "
                    "the results of the last complete run.</i>"
                )

        self._stats_label.setText("<br>".join(lines))

    def _dedup_results_on_record(self) -> bool:
        """True when the last duplicate-detection run completed AND its
        results are still present. The run log lives in caseresults.db
        but the results live in casecache.db, a reconstructable cache
        that is deleted and recreated on a schema change — trusting the
        log alone would leave the box unticked with no results to show.
        A complete run that genuinely found no duplicates (output_rows
        0) counts as on record."""
        run = self._load_last_dedup_run()
        if not run or not run['complete']:
            return False
        if not run['output_rows']:
            return True
        try:
            with closing(_open_cache_db(self._case_dir)) as db:
                return count_duplicate_groups(db) > 0
        except Exception:
            return False

    _STAGE_NAMES = {process_stages.STAGE_LEVELDB: 'LevelDB indexing',
                    process_stages.STAGE_MEDIA_METADATA: 'EXIF/video metadata',
                    process_stages.STAGE_DUPLICATES: 'duplicates',
                    process_stages.STAGE_EMBEDDED_MEDIA: 'embedded media'}

    def _stage_checkbox(self, stage: str):
        """The checkbox of a process_stages stage key."""
        return {process_stages.STAGE_LEVELDB: self._chk_leveldb,
                process_stages.STAGE_MEDIA_METADATA: self._chk_media_metadata,
                process_stages.STAGE_DUPLICATES: self._chk_dedup,
                process_stages.STAGE_EMBEDDED_MEDIA: self._chk_embedded_media}[stage]

    def _leveldb_index_on_record(self) -> bool:
        """process_stages.leveldb_index_on_record for this case."""
        return process_stages.leveldb_index_on_record(self._case_dir)

    def _media_metadata_on_record(self) -> bool:
        """process_stages.media_metadata_on_record for this case."""
        return process_stages.media_metadata_on_record(self._case_dir)

    def _embedded_media_on_record(self) -> bool:
        """process_stages.embedded_media_on_record for this case."""
        return process_stages.embedded_media_on_record(self._case_dir)

    def _load_last_dedup_run(self) -> dict | None:
        if not self._case_dir:
            return None
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                history = load_run_history(db, self._RUN_TYPE_DEDUP)
        except Exception:
            return None
        if not history:
            return None
        # A cancelled run saves nothing (DuplicateDetectionWorker.run), so
        # the results on record are the last complete run's.
        done = next((h for h in history if h['complete']), None)
        if done is None:
            return history[0]                    # only cancelled runs
        if not history[0]['complete']:
            done = dict(done, later_cancelled=True)
        return done

    # ── Case folder browse ────────────────────────────────────────────────────

    def _browse_case(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Case Folder",
                                                  self._case_edit.text())
        if not folder:
            return
        has_sidecar = _cd_sidecar_hash(self._zip_path, folder) is not None
        if not has_sidecar:
            btn = QMessageBox.question(
                self, "New Case Folder",
                f"The selected folder does not contain any existing case data "
                f"for this archive:\n\n{folder}\n\n"
                "Are you sure you want to use this as the case folder?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if btn != QMessageBox.StandardButton.Yes:
                return
        elif not _do_path_change_check(self, self._zip_path, folder):
            return   # mismatch — error shown, keep current case folder
        self._case_dir = folder
        self._case_edit.setText(folder)
        self._rebuild_tier_upgrade_ui()
        self._refresh_stats()

    # ── Operations ────────────────────────────────────────────────────────────

    def _scan_complete(self) -> bool:
        last = self._load_last_run()
        return last is not None and bool(last.get('complete'))

    def _load_current_header_tier(self) -> int:
        """0 if genuinely unknown (a legacy case predating this feature, no
        case_dir yet, or a scan that's still running in the background) —
        every tier 1/2/3 is then still offered as a fresh choice.
        Otherwise the tier this case's `header_types` cache is actually
        COMPLETE for (case_settings, key 'header_scan_complete_tier') —
        deliberately NOT the same as 'header_scan_tier' (see that key's
        own comment at its write site): a real race was found and fixed
        here — 'header_scan_tier' is persisted the MOMENT a tier is
        chosen, before its scan has even started, specifically so the
        banner can show the examiner's choice immediately even while a
        large Tier 3 scan is still running. Reading that same optimistic
        value here to decide whether the underlying data is trustworthy
        (available upgrades, and _show_archive_selection's own unscoped
        discovery) would answer both wrong while a scan is in flight —
        confirmed directly: opening this dialog (or checking "Find and
        select archives") shortly after choosing Tier 3 at case creation,
        before its background scan finished, showed archives outside
        scan_folders() as still 'Other' and silently excluded, exactly
        because the scan simply hadn't reached them yet despite the tier
        already reading '3'. See TODO.md item 20/21."""
        if not self._case_dir:
            return 0
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return int(load_case_setting(db, 'header_scan_complete_tier', '0'))
        except Exception:
            return 0

    def _rebuild_tier_upgrade_ui(self):
        """(Re)builds the tier radio group for whatever tier is currently
        persisted for self._case_dir — called once from __init__ and
        again from _browse_case, since switching case folders can
        genuinely switch which tiers are still available to upgrade to
        (a different case may already be further along).

        All three tiers are always shown; a tier already run is disabled
        and labeled "(already run)" rather than omitted, so the group
        reads as the case's whole progression, not just a menu of
        upgrades. Direct follow-up, 2026-09-26: "if teir 1 has already
        been run it should be greyed out but also selected[;] this
        should also be tru[e] if te[i]r 2 is run both 1 and 2 grey out
        and 2 selected and if all then all 3 grey out and tier 3
        selected." — the HIGHEST already-run tier is both disabled AND
        checked, reflecting current status at a glance, not just left
        unchecked; the user then moves the selection to a higher,
        enabled tier to actually request an upgrade. For a never-scanned
        case (current_tier 0), Tier 1 is the default instead — enabled
        and checked, a real actionable choice, not just status."""
        for rb in self._tier_radios.values():
            self._tier_button_group.removeButton(rb)
            rb.deleteLater()
        while self._tier_radios_container.count():
            self._tier_radios_container.takeAt(0)   # only ever holds these radio buttons

        self._current_tier = self._load_current_header_tier()
        # Is the HIGHEST already-run tier's own "complete" claim actually
        # backed by real coverage? Added 2026-10-10, direct report: a
        # case's 'complete' flag can claim a tier is done while most of
        # its real candidates were never scanned (see
        # _header_scan_staleness's own docstring). Only the highest tier
        # needs checking — a LOWER already-run tier is always subsumed by
        # a genuinely-complete higher one, and if the highest is itself
        # stale, that already covers everything beneath it too.
        self._current_tier_stale = False
        self._current_tier_gap_count = 0
        if self._current_tier > 0:
            staleness = _header_scan_staleness(self._case_dir, self._tier_counts)
            if staleness is not None:
                _, self._current_tier_stale, _cur, self._current_tier_gap_count = staleness
        self._selected_upgrade_tier = 0
        self._checked_tier_radio_id = 0
        self._tier_radios = {}
        for t in (2, 3):    # Standard and Everything (Tier 1 no longer offered)
            already_done = t <= self._current_tier
            stale_highest = already_done and t == self._current_tier and self._current_tier_stale
            label = _HEADER_SCAN_TIER_LABELS[t]
            if stale_highest:
                label = (f"{label} (already run, but {self._current_tier_gap_count:,} "
                         "file(s) may be unscanned — select to rerun)")
            elif already_done:
                label = f"{label} (already run)"
            rb = QRadioButton(label)
            rb.setEnabled(not already_done or stale_highest)
            if stale_highest:
                rb.setStyleSheet(f"color: {ERROR_COLOR};")
            self._tier_button_group.addButton(rb, t)
            self._tier_radios[t] = rb
            self._tier_radios_container.addWidget(rb)
        # Connect AFTER every radio exists, so the default selection below
        # (and any later real click) fires the handler with the full
        # dict/button-group already populated.
        for t, rb in self._tier_radios.items():
            rb.toggled.connect(lambda checked, t=t: self._on_process_tier_toggled(t, checked))
        self._candidate_count = 0
        # The highest already-run tier (status only, disabled) — or
        # Standard as a real, actionable default when nothing (or only the
        # older Tier 1) has run yet.
        default_tier = min(max(self._current_tier, 2), 3)
        # Tier 3 never needs its own confirm gate for this programmatic
        # default selection — only a deliberate user click should ever
        # show that dialog. _tier_building_default is checked (via
        # getattr, so it's safe even before this attribute has ever been
        # set) inside _on_process_tier_toggled.
        self._tier_building_default = True
        try:
            self._tier_radios[default_tier].setChecked(True)
        finally:
            self._tier_building_default = False
        self._update_header_status_label()

    def _load_requested_header_tier(self) -> int:
        """The tier last CHOSEN (written the moment it's picked, before
        its own scan starts) — read here only to detect and warn about a
        scan still running in the background, never to gate a real
        decision (see _load_current_header_tier's own comment for why
        that distinction matters)."""
        if not self._case_dir:
            return 0
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return int(load_case_setting(db, 'header_scan_tier', '0'))
        except Exception:
            return 0

    def _update_header_status_label(self):
        if self._current_tier <= 0:
            text = "No header scan recorded yet for this case."
        else:
            text = f"Current: {_HEADER_SCAN_TIER_LABELS[self._current_tier]}"
        if self._current_tier >= 3:
            text += " — already at the maximum tier, nothing higher to upgrade to."
        requested = self._load_requested_header_tier()
        if requested > self._current_tier:
            text += (f" ⚠ A Tier {requested} scan was requested and is still "
                     "running in the background — archive/type data may be "
                     "incomplete until it finishes.")
        # Stale-completion warning — added 2026-10-10, direct request to
        # also surface this here (not just the red radio label above),
        # same ERROR_COLOR this project converges every "something's
        # wrong" indicator on. Select the highlighted radio below to
        # rerun it.
        if getattr(self, '_current_tier_stale', False):
            text += (f' <span style="color:{ERROR_COLOR}; font-weight:bold;">'
                     f'⚠ {self._current_tier_gap_count:,} candidate file(s) under this '
                     'tier may never have been scanned — select the highlighted tier '
                     'below to rerun it.</span>')
        self._header_status_label.setText(text)

    def _on_process_tier_toggled(self, tier_id: int, checked: bool):
        """The tier radio group's one connected slot — see
        _rebuild_tier_upgrade_ui's own docstring for the design (a real
        QButtonGroup/QRadioButton set, replacing the earlier manually-
        exclusive checkboxes). QButtonGroup's own exclusivity means the
        previously-checked radio fires toggled(False) and the new one
        fires toggled(True) — only the latter matters here. Tier 3 gets
        the same shared confirm gate as CaseSettingsDialog's own picker
        (_confirm_tier3), but only for a deliberate user click — never
        for the programmatic default selection _rebuild_tier_upgrade_ui
        makes on open (see its own _tier_building_default flag).

        tier_id <= self._current_tier means this is an already-run tier's
        own radio, checked only to show current status at a glance (see
        _rebuild_tier_upgrade_ui) — never a real upgrade request, so
        self._selected_upgrade_tier stays/becomes 0 and no candidate
        count is computed for it. EXCEPT when tier_id is the highest
        tier AND it's flagged stale (self._current_tier_stale) — added
        2026-10-10: that radio is deliberately left ENABLED precisely so
        selecting it again starts a real rerun, not just a status
        re-display — see _rebuild_tier_upgrade_ui's own handling of
        stale_highest for why it's the only already-run tier this can
        ever apply to."""
        if not checked:
            return
        if (tier_id == 3 and not getattr(self, '_tier_building_default', False)
                and not _confirm_tier3(self)):
            # Revert to whichever radio was actually checked before this
            # click — a normal "select a different valid button"
            # operation, not the unreliable "uncheck back to nothing"
            # case a plain QRadioButton can't do. Tracked separately from
            # self._selected_upgrade_tier (below), since that's 0 both
            # "nothing chosen" and "the checked radio is just status" —
            # a real, previously-checked radio always exists by the time
            # a user can click Tier 3 here.
            prev = self._checked_tier_radio_id
            if prev and prev in self._tier_radios:
                self._tier_radios[prev].setChecked(True)
            return
        self._checked_tier_radio_id = tier_id
        stale_rerun = tier_id == self._current_tier and self._current_tier_stale
        if tier_id <= self._current_tier and not stale_rerun:
            self._selected_upgrade_tier = 0
            self._candidate_count = 0
            self._refresh_stats()
            return
        self._selected_upgrade_tier = tier_id
        # Deliberately just a COUNT here, not a file-path list — matching
        # Tier 1's own always-been-count-only display (see _refresh_stats'
        # "Files this upgrade will scan: N" line and _on_header_progress's
        # own live countdown once the scan actually runs). A per-path
        # list was tried and explicitly walked back per direct feedback:
        # the two tiers should behave the same way Tier 1 already did,
        # not gain an extra widget Tier 1 never had.
        self._candidate_count = self._tier_file_count(tier_id)
        if self._candidate_count is None and tier_id == 3 and self._request_tier3_count_fn:
            self._request_tier3_count_fn()   # arrives through set_tier_counts
        self._refresh_stats()

    def _tier_file_count(self, tier: int) -> int | None:
        """Files *tier* will read, or None while the background count runs
        (or, for Tier 3, until it is asked for)."""
        if self._tier_counts is None:
            return None
        return self._tier_counts['files'].get(tier)

    def set_tier_counts(self, tier_counts: dict) -> None:
        """The main window's background count arrived while this dialog was
        open. Mid-run only the number is kept (rebuilding the radios would
        reset the tier the run is using); otherwise the radios are rebuilt,
        since the stale warning depends on it, and the examiner's choice is
        put back."""
        self._tier_counts = tier_counts
        if not self._run_btn.isEnabled():
            return
        chosen = self._checked_tier_radio_id
        self._rebuild_tier_upgrade_ui()
        rb = self._tier_radios.get(chosen)
        if rb is not None and rb.isEnabled() and not rb.isChecked():
            self._tier_building_default = True   # no Tier 3 confirm: already confirmed
            try:
                rb.setChecked(True)
            finally:
                self._tier_building_default = False
        self._refresh_stats()

    def _on_embedded_media_toggled(self, checked: bool):
        """Scope radios + coverage label + skip-list controls are only
        meaningful once the scan itself is actually selected — hidden
        otherwise, same "don't show a choice that doesn't apply yet"
        convention the header-scan tier's own coverage label already
        follows."""
        self._rb_embedded_scope_app.setVisible(checked)
        self._rb_embedded_scope_all.setVisible(checked)
        self._embedded_scope_label.setVisible(checked)
        self._chk_embedded_media_skip_list.setVisible(checked)
        self._embedded_skip_list_btn.setVisible(checked)
        if checked:
            self._update_embedded_scope_label()
            self._grow_to_fit()

    def _grow_to_fit(self):
        """Ticking the embedded-media scan shows four more rows; at the
        dialog's fixed height Qt squashed the tier radios to a few pixels
        each. Grow to the preferred height instead (never shrink, never
        past the screen)."""
        self.layout().activate()
        want = self.sizeHint().height()
        screen = self.screen().availableGeometry().height() if self.screen() else want
        want = min(want, screen - 40)
        if self.height() < want:
            self.resize(self.width(), want)

    def _update_embedded_scope_label(self):
        """Direct instruction: "clearly indicate the current head tier
        level and indicate what it means" was about the Search Coverage
        dialog, but the SAME principle applies here — state plainly what
        the chosen scope covers and, just as importantly, that deleted-
        content recovery (freed pages/freeblocks/WAL history) is always
        included regardless of scope, never a separate silent toggle."""
        if self._rb_embedded_scope_all.isChecked():
            text = ("Covers: every SQLite database, plist and web cache "
                    "record in the entire archive, including OS/system areas.")
        else:
            text = ("Covers: SQLite databases, plists and web cache records everywhere "
                    "except the folders that hold no user data — the same as the header "
                    "scan and User Media — minus the ignore list.")
        text += (" Includes content recovered from freed pages, in-page "
                "freeblocks, and WAL history, not just what's currently live.")
        self._embedded_scope_label.setText(text)

    def _run_operations(self):
        upgrade_tier  = self._selected_upgrade_tier   # 0 if none picked
        run_scan      = upgrade_tier > 0
        run_integrity = self._chk_integrity.isChecked()
        if (not run_integrity and not run_scan
                and not self._chk_nested.isChecked()
                and not self._chk_embedded_media.isChecked()
                and not self._chk_media_metadata.isChecked()
                and not self._chk_leveldb.isChecked()
                and not self._chk_dedup.isChecked()):
            self._status_label.setText("Nothing to do — no operations selected.")
            return
        self._run_btn.setEnabled(False)
        self._close_btn.setEnabled(False)
        self._cancel_btn.setVisible(True)
        self._cancel_btn.setEnabled(True)
        self._scan_cancelled = False
        self._cancel_all = False
        self._integrity_cancelled = False
        self._status_label.setText("")
        self._post_integrity_scan = run_scan
        self._pending_upgrade_tier = upgrade_tier if run_scan else 0
        self._run_integrity = run_integrity
        self._finish_after_integrity = False
        self._dedup_beside = self._dedup_pending = self._finish_after_dedup = False
        self._dedup_label.setVisible(False)
        cpu = _apply_worker_processes()     # the counts the stages will use, for the log
        self._stage_log = stage_timing.StageLog(self._case_dir, _worker_setting_text())
        self._stage_failures = []
        self._start_stage_host(cpu)
        self._wait_for_case_open()

    def _start_stage_host(self, cpu: int) -> None:
        """The run's stages go to a process of their own (stage_host): in
        this one they shared the window's interpreter lock and stalled it
        1-6 s at a time (IOS17, 2026-12-08). Started now, its imports run
        while the case finishes opening; if it cannot start, the stages run
        on threads here as before."""
        self._close_stage_host()
        try:
            self._host = stage_host.StageHost.start(
                {'cpu': cpu, 'disk': process_stages.DISK_PROCESSES})
        except stage_host.HostUnavailable as exc:
            startup_log.message('warning', f"Process Case: no stage process ({exc})")
            self._host = None

    def _close_stage_host(self) -> None:
        host, self._host = getattr(self, '_host', None), None
        if host is not None:
            host.close_later()

    def _on_stage_failed(self, stage: str, text: str) -> None:
        """A stage ended without its result (its process ended, or it
        raised): said in the status line now and kept for the end of the
        run, never shown as a normal finish."""
        line = f"{stage} did not finish: {text}. What it saved before is kept; run it again."
        self._stage_failures.append(line)
        self._status_label.setText(line)

    def _stage_begin(self, name: str) -> None:
        """stage_timing: *name* starts now, the stage before it ends."""
        log = getattr(self, '_stage_log', None)
        if log is not None:
            log.begin(name)

    def _wait_for_case_open(self):
        """Start the first stage only once the case-open jobs are done.
        Run pressed straight after a case opened used to start the stages
        while those were still running (IOS17: ~12 s of Python work on four
        background threads), so both shared one Python lock and the window
        stalled for up to 1.3 s at a time (measured 2026-11-03)."""
        self._waiting_for_case_open = False
        if self._scan_cancelled or getattr(self, '_cancel_all', False):
            self._status_label.setText("Cancelled before any stage started.")
            self._finish_operations()
            return
        busy = self._load_jobs_running_fn() if self._load_jobs_running_fn else []
        if busy:
            self._waiting_for_case_open = True    # keeps the dialog open (closeEvent)
            self._status_label.setText(
                "Waiting for the case to finish opening ("
                + ", ".join(busy) + ")…")
            QTimer.singleShot(200, self._wait_for_case_open)
            return
        self._status_label.setText("")
        if self._run_integrity:
            self._start_integrity_check()
        else:
            self._continue_after_integrity()

    # Stage order (2026-11-01): integrity -> header scan -> nested archives ->
    # LevelDB indexing -> embedded media -> EXIF -> duplicates. Every stage
    # that reads files comes after unpacking, so it covers the unpacked ones;
    # LevelDB used to run before the header scan.

    def _continue_after_integrity(self):
        if self._stop_all_requested():
            return
        if self._post_integrity_scan:
            self._start_header_scan()
        elif self._chk_nested.isChecked():
            self._show_archive_selection()
        else:
            self._continue_after_nested()

    def _start_leveldb_stage(self):
        self._start_dedup_beside()
        if self._chk_leveldb.isChecked() and self._leveldb_coverage_fn and self._leveldb_index_fn:
            self._start_leveldb_indexing()
        else:
            self._continue_after_leveldb_indexing()

    def _start_leveldb_indexing(self):
        self._stage_begin('leveldb_index')
        self.leveldb_indexing_started.emit()
        _, unindexed = self._leveldb_coverage_fn()
        if not unindexed:
            self._status_label.setText(
                "LevelDB/IndexedDB indexing: already fully covered — nothing to do.")
            self.leveldb_indexing_done.emit()
            self._continue_after_leveldb_indexing()
            return
        total = len(unindexed)

        def _progress(done, total_):
            remaining = total_ - done
            if remaining > 0:
                self._status_label.setText(
                    f"Indexing LevelDB/IndexedDB folders for search: "
                    f"{remaining:,} of {total_:,} remaining…")

        def _done(failed=()):
            self._leveldb_indexing_active = False
            self._leveldb_index_failed = list(failed)
            if failed:
                self._status_label.setText(
                    f"Indexed {total - len(failed):,} of {total:,} LevelDB/IndexedDB "
                    f"folder(s) for search; {self._leveldb_failed_text()}")
            else:
                self._status_label.setText(
                    f"Indexed {total:,} LevelDB/IndexedDB folder(s) for search.")
            self.leveldb_indexing_done.emit()
            self._continue_after_leveldb_indexing()

        self._leveldb_indexing_active = True
        # Not in the stage process: each job holds open archive handles
        # (ZipEntry, made by plan_leveldb_search_index), and the decoding
        # is already on worker processes (leveldb_index_job).
        self._leveldb_index_fn(unindexed, on_progress=_progress, on_done=_done,
                              cancel_check=lambda: self._scan_cancelled)

    def _leveldb_failed_text(self) -> str:
        """One line on the folders the last indexing run could not read
        (reasons are in the log). Keyword Search does not cover them; the
        stage stays ticked so the next run tries them again."""
        failed = getattr(self, '_leveldb_index_failed', [])
        names = ", ".join(p.rsplit('/', 1)[-1] for p, _ in failed[:3])
        more = f" and {len(failed) - 3:,} more" if len(failed) > 3 else ""
        return (f"{len(failed):,} could not be read and are not covered by "
                f"Keyword Search ({names}{more}; reasons in Tools ▸ Open Log Folder).")

    def _continue_after_leveldb_indexing(self):
        if self._stop_all_requested():
            return
        if self._chk_embedded_media.isChecked():
            self._start_embedded_media_scan()
        else:
            self._continue_after_embedded_media()

    # ── Data integrity check ──────────────────────────────────────────────────

    def _start_integrity_check(self):
        sidecar, kind, candidates = _integrity_sidecar_path(
            self._zip_path, self._adapter)
        if sidecar is None:
            tried = "\n".join(
                f"  • {os.path.basename(c)}" for c in candidates
                if not c.endswith(('.PDF', '.UFD', '.SHA256')))
            if 'PDF' in kind:
                stem = os.path.splitext(
                    os.path.basename(self._zip_path))[0].split('_', 1)[0]
                if '-' in stem:
                    prefix = stem.split('-', 1)[0] + '-'
                    tried += f"\n  • a .pdf starting with '{prefix}'"
                tried += "\n  • any single .pdf file in the same folder"
            QMessageBox.warning(
                self, "Integrity Check Skipped",
                f"No {kind} was found next to the archive — there is "
                "nothing to check the data against.\n\n"
                f"Looked for:\n{tried}\n\n"
                "The data integrity check was skipped.")
            self._continue_after_integrity()
            return
        if 'PDF' in kind:
            udid_re = re.compile(r'^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}$')
            zip_id = os.path.splitext(
                os.path.basename(self._zip_path))[0].split('_', 1)[0]
            pdf_id = os.path.splitext(
                os.path.basename(sidecar))[0].split('_', 1)[0]
            if (udid_re.match(zip_id) and udid_re.match(pdf_id)
                    and zip_id.lower() != pdf_id.lower()):
                QMessageBox.warning(
                    self, "Integrity Check Skipped",
                    "The GrayKey report found next to the archive belongs to "
                    "a DIFFERENT device:\n\n"
                    f"  Archive UDID: {zip_id}\n"
                    f"  Report UDID:  {pdf_id}\n\n"
                    "The archive cannot be verified against this report.\n"
                    "The data integrity check was skipped.")
                self._continue_after_integrity()
                return
        try:
            self._expected_hashes = _extract_sidecar_hashes(sidecar)
        except OSError as exc:
            QMessageBox.warning(self, "Integrity Check Skipped",
                                f"Could not read {os.path.basename(sidecar)}:\n"
                                f"{exc}\n\nThe data integrity check was skipped.")
            self._continue_after_integrity()
            return
        if not self._expected_hashes:
            QMessageBox.warning(
                self, "Integrity Check Skipped",
                f"No SHA256 value could be found in "
                f"{os.path.basename(sidecar)}.\n\n"
                "The data integrity check was skipped.")
            self._continue_after_integrity()
            return
        # Beside the other stages, not before them (2026-11-18): it reads the
        # whole zip once and nothing else needs its result, but it was a
        # third of an IOS17 run (15.7 of 43.5 s on one core) with every
        # other stage waiting. hashlib and file reads release the GIL.
        self._integrity_label.setText("Hashing archive (SHA256)…")
        self._integrity_label.setVisible(True)
        self._integrity_worker = IntegrityCheckWorker(self._zip_path, host=self._host)
        self._integrity_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("The data integrity hash", t))
        self._integrity_worker.progress.connect(self._on_integrity_progress)
        self._integrity_worker.done.connect(self._on_integrity_done)
        self._integrity_pending = True
        if getattr(self, '_stage_log', None) is not None:
            self._stage_log.begin('integrity_hash', sequential=False)
        self._integrity_worker.start()
        self._continue_after_integrity()

    def _on_integrity_progress(self, done_bytes: int, total: int):
        gb = 1024 ** 3
        pct = (done_bytes / total * 100) if total else 0
        self._integrity_label.setText(
            f"Hashing archive (SHA256): {done_bytes / gb:.1f} / "
            f"{total / gb:.1f} GB ({pct:.0f}%)")

    def _on_integrity_done(self, digest: str):
        self._integrity_pending = False
        if getattr(self, '_stage_log', None) is not None:
            self._stage_log.end('integrity_hash')
        if not digest:
            self._integrity_label.setText(
                "Integrity check cancelled." if getattr(self, '_integrity_cancelled', False)
                else "Integrity check failed — could not read the archive.")
            self._finish_waiting_for_integrity()
            return
        matched = digest in self._expected_hashes
        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    run_id = start_run_log(
                        db, self._RUN_TYPE_INTEGRITY, total=1,
                        notes=f"sha256={digest} "
                              f"{'match' if matched else 'MISMATCH'}")
                    complete_run_log(db, run_id, processed=1,
                                     output_rows=1 if matched else 0)
            except Exception:
                pass
        if matched:
            self._integrity_label.setText(
                "Integrity check passed — SHA256 matches the capture record.")
        else:
            QMessageBox.warning(
                self, "Data Integrity Warning",
                "The SHA256 hash of the FFS archive does NOT match the value "
                "recorded at capture.\n\n"
                f"Computed: {digest}\n\n"
                "The data has changed since it was captured and may be "
                "compromised.")
            self._integrity_label.setText(
                "⚠ Integrity check FAILED — archive hash does not match the "
                "capture record.")
        self._chk_integrity.setChecked(False)
        self._refresh_stats()
        self._finish_waiting_for_integrity()

    def _finish_waiting_for_integrity(self):
        """The other stages ended before the hash: finish now."""
        if self._finish_after_integrity:
            self._finish_after_integrity = False
            self._finish_operations()

    def _start_header_scan(self):
        self._stage_begin('header_scan')
        self._run_id: int | None = None

        if self._case_dir:
            try:
                with closing(_open_cache_db(self._case_dir)) as cache_db:
                    clear_header_types(cache_db)
            except Exception:
                pass
        self.header_types_cleared.emit()

        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as results_db:
                    self._run_id = start_run_log(results_db, self._RUN_TYPE,
                                                 total=self._candidate_count or 0)
            except Exception:
                pass

        self._status_label.setText("Starting header scan…")
        # None if the background count hasn't arrived: the worker's first
        # progress signal (its full candidate count) fills it in.
        self._candidate_count = self._tier_file_count(self._pending_upgrade_tier)
        self._scan_worker = HeaderScanWorker(
            self._zip_path, self._ui_metadata,
            self._adapter,
            delta=self._delta,
            case_dir=self._case_dir,
            tier=self._pending_upgrade_tier,
            host=self._host,
        )
        self._scan_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("The header scan", t))
        self._scan_worker.progress.connect(self._on_header_progress)
        self._scan_worker.done.connect(self._on_header_done)
        self._scan_worker.start()

    def _on_header_progress(self, remaining: int):
        if self._candidate_count is None:
            self._candidate_count = remaining   # first signal: the full count
        self._status_label.setText(
            f"Scanning headers: {remaining:,} files remaining…"
            if remaining > 0 else "Finishing header scan…"
        )

    def _on_header_done(self, results: dict):
        n_found   = len(results)
        n_total   = self._candidate_count or 0
        # a failed scan counts as cancelled: its tier is not reached
        cancelled = self._scan_cancelled or bool(getattr(self._scan_worker, 'failed_text', ''))

        if self._case_dir:
            try:
                # the types were saved by the worker (_save_header_types_now)
                if self._run_id is not None and not cancelled:
                    with closing(_open_results_db(self._case_dir)) as results_db:
                        copies = getattr(self._scan_worker, 'copies_read_once', 0)
                        complete_run_log(
                            results_db, self._run_id, processed=n_total, output_rows=n_found,
                            notes=(f"{copies:,} files proven identical to another copy "
                                   f"(same GrayKey SHA-256 or inode, size and CRC-32) were "
                                   f"read once; each copy has the same result") if copies else None)
                # Persisted here (not left to the main window) since
                # ProcessDialog already owns this exact connection/case_dir
                # at this point — deliberately NOT nested inside the
                # run_id/complete_run_log block above: a missing run_id
                # (start_run_log itself failing) is a separate, unrelated
                # bookkeeping concern from whether the tier upgrade itself
                # actually completed. A cancelled run does NOT count as
                # reaching the upgrade tier, only a real completion does —
                # this scan DOES support real cancellation (unlike the
                # creation-time path), which is exactly why 'cancelled' is
                # checked here at all before writing either key. Both keys
                # get the same value here because this point IS genuine
                # completion for THIS dialog's own run — see
                # _load_current_header_tier's own comment on why the two
                # keys can otherwise diverge (the creation-time path's
                # optimistic write happens far earlier, before its scan
                # even starts).
                if cancelled:
                    # _start_header_scan cleared the earlier results before
                    # this scan began, so no tier is complete any more: the
                    # old one must not stay on record over results that are
                    # partly gone (2026-12-12). The banner says so.
                    with closing(_open_results_db(self._case_dir)) as results_db:
                        save_case_setting(results_db, 'header_scan_tier', '0')
                        save_case_setting(results_db, 'header_scan_complete_tier', '0')
                        save_case_setting(results_db, HEADER_SCAN_STOPPED_KEY, '1')
                elif self._pending_upgrade_tier > 0:
                    with closing(_open_results_db(self._case_dir)) as results_db:
                        save_case_setting(results_db, HEADER_SCAN_STOPPED_KEY, '0')
                        save_case_setting(results_db, 'header_scan_tier',
                                          str(self._pending_upgrade_tier))
                        save_case_setting(results_db, 'header_scan_complete_tier',
                                          str(self._pending_upgrade_tier))
                        # See _header_scan_staleness's own docstring for
                        # why this snapshot is stored at all.
                        _save_header_scan_count(
                            results_db, self._pending_upgrade_tier, self._tier_counts,
                            self._ui_metadata, self._adapter)
            except Exception:
                pass

        self.header_scan_done.emit(results)
        if cancelled:
            self.header_scan_tier_done.emit(0)      # the banner shows it stopped
        if not cancelled and self._pending_upgrade_tier > 0:
            self.header_scan_tier_done.emit(self._pending_upgrade_tier)
            # stages done before that go by type run again
            # (process_stages.due_after_header_upgrade)
            for stage in process_stages.due_after_header_upgrade(self._case_dir):
                self._stage_checkbox(stage).setChecked(True)

        # A skipped header scan still goes on to extraction; only "Stop all
        # stages" ends the run (via _continue_after_nested's check below).
        if self._chk_nested.isChecked() and not getattr(self, '_cancel_all', False):
            self._show_archive_selection()
        else:
            # Tier 2/3 re-check every file, not just unknown-extension
            # ones, so a raw n_found count would mostly be boring
            # reconfirmations of what the extension already said — see
            # _classify_header_scan_results for why only "newly
            # identified" and "mismatch found" are reported (Tier 1's own
            # message is unaffected: every one of its results is already
            # 'newly_identified' by construction, so the number shown is
            # identical to what n_found always was).
            new, mismatch = _classify_header_scan_results(results)
            if cancelled:
                msg = (f"Header scan stopped partway — {new:,} newly identified before it stopped")
                if mismatch:
                    msg += f", {mismatch:,} mismatched extension{'s' if mismatch != 1 else ''} found"
                msg += (". No header scan is recorded as complete for this case now; "
                        "run Standard again.")
            else:
                msg = (f"Header scan done — {new:,} newly identified")
                if mismatch:
                    msg += f", {mismatch:,} mismatched extension{'s' if mismatch != 1 else ''} found"
                msg += f", from {n_total:,} candidate{'s' if n_total != 1 else ''}."
            self._status_label.setText(msg)
            self._continue_after_nested()

    def _show_archive_selection(self):
        """Load header overrides, discover archives, then unpack every new
        one (no picker since 2026-11-26). Discovery is UNSCOPED (whole archive, not just
        app/user-accessible areas) once this case's effective tier is
        Tier 3 — see TODO.md item 21 for why Tier 3 alone doesn't already
        guarantee this without the explicit check below, and
        _discover_all_archives's own docstring for what unscoped changes."""
        self._stage_begin('nested_archives')

        # The effective tier accounts for an upgrade that just completed
        # in THIS run (self._current_tier isn't refreshed from
        # case_settings until _finish_operations, which runs after this
        # method) as well as whatever was already persisted before this
        # run started.
        effective_tier = self._current_tier
        if not self._scan_cancelled and self._pending_upgrade_tier > effective_tier:
            effective_tier = self._pending_upgrade_tier
        unscoped = effective_tier >= 3
        if unscoped:
            self._status_label.setText(
                "Reviewing every embedded archive across the whole case "
                "(Tier 3) — most turn out to be app-internal SDK/telemetry "
                "caches, not evidence; extraction usually isn't necessary "
                "before a routine search.")
        elif self._load_requested_header_tier() > effective_tier:
            # Real symptom this guards against, confirmed directly: a
            # Tier 3 scan requested at case creation runs in the
            # background and can still be in progress when this dialog
            # opens — without this note, the list silently looks scoped
            # to app/user areas with no indication that more may appear
            # once the scan actually finishes.
            self._status_label.setText(
                f"Note: a Tier {self._load_requested_header_tier()} scan is "
                "still running in the background — this list is limited to "
                "app/user-accessible areas until it completes.")

        # The search reads every path: on the background pool, not the GUI
        # thread (0.75 s of frozen window on IOS17, 2026-11-18). This method
        # runs again with the result; the part above is cheap and the same.
        found = getattr(self, '_archives_found', None)
        if found is None:
            meta, adapter = _copy_metadata(self._ui_metadata), self._adapter
            fut = _BG_POOL.submit(_run_stage, self._host, 'discover_archives', dict(
                case_dir=self._case_dir, ui_metadata=meta, ffs_adapter=adapter,
                unscoped=unscoped))
            self._status_label.setText(
                (self._status_label.text() + "\n" if self._status_label.text() else "")
                + "Looking for archives…")

            def _poll():
                if not fut.done():
                    QTimer.singleShot(50, _poll)
                    return
                try:
                    self._archives_found = fut.result()
                except Exception as exc:
                    # the stage process failed: nothing unpacked this run, said so
                    self._archives_found = []
                    self._on_stage_failed("Looking for archives", str(exc) or type(exc).__name__)
                self._show_archive_selection()
            QTimer.singleShot(50, _poll)
            return
        self._archives_found = None
        archives = found

        # Build lookup: ui_path -> DB record (includes error_msg)
        db_records: dict[str, dict] = {}
        if self._case_dir:
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    db_records = {r['ui_path']: r for r in load_nested_archives(db)}
            except Exception:
                pass

        already_extracted = {p for p, r in db_records.items() if not r.get('error_msg')}
        already_failed    = {p for p, r in db_records.items() if r.get('error_msg')}

        # New: not yet attempted. Done: succeeded. Failed: previously errored (retryable).
        new_archives  = [a for a in archives if a['ui_path'] not in db_records]
        done_archives = [a for a in archives if a['ui_path'] in already_extracted]

        # Include ALL DB failure records — even ones outside current scan paths.
        arch_lookup = {a['ui_path']: a for a in archives}
        failed_archives = []
        for path in already_failed:
            err = db_records[path].get('error_msg', '')
            discovered = arch_lookup.get(path)
            if discovered:
                failed_archives.append(dict(discovered, error_msg=err))
            else:
                failed_archives.append({
                    'ui_path':   path,
                    'file_type': _get_file_type(path.rsplit('/', 1)[-1]),
                    'error_msg': err,
                    'mtime':     0,
                })

        # No archives, or the selection cancelled: carry on with the later
        # stages (they used to be skipped silently: _finish_operations).
        if not new_archives and not done_archives and not failed_archives:
            self._status_label.setText("No archive files found across all scanned locations.")
            self._continue_after_nested()
            return

        # Every archive found is unpacked, no picker (2026-11-26, owner
        # request): only an app's developer content is left packed
        # (nested_archive.SKIP_EXTENSIONS), and an archive that failed
        # before is not tried again. Both are counted and logged.
        skipped = [(a['ui_path'], nested_archive.skip_reason(a['ui_path']))
                   for a in new_archives]
        skipped = [(p_, why) for p_, why in skipped if why]
        skip_set = {p_ for p_, _ in skipped}
        todo = [a['ui_path'] for a in new_archives if a['ui_path'] not in skip_set]
        if skipped:
            startup_log.message('warning', f"Process Case: {len(skipped):,} archive(s) "
                                           "left packed as app developer content:")
            for p_, why in skipped[:200]:
                startup_log.message('warning', f"  {p_}: {why}")
        notes = []
        if done_archives:
            notes.append(f"{len(done_archives):,} already unpacked")
        if failed_archives:
            notes.append(f"{len(failed_archives):,} failed before (not retried)")
        if skipped:
            notes.append(f"{len(skipped):,} left packed as app developer content (see the log)")
        self._nested_notes = notes
        if not todo:
            self._status_label.setText(
                "No new archives to unpack" + (f": {', '.join(notes)}." if notes else "."))
            self._continue_after_nested()
            return
        self._start_nested_extraction(candidates=todo)

    def _start_nested_extraction(self, candidates: list[str] | None = None):
        if candidates is None:
            overrides = {}
            if self._case_dir:
                try:
                    with closing(_open_cache_db(self._case_dir)) as db:
                        overrides = load_header_types(db)
                except Exception:
                    pass
            candidates = _collect_nested_archive_candidates(
                self._ui_metadata, self._adapter, overrides)

        if not candidates:
            self._status_label.setText("No Archive-type files found in app data.")
            self._continue_after_nested()
            return

        self._status_label.setText(
            f"Extracting {len(candidates):,} archive(s)")
        self._nested_worker = NestedArchiveWorker(
            self._zip_path, self._case_dir, candidates,
            self._ui_metadata, self._adapter,
            self._delta, host=self._host,
        )
        self._nested_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("Archive unpacking", t))
        self._nested_errors: list[str] = []
        self._nested_worker.progress.connect(self._on_nested_progress)
        self._nested_worker.item_error.connect(self._on_nested_error)
        self._nested_worker.types_updated.connect(self.header_scan_done.emit)
        self._nested_worker.finished.connect(self._on_nested_done)
        self._nested_worker.start()

    def _on_nested_progress(self, done: int, total: int, ui_path: str):
        # Clearly named phase ("Nested archive extraction", never just
        # "Processing…") plus the exact file currently being decompressed
        # — direct feedback that a bare count wasn't informative enough
        # to tell at a glance what this step was actually doing.
        name = ui_path.rsplit('/', 1)[-1] if ui_path else ''
        suffix = f" — {name}" if name else ""
        self._status_label.setText(
            f"Nested archive extraction: {done:,} / {total:,}{suffix}")

    def _on_nested_error(self, ui_path: str, msg: str):
        self._nested_errors.append(f"{os.path.basename(ui_path)}: {msg}")

    def _on_nested_done(self, ok: int, err: int, new: int = 0):
        msg = f"Nested archives: {ok:,} extracted"
        if ok - new:
            msg += f" ({ok - new:,} of them already, earlier)"
        if err:
            first = self._nested_errors[0] if self._nested_errors else "unknown error"
            msg += f", {err:,} failed ({first})"
        notes = getattr(self, '_nested_notes', None)
        if notes:
            msg += "; " + ", ".join(notes)
        msg += "."
        # Rebuild compound gzip type overrides from the DB and push to the file
        # browser.  Done here (main thread) so it covers skipped files too and
        # avoids cross-thread signal chain issues.
        self._apply_gzip_type_overrides()
        if new:
            self._unpacked_check_line = self._unpacked_header_check_summary()
            msg += " " + self._unpacked_check_line
            # Newly unpacked files are in nothing done before: the stages
            # after this one run again (process_stages.due_after_unpacking).
            redo = [(self._STAGE_NAMES[st], self._stage_checkbox(st))
                    for st in process_stages.due_after_unpacking(self._case_dir)]
            ticked = [name for name, chk in redo if not chk.isChecked()]
            for _name, chk in redo:
                chk.setChecked(True)
            if ticked:
                msg += f" Re-ticked for the {new:,} newly unpacked archive(s): {', '.join(ticked)}."
        self._status_label.setText(msg)
        self.nested_extraction_done.emit()
        self._continue_after_nested()

    def _unpacked_header_check_summary(self) -> str:
        """One line on the header check unpacked files got as they were
        unpacked (nested_archive.classify_unpacked: extension first, then
        the file's own bytes for an unknown extension, the same rule the
        File Browser applies to the main archive). Unpacking IS that check;
        this only reports it, so the examiner can see it happened."""
        if not self._case_dir:
            return ""
        try:
            index = nested_archive.unpacked_file_index(self._case_dir)
        except Exception:
            return ""
        by_content = sum(1 for _s, entry, ft in index.values()
                         if ft != 'Other' and _get_file_type(entry.rsplit('/', 1)[-1]) == 'Other')
        unknown = sum(1 for _s, _e, ft in index.values() if ft == 'Other')
        by_ext = len(index) - by_content - unknown
        return (f"Header check of all {len(index):,} unpacked files: {by_ext:,} typed by "
                f"extension, {by_content:,} from their content, {unknown:,} unknown.")

    def _apply_gzip_type_overrides(self):
        """Emit every single-entry gzip-extracted archive's detected content
        type (e.g. 'JSON — gzip') as header_scan_done, so the file browser
        Type column updates. The reading (a file open and a query per
        archive) is on the background pool: on the GUI thread it froze the
        window 21-29 s after extraction on Windows (1,333 archives on
        IOS17; 0.2 s on the Mac), 2026-11-19."""
        if not self._case_dir:
            return
        fut = _BG_POOL.submit(_run_stage, getattr(self, '_host', None),
                              '_gzip_archive_types', {'case_dir': self._case_dir})

        def _poll():
            if not fut.done():
                QTimer.singleShot(50, _poll)
                return
            try:
                types = fut.result()
                if types:
                    self.header_scan_done.emit(types)
            except Exception:          # includes the dialog having closed meanwhile
                pass
        QTimer.singleShot(50, _poll)

    def _running_stage(self):
        """(name, worker) of the stage running now, worker 'leveldb' for
        the LevelDB indexing (no QThread of its own here), or None. The
        integrity hash runs beside the other stages, so it counts only
        when nothing else is running."""
        for w, name in ((self._scan_worker, 'header scan'),
                        (self._nested_worker, 'archive extraction'),
                        (self._embedded_media_worker, 'embedded-media sweep'),
                        (self._media_metadata_worker, 'EXIF/video metadata'),
                        (self._dedup_worker, 'duplicate detection')):
            if w and w.isRunning():
                return name, w
        if getattr(self, '_leveldb_indexing_active', False):
            return 'LevelDB/IndexedDB indexing', 'leveldb'
        if self._integrity_worker and self._integrity_worker.isRunning():
            return 'data integrity hash', self._integrity_worker
        return None

    def _ask_cancel_choice(self, stage_name: str, hash_too: bool = False) -> str | None:
        """'all', 'stage', 'hash' or None (keep running). Before 2026-11-20
        Cancel silently stopped the running stage and the integrity hash,
        and the later stages then started anyway (a header-scan cancel also
        skipped archive extraction), so one press never meant "stop".
        *hash_too*: the integrity hash is running beside *stage_name*, so it
        gets its own button (2026-12-12): "Skip this stage" pressed to get
        rid of the hash used to stop the header scan or the sweep instead."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Cancel Process Case")
        box.setText(f"Stop every stage, or skip only the one running now ({stage_name})?")
        lines = [f"Skip {stage_name}: it is not recorded as finished, and the "
                 "stages after it still run."]
        if hash_too:
            lines.append("Skip the integrity hash: only the hash stops; "
                         f"{stage_name} and the stages after it carry on.")
        lines.append("Stop all stages: nothing more starts and the hash stops too.")
        lines.append("What is already saved is kept either way.")
        box.setInformativeText("\n".join(lines))
        all_btn = box.addButton("Stop all stages", QMessageBox.ButtonRole.DestructiveRole)
        skip_btn = box.addButton(f"Skip {stage_name}", QMessageBox.ButtonRole.AcceptRole)
        hash_btn = (box.addButton("Skip the integrity hash", QMessageBox.ButtonRole.AcceptRole)
                    if hash_too else None)
        keep_btn = box.addButton("Keep running", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep_btn)
        box.setEscapeButton(keep_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is all_btn:
            return 'all'
        if clicked is skip_btn:
            return 'stage'
        if hash_btn is not None and clicked is hash_btn:
            return 'hash'
        return None

    def _integrity_hash_running(self) -> bool:
        w = getattr(self, '_integrity_worker', None)
        return bool(w and w.isRunning())

    def _on_cancel(self):
        if getattr(self, '_waiting_for_case_open', False):
            # no stage has started yet: nothing to choose between
            self._cancel_all = True
            self._scan_cancelled = True
            return
        stage = self._running_stage()
        if stage is None:
            return                       # between stages: nothing running to cancel
        choice = self._ask_cancel_choice(
            stage[0], hash_too=(stage[1] is not self._integrity_worker
                                and self._integrity_hash_running()))
        if choice is None:
            return
        if choice == 'hash':
            if self._integrity_hash_running():
                self._integrity_cancelled = True
                self._integrity_worker.requestInterruption()
            return
        if choice == 'all':
            self._cancel_all = True
            self._scan_cancelled = True
            self._cancel_btn.setEnabled(False)
            if self._running_stage() is not None:
                # not if the run ended while the question was open: its own
                # end message is already showing
                self._status_label.setText("Stopping — no further stage will start…")
            for w in (self._scan_worker, self._nested_worker, self._embedded_media_worker,
                      self._media_metadata_worker, self._dedup_worker):
                if w and w.isRunning():
                    w.requestInterruption()
            if self._integrity_worker and self._integrity_worker.isRunning():
                self._integrity_cancelled = True
                self._integrity_worker.requestInterruption()
            return
        # Only the stage that was running when Cancel was pressed: if it
        # ended while the question was open, nothing is cancelled.
        _name, w = stage
        if w == 'leveldb':
            if getattr(self, '_leveldb_indexing_active', False):
                self._scan_cancelled = True          # its cancel_check reads this
        elif w.isRunning():
            if w is self._integrity_worker:
                self._integrity_cancelled = True
            else:
                self._scan_cancelled = True
            w.requestInterruption()

    def _stop_all_requested(self) -> bool:
        """Called where the next stage would start: True (and the run is
        finished) after "Stop all stages"; otherwise the next stage starts
        uncancelled, whatever happened to the one before."""
        if not getattr(self, '_cancel_all', False):
            self._scan_cancelled = False
            return False
        text = self._status_label.text()
        self._status_label.setText(
            (text + "\n" if text and not text.startswith("Stopping") else "")
            + "Stopped — the remaining stages were not run.")
        self._finish_operations()
        return True

    # ── Embedded-media sweep ────────────────────────────────────────────────

    def _continue_after_nested(self):
        """Runs after archive extraction (or in its place), on to LevelDB
        indexing and then the embedded-media sweep. Files unpacked from
        nested archives are swept too: their types come from unpacking
        (nested_archive.classify_unpacked, merged in
        _header_type_overrides_snapshot) and EmbeddedMediaScanWorker reads
        them from the unpacked archive (nested_archive.unpacked_file_index).
        Before 2026-10-22 this comment claimed so, but neither was true:
        they were typed by name only and every read silently failed."""
        if self._stop_all_requested():
            return
        self._start_leveldb_stage()

    def _continue_after_embedded_media(self):
        """Media-metadata extraction (app/media_metadata_scan.py) runs
        after EVERYTHING else before it, direct request: "it should be
        done as part of the process like the header review," reading
        nested-archive/embedded-media content that must already exist by
        the time this runs. No longer the real last stage — duplicate
        detection (_continue_after_media_metadata) was appended after it,
        2026-10-16."""
        if self._stop_all_requested():
            return
        if self._chk_media_metadata.isChecked():
            self._start_media_metadata_scan()
        else:
            self._continue_after_media_metadata()

    def _start_embedded_media_scan(self):
        self._stage_begin('embedded_media')
        scan_folders = (tuple(self._adapter.scan_folders())
                        if self._rb_embedded_scope_app.isChecked() else None)
        skip_entries = (embedded_media_skip_list.load(self._skip_list_platform)
                       if self._chk_embedded_media_skip_list.isChecked() else None)
        self._status_label.setText("Finding databases and property lists to scan…")
        self._embedded_media_worker = EmbeddedMediaScanWorker(
            self._zip_path, self._case_dir, self._ui_metadata,
            None, self._adapter,     # header types read on the worker
            self._delta, scan_folders, skip_entries,
            self._guid_to_bundle, self._folder_map, host=self._host,
        )
        self._embedded_media_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("The embedded-media sweep", t))
        self._embedded_media_worker.discovery_done.connect(self._on_embedded_media_discovery)
        self._embedded_media_worker.progress.connect(self._on_embedded_media_progress)
        self._embedded_media_worker.finished_scan.connect(self._on_embedded_media_finished)
        self._embedded_media_worker.start()

    def _header_type_overrides_snapshot(self) -> dict:
        """The header types the stages go by, read fresh from the case
        folder (process_stages.header_type_overrides): a stage earlier in
        this same run may just have changed them."""
        return process_stages.header_type_overrides(self._case_dir)

    def _show_embedded_media_skip_list_dialog(self):
        EmbeddedMediaSkipListDialog(
            platform=self._skip_list_platform, ui_metadata=self._ui_metadata,
            adapter=self._adapter, guid_to_bundle=self._guid_to_bundle,
            folder_map=self._folder_map,
            parent=self).exec()

    def _on_embedded_media_discovery(self, n_databases: int, n_plists: int,
                                     n_already_scanned: int, n_skip_listed: int,
                                     n_cache: int = 0):
        self._embedded_media_totals = (n_databases, n_plists)
        if n_databases == 0 and n_plists == 0 and n_cache == 0:
            self._status_label.setText(
                "Embedded-media sweep: no SQLite databases, property "
                "lists or web cache records found to scan.")
            return
        msg = (f"Embedded-media sweep: found {n_databases:,} database(s), "
              f"{n_plists:,} property list(s) and {n_cache:,} web cache "
              "record(s) to scan…")
        notes = []
        if n_skip_listed:
            # embedded_media_skip_list.py -- an examiner-maintained "not
            # worth scanning" list, excluded before anything else so its
            # own count never overlaps processing_registry's below.
            notes.append(f"{n_skip_listed:,} on the known-noise skip list")
        if n_already_scanned:
            # processing_registry (db_utils.py) already covers these under
            # the current scan logic version -- skipped, not re-read.
            notes.append(f"{n_already_scanned:,} already scanned")
        if notes:
            msg += f" ({', '.join(notes)}, skipped)"
        self._status_label.setText(msg)

    def _on_embedded_media_progress(self, index: int, total: int,
                                    ui_path: str, file_size: int, counts: dict):
        name = ui_path.rsplit('/', 1)[-1] if ui_path else ''
        # Size shown right alongside the file name -- direct request, so a
        # large database taking visibly longer reads as "expected, it's
        # just big" rather than "did this hang?" (format_byte_size, same
        # helper the Search-scope-files dialog already used, promoted to
        # module level for this second real caller).
        suffix = f" — {name} ({format_byte_size(file_size)})" if name else ""
        found = (f"found so far: {counts['live_pictures']:,} picture(s), "
                f"{counts['live_videos']:,} video(s)")
        recovered = counts['recovered_pictures'] + counts['recovered_videos']
        if recovered:
            found += (f" ({counts['recovered_pictures']:,} picture(s) and "
                      f"{counts['recovered_videos']:,} video(s) recovered "
                      "from deleted content)")
        self._status_label.setText(
            f"Embedded-media sweep: {index:,} / {total:,}{suffix} — {found}")

    def _on_embedded_media_finished(self, summary: dict):
        if summary.get('error'):
            self._status_label.setText(
                f"Embedded-media sweep failed: {summary['error']}")
        else:
            total_hits = summary.get('total_hits', 0)
            recovered = (summary.get('recovered_pictures', 0)
                        + summary.get('recovered_videos', 0))
            complete = summary.get('complete', True)
            msg = (f"Embedded-media sweep {'done' if complete else 'stopped partway — not finished'}"
                  f" — {total_hits:,} item(s) found "
                  f"{'across' if complete else 'so far, of'} {summary.get('total_files', 0):,} file(s)")
            if recovered:
                msg += f", {recovered:,} recovered from deleted content"
            skip_notes = []
            skip_listed = summary.get('skip_listed', 0)
            if skip_listed:
                skip_notes.append(f"{skip_listed:,} on the known-noise skip list")
            already_scanned = summary.get('already_scanned', 0)
            if already_scanned:
                skip_notes.append(f"{already_scanned:,} already scanned")
            if skip_notes:
                msg += f" ({', '.join(skip_notes)}, skipped)"
            msg += "."
            if not complete:
                msg += (" It is not recorded as finished: the views that need it "
                        "will ask for it again, and the next run reads only the "
                        "files it did not reach.")
            self._status_label.setText(msg)
            if self._case_dir and complete:
                try:
                    with closing(_open_results_db(self._case_dir)) as db:
                        _save_ignore_list_used(
                            db, 'embedded_media',
                            everything=not self._rb_embedded_scope_app.isChecked())
                except Exception:
                    pass
        self.embedded_media_scan_done.emit()
        self._continue_after_embedded_media()

    def _start_media_metadata_scan(self):
        self._stage_begin('media_metadata')
        # Everything on the worker: the header types, the unpacked and
        # embedded files (read from the case folder) and the main-archive
        # candidates. All grow with the case (A-101).
        self._status_label.setText("Media metadata: finding Picture/Graphic/Video files…")
        self._media_metadata_worker = MediaMetadataScanWorker(
            self._zip_path, self._case_dir, self._ui_metadata, self._adapter,
            None, None, delta=self._delta, run_type=self._RUN_TYPE_MEDIA_METADATA,
            host=self._host)
        self._media_metadata_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("The EXIF/video metadata stage", t))
        self._media_metadata_worker.progress.connect(self._on_media_metadata_progress)
        self._media_metadata_worker.done.connect(self._on_media_metadata_done)
        self._media_metadata_worker.start()

    def _on_media_metadata_progress(self, remaining: int):
        self._status_label.setText(
            f"Media metadata: {remaining:,} file(s) remaining…"
            if remaining > 0 else "Finishing media metadata scan…")

    def _on_media_metadata_done(self, results: dict):
        # Already saved by the worker.
        self._status_label.setText(
            f"Media metadata scan done — {len(results):,} file(s) yielded "
            "EXIF/video metadata.")
        self.media_metadata_scan_done.emit(results)
        self._continue_after_media_metadata()

    def _continue_after_media_metadata(self):
        """The end of the chain. Duplicate detection (app/duplicate_scan.py)
        reads only the file list, the unpacked archives and the header
        types, so it runs beside LevelDB, the embedded-media sweep and the
        media metadata stage (_start_dedup_beside, 2026-11-28: it is mostly
        a few large files hashed on one core each, and other stages' work
        fills the rest of the machine meanwhile); _finish_operations waits
        for it. Started here only if it did not start there."""
        if self._stop_all_requested():
            return
        if self._chk_dedup.isChecked() and not self._dedup_beside:
            self._start_dedup_scan()
        else:
            self._finish_operations()

    def _start_dedup_beside(self):
        """Start duplicate detection beside the stages still to come
        (once per run), when it is ticked and the run has a case folder."""
        if self._dedup_beside or not self._chk_dedup.isChecked() or not self._case_dir:
            return
        if self._stop_all_requested():
            return
        self._dedup_beside = True
        self._dedup_pending = True
        self._dedup_label.setVisible(True)
        self._start_dedup_scan()

    def _dedup_text(self, text: str) -> None:
        (self._dedup_label if self._dedup_beside else self._status_label).setText(text)

    def _start_dedup_scan(self):
        if self._dedup_beside:
            if getattr(self, '_stage_log', None) is not None:
                self._stage_log.begin('duplicates', sequential=False)
        else:
            self._stage_begin('duplicates')
        # Candidates, save and run log are all on the worker (see
        # DuplicateDetectionWorker.run), including the "no .zcd cache:
        # honestly skip" check.
        if not self._case_dir:
            self._status_label.setText("Duplicate detection: no case folder — skipped.")
            self._finish_operations()
            return
        self._dedup_text("Duplicate detection: listing files…")
        confirm = None
        if self._chk_dedup_media_only.isChecked():
            confirm = process_stages.MediaGroupConfirmer(case_dir=self._case_dir)
        self._dedup_worker = DuplicateDetectionWorker(
            self._zip_path, self._case_dir, self._ui_metadata, self._adapter,
            self._RUN_TYPE_DEDUP, confirm_group=confirm, host=self._host)
        self._dedup_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("Duplicate detection", t))
        self._dedup_worker.collected.connect(lambda n: self._dedup_text(
            f"Duplicate detection: checking {n:,} file(s) for size+CRC32 matches…"))
        self._dedup_worker.skipped.connect(self._on_dedup_skipped)
        self._dedup_worker.progress.connect(self._on_dedup_progress)
        self._dedup_worker.done.connect(self._on_dedup_done)
        self._dedup_worker.start()

    def _on_dedup_skipped(self, reason: str):
        self._dedup_text(f"Duplicate detection: {reason} — skipped.")
        self._dedup_ended()

    def _dedup_ended(self):
        """Duplicate detection is over: beside the others, finish if the
        chain was waiting for it; at the end of the chain, finish now."""
        if getattr(self, '_stage_log', None) is not None:
            self._stage_log.end('duplicates')
        if self._dedup_beside:
            self._dedup_pending = False
            if self._finish_after_dedup:
                self._finish_after_dedup = False
                self._finish_operations()
            return
        self._finish_operations()

    def _on_dedup_progress(self, done: int, total: int):
        if total == 0:
            self._dedup_text(
                "Duplicate detection: no size+CRC32 matches found — nothing to MD5-confirm.")
        else:
            self._dedup_text(
                f"Duplicate detection: MD5-confirming {done:,} / {total:,} "
                "candidate file(s)…")

    def _on_dedup_done(self, results: dict, complete: bool):
        # Saved, logged and counted by the worker.
        n_groups = getattr(getattr(self, '_dedup_worker', None), 'n_groups', 0)
        if not complete:
            # not saved (DuplicateDetectionWorker.run): earlier results stay
            self._dedup_text(
                "Duplicate detection cancelled — nothing saved; the previous "
                "results, if any, are kept.")
        else:
            self._dedup_text(
                f"Duplicate detection done — {len(results):,} file(s) in "
                f"{n_groups:,} group(s) confirmed byte-identical.")
            self.duplicate_detection_done.emit(results)
        self._dedup_ended()

    def _finish_operations(self):
        if self._dedup_pending:
            # duplicates still running beside: finish when it ends (_dedup_ended)
            self._finish_after_dedup = True
            if getattr(self, '_stage_log', None) is not None:
                self._stage_log.end()      # the last chain stage, not the wait
            self._status_label.setText("Waiting for duplicate detection to finish…")
            return
        if self._integrity_pending:
            # the last stage ended before the hash: finish when it does
            # (_finish_waiting_for_integrity). A flag, not isRunning(): the
            # thread can still be ending after its done() was handled.
            self._finish_after_integrity = True
            if getattr(self, '_stage_log', None) is not None:
                self._stage_log.end()      # the last stage, not the wait for the hash
            return
        if getattr(self, '_stage_log', None) is not None:
            log, self._stage_log = self._stage_log, None
            log.close()
        self._close_stage_host()
        failures = getattr(self, '_stage_failures', None)
        if failures:
            text = self._status_label.text()
            self._status_label.setText(
                (text + "\n" if text and text not in failures else "") + "\n".join(failures))
            self._stage_failures = []
        if getattr(self, '_leveldb_index_failed', None):
            # Later stages replace the status line; keep this one visible.
            self._status_label.setText(
                (self._status_label.text() + "\n" if self._status_label.text() else "")
                + "LevelDB/IndexedDB: " + self._leveldb_failed_text())
            self._leveldb_index_failed = []
        self._run_btn.setEnabled(True)
        self._close_btn.setEnabled(True)
        self._cancel_btn.setVisible(False)
        self._rebuild_tier_upgrade_ui()
        self._refresh_stats()

    def _is_scanning(self) -> bool:
        return ((bool(self._scan_worker and self._scan_worker.isRunning())) or
                (bool(self._nested_worker and self._nested_worker.isRunning())) or
                (bool(self._integrity_worker and
                      self._integrity_worker.isRunning())) or
                (bool(self._embedded_media_worker and
                      self._embedded_media_worker.isRunning())) or
                (bool(self._media_metadata_worker and
                      self._media_metadata_worker.isRunning())) or
                (bool(self._dedup_worker and self._dedup_worker.isRunning())) or
                self._leveldb_indexing_active
                or getattr(self, '_waiting_for_case_open', False))

    def closeEvent(self, event):
        if self._is_scanning():
            event.ignore()
        else:
            super().closeEvent(event)

    def accept(self):
        if self._is_scanning():
            return
        super().accept()

    def reject(self):
        if self._is_scanning():
            return
        super().reject()


def _display_path(ui_path: str, guid_to_bundle: dict) -> str:
    """Return ui_path with any container UUID replaced by its resolved bundle ID."""
    parts = ui_path.split('/')
    for i, part in enumerate(parts):
        if _UUID_RE.match(part):
            parts[i] = guid_to_bundle.get(part, part)
            break
    return '/'.join(parts)


def _bundle_id_for_path(ui_path: str, guid_to_bundle: dict) -> str:
    """Return the bundle ID (or raw UUID if unresolved) for the container in this path."""
    for part in ui_path.split('/'):
        if _UUID_RE.match(part):
            return guid_to_bundle.get(part, part)
    return ''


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
    trusted = _cd_sidecar_hash(sidecar_lookup, case_dir)
    if not trusted:
        return True   # no sidecar in this case folder — nothing to compare

    new_hash = _cd_extract_hash(zip_path)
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


def _set_metadata_many(metadata, items: dict, not_stored=None) -> None:
    """metadata.update(items): in one step on a FileList (add_new), with
    the keys not in its table worked out beforehand when given."""
    add_new = getattr(metadata, 'add_new', None)
    if add_new is not None:
        add_new(items, not_stored)
    else:
        metadata.update(items)


def _nested_inject_plan(archives, metadata=None) -> dict | None:
    """What _inject_nested_archives adds, worked out without touching the
    window's state (Qt-free; ZipMetadataWorker makes it at case open, B-93):
    the archive map, each archive's children, their metadata and types, and
    the child paths the file table doesn't hold (for _set_metadata_many)."""
    if archives is None:
        return None
    archive_map, folders, meta, overrides, virtual = {}, [], {}, {}, set()
    for ui_path, stored_path, entries, rows in archives:
        archive_map[ui_path] = {'stored_path': stored_path, 'entries': entries}
        children = []
        for vpath, m, ft in rows:
            virtual.add(vpath)
            children.append(vpath)
            meta[vpath] = m
            if ft != 'Other':
                overrides[vpath] = ft
        folders.append((ui_path, children))
    return {'archive_map': archive_map, 'folders': folders, 'meta': meta,
            'overrides': overrides, 'virtual': frozenset(virtual),
            'not_stored': file_table.stored_keys_absent(metadata, meta)
            if metadata is not None else None}


def _embedded_names_outdated(hits) -> bool:
    """Whether any live SQLite hit is saved under an older name
    (_inject_embedded_media renames them, on the window). Changes nothing."""
    import embedded_media_scan as _ems
    for h in hits:
        if h['source_kind'] == 'sqlite' and not h['recovered']:
            new = _ems.live_sqlite_display_name(
                h['source_ui_path'], h['location'], os.path.splitext(h['display_name'])[1])
            if new and new != h['display_name']:
                return True
    return False


def _ems_cache_body_files(container: str, location: str) -> tuple:
    import embedded_media_scan as _ems
    return _ems.cache_body_files(container, location)


def _embedded_inject_plan(hits, cache_sources, meta_of, metadata=None) -> dict:
    """What _inject_embedded_media adds for *hits* (names already current),
    worked out without touching the window's state (Qt-free; made by
    ZipMetadataWorker at case open, B-98): each container's children and
    their metadata, the containers' new sizes, the fallback types, and the
    paths the file table doesn't hold. meta_of(path) gives a container's
    metadata as the window has it after the nested-archive injection."""
    by_container: dict[str, list] = {}
    for h in hits:
        by_container.setdefault(h['source_ui_path'], []).append(h)
    meta, overrides, folders = {}, {}, []
    containers, cache_children, virtual = set(), set(), set()
    cache_body_files: set = set()
    for container, container_hits in by_container.items():
        container_meta = meta_of(container) or {}
        children = []
        total_size = 0
        names = _disambiguated_names(container_hits, lambda h: h['display_name'])
        for h, name in zip(container_hits, names):
            vpath = f"{container}/{name}"
            virtual.add(vpath)
            children.append(vpath)
            total_size += h['byte_length']
            child = {
                'size':                    h['byte_length'],
                '_display_name':           name,
                '_embedded_media_source':  h['extracted_path'],
                'mtime':                   None,
                '_em_container':           container,
                '_em_kind':                h['source_kind'],
                '_em_location':            h.get('location') or '',
                '_em_recovered':           bool(h.get('recovered')),
                '_em_partial':             (', PARTIAL ' in (h.get('recovery_source') or '')
                                            or '-carved-partial' in (h.get('display_name') or '')),
            }
            if h.get('notes'):
                child['notes'] = h['notes']
            if h['source_kind'] == 'cache':
                # A Simple Cache record holds exactly one cached response,
                # so the record file's own times ARE this media's times
                # (owner decision, 2026-10-22): every time field the
                # archive format provides is passed through unchanged —
                # all four on GrayKey, mtime only on Cellebrite Android.
                # Never done for database/plist hits, whose container
                # times describe the whole container, not one item.
                for key, value in container_meta.items():
                    if key.endswith('time'):
                        child[key] = value
                child['source_url'] = (cache_sources.get(container) or {}).get('url') or ''
                child['_cache_record'] = container
                cache_children.add(vpath)
                cache_body_files.update(_ems_cache_body_files(container, h.get('location') or ''))
            meta[vpath] = child
            # Typed from the bytes the sweep classified, as a fallback
            # for a name whose extension says nothing (setdefault).
            overrides.setdefault(vpath, 'Video' if h['media_kind'] == 'video' else 'Picture')
        folders.append((container, children))
        containers.add(container)
        # _folder_total_size() is a precomputed-at-metadata-parse-time
        # cache with no notion of a synthetic folder like this one —
        # same reason _classify_entry/_build_entry_cols special-case
        # this container, mirroring the LevelDB precedent ("the
        # precomputed sum of all real record values") rather than the
        # container's own real on-disk file size.
        meta[container] = {**container_meta, 'size': total_size}
    return {'folders': folders, 'meta': meta, 'overrides': overrides,
            'containers': frozenset(containers), 'virtual': frozenset(virtual),
            'cache_children': frozenset(cache_children),
            'cache_body_files': frozenset(cache_body_files),
            'meta_keys': _meta_col_keys_for({p: meta[p] for p in virtual}),
            'not_stored': file_table.stored_keys_absent(metadata, meta)
            if metadata is not None else None}


class _LabelsNeverWiden(QObject):
    """A one-line QLabel is at least as wide as its text, so a long path or
    summary line made its pane, and the window, as wide as the text
    (2026-12-11 sweep of every tab: the preview's file-path line wanted
    980 px, the Database tab's table line and the report's deleted-records
    line more). Each label in the main window, made now or later, gets a
    minimum width of 1 as it is first shown, unless it set its own: it
    keeps its full width while there is room and is cut off when there is
    not, and the dividers can still be dragged."""

    def __init__(self, window):
        super().__init__(window)
        self._window = window

    def eventFilter(self, obj, event):
        if (event.type() == QEvent.Type.Polish and isinstance(obj, QLabel)
                and obj.minimumWidth() == 0 and obj.window() is self._window):
            obj.setMinimumWidth(1)
        return False


class _TreeRowSpacing(QStyledItemDelegate):
    """Folder tree rows a little taller than the text: they were close
    together (owner 2026-12-11). Every row the same height, so the tree's
    setUniformRowHeights still holds."""
    EXTRA = 6

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(size.height() + self.EXTRA)
        return size


class _CaseLockOverlay(QLabel):
    """The note over the window while a case is opened (_set_case_lock):
    covers the central area and follows its size."""

    def __init__(self, host: QWidget):
        super().__init__(host)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        # an explicit colour: the host is disabled, and a disabled label
        # would otherwise be drawn greyed out
        self.setStyleSheet("background: rgba(128, 128, 128, 90); color: #1a1a1a; "
                           "font-size: 17px; font-weight: bold;")
        host.installEventFilter(self)
        self.hide()

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self.setGeometry(obj.rect())
        return False

    def show_over(self, text: str) -> None:
        self.setText(text)
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()


class FastZipBrowser(QMainWindow, HexViewerMixin, MediaViewerMixin, KeywordSearchMixin, BookmarkViewMixin, ArtifactViewerMixin, TimelineViewerMixin, SqliteViewerMixin, SegbViewerMixin, LevelDbViewerMixin, TimestampDisplayMixin):  # type: ignore[reportIncompatibleMethodOverride]
    # The files ticked on their own, always a selection_state.FileSelection
    # (whatever is assigned): it keeps each folder's count of ticked files,
    # so the tick state derived from it needs the folders, not every file
    # (2026-12-05).
    @property
    def _checked_files(self) -> selection_state.FileSelection:
        try:
            return self.__dict__['_checked_files_sel']
        except KeyError:
            raise AttributeError('_checked_files') from None

    @_checked_files.setter
    def _checked_files(self, value) -> None:
        self.__dict__['_checked_files_sel'] = (
            value if isinstance(value, selection_state.FileSelection)
            else selection_state.FileSelection(value))

    # _header_tier_counts' result for the open case, once the background
    # count finishes (an open Process Case dialog listens for it).
    header_tier_counts_ready = Signal(object)
    # The case-open lane, also used by the media viewer's User Media list:
    # one busy background thread at a time (_build_tree_when_case_ready).
    _case_open_pool = _CASE_OPEN_POOL

    def __init__(self):
        super().__init__()
        from version import window_title
        self.setWindowTitle(window_title())   # "FFS Explorer v0.50.21" (app/version.py)
        self.setWindowIcon(QIcon(resource_path(os.path.join("resources", "icon.png"))))
        self.resize(1350, 850)

        self.zip_path = ""
        self.full_metadata = {}
        self._header_tier_counts: dict | None = None   # see _start_header_tier_count
        self._header_tier_count_seq = 0
        self._empty_folder_entries: frozenset | None = None   # see _start_empty_folder_scan
        self.folder_map = {}
        self.guid_to_bundle = {}
        self.zip_names: frozenset = frozenset()
        self._zip_ui_paths: frozenset | None = None
        self._folder_sizes: dict = {}
        self._metadata_only_folders: set = set()
        self._file_count_cache: dict = {}
        self._precompute_zip_path: str = ""
        self._zip_handle: CachedZipView | zipfile.ZipFile | None = None
        self._zip_open_future = None
        self._local_extra_delta: int | None = None
        self._header_type_overrides: dict = {}   # {ui_path: detected_type}
        self._nested_archive_map:   dict        = {}   # archive_ui_path → {stored_path, entries}
        self._nested_virtual_paths: frozenset   = frozenset()  # virtual file paths (leaves)
        self._nested_virtual_folders: frozenset = frozenset()  # virtual folder paths (non-root)
        # LevelDB folder → {extract_dir, records, real_children} — see
        # leveldb_viewer.py. Deliberately its own dict, NOT folded into
        # _nested_archive_map even though both mark "this folder's own
        # children are synthetic" the same way: keyword_search.py's own
        # _filter_entries_by_ui_paths reads _nested_archive_map entries
        # and routes them to NestedArchiveSearchWorker, which opens each
        # entry's own stored_path as a real ZIP FILE — a LevelDB folder's
        # own stored_path is a DIRECTORY, not a zip, so sharing the same
        # dict would either crash that worker or silently misbehave the
        # first time a LevelDB folder fell inside a keyword-search scope.
        # Checked directly before deciding this, not assumed safe.
        # Record VIRTUAL LEAF paths still go in the shared
        # _nested_virtual_paths above, unlike this one — that set is only
        # ever used for plain membership testing (never a dict value
        # read), so there's no shape mismatch risk sharing it.
        self._leveldb_folder_map: dict = {}
        # Container ui_paths (SQLite db / plist file) that have ≥1 recorded
        # embedded-media hit — see _inject_embedded_media. Record VIRTUAL
        # LEAF paths still go in the shared _nested_virtual_paths above,
        # same "one shared set, multiple sources" reasoning as the LevelDB
        # comment just above; this set is only for the folder-level
        # Type/size/styling checks (_classify_entry, _build_entry_cols).
        self._embedded_media_containers: frozenset = frozenset()
        self._hex_worker: QThread | None = None
        self._device_info_worker: QThread | None = None
        self._retired_workers: list = []   # stopped workers awaiting thread exit
        self._adapter = FfsAdapter(FfsAdapter.FORMAT_CELLEBRITE, "filesystem2", "filesystem1")
        self._android_user_data_path = ''   # set at load time for Android archives
        # ffs_archives: ordered list of {"path": ..., "case_dir": ..., "label": ..., "last_opened": ...}
        self._ffs_archives: list = self._load_ffs_archives()
        self.recent_paths: list = [e['path'] for e in self._ffs_archives if 'path' in e]
        self._migrate_device_labels()
        self._case_dir: str | None = None   # case folder for the currently loaded zip
        # {'DCIM/100APPLE/IMG_0001.HEIC': [values in _PHOTO_HEADERS order]}
        self._photo_index: dict[str, list] = {}
        self._photos_prompt_shown = False   # one Media-folder offer per archive
        self._photo_flag_rules = _load_photo_flag_rules()

        # ── Menu bar ──────────────────────────────────────────────────────
        menu_bar = self.menuBar()
        file_menu = menu_bar.addMenu("File")
        open_act = QAction("Open FFS...", self)
        open_act.setShortcut("Ctrl+O")
        open_act.triggered.connect(self._open_new_ffs)
        file_menu.addAction(open_act)
        file_menu.addSeparator()
        process_act = QAction("Process Case…", self)
        process_act.triggered.connect(lambda: self._open_process_dialog())
        file_menu.addAction(process_act)
        self._artifact_act = QAction("Run Artifact Parsers…", self)
        self._artifact_act.triggered.connect(self._open_artifact_runner)
        self._artifact_act.setEnabled(False)
        file_menu.addAction(self._artifact_act)
        file_menu.addSeparator()
        self._recent_menu = file_menu.addMenu("Cases")
        self._recent_menu.aboutToShow.connect(self._populate_recent_menu)
        file_menu.addSeparator()
        prefs_act = QAction("Preferences…", self)
        prefs_act.triggered.connect(self._open_preferences)
        file_menu.addAction(prefs_act)
        # AI access (embedded MCP server).  Three consent layers:
        #   1. global preference (ai_enabled) — feature hidden entirely when off
        #   2. per-case enable via _toggle_mcp_server — never persisted as "on"
        #   3. per-case model backend choice (local / claude), remembered in
        #      the case's caseresults.db
        self._tools_menu = menu_bar.addMenu("Tools")
        self._mcp_controller = None
        self._mcp_backend = 'local'
        self._mcp_act = QAction("Enable AI Access (MCP Server)", self)
        self._mcp_act.setCheckable(True)
        self._mcp_act.setEnabled(False)          # needs an open case
        self._mcp_act.triggered.connect(self._toggle_mcp_server)
        self._tools_menu.addAction(self._mcp_act)
        self._mcp_copy_act = QAction("Copy MCP Config for This Case", self)
        self._mcp_copy_act.setEnabled(False)
        self._mcp_copy_act.triggered.connect(self._copy_mcp_config)
        self._tools_menu.addAction(self._mcp_copy_act)
        self._apply_ai_pref_visibility()
        self._timestamp_display_act = QAction("Timestamp Display...", self)
        self._timestamp_display_act.setEnabled(False)   # needs an open case
        # Explicit lambda, not a bare method reference — QAction's own
        # triggered(bool) signal would otherwise pass its checked-state
        # bool positionally into is_first_load (harmlessly False for a
        # non-checkable QAction today, but explicit avoids relying on
        # that coincidence).
        self._timestamp_display_act.triggered.connect(lambda: self._timestamp_display_dialog())
        self._tools_menu.addAction(self._timestamp_display_act)
        self._import_bookmarks_act = QAction("Import Bookmarks…", self)
        self._import_bookmarks_act.setEnabled(False)   # needs an open case
        self._import_bookmarks_act.triggered.connect(self._open_import_bookmarks_dialog)
        self._tools_menu.addAction(self._import_bookmarks_act)
        self._system_check_act = QAction("iOS System Check…", self)
        self._system_check_act.setToolTip(
            "What this case does not show (the iOS system partition) and any signs of "
            "jailbreaking or sideloading found in the archive.")
        self._system_check_act.setEnabled(False)   # needs an open iOS case with a result
        self._system_check_act.triggered.connect(lambda: self._show_system_check_dialog())
        self._tools_menu.addAction(self._system_check_act)
        keyword_lists_act = QAction("Keyword Lists…", self)
        keyword_lists_act.setToolTip("The grooming and drug keyword lists used to flag chats.")
        keyword_lists_act.triggered.connect(self._open_keyword_lists_dialog)
        self._tools_menu.addAction(keyword_lists_act)
        self._tools_menu.addSeparator()
        log_act = QAction("Open Log Folder", self)
        log_act.setToolTip("Open the shareable diagnostics folder for this release.")
        log_act.triggered.connect(self._open_log_folder)
        self._tools_menu.addAction(log_act)
        self._view_path = ""
        self._view_is_recursive = False
        # True while self._view_path points at a single real folder shown
        # RECURSIVELY (that folder plus every subfolder's own files) via
        # _refresh_folder_view_recursive, rather than a direct-children-
        # only listing via _refresh_folder_view — added 2026-10-03 for the
        # "Selected Only" tree's own "Recursive" checkbox. Deliberately a
        # separate flag from _view_is_recursive (which means "the checked-
        # folders AGGREGATE is showing, _view_path is blank") — several
        # existing call sites branch on that flag to decide between
        # _rebuild_file_view_from_checked and _refresh_folder_view, and
        # reusing it here would have made every one of them silently
        # rebuild the (likely empty/unrelated) checked-folders aggregate
        # instead of refreshing this single recursively-viewed folder.
        # See _refresh_current_file_view for the shared 3-way dispatch.
        self._view_folder_recursive = False
        self._checked_folders: set = set()
        # Individual FILES ticked via the File Browser table's own far-left
        # tickbox column — added 2026-09-26, direct follow-up: "is it
        # possible that the folder[s] are shown in the selected view
        # because a single file is selected[?] lets have a column at the
        # far left that is a tick box so a single file can be selected."
        # Deliberately SEPARATE from _checked_folders (which recursively
        # aggregates a whole folder's files into "Show Selected Files") —
        # ticking one file here only ever feeds "Selected only" tree scope
        # (via _compute_selected_only_scope), the same "select bookmarked
        # files" mechanism but for an ad hoc pick instead of a saved
        # bookmark; it never adds to the recursive aggregate view.
        self._checked_files: set = set()
        # Which real bookmark group (if any) the bookmark panel's own
        # QListWidget is currently highlighting as "selected", and that
        # group's own ui_paths — set by _show_bookmark_group, checked on
        # every _refresh_file_checked_paths call (the shared choke point
        # every selection change already funnels through, regardless of
        # whether it came from a tree click, the "Deselect" button, or
        # "User Media"). Added 2026-10-08, direct report: the group stayed
        # highlighted even after the live selection no longer matched it
        # at all. None/_active_bookmark_group_paths empty = nothing
        # highlighted — the "Selected Files"/"User Media" sentinel rows
        # are never tracked here, only a real saved group.
        self._active_bookmark_group_id: int | None = None
        self._active_bookmark_group_paths: set = set()
        # Folders that AREN'T themselves fully checked but contain (at
        # any depth) something that is — a checked descendant folder, or
        # an individually-ticked file — rendered as a "half tick"
        # (Qt.CheckState.PartiallyChecked) in the tree rather than
        # looking indistinguishable from an ordinary unchecked folder.
        # Added 2026-09-27, direct request: "can we have half tick to
        # show that something is tick[ed] in the below tree?" Recomputed
        # by _recompute_partial_folders whenever _checked_folders/
        # _checked_files changes (see _refresh_file_checked_paths, the
        # one shared choke point every mutation already funnels through).
        self._partial_folders: set = set()
        # {ui_path: True} snapshot of self._checked_folders as of the
        # last _refresh_file_checked_paths call — lets that method find
        # exactly which paths' own checkbox state actually changed
        # (symmetric difference against the current set) without
        # rescanning every materialized tree item on every change.
        self._prev_checked_folders_snapshot: set = set()
        # "Selected only" tree filtering — added 2026-09-26, direct
        # request: "i rec[u]rsively look at one folder and then another
        # but forget to de[s]elect the previous one and then i do not
        # rea[l]ise i am looking at both[,] this is [especially] a
        # problem when looking at the gallery." See
        # _apply_selected_only/_sync_selected_only_after_scope_change for
        # the full design. _selected_only_scope is deliberately its own
        # tracked set, not derived live from _checked_folders every time
        # — it's explicitly updated at exactly three points (a checkbox
        # change, Deselect All, a bookmark click) so a plain single-folder
        # tree click never disturbs it.
        self._selected_only_mode = False
        self._selected_only_scope: set = set()
        # The real folder path selected right before the last "Selected
        # only" transition, carried over into the newly-shown branch if
        # it exists there (else nothing is selected) — see
        # _carry_over_tree_selection's own docstring for the full design
        # and its own direct-request history.
        self._tree_last_selected_path: str | None = None
        # Each branch's OWN independently-remembered last selection —
        # {False: <path for "/ [Full Filesystem]">, True: <path for
        # "Selected Only">} — added 2026-10-09, direct request: when a
        # straight carry-over isn't possible (nothing was selected
        # before the switch, or that path isn't part of the branch being
        # switched TO), fall back to whatever THAT branch's own
        # selection last was, rather than always landing on nothing. See
        # _carry_over_tree_selection's own docstring for exactly where
        # this fits into the carry-over-then-fallback order.
        self._tree_last_selected_path_by_branch: dict = {False: None, True: None}
        # True once the tick-based selection has changed since it last
        # exactly matched an already-saved bookmark group — added
        # 2026-10-01, see _selection_at_risk().
        self._selection_dirty: bool = False
        # Whether the folder-checkbox change currently in flight was
        # triggered from the File Browser TABLE's own tickbox column
        # (as opposed to a direct click on the tree's own checkbox) —
        # added 2026-10-02, direct correction: the "don't yank the
        # view away" rule turned out to be about WHICH SURFACE
        # triggered the click, not add-vs-remove direction (tree clicks
        # — either direction — are meant to update the File Browser to
        # show the selection, exactly the original "show what I just
        # ticked" request; a table click — either direction — must
        # never change what's currently displayed). Set by
        # _set_folder_checked_from_table right before it forwards to
        # the tree's own item.setCheckState(...), and consumed (read
        # then reset) by _deferred_rebuild, since that forwarded call
        # fires on_tree_item_changed and schedules the same async
        # rebuild a genuine tree click would.
        self._tick_triggered_by_table: bool = False
        # The two always-present top-level tree roots (built by
        # reload_tree_entirely) — None until the first archive load.
        self._fs_root_item = None
        self._selected_root_item = None
        self._rebuild_pending = False
        self._selected_file_path: str | None = None
        # The file actually LOADED into the bottom preview panel (hex/text/
        # database/SEGB) via a double-click — distinct from
        # _selected_file_path, which updates on a plain single-click
        # selection change and can point at a row that was never actually
        # previewed. Used to restore File Browser's own preview when
        # switching back to this tab after the shared panel showed
        # something else (a Keyword Search hit, or an Artifact record) —
        # see "Per-tab state on switching" in CLAUDE.md.
        self._fb_last_preview_path: str | None = None
        self._selected_media_path: str | None = None
        self._pending_media_selection: str | None = None
        self._media_context = None   # tracks what is currently loaded in the media grid
        self._tree_splitter_sizes: list | None = None  # saved when search tab is active
        self._media_total_files: int | None = None
        self._media_sort_desc: str = ""
        self._load_gen = 0
        self._hide_empty_folders = True
        self._missing_plist_paths: set = set()
        self._tree_populating = False
        # Guards for the batched tree populator: _tree_gen invalidates in-flight
        # QTimer batches when the model is replaced; _tree_pending_jobs maps a
        # parent ui_path to a drain function that synchronously finishes its
        # in-flight population (needed by _ensure_children_loaded callers).
        self._tree_gen = 0
        self._tree_pending_jobs: dict = {}
        # (header_label, metadata_key) pairs for the time columns — set per archive
        self._time_cols: list[tuple[str, str]] = [('Changed', 'ctime'), ('Modified', 'mtime')]
        # Whether this archive's metadata carries real (non-None) hardlink
        # counts — set per archive, see _detect_time_columns' own sampling
        # for why this isn't a simple format check.
        self._has_link_count_data = False
        # Which _META_COL_HEADERS keys this archive's metadata carries, in
        # column order.
        self._meta_col_keys: tuple = ()
        # Media children extracted from web cache records (_inject_embedded_media).
        self._cache_media_children: frozenset = frozenset()
        self._cache_body_files: frozenset = frozenset()


        main_widget = QWidget()
        self.setCentralWidget(main_widget)
        # Only the examiner sizes the window. By default Qt makes a window
        # at least as big as everything in it wants to be, and grows it,
        # never shrinking it back, when something wants more: a long
        # one-line label in a report (2026-12-11: SMS Messages' "Live rows
        # only…" line made the window 3,364 px wide, off the screen) and,
        # before any report, 1,520 px from all the panes together, wider
        # than a laptop screen. Without the constraint the panes share the
        # window the examiner chose. The fixed floor keeps it usable, and on
        # its own also stops the growth (Qt never raises a minimum that was
        # set explicitly); both are kept so neither is load-bearing alone.
        self.layout().setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        QApplication.instance().installEventFilter(_LabelsNeverWiden(self))
        self.setMinimumSize(800, 500)
        layout = QVBoxLayout(main_widget)
        layout.setContentsMargins(6, 6, 6, 4)
        layout.setSpacing(4)

        # ── Archive bar ──────────────────────────────────────────────────
        archive_bar = QHBoxLayout()
        self.archive_dropdown = QComboBox()
        self.archive_dropdown.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.archive_dropdown.setMinimumContentsLength(20)
        self.archive_dropdown.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.archive_dropdown.setMaximumWidth(9999)  # fills available space but never forces window wider
        self.update_dropdown_ui()
        self.archive_dropdown.activated.connect(self._on_dropdown_activated)
        self.archive_dropdown.view().setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.archive_dropdown.view().customContextMenuRequested.connect(self._on_recent_context_menu)
        self.action_btn = QPushButton("Open FFS")
        self.action_btn.clicked.connect(self._open_new_ffs)
        self.open_export_btn = QPushButton("Open Export Folder")
        self.open_export_btn.clicked.connect(self.ensure_and_open_export_dir)
        self.folder_view_btn = QPushButton("Show Empty Folders")
        self.folder_view_btn.setCheckable(True)
        self.folder_view_btn.setChecked(False)
        self.folder_view_btn.toggled.connect(self._on_folder_view_toggled)
        self.action_btn.setFixedWidth(90)
        self.open_export_btn.setFixedWidth(150)
        self.folder_view_btn.setFixedWidth(150)
        archive_bar.addWidget(self.archive_dropdown, 1)
        archive_bar.addWidget(self.action_btn)
        archive_bar.addWidget(self.open_export_btn)
        archive_bar.addWidget(self.folder_view_btn)
        layout.addLayout(archive_bar)

        # Timestamp mode, header-scan tier and the OS-coverage / missing-UT
        # warnings share ONE row of short items, per direct instruction not
        # to waste vertical screen space (owner, again 2026-12-11: "the time
        # setting, the header and the warning about location take up too
        # much space"). Each item's full wording is its tooltip and opens
        # on a click; colour keeps them apart (timestamp orange, header
        # scan dialog_helpers.ACTIVE_COLOR blue, warnings orange/red). One
        # line each, never wrapping: a minimum width of 1 lets a narrow
        # window cut the row instead of growing (see _art_row_label).
        timestamp_banner = self._setup_timestamp_banner()  # see app/timestamp_display.py
        self._header_scan_banner = QLabel()
        self._header_scan_banner.setStyleSheet(
            f"color: {ACTIVE_COLOR}; font-weight: bold; font-size: 12px; padding: 2px 6px;")
        self._header_scan_banner.setVisible(False)
        self._header_scan_banner.setTextFormat(Qt.TextFormat.RichText)
        self._header_scan_banner.linkActivated.connect(
            lambda _l: self._show_header_banner_detail(self._header_scan_banner, "Header scan"))
        # Shown when the extraction's OS version is outside the versions whose
        # evidence locations were checked on real images (os_coverage.py).
        self._os_coverage_banner = QLabel()
        self._os_coverage_banner.setStyleSheet(
            "color: #e07b00; font-weight: bold; font-size: 12px; padding: 2px 6px;")
        self._os_coverage_banner.setTextFormat(Qt.TextFormat.RichText)
        self._os_coverage_banner.linkActivated.connect(
            lambda _l: self._show_header_banner_detail(self._os_coverage_banner, "Check this extraction"))
        self._os_coverage_banner.setVisible(False)
        banner_row = QHBoxLayout()
        banner_row.setSpacing(4)
        self._banner_seps = []
        for i, lab in enumerate((timestamp_banner, self._header_scan_banner, self._os_coverage_banner)):
            lab.setMinimumWidth(1)
            if i:
                sep = QLabel("|")
                sep.setStyleSheet("color: palette(mid);")
                banner_row.addWidget(sep)
                self._banner_seps.append(sep)
            banner_row.addWidget(lab)
        banner_row.addStretch(1)
        layout.addLayout(banner_row)

        _section_style = (
            "font-weight: bold; padding: 3px 6px;"
            "border-bottom: 1px solid palette(mid);"
        )
        _status_style = "color: grey; padding: 1px 6px;"

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self._reset_tree_model()
        self.tree_view = QTreeView()
        self.tree_view.setModel(self.tree_model)
        self.tree_view.selectionModel().currentChanged.connect(self._on_tree_current_changed)
        # Forced to Fusion, not the native macOS style — direct report,
        # 2026-09-26: "the checkboxes are not visable on the folder
        # structure on mac os[,] both in dark and light mode[;] there is
        # a gap but the checkbox is not visable." The SAME real QMacStyle
        # bug already confirmed (with an actual screenshot) for
        # ArchiveSelectionDialog's own QTreeWidget above — this report
        # additionally confirms it's not dark-mode-specific, unlike that
        # first case — QMacStyle draws no checkbox indicator at all for a
        # QTreeView/QTreeWidget item's checkbox in this environment,
        # regardless of theme. Fusion draws its own checkbox glyphs
        # rather than delegating to native NSCell rendering, so it isn't
        # susceptible. Scoped to just this tree, not QApplication.
        # setStyle (which would reskin the entire app) — self._tree_view_style
        # keeps the created QStyle object alive for the tree's own
        # lifetime, since QWidget.setStyle does NOT take ownership the
        # way QApplication.setStyle does.
        self._tree_view_style = QStyleFactory.create("Fusion")
        if self._tree_view_style is not None:
            self.tree_view.setStyle(self._tree_view_style)
        # All tree rows are plain single-line text; telling Qt so replaces its
        # O(n) per-item layout passes with O(1) math — without this, appending
        # rows to a folder with tens of thousands of children triggers
        # multi-hundred-ms relayouts on the main thread.
        self.tree_view.setUniformRowHeights(True)
        self._tree_row_spacing = _TreeRowSpacing(self.tree_view)
        self.tree_view.setItemDelegate(self._tree_row_spacing)
        self.tree_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree_view.setAutoScroll(False)  # Prevent auto-scroll to selection
        self.tree_view.customContextMenuRequested.connect(self.show_tree_context_menu)
        self.tree_view.clicked.connect(self._on_tree_clicked)
        self.tree_view.expanded.connect(self._on_tree_item_expanded)
        self.tree_view.setToolTip("Right-click a folder to export")
        # Column fills the panel; a horizontal scrollbar appears for deeply
        # indented items because the column is kept at least _TREE_COL_MIN wide.
        # The event filter on tree_view keeps the column in sync as the panel resizes.
        self.tree_view.header().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tree_view.header().setStretchLastSection(False)
        self.tree_view.setMinimumWidth(0)
        self.tree_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tree_view.installEventFilter(self)
        self.tree_view.viewport().installEventFilter(self)
        self.tree_view.header().sectionHandleDoubleClicked.connect(
            lambda _: QTimer.singleShot(0, self._update_tree_column))

        tree_header = QLabel("Folder Tree")
        tree_header.setStyleSheet(_section_style)
        # "Selected only" toggle — added 2026-09-26, direct request. See
        # _apply_selected_only's own docstring for the full design;
        # switches on automatically entering the Media Browser (when
        # there's something in scope) and off in the File Browser, but
        # stays a plain manual checkbox the user can flip at any time.
        self._selected_only_chk = QCheckBox("Selected")
        self._selected_only_chk.setToolTip(
            "Show only the folder(s) currently selected to show in the "
            "viewer — checked folders, or ones explicitly chosen via "
            "\"Select Bookmarked Files\" — hiding everything else in the "
            "tree, so it's always clear what's in scope (especially in "
            "the Media Browser). Unchecked shows the full tree.\n\n"
            "Switches on automatically when you open the Media Browser "
            "(if anything is currently selected) and off in the File "
            "Browser — you can still switch it manually at any time.")
        self._selected_only_chk.toggled.connect(self._on_selected_only_toggled)
        # "Recursive" toggle — added 2026-10-03, direct request: within the
        # "Selected Only" tree specifically, navigating into a folder shows
        # every file in that folder AND its subfolders by default; this lets
        # the examiner opt out and see only that folder's own direct files.
        # Has no effect at all in "/ [Full Filesystem]" — see
        # on_folder_selected's own branch for the exact condition.
        #
        # Moved onto the "Selected Only" tree row itself (as a real
        # QCheckBox embedded via QTreeView.setIndexWidget), same day,
        # direct follow-up ("i want the recursive check box to be on the
        # root selected only item... it would look nicer") — the real
        # widget is built in reload_tree_entirely, right alongside that
        # row's own item, never here; this attribute starts None purely
        # so on_folder_selected's own check has something to look at
        # before the tree is ever built (never actually reachable — a
        # folder click can't happen until reload_tree_entirely has
        # already run at least once). Also a nice side effect of the
        # move: that row is only ever VISIBLE while "Selected Only" is
        # the active branch, exactly when this checkbox's own effect
        # actually matters.
        self._selected_only_recursive_chk = None
        self.jump_btn = QPushButton("Jump to ▾")
        self.jump_btn.clicked.connect(self._show_jump_menu)
        self.collapse_btn = QPushButton("Collapse")
        self.collapse_btn.clicked.connect(self._collapse_tree)
        tree_top = QHBoxLayout()
        tree_top.addWidget(tree_header)
        tree_top.addStretch()
        tree_top.addWidget(self._selected_only_chk)
        tree_top.addSpacing(12)   # keep Jump/Collapse from crowding the checkbox
        tree_top.addWidget(self.jump_btn)
        tree_top.addWidget(self.collapse_btn)

        left_panel = QWidget()
        left_panel.setMinimumWidth(0)
        left_panel.setMaximumWidth(600)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(2)
        left_layout.addLayout(tree_top)

        # Vertical splitter: tree_view top, bookmark panel bottom.
        self.left_splitter = QSplitter(Qt.Orientation.Vertical)
        self.left_splitter.addWidget(self.tree_view)

        self._bookmark_panel = QWidget()
        _bm_layout = QVBoxLayout(self._bookmark_panel)
        _bm_layout.setContentsMargins(0, 0, 0, 0)
        _bm_layout.setSpacing(0)
        _bm_hdr = QLabel("Bookmarks")
        _bm_hdr.setStyleSheet(
            "font-size: 11px; font-weight: bold; padding: 2px 4px;"
            " background: palette(mid); border-top: 1px solid palette(dark);")
        _bm_hdr.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        _bm_layout.addWidget(_bm_hdr)
        # A tree since 2026-12-10: group > Searches / Artifacts > report / Files
        # (app/bookmark_tree.py); it also takes the list calls below.
        self._bookmark_list = BookmarkTree()
        self._bookmark_list.setFrameShape(BookmarkTree.Shape.NoFrame)
        self._bookmark_list.clicked.connect(self._on_bookmark_item_clicked)
        self._bookmark_list.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self._bookmark_list.customContextMenuRequested.connect(
            self._show_bookmark_panel_menu)
        # The list takes the panel's room: dragged taller it shows more rows,
        # dragged down it gives way until only the title is left, which
        # stays (not collapsible), leaving the Folder Tree the rest.
        self._bookmark_list.setMinimumHeight(0)
        _bm_layout.addWidget(self._bookmark_list, 1)
        self.left_splitter.addWidget(self._bookmark_panel)
        self.left_splitter.setStretchFactor(0, 1)   # tree takes all extra space
        self.left_splitter.setStretchFactor(1, 0)   # bookmark panel stays compact
        self.left_splitter.setCollapsible(1, False)
        # Fitted to its rows until the examiner drags the divider; their
        # size is then kept (a refresh re-fitted it before).
        self._bm_panel_user_sized = False
        self.left_splitter.splitterMoved.connect(
            lambda *_: setattr(self, '_bm_panel_user_sized', True))
        self._bookmark_list.on_fit = lambda: QTimer.singleShot(0, self._fit_bookmark_panel_size)

        left_layout.addWidget(self.left_splitter)
        self.splitter.addWidget(left_panel)
        self.splitter.setCollapsible(0, True)

        self.file_headers = ['Name', 'Changed', 'Modified', 'Type', 'Size (Bytes)', 'Files', 'App', 'Path']  # rebuilt per archive
        self.proxy_model = MultiColumnFilterProxy()
        self._set_file_model(FileTableModel(self.file_headers))

        self.file_view = QTableView()
        self.file_view.setModel(self.proxy_model)
        self.file_view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.file_view.setSortingEnabled(True)
        # Forced to Fusion, not the native macOS style — the SAME real
        # QMacStyle checkbox-invisibility bug already confirmed (with real
        # screenshots) for tree_view and ArchiveSelectionDialog's own
        # QTreeWidget, found here too while adding the new far-left
        # tickbox column (2026-09-26): a ticked row's checkbox rendered
        # completely blank — no checkmark glyph at all, confirmed via a
        # real screenshot before applying this fix. See tree_view's own
        # comment a few lines up for the full bug writeup; identical fix,
        # scoped to just this one view.
        self._file_view_style = QStyleFactory.create("Fusion")
        if self._file_view_style is not None:
            self.file_view.setStyle(self._file_view_style)
        # Model column 1 is always "Name" (file_headers always starts
        # with it, column 0 is the synthetic checkbox gutter) — looks up
        # self.file_model fresh on every paint rather than capturing the
        # model instance here, since _set_file_model swaps in a new
        # FileTableModel on every archive/folder-shape change.
        self._bookmark_split_delegate = BookmarkSplitColorDelegate(
            lambda ui_path: self.file_model._bookmark_colors.get(ui_path), parent=self)
        self.file_view.setItemDelegateForColumn(1, self._bookmark_split_delegate)
        # User-defined column order, persisted across views and sessions.
        _s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        saved_order = _s.value('file_column_order', []) or []
        self._column_order: list[str] = [str(h) for h in saved_order]
        self._applying_column_order = False
        # Per-folder saved layouts {folder_ui_path: {'order': [...], 'hidden': [...]}}
        self._folder_column_configs: dict = {}
        _raw_cfg = _s.value('folder_column_configs', '', type=str)
        if _raw_cfg:
            try:
                self._folder_column_configs = json.loads(_raw_cfg)
            except Exception:
                self._folder_column_configs = {}
        _hdr = self.file_view.horizontalHeader()
        _hdr.setSectionsMovable(True)
        _hdr.sectionMoved.connect(self._on_section_moved)
        # How many rows a double-click on a heading's edge measures (Qt's
        # default is 1000); widths are otherwise set, not measured
        # (_set_file_column_widths).
        _hdr.setResizeContentsPrecision(250)
        # The synthetic far-left tickbox column (see
        # FileTableModel._checked_paths) — narrow and fixed-width, not
        # user-resizable, so it always reads as a checkbox gutter rather
        # than an ordinary data column.
        _hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.file_view.setColumnWidth(0, 24)
        self._dragged_col_widths: dict[str, int] = {}
        self._setting_col_widths = False
        _hdr.sectionResized.connect(self._on_file_column_resized)
        self.file_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.file_view.customContextMenuRequested.connect(self.show_table_context_menu)
        self.file_view.doubleClicked.connect(self.handle_table_double_click)
        self.file_view.clicked.connect(self.on_file_selected)

        # The filter controls sit in four groups in a FlowLayout, which
        # wraps a group onto the next line when the window is narrow. As one
        # QHBoxLayout this row needed 1,241 px and forced a 1,610 px window
        # minimum (wider than a MacBook screen); see FlowLayout's docstring.
        self.filter_bar_widget = QWidget()
        filter_flow = FlowLayout(self.filter_bar_widget, h_spacing=10, v_spacing=2)
        filter_flow.setContentsMargins(0, 2, 0, 2)

        def _filter_group(expanding=False):
            w = QWidget()
            lay = QHBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            if expanding:
                w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            filter_flow.addWidget(w)
            return lay

        filter_bar = _filter_group(expanding=True)
        filter_bar.addWidget(QLabel("Filter:"))
        filter_bar.addSpacing(6)

        # Text — substring match in the chosen string column (or all of them)
        self.filter_col_combo = QComboBox()
        self.filter_col_combo.setMaximumWidth(120)
        filter_bar.addWidget(self.filter_col_combo)
        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText("Type to filter rows...")
        self.filter_input.setMinimumWidth(150)
        self.filter_input.returnPressed.connect(self._apply_filter)
        filter_bar.addWidget(self.filter_input, 1)

        filter_bar = _filter_group()

        # Date range — applied to the timestamp column chosen in the combo
        self.filter_date_enable = QCheckBox("Date")
        self.filter_date_enable.toggled.connect(self._on_date_filter_toggled)
        filter_bar.addWidget(self.filter_date_enable)
        self.filter_date_combo = QComboBox()
        self.filter_date_combo.currentIndexChanged.connect(
            lambda _=None: self._apply_filter_if_date_enabled())
        filter_bar.addWidget(self.filter_date_combo)
        self.filter_date_from = QDateEdit(QDate(2000, 1, 1))
        self.filter_date_to   = QDateEdit(QDate.currentDate())
        for de in (self.filter_date_from, self.filter_date_to):
            de.setDisplayFormat("yyyy-MM-dd")
            de.setCalendarPopup(True)
            de.dateChanged.connect(
                lambda _=None: self._apply_filter_if_date_enabled())
        filter_bar.addWidget(self.filter_date_from)
        filter_bar.addWidget(QLabel("–"))
        filter_bar.addWidget(self.filter_date_to)
        self._set_date_filter_enabled(False)

        filter_bar = _filter_group()

        # Type — multi-select menu of the types present in the current view
        self._type_filter_selected: set | None = None   # None = all types
        self.filter_type_btn = QPushButton("Type: All")
        self._type_menu = QMenu(self.filter_type_btn)
        self._type_menu.aboutToShow.connect(self._populate_type_menu)
        self.filter_type_btn.setMenu(self._type_menu)
        filter_bar.addWidget(self.filter_type_btn)
        filter_bar.addSpacing(6)

        self._update_filter_columns(self.file_headers)
        self.filter_go_btn = QPushButton("Go")
        self.filter_go_btn.setMaximumWidth(40)
        self.filter_go_btn.clicked.connect(self._apply_filter)
        self.filter_clear_btn = QPushButton("Clear")
        self.filter_clear_btn.setMaximumWidth(70)
        self.filter_clear_btn.clicked.connect(self._clear_filter)
        filter_bar.addWidget(self.filter_go_btn)
        filter_bar.addWidget(self.filter_clear_btn)

        filter_bar = _filter_group()

        # Preset — saved multi-column filter+sort combinations, added
        # 2026-10-11 (see app/file_browser_presets.py's own docstring).
        # A SEPARATE mode from the plain text/date/type fields above, not
        # composed with them: picking a preset disables that whole row
        # (see _set_plain_filter_enabled) and drives the model directly
        # via _apply_preset, so the two mechanisms can never silently
        # combine into a confusing filter state the examiner didn't ask
        # for; "(No Preset)" is what hands control back to the plain row.
        self._active_preset_name: str | None = None
        filter_bar.addWidget(QLabel("Preset:"))
        self._NO_PRESET_LABEL = "(No Preset)"
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(120)
        self.preset_combo.currentTextChanged.connect(self._on_preset_selected)
        filter_bar.addWidget(self.preset_combo)
        self.preset_edit_btn = QPushButton("Edit…")
        self.preset_edit_btn.clicked.connect(self._edit_current_preset)
        self.preset_new_btn = QPushButton("New…")
        self.preset_new_btn.clicked.connect(self._new_preset)
        filter_bar.addWidget(self.preset_edit_btn)
        filter_bar.addWidget(self.preset_new_btn)
        self._refresh_preset_combo()

        # Hidden-column names for the selected-files (aggregate) view —
        # remembered across rebuilds; plain folder views always reset.
        self._agg_hidden_columns: set[str] = set()
        # Columns with no value for any file in the current view, hidden
        # automatically (owner request, 2026-10-21: "hide column that have
        # no data at all with that specific set of files"). Never stored in
        # a saved folder layout, so a column that later gains data is never
        # kept hidden by it. _empty_columns_shown: columns the examiner chose
        # to show anyway (ticked in the Columns dialog), for the session.
        self._auto_empty_columns: set[str] = set()
        self._empty_columns_shown: set[str] = set()
        self.columns_btn = QPushButton("Columns…")
        self.columns_btn.setToolTip(
            "Show or hide columns in the current view.\n"
            "Resets when you change folder; the Show Selected Files view "
            "remembers its setting.")
        self.columns_btn.clicked.connect(self._show_columns_dialog)

        self.table_status_label = QLabel()
        self.table_status_label.setStyleSheet(_status_style)


        # ── File Browser tab ────────────────────────────────────────────────
        file_tab = QWidget()
        file_tab_layout = QVBoxLayout(file_tab)
        file_tab_layout.setContentsMargins(0, 4, 0, 0)
        file_tab_layout.setSpacing(2)

        sel_bar = QHBoxLayout()
        sel_bar.addWidget(self.table_status_label)
        sel_bar.addStretch()
        sel_bar.addWidget(self.columns_btn)
        file_tab_layout.addLayout(sel_bar)
        file_tab_layout.addWidget(self.filter_bar_widget)
        # Shown when the open folder is inside an unpacked archive whose
        # files have only the zip's local DOS time (_update_nested_time_note).
        self._nested_time_note = QLabel()
        self._nested_time_note.setWordWrap(True)
        self._nested_time_note.setStyleSheet("color: #e07b00; padding: 2px 4px;")
        self._nested_time_note.setVisible(False)
        file_tab_layout.addWidget(self._nested_time_note)
        self._file_listing = False
        # The file table and the bookmark summary (a group or branch clicked
        # in the bookmark tree) share this place; a file listing shows page 0.
        from PySide6.QtWidgets import QStackedWidget
        self._file_stack = QStackedWidget()
        self._file_stack.addWidget(self.file_view)
        self._file_stack.addWidget(self._bm_build_summary())
        file_tab_layout.addWidget(self._file_stack)

        # ── Media Browser tab ───────────────────────────────────────────────
        media_tab = self._setup_media_tab(_status_style)

        # ── Keyword search tab ───────────────────────────────────────────────
        search_tab = self._setup_search_tab()

        # ── Artifact Viewer tab ──────────────────────────────────────────────
        artifact_tab = self._setup_artifact_tab()

        # ── Timeline tab ─────────────────────────────────────────────────────
        timeline_tab = self._setup_timeline_tab()

        # ── Tab widget ──────────────────────────────────────────────────────
        self.center_tabs = QTabWidget()
        self.center_tabs.addTab(file_tab,    "File Browser")       # 0
        self.center_tabs.addTab(media_tab,   "Media Browser")      # 1
        self.center_tabs.addTab(search_tab,  "Keyword Search")     # 2
        self.center_tabs.addTab(artifact_tab,"Artifact Viewer")    # 3
        self.center_tabs.addTab(timeline_tab, "Timeline")          # 4 (TIMELINE_TAB_INDEX)
        self.center_tabs.currentChanged.connect(self._on_center_tab_changed)

        # Ctrl+B — bookmark the current selection, in whichever of File
        # Browser / Media Browser is active — added 2026-09-24, direct
        # request: "keyboard shortcuts that can be used to bookmark a
        # selection of files." WindowShortcut context (the default) fires
        # regardless of which child widget currently has focus, as long
        # as this window is active — deliberately not scoped to one
        # specific child widget, since _on_bookmark_shortcut itself
        # already decides which selection to use from center_tabs'
        # current index.
        self._bookmark_shortcut = QShortcut(QKeySequence("Ctrl+B"), self)
        self._bookmark_shortcut.activated.connect(self._on_bookmark_shortcut)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(self.center_tabs)

        self.splitter.addWidget(right_panel)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)

        hex_panel = self._setup_hex_panel(_section_style, _status_style)
        self._finish_artifact_hex_wiring()
        # Add the generic SQLite browser as a third preview tab (Hex / Text / Database)
        self._sql_tab_index = self.preview_tabs.addTab(
            self._setup_sqlite_tab(), "Database")
        self._segb_tab_index = self.preview_tabs.addTab(
            self._setup_segb_tab(), "SEGB")

        self.outer_splitter = QSplitter(Qt.Orientation.Vertical)
        self.outer_splitter.addWidget(self.splitter)
        self.outer_splitter.addWidget(hex_panel)
        self.outer_splitter.setStretchFactor(0, 2)
        self.outer_splitter.setStretchFactor(1, 1)

        layout.addWidget(self.outer_splitter)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self._setup_job_slot()
        self.status_bar.showMessage("Ready")

    def _on_file_sort_busy(self, busy: bool) -> None:
        if busy:
            self.status_bar.showMessage("Sorting…")
        elif self.status_bar.currentMessage() == "Sorting…":
            self.status_bar.clearMessage()

    def _set_file_model(self, model):
        """Set the file model, connect its filter signals, and update the proxy.

        Bumps _load_gen unconditionally — added 2026-10-03, a real bug
        found by direct report: bookmarking both a FOLDER and (directly
        or via its containing folder) a FILE inside it in the same
        group made the bookmarked file appear TWICE after clicking that
        group. Root cause: _replace_selection_from_bookmark_entries
        (called by _show_bookmark_group BEFORE it builds its own
        per-entry table) ticks the relevant folder(s) via
        _tick_items_by_path, which calls _rebuild_file_view_from_checked
        as a side effect — that method swaps in an empty model
        immediately but populates it ASYNCHRONOUSLY via
        QTimer.singleShot(0, ...) frame-budgeted batches, guarded only
        against being superseded by ANOTHER call to itself
        (_load_gen). _set_file_model itself never used to bump that
        guard, so when _show_bookmark_group swapped in ITS OWN,
        different model moments later (still within the same
        synchronous call, well before that queued timer could fire),
        the stale aggregate-rebuild's batch never noticed — it fired on
        the NEXT event-loop tick and appended the checked folder's own
        direct children (including the very file just bookmarked)
        straight onto the bookmark group's already-correct table.
        Bumping it here, in the ONE chokepoint every model swap already
        goes through, invalidates ANY pending batch from an earlier
        rebuild regardless of which code path caused the newer swap —
        _rebuild_file_view_from_checked's own `my_gen` capture was
        moved to right after its OWN call to this method for exactly
        this reason (see that method's own comment)."""
        self._load_gen = getattr(self, '_load_gen', 0) + 1
        if hasattr(self, 'file_model'):
            model._show_files   = self.file_model._show_files
            model._show_folders = self.file_model._show_folders
            if isinstance(self.file_model, LazySelectionModel):
                self.file_model.cancel_pending_work()
        # setSourceModel first: Qt's proxy releases its C++ pointer to the old
        # model before Python drops the last reference to it.  Reversing this
        # order lets a paint event fire between the Python decref and the C++
        # detach, calling headerData on a freed Python wrapper → SIGSEGV.
        self.proxy_model.setSourceModel(model)
        self.file_model = model
        # A big sort runs in the background (FileTableModel._start_sort):
        # say so while it does.
        model.sort_busy.connect(self._on_file_sort_busy)
        # A fill of the previous model may have paused redrawing
        # (_rebuild_file_view_from_checked): a new model always draws.
        # (The first model is set in __init__, before the view exists.)
        if hasattr(self, 'file_view'):
            self.file_view.setUpdatesEnabled(True)
        # Media flag per row as rows are added, so switching to the Media
        # Browser only reads it (MediaViewerMixin._install_media_flagger).
        self._install_media_flagger(model)
        model._research_fg  = self._research_fg_for_row
        model._research_tip = self._research_tip_for_row
        model._local_time_tip = self._local_time_tip_for_row
        # Loaded fresh on every model swap (folder navigation, aggregate
        # rebuild, bookmark view) — same "read straight from
        # caseresults.db every time, never cached across folders" cost
        # tradeoff the Media Browser's own load_bookmark_colors call
        # already makes (one small SELECT), so a bookmark added/removed/
        # recolored elsewhere in the same session is always reflected
        # without a stale cache.
        model._bookmark_colors = self._load_file_bookmark_colors()
        # Far-left tickbox column's own display state — added 2026-09-26,
        # see FileTableModel._checked_paths' own docstring. Pushed fresh on
        # every model swap so a newly-navigated folder's rows immediately
        # reflect whatever is already ticked via the tree/bookmarks/this
        # same column elsewhere. _partial_folders included since
        # 2026-10-02 (the folder-checkbox 2/3-click cycle) — a real,
        # confirmed gap found during that feature's own verification: a
        # half-ticked folder rendered correctly as PartiallyChecked right
        # after being clicked, but reverted to looking fully Unchecked
        # the moment the examiner navigated to a DIFFERENT folder and
        # back, since this call site was the one place still only ever
        # passing the first (full-checked) argument.
        model.set_checked_paths(self._checked_folders | self._checked_files, self._partial_folders,
                                self._ancestor_checked_state)
        model.check_toggled.connect(self._on_file_row_check_toggled)
        model.filter_progress.connect(self._on_filter_progress)
        model.filter_done.connect(self._on_filter_done)
        # a new model ends any listing of the one before (B-80); the
        # recursive view sets it again itself
        if getattr(self, '_file_listing', False):
            self._set_file_listing(False)
        self._file_busy_hide()
        if isinstance(model, LazySelectionModel):
            model.work_progress.connect(self._on_file_work_progress)
            model.work_finished.connect(self._on_file_work_finished)
            model.flags_done.connect(self._apply_column_visibility)
            model.flags_done.connect(self._media_follow_file_browser)
        self._apply_column_visibility()
        self._apply_column_order()

    def _load_file_bookmark_colors(self) -> dict:
        if not self._case_dir:
            return {}
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                return load_bookmark_colors_multi(conn)
        except Exception:
            return {}

    def _refresh_file_bookmark_colors(self) -> None:
        """Re-reads bookmark state and updates the CURRENTLY-displayed
        file table's own Name-column background tints — added 2026-09-26,
        called from every bookmark add/delete/color-change alongside the
        Media Browser's own _refresh_media_bookmark_badges, so the File
        Browser reflects it immediately without needing to leave and
        re-enter the folder (which would also needlessly reset scroll
        position / any active filter)."""
        if not hasattr(self, 'file_model'):
            return
        self.file_model._bookmark_colors = self._load_file_bookmark_colors()
        self.file_view.viewport().update()

    def _apply_column_visibility(self):
        """Apply per-view column hiding.  A single folder with a saved layout
        uses its hidden set; the selected-files (aggregate) view re-applies the
        session hidden set; a plain folder view shows every column."""
        if not hasattr(self, 'file_view'):
            return   # first _set_file_model call during __init__
        headers = self.file_model._headers
        cfg = self._current_folder_config()
        if cfg is not None:
            hidden = set(cfg.get('hidden', []))
        elif getattr(self, '_view_is_recursive', False):
            hidden = getattr(self, '_agg_hidden_columns', set())
        else:
            hidden = set()
        self._auto_empty_columns = self._empty_columns() - self._empty_columns_shown
        # Column 0 is the synthetic far-left tickbox column (see
        # FileTableModel._checked_paths) — permanently visible, real
        # headers shifted +1 in the view/model's own column space.
        self.file_view.setColumnHidden(0, False)
        for i, h in enumerate(headers):
            self.file_view.setColumnHidden(
                i + 1, h in hidden or h in self._auto_empty_columns)
        self._update_columns_indicator()

    # A cell counts as "no data" when blank, or '---' (a timestamp that isn't
    # set). '0' is real data (e.g. a zero-byte file's size).
    _NO_DATA_VALUES = _NO_DATA_VALUES

    def _empty_columns(self) -> set[str]:
        """Headers with no value for ANY row the current view loaded (all
        rows, not just those a text filter shows, so filtering never changes
        which columns exist). Name is never included; an empty view hides
        nothing. Each column stops at its first real value, so only truly
        empty columns are scanned in full."""
        model = getattr(self, 'file_model', None)
        rows = getattr(model, '_all_rows', None) if model is not None else None
        if not rows:
            return set()
        # Tracked per batch as rows arrive (FileTableModel.append_rows_batch):
        # rescanning all 830k rows here took 0.6-0.9 s of frozen window at
        # the end of a root tick.
        no_data_cols = getattr(model, '_no_data_cols', None)
        if no_data_cols is not None:
            return {model._headers[i] for i in no_data_cols}
        no_data = self._NO_DATA_VALUES
        cells = [r[0] for r in rows]
        return {h for i, h in enumerate(model._headers)
                if h != 'Name'
                and no_data.issuperset(map(str, map(itemgetter(i), cells)))}

    # ── Column ordering & per-folder layouts (persisted) ──────────────────────

    def _current_folder_config(self):
        """Return the saved layout dict for the current single-folder view, or
        None (aggregate views and unsaved folders have no per-folder layout)."""
        if (not getattr(self, '_view_is_recursive', False)
                and getattr(self, '_view_path', '')):
            return getattr(self, '_folder_column_configs', {}).get(self._view_path)
        return None

    def _save_column_order(self):
        s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        s.setValue('file_column_order', self._column_order)

    def _save_folder_configs(self):
        s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        s.setValue('folder_column_configs', json.dumps(self._folder_column_configs))

    def _record_column_order(self, visual_order: list):
        """Merge the current view's visual order into the persisted global
        order, keeping known-but-absent columns in their old relative spot."""
        seen = set(visual_order)
        self._column_order = list(visual_order) + [
            h for h in self._column_order if h not in seen]
        self._save_column_order()

    def _commit_order(self, visual_order: list):
        """Persist a new visual order — into the folder's saved layout if it
        has one, otherwise into the global default order."""
        cfg = self._current_folder_config()
        if cfg is not None:
            cfg['order'] = list(visual_order)
            self._save_folder_configs()
        else:
            self._record_column_order(visual_order)

    def _apply_column_order(self):
        """Rearrange header sections to match the saved order (the folder's
        layout if present, otherwise the global default). Column 0 (the
        tickbox column) is always pinned at visual position 0 — real
        headers occupy visual_pos + 1 / logical index + 1."""
        if not hasattr(self, 'file_view'):
            return
        cfg = self._current_folder_config()
        order_src = (cfg.get('order') if cfg and cfg.get('order')
                     else self._column_order)
        header  = self.file_view.horizontalHeader()
        headers = self.file_model._headers
        # An empty order_src falls through to identity order, which resets any
        # custom arrangement left over from a previously-viewed folder layout.
        order = [h for h in (order_src or []) if h in headers]
        order += [h for h in headers if h not in order]
        self._applying_column_order = True
        try:
            if header.visualIndex(0) != 0:
                header.moveSection(header.visualIndex(0), 0)
            for visual_pos, name in enumerate(order):
                logical = headers.index(name) + 1
                cur = header.visualIndex(logical)
                target = visual_pos + 1
                if cur != target:
                    header.moveSection(cur, target)
        finally:
            self._applying_column_order = False

    def _on_section_moved(self, *_):
        """User dragged a column header — record the new order. Also
        self-corrects the tickbox column (logical 0) back to visual
        position 0 if a drag moved it away — Qt has no per-section
        "immovable" flag, so this is done after the fact rather than
        prevented outright."""
        if self._applying_column_order:
            return
        header  = self.file_view.horizontalHeader()
        headers = self.file_model._headers
        if header.visualIndex(0) != 0:
            self._applying_column_order = True
            try:
                header.moveSection(header.visualIndex(0), 0)
            finally:
                self._applying_column_order = False
        order = []
        for v in range(header.count()):
            logical = header.logicalIndex(v)
            if logical == 0:
                continue
            order.append(headers[logical - 1])
        self._commit_order(order)

    def _update_columns_indicator(self):
        """Reflect hidden-column count and any saved-folder layout on the
        Columns button so the state is visible at a glance."""
        if not hasattr(self, 'columns_btn') or not hasattr(self, 'file_view'):
            return
        headers = self.file_model._headers
        empty = getattr(self, '_auto_empty_columns', set())
        hidden_names = [headers[i] for i in range(len(headers))
                        if self.file_view.isColumnHidden(i + 1) and headers[i] not in empty]
        empty_names = [h for h in headers if h in empty]
        saved = self._current_folder_config() is not None
        parts = []
        if hidden_names:
            parts.append(f"⊘{len(hidden_names)}")
        if empty_names:
            parts.append(f"{len(empty_names)} empty hidden")
        self.columns_btn.setText("Columns " + " · ".join(parts) if parts else "Columns…")
        tips = []
        if hidden_names:
            tips.append("Hidden by you: " + ", ".join(hidden_names))
        if empty_names:
            tips.append("Hidden because no file here has a value: " + ", ".join(empty_names))
        tip = "\n".join(tips) or "Show, hide or reorder columns in the current view."
        if saved:
            tip += "\nLayout saved for this folder."
        self.columns_btn.setToolTip(tip)

    def _show_columns_dialog(self):
        headers = self.file_model._headers
        header_view = self.file_view.horizontalHeader()
        # A real single folder is selected (not the aggregate or no-selection state)
        single_folder = not self._view_is_recursive and bool(self._view_path)
        dlg = QDialog(self)
        dlg.setWindowTitle("Columns")
        dlg.setMinimumSize(300, 400)
        lay = QVBoxLayout(dlg)
        note = QLabel(
            "Tick to show, untick to hide. Drag rows — or use the arrows — "
            "to reorder. " +
            ("Use “Save for this folder” to keep this layout for this folder."
             if single_folder else
             "Order is saved permanently; hiding lasts for this view."))
        note.setWordWrap(True)
        lay.addWidget(note)
        lst = QListWidget()
        show_item_checkboxes(lst)
        lst.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        lst.setDefaultDropAction(Qt.DropAction.MoveAction)
        # List in the on-screen (visual) order — the tickbox column
        # (logical 0) is never listed here: it's permanently
        # shown/pinned, not one of the dialog's own manageable columns.
        for v in range(header_view.count()):
            logical = header_view.logicalIndex(v)
            if logical == 0:
                continue
            name = headers[logical - 1]
            empty_here = name in self._auto_empty_columns
            item = QListWidgetItem(f"{name}  (empty here)" if empty_here else name)
            item.setData(Qt.ItemDataRole.UserRole, name)   # the real column name
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Unchecked
                if self.file_view.isColumnHidden(logical)
                else Qt.CheckState.Checked)
            lst.addItem(item)

        def _col(i):
            return lst.item(i).data(Qt.ItemDataRole.UserRole)

        def _on_item_changed(item):
            name = item.data(Qt.ItemDataRole.UserRole)
            if name not in headers:
                return
            logical = headers.index(name) + 1
            hide = item.checkState() != Qt.CheckState.Checked
            if name in self._auto_empty_columns or name in self._empty_columns_shown:
                # An empty column: showing/hiding it is a session choice,
                # never written into a saved folder layout.
                if hide:
                    self._empty_columns_shown.discard(name)
                    self._auto_empty_columns.add(name)
                else:
                    self._empty_columns_shown.add(name)
                    self._auto_empty_columns.discard(name)
                self.file_view.setColumnHidden(logical, hide)
                self._update_columns_indicator()
                return
            self.file_view.setColumnHidden(logical, hide)
            cfg = self._current_folder_config()
            if cfg is not None:
                hidden = set(cfg.get('hidden', []))
                hidden.add(name) if hide else hidden.discard(name)
                cfg['hidden'] = sorted(hidden)
                self._save_folder_configs()
            elif self._view_is_recursive:
                self._agg_hidden_columns.add(name) if hide \
                    else self._agg_hidden_columns.discard(name)
            self._update_columns_indicator()

        def _on_reordered(*_):
            self._commit_order([_col(i) for i in range(lst.count())])
            self._apply_column_order()

        def _move_current(delta: int):
            row = lst.currentRow()
            if row < 0 or not (0 <= row + delta < lst.count()):
                return
            item = lst.takeItem(row)
            lst.insertItem(row + delta, item)
            lst.setCurrentRow(row + delta)
            _on_reordered()

        lst.itemChanged.connect(_on_item_changed)
        lst.model().rowsMoved.connect(_on_reordered)
        lay.addWidget(lst)

        # Per-folder save / remove (single-folder views only)
        if single_folder:
            has_cfg = self._current_folder_config() is not None

            def _save_for_folder():
                order  = [_col(i) for i in range(lst.count())]
                hidden = [_col(i) for i in range(lst.count())
                          if lst.item(i).checkState() != Qt.CheckState.Checked
                          and _col(i) not in self._auto_empty_columns]
                self._folder_column_configs[self._view_path] = {
                    'order': order, 'hidden': hidden}
                self._save_folder_configs()
                self.status_bar.showMessage(
                    "Column layout saved for this folder", 4000)
                self._update_columns_indicator()
                dlg.accept()

            def _remove_for_folder():
                self._folder_column_configs.pop(self._view_path, None)
                self._save_folder_configs()
                dlg.accept()
                self._apply_column_order()
                self._apply_column_visibility()

            save_row = QHBoxLayout()
            if has_cfg:
                remove_btn = QPushButton("Remove saved layout")
                remove_btn.clicked.connect(_remove_for_folder)
                save_row.addWidget(remove_btn)
            save_btn = QPushButton("Save for this folder")
            save_btn.clicked.connect(_save_for_folder)
            save_row.addWidget(save_btn)
            save_row.addStretch()
            lay.addLayout(save_row)

        btn_row = QHBoxLayout()
        up_btn = QPushButton("↑")
        up_btn.setFixedWidth(36)
        up_btn.clicked.connect(partial(_move_current, -1))
        btn_row.addWidget(up_btn)
        down_btn = QPushButton("↓")
        down_btn.setFixedWidth(36)
        down_btn.clicked.connect(partial(_move_current, 1))
        btn_row.addWidget(down_btn)
        show_all = QPushButton("Show All")

        def _show_all():
            for i in range(lst.count()):
                lst.item(i).setCheckState(Qt.CheckState.Checked)

        show_all.clicked.connect(_show_all)
        btn_row.addWidget(show_all)
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)
        dlg.exec()

    def _on_filter_progress(self, visible, total):
        self.table_status_label.setText(f"{visible:,} of {total:,} items (filtering…)")

    def _on_filter_done(self, visible, total):
        if visible == total:
            self.table_status_label.setText(f"{total:,} items")
        else:
            self.table_status_label.setText(f"{visible:,} of {total:,} items (filtered)")
        args = self._current_filter_args()
        if self._filter_is_active(args):
            parts = []
            if args.get('text'):
                parts.append(f"text \"{args['text']}\"")
            if 'date_col' in args:
                parts.append(f"{self.filter_date_combo.currentText()} "
                             f"{args['date_from']}–{args['date_to']}")
            if 'types' in args:
                parts.append(f"types {sorted(args['types'])}")
            self._log(f"Filter applied: {', '.join(parts)} — "
                      f"{visible:,} of {total:,} rows visible")

    def _file_total(self) -> int:
        """Every row of the current view, filtered out or not (rowCount
        is only the shown ones)."""
        return len(self.file_model._all_rows)

    def _apply_filter(self):
        if getattr(self, '_file_listing', False):
            return      # applied to the whole list when listing ends (B-80)
        total = self._file_total()
        self.table_status_label.setText(f"0 of {total:,} items (filtering…)")
        self.proxy_model.set_filter(**self._current_filter_args())

    def _clear_filter(self):
        self.filter_input.clear()
        self.filter_date_enable.setChecked(False)
        self._type_filter_selected = None
        self.filter_type_btn.setText("Type: All")
        self.proxy_model.set_filter("", -1)
        self._log(f"Filter cleared in: {self._view_path}")

    # ── Filter+sort presets (app/file_browser_presets.py) ───────────────────

    _LISTING_TIP = ("Waiting for the file list to finish loading: a filter or "
                    "sort now would cover only the files listed so far.")

    # ── the status bar's job slot ───────────────────────────────────────
    # Long jobs (opening a case, listing/sorting/filtering a big File
    # Browser selection) show in one permanent widget on the right of the
    # status bar: ordinary showMessage text is replaced by the next message,
    # so "Sorting…" and the case-open time were lost (B-80, owner
    # 2026-12-02: "I would like to be able to see the time the job has
    # taken to open and sometimes I miss it"). A finished case open leaves
    # its time there until the next case; a File Browser job shows over it
    # while it runs.

    def _setup_job_slot(self) -> None:
        self._job_slot = QWidget()
        lay = QHBoxLayout(self._job_slot)
        lay.setContentsMargins(0, 0, 4, 0)
        self._job_label = QLabel()
        self._job_label.setStyleSheet("font-weight: bold; color: #e07b00;")
        # against the bar, however wide the status bar makes the slot
        self._job_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._job_bar = QProgressBar()
        self._job_bar.setFixedWidth(180)
        self._job_bar.setTextVisible(False)
        lay.addWidget(self._job_label)
        lay.addWidget(self._job_bar)
        self._job_slot.hide()
        self.status_bar.addPermanentWidget(self._job_slot)
        self._job_result = ""          # what stays when no job runs
        self._case_opening = False
        self._case_open_stage = ""
        self._case_open_tree_s = None
        self._job_clock = QTimer(self)
        self._job_clock.setInterval(1000)
        self._job_clock.timeout.connect(self._case_open_tick)

    def _job_slot_show(self, text: str, done: int | None = None, total: int | None = None) -> None:
        """*text*, and a bar that fills (done of total) or, without them,
        just moves."""
        self._job_label.setText(text)
        if total:
            self._job_bar.setRange(0, 1000)
            self._job_bar.setValue(int(1000 * min(done or 0, total) / total))
        else:
            self._job_bar.setRange(0, 0)
        self._job_bar.show()
        self._job_slot.show()

    def _job_slot_idle(self) -> None:
        """No job: the last result (the case-open time), else nothing."""
        self._job_bar.hide()
        self._job_label.setText(self._job_result)
        self._job_slot.setVisible(bool(self._job_result))

    @staticmethod
    def _duration_text(secs: float) -> str:
        if secs < 60:
            return f"{secs:.1f} s"
        m, s = divmod(int(round(secs)), 60)
        return f"{m} min {s:02d} s"

    def _set_case_lock(self, locked: bool) -> None:
        """Everything in the window but the status bar greyed out while a
        case is opened, new or reopened, so nothing is clicked on a case
        that is half there (owner request 2026-12-11). Locked by
        _case_open_begin; unlocked by _after_case_ready (reopen: when every
        case-open job is done; new case: when Process Case has closed and
        its jobs are done) or _case_open_end on a failed open. Dialogs are
        their own windows and still work."""
        self._case_locked = locked
        central = self.centralWidget()
        if central is None:
            return
        overlay = getattr(self, '_case_lock_overlay', None)
        if overlay is None:
            overlay = self._case_lock_overlay = _CaseLockOverlay(central)
        central.setEnabled(not locked)
        self.menuBar().setEnabled(not locked)
        if locked:
            overlay.show_over("Opening case — please wait until it has fully loaded.\n"
                              "Progress is shown in the status bar below.")
        else:
            overlay.hide()

    def _unlock_case_when_idle(self, gen: int) -> None:
        """Unlock once every case-open job and the load worker are done
        (Process Case can start more), for the case-open *gen*."""
        if gen != getattr(self, '_case_open_gen', 0) or not getattr(self, '_case_locked', False):
            return
        if (self._load_jobs_running() or not getattr(self, '_worker_done', True)
                or getattr(self, '_process_dialog_waits', 0)     # Process Case still to open
                or not getattr(self, '_tree_done', True)
                or QApplication.activeModalWidget() is not None):
            QTimer.singleShot(200, lambda: self._unlock_case_when_idle(gen))
            return
        self._set_case_lock(False)

    def _case_open_begin(self) -> None:
        self._set_case_lock(True)
        self._case_open_gen = getattr(self, '_case_open_gen', 0) + 1
        self._case_opening = True
        self._case_open_stage = ""
        self._case_open_tree_s = None
        self._job_result = ""
        self._case_open_tick()
        self._job_clock.start()

    def _case_open_tick(self) -> None:
        if not self._case_opening:
            self._job_clock.stop()
            return
        secs = int(time.monotonic() - getattr(self, '_load_start', time.monotonic()))
        # The count-up only: what the open is doing is the status text on
        # the left (the worker's status_update), which this used to repeat
        # word for word (owner 2026-12-11).
        self._job_slot_show(f"Opening case…  {secs // 60}:{secs % 60:02d}")

    def _case_open_end(self, opened: bool) -> None:
        """The load bar's end (_maybe_hide_load_progress): tree shown and
        the load worker done; then, as Process Case does, the case-open
        background jobs (_load_jobs_running), so the time is to a case
        that is fully ready. It stays in the slot until the next case, and
        goes in the case's activity log."""
        if not self._case_opening:
            return
        running = self._load_jobs_running() if opened else []
        if running:
            gen = self._case_open_gen
            stage = "Finishing: " + ", ".join(running) + "…"
            if stage != self._case_open_stage:       # not every 200 ms
                self._case_open_stage = stage
                self.status_bar.showMessage(stage)

            def again():
                if self._case_open_gen == gen:     # not a newer case's open
                    self._case_open_end(opened)
            QTimer.singleShot(200, again)
            return
        self._case_opening = False
        self._job_clock.stop()
        secs = time.monotonic() - getattr(self, '_load_start', time.monotonic())
        if opened:
            text = f"Case opened in {self._duration_text(secs)}"
            tree = self._case_open_tree_s
            if tree is not None and secs - tree >= 1:
                text += f"  (folder tree at {self._duration_text(tree)})"
        else:
            text = f"Case open stopped after {self._duration_text(secs)}"
            self._set_case_lock(False)      # no _after_case_ready follows
        self._job_result = text
        self._job_slot_idle()
        self._log(text)

    def _file_busy_show(self, text: str, done: int | None = None, total: int | None = None) -> None:
        """A File Browser job in the status bar's job slot (B-80); a case
        still opening keeps the slot."""
        if not self._case_opening:
            self._job_slot_show(text, done, total)

    def _file_busy_hide(self) -> None:
        if hasattr(self, '_job_slot') and not self._case_opening:
            self._job_slot_idle()

    def _set_file_listing(self, listing: bool) -> None:
        """While a selection is still being listed, filter, sort and
        presets are off (B-80, owner: "block filtering until the data has
        finished loading"): on the first page alone they looked like a
        result for every file. Whatever filter or preset is set is applied
        to the whole list when listing ends."""
        self._file_listing = listing
        if not hasattr(self, 'preset_combo'):
            return
        tip = self._LISTING_TIP if listing else ""
        if listing:
            self._set_plain_filter_enabled(False)
        else:
            self._set_plain_filter_enabled(self._active_preset_name is None)
        for w in (self.preset_combo, self.preset_edit_btn, self.preset_new_btn):
            w.setEnabled(not listing)
        if not listing:
            self.preset_edit_btn.setEnabled(self.preset_combo.currentText() != self._NO_PRESET_LABEL)
        self.filter_bar_widget.setToolTip(tip)
        self.file_view.horizontalHeader().setSectionsClickable(not listing)
        self.file_view.horizontalHeader().setToolTip(tip)

    def _file_browser_settling(self) -> bool:
        """The File Browser's rows are not final yet: a big selection
        still being listed, or a sort/filter of it still running (its
        shown rows are cleared until the result is in)."""
        m = self.file_model
        if getattr(self, '_file_listing', False) or getattr(m, 'working', False):
            return True
        if not isinstance(m, LazySelectionModel):
            return False
        if m.complete:
            # new Header Scan types start the media flags again: wait for
            # them rather than check every file on this switch (B-95)
            self._install_media_flagger(m)
        return not m.complete or m.flags_pending()

    def _media_show_waiting(self) -> None:
        """The File Browser's rows are not final: show nothing rather than
        a part, and load when they are (_media_follow_file_browser)."""
        self._start_thumbnail_load([], 0)
        self._media_context = None
        self._media_status.setText(
            "Waiting for the File Browser to finish listing, sorting or "
            "filtering — the media will show when it is done.")

    def _media_follow_file_browser(self) -> None:
        """The Media Browser, if it is on screen, shows the File
        Browser's media once its rows are final (B-87): it read them when
        its tab was shown, so a type filter or sort still running then
        left it empty (0 of 263,018 graphics on the 1.56 million file
        image) and nothing loaded it again. The File Browser's selected
        file stays selected if it is media."""
        if (self.center_tabs.currentIndex() != 1 or self._file_browser_settling()
                or self._media_showing_embedded or self._media_showing_user_only):
            return
        if self._file_model_media()[0] == self._media_context:
            return
        sel = self._selected_file_path
        self._pending_media_selection = sel if sel and self._is_media_file(sel) else None
        self._load_media_from_file_model()

    def _on_file_work_progress(self, what: str, done: int, total: int) -> None:
        if self._file_listing:
            return      # the listing's own progress is on show
        if what == 'Sorting':
            self._file_busy_show(f"Sorting {total:,} rows…", done, total)
            self.table_status_label.setText(f"{total:,} items  (sorting…)")
        else:
            self._file_busy_show(f"Filtering {total:,} rows…", done, total)

    def _on_file_work_finished(self) -> None:
        if self._file_listing:
            return
        self._file_busy_hide()
        self._media_follow_file_browser()
        if self.table_status_label.text().endswith("(sorting…)"):
            self._refresh_table_status()   # a sort alone: no filter_done to set the count

    def _set_plain_filter_enabled(self, enabled: bool) -> None:
        """Grey out the plain text/date/type filter row while a preset is
        active, and re-enable it when control is handed back to "(No
        Preset)" — the two mechanisms are deliberately never composed
        (see the preset-dropdown comment in _setup_file_tab's own
        toolbar construction for why)."""
        for w in (self.filter_col_combo, self.filter_input,
                 self.filter_date_enable, self.filter_date_combo,
                 self.filter_date_from, self.filter_date_to,
                 self.filter_type_btn, self.filter_go_btn, self.filter_clear_btn):
            w.setEnabled(enabled)

    def _refresh_preset_combo(self, select: str | None = None) -> None:
        """"(No Preset)", then the Filters, then the Views, each under a
        heading that can't be chosen (owner 2026-12-12)."""
        combo = self.preset_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(self._NO_PRESET_LABEL)
        for heading, group in (("Filters", file_browser_presets.filters()),
                               ("Views", file_browser_presets.views())):
            if not group:
                continue
            combo.insertSeparator(combo.count())
            combo.addItem(heading)
            combo.model().item(combo.count() - 1).setEnabled(False)
            for p in group:
                combo.addItem(p['name'])
                combo.setItemData(combo.count() - 1,
                                  "Selects the files it finds, then filters them"
                                  if file_browser_presets.is_view(p)
                                  else "Filters the files listed now",
                                  Qt.ItemDataRole.ToolTipRole)
        target = select if select is not None else self._NO_PRESET_LABEL
        idx = combo.findText(target)
        if idx >= 0 and not combo.model().item(idx).isEnabled():
            idx = -1                          # a heading's text, not a preset
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)
        self.preset_edit_btn.setEnabled(combo.currentText() != self._NO_PRESET_LABEL)

    def _on_preset_selected(self, name: str) -> None:
        self.preset_edit_btn.setEnabled(name != self._NO_PRESET_LABEL)
        if name == self._NO_PRESET_LABEL:
            self._active_preset_name = None
            self._set_plain_filter_enabled(True)
            self._apply_filter()
            return
        preset = file_browser_presets.find(name)
        if file_browser_presets.is_view(preset):
            # a view selects its files first (asks before replacing the
            # selection, and to process when it needs it); the dropdown
            # shows it once it is open, else goes back to what it showed
            self._open_view(preset, 'files')
            QTimer.singleShot(0, lambda: self._refresh_preset_combo(
                select=self._active_preset_name))
            return
        self._active_preset_name = name
        self._set_plain_filter_enabled(False)
        if preset is not None:
            self._apply_preset(preset)

    def _apply_view_to_file_browser(self, view: dict | None) -> None:
        """A view opened from the File Browser's dropdown: its filter and
        sort become the active preset (kept on every folder rebuild, as a
        filter's is: _apply_active_filter)."""
        if not view:
            return
        self._active_preset_name = view['name']
        self._set_plain_filter_enabled(False)
        self._refresh_preset_combo(select=view['name'])
        self._apply_preset(view)

    def _apply_preset(self, preset: dict) -> None:
        """Translate *preset* (app/file_browser_presets.py's own dict
        shape) into FileTableModel.set_filter/sort_multi calls against
        the CURRENT file model's real column indexes — called both when
        the dropdown picks a preset and, via _apply_active_filter, every
        time a folder is (re)loaded while one stays active."""
        if self.file_model is None:
            return
        headers = self.file_model._headers

        def _col(name):
            return headers.index(name) if name in headers else -1

        extra_date_filters = []
        for df in preset.get('date_filters', []):
            c = _col(df['column'])
            if c >= 0:
                extra_date_filters.append({'col': c, 'from': df['from'], 'to': df['to']})

        extra_text_filters = []
        for tf in preset.get('text_filters', []):
            cols = [c for c in (_col(h) for h in tf['columns']) if c >= 0]
            if cols:
                extra_text_filters.append(
                    {'cols': cols, 'mode': tf['mode'], 'values': tf['values']})

        type_col, types = -1, None
        tfl = preset.get('type_filter')
        if tfl and 'Type' in headers:
            type_col = headers.index('Type')
            types = set(tfl['types'])

        total = self._file_total()
        self.table_status_label.setText(f"0 of {total:,} items (filtering…)")
        self.proxy_model.set_filter(
            text='', col=-1, type_col=type_col, types=types,
            extra_date_filters=extra_date_filters,
            extra_text_filters=extra_text_filters)

        levels = []
        for sl in preset.get('sort', []):
            c = _col(sl['column'])
            if c >= 0:
                levels.append((c, bool(sl['descending'])))
        if levels:
            self.proxy_model.sort_multi(levels)

    def _apply_active_filter(self, fallback_args: dict | None) -> bool:
        """Single chokepoint called by every folder-view rebuild (plain
        navigation, recursive, checked-folders aggregate) once its rows
        are fully populated: re-applies the active preset if one is set
        (so it survives navigating to a new folder, not just the folder
        it was picked on), else falls back to *fallback_args* (the plain
        toolbar's own current filter, only when preserve_filter asked
        for it to survive — unchanged pre-existing behavior). Returns
        True if either path actually applied some real filter, so the
        caller knows whether to fall through to its own "nothing was
        filtered" branch (scroll-position/select_path restore)."""
        if self._active_preset_name:
            preset = file_browser_presets.find(self._active_preset_name)
            if preset is not None:
                self._apply_preset(preset)
                return True
        if fallback_args is not None and self._filter_is_active(fallback_args):
            self.proxy_model.set_filter(**fallback_args)
            return True
        return False

    def _current_type_values_for_preset_dialog(self) -> list:
        return self._known_type_values()   # never the rows (B-88)

    def _edit_current_preset(self) -> None:
        name = self.preset_combo.currentText()
        if name == self._NO_PRESET_LABEL:
            return
        preset = file_browser_presets.find(name)
        if preset is None:
            return
        dlg = self._preset_dialog(preset)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if dlg.was_deleted():
            file_browser_presets.delete(name)
            was_active = (self._active_preset_name == name)
            if (getattr(self, '_active_view', None) or {}).get('name') == name:
                self._leave_view()
            self._refresh_views_everywhere()
            if was_active:
                self._on_preset_selected(self._NO_PRESET_LABEL)
            return
        new_preset = dlg.result_preset()
        file_browser_presets.upsert(new_preset)
        was_active = (self._active_preset_name == name)
        if dlg.open_requested():
            self._refresh_views_everywhere()
            self._open_view(new_preset, 'files')
            return
        if file_browser_presets.is_view(new_preset):
            # an edited view is used the next time it is opened (or now:
            # Save & Open); the dropdown keeps what it showed
            if was_active:
                self._active_preset_name = new_preset['name']
            self._refresh_views_everywhere()
            return
        self._refresh_preset_combo(select=new_preset['name'])
        self._refresh_media_view_combo()
        if was_active or new_preset['name'] == name:
            self._on_preset_selected(new_preset['name'])

    def _preset_dialog(self, preset: dict | None) -> 'FilterSortPresetDialog':
        """The Filter / View dialog, with the folder open now and the
        ticked folders on offer for a view's folders."""
        headers = self.file_model._headers if self.file_model else self.file_headers
        fm, md = self.folder_map, self.full_metadata
        return FilterSortPresetDialog(
            headers, self._current_type_values_for_preset_dialog(), preset, self,
            current_folder=getattr(self, '_view_path', None) or None,
            ticked_folders=self._checked_folders,
            folder_exists=lambda f: f in fm or (md is not None and f in md))

    def _new_preset(self) -> None:
        dlg = self._preset_dialog(None)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.was_deleted():
            return
        new_preset = dlg.result_preset()
        if file_browser_presets.find(new_preset['name']) is not None:
            if QMessageBox.question(
                    self, "Replace Preset",
                    f"A preset named \"{new_preset['name']}\" already exists — replace it?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        file_browser_presets.upsert(new_preset)
        self._refresh_views_everywhere()
        if file_browser_presets.is_view(new_preset):
            if dlg.open_requested():
                self._open_view(new_preset, 'files')
            return
        self._refresh_preset_combo(select=new_preset['name'])
        self._on_preset_selected(new_preset['name'])

    def _get_zip_handle(self) -> "CachedZipView | None":
        """Return the shared zip-metadata handle, opening it lazily on
        first use -- usually already a CachedZipView by the time this is
        called at all, set proactively in on_metadata_ready below once
        the local .zcd cache is confirmed valid; this lazy path is only
        the fallback for whatever set that up not having run yet. Every
        real caller (hex_viewer.py) only ever calls .getinfo() on the
        result, never a data read -- exactly what CachedZipView provides.

        Deliberately never a raw zipfile.ZipFile fallback on the main
        archive (this project's own standing Convention has no exception
        for this case) — can return None when .zcd genuinely isn't
        available, which every real caller already handles: hex_viewer.py
        calls .getinfo() inside its own try/except, so a None handle
        surfaces as the same honest load-error it already shows for any
        other failure, not a crash."""
        if self._zip_handle is None:
            if self._zip_open_future is not None:
                try:
                    self._zip_handle = self._zip_open_future.result()
                except Exception:
                    self._zip_handle = None
                self._zip_open_future = None
            if self._zip_handle is None:
                infos = _cd_cache_load(self.zip_path, self._case_dir) if self._case_dir else None
                self._zip_handle = CachedZipView(self.zip_path, infos) if infos is not None else None
        return self._zip_handle

    def _in_zip(self, ui_path) -> bool:
        if self._zip_ui_paths is not None:
            return ui_path in self._zip_ui_paths
        return self._adapter.resolve(ui_path) in self.zip_names

    def _should_hide_folder(self, path: str) -> bool:
        """Return True when this folder should be suppressed from both tree and browser.

        Single source of truth — used by _populate_tree_children_batched and _classify_entry
        so the two views can never show different sets of folders.

        """
        if not self._hide_empty_folders:
            return False
        if path in self._nested_archive_map:
            return False  # extracted archives are always browseable
        if path in self._leveldb_folder_map:
            return False  # decoded LevelDB folders are always browseable
        if path in self._missing_plist_paths:
            return False
        if path not in self._folder_sizes:
            return False
        return self._folder_total_size(path) == 0 or path in self._metadata_only_folders

    def _is_empty_folder_entry(self, ui_path) -> bool:
        """True when the ZIP contains a bare directory entry for this path
        (trailing slash). A set lookup once _start_empty_folder_scan has
        listed them for the case; until then, the per-path check."""
        empty = self._empty_folder_entries
        if empty is not None:
            return ui_path in empty
        return (self._adapter.resolve(ui_path) + "/") in self.zip_names

    def _start_empty_folder_scan(self) -> None:
        """List the case's empty-folder entries once, on the background pool.
        Needed because metadata size can't tell them from files: Cellebrite
        gives a folder its directory size (IOS17: 17,210 of 17,217 empty
        folders have 64, 96, 128...), so _classify_entry's old "size > 0 is a
        file" shortcut showed almost all of them as blank "Other" files.
        Also makes _is_folder_path a set lookup: 0.55 s of the 1 s a
        recursive "Selected Only" click on IOS17's mobile/ took."""
        self._empty_folder_entries = None
        self._empty_folder_seq = getattr(self, '_empty_folder_seq', 0) + 1
        my_seq = self._empty_folder_seq
        known = (getattr(getattr(self, 'worker', None), '_ui_extras', None) or {}).get('empty_folders')
        if known is not None:
            # from the load snapshot (ffs_metadata._empty_folder_entries),
            # made a set on the loading thread: no scan, no copy here
            self._empty_folder_entries = known
            return
        adapter, names = self._adapter, self.zip_names
        # Copies taken here, before the GUI changes them; cheap for the file
        # table (it shares the mapped file), read in full on the worker only.
        keys = _copy_metadata(self.full_metadata)
        folder_map = self.folder_map.copy()

        def _scan():
            resolve = adapter.resolve
            folders = set(folder_map)         # one set: a C lookup per path below
            out = []
            for n, p in enumerate(keys):
                if n % 5000 == 0:
                    time.sleep(0)             # let the GUI thread have the GIL
                if p not in folders and (resolve(p) + '/') in names:
                    out.append(p)
            return frozenset(out)
        fut = _CASE_OPEN_POOL.submit(_scan)
        self._track_load_job('empty folders', fut)

        def _poll():
            if my_seq != self._empty_folder_seq:
                return                        # a newer archive load superseded this one
            if not fut.done():
                QTimer.singleShot(50, _poll)
                return
            try:
                self._empty_folder_entries = fut.result()
            except Exception:
                return                        # stays on the per-path check
            self._refresh_current_file_view(preserve_filter=True)
        QTimer.singleShot(50, _poll)

    def _folder_total_size(self, folder_path: str) -> int:
        return self._folder_sizes.get(folder_path, 0)

    def _bundle_for_path(self, path):
        """Return the bundle ID for the nearest GUID ancestor of path, or None."""
        parts = [p for p in path.split('/') if p]
        for part in parts:
            if part in self.guid_to_bundle:
                return self.guid_to_bundle[part]
        return None

    def _refresh_table_status(self):
        if getattr(self.file_model, 'working', False):
            return      # its sort/filter progress is on show; filter_done sets the count (B-80)
        total = self._file_total()
        visible = self.proxy_model.rowCount()
        is_filtered = bool(self.filter_input.text())
        parts = []
        if self._view_path:
            parts.append(self._view_path)
        bundle = self._bundle_for_path(self._view_path) if self._view_path else None
        if bundle:
            parts.append(bundle)
        if is_filtered:
            parts.append(f"{visible:,} of {total:,} items (filtered)")
        else:
            parts.append(f"{total:,} items")
        self.table_status_label.setText("  |  ".join(parts))

    # ── Media browser ────────────────────────────────────────────────────────

    def _on_center_tab_changed(self, index):
        self._hex_source_toggle.setVisible(index == 3)
        # Keyword Search's hit navigator belongs to that tab's selected row
        self._hex_hit_nav.setVisible(
            index == self._SEARCH_TAB_INDEX and bool(getattr(self, '_search_hit_nav', None)))
        # "Selected only" tree auto-switch — added 2026-09-26, direct
        # request: "when you go to the gallery it switches to this view
        # automatically and switch back in file browser." Media Browser
        # only auto-switches ON when there's actually something in scope
        # (nothing to disambiguate otherwise — forcing it on for an
        # ordinary single-folder gallery view would just show an empty
        # tree); File Browser always switches back to the full tree.
        # Keyword Search/Artifact Viewer (2/3) are untouched — the tree
        # is hidden on those tabs anyway (see the splitter-collapse logic
        # right below).
        if index == 0:
            self._apply_selected_only(False)
        elif index == 1 and self._selected_only_scope:
            self._apply_selected_only(True)
        if index in (2, 3, TIMELINE_TAB_INDEX):
            # Save current tree width and collapse it for full-width tabs
            sizes = self.splitter.sizes()
            if sizes[0] > 0:
                self._tree_splitter_sizes = sizes
            self.splitter.setSizes([0, sum(sizes)])
            if index == TIMELINE_TAB_INDEX:
                # Built (or found up to date) when first shown for a case.
                self._timeline_on_shown()
            elif index == 2:
                self._update_search_status_bar()
                # Restore Keyword Search's own last-viewed hit into the
                # shared bottom panel — same reasoning as the File Browser/
                # Artifact Viewer resyncs below/above. A no-op if nothing
                # is currently selected in the results tree.
                self._on_search_row_selected()
            else:
                # Artifact Viewer: deliberately no tree/report refresh here
                # — see Conventions: "Per-tab state on switching" — but DO
                # resync the shared bottom Hex panel to the currently
                # selected report row. The panel is shared across every
                # center tab, so if the examiner used the File Browser's
                # own hex preview while away, it's now showing THAT file,
                # not this tab's row — re-deriving it from the still-intact
                # row selection (never cleared on tab-away, see below)
                # restores "where I left off" for the Artifact Viewer
                # specifically, the same way switching Record/Attachment
                # already does for a row that's already selected. A no-op
                # if nothing was ever selected in this report yet.
                self._on_art_hex_source_toggled()
            return
        # Switching away — restore tree if it was hidden
        if self.splitter.sizes()[0] == 0 and self._tree_splitter_sizes:
            self.splitter.setSizes(self._tree_splitter_sizes)
        if index == 1:
            # Showing the embedded-media sweep's own results, OR a view's
            # files (_show_view_files) — leave either alone rather than
            # silently reverting to the last-selected folder. Only picking an ordinary folder again
            # (_load_media_from_file_model, which clears both flags)
            # exits either view.
            if self._media_showing_embedded or self._media_showing_user_only:
                self._resync_media_hex_preview()
                return
            if self._file_browser_settling():
                self._media_show_waiting()
                return
            # Determine pending selection from the file browser
            if self._selected_file_path and self._is_media_file(self._selected_file_path):
                self._pending_media_selection = self._selected_file_path
            else:
                self._pending_media_selection = None

            # Context is the exact ordered tuple of media paths currently visible.
            # Any change — folder, selection, filter, sort — produces a different tuple
            # and triggers a reload. Same paths in same order means no reload needed.
            # _is_media_file (not a bare MEDIA_EXTENSIONS check) so this stays
            # consistent with _load_media_from_file_model's own definition of
            # "media" — see that shared method's own docstring.
            # Kept by the model until its rows change: a pass over every row
            # here took 10 s per switch on 2.19 million rows (2026-11-21).
            new_context = self._file_model_media()[0]

            if new_context == self._media_context:
                # Nothing changed — grid model already loaded, just re-apply selection.
                # Checked against _media_all_paths (the whole folder), not
                # just the currently displayed page's own model — since
                # pagination (2026-09-24) a pending selection may be on a
                # DIFFERENT page than what's shown right now;
                # _select_media_item itself switches pages if needed.
                if self._pending_media_selection and \
                        self._pending_media_selection in self._media_all_paths:
                    self._select_media_item(self._pending_media_selection)
                else:
                    # No File Browser selection pending sync — _select_media_item
                    # above (which also resyncs hex) won't fire, so the shared
                    # hex panel needs its own explicit resync here instead;
                    # see _resync_media_hex_preview's own docstring.
                    self._resync_media_hex_preview()
                self._pending_media_selection = None
                return

            self._load_media_from_file_model()
        elif index == 0:
            # Switching back to File Browser — select the media file that was selected
            if self._selected_media_path:
                self._select_file_in_table(self._selected_media_path)
            # Restore File Browser's OWN last-previewed file into the
            # shared bottom panel — it may currently be showing a Keyword
            # Search hit or an Artifact record instead, from whatever tab
            # was active in between. See "Per-tab state on switching".
            self._resync_file_browser_preview()

    _TIME_HEADERS = ('Created', 'Changed', 'Modified')

    def _update_filter_columns(self, headers):
        """Reconfigure the text/date column combos and type filter for new headers."""
        string_headers = [h for h in headers
                          if h not in self._TIME_HEADERS and h != 'Type']
        prev_text_col = self.filter_col_combo.currentText()
        self.filter_col_combo.blockSignals(True)
        self.filter_col_combo.clear()
        self.filter_col_combo.addItem("All")
        for h in string_headers:
            self.filter_col_combo.addItem(h)
        if prev_text_col in string_headers or prev_text_col == "All":
            self.filter_col_combo.setCurrentText(prev_text_col)
        elif 'Name' in string_headers:
            self.filter_col_combo.setCurrentText('Name')
        self.filter_col_combo.blockSignals(False)

        prev = self.filter_date_combo.currentText()
        self.filter_date_combo.blockSignals(True)
        self.filter_date_combo.clear()
        date_headers = [h for h in headers if h in self._TIME_HEADERS]
        for h in date_headers:
            self.filter_date_combo.addItem(h)
        if prev in date_headers:
            self.filter_date_combo.setCurrentText(prev)
        elif 'Modified' in date_headers:
            self.filter_date_combo.setCurrentText('Modified')
        self.filter_date_combo.blockSignals(False)
        has_dates = bool(date_headers)
        self.filter_date_enable.setVisible(has_dates)
        self.filter_date_combo.setVisible(has_dates)
        self.filter_date_from.setVisible(has_dates)
        self.filter_date_to.setVisible(has_dates)
        if not has_dates:
            self.filter_date_enable.setChecked(False)
        self.filter_type_btn.setVisible('Type' in headers)
        # Headers changed → previously selected types may not exist any more
        self._type_filter_selected = None
        self.filter_type_btn.setText("Type: All")

    def _set_date_filter_enabled(self, on: bool):
        self.filter_date_combo.setEnabled(on)
        self.filter_date_from.setEnabled(on)
        self.filter_date_to.setEnabled(on)

    def _on_date_filter_toggled(self, on: bool):
        self._set_date_filter_enabled(on)
        self._date_autofill_gen = getattr(self, '_date_autofill_gen', 0) + 1
        if on and isinstance(self.file_model, LazySelectionModel):
            # a big selection: the range is found in slices (no rows
            # built), then the filter applied with it (B-98)
            self._autofill_date_range_then_filter()
            return
        if on:
            self._autofill_date_range()
        self._apply_filter()

    def _autofill_date_range_then_filter(self) -> None:
        model = self.file_model
        header = self.filter_date_combo.currentText()
        if header not in model._headers or getattr(self, '_file_listing', False):
            self._apply_filter()
            return
        gen = self._date_autofill_gen
        n = len(model._vis or model._ids)
        if n > 10 * _SLICE:
            self.table_status_label.setText(f"Finding the dates of {n:,} items…")

        def alive():
            return (gen == self._date_autofill_gen and model is self.file_model
                    and self.filter_date_enable.isChecked())

        def done(rng):
            if rng:
                self._set_date_range(*rng)
            self._apply_filter()
        _run_in_slices(model.date_range_steps(model._headers.index(header)), alive, done)

    def _apply_filter_if_date_enabled(self):
        if self.filter_date_enable.isChecked():
            self._apply_filter()

    def _autofill_date_range(self):
        """Initialise from/to with the oldest and newest dates of the rows
        currently shown in the file window."""
        if not self.file_model:
            return
        headers = self.file_model._headers
        header = self.filter_date_combo.currentText()
        if header not in headers:
            return
        col  = headers.index(header)
        rows = self.file_model._rows or self.file_model._all_rows
        dates = [r[0][col][:10] for r in rows
                 if col < len(r[0]) and r[0][col]]
        if not dates:
            return
        self._set_date_range(min(dates), max(dates))

    def _set_date_range(self, lo: str, hi: str):
        """Set both date editors ('YYYY-MM-DD' strings) without re-filtering."""
        for de, val in ((self.filter_date_from, lo), (self.filter_date_to, hi)):
            d = QDate.fromString(val, 'yyyy-MM-dd')
            if d.isValid():
                de.blockSignals(True)
                de.setDate(d)
                de.blockSignals(False)

    def _filter_by_date(self, header: str, date_str: str, week: bool):
        """Activate the date filter for *header*, same day or a week window
        centred on *date_str* (right-click 'Filter by Date' actions)."""
        d = QDate.fromString(date_str[:10], 'yyyy-MM-dd')
        if not d.isValid():
            return
        self.filter_date_combo.blockSignals(True)
        self.filter_date_combo.setCurrentText(header)
        self.filter_date_combo.blockSignals(False)
        if week:
            lo, hi = d.addDays(-3), d.addDays(3)
        else:
            lo, hi = d, d
        self._set_date_range(lo.toString('yyyy-MM-dd'), hi.toString('yyyy-MM-dd'))
        self.filter_date_enable.blockSignals(True)
        self.filter_date_enable.setChecked(True)
        self.filter_date_enable.blockSignals(False)
        self._set_date_filter_enabled(True)
        self._apply_filter()

    _FOLDER_TYPE_NAMES = {'Folder', 'Empty Folder', 'Folder - Metadata Only'}

    # Types _classify_entry gives that are not in the extension table
    _EXTRA_TYPE_NAMES = ('Web Cache', 'Other', 'Archive', 'LevelDB', 'Not in Zip')

    def _known_type_values(self) -> list:
        """Every Type the File Browser can show in this case, without
        looking at the rows: the extension table's types, the Header Scan
        types, "<type> (EM)" for files with embedded media, the special
        ones _classify_entry gives, and the folder types. B-88: the Type
        menu asked the view which types it held (distinct_values), which
        built every row of a big lazy selection on the window thread, 11.5
        and 15.5 s on Windows (2026-12-02), and ticking a type asked again;
        owner: "Show all type options always (empty filter result is
        fine)"."""
        types = set(_EXT_TO_TYPE.values()) | set(self._EXTRA_TYPE_NAMES)
        overrides = getattr(self, '_header_type_overrides', None) or {}
        types.update(overrides.values())
        for c in getattr(self, '_embedded_media_containers', None) or ():
            ft = _get_file_type(c.rsplit('/', 1)[-1])
            if ft == 'Other':
                ft = overrides.get(c, 'Other')
            types.add(f'{ft} (EM)')
        types.update(self._FOLDER_TYPE_NAMES)
        types.discard(None)
        types.discard('')
        return sorted(types)

    def _populate_type_menu(self):
        self._type_menu.clear()
        all_act = self._type_menu.addAction("All Types")
        all_act.triggered.connect(partial(self._set_type_filter, None))
        self._type_menu.addSeparator()
        values = self._known_type_values()
        folder_vals = [v for v in values if v in self._FOLDER_TYPE_NAMES]
        file_vals   = [v for v in values if v not in self._FOLDER_TYPE_NAMES]
        selected = self._type_filter_selected

        def _checked(v):
            return selected is None or v in selected

        files_act = self._type_menu.addAction("Files")
        files_act.setCheckable(True)
        files_act.setChecked(all(map(_checked, file_vals)) if file_vals else True)
        files_act.toggled.connect(partial(self._toggle_type_group, file_vals))
        folders_act = self._type_menu.addAction("Folders")
        folders_act.setCheckable(True)
        folders_act.setChecked(all(map(_checked, folder_vals)) if folder_vals else True)
        folders_act.toggled.connect(partial(self._toggle_type_group, folder_vals))
        self._type_menu.addSeparator()
        for v in file_vals:
            act = self._type_menu.addAction(v)
            act.setCheckable(True)
            act.setChecked(_checked(v))
            act.toggled.connect(partial(self._on_type_menu_toggled, v))

    def _all_type_values(self) -> set:
        return set(self._known_type_values())

    def _toggle_type_group(self, values: list, checked: bool):
        all_values = self._all_type_values()
        cur = (set(all_values) if self._type_filter_selected is None
               else set(self._type_filter_selected))
        cur = cur | set(values) if checked else cur - set(values)
        self._set_type_filter(None if cur >= all_values else cur)

    def _on_type_menu_toggled(self, value: str, checked: bool):
        self._toggle_type_group([value], checked)

    def _set_type_filter(self, selected: set | None):
        self._type_filter_selected = selected
        self.filter_type_btn.setText(
            "Type: All" if selected is None else "Type: Filtered")
        self._apply_filter()

    def _current_filter_args(self) -> dict:
        """Collect the filter bar's state into kwargs for FileTableModel.set_filter."""
        headers = self.file_model._headers if self.file_model else self.file_headers
        args: dict = {'text': self.filter_input.text()}
        sel = self.filter_col_combo.currentText()
        if sel != "All" and sel in headers:
            args['text_cols'] = [headers.index(sel)]
        else:
            args['text_cols'] = [i for i, h in enumerate(headers)
                                 if h not in self._TIME_HEADERS and h != 'Type']
        if (self.filter_date_enable.isChecked()
                and self.filter_date_combo.currentText() in headers):
            args['date_col']  = headers.index(self.filter_date_combo.currentText())
            args['date_from'] = self.filter_date_from.date().toString('yyyy-MM-dd')
            args['date_to']   = self.filter_date_to.date().toString('yyyy-MM-dd')
        if self._type_filter_selected is not None and 'Type' in headers:
            args['type_col'] = headers.index('Type')
            args['types']    = set(self._type_filter_selected)
        return args

    @staticmethod
    def _filter_is_active(args: dict) -> bool:
        return bool(args.get('text')) or 'date_col' in args or 'types' in args

    def _zip_stem(self):
        """Return (parent_dir, stem) for the currently loaded archive."""
        p = pathlib.Path(self.zip_path)
        return p.parent, p.stem

    def _get_export_dir(self):
        if self._case_dir:
            return os.path.join(self._case_dir, 'Export')
        parent, stem = self._zip_stem()
        return str(parent / f"{stem}_Export")

    def _get_or_ask_case_dir(self, zip_path: str) -> str | None:
        """Return the case_dir for zip_path, showing CaseSettingsDialog if
        needed (name only — see that class's own docstring for the
        header-scan-tier/find-archives picker this used to also have,
        replaced 2026-09-26 by Process Case owning all of that instead,
        triggered once by _open_process_dialog_for_new_case right after
        the first-load Timestamp Display dialog's OK)."""
        existing = self._archive_entry(zip_path)
        if existing and existing.get('case_dir'):
            stored = existing['case_dir']
            if os.path.isdir(stored):
                return stored
            # Case folder has moved or been deleted
            btn = QMessageBox.question(
                self, "Case Folder Not Found",
                f"The case folder could not be found:\n\n{stored}\n\n"
                "Would you like to locate it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if btn == QMessageBox.StandardButton.Yes:
                new_case = QFileDialog.getExistingDirectory(
                    self, "Locate Case Folder", os.path.dirname(stored))
                if new_case and os.path.isdir(new_case):
                    has_sidecar = _cd_sidecar_hash(zip_path, new_case) is not None
                    if not has_sidecar:
                        # A moved case folder always carries its sidecar with it.
                        # No sidecar here means this is not the right folder.
                        QMessageBox.warning(
                            self, "No Case Data Found",
                            "The selected folder does not contain case data for "
                            f"this archive:\n\n{new_case}\n\n"
                            "Please select the folder that was previously used as "
                            "the case folder, or create a new one below.",
                        )
                    elif _do_path_change_check(self, zip_path, new_case):
                        self._upsert_archive(zip_path, new_case)
                        return new_case
                    # else: mismatch error shown by _do_path_change_check
            # User declined or didn't pick — fall through to CaseSettingsDialog

        prefs = _load_prefs()
        base_folder = prefs.get('case_data_root', '').strip()
        if not base_folder or not os.path.isdir(base_folder):
            for e in self._ffs_archives:
                cd = e.get('case_dir', '')
                if cd and os.path.isdir(cd):
                    base_folder = os.path.dirname(cd)
                    break
        dlg = CaseSettingsDialog(zip_path, base_folder, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        case_dir = dlg.case_dir
        self._upsert_archive(zip_path, case_dir)
        return case_dir

    def _get_log_path(self):
        parent, stem = self._zip_stem()
        return str(parent / f"{stem}_audit_log.txt")

    def _log(self, message):
        if not self.zip_path:
            return
        ts = datetime.now(tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
        try:
            with open(self._get_log_path(), 'a', encoding='utf-8') as f:
                f.write(f"[{ts}] {message}\n")
        except OSError:
            pass

    def _reset_tree_model(self):
        # Invalidate in-flight populate batches — their closures hold items of
        # the model being replaced, and touching those after the swap would
        # raise "Internal C++ object already deleted".
        self._tree_gen += 1
        self._tree_pending_jobs.clear()
        self.tree_model = QStandardItemModel()
        self.tree_model.setHorizontalHeaderLabels(['Folder Structure'])
        self.tree_model.itemChanged.connect(self.on_tree_item_changed)

    def handle_table_double_click(self, index):
        source = self.proxy_model.mapToSource(index)
        ui_path = self.file_model.index(source.row(), 0).data(Qt.ItemDataRole.UserRole)
        if ui_path in self.folder_map:
            self.navigate_tree_to_path(ui_path)
            if ui_path in self._embedded_media_containers:
                # A database, plist or web cache record with embedded media:
                # go inside it (the media) AND show the container itself in
                # the preview below — Database tab for SQLite, Text tab for a
                # plist or cache record (owner request, 2026-10-22/23).
                if self._view_path != ui_path:
                    # The tree jump didn't land (e.g. the container isn't
                    # in the current tree scope): open it in the list anyway.
                    self._view_path = ui_path
                    self._view_folder_recursive = False
                    self._view_is_recursive = False
                    self._refresh_folder_view(preserve_filter=False)
                def _show_container(p=ui_path):
                    self._load_file_preview(p)
                    if self.preview_tabs.currentIndex() not in (
                            self._sql_tab_index, self._segb_tab_index):
                        self.preview_tabs.setCurrentIndex(1)   # Text
                # After the navigation settles, so the folder change can't
                # clear the preview again.
                QTimer.singleShot(0, _show_container)
        elif ui_path in self._nested_virtual_paths:
            self._load_virtual_entry_preview(ui_path)
        elif ui_path and self._in_zip(ui_path):
            self._load_file_preview(ui_path)

    def _render_as_text(self, data: bytes, name: str) -> str | None:
        """Return a (possibly pretty-printed) string for *data*, or None if binary."""
        # A web cache record (any app) shows its own information.
        import chrome_cache
        if chrome_cache.looks_like_record(data):
            return chrome_cache.format_record_text(data)
        import webkit_cache
        import firefox_cache
        text = webkit_cache.format_record_text(data) or firefox_cache.format_entry_text(data)
        if text:
            return text
        if data[:6] == b'bplist':
            # Binary plist — not text at all, but decodable structured data.
            # artifact_runner.decode_plist_blob is the project's one real
            # plist decoder (plistlib, transparently unarchiving an
            # NSKeyedArchiver payload via nska_deserialize when present,
            # falling back to a tolerant binary-plist reader for a file
            # with one out-of-range CFDate poisoning the whole parse — see
            # that function's own docstring for a real example recovered
            # from this project's own test data) — reused here rather
            # than a second plist parser, same as every other caller.
            # json.dumps(default=str) covers whatever decode_plist_blob
            # hands back that isn't natively JSON-serializable (a
            # datetime.datetime from a CFDate field, raw bytes from an
            # NSData field) — stress-tested against 5,000+ real binary
            # plists from this project's own IOS17 JoshHickman archive
            # with zero json.dumps failures. A file decode_plist_blob
            # can't recover at all (rare — genuine corruption) falls
            # through to hex-only, same as before this existed.
            from artifact_runner import decode_plist_blob
            content = decode_plist_blob(data)
            if content is None:
                return None
            try:
                return json.dumps(content, indent=2, ensure_ascii=False, default=str)
            except Exception:
                return None

        if data[:4] == b'ABX\x00':
            # Android Binary XML — same idea as bplist above: not text,
            # but decodable structured data, via the vendored ccl_abx.py
            # (app/ccl_abx.py — see its own module docstring for two real
            # correctness fixes applied on top of the vendored original,
            # found and verified against ~500 real ABX files across this
            # project's own three Android test archives before this was
            # ever wired in here). Decoded to a plain xml.etree Element,
            # then serialized to ordinary XML bytes and REROUTED through
            # the exact same is_xml_content/minidom pretty-printer below
            # rather than a second pretty-printer — the decoded content
            # is real XML at that point, no different in shape from a
            # file that was never ABX-encoded to begin with. A file
            # ccl_abx can't decode at all (genuine corruption, past what
            # its own tolerant multi_root retry recovers) falls through
            # to hex-only, same degrade-gracefully shape as bplist above.
            from ccl_abx import abx_bytes_to_xml_root
            import xml.etree.ElementTree as _ET
            try:
                root = abx_bytes_to_xml_root(data)
                data = _ET.tostring(root, encoding='utf-8')
            except Exception:
                return None

        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        stripped = data.lstrip()
        is_json_content = stripped[:1] in (b'{', b'[')
        is_xml_content  = stripped[:1] == b'<'

        if ext not in _TEXT_RENDERABLE_EXTENSIONS and not is_json_content and not is_xml_content:
            return None

        try:
            text = data.decode('utf-8', errors='strict')
        except UnicodeDecodeError:
            if ext not in _TEXT_RENDERABLE_EXTENSIONS:
                return None
            text = data.decode('utf-8', errors='replace')

        if ext == 'json' or (ext not in _TEXT_RENDERABLE_EXTENSIONS and is_json_content):
            try:
                text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
            except Exception:
                pass
        elif ext in ('xml', 'plist', 'html', 'htm', 'xhtml') or (
                ext not in _TEXT_RENDERABLE_EXTENSIONS and is_xml_content):
            try:
                dom = xml.dom.minidom.parseString(data)
                pretty = dom.toprettyxml(indent='  ')
                lines = pretty.splitlines()
                if lines and lines[0].startswith('<?xml') and not stripped.startswith(b'<?xml'):
                    pretty = '\n'.join(lines[1:]).lstrip('\n')
                text = pretty
            except Exception:
                pass

        return text

    def _load_file_preview(self, ui_path: str) -> None:
        """Load a file for preview — text/JSON/XML in text tab + hex tab; others hex only."""
        self._fb_last_preview_path = ui_path
        raw = self._read_zip_bytes(ui_path)
        if raw is None:
            self._clear_text_preview()
            self._load_hex_preview(ui_path)
            return

        data = raw
        if raw[:2] == b'\x1f\x8b':
            try:
                data = gzip.decompress(raw)
            except Exception:
                pass

        name = os.path.basename(ui_path)
        text = self._render_as_text(data, name)

        self._load_hex_preview(ui_path)
        if text is not None:
            self._load_text_preview(text, ui_path)
        else:
            self._clear_text_preview()
        self._maybe_load_structured_preview(ui_path, data)

    def _clear_all_previews(self) -> None:
        """Empty every tab of the preview panel (Hex, Text, Database, SEGB)
        and stop their background readers; the tab shown stays as it is.
        Called when another case is opened, so nothing from the previous
        case stays on screen or open (the Database tab's connection and
        temporary copy included)."""
        for clear in (self._clear_hex_preview, self._clear_sqlite_preview,
                      self._clear_segb_preview):
            try:
                clear()
            except Exception as exc:     # said, never a reason to stop the open
                startup_log.message('warning', f"clearing the preview ({clear.__name__}): {exc}")
        self._fb_last_preview_path = None

    def _maybe_load_structured_preview(self, ui_path: str, data: bytes,
                                       segb_sidecar_reader=None) -> None:
        """Route a selected file to the Database or SEGB preview based on its
        header (not its extension); clear both otherwise so nothing stale is
        left on screen."""
        if data[:16] == _SQLITE_MAGIC:
            self._clear_segb_preview()
            self._load_sqlite_preview(
                ui_path, raw=data,
                sidecar_reader=lambda suffix: self._read_zip_bytes(ui_path + suffix))
            self.preview_tabs.setCurrentIndex(self._sql_tab_index)
        elif is_segb(data):
            self._clear_sqlite_preview()
            self._load_segb_preview(ui_path, data)
            self.preview_tabs.setCurrentIndex(self._segb_tab_index)
        else:
            self._clear_sqlite_preview()
            self._clear_segb_preview()

    def _display_preview_bytes(self, ui_path: str, data: bytes, name: str,
                               sidecar_reader=None) -> None:
        """Render already-in-memory *data* into the shared bottom preview
        panel (Text/Hex, plus the structured Database/SEGB tabs on a
        magic-byte match) — the common tail every "I already have this
        entry's bytes, not a direct archive read" preview source shares.
        Factored out 2026-09-19 when a second real source of such bytes
        (a LevelDB record's own value — see leveldb_viewer.py) needed the
        exact same rendering, not just nested-archive entries; verified
        this refactor changes nothing for the existing nested-archive
        caller by keeping its own behavior (including the WAL/SHM
        sidecar_reader it passes for a SQLite entry) unchanged, just
        moved here.

        *sidecar_reader(suffix)* — like `_load_file_preview`'s own
        equivalent, an optional callable returning a `-wal`/`-shm`
        sidecar's bytes for a SQLite entry; a plain byte value with no
        such concept of its own (a LevelDB record) passes None, same as
        `_load_sqlite_preview`'s own default already handles."""
        self._fb_last_preview_path = ui_path
        text = self._render_as_text(data, name)
        self._load_hex_preview_from_bytes(data, ui_path)
        if text is not None:
            self._load_text_preview(text, ui_path)
        else:
            self._clear_text_preview()
        if data[:16] == _SQLITE_MAGIC:
            self._clear_segb_preview()
            self._load_sqlite_preview(ui_path, raw=data, sidecar_reader=sidecar_reader)
            self.preview_tabs.setCurrentIndex(self._sql_tab_index)
        elif is_segb(data):
            self._clear_sqlite_preview()
            self._load_segb_preview(ui_path, data)
            self.preview_tabs.setCurrentIndex(self._segb_tab_index)
        else:
            self._clear_sqlite_preview()
            self._clear_segb_preview()

    def _load_virtual_entry_preview(self, ui_path: str) -> None:
        """Dispatch a virtual-leaf path (member of _nested_virtual_paths)
        to whichever real reader its own full_metadata marker names —
        a nested-archive entry (_archive_path, the original, still the
        common case), a LevelDB record's own value (_leveldb_folder —
        see leveldb_viewer.py), or an embedded-media hit's own extracted
        file (_embedded_media_source — see embedded_media_scan.py /
        _inject_embedded_media). One shared set, three real sources now,
        so every OTHER _nested_virtual_paths check (double-click routing
        here, display-name/file-type classification elsewhere) needed no
        change at all — only the spots that actually READ an entry's
        bytes needed to learn each new source."""
        meta = self.full_metadata.get(ui_path, {})
        if meta.get('_leveldb_folder'):
            self._load_leveldb_record_preview(ui_path)
        elif meta.get('_embedded_media_source'):
            self._load_embedded_media_entry_preview(ui_path)
        else:
            self._load_nested_entry_preview(ui_path)

    def _load_embedded_media_entry_preview(self, ui_path: str) -> None:
        """Read an embedded-media hit's own extracted file straight off
        disk and display it — no archive/adapter resolution involved,
        since _embedded_media_source is already a real local absolute
        path (see extract_media_bytes). No sidecar_reader either — a
        confirmed image/video file has no WAL/SHM-style sidecar concept."""
        meta = self.full_metadata.get(ui_path, {})
        source_path = meta.get('_embedded_media_source')
        if not source_path:
            return
        try:
            with open(source_path, 'rb') as f:
                data = f.read()
        except OSError:
            return
        name = meta.get('_display_name') or ui_path.rsplit('/', 1)[-1]
        self._display_preview_bytes(ui_path, data, name)
        if meta.get('_cache_record'):
            # The media's own bytes have no text form; say where it came
            # from instead, and that its times are the record's.
            rebuilt = ("Rebuilt from the byte ranges cached in a sparse cache file — "
                       "see that file's Text tab for how much was cached.\n\n"
                       if meta['_cache_record'].endswith('_s') else "")
            self._load_text_preview(
                f"Media extracted from a web cache record\n\n{rebuilt}"
                f"Record:     {meta['_cache_record']}\n"
                f"Source URL: {meta.get('source_url') or '(not recorded)'}\n\n"
                "Its Created/Changed/Modified/Accessed times are those of the "
                "cache record file that contains it (a record holds exactly one "
                "cached download), passed through as the archive records them.",
                ui_path)
        elif meta.get('_em_container'):
            # Where a database/plist hit came from, and for a deleted one how
            # it was recovered: whole, or a PARTIAL prefix and why it stops.
            loc = meta.get('_em_location') or ''
            lines = [f"Media found inside: {meta['_em_container']}", ""]
            if meta.get('_em_kind') == 'plist':
                lines.append(f"Plist field: {loc}")
            elif not meta.get('_em_recovered'):
                lines.append(f"Live database value: {loc}")
            else:
                lines.append(f"Recovered from deleted data: {loc}")
                if meta.get('_em_partial') or 'PARTIAL' in loc:
                    lines += ["", "PARTIAL: only the start of the original survives. "
                              "The rest was overwritten by SQLite or reused for other "
                              "data, so the file is cut off where it stops."]
                # older sweep locations say 'overflow chain' / 'wal_frame';
                # sqlite_recovery's (2026-11-19) '; overflow;' / '; wal offset'
                elif (('overflow chain' in loc or '; overflow;' in loc)
                      and ('wal_frame' in loc or '; wal offset' in loc)):
                    lines += ["", "Recovered whole from the database's -wal history: "
                              "the page versions saved there for that transaction give "
                              "exactly the length its record declares, ending correctly."]
                elif 'overflow chain' in loc or '; overflow;' in loc:
                    lines += ["", "Recovered whole: its overflow pages were all still "
                              "free and gave exactly the length its record declares, "
                              "ending correctly."]
            if meta.get('notes'):
                lines += ["", f"Notes: {meta['notes']}"]
            self._load_text_preview("\n".join(lines), ui_path)

    def _load_nested_entry_preview(self, ui_path: str) -> None:
        """Read an entry from an extracted nested archive and display it."""
        meta      = self.full_metadata.get(ui_path, {})
        arch_path = meta.get('_archive_path')
        arch      = self._nested_archive_map.get(arch_path) if arch_path else None
        if not arch:
            return
        entry_path = ui_path[len(arch_path) + 1:]
        data = read_nested_entry(arch['stored_path'], entry_path)
        if data is None:
            return

        name = meta.get('_display_name') or ui_path.rsplit('/', 1)[-1]
        stored = arch['stored_path']
        self._display_preview_bytes(
            ui_path, data, name,
            sidecar_reader=lambda suffix: read_nested_entry(stored, entry_path + suffix))

    def _resync_file_browser_preview(self) -> None:
        """Reload File Browser's own last-previewed file (_fb_last_preview_path)
        into the shared bottom panel. Called on switching back to this tab
        — see "Per-tab state on switching" in CLAUDE.md — since another
        tab (Keyword Search, Artifact Viewer) may have written its own
        content into that same panel while this tab was inactive. If
        nothing has ever been previewed here yet, clears the panel instead
        of leaving the other tab's content showing under this one — an
        unused tab should look unused, not borrow whatever was last shown
        elsewhere."""
        path = self._fb_last_preview_path
        if not path:
            self._clear_hex_preview()
            return
        if path in self._nested_virtual_paths:
            self._load_virtual_entry_preview(path)
        elif self._in_zip(path):
            self._load_file_preview(path)

    def _expand_to_private_var(self):
        """Expand the tree down to private/var on GrayKey load so its children
        are visible. Does not select anything or trigger the file browser."""
        invisible_root = self.tree_model.invisibleRootItem()
        if invisible_root.rowCount() == 0:
            return
        root = invisible_root.child(0)  # "/ [Full Filesystem]"
        self._ensure_children_loaded(root)
        self.tree_view.expand(self.tree_model.indexFromItem(root))
        for seg in ("private", "var"):
            found = None
            for row in range(root.rowCount()):
                child = root.child(row)
                child_path = child.data(Qt.ItemDataRole.UserRole)
                if child_path is not None and child_path.split('/')[-1] == seg:
                    found = child
                    break
            if found is None:
                break
            self._ensure_children_loaded(found)
            self.tree_view.expand(self.tree_model.indexFromItem(found))
            root = found
        # Scroll so the expanded node is visible without selecting it
        idx = self.tree_model.indexFromItem(root)
        QTimer.singleShot(0, lambda: self.tree_view.scrollTo(
            idx, self.tree_view.ScrollHint.PositionAtTop))

    def _expand_walk_to_path(self, target_path: str, root_item=None):
        """Expand (and lazily populate) the tree from root_item down to
        target_path, returning the final QStandardItem actually reached —
        an ANCESTOR of target_path if the walk can't go all the way (e.g.
        target_path doesn't exist, or 'hide empty folders' currently
        hides part of the path). None if root_item is None (the default)
        and the tree hasn't been populated at all yet. Factored out
        2026-09-26, originally to also share with a since-superseded
        'Selected only' implementation (see the "Selected only" tree
        Conventions entry for the dual-root design that replaced it) —
        kept as its own function regardless, since navigate_tree_to_path's
        own select+scroll+navigate tail is a distinct concern from this
        walk. root_item defaults to "/ [Full Filesystem]" (every existing
        caller's own expectation, unchanged); pass self._selected_root_item
        to walk the "Selected Only" branch instead — added the same day
        for the tree-position carry-over feature (_carry_over_tree_
        selection) and reused by navigate_tree_to_path's own "Jump to"
        branch-awareness, see each method's own docstring."""
        if root_item is None:
            invisible_root = self.tree_model.invisibleRootItem()
            if invisible_root.rowCount() == 0:
                return None
            root_item = invisible_root.child(0)  # "/ [Full Filesystem]"
        current = root_item
        self._ensure_children_loaded(current)
        self.tree_view.expand(self.tree_model.indexFromItem(current))
        parts = [p for p in target_path.split('/') if p]

        for part in parts:
            found = False
            for row in range(current.rowCount()):
                child = current.child(row)
                child_path = child.data(Qt.ItemDataRole.UserRole)
                if child_path is not None and child_path.split('/')[-1] == part:
                    self._ensure_children_loaded(child)
                    self.tree_view.expand(self.tree_model.indexFromItem(child))
                    current = child
                    found = True
                    break
            if not found: break
        return current

    def _tree_item_root_is_selected_only(self, item) -> bool:
        """True when *item* belongs to the "Selected Only" branch rather
        than "/ [Full Filesystem]" — walks up to the top-level ancestor
        and compares identity against self._selected_root_item. Added
        2026-10-03 for the "Recursive" checkbox's own on_folder_selected
        branch, which must only ever apply within "Selected Only" —
        checking item ancestry directly rather than the separate
        self._selected_only_mode flag, since that flag only tracks which
        branch is currently VISIBLE and item identity is the more direct,
        always-correct signal for "which branch was this click in"."""
        current = item
        while current is not None and current.parent() is not None:
            current = current.parent()
        return current is self._selected_root_item

    def navigate_tree_to_path(self, target_path):
        """Used by "Jump to ▾" and every other programmatic tree jump.

        Added 2026-09-26, direct request: "if the user select[s] the
        jump to and the selected view is present then the folder tree
        will hi[gh]light the folder in the selected list[;] but if it is
        not present then it will switch to the full tree." While
        "Selected only" is showing, tries the jump target there FIRST —
        staying on that branch if it's genuinely part of the current
        scope — and only falls back to "Full Filesystem" (switching the
        view there) when the target isn't reachable in "Selected only" at
        all. When "Selected only" isn't active to begin with, this is
        unchanged from before — a plain jump on the full tree."""
        if self._selected_only_mode:
            item = self._expand_walk_to_path(target_path, root_item=self._selected_root_item)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == target_path:
                self._navigate_tree_select_and_open(item)
                return
            # Not part of the current "Selected only" scope -- fall back
            # to the full tree instead of jumping nowhere.
            self._apply_selected_only(False)
        current = self._expand_walk_to_path(target_path)
        if current is None:
            return
        self._navigate_tree_select_and_open(current)

    def _navigate_tree_select_and_open(self, item) -> None:
        """The shared select+scroll+open tail navigate_tree_to_path uses
        for either branch — factored out 2026-09-26 so both the
        "Selected only" and "Full Filesystem" jump paths share exactly
        one implementation of it. setCurrentIndex alone drives the
        actual scrolling — see _on_tree_current_changed, connected to
        the tree's own selection model — so this no longer needs its
        own visibility check."""
        new_idx = self.tree_model.indexFromItem(item)
        self.tree_view.setCurrentIndex(new_idx)
        self._view_is_recursive = False
        self.on_folder_selected(new_idx)

    def _on_tree_current_changed(self, current, previous) -> None:
        """Connected to the tree's own QItemSelectionModel.currentChanged
        — reconnected after every setModel() call, since Qt replaces the
        selection model each time (see each setModel call site) — so
        this one slot covers every way the tree's current item can
        change: a click, arrow keys, or any of this file's many
        programmatic jumps/rebuilds/redirects. Added 2026-10-05, direct
        request to keep the selected item "clear[ly] visible" by always
        showing it in hierarchical context rather than isolated:
        vertically, the row directly ABOVE the selection (its immediate
        predecessor in display order — NOT necessarily its parent, e.g.
        when the selection has preceding siblings or their own expanded
        subtrees) should stay visible too, not just the selection
        itself; horizontally, the PARENT's own name/arrow specifically
        should stay visible from its own start, even if the child's full
        name has to be cut off on the right to make room. Replaces what
        used to be separate, inconsistent manual scrollTo calls at each
        selection call site.

        Two real, non-obvious Qt behaviors confirmed empirically here
        (reproduced on a bare QTreeView with no app code involved, not
        just this view) before relying on them:
          1. QTreeView.scrollTo(idx, EnsureVisible) only scrolls the
             MINIMUM distance needed — when the target is below the
             current viewport (the common case: selecting/navigating
             forward/down), that lands it flush against the BOTTOM edge,
             with nothing of it visible below and no row of context
             above it guaranteed either. Direct report, 2026-10-06: "the
             vertical lock is at the bottom I want near the top just
             leave one row above" — EnsureVisible is the wrong primitive
             for that; PositionAtTop plus a one-row-up nudge (below) is
             used instead, whenever a scroll is actually needed at all.
          2. QTreeView.scrollTo(idx, EnsureVisible) only ever adjusts the
             VERTICAL scrollbar — it never touches the horizontal one,
             even when the item's rect is entirely outside the viewport
             horizontally. Only PositionAtCenter/Top/Bottom move it (and
             PositionAtTop resets it to 0, harmless here since the
             horizontal section below always recomputes its target from
             whatever the scrollbar's value is at that point, never
             assuming it's unchanged from before this method ran).
             Confirmed by scrolling a deeply-indented item with EnsureVisible
             and observing the horizontal scrollbar's value never changes."""
        if not current.isValid():
            return
        item = self.tree_model.itemFromIndex(current)
        if item is None:
            return
        viewport_rect = self.tree_view.viewport().rect()

        # Vertical: if the item isn't already fully on-screen, land it
        # near the TOP of the viewport (not minimally-scrolled flush
        # against whichever edge is nearest, which is what plain
        # EnsureVisible does and is what prompted this fix) — then nudge
        # up by one row so the immediately preceding row (in display
        # order, not necessarily the parent) stays visible as context
        # above it. Already fully visible -> leave the scroll position
        # alone (don't yank the view on every click) except for that same
        # one-row-of-context nudge if it's missing. verticalScrollMode
        # defaults to ScrollPerItem for this view (confirmed empirically
        # — never set explicitly anywhere in this file), so a single step
        # is exactly one row.
        cur_rect = self.tree_view.visualRect(current)
        fully_visible = (viewport_rect.top() <= cur_rect.top()
                          and cur_rect.bottom() <= viewport_rect.bottom())
        if not fully_visible:
            self.tree_view.scrollTo(current, QAbstractItemView.ScrollHint.PositionAtTop)
        above_idx = self.tree_view.indexAbove(current)
        if above_idx.isValid():
            above_rect = self.tree_view.visualRect(above_idx)
            if above_rect.top() < viewport_rect.top():
                vsb = self.tree_view.verticalScrollBar()
                vsb.setValue(max(vsb.minimum(), vsb.value() - 1))

        # A mouse click: the row is already on screen under the pointer.
        # Moving sideways here (to show the parent's start) and then
        # _on_tree_clicked putting the click-time position back made the
        # view jerk left then right on every click (reported 2026-11-02).
        if getattr(self, '_tree_mouse_press', False):
            return

        parent_item = item.parent()
        if parent_item is None:
            return  # top-level root ("/ [Full Filesystem]" / "Selected Only") has no parent to show
        parent_index = self.tree_model.indexFromItem(parent_item)
        if not parent_index.isValid():
            return

        # Horizontal: horizontalScrollMode defaults to ScrollPerPixel
        # (also confirmed empirically) and scrollTo never moves it (see
        # docstring above), so compute the target value directly rather
        # than nudging from wherever scrollTo happened to leave it.
        # "Virtual" (scroll-independent) x positions are recovered by
        # adding back the CURRENT scrollbar value to each item's
        # scroll-relative visualRect — this must happen before the
        # scrollbar is changed below, since visualRect reports positions
        # relative to whatever the scroll position is at the time of the
        # call. Priority, per direct request: the parent's own name/
        # arrow start must stay visible even if that cuts off the
        # (already-indicated-by-selection) child's own full name on the
        # right — so the final value is capped at the parent's own
        # virtual left edge, never scrolled past it.
        hsb = self.tree_view.horizontalScrollBar()
        cur_hsb = hsb.value()
        child_rect = self.tree_view.visualRect(current)
        child_virtual_left = child_rect.left() + cur_hsb
        child_virtual_right = child_virtual_left + child_rect.width()
        if child_virtual_left < cur_hsb:
            desired = child_virtual_left
        elif child_virtual_right > cur_hsb + viewport_rect.width():
            desired = child_virtual_right - viewport_rect.width()
        else:
            desired = cur_hsb
        parent_rect = self.tree_view.visualRect(parent_index)
        parent_virtual_left = parent_rect.left() + cur_hsb
        new_hsb = min(desired, parent_virtual_left)
        hsb.setValue(max(hsb.minimum(), min(hsb.maximum(), new_hsb)))

    def on_file_selected(self, index):
        source = self.proxy_model.mapToSource(index)
        ui_path = self.file_model.index(source.row(), 0).data(Qt.ItemDataRole.UserRole)
        if not ui_path:
            return
        self._selected_file_path = ui_path
        # Display only — self._display_path substitutes an iOS container
        # GUID segment with its resolved bundle ID (e.g. "net.whatsapp.
        # WhatsApp" instead of "00369DA2-..."), added 2026-09-25, direct
        # request: "so a user can easily see which app it is from." The
        # real ui_path (GUID intact) is what actually gets stored/logged/
        # looked up everywhere else — this only changes what's SHOWN.
        self.status_bar.showMessage(self._display_path(ui_path))
        is_folder = ui_path in self.folder_map
        self._log(f"{'Folder' if is_folder else 'File'} selected: {ui_path}")

    def _select_file_in_table(self, ui_path):
        """Find ui_path in the current file model and select that row.
        One search of the visible paths (FileTableModel.row_of_path): a
        Python loop through data() for every row paused the switch back
        from the Media Browser on a large view."""
        row = self.file_model.row_of_path(ui_path)
        if row >= 0:
            proxy_idx = self.proxy_model.mapFromSource(self.file_model.index(row, 0))
            if proxy_idx.isValid():
                self.file_view.setCurrentIndex(proxy_idx)
                self.file_view.scrollTo(proxy_idx)
            
    def eventFilter(self, obj, event):
        if obj is self.tree_view and event.type() == event.Type.Resize:
            self._update_tree_column()
        if obj is self.tree_view.viewport() and event.type() == event.Type.MouseButtonPress:
            self._tree_click_hpos = self.tree_view.horizontalScrollBar().value()
            # The press changes the current item synchronously, inside this
            # same event; the flag is cleared as soon as it has been handled.
            self._tree_mouse_press = True
            QTimer.singleShot(0, lambda: setattr(self, '_tree_mouse_press', False))
        self._hex_event_filter(obj, event)
        return super().eventFilter(obj, event)

    def _update_tree_column(self):
        """Keep the tree column filling the panel, with a minimum for deep nesting."""
        vw = self.tree_view.viewport().width()
        self.tree_view.header().resizeSection(0, max(vw, _TREE_COL_MIN))

    def _on_tree_clicked(self, index):
        # Preserve the horizontal scroll position when a tree item is clicked.
        hpos = getattr(self, '_tree_click_hpos', self.tree_view.horizontalScrollBar().value())
        self.on_folder_selected(index)
        QTimer.singleShot(0, lambda hpos=hpos: self.tree_view.horizontalScrollBar().setValue(hpos))

    def on_folder_selected(self, index):
        item = self.tree_model.itemFromIndex(index)
        if not item: return
        folder_path = item.data(Qt.ItemDataRole.UserRole)

        # Display only -- see on_file_selected's own comment on
        # _display_path; folder_path itself (GUID intact) is what's
        # actually used below and logged.
        self.status_bar.showMessage(
            f"{self._display_path(folder_path)}    |    Tip: Right-click to export")
        self._log(f"Folder viewed: {folder_path}")

        # Single interception point for every real navigation path into a
        # folder (tree click here, and double-click-in-table via
        # navigate_tree_to_path, which ends by calling this same method)
        # — decodes an undecoded LevelDB-shaped folder's records in place
        # of its raw files, the FIRST time it's navigated into, per direct
        # user request ("double click a leveldb and you go inside... see
        # the records as if they are files"). A no-op for every other
        # folder (checked internally) and for a folder already decoded
        # this session or a prior one (see leveldb_viewer.py).
        self._maybe_decode_leveldb_on_navigate(folder_path)

        self._view_path = folder_path
        self._update_nested_time_note()
        # A view's folders are its Selected Only tree; a folder of the full
        # filesystem is outside it, so the view is left, and says so
        # (owner 2026-12-12). The selection and the filter stay.
        if (getattr(self, '_active_view', None) is not None
                and not self._tree_item_root_is_selected_only(item)):
            self._leave_view(f"Left the view \"{self._active_view['name']}\": "
                             f"this folder isn't part of it.")
        # Recursive-by-default view for the "Selected Only" tree — added
        # 2026-10-03, direct request. Only applies when *item* actually
        # belongs to that branch (never "/ [Full Filesystem]", regardless
        # of the checkbox) and the "Recursive" checkbox is checked. Each
        # of these two methods stamps self._view_is_recursive/
        # self._view_folder_recursive itself on entry — deliberately not
        # set here, so this stays the one place that decision is made,
        # not duplicated into every caller.
        #
        # The Media tab's own refresh (below) is only triggered from
        # HERE for the direct-listing branch, which builds the whole
        # model synchronously — by the time this method returns, it's
        # fully populated. _refresh_folder_view_recursive is async
        # (frame-budgeted, like the checked-folders aggregate), so it
        # triggers the Media tab refresh ITSELF, once its own batches
        # actually finish — see that method's own completion branch;
        # calling it here too would just read an empty/partial model.
        if (self._selected_only_recursive_chk is not None
                and self._selected_only_recursive_chk.isChecked()
                and self._tree_item_root_is_selected_only(item)):
            self._refresh_folder_view_recursive()
        else:
            self._refresh_folder_view()
            if self.center_tabs.currentIndex() == 1:
                self._load_media_from_file_model()

        # Offer to process Photos.sqlite the first time a Media folder is opened
        QTimer.singleShot(
            0, partial(self._maybe_offer_photos_processing, folder_path))

    def _inode_col_available(self) -> bool:
        """Whether the "Inode" column can be shown reliably for the current
        archive — delegates to FfsAdapter.inode_trusted (promoted there
        2026-10-16 so ProcessDialog's duplicate-detection shortcut can use
        the exact same, already-proven gate instead of a second copy of
        this logic — see that property's own docstring for the real-
        archive evidence)."""
        return self._adapter.inode_trusted

    def _build_entry_row(self, path: str, has_bundles: bool = False,
                         display_parent: str | None = None,
                         photo_cols: bool = False, exif_cols: bool = False,
                         link_cols: bool = False, inode_cols: bool = False,
                         link_count_cols: bool = False, dup_cols: bool = False,
                         hash_keys: tuple = ()):
        """Return one file-model row tuple for *path*, or None if hidden.

        Single source of truth for building file-browser rows — used by the
        folder view, the refresh path, and the checked-folders aggregate view.

        display_parent — the parent folder's display path, precomputed once
        per folder by callers iterating folder children.  Avoids re-resolving
        GUID segments of the same folder prefix for every row.
        """
        seg = path.rsplit('/', 1)[-1]
        is_folder = path in self.folder_map
        meta = self.full_metadata.get(path, {})
        file_type, grey_row, skip = self._classify_entry(
            path, seg, is_folder, size_hint=meta.get('size', 0))
        if skip:
            return None
        name = seg
        if path in self._nested_virtual_paths:
            name = meta.get('_display_name') or seg
        fc = self._count_files_recursive(path) if is_folder else -1
        cols = self._build_entry_cols(path, name, meta, is_folder, file_type, fc,
                                      display_parent=display_parent, seg=seg)
        if has_bundles:
            cols.append(name if name in self.guid_to_bundle else "")
        if photo_cols:
            info = self._photo_index.get(self._photo_key(path) or '')
            if info:
                # info[1]/info[2] = Taken/Added, raw Cocoa-epoch seconds
                # from photos_metadata.py's own timestamp_fields (never a
                # pre-formatted string) — converted to Unix seconds and
                # formatted per the case's UTC/handset/acquisition setting,
                # same as every other timestamp in this view. Only touched
                # when there's an actual photo record: format_ts('') would
                # otherwise turn a genuinely-blank (non-photo) cell into "---".
                info = list(info)
                info[1] = self.format_ts(float(info[1]) + _APPLE_COCOA_EPOCH_OFFSET) if info[1] else ''
                info[2] = self.format_ts(float(info[2]) + _APPLE_COCOA_EPOCH_OFFSET) if info[2] else ''
                cols.extend(info)
            else:
                cols.extend([''] * len(_PHOTO_HEADERS))
        if exif_cols:
            fields = self._media_exif.get(path)
            if fields:
                dur = fields.get('duration_s')
                w, h = fields.get('width'), fields.get('height')
                orientation = fields.get('orientation')
                cols.extend([
                    media_metadata_scan.taken_display(fields),
                    fields.get('camera', ''),
                    fields.get('gps', ''),
                    media_metadata_scan.format_duration(dur) if dur else '',
                    f"{w}x{h}" if w and h else '',
                    fields.get('software', ''),
                    str(orientation) if orientation else '',
                    self._exif_other_cell(path, fields),
                ])
            else:
                cols.extend([''] * len(_EXIF_HEADERS))
        if link_cols:
            cols.append(_format_attachment_links(self._attachment_links.get(path)))
        if inode_cols:
            cols.append(_format_inode(meta))
        if link_count_cols:
            cols.append(_format_link_count(meta))
        for k in hash_keys:
            cols.append(meta.get(k, ''))
        if dup_cols:
            cols.extend(_format_duplicate_cols(self._duplicate_files.get(path)
                                               or getattr(self, '_possible_duplicates', {}).get(path)))
        return (cols, path, fc, is_folder and not grey_row, grey_row,
                path in self._nested_archive_map or path in self._leveldb_folder_map
                or path in self._embedded_media_containers)

    def _display_name(self, segment: str) -> str:
        """Return the bundle ID for a GUID segment, otherwise the segment itself."""
        return self.guid_to_bundle.get(segment, segment)

    def _display_path(self, path: str) -> str:
        """Replace GUID segments in a full path with bundle IDs for display."""
        # GUID segments always contain '-'; most paths have none to replace.
        if not self.guid_to_bundle or '-' not in path:
            return path
        return '/'.join(self._display_name(seg) for seg in path.split('/'))

    def _strip_archive_prefix(self, path: str) -> str:
        """Strip the archive-format prefix so display paths start from the
        user-partition root (e.g. 'mobile/Containers/...' not
        'filesystem2/mobile/Containers/...')."""
        return self._adapter.strip_display_prefix(path)

    def _classify_entry(self, path: str, name: str, is_folder: bool,
                        size_hint: int | None = None):
        """Return (file_type, grey_row, skip) for one file/folder entry.
        skip=True means the caller should exclude this entry from the view.

        size_hint — the entry's metadata size when the caller already has it.
        Bare directory entries always have size 0, so a non-zero size skips
        the (resolve-heavy) directory-entry probe entirely."""
        if is_folder:
            if path in self._nested_archive_map:
                return 'Archive', False, False  # extracted archive browseable as folder
            if path in self._leveldb_folder_map:
                return 'LevelDB', False, False  # decoded LevelDB, records browseable as folder
            if path in self._embedded_media_containers:
                # A database/plist/web cache record with media found inside:
                # its own type plus "(EM)" (owner request, 2026-10-23), so it
                # stays filterable as a database etc. and is distinguishable
                # from one without embedded media. Browseable as a folder.
                ft = _get_file_type(name)
                if ft == 'Other':
                    ft = self._header_type_overrides.get(path, 'Other')
                return f'{ft} (EM)', False, False
            if self._should_hide_folder(path):
                return None, None, True
            if path in self._metadata_only_folders:
                return "Folder - Metadata Only", True, False
            if self._folder_total_size(path) == 0:
                return "Empty Folder", True, False
            return 'Folder', False, False
        if path in self._nested_virtual_paths:
            ft = _get_file_type(name)
            if ft == 'Other':
                ft = self._header_type_overrides.get(path, 'Other')
            return ft, False, False
        if self._in_zip(path):
            # Directory entries in FORMAT_ZIP_EXTRAS land in zip_ui_paths with
            # their trailing slash stripped — detect them before calling
            # _get_file_type so they never appear as "Other".
            # The size shortcut only until the empty-folder set is ready
            # (_start_empty_folder_scan): a Cellebrite folder has a size.
            if ((self._empty_folder_entries is not None or not size_hint)
                    and self._is_empty_folder_entry(path)):
                if self._hide_empty_folders:
                    return None, None, True
                return "Empty Folder", True, False
            ft = _get_file_type(name)
            if ft == 'Other' and path in self._header_type_overrides:
                ft = self._header_type_overrides[path]
            return ft, False, False
        if self._is_empty_folder_entry(path):
            if self._hide_empty_folders:
                return None, None, True
            return "Empty Folder", True, False
        return "Not in Zip", True, False

    def _build_entry_cols(self, path: str, name: str, meta: dict,
                          is_folder: bool, file_type: str | None, fc: int,
                          display_parent: str | None = None,
                          seg: str | None = None) -> list:
        cols: list = [self._display_name(name)]
        for _, key in self._time_cols:
            if key == 'mtime' and not meta.get('mtime') and meta.get('mtime_local'):
                cols.append(meta['mtime_local'])     # nested DOS time, local
            else:
                cols.append(self.format_ts(meta.get(key)))
        size_val = self._entry_display_size(path, is_folder, meta)
        if display_parent is None:
            disp_path = self._display_path(path)
        else:
            tail = self._display_name(seg if seg is not None else name)
            disp_path = f"{display_parent}/{tail}" if display_parent else tail
        cols += [
            file_type,
            f"{size_val:,}",
            f"{fc:,}" if is_folder else "",
            self._app_for_path(path),
            disp_path,
        ]
        return cols

    def _entry_display_size(self, path: str, is_folder: bool, meta: dict):
        if is_folder and (path not in self._nested_archive_map
                          and path not in self._leveldb_folder_map
                          and path not in self._embedded_media_containers):
            return self._folder_total_size(path)
        return meta.get('size', 0)

    def _app_for_path(self, path: str) -> str:
        """The owning app's bundle id / package name for the new "App"
        column — added 2026-09-27, direct request ("sorted in apps" ->
        confirmed as "add an 'App' column... resolved bundle id/package
        name"). Reuses FfsAdapter.bundle_id_for_path — the SAME
        resolution _display_path's own GUID-substitution already relies
        on — rather than a second, possibly-drifting lookup. Blank for a
        path outside any app container (an OS/system file), never a
        guess."""
        if not self._adapter:
            return ''
        # container_parents once per adapter and folder map, not per row
        key = (id(self._adapter), id(self.folder_map), self.zip_path)
        kept = getattr(self, '_app_parents_kept', None)
        if kept is None or kept[0] != key:
            kept = self._app_parents_kept = (key, self._adapter.container_parents(self.folder_map))
        return self._adapter.bundle_id_for_path(
            path, self.guid_to_bundle, self.folder_map, parents=kept[1]) or ''

    def _count_files_recursive(self, folder_path: str, visited: set | None = None) -> int:
        """Return the total number of files under folder_path (recursive, no double-counting)."""
        if folder_path in self._file_count_cache:
            return self._file_count_cache[folder_path]
        if visited is None:
            visited = set()
        if folder_path in visited:
            return 0
        visited.add(folder_path)
        count = 0
        for child in self.folder_map.get(folder_path, []):
            if child in self.folder_map:
                count += self._count_files_recursive(child, visited)
            else:
                count += 1
        self._file_count_cache[folder_path] = count
        return count

    def _start_precompute_folder_counts(self):
        """Begin batch precomputation of all folder file counts on the main thread."""
        self._precompute_zip_path = self.zip_path
        # Deepest-first: every recursive call finds its subfolders already
        # cached, so each call only touches immediate children.  In arbitrary
        # order the first near-root folder would walk the entire archive in
        # one uninterruptible slot (hundreds of ms for 300k+ entries).
        # The order is worked out in the background (a sort of every folder
        # path on the window thread), and the tree waits for the counts
        # (a case-open job, _build_tree_when_case_ready).
        self._precompute_folders = []
        self._precompute_batch_index = 0
        self._precompute_done = done = Future()
        self._track_load_job('folder file counts', done)
        order = _BG_POOL.submit(lambda fm=self.folder_map: sorted(
            fm.keys(), key=lambda p: p.count('/'), reverse=True))
        zip_path = self.zip_path

        def _wait():
            if self.zip_path != zip_path:
                done.set_result(None)
                return
            if not order.done():
                QTimer.singleShot(30, _wait)
                return
            try:
                self._precompute_folders = order.result()
            except Exception:
                done.set_result(None)
                return
            self._precompute_counts_batch()
        QTimer.singleShot(30, _wait)

    def _precompute_counts_batch(self):
        if self.zip_path != self._precompute_zip_path:
            self._precompute_done.set_result(None)
            return  # archive changed; abort stale callbacks
        folders = self._precompute_folders
        i = self._precompute_batch_index
        deadline = time.monotonic() + FRAME_BUDGET_SECS
        while i < len(folders):
            self._count_files_recursive(folders[i])
            i += 1
            if time.monotonic() >= deadline:
                break
        self._precompute_batch_index = i
        if i < len(folders):
            QTimer.singleShot(0, self._precompute_counts_batch)
        else:
            self._save_folder_counts_to_db()
            self._precompute_done.set_result(None)

    def _save_folder_counts_to_db(self):
        if not self._case_dir:
            return
        counts = dict(self._file_count_cache)
        case_dir = self._case_dir
        def _save():
            try:
                with closing(_open_cache_db(case_dir)) as db:
                    save_folder_counts(db, counts)
            except Exception:
                pass
        self._track_load_job('saving folder counts', _CASE_OPEN_POOL.submit(_save))


    def ensure_and_open_export_dir(self):
        if not self.zip_path: return
        dest_dir = self._get_export_dir()
        try:
            os.makedirs(dest_dir, exist_ok=True)
            self.open_path(dest_dir)
        except OSError as e:
            self.status_bar.showMessage(f"Cannot open export folder: {e}")

    def show_tree_context_menu(self, point):
        index = self.tree_view.indexAt(point)
        if not index.isValid(): return
        self.tree_view.setCurrentIndex(index)
        item = self.tree_model.itemFromIndex(index)
        folder_path = item.data(Qt.ItemDataRole.UserRole) if item else None
        menu = QMenu(self)
        if folder_path is not None:
            if self._branch_has_checked(folder_path):
                rec_act = QAction("☐ Recursively Deselect", self)
                rec_act.triggered.connect(partial(self._recursive_untick_folder, index))
            else:
                rec_act = QAction("☑ Recursively Add All Files", self)
                rec_act.triggered.connect(partial(self._recursive_tick_folder, index))
            menu.addAction(rec_act)
            menu.addSeparator()
            # Bookmark all files under this folder — collected lazily: walking
            # a big branch is O(archive), so defer it until a bookmark action
            # is actually clicked instead of paying it on every right-click.
            self._bookmark_submenu(
                menu, partial(self._collect_bookmark_paths, folder_path))
            self._research_menu_action(menu, folder_path)
            menu.addSeparator()
            # Offered whenever this folder either still looks like a real,
            # undecoded LevelDB directory (folder_map still shows its own
            # real CURRENT/MANIFEST/.ldb/.log children — see
            # leveldb_viewer.py's own _looks_like_leveldb_dir) OR has
            # already been decoded (on_folder_selected does this
            # automatically on first double-click/navigation — see
            # _maybe_decode_leveldb_on_navigate) — in which case
            # folder_map[folder_path] now holds synthetic per-record
            # paths instead, so _looks_like_leveldb_dir itself would no
            # longer recognize it, hence the second, explicit
            # _leveldb_folder_map check. Either way this action is a
            # one-off PEEK (per direct user confirmation) — it never
            # changes what a normal double-click on this folder shows
            # afterward, records stay the default.
            if self._case_dir and (
                    folder_path in self._leveldb_folder_map
                    or _looks_like_leveldb_dir(self.folder_map, folder_path)):
                ldb_act = QAction("👁️ View Raw LevelDB Files", self)
                ldb_act.triggered.connect(
                    partial(self._peek_leveldb_raw_files, folder_path))
                menu.addAction(ldb_act)
                menu.addSeparator()
        export_act = QAction("📁 Export Folder (Recursive)", self)
        export_act.triggered.connect(partial(self.handle_export_request, is_tree=True))
        menu.addAction(export_act)
        menu.exec(self.tree_view.viewport().mapToGlobal(point))

    def _descendant_folders(self, root: str) -> list[str]:
        """Return *root* and every descendant folder path, from folder_map.

        Pure dict traversal — never touches the tree widgets, so it stays
        fast (<0.5 s) even for the archive root on 500k-entry archives.
        """
        fm = self.folder_map
        if root not in fm:
            return []
        # A small branch is walked. A big one is a pass over the folder
        # names instead (_all_folder_names, kept per case): walking reads
        # every folder's whole child list, files included, which for the
        # root of a 2.19-million-entry case took 22.7 s of frozen window
        # when it was ticked (2026-11-21). Same folders either way.
        if root == '' and len(fm) > 5000:
            # every folder hangs under the root (_build_folder_tree links
            # each up to it), as the walk below would find, after
            # 0.13-0.35 s of reading child lists
            return list(self._all_folder_names())
        seen = {root}
        out = [root]
        stack = [root]
        while stack:
            for child in fm.get(stack.pop(), ()):
                if child in fm and child not in seen:
                    seen.add(child)
                    out.append(child)
                    stack.append(child)
            if len(out) > 5000:
                break
        else:
            return out
        names = self._all_folder_names()
        if root == '':
            return list(names)
        pre = root + '/'
        return [root] + [k for k in names if k.startswith(pre)]

    def _all_folder_names(self) -> list:
        """Every folder path of the case, kept until folders are added
        (nested archives, embedded media). Built in the background when
        the case opens (_start_case_meta_load), so the first big tick only
        reads it; 1.6 s to build for 475,233 folders."""
        fm = self.folder_map
        got = getattr(self, '_folder_names_cache', None)
        if got is not None and got[0] is fm and got[1] == len(fm):
            return got[2]
        # Saved in casecache.db per file table and folder count: folders are
        # only added when archives are unpacked or media carved, so a
        # reopen reads it (built, ~3.7 s on 475,233 folders, 2026-11-22).
        table = getattr(fm, 'table', None)
        case_dir = getattr(self, '_case_dir', None)
        saved_as = (f"1|{os.path.basename(table.path)}|{len(fm)}"
                    if table is not None and case_dir else None)
        names = None
        if saved_as:
            try:
                import msgpack
                with closing(_open_cache_db(case_dir)) as db:
                    raw = load_blob(db, 'folder_names', saved_as)
                if raw is not None:
                    # in pieces on a worker: one unpackb of every folder
                    # name held Python's lock beside the window (off_window)
                    names = (off_window.unpackb_list_chunked(raw)
                             if threading.current_thread() is not threading.main_thread()
                             else msgpack.unpackb(raw, raw=False))
            except Exception:
                names = None
        if names is None:
            if threading.current_thread() is threading.main_thread():
                names = list(fm)
            else:
                # a background build pauses every 5,000 folders so the window
                # gets Python's lock (reading the file table is Python code)
                names = []
                for i, k in enumerate(fm):
                    names.append(k)
                    if i % 5000 == 4999:
                        time.sleep(0.001)
            if saved_as:
                try:
                    import msgpack
                    with closing(_open_cache_db(case_dir)) as db:
                        save_blob(db, 'folder_names', saved_as,
                                  off_window.packb_list_chunked(names))
                except Exception:
                    pass
        self._folder_names_cache = (fm, len(fm), names)
        return names

    def _set_branch_checked(self, index, checked: bool):
        """Tick/untick a folder and all its descendants.

        _checked_folders (the source of truth) is updated from folder_map
        directly; only already-loaded tree items get their visual state set.
        Lazily-loaded children pick their state up from the set when populated
        — the tree is never force-materialised (which used to create ~100k
        QStandardItems and freeze the UI on large archives).
        """
        item = self.tree_model.itemFromIndex(index)
        if item is None:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path is None:
            return
        # This is a TREE action (right-click context menu), so
        # _deferred_rebuild (scheduled a few lines below) is always
        # allowed to update the File Browser view afterward, same as an
        # ordinary tree checkbox click — no _tick_triggered_by_table
        # flag needed here; that flag only ever matters for a click
        # originating from the File Browser table's own tickbox column.
        descendants = self._descendant_folders(path)
        if checked:
            self._checked_folders.update(descendants)
            state = Qt.CheckState.Checked
            # Re-ticking a branch that was previously excluded from a
            # still-fully-checked ancestor must be able to collapse
            # that ancestor back to full too — added 2026-10-02, same
            # bug/fix as _tick_folder_full's own identical call.
            self._try_collapse_full_ancestors(path)
        else:
            self._checked_folders.difference_update(descendants)
            state = Qt.CheckState.Unchecked
        # Clear any stray shallow-tick files under this branch either
        # way — added 2026-10-02 alongside the folder-checkbox 2/3-click
        # cycle (_advance_folder_tick_state), whose own half-tick step
        # populates _checked_files with a folder's own direct files;
        # without this, this action could leave orphaned _checked_files
        # entries now redundant with (tick) or inconsistent with
        # (untick) the branch's own new _checked_folders membership.
        # Skipped when no file is ticked on its own (nothing to discard):
        # for the root this loop visited all 830k IOS17 entries, ~0.25 s.
        self._drop_ticked_files_under(path)
        if not checked:
            # Demote a still-fully-checked ANCESTOR of path too, if any
            # — added 2026-10-02, same reasoning as
            # _untick_folder_entirely: excluding this whole branch must
            # correctly read as half all the way up the tree, not leave
            # a parent falsely showing full.
            self._exclude_from_full_ancestor(path)
        self.tree_model.blockSignals(True)
        if item.isCheckable():
            item.setCheckState(state)
        self._cascade_check(item, state)   # loaded descendants only
        self.tree_model.blockSignals(False)
        self.tree_view.viewport().update()
        if not self._rebuild_pending:
            self._rebuild_pending = True
            QTimer.singleShot(0, self._deferred_rebuild)

    def _recursive_tick_folder(self, index):
        self._set_branch_checked(index, True)

    def _recursive_untick_folder(self, index):
        self._set_branch_checked(index, False)

    # ── Checkbox-driven file-view helpers ──────────────────────────────── #

    def _branch_has_checked(self, path: str) -> bool:
        """True when *path* or any folder beneath it is ticked."""
        if not self._checked_folders:
            return False
        if not path:
            return True   # root — any ticked folder is beneath it
        prefix = path + '/'
        return (path in self._checked_folders
                or any(p.startswith(prefix) for p in self._checked_folders))

    def _collect_bookmark_paths(self, folder_path: str) -> list:
        """Return [(ui_path, display_name)] for folder_path's own
        content — never the folder itself. See
        _resolve_bookmark_file_paths' own docstring for the "just this
        folder" vs. "include subfolders too" choice this asks about
        when folder_path has a subfolder of its own."""
        files = self._resolve_bookmark_file_paths({folder_path})
        if files is None:
            return []
        return [(p, p.rsplit('/', 1)[-1]) for p in files]

    def _collect_direct_files(self, folder_path: str) -> list[str]:
        """Direct FILE children of folder_path only — no subfolder
        descent. The "Just This Folder" half of
        _resolve_bookmark_file_paths; _collect_files_recursive is the
        "Include Subfolders" half."""
        return [c for c in self.folder_map.get(folder_path, [])
                if c not in self.folder_map]

    def _resolve_bookmark_file_paths(self, folder_paths: set) -> list[str] | None:
        """Resolves which real FILES a set of about-to-be-bookmarked
        FOLDERS actually means — added 2026-10-03, direct request: "we
        [should not] bookmark a folder per[]se[.] if you bookmark a
        folder you are in fact bookmarking its content[;] so if the
        folder has sub-folder[s] a dialog should appear ask[ing] the
        user do they want to only bookmark the files in the current
        folder or do they want to bookmark [files] in sub folders[.]"
        This is the ONE place every real "bookmark a folder" pathway in
        the codebase now routes through (the tree's right-click
        "Bookmarks" submenu via _collect_bookmark_paths, and the File
        Browser table's own multi-row selection via
        _get_paths_for_bookmark) — a bookmark_entries row is NEVER a
        literal folder ui_path either way, only ever real files, same
        as this project's pre-existing convention; what changed is
        only whether "this folder's content" means its own direct
        files or everything recursively, which used to be silently
        always-recursive with no choice offered.

        A LEAF folder (no subfolder of its own — _folder_has_subfolders
        is False) has nothing genuinely ambiguous to ask about: "just
        this folder" and "include subfolders" resolve to the exact
        same real file set, so no dialog is shown for a batch where
        every folder is a leaf — identical to this feature's own
        pre-existing always-recursive behavior for that case. The
        dialog, when shown, asks ONCE for the WHOLE batch (never once
        per folder) and applies that single answer uniformly — picking
        "Bookmarks" on a multi-row selection with several folders at
        once is one real action, not several independent ones.

        Returns None on Cancel — callers must treat that as "abort the
        whole bookmark action," never as "bookmark zero files," since
        silently bookmarking a PARTIAL subset the examiner didn't
        actually confirm would misrepresent what they asked for."""
        needs_choice = any(self._folder_has_subfolders(p) for p in folder_paths)
        recursive = True
        if needs_choice:
            box = QMessageBox(self)
            box.setWindowTitle("Bookmark Folder Contents")
            box.setText(
                "Bookmarking a folder bookmarks its FILES, not the "
                "folder itself. At least one of the selected folder(s) "
                "has its own subfolder(s) — include files in those "
                "subfolders too, or just the files directly in the "
                "selected folder(s)?")
            recurse_btn = box.addButton("Include Subfolders", QMessageBox.ButtonRole.YesRole)
            direct_btn = box.addButton("Just This Folder", QMessageBox.ButtonRole.NoRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(recurse_btn)
            box.exec()
            clicked = box.clickedButton()
            if clicked is recurse_btn:
                recursive = True
            elif clicked is direct_btn:
                recursive = False
            else:
                return None
        result: list[str] = []
        seen: set[str] = set()
        for folder in folder_paths:
            files = (self._collect_files_recursive(folder) if recursive
                     else self._collect_direct_files(folder))
            for f in files:
                if f not in seen:
                    seen.add(f)
                    result.append(f)
        return result

    def _cascade_check(self, parent_item, state):
        """Propagate check state to all descendants of parent_item."""
        for row in range(parent_item.rowCount()):
            child = parent_item.child(row)
            if child is None:
                continue
            if child.isCheckable():
                child.setCheckState(state)
            self._cascade_check(child, state)

    # The first page of a recursive view is shown at this many paths.
    _LAZY_FIRST_PAGE = 2000

    def _selection_paths(self, folders, extra_files, first_page=None, path_flag=None,
                         progress=None):
        """Generator (run by _run_in_slices) returning every path the
        recursive view shows, in its order before any sort: each ticked
        folder's children (folders sorted), then the
        individually ticked files, less what _build_entry_row hides
        (_classify_entry's skip), as (paths, is_folder list, media flag
        list); the flags from path_flag(path, is_folder), or None.
        first_page(paths, dirs, flags) is called once with the first
        _LAZY_FIRST_PAGE; progress(folders listed, folders, paths so far)
        now and then (B-80)."""
        # both sorted a slice at a time (_sorted_in_slices): one sort of the
        # 312,783 files User Media ticks was a single call on the window
        folders = yield from _sorted_in_slices(folders)
        extra_files = yield from _sorted_in_slices(extra_files)
        fm, meta = self.folder_map, self.full_metadata
        classify = self._classify_entry
        empty_entries = self._empty_folder_entries
        out, dirs, flags, page_sent = [], [], [], first_page is None
        pf = path_flag or (lambda p, isf: False)

        def add(kids):
            for p in kids:
                isf = p in fm
                if isf or empty_entries is None:
                    size = meta.get(p, {}).get('size', 0) if not isf else 1
                    if classify(p, p.rsplit('/', 1)[-1], isf, size_hint=size)[2]:
                        continue
                elif self._hide_empty_folders and p in empty_entries and p not in self._nested_virtual_paths:
                    continue
                out.append(p)
                dirs.append(isf)
                flags.append(pf(p, isf))

        children = getattr(fm, 'iter_children', lambda folder: fm.get(folder, ()))
        n_folders = [0]

        def counted(folder):
            n_folders[0] += 1
            return children(folder)
        groups = chain(map(counted, folders), (extra_files,))
        candidates = chain.from_iterable(groups)
        n_batches = 0
        # small batches: the frame deadline is checked between batches, and
        # beside busy worker threads one batch of _SLICE (2,048) files took
        # ~1 s of frozen window in the exe on 312,783 ticked files
        # (2026-12-05); progress every 16 of the old batch size
        while batch := list(islice(candidates, _SLICE // 8)):
            add(batch)
            if not page_sent and len(out) >= self._LAZY_FIRST_PAGE:
                n = self._LAZY_FIRST_PAGE
                first_page(out[:n], dirs[:n], flags[:n])
                page_sent = True
            n_batches += 1
            if progress is not None and n_batches % 128 == 0:
                progress(n_folders[0], len(folders), len(out))
            yield
        return out, dirs, (flags if path_flag is not None else None)

    def _new_lazy_model(self, headers: list, build) -> LazySelectionModel:
        """An empty LazySelectionModel for *headers*; build(path) makes a row."""
        is_folder = self.folder_map.__contains__
        metadata = self.full_metadata
        file_size = getattr(metadata, 'get_size', lambda path: metadata.get(path, {}).get('size', 0))

        def path_type(path, folder):
            size = file_size(path) if self._empty_folder_entries is None else 1
            return self._classify_entry(path, path.rsplit('/', 1)[-1], folder, size_hint=size)[0] or ''

        def path_size(path):
            if not is_folder(path):
                return file_size(path)
            return self._entry_display_size(path, True, metadata.get(path, {}))

        def name_cell(path):
            seg = path.rsplit('/', 1)[-1]
            if path in self._nested_virtual_paths:
                seg = metadata.get(path, {}).get('_display_name') or seg
            return self._display_name(seg)

        # F-177: each core column's cell from the path alone, the same text
        # _build_entry_cols writes (the headers start with file_headers:
        # Name, the time columns, Type, Size, Files, App, Path), so a filter,
        # sort or date range over a big selection reads these, not built rows
        path_cols = {0: name_cell}
        format_ts = self.format_ts
        get_value = getattr(metadata, 'get_value',
                            lambda p, k, d=None: (metadata.get(p) or {}).get(k, d))
        for n, (_h, key) in enumerate(self._time_cols, start=1):
            def time_cell(path, key=key):
                v = get_value(path, key)
                if key == 'mtime' and not v:
                    local = get_value(path, 'mtime_local')
                    if local:
                        return local
                return format_ts(v)
            path_cols[n] = time_cell
        base = 1 + len(self._time_cols)
        path_cols[base] = lambda p: path_type(p, is_folder(p))
        path_cols[base + 1] = lambda p: f"{path_size(p):,}"
        path_cols[base + 2] = lambda p: (f"{self._count_files_recursive(p):,}"
                                         if is_folder(p) else "")
        path_cols[base + 3] = self._app_for_path
        path_cols[base + 4] = self._display_path
        if headers[:base + 5] != self.file_headers[:base + 5] or len(self.file_headers) != base + 5:
            path_cols = {}      # not the layout above: build rows, never a wrong cell

        def path_count(path):
            return self._count_files_recursive(path) if is_folder(path) else -1

        return LazySelectionModel(
            headers, build, is_folder, path_type=path_type, path_size=path_size,
            path_text={'Name': name_cell, 'Path': self._display_path},
            path_cols=path_cols, path_count=path_count)

    def _rebuild_file_view_from_checked(self, preserve_filter: bool = False, select_path: str | None = None):
        """The File Browser's view of every ticked folder's files plus the
        files ticked on their own. The selected paths are listed in slices
        on the window thread (_selection_paths), a first page shown at
        once, and rows built as drawn (LazySelectionModel); a sort, filter
        or preset covers every selected path, not the rows loaded so far.

        Replaced the batch loader that built a row for every file before
        sort, filter or export could see it all (2026-11-29, owner): on a
        1.25 million file tick, every file in 13.8 -> 3.8 s, results
        identical. A file ticked on its own whose folder is not ticked is
        listed after the folders (a folder's half tick puts its own files
        in _checked_files); one whose folder is ticked is not listed twice."""
        self._bm_hide_summary()
        checked = set(self._checked_folders)
        files = self._checked_files
        # by folder (FileSelection.parents): no ticked file's folder ticked
        # (the usual case, e.g. User Media) means every one is extra
        if checked.isdisjoint(files.parents):
            extra_files = list(files)
        else:
            extra_files = [f for f in files
                           if (f.rsplit('/', 1)[0] if '/' in f else '') not in checked]
        self._view_path = ""
        self._view_is_recursive = bool(checked or extra_files)
        self._view_folder_recursive = False
        if checked or extra_files:
            self.tree_view.clearSelection()
            self.tree_view.setCurrentIndex(QModelIndex())
        _filter_args = self._current_filter_args() if preserve_filter else None
        previous_model = self.file_model
        sort_column = None
        if preserve_filter and previous_model._sort_col > 0:
            sort_column = previous_model._headers[previous_model._sort_col - 1]
        sort_order = previous_model._sort_order
        has_photos = bool(self._photo_index) and (
            any(self._photo_key(f) for f in checked)
            or any(self._photo_key(f.rsplit('/', 1)[0] if '/' in f else '')
                   for f in extra_files))
        has_exif = bool(self._media_exif)
        has_links = bool(self._attachment_links)
        has_inode = self._inode_col_available()
        has_link_count = self._has_link_count_data
        has_dup = bool(self._duplicate_files or getattr(self, '_possible_duplicates', None))
        headers = (self.file_headers + (_PHOTO_HEADERS if has_photos else [])
                  + (_EXIF_HEADERS if has_exif else [])
                  + ([_LINKED_REPORT_HEADER] if has_links else [])
                  + ([_INODE_HEADER] if has_inode else [])
                  + ([_LINK_COUNT_HEADER] if has_link_count else [])
                  + [_META_COL_HEADERS[k] for k in self._meta_col_keys]
                  + ([_DUPLICATE_COUNT_HEADER, _MD5_HEADER] if has_dup else []))
        build = partial(self._build_entry_row, photo_cols=has_photos, exif_cols=has_exif,
                        link_cols=has_links, inode_cols=has_inode,
                        link_count_cols=has_link_count, dup_cols=has_dup,
                        hash_keys=tuple(self._meta_col_keys))
        model = self._new_lazy_model(headers, build)
        self._set_file_model(model)
        my_gen = self._load_gen
        _type_sel   = self._type_filter_selected
        _type_label = self.filter_type_btn.text()
        self._update_filter_columns(headers)
        if preserve_filter:
            self._type_filter_selected = _type_sel
            self.filter_type_btn.setText(_type_label)
        if not checked and not extra_files:
            idx = self.tree_view.currentIndex()
            if idx.isValid():
                self.on_folder_selected(idx)
            else:
                self.table_status_label.setText("0 items")
                self.status_bar.showMessage("No folders selected")
            return
        total_folders, total_extra = len(checked), len(extra_files)
        self.table_status_label.setText("0 items  (listing…)")
        self.status_bar.showMessage(f"Listing the files of {total_folders:,} selected folder(s)…")
        alive = lambda: my_gen == self._load_gen
        # B-80: filter, sort and presets wait for the whole list, and the
        # strip above the table says it is still coming
        self._set_file_listing(True)
        listing_text = f"Loading the files of {total_folders:,} selected folder(s)…"
        self._file_busy_show(listing_text)

        def first_page(paths, dirs, flags):
            model.set_paths(paths, complete=False, dirs=dirs, flags=flags, flag_key=flag_key)
            self.table_status_label.setText(f"{len(paths):,}+ items  (listing…)")

        def listing_progress(done_folders, n_folders, n_paths):
            self._file_busy_show(f"{listing_text}  {n_paths:,} files so far — "
                                 f"filter and sort wait for the full list",
                                 done_folders, n_folders)
            self.table_status_label.setText(f"{n_paths:,}+ items  (listing…)")

        def finish(listed):
            ids, dirs, flags = listed
            self._set_file_listing(False)
            self._file_busy_hide()
            extra_note = f" + {total_extra:,} individually-ticked file(s)" if total_extra else ""
            # before the sort/filter below start: their "Sorting…" stays up
            self.status_bar.showMessage(
                f"{len(ids):,} files from {total_folders:,} selected folder(s){extra_note}")
            if sort_column in headers and model._sort_steps is None:
                model.sort(headers.index(sort_column) + 1, sort_order)
            model.set_paths(ids, complete=True, dirs=dirs, flags=flags, flag_key=flag_key)
            self._set_file_column_widths()
            # whatever the filter bar shows is what the list gets (B-80):
            # text left in it from before the tick was shown, said
            # "(filtered)", and was not applied
            args_now = _filter_args if _filter_args is not None else self._current_filter_args()
            if select_path and (self._active_preset_name or self._filter_is_active(args_now)):
                def _on_filter_done_select(*_):
                    model.filter_done.disconnect(_on_filter_done_select)
                    self._select_file_by_path(select_path)
                model.filter_done.connect(_on_filter_done_select)
            if not self._apply_active_filter(args_now) and select_path:
                self._select_file_by_path(select_path)
            self._apply_column_visibility()
            self._refresh_table_status()
            self._media_follow_file_browser()

        flag_key = getattr(model, '_path_flag_key', None)
        _run_in_slices(self._selection_paths(checked, extra_files, first_page, model._path_flag,
                                             listing_progress),
                       alive, finish)

    def show_table_context_menu(self, point):
        index = self.file_view.indexAt(point)
        if not index.isValid(): return
        if not self.file_view.selectionModel().isSelected(index):
            self.file_view.selectRow(index.row())
        menu = QMenu(self)
        count = len(self.file_view.selectionModel().selectedRows())
        export_act = QAction(f"💾 Export Selected ({count} items)", self)
        export_act.triggered.connect(partial(self.handle_export_request, is_tree=False))
        menu.addAction(export_act)

        source = self.proxy_model.mapToSource(index)
        ui_path = self.file_model.index(source.row(), 0).data(Qt.ItemDataRole.UserRole)

        if ui_path and ui_path not in self.folder_map and self._in_zip(ui_path):
            hex_act = QAction("🔍 Preview in Hex Viewer", self)
            hex_act.triggered.connect(partial(self._load_hex_preview, ui_path))
            menu.addAction(hex_act)

        # Jump to the message/record that references this file as an
        # attachment — added 2026-10-12, direct request: "if a[n]
        # messaging report ha[s] a[n] attachment... right[-]click to
        # see the message." Reuses the pre-existing
        # _art_jump_to_report_row (built for "Interpret as SQL Record"
        # and bookmark row-citation) rather than a new navigation
        # mechanism — see app/db_utils.py's artifact_attachment_links
        # table and app/artifact_db.py's build_attachment_links for
        # where these links come from. A single link jumps directly; 2+
        # (the common real case for a group-MMS attachment shared
        # across several message rows) opens a submenu naming each by
        # its own row_id, since the File Browser cell itself only shows
        # a count, not which specific rows.
        self._add_report_link_actions(menu, [ui_path] if ui_path else [])

        if ui_path and '/' in ui_path:
            parent_path = ui_path.rsplit('/', 1)[0]
            parent_act = QAction("📂 Open Parent Folder in Tree", self)
            parent_act.triggered.connect(partial(self.navigate_tree_to_path, parent_path))
            menu.addAction(parent_act)

        # Filter by this row's dates — same day, or a week centred on it
        row_cols = self.file_model._rows[source.row()][0]
        headers  = self.file_model._headers
        date_opts = [(h, row_cols[headers.index(h)])
                     for h in self._TIME_HEADERS
                     if h in headers and headers.index(h) < len(row_cols)
                     and row_cols[headers.index(h)]]
        if date_opts:
            date_menu = menu.addMenu("📅 Filter by This Date")
            for header, val in date_opts:
                act = date_menu.addAction(f"{header} — same day ({val[:10]})")
                act.triggered.connect(
                    partial(self._filter_by_date, header, val, False))
            date_menu.addSeparator()
            for header, val in date_opts:
                act = date_menu.addAction(f"{header} — same week (±3 days)")
                act.triggered.connect(
                    partial(self._filter_by_date, header, val, True))

        # Go to this file's times on the Timeline, or ±1 day around them
        # (raw metadata times, not the displayed text).
        if ui_path and ui_path not in self.folder_map:
            self._timeline_add_time_menu(menu, self._timeline_file_times(ui_path))

        # Collect file paths from all selected rows for header scan
        _scan_paths = []
        for _idx in self.file_view.selectionModel().selectedRows():
            _src = self.proxy_model.mapToSource(_idx)
            _p = self.file_model.index(_src.row(), 0).data(Qt.ItemDataRole.UserRole)
            if _p and _p not in self.folder_map and self._in_zip(_p):
                _scan_paths.append(_p)
        if _scan_paths and self.zip_path:
            _n = len(_scan_paths)
            menu.addSeparator()
            scan_hdr_act = QAction(
                f"🔬 Scan File Header{'s' if _n > 1 else ''} ({_n})", self)
            scan_hdr_act.triggered.connect(
                partial(self._scan_selected_headers, _scan_paths, primary_path=ui_path))
            menu.addAction(scan_hdr_act)

        # Extract nested archive option — shown for unextracted Archive/Compressed files
        if ui_path and ui_path not in self.folder_map and self._in_zip(ui_path) \
                and ui_path not in self._nested_archive_map and self._case_dir:
            _name = ui_path.rsplit('/', 1)[-1]
            _ft   = _get_file_type(_name)
            if _ft == 'Other':
                _ft = self._header_type_overrides.get(ui_path, 'Other')
            if _is_extractable(_name, _ft):
                menu.addSeparator()
                extract_act = QAction("📦 Extract as Nested Archive", self)
                extract_act.triggered.connect(
                    partial(self._extract_from_context_menu, ui_path))
                menu.addAction(extract_act)

        # Manual, single-file "Search for Embedded Media" — added
        # 2026-09-23, direct request. Shown for ANY real file, regardless
        # of its current Type label — the whole point is a manual re-check
        # of the real header ("just in case wrong ext"), so gating this on
        # the current (possibly wrong) Type would defeat it. Not shown for
        # an already-decoded embedded-media container itself (re-scanning
        # a synthetic child of one makes no sense) or a folder.
        if (ui_path and ui_path not in self.folder_map and self._in_zip(ui_path)
                and ui_path not in self._embedded_media_containers and self._case_dir):
            menu.addSeparator()
            search_media_act = QAction("🔎 Search for Embedded Media", self)
            search_media_act.triggered.connect(
                partial(self._search_embedded_media_for_file, ui_path))
            menu.addAction(search_media_act)

            # Known-noise skip list — added 2026-09-24, direct request.
            # Gated on the SAME cheap (no I/O) candidate check the bulk
            # sweep's own enumeration uses, unlike the action above —
            # adding a plain image/text file to a list that only the
            # embedded-media sweep ever consults would just be noise in
            # the menu, not a real choice.
            import embedded_media_scan as _ems
            if _ems.classify_scan_candidate(ui_path, self._header_type_overrides):
                on_list = embedded_media_skip_list.matches(
                    self._adapter.canonical_app_path(
                        ui_path, self.guid_to_bundle, self.folder_map),
                    platform=self._skip_list_platform())
                skip_act = QAction(
                    "🗑️ Remove from Embedded-Media Skip List" if on_list
                    else "🗑️ Add to Embedded-Media Skip List", self)
                skip_act.triggered.connect(
                    partial(self._toggle_embedded_media_skip_list, ui_path, on_list))
                menu.addAction(skip_act)

        # Bookmarks submenu — paths resolved only when a bookmark action is
        # actually clicked (the callable form), same as the folder tree's own
        # menu. Resolving them here asked the "include subfolders?" question
        # the moment the menu opened whenever the selection held a folder
        # with subfolders (owner report, 2026-10-21: "it does not make sense").
        if self.file_view.selectionModel().selectedRows():
            menu.addSeparator()
            self._bookmark_submenu(menu, self._get_paths_for_bookmark)

        # User Media ignore list — added 2026-09-27, direct request:
        # "i also wa[n]t to be able to select a folder and file [and] be
        # able to remove via [a] right click." Works on the CURRENT
        # multi-row selection (folders and files both — unlike bm_paths
        # above, this deliberately does NOT recurse a folder into its own
        # children first: excluding the folder itself already excludes
        # its whole real subtree via user_media_ignore_list.is_ignored's
        # own prefix match, see that module's docstring).
        ignore_sel_paths = [
            self.file_model.index(
                self.proxy_model.mapToSource(idx).row(), 0
            ).data(Qt.ItemDataRole.UserRole)
            for idx in self.file_view.selectionModel().selectedRows()
        ]
        ignore_sel_paths = [p for p in ignore_sel_paths if p]
        if ignore_sel_paths:
            ignore_entries = user_media_ignore_list.load()
            already_on_list = [
                p for p in ignore_sel_paths
                if user_media_ignore_list.is_ignored(
                    self._canonical_user_media_entry(p), ignore_entries)
            ]
            menu.addSeparator()
            if _load_prefs().get('user_media_ignore_editable', False):
                n = len(ignore_sel_paths)
                add_ignore_act = QAction(
                    f"🚫 Add to User Media Ignore List ({n})", self)
                add_ignore_act.triggered.connect(
                    partial(self._add_to_user_media_ignore_list, ignore_sel_paths))
                menu.addAction(add_ignore_act)
            if already_on_list:
                n = len(already_on_list)
                remove_ignore_act = QAction(
                    f"✅ Remove from User Media Ignore List ({n})", self)
                remove_ignore_act.triggered.connect(
                    partial(self._remove_from_user_media_ignore_list, already_on_list))
                menu.addAction(remove_ignore_act)

        # Research status — single-target only (a mark applies to one artifact)
        if count == 1 and ui_path:
            self._research_menu_action(menu, ui_path)

        menu.exec(self.file_view.viewport().mapToGlobal(point))

    def handle_export_request(self, is_tree=True):
        if not self.zip_path: return
        tasks = []

        if is_tree:
            idx = self.tree_view.currentIndex()
            ui_path = self.tree_model.itemFromIndex(idx).data(Qt.ItemDataRole.UserRole)
            base_parent = ui_path.rsplit('/', 1)[0] if '/' in ui_path else ""
            tasks.append((ui_path, base_parent))
        else:
            selected_rows = self.file_view.selectionModel().selectedRows()
            for idx in selected_rows:
                source = self.proxy_model.mapToSource(idx)
                ui_path = self.file_model.index(source.row(), 0).data(Qt.ItemDataRole.UserRole)
                base_parent = ui_path.rsplit('/', 1)[0] if ui_path in self.folder_map and '/' in ui_path else ui_path
                tasks.append((ui_path, base_parent))

        dest_dir = self._get_export_dir()
        dlg = ExportProgressDialog(dest_dir, parent=self)

        self.ex_worker = ExtractorWorker(self.zip_path, tasks, dest_dir, self.folder_map, self._adapter.resolve,
                                         case_dir=self._case_dir)
        self.ex_worker.file_count.connect(dlg.on_file_count)
        self.ex_worker.progress.connect(dlg.on_progress)
        self.ex_worker.status.connect(dlg.on_status)
        self.ex_worker.finished.connect(dlg.on_finished)
        self.ex_worker.finished.connect(self.on_export_finished)
        dlg.cancel_requested.connect(self.ex_worker.cancel)

        self.ex_worker.start()
        dlg.exec()

    def on_export_finished(self, success, message, dest_path):
        if success:
            self._log(f"Export succeeded: {message} → {dest_path}")
        else:
            self._log(f"Export failed: {message}")

    def open_path(self, path):
        if sys.platform == 'win32': os.startfile(path)
        elif sys.platform == 'darwin': subprocess.Popen(['open', path])
        else: subprocess.Popen(['xdg-open', path])

    def _collapse_tree(self):
        self.tree_view.collapseAll()
        # Keep the root node expanded so the top-level folders are visible
        root = self.tree_model.item(0)
        if root:
            self.tree_view.expand(self.tree_model.indexFromItem(root))

    def _on_folder_view_toggled(self, checked: bool):
        self._hide_empty_folders = not checked
        self.folder_view_btn.setText(
            "Hide Empty Folders" if checked else "Show Empty Folders"
        )
        self.reload_tree_entirely()

    def _detect_time_columns(self, ui_metadata: dict) -> list[tuple[str, str]]:
        """Return [(header, meta_key)] for the time columns to show for this archive.

        iOS archives always carry btime (APFS birth time), ctime, and mtime.
        Android archives vary: many only have mtime; show ctime/btime columns
        only when at least one non-zero value is found in the metadata sample.

        Accessed (atime) is sampled the same way for BOTH platforms — added
        2026-10-16, direct request ("i only want the column present if the
        data is present"). Its presence doesn't track platform at all:
        Cellebrite's Android zip-extras format never has it (its UT block's
        atime flag bit claims presence but the stored value is always 0 in
        every real entry checked), while GrayKey Android and both iOS
        formats carry real values."""
        has_atime = any(v.get('atime')
                        for v in islice((v for v in ui_metadata.values() if v), 500))
        if not self._is_android_archive():
            cols = [('Created', 'btime'), ('Changed', 'ctime'), ('Modified', 'mtime')]
            if has_atime:
                cols.append(('Accessed', 'atime'))
            return cols
        # Sample up to 500 metadata dicts to detect which timestamps are present.
        has_ctime = has_btime = False
        for v in islice((v for v in ui_metadata.values() if v), 500):
            has_ctime = has_ctime or bool(v.get('ctime'))
            has_btime = has_btime or bool(v.get('btime'))
            if has_ctime and has_btime:
                break
        cols: list[tuple[str, str]] = []
        if has_btime:
            cols.append(('Created', 'btime'))
        if has_ctime:
            cols.append(('Changed', 'ctime'))
        cols.append(('Modified', 'mtime'))
        if has_atime:
            cols.append(('Accessed', 'atime'))
        return cols

    def _detect_android_user_data(self, folder_map: dict) -> str:
        """Return the parent path of the DCIM folder, or '' if not found.
        Skips paths under private/ which are iOS-specific."""
        return _android_user_data_for(folder_map)

    def _is_android_archive(self) -> bool:
        return self._adapter.is_android(self.folder_map)

    def _skip_list_platform(self) -> str:
        """Which of embedded_media_skip_list.py's two per-platform stores
        applies to the currently open archive — see that module's own
        "one list per platform" docstring entry, 2026-09-24."""
        return 'android' if self._is_android_archive() else 'ios'

    def _android_shortcuts(self) -> list:
        return evidence_shortcuts.android_shortcuts(self._android_user_data_path)

    def _android_user_labels(self, users) -> dict:
        """{user id: type label} from data/system/users/<id>.xml, cached per
        case; a user whose file can't be read has no label."""
        cache = getattr(self, '_android_user_label_cache', None)
        if cache is None or cache[0] != self._case_dir:
            cache = (self._case_dir, {})
            self._android_user_label_cache = cache
        labels = cache[1]
        for u in users:
            if u not in labels:
                raw = self._read_zip_bytes(f"data/system/users/{u}.xml", max_bytes=1 << 20)
                labels[u] = evidence_shortcuts.user_type_label(raw)
        return labels

    def _show_jump_menu(self):
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        if not self._is_android_archive():
            self._build_jump_menu(menu, FORENSIC_SHORTCUTS)
        else:
            # One phone can hold several Android users (work profile,
            # Private Space, secondary users, app clones). The main menu is
            # user 0; every other user found in the extraction gets its own
            # submenu with the same per-user entries, so nothing of theirs
            # is hidden behind the owner's.
            users = evidence_shortcuts.android_users(self.folder_map)
            others = [u for u in users if u != 0]
            if others:
                labels = self._android_user_labels(users)
                info = QAction(evidence_shortcuts.users_summary(users, labels), self)
                info.setEnabled(False)
                menu.addAction(info)
                menu.addSeparator()
            self._build_jump_menu(menu, self._android_shortcuts())
            for u in others:
                menu.addSeparator()
                sub = menu.addMenu(evidence_shortcuts.user_menu_title(u, labels.get(u)))
                sub.setToolTipsVisible(True)
                self._build_jump_menu(sub, evidence_shortcuts.android_shortcuts(user=u))
        self._add_coverage_to_jump_menu(menu)
        menu.exec(self.jump_btn.mapToGlobal(self.jump_btn.rect().bottomLeft()))

    def _add_coverage_to_jump_menu(self, menu) -> None:
        """The OS-coverage warning as the menu's last line, short and red,
        so the menu stays narrow; the full text on hover and on a click."""
        warn = getattr(self, '_os_coverage_menu', None)
        if not warn:
            return
        import html
        short, full = warn
        label = QLabel(f'<a href="detail" style="color: {ERROR_COLOR}; '
                       f'text-decoration: none;">{html.escape(short)}</a>')
        label.setStyleSheet("font-weight: bold; padding: 4px 12px;")
        label.setToolTip(full)
        label.linkActivated.connect(
            lambda _l: (menu.close(), QMessageBox.information(self, "Evidence locations", full)))
        action = QWidgetAction(menu)
        action.setDefaultWidget(label)
        menu.addSeparator()
        menu.addAction(action)

    def _adapt_shortcut_path(self, path: str) -> str:
        """Prefix shortcut paths for iOS GrayKey, where every ui_path starts
        with private/var/.  Android GrayKey paths need no prefix."""
        if self._adapter and not self._is_android_archive():
            return self._adapter.prefix_shortcut(path)
        return path

    def _user_media_include_prefixes(self) -> list[str]:
        """The default set of folder prefixes the Media Browser's own
        "User Media" filter considers USER-created content — added
        2026-09-27, direct request: "a filter for media files that shows
        all media files in location[s] that are user created[;] so for
        ios that is jump to 'app data', 'app dat[a] plugins', 'app data
        shared', DCIM & PhotoData." Unified 2026-10-10 into the shared
        scan_rules.py ruleset also used by header-scan/nested-archive-
        discovery/embedded-media-scan (FfsAdapter.user_media_folders())
        — this method now just delegates, kept so existing callers don't
        need to change."""
        return self._adapter.user_media_folders()

    def _is_user_media_path(self, ui_path: str, prefixes: list[str]) -> bool:
        """True if ui_path falls under one of *prefixes* — a plain folder
        match (ui_path == prefix or starts with prefix + '/'), tolerant
        of a bare Android prefix already ending in '/' (scan_folders()'
        own convention) as well as the un-slashed iOS shortcut paths."""
        for p in prefixes:
            p = p.rstrip('/')
            if not p or ui_path == p or ui_path.startswith(p + '/'):
                return True            # '' is the whole partition
        return False

    def _build_jump_menu(self, menu, items):
        for item in items:
            if item is None:
                menu.addSeparator()
            elif isinstance(item[1], list):
                # "&&": a lone & is a shortcut marker in menu text and was
                # not shown ("Browsing & Web" read "Browsing Web")
                submenu = menu.addMenu(item[0].replace("&", "&&"))
                submenu.setToolTipsVisible(True)
                self._build_jump_menu(submenu, item[1])
            else:
                # Open the first location this extraction has (locations
                # move between OS versions, evidence_shortcuts.py). None
                # found: say so, rather than silently opening the nearest
                # folder that does exist.
                name = item[0].replace("&", "&&")
                cands = evidence_shortcuts.candidates_of(item)
                target = evidence_shortcuts.resolve(
                    cands, self.folder_map, getattr(self, 'full_metadata', None) or {},
                    adapt=self._adapt_shortcut_path)
                if target is None:
                    act = QAction(f"{name} — not in this extraction", self)
                    act.setEnabled(False)
                    act.setToolTip(
                        "Looked for: " + ", ".join(self._adapt_shortcut_path(c) for c in cands)
                        + ". Locations can move between OS versions: an extraction "
                          "newer than the ones checked may keep this elsewhere.")
                else:
                    act = QAction(name, self)
                    act.setToolTip(target)
                    act.triggered.connect(
                        lambda _=False, p=target: self.navigate_tree_to_path(p))
                menu.addAction(act)

    def _on_dropdown_activated(self, index):
        if index == 0:
            return
        path = self.archive_dropdown.itemData(index)
        if not path:
            return
        if not os.path.isfile(path):
            btn = QMessageBox.question(
                self, "Archive Not Found",
                f"The archive file could not be found:\n\n{path}\n\n"
                "Would you like to locate it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if btn != QMessageBox.StandardButton.Yes:
                return
            new_path, _ = QFileDialog.getOpenFileName(
                self, "Locate Archive", os.path.dirname(path), "ZIP (*.zip)")
            if not new_path or not os.path.isfile(new_path):
                return
            # Integrity check before committing the path change
            entry = self._archive_entry(path)
            case_dir_for_check = entry.get('case_dir') if entry else None
            if case_dir_for_check and not _do_path_change_check(
                    self, new_path, case_dir_for_check, old_zip_path=path):
                return   # mismatch — error shown, keep original path
            # Update path in-place so case_dir and label are preserved
            if entry:
                entry['path'] = new_path
                self.recent_paths = [e['path'] for e in self._ffs_archives]
                self._save_ffs_archives()
                self.update_dropdown_ui()
            path = new_path
        self.start_loading(path)

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, '_prefs_checked', False):
            self._prefs_checked = True
            prefs = _load_prefs()
            if not prefs.get('case_data_root', '').strip():
                QTimer.singleShot(0, self._open_preferences)

    def _open_preferences(self, start_tab: int | None = None):
        example = self._ffs_archives[0] if self._ffs_archives else None
        dlg = PreferencesDialog(parent=self, example_archive=example, start_tab=start_tab)
        if dlg.exec():
            self._ffs_archives = self._load_ffs_archives()
            self.update_dropdown_ui()
            self._populate_recent_menu()
            self._apply_ai_pref_visibility()
            if dlg.case_action:
                self._run_media_review_action(dlg.case_action)

    def _open_keyword_lists_dialog(self) -> None:
        from keyword_lists_dialog import KeywordListsDialog
        KeywordListsDialog(self).exec()

    def _open_import_bookmarks_dialog(self):
        dlg = ImportBookmarksDialog(self, parent=self)
        dlg.exec()

    def _unextracted_archive_count(self) -> int:
        """Number of discoverable archives not yet successfully extracted.

        Used by keyword search to skip the coverage reminder when there is
        nothing left to extract."""
        overrides = getattr(self, '_header_type_overrides', {}) or {}
        archives = _discover_all_archives(self.full_metadata, self._adapter,
                                          overrides)
        if not archives:
            return 0
        records: dict = {}
        if self._case_dir:
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    records = {r['ui_path']: r
                               for r in load_nested_archives(db)}
            except Exception:
                records = {}
        extracted = {p for p, r in records.items() if not r.get('error_msg')}
        return sum(1 for a in archives if a['ui_path'] not in extracted)

    def _leveldb_dirs_now(self) -> list:
        """[p for p in self.folder_map if _looks_like_leveldb_dir(...)], in
        that order, without reading every folder's children: the parsed
        folders come from the snapshot (ffs_metadata._leveldb_dirs) and
        only the folders added or replaced since are checked."""
        import file_table
        fm = self.folder_map
        stored = getattr(self, '_stored_leveldb_dirs', None)
        if stored is None or not isinstance(fm, file_table.FolderMap):
            return [p for p in fm if _looks_like_leveldb_dir(fm, p)]
        top, gone = fm.top, fm.gone
        cands = [p for p in stored if p not in gone
                 and (p not in top or _looks_like_leveldb_dir(fm, p))]
        known = set(stored)
        cands += [p for p in list(top) if p not in known and _looks_like_leveldb_dir(fm, p)]

        def place(p):       # folder_map order: stored folders in place, then added ones
            j = fm._locate(p)
            return (0, j) if j >= 0 else (1, 0)
        return sorted(cands, key=place)

    def _leveldb_search_coverage(self) -> tuple[list, list]:
        """(all_leveldb_paths, unindexed_paths) — one shared predicate so
        the coverage count (below) and the actual indexing action can
        never drift apart, the same "one shared predicate, never two
        copies that could disagree" principle _header_candidate_matches
        already established for the header-scan tiers above. A folder
        counts as unindexed either because it's never been indexed at
        all, or because leveldb_viewer.leveldb_decode_logic_version() no
        longer matches what the cached index was built under — a version
        mismatch invalidates the WHOLE table at once (simpler and safer
        than trying to track which specific folders a given code change
        could have affected), same "app_intelligence_scan_key" pattern
        app_intelligence.py already uses for the identical staleness
        problem elsewhere in this project.

        A REAL bug found and fixed 2026-09-20, by direct user report: a
        folder the examiner had already BROWSED into (double-clicked,
        triggering _decode_leveldb_folder) before ever running Keyword
        Search was PERMANENTLY invisible to this discovery step — once
        decoded, folder_map[ui_path] holds virtual per-record children,
        not the real CURRENT/.ldb files _looks_like_leveldb_dir's own
        structural check looks for, so a folder the examiner had already
        looked at (exactly the ones most likely worth searching) could
        never be indexed at all, no matter how many times indexing ran.
        Reproduced directly against the user's own real case before
        fixing: a genuine Local Storage record
        ('.../Local Storage/leveldb/000041_...', value
        '1720919794105') had zero rows in leveldb_search_index — not a
        stale-version gap, not a missed click, the folder was simply
        never a candidate at all once decoded. Fixed by also including
        every key already in self._leveldb_folder_map — decoded or not,
        a real LevelDB/IndexedDB folder is a real LevelDB/IndexedDB
        folder either way."""
        all_paths = list(dict.fromkeys(
            self._leveldb_dirs_now()
            + list(self._leveldb_folder_map.keys())
        ))
        if not all_paths or not self._case_dir:
            return all_paths, list(all_paths)
        from leveldb_viewer import leveldb_decode_logic_version
        current_version = leveldb_decode_logic_version()
        already_indexed: set = set()
        try:
            with closing(_open_cache_db(self._case_dir)) as db:
                if _leveldb_index_rows_version(db) == current_version:
                    already_indexed = indexed_leveldb_folders(db)
        except Exception:
            already_indexed = set()
        unindexed = [p for p in all_paths if p not in already_indexed]
        return all_paths, unindexed

    def _undecoded_leveldb_folder_count(self) -> int:
        """Number of real LevelDB/IndexedDB folders not yet indexed for
        Keyword Search — used by the Search Coverage reminder exactly the
        way _unextracted_archive_count already is for nested archives."""
        _, unindexed = self._leveldb_search_coverage()
        return len(unindexed)

    def _index_leveldb_folders_batched(self, ui_paths: list, on_progress=None, on_done=None,
                                       cancel_check=None):
        """Index every path in *ui_paths* for Keyword Search coverage —
        writes to casecache.db's leveldb_search_index table, which
        deliberately never touches folder_map/full_metadata (see
        index_leveldb_folder_for_search, app/leveldb_viewer.py, for the
        measured real cost that design choice avoids: a real 234-folder
        archive would otherwise bloat full_metadata by ~17x for a single
        search).

        Two halves since 2026-11-05. Resolving each folder's files to
        archive entries (plan_leveldb_search_index) needs the GUI's zip
        handle, so it runs here on the main thread, frame-budgeted, without
        reading anything. Reading and decoding them runs on
        LevelDbIndexWorker. Until then both ran here between frames, and
        the budget was only checked between folders, so one large folder
        froze the window: measured on the current code, Android 15 CTF25
        (314 folders) froze for up to 3.8 s, Android 14 JoshHickman (234)
        for up to 0.67 s, IOS17 (19) for 0.42 s.

        *on_progress(done, total)* and *on_done(failed)* are optional
        callbacks, called on the main thread; *failed* is
        [(ui_path, reason)] for each folder not indexed. Rows are written
        per folder, so a cancelled run keeps what it finished.

        *cancel_check* — checked once per folder, here and on the worker.
        The 'leveldb_search_index_version' marker ("a full pass is on
        record", _leveldb_index_on_record) is written only when every
        folder was indexed and the run was not cancelled; until 2026-11-05
        it was also written when folders had failed, and those had been
        saved as indexed with no records."""
        from leveldb_viewer import leveldb_decode_logic_version
        version = leveldb_decode_logic_version()
        state = {'idx': 0}
        total = len(ui_paths)
        jobs: list = []
        failed: list = []

        def _plan(deadline):
            while state['idx'] < total:
                if cancel_check and cancel_check():
                    return True
                ui_path = ui_paths[state['idx']]
                state['idx'] += 1
                existing_entry = self._leveldb_folder_map.get(ui_path)
                if existing_entry is not None:
                    real_children = list(existing_entry.get('real_children') or [])
                else:
                    real_children = list(self.folder_map.get(ui_path) or [])
                try:
                    jobs.append(self.plan_leveldb_search_index(ui_path, real_children))
                except Exception as exc:
                    failed.append((ui_path, f"{type(exc).__name__}: {exc}"))
                if time.monotonic() >= deadline:
                    return False
            return True

        def _finished(failed_all, cancelled):
            self._release_worker(self._leveldb_index_worker)
            self._leveldb_index_worker = None
            if (self._case_dir and not cancelled and not failed_all
                    and state['idx'] == total):
                try:
                    with closing(_open_cache_db(self._case_dir)) as db:
                        save_blob(db, 'leveldb_search_index_version', '1', version.encode())
                except Exception as exc:
                    startup_log.message('WARNING', f"LevelDB index: marker not saved ({exc})")
            if on_done:
                on_done(failed_all)

        def _start_worker():
            if not self._case_dir:
                _finished([(p, "no case folder") for p in ui_paths], False)
                return
            worker = LevelDbIndexWorker(self._case_dir, jobs, version,
                                        failed=failed, cancel_check=cancel_check)
            if on_progress:
                worker.progress.connect(on_progress)
            worker.finished_index.connect(_finished)
            self._leveldb_index_worker = worker
            worker.start()

        def _batch():
            if _plan(time.monotonic() + FRAME_BUDGET_SECS):
                _start_worker()
            else:
                QTimer.singleShot(0, _batch)

        QTimer.singleShot(0, _batch)

    _SEARCH_TAB_INDEX = 2   # matches center_tabs.addTab(search_tab, "Keyword Search")

    def _open_process_dialog(self, preselect_nested=False, resume_search=False,
                             auto_archive_selection=False,
                             preselect_header_scan=False, preselect_embedded_media=False):
        if not self.zip_path:
            QMessageBox.information(self, "No Archive", "Open an FFS archive first.")
            return
        dlg = ProcessDialog(
            zip_path=self.zip_path,
            case_dir=self._case_dir,
            ffs_adapter=self._adapter,
            ui_metadata=self.full_metadata,
            delta=self._local_extra_delta,
            preselect_nested=preselect_nested,
            auto_archive_selection=auto_archive_selection,
            preselect_header_scan=preselect_header_scan,
            preselect_embedded_media=preselect_embedded_media,
            is_android=self._is_android_archive(),
            guid_to_bundle=self.guid_to_bundle,
            folder_map=self.folder_map,
            leveldb_coverage_fn=self._leveldb_search_coverage,
            leveldb_index_fn=self._index_leveldb_folders_batched,
            tier_counts=self._header_tier_counts,
            request_tier3_count_fn=self._request_header_tier3_count,
            load_jobs_running_fn=self._load_jobs_running,
            parent=self,
        )
        self.header_tier_counts_ready.connect(dlg.set_tier_counts)
        dlg.header_types_cleared.connect(self._on_header_types_cleared)
        dlg.header_scan_done.connect(self._on_header_scan_done)
        # ProcessDialog persists the new tier itself (it already owns the
        # case_dir/case_settings write at the moment the scan completes) —
        # this connection only refreshes the blue banner to match, no
        # second persist. See ProcessDialog._on_header_done.
        dlg.header_scan_tier_done.connect(lambda _t: self._refresh_header_scan_indicator())
        dlg.nested_extraction_done.connect(self._on_nested_extraction_done)
        dlg.embedded_media_scan_done.connect(self._on_embedded_media_scan_injected)
        dlg.media_metadata_scan_done.connect(self._on_media_metadata_scan_done)
        dlg.duplicate_detection_done.connect(self._on_duplicate_detection_done)
        # Keyword Search tab is greyed out only for the real duration of
        # this stage (moved 2026-10-12 from an automatic, always-on grey-
        # out — see ProcessDialog's own "Index LevelDB..." checkbox) —
        # searching mid-index would just silently miss whatever hasn't
        # been indexed yet.
        dlg.leveldb_indexing_started.connect(
            lambda: self.center_tabs.setTabEnabled(self._SEARCH_TAB_INDEX, False))
        dlg.leveldb_indexing_done.connect(
            lambda: self.center_tabs.setTabEnabled(self._SEARCH_TAB_INDEX, True))
        dlg.exec()
        try:
            self.header_tier_counts_ready.disconnect(dlg.set_tier_counts)
        except (RuntimeError, TypeError):
            pass
        # A cancelled/never-run indexing stage must not leave the tab
        # permanently stuck disabled if the dialog closes any other way
        # (e.g. the window's own close button rather than the Cancel
        # button reaching leveldb_indexing_done).
        self.center_tabs.setTabEnabled(self._SEARCH_TAB_INDEX, True)
        # Came here from a keyword search — run that search automatically
        # once the dialog closes, whether or not anything was extracted.
        if resume_search and self.search_field.text().strip():
            self._skip_search_reminder_once = True
            self._start_keyword_search()

    # ── Photos.sqlite metadata index ──────────────────────────────────────────

    @staticmethod
    def _photo_key(ui_path: str) -> str | None:
        """Map a browser ui_path to the Photos.sqlite asset_path key.

        Asset paths are relative to the Media folder (ZDIRECTORY/ZFILENAME,
        e.g. 'DCIM/100APPLE/IMG_0001.HEIC'), so strip everything up to
        '/Media/'.  Works for both Cellebrite ('mobile/Media/…') and GrayKey
        ('private/var/mobile/Media/…') layouts."""
        i = ui_path.find('/Media/')
        return ui_path[i + 7:] if i >= 0 else None

    def _load_photo_index(self, on_done=None):
        """(Re)build the asset_path → photo column values index from the
        Photos Metadata artifact results, off the GUI thread.

        Loading every photos_metadata row and computing flags takes seconds
        on a large case, so the work runs on the background pool; the
        finished dict is swapped in on the main thread, then on_done()."""
        self._photo_index = {}
        if not self._case_dir:
            return
        self._photo_index_seq = getattr(self, '_photo_index_seq', 0) + 1
        my_seq = self._photo_index_seq
        fut = _BG_POOL.submit(_build_photo_index, self._case_dir,
                              self._photo_flag_rules)

        def _poll():
            if my_seq != self._photo_index_seq:
                return  # superseded by a newer rebuild or archive load
            if not fut.done():
                QTimer.singleShot(30, _poll)
                return
            try:
                self._photo_index = fut.result()
            except Exception:
                return
            if on_done:
                on_done()

        QTimer.singleShot(10, _poll)

    def _on_photo_index_changed(self):
        """Rebuild the photo index after artifact parsers ran, then refresh
        the current view so the columns appear immediately."""
        def _refresh():
            self._refresh_current_file_view(preserve_filter=True)
        self._load_photo_index(on_done=_refresh)

    def _open_new_ffs(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open ZIP", "", "ZIP (*.zip)")
        if path:
            self.start_loading(path)

    def start_loading(self, zip_path):
        case_dir = self._get_or_ask_case_dir(zip_path)
        if case_dir is None:
            return   # user cancelled the dialog
        self._shutdown_mcp_server("archive changed")
        # Hand the previous case's objects back to the garbage collector
        # (frozen in on_metadata_ready) so whatever it still held can be freed.
        gc.unfreeze()
        gc.enable()   # in case a previous load paused it and never finished
        self._reset_views_for_new_case()     # its counts and view were the previous case's
        self._selected_only_tree_stale = False
        self._case_dir = case_dir
        # how long opening takes and how much of the machine it uses
        # (stage_timing.tsv in the case folder, written in _after_case_ready)
        self._open_timing = stage_timing.StageLog(case_dir, _worker_setting_text())
        self._open_timing.begin('open_case')
        self._photo_index = {}        # rebuilt in on_metadata_ready
        self._media_exif = {}         # rebuilt in _start_case_meta_load
        # Both belong to the previous archive; rebuilt in _start_case_meta_load.
        self._empty_folder_entries = None
        self._empty_folder_seq = getattr(self, '_empty_folder_seq', 0) + 1
        self._header_tier_counts = None
        self._header_tier_count_seq += 1
        self._attachment_links = {}   # rebuilt in _start_case_meta_load
        self._duplicate_files = {}    # rebuilt in _start_case_meta_load
        self._possible_duplicates = {}    # same size + CRC32, not read (duplicate_scan.POSSIBLE)
        self._duplicate_groups: dict = {}   # md5 -> every member ui_path, rebuilt alongside
        self._photos_prompt_shown = False
        self.zip_path = zip_path
        # Clear search UI from the previous archive
        self._stop_keyword_search()
        self.search_field.clear()
        self.search_results_model.clear()
        self.search_results_model.setHorizontalHeaderLabels(["Name", "Hits", "Context", "Offset"])
        self._search_folder_items.clear()
        self._search_file_items.clear()
        self._search_reset_hit_store()
        self._pending_db_hits.clear()
        self.search_status.setText("No search running")
        self.center_tabs.setCurrentIndex(0)
        # LevelDB/IndexedDB indexing for Keyword Search is no longer
        # eagerly auto-run at load time (moved 2026-10-12 into an
        # explicit, checked-by-default Process Case stage — direct
        # request: "the leveldb processing... is do[ne] after the data
        # is loaded into the gui and at the same time that the process
        # dialog opens[;] can we instead have it as an option in the
        # process case" — it used to race the Process Case dialog
        # opening for a brand-new case, competing for the same CPU/UI
        # thread). The tab is no longer disabled here either — unlike
        # the LevelDB-specific grey-out this replaces, there's nothing
        # left here it would be waiting ON; search just runs with
        # whatever LevelDB coverage this case currently has, exactly
        # like every other optional Process Case stage already works
        # when skipped. See ProcessDialog's own "Index LevelDB..."
        # checkbox for where this moved to.
        self._load_recent_searches_from_db()
        self._log(f"SESSION START — Archive loaded: {zip_path}")
        self._reset_tree_model()
        self.tree_view.setModel(self.tree_model)
        self.tree_view.selectionModel().currentChanged.connect(self._on_tree_current_changed)
        self._reset_search_for_archive()
        # Clear hex viewer from the previous archive
        # Cooperative, never terminate(): killing a thread mid-read can leave
        # Python and the file handle in an undefined state (2026-11-21).
        self._stop_hex_worker()
        self._hex_entry        = None
        self._hex_file_size    = 0
        self._hex_bytes_loaded = 0
        self._hex_view_start   = 0
        self._hex_ui_path      = ""
        self._pending_hex_jump = None
        self._hex_loading_more = False
        self.hex_view.clear()
        self.hex_label.setText("No file selected")
        self.hex_progress_bar.hide()

        # Retire any running thumbnail worker from the previous archive
        # (no blocking wait — it may be inside a long ffmpeg call)
        self._retire_worker(self._thumb_worker)
        self._thumb_worker = None
        self._retire_worker(self._media_page_prefetch_worker)
        self._media_page_prefetch_worker = None
        self._media_model.set_items([])
        self._media_delegate.clear()
        self._media_delegate.set_seen_paths(set())
        self._media_delegate.set_bookmark_colors({})
        self._media_all_paths = []
        self._media_page_index = 0
        self._media_page_nav_widget.setVisible(False)
        self._media_status.setText("Select a folder to view media")
        # Clear the file browser immediately so the previous archive's
        # content is not shown while the new one is loading.
        self._set_file_model(FileTableModel(self.file_headers))
        self._update_filter_columns(self.file_headers)
        self.table_status_label.setText("")
        self._view_path = ""
        self._checked_folders = set()
        self._checked_files = set()
        self._active_bookmark_group_id = None
        self._active_bookmark_group_paths = set()
        self._partial_folders = set()
        self._prev_checked_folders_snapshot = set()
        self._selected_only_mode = False
        self._selected_only_scope = set()
        self._tree_last_selected_path = None
        self._tree_last_selected_path_by_branch = {False: None, True: None}
        # True once the tick-based selection has changed since it last
        # exactly matched an already-saved bookmark group (a fresh load
        # from clicking a group, or a brand-new empty case, both start
        # clean) — added 2026-10-01, see _selection_at_risk().
        self._selection_dirty = False
        self._tick_triggered_by_table = False
        self._selected_only_chk.blockSignals(True)
        self._selected_only_chk.setChecked(False)
        self._selected_only_chk.blockSignals(False)
        self._selected_file_path = None
        self._selected_media_path = None
        self._pending_media_selection = None
        # nothing of the previous case left in the preview panel (owner
        # request 2026-11-28): its file's bytes, text, database or SEGB
        # stream, with their background readers stopped
        self._clear_all_previews()
        self._media_context = None
        self._media_showing_embedded = False
        self._media_showing_user_only = False
        self._media_bookmarked_paths = set()
        self._media_bookmark_colors = {}
        # Busy/indeterminate (range 0,0) so the bar keeps animating for the whole
        # load — a static bar looked hung.  Hidden only once BOTH the tree has
        # finished populating and the worker thread is done (covers any header
        # scan that runs after metadata_ready); see _maybe_hide_load_progress.
        self._tree_done   = False
        self._worker_done = False
        self._metadata_ready_fired = False
        self._load_start = time.monotonic()
        self._case_open_begin()
        # Retire any still-running worker from a previous archive first — same
        # non-blocking pattern as _thumb_worker above, so a stale worker can
        # never clobber this load's state or crash on GC while running.
        self._retire_worker(getattr(self, 'worker', None))
        # header_scan_tier is always 0 here (no automatic scan) — the
        # examiner picks tiers explicitly via Process Case, opened
        # (pre-ticked, not auto-run) right after the first-load
        # Timestamp Display dialog's OK; see
        # _open_process_dialog_for_new_case. This SUPERSEDES a design
        # from earlier the same day (2026-09-25) where CaseSettingsDialog
        # itself chose a tier and triggered a real background scan here —
        # see that class's own docstring and CLAUDE.md for the full
        # history of what replaced it and why (direct instruction:
        # "instead of doing the head[er] scan in the background can we
        # instead just... after the user has selected how they want to
        # deal with the time and date[,] the ok should be tied to opening
        # process case").
        self.worker = ZipMetadataWorker(zip_path, case_dir=self._case_dir)
        self.worker.status_update.connect(self.status_bar.showMessage)
        self.worker.metadata_ready.connect(self.on_metadata_ready)
        self.worker.archive_mismatch.connect(
            lambda msg: QMessageBox.critical(self, "Archive Mismatch", msg))
        self.worker.finished.connect(self._on_load_worker_finished)
        self._ios_system_check = None
        self._system_notice_pending = False
        self._system_check_act.setEnabled(False)
        self._system_check_seq = getattr(self, '_system_check_seq', 0) + 1
        _seq = self._system_check_seq
        self.worker.system_check_ready.connect(
            lambda result, is_new, seq=_seq: self._on_system_check_ready(result, is_new, seq))
        self._system_check_arrived = False
        self.worker.system_check_finished.connect(
            lambda seq=_seq: setattr(self, '_system_check_arrived', True)
            if seq == getattr(self, '_system_check_seq', 0) else None)
        self.worker.start()

    def _open_process_dialog_for_new_case(self) -> None:
        """Opens Process Case with sensible defaults pre-ticked for a
        brand-new case, right after the first-load Timestamp Display
        dialog's OK — added 2026-09-26, direct request replacing the
        earlier automatic-background-header-scan design (see
        CaseSettingsDialog's own docstring, and start_loading's comment
        above, for the superseded mechanism this replaces): "instead of
        doing the head[er] scan in the background can we instead just[,]
        after the user has selected how they want to deal with the time
        and date[,] the ok should be tied to opening process case and the
        hash check should be checked[,] the tier one should be ticked,
        zip and embedded media." Integrity defaults to checked already
        for any fresh case (ProcessDialog.__init__'s own
        self._load_last_integrity_run() is None check) — nothing extra
        needed for that one.

        Deliberately does NOT auto-run (unlike auto_archive_selection's
        own Search-Coverage-reminder use, or the design this replaces) —
        the examiner reviews these pre-ticked defaults and clicks Run
        themselves. This now bundles a full header scan + archive
        extraction + embedded-media sweep, a real combined cost worth a
        deliberate confirmation rather than firing unattended the moment
        a case is created."""
        if not self.zip_path:
            return
        # The system check runs beside the parse (_start_system_check): its
        # notice comes first, so wait for it to end (at most a minute).
        waited = getattr(self, '_process_dialog_waits', 0)
        if not getattr(self, '_system_check_arrived', True) and waited < 300:
            self._process_dialog_waits = waited + 1
            QTimer.singleShot(200, self._open_process_dialog_for_new_case)
            return
        self._process_dialog_waits = 0
        if getattr(self, '_system_notice_pending', False):
            self._show_system_check_dialog()   # what the case leaves out, first
        self._open_process_dialog(preselect_nested=True, preselect_header_scan=True,
                                  preselect_embedded_media=True)

    def on_metadata_ready(self, data, folder_map, guid_map, zip_names, ffs_adapter, missing_plist_paths, folder_sizes, zip_ui_paths=None, metadata_only_folders=None):
        self._metadata_ready_fired = True
        # Precomputed on the worker thread (ZipMetadataWorker._set_ui_extras);
        # each item falls back to being computed here if it's missing.
        extras = getattr(self.worker, '_ui_extras', None) or {}
        # Read on the worker; used once by the _inject_* calls below.
        self._prefetched_nested_archives = extras.get('nested_archives')
        self._prefetched_embedded_media = extras.get('embedded_media')
        self._prefetched_nested_plan = extras.get('nested_plan')
        self._prefetched_embedded_plan = extras.get('embedded_plan')
        self.full_metadata = data
        self.folder_map = folder_map
        # parsed LevelDB folders from the snapshot (None: work them out)
        self._stored_leveldb_dirs = extras.get('leveldb_dirs')
        # New case: research colors depend on this device's iOS version
        self._research_row_cache = {}
        self._research_ios_cache = None
        self.guid_to_bundle = guid_map
        self.zip_names = zip_names
        self._adapter = ffs_adapter
        # the shared ignore list's app entries resolve through this case's
        # GUID map, in this process and in Process Case's stage process
        ffs_adapter.set_guid_map(guid_map, folder_map)
        self._android_user_data_path = (
            extras['android_user_data'] if 'android_user_data' in extras
            else self._detect_android_user_data(folder_map))
        self._missing_plist_paths = set(missing_plist_paths)
        self._folder_sizes = folder_sizes
        self._zip_ui_paths = zip_ui_paths
        self._metadata_only_folders = metadata_only_folders or set()
        self._header_type_overrides = {}
        self._media_exif = getattr(self, '_media_exif', {}) or {}
        self._attachment_links = getattr(self, '_attachment_links', {}) or {}
        self._duplicate_files = getattr(self, '_duplicate_files', {}) or {}
        self._recompute_duplicate_groups()
        self._file_count_cache = {}
        if 'file_counts' in extras:
            # Already read by the worker, which loads the same folder_data
            # blob for the sizes anyway (23 MB on IOS17, so not "tens of ms").
            self._file_count_cache = extras['file_counts']
        elif self._case_dir:
            # Counts stay synchronous: row building falls back to a full
            # recursive walk for any uncached folder — async here would
            # reintroduce that stall.
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    self._file_count_cache, _ = load_folder_data(db)
            except Exception:
                pass
        if self._zip_handle:
            # CachedZipView holds no real handle of its own and
            # deliberately has no close() -- only a real zipfile.ZipFile
            # (the fallback case) needs closing here.
            if isinstance(self._zip_handle, zipfile.ZipFile):
                self._zip_handle.close()
            self._zip_handle = None
        self._zip_open_future = None
        self._local_extra_delta  = getattr(self.worker, '_local_extra_delta', None)
        # ZipMetadataWorker.run() already ensured the local .zcd cache is
        # valid before metadata parsing even started (see its own "Ensure
        # local .zcd exists" step) -- but building the CachedZipView itself
        # is NOT actually cheap: confirmed via direct profiling that
        # parsing a real 830k-entry central directory through
        # zipfile.ZipFile() costs ~1.6-3.9s of pure CPU time, found while
        # investigating a real user-reported beach ball on case load.
        # This whole slot runs synchronously between two frames -- same
        # "anything slow here is a beach ball" reasoning as
        # _start_case_meta_load a few lines below -- so this is now
        # submitted to the background pool instead of built here directly.
        # zip_cd_cache.load() itself is separately memoized in-memory per
        # .zcd file now too (2026-09-15, found via a direct user question
        # about why the already-cached data wasn't being reused), so this
        # is only ever the real, unavoidable FIRST parse cost for this
        # archive in this process -- every later caller anywhere in the
        # app (keyword search, "Interpret as SQL Record", media
        # thumbnails, nested-archive extraction, ...) gets it for free
        # regardless of whether this background build has finished yet.
        # _get_zip_handle()'s own existing lazy-fallback path already
        # knows how to wait on self._zip_open_future (or build fresh if it
        # somehow fails) -- nothing else needed to wire this up, that
        # mechanism was already there for exactly this shape of future.
        if self._case_dir:
            self._zip_open_future = _CASE_OPEN_POOL.submit(
                _build_cached_zip_view, self.zip_path, self._case_dir)
            self._track_load_job('archive index', self._zip_open_future)
        self._time_cols = self._detect_time_columns(data)
        self._has_link_count_data = any(
            v.get('links') is not None
            for v in islice((v for v in data.values() if v), 500))
        # Not sampled: folders carry no hashes, a sample could be all
        # folders, and a repeated path is rare. any() stops at the first hit.
        if 'meta_col_keys' in extras:
            self._meta_col_keys = extras['meta_col_keys']
        else:
            self._recompute_meta_col_keys(data)
        self.file_headers = (['Name'] + [h for h, _ in self._time_cols]
                             + ['Type', 'Size (Bytes)', 'Files', 'App', 'Path'])
        self._update_filter_columns(self.file_headers)
        # (Progress bar stays indeterminate/animated — hidden later once the
        # tree and worker are both finished, not here.)
        self.save_recent_list(self.zip_path)
        fmt_label = "GrayKey" if ffs_adapter.format == FfsAdapter.FORMAT_GRAYKEY else "Cellebrite"
        self._inject_nested_archives()
        # Re-establish any LevelDB folder decoded in an earlier session of
        # this same case — see leveldb_viewer.py's own docstring for why
        # this needs no separate persisted DB table the way nested
        # archives do (re-decoding from already-extracted files is cheap;
        # re-scanning a huge zip's own central directory is what nested
        # archives are avoiding). Must run AFTER _inject_nested_archives
        # (harmless either order in practice, but this one relies on
        # folder_map already reflecting this case's real archive layout).
        self._rescan_decoded_leveldb_folders()
        # Must run after both of the above — same "folder_map already
        # reflects this case's real layout" reasoning as the LevelDB
        # rescan's own comment just above.
        self._inject_embedded_media()
        # Never left for a later re-inject (after Process Case) to pick up.
        self._prefetched_nested_archives = self._prefetched_embedded_media = None
        self._prefetched_nested_plan = self._prefetched_embedded_plan = None
        # The tree is built once the case-open jobs are done
        # (_build_tree_when_case_ready, after _start_case_meta_load below).
        # Fetch device label and populate device_info after archive is loaded.
        # Always schedule so device_info is repopulated after a schema rebuild
        # even when the label is already cached in ffs_archives.json.
        QTimer.singleShot(0, partial(self._fetch_and_store_label, self.zip_path))
        self._refresh_artifact_tab()
        # No auto-selected report at case load any more (removed
        # 2026-09-15, per direct user request, alongside the former
        # hardcoded "Apps" tree node that used to auto-populate here — the
        # per-app inventory it showed is now a normal parser script,
        # artifacts/ios|android/app_report.py, run manually from the "Run
        # Artifact Parsers" dialog like every other report). A freshly
        # loaded case starts on the blank "Select a Report or Script..."
        # placeholder, same as it always did before any parser had run.
        self._artifact_act.setEnabled(True)
        self._mcp_act.setEnabled(True)
        self._timestamp_display_act.setEnabled(True)
        self._import_bookmarks_act.setEnabled(True)
        # Header-type overrides and the photo index can take seconds of DB
        # reads on a big case; this whole slot runs between two frames, so
        # anything slow here is a beach ball.  Load them on the background
        # pool and repaint when they land.
        self._start_case_meta_load()
        # The case's metadata (830k dicts on IOS17) lives for the whole
        # session; every full garbage-collection pass rescanned all of it.
        # Building the File Browser rows after ticking the root set off
        # passes that froze the window ~0.5 s each in the frozen exe.
        # gc.freeze() moves everything alive now out of those scans;
        # reference counting still frees it, and start_loading unfreezes.
        gc.freeze()
        gc.enable()   # paused while the snapshot loaded (_try_load_from_snapshot)
        # Start background precomputation of folder counts if not already cached.
        if extras.get('file_counts_fresh'):
            # Counted on the worker from the folders as parsed; the archives
            # and media containers added since are folders now, so they and
            # every folder above them are counted again here (the rest is
            # cached, so a few lookups), as a count made after they were
            # added would have them. Then saved, as the precompute did.
            for c in list(getattr(self, '_nested_archive_map', {}) or {}) + \
                    list(getattr(self, '_embedded_media_containers', ()) or ()):
                p = c
                while True:
                    self._file_count_cache.pop(p, None)
                    if not p:
                        break
                    p = p.rsplit('/', 1)[0] if '/' in p else ''
            for c in list(getattr(self, '_nested_archive_map', {}) or {}) + \
                    list(getattr(self, '_embedded_media_containers', ()) or ()):
                p = c
                while True:
                    self._count_files_recursive(p)
                    if not p:
                        break
                    p = p.rsplit('/', 1)[0] if '/' in p else ''
            self._save_folder_counts_to_db()
        elif len(self._file_count_cache) < len(self.folder_map):
            self._start_precompute_folder_counts()
        # LevelDB/IndexedDB indexing for Keyword Search — moved
        # 2026-10-12 from an automatic QTimer.singleShot fired right
        # here into an explicit Process Case stage (see ProcessDialog's
        # own "Index LevelDB..." checkbox) — direct request: it used to
        # run at the exact same moment the Process Case dialog opens for
        # a brand-new case, competing for the same CPU/UI thread as
        # whatever the examiner just asked that dialog to do.
        self._build_tree_when_case_ready(fmt_label, missing_plist_paths)

    # The case-open jobs the folder tree waits for (2026-12-05, owner: "keep
    # the wait only for what the tree needs"): the types and case results
    # (the rows' Type and the File Browser's refresh), the empty folders
    # (hide-empty in the tree), the folder file counts (the Files column,
    # else counted on the window), the archive index (reading a file) and
    # the folder list (else built on the window by the first big tick). The
    # User Media list, saving the counts, the header-scan counts, the device
    # label and the archive checks finish after the tree; Process Case and
    # the iOS System Check notice still wait for all of them
    # (_after_case_ready).
    _TREE_NEEDS = frozenset({'file types and case results', 'empty folders',
                             'folder file counts', 'archive index', 'folder list'})

    def _build_tree_when_case_ready(self, fmt_label, missing_plist_paths):
        """Show the folder tree only once the case-open jobs are done
        (_load_jobs_running), so the case visibly isn't ready until it is;
        the load bar keeps running and the status bar names what's left.
        Before 2026-11-03 the tree came first and those jobs ran beside it
        and beside whatever the examiner started next (Process Case), all
        contending for one Python lock. Dropped if another case is opened
        meanwhile.

        From 2026-11-21 every job was waited for (the examiner's choice);
        since 2026-12-05 (owner) only _TREE_NEEDS: the rest no longer holds
        Python's lock for long (off_window's rule), and the dialogs after
        the tree (_after_case_ready) still wait for all of it, so a new
        case's Process Case dialog never opens beside them (that stuttered
        the window up to 1.9 s on 2.19 million entries)."""
        metadata = self.full_metadata

        def _poll():
            if self.full_metadata is not metadata:
                return
            # only what the tree and the first File Browser view use
            # (_TREE_NEEDS); the rest finishes after, named in the open bar
            busy = [n for n in self._load_jobs_running() if n in self._TREE_NEEDS]
            if getattr(self, '_case_meta_applied', None) is not metadata and self._case_dir:
                busy.append('case results')
            if busy:
                self.status_bar.showMessage(
                    "Preparing case: " + ", ".join(dict.fromkeys(busy)) + "…")
                QTimer.singleShot(50, _poll)
                return
            self.reload_tree_entirely()
            self.tree_model.setHorizontalHeaderLabels([f"Folder Structure — {fmt_label}"])
            self._after_case_ready(metadata)
        _poll()

    def _after_case_ready(self, metadata) -> None:
        """Once the tree is in (and no other dialog is open): on a new case
        Process Case opens (_open_process_dialog_for_new_case), with the
        iOS System Check first if it found signs of jailbreaking; on an
        older case the System Check shows only if it found signs and has
        not been shown. Times show in UTC; Tools ▸ Timestamp Display
        changes that (no first-load prompt since 2026-11-21)."""
        if self.full_metadata is not metadata:
            return
        if not getattr(self, '_tree_done', True) or QApplication.activeModalWidget() is not None:
            QTimer.singleShot(100, lambda: self._after_case_ready(metadata))
            return
        # The dialogs that follow wait for every case-open job and the
        # archive checks (the System Check's result decides the notice):
        # work beside a new case's dialogs stuttered the window (2026-11-21).
        if self._load_jobs_running() or not getattr(self, '_worker_done', True):
            QTimer.singleShot(100, lambda: self._after_case_ready(metadata))
            return
        timing = getattr(self, '_open_timing', None)
        if timing is not None:
            self._open_timing = None
            timing.rename('open_case', 'open_case (new case)'
                          if getattr(self, '_new_case_first_load', False) else 'open_case (reopen)')
            timing.close()
        gen = getattr(self, '_case_open_gen', 0)
        if getattr(self, '_new_case_first_load', False):
            self._new_case_first_load = False
            # still locked while Process Case runs (it is modal) and while
            # the jobs it starts finish
            self._open_process_dialog_for_new_case()
            self._unlock_case_when_idle(gen)
        else:
            self._set_case_lock(False)
            if getattr(self, '_system_notice_pending', False):
                self._show_system_check_dialog()

    def _start_header_tier_count(self, with_tier3: bool | None = None):
        """Count each header-scan tier's files once per case, on the
        background pool (_header_tier_counts), for the Process Case dialog
        and the stale-tier banner. Neither counts on the GUI thread any more:
        the dialog's count at open was the pause before it appeared.

        *with_tier3* None (case load): Tier 3 is counted only if the case
        already completed it (its stale check needs it); True: asked for by
        the dialog (_request_header_tier3_count), keeping the counts it has
        until the new ones land."""
        if with_tier3 is None:
            self._header_tier_counts = None
        self._header_tier_count_seq += 1
        my_seq = self._header_tier_count_seq
        ui_metadata, adapter = self.full_metadata, self._adapter
        zip_path, case_dir = self.zip_path, self._case_dir

        def _count():
            tier3 = with_tier3
            if tier3 is None:
                tier3 = False
                if case_dir:
                    try:
                        with closing(_open_results_db(case_dir)) as db:
                            tier3 = load_case_setting(db, 'header_scan_complete_tier', '0') == '3'
                    except Exception:
                        pass
            # the parse child saves these counts after it reports done
            wait_for_parse_tail(case_dir)
            # Copied here, not on the GUI thread (see _copy_metadata).
            meta = _copy_metadata(ui_metadata)
            infos = _cd_cache_load(zip_path, case_dir) if case_dir else None
            z = CachedZipView(zip_path, infos) if infos is not None else None
            return _header_tier_counts_cached(meta, adapter, z, tier3, case_dir)

        fut = _CASE_OPEN_POOL.submit(_count)
        self._track_load_job('header-scan counts', fut)

        def _poll():
            if my_seq != self._header_tier_count_seq:
                return   # a newer load or Tier 3 request superseded this one
            if not fut.done():
                QTimer.singleShot(50, _poll)
                return
            try:
                counts = fut.result()
            except Exception:
                counts = None
            if counts is None:
                return
            self._header_tier_counts = counts
            _upgrade_header_scan_count(self._case_dir, counts)
            self._refresh_header_scan_indicator()
            self.header_tier_counts_ready.emit(counts)

        QTimer.singleShot(50, _poll)

    def _request_header_tier3_count(self):
        """Process Case asks for the Tier 3 count when Tier 3 is picked
        (not counted at load, see _header_tier_counts). Ignored if it is
        already counted or being counted."""
        counts = self._header_tier_counts
        if counts is not None and 3 in counts['files']:
            return
        if getattr(self, '_tier3_count_seq', None) == self._header_tier_count_seq:
            return   # the running count already includes Tier 3
        self._start_header_tier_count(with_tier3=True)
        self._tier3_count_seq = self._header_tier_count_seq

    def _track_load_job(self, name: str, fut) -> None:
        """Note a case-open background job, so Process Case can wait for
        it (_load_jobs_running). A newer job of the same name replaces it."""
        self.__dict__.setdefault('_load_jobs', {})[name] = fut

    def _load_jobs_running(self) -> list:
        """Names of the case-open background jobs still running."""
        return [n for n, f in self.__dict__.get('_load_jobs', {}).items() if not f.done()]

    def _start_case_meta_load(self):
        """Load the heavy per-case DB extras after metadata_ready — header-
        type overrides and the photo index — on the background pool, apply
        on the main thread, and repaint the current view so the late-
        arriving types/photo columns show up."""
        case_dir = self._case_dir
        if not case_dir:
            return
        self._start_header_tier_count()
        self._start_empty_folder_scan()
        rules    = self._photo_flag_rules
        zip_path = self.zip_path
        adapter  = self._adapter
        listed   = self.full_metadata
        self._case_meta_seq = getattr(self, '_case_meta_seq', 0) + 1
        my_seq = self._case_meta_seq

        def _load():
            overrides = {}
            media_exif = {}
            duplicates = {}
            possible = {}
            links = {}
            try:
                with closing(_open_cache_db(case_dir)) as db:
                    overrides = load_header_types(db)
                    media_exif = load_media_metadata(db)
                    for p_, cell in load_media_metadata_other(db).items():
                        if p_ in media_exif:
                            media_exif[p_]['_other'] = cell
                    duplicates = _without_hidden_captures(load_duplicate_files(db), listed)
                    possible = _without_hidden_captures(load_possible_duplicates(db), listed)
            except Exception:
                pass
            # artifact_attachment_links lives in caseresults.db, not
            # casecache.db (alongside the artifact_<script> report
            # tables it points into — see db_utils.py's own
            # _open_results_db) — a SEPARATE connection, not an oversight.
            try:
                with closing(_open_results_db(case_dir)) as db:
                    links = load_attachment_links(db)
            except Exception:
                pass
            tz = self._load_or_detect_timezone_settings(zip_path, adapter, case_dir)
            return (overrides, _build_photo_index(case_dir, rules), tz, media_exif,
                    (duplicates, _duplicate_groups_for(duplicates), possible), links)

        fut = _CASE_OPEN_POOL.submit(_load)
        self._track_load_job('file types and case results', fut)
        # The folder list a big tick reads (_all_folder_names), built now so
        # ticking a large branch never has to.
        # on the case-open lane, one job at a time: several busy Python
        # threads at once starved the window of Python's lock for up to
        # 8.7 s on a first open of 2.19 million entries (2026-11-21)
        self._track_load_job('folder list', _CASE_OPEN_POOL.submit(self._all_folder_names))

        def _poll():
            if my_seq != self._case_meta_seq:
                return  # a newer archive load superseded this one
            if not fut.done():
                QTimer.singleShot(30, _poll)
                return
            try:
                overrides, photos, tz, media_exif, duplicates, links = fut.result()
            except Exception:
                return
            # A real, higher-impact instance of the SAME gap
            # _on_header_types_cleared's own docstring already documents
            # (found 2026-09-19, direct user report that a decoded
            # LevelDB folder's Type column showed 'Other' for every
            # single row, not just after a manual rescan): this
            # background load reads ONLY the persisted, real-file
            # magic-byte overrides from casecache.db and then REPLACES
            # the whole _header_type_overrides object outright — wiping
            # out any LevelDB-derived per-record override
            # _rescan_decoded_leveldb_folders already populated moments
            # earlier during this same case-load sequence (it runs
            # synchronously, well before this background DB read/poll
            # ever completes). Since LevelDB records are synthetic, not
            # real archive entries, they're never in casecache.db's own
            # header_types table to begin with — so EVERY case load hit
            # this, not just an explicit rescan. Re-populating here the
            # same way the manual-rescan path already does closes it.
            self._header_type_overrides = overrides
            self._reapply_leveldb_type_overrides()
            self._photo_index = photos
            self._media_exif = media_exif
            # Grouped on the background thread (_duplicate_groups_for).
            self._duplicate_files, self._duplicate_groups, self._possible_duplicates = duplicates
            self._attachment_links = links
            gc.freeze()   # these live all session too — see on_metadata_ready
            (self._handset_zone_name, self._acquisition_zone_name,
             self._manual_zone_name,
             self._timestamp_display_mode, is_first_load, archive) = tz
            self._archive_offset_detect = archive.get('detect')
            self._archive_zone_choice = archive.get('choice') or ''
            self._refresh_timestamp_mode_indicator()
            self._refresh_header_scan_indicator()
            self._refresh_embedded_media_button()
            self._refresh_current_file_view(preserve_filter=True)
            # The User Media count (Views dropdown) was first built
            # at tree-done, BEFORE these header-type overrides existed —
            # _is_media_file counts a header-detected picture/video as
            # media, so that early count was short. Real report
            # 2026-10-17: CTF26 showed "User Media (1,294)" but clicking
            # it selected 3,913 files; reproduced exactly (0 overrides →
            # 1,294; 5,049 overrides loaded → 3,913). Recount now.
            self._refresh_view_counts()        # starts the User Media list
            # A new case: Process Case opens once the tree is in
            # (_after_case_ready). Times show in UTC; the Timestamp Display
            # dialog is no longer shown first (owner, 2026-11-21), it stays
            # in the Tools menu.
            self._new_case_first_load = is_first_load
            self._case_meta_applied = self.full_metadata

        QTimer.singleShot(10, _poll)

    def _on_system_check_ready(self, result, is_new: bool, seq: int) -> None:
        """ios_system_check's result arrived (ZipMetadataWorker). Shown at
        case open only when it found signs of jailbreaking or sideloading
        (owner, 2026-11-21), once per case (case_settings NOTICE_SETTING),
        after the tree is in (_after_case_ready; before Process Case on a
        new case). Otherwise only from Tools ▸ iOS System Check."""
        import ios_system_check
        if seq != getattr(self, '_system_check_seq', 0):
            return   # a newer archive load superseded this one
        self._ios_system_check = result
        self._system_check_act.setEnabled(result is not None)
        if result is None or not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                shown = load_case_setting(db, ios_system_check.NOTICE_SETTING, '')
        except Exception:
            shown = ''
        if shown == ios_system_check.LOGIC_VERSION:
            return
        self._system_notice_pending = ios_system_check.has_findings(result)

    def _show_system_check_dialog(self) -> None:
        """What this case does not show, and the jailbreak/sideloading check
        (ios_system_check.notice_html). Records that it was shown."""
        import ios_system_check
        result = getattr(self, '_ios_system_check', None)
        if result is None:
            QMessageBox.information(self, "iOS System Check",
                                    "No result for this case: it is not an iOS case, "
                                    "or the check has not run yet.")
            return
        self._system_notice_pending = False
        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    save_case_setting(db, ios_system_check.NOTICE_SETTING,
                                      ios_system_check.LOGIC_VERSION)
            except Exception:
                pass
        dlg = QDialog(self)
        dlg.setWindowTitle("iOS System Check")
        lay = QVBoxLayout(dlg)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setHtml(ios_system_check.notice_html(result))
        lay.addWidget(text)
        ok = QPushButton("OK")
        ok.setDefault(True)
        ok.clicked.connect(dlg.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(ok)
        lay.addLayout(row)
        dlg.resize(640, 520 if ios_system_check.has_findings(result) else 440)
        dlg.exec()

    def _recompute_meta_col_keys(self, data: dict | None = None) -> None:
        """Which _META_COL_HEADERS keys this archive's metadata carries —
        recomputed after virtual entries (embedded media, e.g. a cache
        record's "Source URL") are injected, not just at load."""
        data = self.full_metadata if data is None else data
        self._meta_col_keys = _meta_col_keys_for(data)

    def _open_log_folder(self):
        d = startup_log.active_log_dir() or startup_log.log_dir()
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def _apply_ai_pref_visibility(self):
        """Show/hide the AI feature's own two actions per the global
        preference; turning it off in Preferences also stops any running
        server.

        REAL BUG fixed 2026-10-07, found via direct report ("i can only
        see file" in the menu bar) then confirmed with an actual
        screenshot of the running app: this used to hide the entire
        Tools MENU (`self._tools_menu.menuAction().setVisible(enabled)`)
        rather than just these two actions — correct back when Tools
        held only AI-related items (see the commit that added this
        method), but silently wrong the moment Timestamp Display, and
        now Import Bookmarks, joined the same menu: with AI access off
        (the default for a fresh install — `ai_enabled` defaults to
        False), the WHOLE Tools menu vanished, hiding those two
        unrelated features along with it. Toggling the two AI actions
        directly instead keeps Tools itself always visible."""
        enabled = _load_prefs().get('ai_enabled', False)
        self._mcp_act.setVisible(enabled)
        self._mcp_copy_act.setVisible(enabled)
        if not enabled:
            self._shutdown_mcp_server("AI access turned off in Preferences")

    def _mcp_consent_dialog(self, default_backend: str,
                            default_raw_content: bool) -> tuple[str, bool] | None:
        """Per-case consent + backend choice + raw-content opt-in.  Returns
        (backend, raw_content_enabled), or None if cancelled."""
        dlg = QDialog(self)
        dlg.setWindowTitle("Enable AI Access for This Case?")
        dlg.setModal(True)
        dlg.setMinimumWidth(520)
        v = QVBoxLayout(dlg)
        text = QLabel(
            "This starts a local server (127.0.0.1 only, token-protected) "
            "giving a connected AI client <b>read-only</b> access to this "
            "case's processed data: parsed artifacts, search results, "
            "bookmarks, device info, research notes, and file metadata "
            "(paths and timestamps — never file contents).<br><br>"
            "Every access is logged to the case's run_log. The server stops "
            "when you disable it, load another archive, or close the app.")
        text.setWordWrap(True)
        v.addWidget(text)
        row = QHBoxLayout()
        row.addWidget(QLabel("Model backend for this case:"))
        combo = QComboBox()
        combo.addItem("Local model (LM Studio) — case data stays on this machine",
                      "local")
        combo.addItem("Claude (Anthropic cloud) — case data LEAVES this machine",
                      "claude")
        combo.setCurrentIndex(1 if default_backend == 'claude' else 0)
        row.addWidget(combo, 1)
        v.addLayout(row)
        cloud_note = note_label(
            "⚠ Cloud backend: anything the AI reads is transmitted to "
            "Anthropic's servers. Confirm this is permitted for this exhibit.",
            style=WARNING_STYLE)
        cloud_note.setVisible(default_backend == 'claude')
        combo.currentIndexChanged.connect(
            lambda i: cloud_note.setVisible(combo.currentData() == 'claude'))
        v.addWidget(cloud_note)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        v.addWidget(sep)
        raw_check = QCheckBox(
            "Also allow raw database content (schema + sample rows) — beyond "
            "the summary above")
        raw_check.setChecked(bool(default_raw_content))
        v.addWidget(raw_check)
        v.addWidget(note_label(
            "⚠ This is a bigger step than the read-only summary above: it "
            "lets the AI open any SQLite database anywhere in the archive "
            "(schema + up to 50 sample rows per query, read-only, never "
            "arbitrary SQL) — including undocumented app data with no "
            "parser yet. Only needed to have the AI draft a new "
            "artifact-parser script for review; leave off otherwise.",
            style=WARNING_STYLE))

        btns, _cancel_btn, _ok_btn = button_row(dlg, ok_text="Enable")
        v.addLayout(btns)
        if not dlg.exec():
            return None
        return combo.currentData(), raw_check.isChecked()

    def _toggle_mcp_server(self, checked: bool):
        """Menu handler: per-case, per-session consent gate for AI access.

        Off by default and never persisted as 'on'; only the backend choice
        (local vs claude) is remembered with the case.
        """
        if not checked:
            self._shutdown_mcp_server("disabled by user")
            return
        if not getattr(self, '_case_dir', None) or not self.folder_map:
            self._mcp_act.setChecked(False)
            QMessageBox.information(self, "AI Access",
                                    "Open and process a case first.")
            return
        # Defaults: this case's remembered choices, else the global one.
        default_backend = _load_prefs().get('ai_backend', 'local')
        default_raw_content = False
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                default_backend = load_case_setting(db, 'ai_backend',
                                                    default_backend)
                default_raw_content = load_case_setting(
                    db, 'raw_content_enabled', '0') == '1'
        except Exception:
            pass
        choice = self._mcp_consent_dialog(default_backend, default_raw_content)
        if choice is None:
            self._mcp_act.setChecked(False)
            return
        backend, raw_content_enabled = choice
        self._mcp_backend = backend
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                save_case_setting(db, 'ai_backend', backend)
                save_case_setting(db, 'raw_content_enabled',
                                  '1' if raw_content_enabled else '0')
        except Exception:
            pass
        try:
            from mcp_control import McpServerController
            from mcp_server import CaseContext
            if self._mcp_controller is None:
                self._mcp_controller = McpServerController()
            ctx = CaseContext(
                case_dir=self._case_dir,
                zip_path=self.zip_path or '',
                get_ui_metadata=lambda: self.full_metadata,
                get_folder_map=lambda: self.folder_map,
                get_folder_sizes=lambda: self._folder_sizes,
                get_guid_to_bundle=lambda: self.guid_to_bundle,
                get_header_types=lambda: self._header_type_overrides,
                adapter=getattr(self, '_adapter', None),
                raw_content_enabled=raw_content_enabled,
                read_bytes=lambda p: self._read_zip_bytes(p),
            )
            persist_dev = _load_prefs().get('ai_dev_persist_credentials', False)
            port, _token = self._mcp_controller.start(ctx, persist_dev=persist_dev)
        except ImportError:
            self._mcp_act.setChecked(False)
            QMessageBox.warning(self, "AI Access",
                                "The MCP server components (mcp/uvicorn) are "
                                "not available in this build.")
            return
        except Exception as exc:
            self._mcp_act.setChecked(False)
            QMessageBox.warning(self, "AI Access",
                                f"Could not start MCP server: {exc}")
            return
        self._mcp_copy_act.setEnabled(True)
        backend_label = ("local model" if self._mcp_backend == 'local'
                         else "Claude (cloud)")
        raw_label = " + raw DB content" if raw_content_enabled else ""
        dev_label = " [dev: persisted credentials]" if persist_dev else ""
        self.status_bar.showMessage(
            f"AI access ENABLED for {backend_label}{raw_label} — MCP server "
            f"on 127.0.0.1:{port} (read-only, all access logged){dev_label}")

    def _copy_mcp_config(self):
        """Clipboard payload matches the case's chosen backend: mcp.json for
        LM Studio, a `claude mcp add` command for Claude Code."""
        ctl = self._mcp_controller
        if ctl is None or not ctl.running:
            return
        if self._mcp_backend == 'claude':
            QApplication.clipboard().setText(
                f'claude mcp add --transport http ffs-explorer {ctl.url()} '
                f'--header "Authorization: Bearer {ctl.token}"')
            self.status_bar.showMessage(
                "Claude Code command copied — run it in a terminal, then "
                "start `claude` and use the ffs-explorer tools.")
        else:
            QApplication.clipboard().setText(ctl.config_snippet())
            self.status_bar.showMessage(
                "MCP config copied — paste into LM Studio's mcp.json "
                "(Program panel → Install → Edit mcp.json).")

    def _shutdown_mcp_server(self, reason: str = ""):
        """Stop the MCP server if running (user toggle, archive change,
        app close).  Safe to call unconditionally."""
        ctl = getattr(self, '_mcp_controller', None)
        if ctl is not None and ctl.running:
            ctl.stop()
            if reason:
                self.status_bar.showMessage(f"AI access disabled — {reason}")
        if hasattr(self, '_mcp_act'):
            self._mcp_act.setChecked(False)
            self._mcp_copy_act.setEnabled(False)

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
        """Add "🔗 Show in Artifact Report" to *menu* for every report row
        linked to any of *paths* (File Browser: the clicked file; Media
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
        if len(links) == 1:
            link = links[0]
            act = QAction(f"🔗 Show in Artifact Report ({link['label']})", menu)
            act.triggered.connect(
                partial(self._art_jump_to_report_row, link['script_name'], link['row_id']))
            menu.addAction(act)
        else:
            sub = menu.addMenu("🔗 Show in Artifact Report")
            for link in links:
                act = sub.addAction(f"{link['label']} — row {link['row_id']}")
                act.triggered.connect(
                    partial(self._art_jump_to_report_row, link['script_name'], link['row_id']))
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
        for ui_path in sorted(new_containers):
            parent_path = ui_path.rsplit('/', 1)[0] if '/' in ui_path else ''
            parent_item = self._find_tree_item(parent_path)
            if parent_item is None:
                continue
            self._insert_tree_folder_item(parent_item, ui_path, Qt.CheckState.Unchecked)
        if new_containers:
            self._rebuild_file_view_from_checked(preserve_filter=True)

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
        db_utils.py's own _open_results_db."""
        self._attachment_links = {}
        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    self._attachment_links = load_attachment_links(db)
            except Exception:
                pass
        self._refresh_current_file_view(preserve_filter=True)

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
            self._insert_tree_folder_item(parent_item, ui_path, check_state)

        if new_archives:
            self._rebuild_file_view_from_checked(preserve_filter=True)

    # Android apps' own EXTERNAL-storage per-app directory
    # (data/media/<user>/Android/data/<package>/...) — confirmed via
    # this project's own real archive as the actual location of exactly
    # the recurring-across-many-apps cache pattern this feature was built
    # for (Google Maps' own map_cache.db, bundled inside WhatsApp,
    # Telegram, Signal, ... under THIS prefix, not data/data/<package>/).
    # NOT folded into FfsAdapter.container_parents() itself (used more
    # broadly by app_intelligence.py/App Report for a different purpose)
    # — a real, deliberate scope decision to avoid risking a ripple
    # effect on that shared, more sensitive function for a need specific
    # to this one feature.
    _ANDROID_EXTERNAL_APP_RE = re.compile(r'^data/media/\d+/Android/data/([^/]+)/(.*)$')

    # Android's OTHER real OS-level multi-user directories, checked
    # 2026-09-24 against three independent real Android archives (14
    # JoshHickman, 15 CTF25 Cellebrite, 14 CTF26 Magnet) after the user
    # asked directly whether "other locations... are not consistent
    # between handset[s]" the way data/media/<user>/ is. All nine showed
    # user id "0" on all three real devices — no real evidence of a
    # different value has actually been observed in this project's own
    # test data, but Android's real multi-user mechanism (a work profile
    # or secondary user) genuinely can assign a different one, so this is
    # a real, just-not-yet-observed risk, closed here at negligible cost
    # rather than left open because it hasn't bitten anyone yet.
    _ANDROID_MULTIUSER_RE = re.compile(
        r'^(data/(?:system/users|system_ce|system_de|misc_ce|misc_de|'
        r'user|user_de)|data/misc/vold/user_keys/(?:ce|de))/\d+(/.*)?$')

    # A real GUID (36-char hyphenated hex) ANYWHERE else in a path —
    # confirmed 2026-09-24 against a real iOS archive that an app has a
    # SECOND, separate GUID-named container beyond the Data container
    # container_parents()/container_bundle_id already resolve:
    # Containers/Bundle/Application/<GUID>/<AppName>.app/... (see
    # CLAUDE.md's own "iOS app registry (LaunchServices)" entry — this
    # Bundle GUID is confirmed different per-install from the Data
    # container's own GUID, and there's no equivalent bundle-id map for
    # it built at metadata-parse time to resolve it the same clean way).
    # Wildcarding just the GUID segment (not resolving it to a bundle id)
    # still generalizes usefully in practice: everything AROUND it,
    # including the real app-identifying "<AppName>.app" folder name
    # (Signal.app, Telegram.app, ...), stays literal.
    _GUID_ANYWHERE_RE = re.compile(
        r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}')

    def _app_scoped_skip_entry(self, ui_path: str) -> str:
        """The skip-list entry to add for *ui_path*, in priority order:
        (1) Android external-storage per-app dir → package/relative;
        (2) a FfsAdapter.container_parents()-recognized app container
        (Android internal storage, every iOS container shape
        container_bundle_id can resolve) → bundle-or-package-id/relative;
        (3) a real Android OS-level multi-user directory → the same path
        with the per-user numeric id wildcarded; (4) any OTHER real GUID
        segment found anywhere in the path → the same path with just that
        segment wildcarded; (5) otherwise, the full literal path, for a
        genuinely stable system path with no known-variable segment at
        all. Added 2026-09-24, direct follow-up concern: "there should
        not be a risk of a user accidentally doing a db that for one app
        is irrelevant but for another has useful stuff" (tiers 1-2), then
        "is this true for other location[s]... on both android and ios?"
        (tiers 3-4, after checking real data rather than assuming either
        way — see this method's own tier comments above for what was
        actually confirmed on real archives)."""
        m = self._ANDROID_EXTERNAL_APP_RE.match(ui_path)
        if m:
            return f"{m.group(1)}/{m.group(2)}"
        for parent in self._adapter.container_parents(self.folder_map):
            prefix = parent + '/'
            if ui_path.startswith(prefix):
                rest = ui_path[len(prefix):]
                child_name, _, relative = rest.partition('/')
                bundle_id = self._adapter.container_bundle_id(
                    f'{parent}/{child_name}', self.guid_to_bundle)
                if bundle_id and relative:
                    return f"{bundle_id}/{relative}"
                break
        m = self._ANDROID_MULTIUSER_RE.match(ui_path)
        if m:
            return f"{m.group(1)}/*{m.group(2) or ''}"
        g = self._GUID_ANYWHERE_RE.search(ui_path)
        if g:
            return ui_path[:g.start()] + '*' + ui_path[g.end():]
        return ui_path

    def _toggle_embedded_media_skip_list(self, ui_path: str, was_on_list: bool) -> None:
        """Right-click "Add to"/"Remove from Embedded-Media Skip List" —
        added 2026-09-24, the natural workflow this feature was actually
        built for: an examiner reviewing a big database decides right
        there that it's not worth ever scanning again, rather than
        having to open the Process Case dialog and type the filename in
        by hand. Adds via _app_scoped_skip_entry — app-scoped whenever
        possible, a bare basename only for a file outside any app
        container — rather than always adding a bare, unscoped filename;
        a deliberately BROADER entry (matching a filename across every
        app, e.g. a bundled third-party SDK cache confirmed identical
        everywhere it appears) is still possible, just only via the
        "View/Edit List…" dialog's own "Add…" button, where typing a
        bare filename is a conscious choice rather than this action's
        own default. Removing targets every entry that currently matches
        this file (embedded_media_skip_list.find_matching_entries), not
        a single guessed one, since a scoped entry added here and a
        broader one added separately via the dialog could both apply to
        the same file. Shows the ACTUAL entry text added/removed in the
        status bar, not just the bare filename, so the examiner can see
        exactly what scope was applied. Reads/writes whichever platform's
        own store applies to the currently open archive
        (_skip_list_platform) — never the other platform's list."""
        platform = self._skip_list_platform()
        if was_on_list:
            entries = embedded_media_skip_list.find_matching_entries(
                self._adapter.canonical_app_path(
                    ui_path, self.guid_to_bundle, self.folder_map),
                platform=platform)
            for entry in entries:
                embedded_media_skip_list.remove_entry(entry, platform)
            self.status_bar.showMessage(
                f"Removed from embedded-media skip list: {', '.join(entries)}", 6000)
        else:
            entry = self._app_scoped_skip_entry(ui_path)
            reason = _ask_skip_reason(self, entry)
            if reason is None:
                return
            embedded_media_skip_list.add_entry(entry, platform, *reason)
            self.status_bar.showMessage(
                f"Added to embedded-media skip list: {entry}", 6000)

    def _canonical_user_media_entry(self, ui_path: str) -> str:
        """Canonicalize *ui_path* (GUID → bundle id, see FfsAdapter.
        canonical_app_path()) before it's stored in or compared against
        user_media_ignore_list.py's own GLOBAL, cross-case list — added
        2026-10-10, direct correction: a raw per-install GUID stored
        there would only ever match the one case it was added from."""
        return self._adapter.canonical_app_path(
            ui_path, self.guid_to_bundle, self.folder_map)

    def _add_to_user_media_ignore_list(self, paths: list) -> None:
        """Right-click "Add to User Media Ignore List" — added
        2026-09-27. Only ever reachable from the menu when Preferences'
        own "Allow adding..." checkbox is on (see show_table_context_
        menu), but re-checked here too, defensively, since this is a
        real exclusion with real evidentiary risk if it were ever
        triggered some other way."""
        if not _load_prefs().get('user_media_ignore_editable', False):
            return
        canonical_paths = [self._canonical_user_media_entry(p) for p in paths]
        user_media_ignore_list.add_entries(canonical_paths)
        n = len(paths)
        self.status_bar.showMessage(
            f"Added {n:,} item{'s' if n != 1 else ''} to the User Media "
            "ignore list", 6000)

    def _remove_from_user_media_ignore_list(self, paths: list) -> None:
        """Right-click "Remove from User Media Ignore List" — always
        available regardless of the "Allow adding..." preference, since
        undoing an existing exclusion carries none of the risk adding a
        new one does (see user_media_ignore_list.py's own docstring)."""
        for p in paths:
            user_media_ignore_list.remove_entry(self._canonical_user_media_entry(p))
        n = len(paths)
        self.status_bar.showMessage(
            f"Removed {n:,} item{'s' if n != 1 else ''} from the User "
            "Media ignore list", 6000)

    def _search_embedded_media_for_file(self, ui_path: str) -> None:
        """Manual, single-file "Search for Embedded Media" context-menu
        action — see SingleFileEmbeddedMediaWorker/Dialog's own
        docstrings for the full design. Non-modal (.show(), not .exec())
        so the examiner can keep browsing while it runs, same
        "don't block the GUI thread" reasoning every other worker in
        this file already follows — the dialog's own closeEvent/reject
        guard stop it being closed out from under a still-running
        worker."""
        if not self.zip_path or not self._case_dir:
            return
        dlg = SingleFileEmbeddedMediaDialog(ui_path, parent=self)
        # "Scan Anyway" (processing_registry check-first, 2026-09-23):
        # wired once, here, at dialog creation — restarts the same
        # search on the same dialog with force_rescan=True, rather than
        # popping a second window.
        dlg.scan_anyway_requested.connect(
            partial(self._run_single_file_embedded_media_search, dlg,
                    ui_path, True))
        self._run_single_file_embedded_media_search(dlg, ui_path, False)
        dlg.show()

    def _run_single_file_embedded_media_search(self, dlg: 'SingleFileEmbeddedMediaDialog',
                                               ui_path: str, force_rescan: bool) -> None:
        worker = SingleFileEmbeddedMediaWorker(
            self.zip_path, self._case_dir, ui_path, self._adapter,
            force_rescan=force_rescan)
        dlg._worker = worker
        self._single_file_embedded_worker = worker

        worker.unsupported.connect(dlg.show_unsupported)
        worker.already_processed.connect(dlg.show_already_processed)
        worker.started_scan.connect(dlg.show_scanning)
        worker.finished_scan.connect(
            partial(self._on_single_file_embedded_media_finished, dlg))

        worker.start()

    def _on_single_file_embedded_media_finished(self, dlg: 'SingleFileEmbeddedMediaDialog',
                                                 summary: dict) -> None:
        dlg.show_result(summary)
        if summary.get('total_hits', 0) > 0:
            # Reuses the exact same injection + tree-update logic the
            # bulk ProcessDialog scan already triggers on its own
            # completion — a single-file hit needs the identical
            # treatment (container becomes a real folder, "Embedded
            # Media" button count refreshed), just reached from a
            # different trigger.
            self._on_embedded_media_scan_injected()

    def _extract_from_context_menu(self, ui_path: str) -> None:
        """Extract a single archive right-click entry without opening ProcessDialog."""
        if not self.zip_path or not self._case_dir:
            return
        self.status_bar.showMessage(f"Extracting {os.path.basename(ui_path)}…")
        worker = NestedArchiveWorker(
            self.zip_path,
            self._case_dir,
            [ui_path],
            self.full_metadata,
            self._adapter,
            self._local_extra_delta,
        )
        # partial binds ui_path; the signal appends (ok, err, newly extracted).
        worker.finished.connect(partial(self._on_context_extract_done, ui_path))
        self._context_extract_worker = worker
        worker.start()

    def _on_context_extract_done(self, ui_path: str, ok: int, err: int, _new: int = 0) -> None:
        if ok > 0:
            saved_checked = set(self._checked_folders)
            parent_path = ui_path.rsplit('/', 1)[0] if '/' in ui_path else ''

            self._inject_nested_archives()

            # Collect siblings already in the tree before inserting the new zip.
            parent_item = self._find_tree_item(parent_path)
            sibling_paths: list[str] = []
            zip_item = None
            if parent_item is not None and not self._item_has_placeholder(parent_item):
                for row in range(parent_item.rowCount()):
                    child = parent_item.child(row)
                    cp = child.data(Qt.ItemDataRole.UserRole)
                    if cp and cp != _TREE_PLACEHOLDER:
                        sibling_paths.append(cp)
                zip_item = self._insert_tree_folder_item(
                    parent_item, ui_path, Qt.CheckState.Unchecked)

            # Auto-tick the zip only when every sibling was already ticked —
            # so it joins the background aggregate list without extra user action.
            if sibling_paths and all(s in saved_checked for s in sibling_paths):
                self._checked_folders.add(ui_path)
                if zip_item is not None:
                    self._tree_populating = True
                    try:
                        zip_item.setCheckState(Qt.CheckState.Checked)
                    finally:
                        self._tree_populating = False

            # Always navigate into the archive so its contents are shown immediately.
            self.navigate_tree_to_path(ui_path)

            self.status_bar.showMessage(
                f"Extracted: {os.path.basename(ui_path)}", 5000)
        else:
            self.status_bar.showMessage(
                f"Extraction failed ({err} error(s)): {os.path.basename(ui_path)}", 5000)

    def _scan_selected_headers(self, ui_paths: list, primary_path: str | None = None):
        if not self.zip_path or not ui_paths:
            return
        n = len(ui_paths)
        self.status_bar.showMessage(f"Scanning {n} file header(s)…")
        self._single_scan_paths        = ui_paths
        self._single_scan_primary_path = primary_path
        self._single_scan_run_id: int | None = None
        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    self._single_scan_run_id = start_run_log(
                        db, 'header_scan_single',
                        total=n,
                        notes='\n'.join(ui_paths),
                    )
            except Exception:
                pass
        self._single_scan_worker = SingleFileScanWorker(
            self.zip_path, ui_paths, self._adapter,
            self._local_extra_delta, case_dir=self._case_dir,
        )
        self._single_scan_worker.done.connect(self._on_single_scan_done)
        self._single_scan_worker.start()

    def _on_single_scan_done(self, results: dict):
        n_total   = len(self._single_scan_paths)
        n_updated = len(results)
        if self._case_dir and self._single_scan_run_id is not None:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    complete_run_log(db, self._single_scan_run_id,
                                     processed=n_total, output_rows=n_updated)
            except Exception:
                pass
        primary = getattr(self, '_single_scan_primary_path', None)

        def refresh():
            self._refresh_current_file_view(preserve_filter=True, select_path=primary)
            if results:
                self._refresh_view_counts()   # the User Media count depends on these types
            self.status_bar.showMessage(
                f"Header scan: {n_updated} of {n_total} file(s) identified"
            )
        # saved by the worker (_save_header_types_now); merged, then shown
        self._apply_header_types(results, then=refresh)

    def _refresh_folder_view(self, preserve_filter: bool = False, select_path: str | None = None):
        """Rebuild the file model for the currently displayed folder.

        Pass preserve_filter=True when refreshing in-place (e.g. after a
        header scan) so the user's active filter and scroll position are kept.
        Pass select_path to scroll to and re-select a specific row after refresh.
        """
        self._bm_hide_summary()
        if not self._view_path and self._view_path != "":
            return
        folder_path = self._view_path
        self._view_folder_recursive = False
        children = self.folder_map.get(folder_path, [])
        if self._should_apply_selected_only_filter():
            # Folders always stay (they're navigation, not content to
            # hide) — only FILES are filtered down to the ones actually
            # part of the current selection.
            children = [p for p in children
                       if p in self.folder_map or self._path_currently_selected(p)]
        has_bundles = any(p.split('/')[-1] in self.guid_to_bundle for p in children)
        has_photos = bool(self._photo_index) and any(
            (k := self._photo_key(p)) and k in self._photo_index
            for p in children)
        has_exif = bool(self._media_exif)
        has_links = bool(self._attachment_links)
        has_inode = self._inode_col_available()
        has_link_count = self._has_link_count_data
        has_dup = bool(self._duplicate_files or getattr(self, '_possible_duplicates', None))
        headers = (self.file_headers + (['UUID'] if has_bundles else [])
                   + (_PHOTO_HEADERS if has_photos else [])
                   + (_EXIF_HEADERS if has_exif else [])
                   + ([_LINKED_REPORT_HEADER] if has_links else [])
                   + ([_INODE_HEADER] if has_inode else [])
                   + ([_LINK_COUNT_HEADER] if has_link_count else [])
                   + [_META_COL_HEADERS[k] for k in self._meta_col_keys]
                   + ([_DUPLICATE_COUNT_HEADER, _MD5_HEADER] if has_dup else []))
        new_model = FileTableModel(headers)
        # _update_filter_columns resets the type selection — save the filter
        # bar state around it when the filter must survive the refresh.
        if preserve_filter:
            _type_sel    = self._type_filter_selected
            _type_label  = self.filter_type_btn.text()
            _scroll_val  = self.file_view.verticalScrollBar().value()
        self._update_filter_columns(headers)

        if preserve_filter:
            self._type_filter_selected = _type_sel
            self.filter_type_btn.setText(_type_label)
        else:
            self.filter_input.clear()
            self.proxy_model.set_filter("", -1)

        batch = []
        disp_parent = self._display_path(folder_path)
        for path in sorted(children):
            row = self._build_entry_row(path, has_bundles, display_parent=disp_parent,
                                        photo_cols=has_photos, exif_cols=has_exif, link_cols=has_links,
                                        inode_cols=has_inode, link_count_cols=has_link_count,
                                        dup_cols=has_dup, hash_keys=self._meta_col_keys)
            if row is not None:
                batch.append(row)
        new_model.append_rows_batch(batch)
        self._set_file_model(new_model)

        # Compute against the new model so column indexes line up. A
        # preset (self._active_preset_name) takes priority and is
        # reapplied on EVERY rebuild regardless of preserve_filter — see
        # _apply_active_filter's own docstring — so this folder-navigate
        # path is where a preset survives "pick Graphics, then click
        # through folders" even though preserve_filter defaults False
        # here (plain navigation has never kept the old plain-filter-bar
        # state, by design; a preset deliberately does).
        _filter_args = self._current_filter_args() if preserve_filter else None
        if select_path and (self._active_preset_name or
                            (_filter_args is not None and self._filter_is_active(_filter_args))):
            def _on_filter_done_select(*_):
                new_model.filter_done.disconnect(_on_filter_done_select)
                self._select_file_by_path(select_path)
            new_model.filter_done.connect(_on_filter_done_select)
        if not self._apply_active_filter(_filter_args):
            if preserve_filter:
                self.file_view.verticalScrollBar().setValue(_scroll_val)
            if select_path:
                self._select_file_by_path(select_path)

        # Resize columns but preserve the splitter position
        splitter_sizes = self.splitter.sizes()
        self._set_file_column_widths()
        self.splitter.setSizes(splitter_sizes)
        self._refresh_table_status()

    # Column widths of the File Browser, in pixels; any other column is as
    # wide as its heading, at least _COL_WIDTH_OTHER.
    _COL_WIDTHS = {'Name': 280, 'Created': 170, 'Changed': 170, 'Modified': 170,
                   'Accessed': 170, 'Type': 110, 'Size (Bytes)': 100, 'Files': 70,
                   'App': 200, 'Path': 480, 'UUID': 270, 'MD5': 250,
                   'Taken': 170, 'Taken (EXIF)': 170, 'Other Metadata (EXIF)': 260}
    _COL_WIDTH_OTHER = 120

    def _set_file_column_widths(self) -> None:
        """Every column at the width the examiner last dragged it to, else
        its default (owner, 2026-12-03). Sizing to contents read 250 rows
        per column through Qt, each cell waiting for Python's lock beside
        busy threads: 65 ms idle, 4 s beside three, 31 s on Windows during
        Process Case (B-94); it also undid a dragged width on every load.
        Double-clicking a heading's edge still fits that column."""
        view, fm = self.file_view, self.file_view.fontMetrics()
        self._setting_col_widths = True
        try:
            for i, name in enumerate(self.file_model._headers):
                width = (self._dragged_col_widths.get(name) or self._COL_WIDTHS.get(name)
                         or max(self._COL_WIDTH_OTHER, fm.horizontalAdvance(name) + 32))
                view.setColumnWidth(i + 1, width)      # a hidden one keeps it for later
        finally:
            self._setting_col_widths = False

    def _on_file_column_resized(self, col: int, old: int, new: int) -> None:
        # 0 on either side: a column hidden or shown, not dragged
        if old and new and col and not self._setting_col_widths:
            headers = self.file_model._headers
            if col <= len(headers):
                self._dragged_col_widths[headers[col - 1]] = new

    def _refresh_folder_view_recursive(self, preserve_filter: bool = False,
                                       select_path: str | None = None) -> None:
        """Like _refresh_folder_view, but populates the table with every
        FILE recursively under self._view_path (that folder plus every
        subfolder's own files), not just its direct children — used by
        on_folder_selected when navigating within the "Selected Only"
        tree with the "Recursive" checkbox checked (the default; added
        2026-10-03, direct request). The same LazySelectionModel as
        _rebuild_file_view_from_checked: the whole list at once, rows built
        as they are drawn. It used to add rows in batches and redraw the
        table after each: beside busy background threads 10,000 files took
        20 s with 4 s freezes (B-97).

        self._view_path keeps pointing at the one real folder being
        shown (unlike the checked-folders aggregate, which clears it) —
        a per-folder saved column layout and "Save for this folder" both
        still apply normally (see _current_folder_config/
        _show_columns_dialog, neither gated on this method at all, only
        on self._view_is_recursive, which this never touches). Only
        self._view_folder_recursive distinguishes this from a direct
        listing, for the few callers (see _refresh_current_file_view)
        that need to re-render in place after something else changes
        (a header scan, the photo index finishing) without losing the
        recursive scope."""
        self._bm_hide_summary()
        if not self._view_path and self._view_path != "":
            return
        folder_path = self._view_path
        self._view_folder_recursive = True

        files = sorted(self._collect_files_recursive(folder_path))
        if self._should_apply_selected_only_filter():
            # a file's ticked ancestors are its folder's: asked once per
            # folder, not per file (1-4 s on the window thread, B-97)
            chosen, under = self._checked_files, {}
            kept = []
            for p in files:
                folder = p.rsplit('/', 1)[0] if '/' in p else ''
                ok = under.get(folder)
                if ok is None:
                    ok = under[folder] = (self._ancestor_checked_state(p)
                                          == Qt.CheckState.Checked)
                if ok or p in chosen or p in self._checked_folders:
                    kept.append(p)
            files = kept
        has_bundles = any(p.split('/')[-1] in self.guid_to_bundle for p in files)
        has_photos = bool(self._photo_index) and any(
            (k := self._photo_key(p)) and k in self._photo_index
            for p in files)
        has_exif = bool(self._media_exif)
        has_links = bool(self._attachment_links)
        has_inode = self._inode_col_available()
        has_link_count = self._has_link_count_data
        has_dup = bool(self._duplicate_files or getattr(self, '_possible_duplicates', None))
        headers = (self.file_headers + (['UUID'] if has_bundles else [])
                   + (_PHOTO_HEADERS if has_photos else [])
                   + (_EXIF_HEADERS if has_exif else [])
                   + ([_LINKED_REPORT_HEADER] if has_links else [])
                   + ([_INODE_HEADER] if has_inode else [])
                   + ([_LINK_COUNT_HEADER] if has_link_count else [])
                   + [_META_COL_HEADERS[k] for k in self._meta_col_keys]
                   + ([_DUPLICATE_COUNT_HEADER, _MD5_HEADER] if has_dup else []))
        new_model = self._new_lazy_model(headers, lambda path: self._build_entry_row(
            path, has_bundles, photo_cols=has_photos, exif_cols=has_exif,
            link_cols=has_links, inode_cols=has_inode, link_count_cols=has_link_count,
            dup_cols=has_dup, hash_keys=self._meta_col_keys))

        if preserve_filter:
            _type_sel   = self._type_filter_selected
            _type_label = self.filter_type_btn.text()
            _scroll_val = self.file_view.verticalScrollBar().value()
        self._update_filter_columns(headers)
        if preserve_filter:
            self._type_filter_selected = _type_sel
            self.filter_type_btn.setText(_type_label)
        else:
            self.filter_input.clear()
            self.proxy_model.set_filter("", -1)

        self._set_file_model(new_model)

        _filter_args = self._current_filter_args() if preserve_filter else None

        # less what _build_entry_row hides (as _selection_paths does)
        empty = self._empty_folder_entries
        if empty is None:
            files = [p for p in files if not self._classify_entry(
                p, p.rsplit('/', 1)[-1], False,
                size_hint=self.full_metadata.get(p, {}).get('size', 0))[2]]
        elif self._hide_empty_folders:
            files = [p for p in files
                     if p not in empty or p in self._nested_virtual_paths]
        new_model.set_paths(files, complete=True)
        splitter_sizes = self.splitter.sizes()
        self._set_file_column_widths()
        self.splitter.setSizes(splitter_sizes)
        if select_path and (self._active_preset_name or
                            (_filter_args is not None and self._filter_is_active(_filter_args))):
            def _on_filter_done_select(*_):
                new_model.filter_done.disconnect(_on_filter_done_select)
                self._select_file_by_path(select_path)
            new_model.filter_done.connect(_on_filter_done_select)
        if not self._apply_active_filter(_filter_args):
            if preserve_filter:
                self.file_view.verticalScrollBar().setValue(_scroll_val)
            if select_path:
                self._select_file_by_path(select_path)
        self._apply_column_visibility()
        self._refresh_table_status()
        self.status_bar.showMessage(f"{len(files):,} files")
        # The Media tab, if it is on screen, shows this folder: always, as
        # this is only reached by opening a folder (or drawing it again),
        # so it leaves the Embedded Media / User Media views.
        if self.center_tabs.currentIndex() == 1:
            self._media_showing_embedded = self._media_showing_user_only = False
            if self._file_browser_settling():
                self._media_show_waiting()
            else:
                self._load_media_from_file_model()

    def _refresh_current_file_view(self, preserve_filter: bool = False,
                                   select_path: str | None = None) -> None:
        """Re-renders whatever the File Browser is currently showing —
        the checked-folders aggregate, a recursively-viewed single
        folder, or an ordinary single-folder direct listing — picking
        the right one of the three refresh methods rather than every
        caller re-deriving which applies. Added 2026-10-03 alongside the
        "Selected Only" tree's own recursive-by-default view; replaces
        several call sites that previously only ever distinguished the
        first and last of these three (a plain `if self._view_is_
        recursive: ... else: _refresh_folder_view(...)`), which would
        have silently shown the checked-folders aggregate's refresh
        method correctly but had no third branch for this one."""
        if self._view_is_recursive:
            self._rebuild_file_view_from_checked(
                preserve_filter=preserve_filter, select_path=select_path)
        elif self._view_folder_recursive and self._view_path:
            self._refresh_folder_view_recursive(
                preserve_filter=preserve_filter, select_path=select_path)
        else:
            self._refresh_folder_view(
                preserve_filter=preserve_filter, select_path=select_path)

    def _tick_single_path(self, target_path):
        """Navigate to target_path in the tree, loading lazily, and
        visually sync its checkbox to its CURRENT authoritative state
        (_tree_check_state_for — Checked/PartiallyChecked/Unchecked, not
        hardcoded Checked, since 2026-10-02's folder-tick cycle can
        leave a path half-ticked after this runs)."""
        invisible_root = self.tree_model.invisibleRootItem()
        if invisible_root.rowCount() == 0:
            return
        current = invisible_root.child(0)  # "/ [Full Filesystem]"
        self._ensure_children_loaded(current)
        parts = [p for p in target_path.split('/') if p]
        for part in parts:
            found = False
            for row in range(current.rowCount()):
                child = current.child(row)
                child_path = child.data(Qt.ItemDataRole.UserRole)
                if child_path is not None and child_path.split('/')[-1] == part:
                    self._ensure_children_loaded(child)
                    current = child
                    found = True
                    break
            if not found:
                return
        if current.isCheckable():
            current.setCheckState(self._tree_check_state_for(target_path))

    def reload_tree_entirely(self):
        if not self.folder_map:
            # Nothing to populate — don't leave the load bar spinning forever.
            self._tree_done = True
            self._maybe_hide_load_progress()
            return
        self._reset_tree_model()
        self.tree_view.setModel(self.tree_model)
        self.tree_view.selectionModel().currentChanged.connect(self._on_tree_current_changed)
        self._tree_populating = True
        root_item = QStandardItem("/ [Full Filesystem]")
        root_item.setData("", Qt.ItemDataRole.UserRole)
        root_item.setEditable(False)
        root_item.setFont(QFont("Arial", weight=QFont.Weight.Bold))
        root_item.setCheckable(True)
        root_item.setCheckState(self._tree_check_state_for(""))
        self.tree_model.invisibleRootItem().appendRow(root_item)
        self._fs_root_item = root_item

        # "Selected Only" — a SECOND, always-present top-level root next
        # to "/ [Full Filesystem]", holding just the checked/bookmarked
        # folder(s) — added 2026-09-26, replacing an earlier same-day
        # design that filtered/rebuilt the real tree itself on every
        # toggle, per direct follow-up: "there is a pregnant pause as the
        # filter happens[;] can we instead have two list[s] and as the
        # files are s[e]lected they are added to the other list and
        # therefore it is just a qu[i]ck switch? ... a common root and
        # when the file[s] are s[e]lected... they are copied there and...
        # [switching] is [just] hiding and showing that branch of the
        # tree." Built directly from self._selected_only_scope's own path
        # COMPONENTS (_rebuild_selected_only_children) rather than by
        # enumerating and rejecting every sibling at each ancestor level
        # the way filtering the generic population loop used to — cheap
        # regardless of archive size. Switching between the two is a
        # plain QTreeView.setRowHidden flip (_apply_selected_only_visibility)
        # — instant, never a rebuild of either tree.
        self._selected_root_item = QStandardItem("Selected Only")
        self._selected_root_item.setData(_SELECTED_ROOT_MARKER, Qt.ItemDataRole.UserRole)
        self._selected_root_item.setEditable(False)
        self._selected_root_item.setFont(QFont("Arial", weight=QFont.Weight.Bold))
        self._selected_root_item.setFlags(
            self._selected_root_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        self.tree_model.invisibleRootItem().appendRow(self._selected_root_item)
        # "Recursive" checkbox, embedded directly on this row — moved here
        # 2026-10-03 from a separate toolbar checkbox, direct follow-up
        # ("i want the recursive check box to be on the root selected
        # only item... it would look nicer"). A real QCheckBox via
        # setIndexWidget, not the item's own (unused) checkbox machinery
        # — that machinery already means something very different for an
        # ordinary folder item (the 2/3-click tick cycle), and this root
        # is deliberately kept non-checkable to stay out of that system
        # entirely. The widget covers the whole cell, so it carries its
        # own "Selected Only" label (matching the item's own text/font)
        # rather than leaving the underlying item's text to show through.
        # Rebuilt fresh on every full tree reload (this method), same
        # lifecycle as the root item itself; _rebuild_selected_only_
        # children only touches this item's CHILDREN, never this row, so
        # the widget survives every scope change untouched in between.
        #
        # Both the label AND the checkbox need an explicit Fixed size
        # policy, with addStretch() moved to AFTER them (not between) —
        # found by direct visual inspection (two real screenshots), not
        # assumed correct from the geometry alone. setIndexWidget always
        # stretches the container to fill the ENTIRE cell rect, which for
        # this tree's own column can be far wider than the actually-
        # visible left panel (column 0 is kept at least viewport-width
        # wide even when most of that width is blank, to support
        # deep-nesting horizontal scroll — see _update_tree_column). A
        # trailing addStretch() alone wasn't enough: with no stretch
        # AFTER it, QCheckBox's own default size policy let Qt expand
        # ITS width to absorb the leftover space (88px -> 482px) instead
        # of leaving it blank, pushing the box's own glyph far to the
        # right of its label — invisible without horizontal scrolling,
        # same end symptom as the original addStretch()-before-it
        # attempt (which instead pushed the whole checkbox, correctly
        # sized, off to the column's far edge). Pinning both widgets
        # Fixed and only then consuming the real leftover space with a
        # trailing stretch keeps everything snug, immediately after the
        # label, regardless of how wide the underlying column is.
        _sel_row = QWidget()
        _sel_layout = QHBoxLayout(_sel_row)
        _sel_layout.setContentsMargins(4, 1, 4, 1)
        _sel_layout.setSpacing(8)
        _sel_label = QLabel("Selected Only")
        _sel_label.setFont(QFont("Arial", weight=QFont.Weight.Bold))
        _sel_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        _sel_layout.addWidget(_sel_label)
        self._selected_only_recursive_chk = QCheckBox("Recursive")
        self._selected_only_recursive_chk.setChecked(True)
        self._selected_only_recursive_chk.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._selected_only_recursive_chk.setToolTip(
            "When checked (the default), clicking a folder in this tree "
            "shows every file in that folder and all of its subfolders. "
            "Unchecked shows only that folder's own direct files, same "
            "as the full-filesystem tree always does.")
        self._selected_only_recursive_chk.toggled.connect(
            self._on_selected_only_recursive_toggled)
        _sel_layout.addWidget(self._selected_only_recursive_chk)
        # "Only Show Selected" — added 2026-10-08, direct request: a
        # folder opened via this tree can hold many files besides the
        # ones actually bookmarked/ticked (e.g. a photos folder with a
        # handful of bookmarked images among hundreds of others),
        # making the bookmarked ones hard to spot. Unchecked by default
        # (unchanged "show everything in this folder" behavior) — see
        # _show_bookmark_group/_show_view_files for where the
        # default is forced differently per entry point (a view
        # defaults to checked, since its whole point is showing only
        # the relevant media, not everything in whatever folder it
        # happens to sit in).
        self._selected_only_filter_chk = QCheckBox("Only Show Selected")
        self._selected_only_filter_chk.setChecked(False)
        self._selected_only_filter_chk.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._selected_only_filter_chk.setToolTip(
            "When checked, a folder opened in this tree shows only the "
            "files that are actually part of the current selection "
            "(ticked, or bookmarked in this group), hiding everything "
            "else in that folder. Unchecked (the default) shows every "
            "file in the folder, same as before this existed.")
        self._selected_only_filter_chk.toggled.connect(
            self._on_selected_only_filter_toggled)
        _sel_layout.addWidget(self._selected_only_filter_chk)
        _sel_layout.addStretch()
        self.tree_view.setIndexWidget(
            self.tree_model.indexFromItem(self._selected_root_item), _sel_row)
        self._rebuild_selected_only_children()
        self._apply_selected_only_visibility()

        self._populate_tree_children_batched(root_item, "", on_done=lambda: self._on_tree_loaded(root_item))

    def _on_load_worker_finished(self):
        """The metadata worker thread has fully exited (including any header
        scan that ran after metadata_ready).  Hide the load bar only if the
        tree has also finished — whichever completes last."""
        self._worker_done = True
        gc.enable()   # normally already on again (on_metadata_ready)
        if not getattr(self, '_metadata_ready_fired', False):
            # metadata_ready never fired for this load (the worker hit an
            # exception before emitting it — see ZipMetadataWorker.run's
            # except clause) — there is no tree population to wait for, so
            # don't leave the bar spinning on a load that already failed.
            self._tree_done = True
        self._maybe_hide_load_progress()

    def _maybe_hide_load_progress(self):
        """Hide the indeterminate load bar once both the tree population and the
        worker thread are done, so it keeps animating while either is still
        working."""
        if getattr(self, '_tree_done', False) and getattr(self, '_worker_done', False):
            self._case_open_end(opened=getattr(self, '_metadata_ready_fired', False))

    def _on_tree_loaded(self, root_item):
        self.tree_view.expand(self.tree_model.indexFromItem(root_item))
        self.tree_view.horizontalScrollBar().setValue(0)
        self._tree_populating = False
        if hasattr(self, '_adapter'):
            fmt_label = "GrayKey" if self._adapter.format == FfsAdapter.FORMAT_GRAYKEY else "Cellebrite"
            self.tree_model.setHorizontalHeaderLabels([f"Folder Structure — {fmt_label}"])
        self._tree_done = True
        self._maybe_hide_load_progress()
        elapsed = time.monotonic() - getattr(self, '_load_start', time.monotonic())
        self._case_open_tree_s = elapsed
        self.status_bar.showMessage(
            f"Loaded: {os.path.basename(self.zip_path)}  —  {elapsed:.1f}s")
        if hasattr(self, '_adapter') and self._adapter.format == FfsAdapter.FORMAT_GRAYKEY:
            QTimer.singleShot(0, self._expand_to_private_var)
        QTimer.singleShot(0, self._fit_splitter_to_tree)
        QTimer.singleShot(0, self._refresh_bookmark_panel)

    def _populate_tree_children_batched(self, parent_item, parent_path,
                                        on_done=None, synchronous=False):
        """Add immediate folder children of parent_path to parent_item.

        The only up-front work is a plain string sort — all filtering happens
        inside the frame-budgeted loop (the empty-folder check resolves each
        entry, which is too slow to run for 50k children before the first
        frame).  Batches abort if the tree model is replaced (_tree_gen), and
        a synchronous drain is registered in _tree_pending_jobs so
        _ensure_children_loaded callers can finish an in-flight population
        on demand.  With synchronous=True the whole population runs before
        returning."""
        children = sorted(self.folder_map.get(parent_path, []))
        state = {'idx': 0, 'done': False}
        my_gen = self._tree_gen

        def _step(deadline):
            """Add children until done (returns True) or deadline hit.

            Guards against a real, confirmed reentrancy crash (found
            2026-10-01 while testing the selection/checkbox system):
            Qt can synchronously re-enter the event queue from inside an
            unrelated widget-geometry read (e.g. QWidget.height() forcing
            a pending layout flush) and fire this job's own queued
            QTimer.singleShot(0, _batch) callback from a nested call —
            by which point a LATER tick's own tree rebuild may have
            already deleted parent_item. my_gen != self._tree_gen catches
            a full tree reset, but not every item deletion goes through
            that counter (e.g. a tri-state refresh replacing a branch).
            Same defensive shape as SqlHitInterpretWorker's own
            try/except RuntimeError backstop for the identical stale-C++-
            object failure mode — bail out quietly rather than crash."""
            while state['idx'] < len(children):
                p = children[state['idx']]
                state['idx'] += 1
                in_fm = p in self.folder_map
                is_empty_dir = not in_fm and self._is_empty_folder_entry(p)
                if not in_fm and not is_empty_dir:
                    continue  # genuine file — not a directory
                if in_fm and self._should_hide_folder(p):
                    continue
                if is_empty_dir and self._hide_empty_folders:
                    continue
                item = QStandardItem(self._tree_label(p))
                item.setData(p, Qt.ItemDataRole.UserRole)
                item.setEditable(False)
                item.setCheckable(True)
                item.setCheckState(self._tree_check_state_for(p))
                self._research_tree_style(item, p)
                try:
                    parent_item.appendRow(item)
                    if self.folder_map.get(p):
                        placeholder = QStandardItem()
                        placeholder.setData(_TREE_PLACEHOLDER, Qt.ItemDataRole.UserRole)
                        placeholder.setEditable(False)
                        item.appendRow(placeholder)
                except RuntimeError:
                    # parent_item's own underlying C++ object was deleted
                    # out from under this job by a later tree rebuild —
                    # see this function's own docstring. Nothing left to
                    # populate; stop this job for good rather than retry
                    # a target that no longer exists.
                    state['idx'] = len(children)
                    return True
                if deadline is not None and time.monotonic() >= deadline:
                    return False
            return True

        def _finish():
            if state['done']:
                return
            state['done'] = True
            self._tree_pending_jobs.pop(parent_path, None)
            if on_done:
                on_done()

        def _drain():
            if state['done'] or my_gen != self._tree_gen:
                return
            if _step(None):
                _finish()

        def _batch():
            if state['done'] or my_gen != self._tree_gen:
                return
            if _step(time.monotonic() + FRAME_BUDGET_SECS):
                _finish()
            else:
                QTimer.singleShot(0, _batch)

        self._tree_pending_jobs[parent_path] = _drain
        if synchronous:
            _drain()
        else:
            QTimer.singleShot(0, _batch)

    def _fit_splitter_to_tree(self):
        """Resize the splitter so the tree panel is wide enough to show its
        top-level content.  The user can drag it smaller or larger."""
        # Measure natural content width (only top-level rows are loaded due to
        # lazy expansion).  resizeColumnToContents sets the column to content
        # width, but _update_tree_column will immediately restore it to the
        # correct 1000 px minimum — so we read the value first, then restore.
        self.tree_view.resizeColumnToContents(0)
        content_w = self.tree_view.columnWidth(0)
        self._update_tree_column()   # restore to max(viewport, _TREE_COL_MIN)
        tree_w = max(content_w, 280) + self.tree_view.verticalScrollBar().sizeHint().width() + 12
        total = self.splitter.width()
        if total > 0:
            self.splitter.setSizes([tree_w, max(total - tree_w, 200)])

    # ── Bookmarks ─────────────────────────────────────────────────────────────

    def _refresh_bookmark_panel(self):
        """Repopulate the bookmark list panel below the folder tree.

        The results DB is opened on the background pool — the first open of a
        fresh case creates the schema, which took ~600 ms of main-thread hang
        when done synchronously.  The UI update runs back on the main thread
        via a polled future."""
        if not getattr(self, '_case_dir', None):
            return
        case_dir = self._case_dir
        self._bookmark_refresh_seq = getattr(self, '_bookmark_refresh_seq', 0) + 1
        my_seq = self._bookmark_refresh_seq

        def _load():
            with closing(_open_results_db(case_dir)) as db:
                groups = load_bookmark_groups(db)
                if not groups:
                    save_bookmark_group(db, 'Evidence', 'Files directly relevant to the investigation')
                    save_bookmark_group(db, 'Interesting', 'Files worth reviewing further')
                    groups = load_bookmark_groups(db)
                import bookmark_records
                counts = bookmark_records.counts(db)
            return groups, counts

        fut = _BG_POOL.submit(_load)

        def _poll():
            if my_seq != self._bookmark_refresh_seq:
                return  # superseded by a newer refresh
            if not fut.done():
                QTimer.singleShot(30, _poll)
                return
            try:
                groups, counts = fut.result()
            except Exception:
                return
            self._apply_bookmark_groups(groups, counts)

        QTimer.singleShot(10, _poll)

    def _current_selection_item_count(self) -> int:
        """How many distinct real FILES the current tick-based
        selection resolves to right now — added 2026-10-01 for the
        "Selected Files" panel entry, replacing the removed "Show N
        Selected Items" button's own count. Fixed, not just moved: the
        old button only ever counted _checked_folders, silently
        ignoring a lone ticked file — see
        _get_paths_for_current_selection's own docstring for why a
        plain file needs counting too.

        Originally mirrored _rebuild_file_view_from_checked's own
        direct-children-only aggregation (a folder counted as however
        many direct children it has, subfolders included as a single
        item each) — changed 2026-10-03, direct request/decision after
        the Media Browser's new "Not Relevant" deselection (see
        FastZipBrowser._deselect_path) exposed a real, surprising
        consequence of that shallow convention: excluding one file from
        a fully-checked folder demotes it via _exclude_from_full_ancestor,
        which re-expands every OTHER sibling into its own individual
        _checked_folders/_checked_files entry — and a sibling SUBFOLDER,
        once re-expanded, then contributes ITS OWN full direct-children
        count to this total instead of counting as a single item the
        way it did as part of the parent's one compact entry. Confirmed
        directly against a real archive: deselecting 500 files via "Not
        Relevant" left this count net +77 instead of decreasing, purely
        from that re-expansion, even though every one of those 500
        files individually, correctly, stopped reading as selected.

        Now counts every real FILE at any depth under each checked
        folder (_collect_files_recursive, which already excludes
        folders from its own output) instead — a file is the atomic
        unit this number is named for, so excluding one always reduces
        it by exactly one, regardless of how many subfolders happen to
        sit between it and whichever ancestor used to be the compact
        entry. Deliberately NOT applied to _rebuild_file_view_from_checked
        itself — that method's own shallow, direct-children aggregate
        VIEW (which still shows a subfolder as a single row, matching
        ordinary folder browsing) is unchanged; only this COUNT needed
        fixing, not the listing it's displayed alongside.

        Synchronous; the "Selected Files" label itself is counted on
        _BG_POOL instead (_refresh_selected_files_panel_label)."""
        return _count_selected_files(self._checked_folders, self._checked_files,
                                     self.folder_map, self._is_folder_path)

    def _reset_not_relevant_marks(self) -> None:
        """Preferences ▸ Media Browser ▸ "Reset 'Not Relevant' Marks…"
        (added 2026-10-03 on the User Media bookmark row, moved
        2026-12-12; direct request: "a button[,] like deselect for
        selected files[,] call[ed] reset[,] so that the file[s] that have
        been marked as not relevant are [re-]added"). Un-marks EVERY file this case's media_seen table holds
        as seen (the only way a file gets there is "Not Relevant" — see
        app/media_viewer.py's _on_media_not_relevant) and re-adds them
        all to the tick-based selection — a full, case-wide reversal,
        not scoped to just the last batch (that's "Undo"'s own,
        narrower job)."""
        if not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                seen_paths = load_seen_media_paths(conn)
                if not seen_paths:
                    self.status_bar.showMessage(
                        "Nothing to reset — no files are currently marked "
                        "\"Not Relevant\".")
                    return
                unmark_media_seen(conn, list(seen_paths))
        except Exception:
            self.status_bar.showMessage(
                "Could not reset — see console for details")
            return

        self._checked_files.update(seen_paths)
        self._media_seen_paths = set()
        if hasattr(self, '_media_delegate'):
            self._media_delegate.set_seen_paths(set())
        # No specific "last batch" survives a full reset — added
        # 2026-10-03, so a stale Undo click afterward can't partially
        # re-mark/re-deselect a subset of what Reset just restored.
        self._media_last_seen_batch = None
        self._media_last_seen_batch_deselected = []
        if hasattr(self, '_media_undo_seen_btn'):
            self._media_undo_seen_btn.setEnabled(False)

        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()
        if getattr(self, '_media_hide_seen', False):
            page = self._media_page_index
            self._recompute_media_all_paths(then=lambda: (self._load_media_page(page),
                                                          self._update_media_status_text()))
        self._refresh_view_counts()       # "to review" counts
        self.status_bar.showMessage(
            f"Reset — {len(seen_paths):,} file(s) no longer marked \"Not "
            "Relevant\" and re-selected.")

    def _apply_bookmark_groups(self, groups, record_counts=None):
        self._bookmark_list.clear()
        # "Selected Files" — a LIVE, synthetic entry, always first, never
        # a real row in bookmark_groups — added 2026-10-01, replacing the
        # removed "Show N Selected Items"/"Deselect All" buttons. Its
        # count tracks the current ticks directly; clicking it just
        # shows the aggregate (see _on_bookmark_item_clicked) — there is
        # nothing to warn about switching TO it, since it can never
        # discard anything (it already IS whatever's currently ticked).
        sel_item = BookmarkItem()
        sel_item.setData(Qt.ItemDataRole.UserRole, _SELECTED_FILES_SENTINEL)
        sel_item.setToolTip(
            "Whatever is currently ticked in the tree or File Browser "
            "table — click to jump back to it from anywhere.")
        self._bookmark_list.addItem(sel_item)
        # A real inline widget (not plain item text) — added 2026-10-01,
        # direct request: a "Deselect" button right next to this row's
        # own count, clearing the live selection without needing the
        # tree/File Browser at all. Two flat QPushButtons rather than a
        # QLabel: a plain label inside setItemWidget() doesn't reliably
        # receive clicks forwarded from the list view (a known Qt
        # itemWidget quirk), so the "Selected Files (N)" half is ALSO a
        # flat button — clicking it calls _rebuild_file_view_from_checked
        # directly, the identical action _on_bookmark_item_clicked's own
        # sentinel branch already provides as a redundant fallback for
        # any click that still reaches the list itself (e.g. a stray
        # margin pixel the widget doesn't cover).
        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(4, 1, 4, 1)
        row_layout.setSpacing(4)
        self._selected_files_btn = QPushButton()
        self._selected_files_btn.setFlat(True)
        self._selected_files_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._selected_files_btn.setStyleSheet("text-align: left; font-style: italic;")
        self._selected_files_btn.clicked.connect(self._rebuild_file_view_from_checked)
        row_layout.addWidget(self._selected_files_btn, 1)
        self._selected_files_deselect_btn = QPushButton("Deselect")
        self._selected_files_deselect_btn.setFlat(True)
        self._selected_files_deselect_btn.setToolTip(
            "Untick everything currently selected in the tree or File "
            "Browser table.")
        self._selected_files_deselect_btn.clicked.connect(self._deselect_all_files)
        row_layout.addWidget(self._selected_files_deselect_btn, 0)
        self._bookmark_list.setItemWidget(sel_item, row_widget)
        sel_item.setSizeHint(row_widget.sizeHint())
        self._refresh_selected_files_panel_label()   # counted off the GUI thread
        # The User Media / Web Cache Media counts are the Media Browser's
        # Views dropdown now (_refresh_view_counts); a panel refresh is when
        # they can change (case open, a bookmark, "Not Relevant").
        self._refresh_view_counts()
        for g in groups:
            item = BookmarkItem(f"{g['name']}  ({g['count']:,})")
            item.setData(Qt.ItemDataRole.UserRole, g['id'])
            # A small solid-color swatch icon, added 2026-09-25 — direct
            # request: "make it clear which images are bookmarked... colour
            # for each bookmark[ed group]." Same color this group's own
            # files are outlined with in the Media Browser grid (see
            # MediaGridDelegate.paint's own bookmark-color branch) — one
            # color, shown in both places, never two independently-chosen
            # ones that could drift apart.
            item.setIcon(QIcon(self._bookmark_color_swatch(g.get('color'))))
            if g.get('description'):
                item.setToolTip(g['description'])
            self._bookmark_list.addItem(item)
            self._bm_add_children(item, g, record_counts or {})
        # Fix the list height to exactly fit its rows (up to a cap), then
        # scroll.
        self._bookmark_list.fit_height()        # grows as branches open (BookmarkTree)
        QTimer.singleShot(0, self._fit_bookmark_panel_size)
        # Keep search scope combo in sync with current bookmark groups.
        # Pass the already-loaded groups so it doesn't reopen the results DB.
        if hasattr(self, 'search_scope_combo'):
            self._refresh_search_scope_combo(groups)

    def _show_user_media_folders(self) -> None:
        """The User Media and Web Cache Media views' "Folders…": Preferences ▸
        Media & Views, which says what each view shows, where it looks and
        what it leaves out (the small "User Media Folders" dialog until
        2026-12-12)."""
        self._open_preferences(start_tab=PreferencesDialog.TAB_MEDIA)

    def _refresh_view_counts(self) -> None:
        """Count the built-in views for the Media Browser's Views dropdown,
        off the GUI thread: User Media (N · M to review) and Web Cache Media
        (N · M to review), the same numbers the Bookmarks panel rows showed."""
        if not self._case_dir:
            return
        self._user_media_paths_async(self._apply_user_media_count, 'panel')
        n_wc = len(getattr(self, '_cache_media_children', None) or ())
        if not n_wc:
            self._set_view_count_label(file_browser_presets.WEB_CACHE_VIEW,
                                       "Web Cache Media  (none on this case)")
            return

        def wc_counted(left, n=n_wc):
            self._set_view_count_label(file_browser_presets.WEB_CACHE_VIEW,
                                       f"Web Cache Media  ({n:,} · {left:,} to review)")
        # "to review" reads the seen marks and checks the ignore list for
        # every cache file: off the window (2026-12-05)
        off_window.run('web cache media count',
                       lambda: len(self._web_cache_media_paths()), done=wc_counted,
                       still_valid=lambda c=self._case_dir: self._case_dir == c)

    def _apply_user_media_count(self, user_media: list) -> None:
        """The User Media count once _user_media_paths_async has built the
        list off the GUI thread. Two values while "Hide Duplicates" is on —
        added 2026-10-17, direct request: "make it that user media is
        altered by the hide duplicates... that it show the two values."
        N = files choosing the view selects; M = thumbnails left to review
        once duplicates collapse (the same collapse the grid uses), counted
        off the window: it walks every User Media file (2026-12-05)."""
        n_user_media = len(user_media)
        dup_files = getattr(self, '_duplicate_files', {}) or {}
        if getattr(self, '_media_hide_duplicates', False) and dup_files:
            import media_viewer
            off_window.run('user media count',
                           lambda: len(media_viewer._collapse_duplicates(user_media, dup_files)),
                           done=lambda m: self._show_user_media_count(n_user_media, m),
                           still_valid=lambda c=self._case_dir: self._case_dir == c)
            return
        off_window.cancel('user media count')
        self._show_user_media_count(n_user_media, n_user_media)

    def _show_user_media_count(self, n_user_media: int, n_to_review: int) -> None:
        self._set_view_count_label(
            file_browser_presets.USER_MEDIA_VIEW,
            f"User Media  ({n_user_media:,} · {n_to_review:,} to review)"
            if n_to_review != n_user_media else f"User Media  ({n_user_media:,})")

    def _bookmark_color_swatch(self, color: str | None) -> QPixmap:
        """A small solid-color square QPixmap for a bookmark group's own
        list-panel icon (added 2026-09-25) — falls back to the palette's
        own first color for a group saved before this feature existed
        (color is None/empty in that case, same as load_bookmark_groups'
        own fallback)."""
        pix = QPixmap(12, 12)
        pix.fill(QColor(color or BOOKMARK_COLOR_PALETTE[0]))
        return pix

    def _fit_bookmark_panel_size(self):
        """Shrink the left splitter's bookmark panel to exactly fit its content."""
        total_h = self.left_splitter.height()
        if total_h <= 0 or getattr(self, '_bm_panel_user_sized', False):
            return
        panel_h = self._bookmark_panel.sizeHint().height()
        self.left_splitter.setSizes([max(50, total_h - panel_h), panel_h])

    def _on_bookmark_item_clicked(self, index):
        item = self._bookmark_list.itemFromIndex(index)
        group_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if isinstance(group_id, tuple):          # a branch: Searches / Artifacts / a report / Files
            self._bm_clicked(group_id)
            return
        if group_id == _SELECTED_FILES_SENTINEL:
            # Just show the aggregate — it's already whatever's ticked,
            # so there's nothing to replace/warn about (unlike clicking
            # a real, different group). Clears the tracked "highlighted
            # group" state (not just its visual highlight, which this
            # click already moves via the list's own normal selection
            # behavior) so a LATER tick change doesn't evaluate against
            # a group that isn't even displayed any more.
            self._active_bookmark_group_id = None
            self._active_bookmark_group_paths = set()
            self._rebuild_file_view_from_checked()
            return
        if group_id is not None:
            # a group: the summary of every bookmark in it (Files shows its files)
            self._bm_show_summary(int(group_id))

    def _show_bookmark_panel_menu(self, point):
        item = self._bookmark_list.itemAt(point)
        if item is not None and isinstance(item.data(Qt.ItemDataRole.UserRole), tuple):
            branch = QMenu(self)
            self._bm_branch_menu(branch, item.data(Qt.ItemDataRole.UserRole))
            branch.exec(self._bookmark_list.viewport().mapToGlobal(point))
            return
        menu = QMenu(self)
        new_act = QAction("New Group…", self)
        new_act.triggered.connect(partial(self._new_bookmark_group_dialog, []))
        menu.addAction(new_act)
        if item is not None:
            group_id = item.data(Qt.ItemDataRole.UserRole)
            # Neither synthetic row ("Selected Files", "User Media")
            # has a color/deletion concept of its own — only real,
            # saved groups get these.
            if group_id != _SELECTED_FILES_SENTINEL:
                menu.addSeparator()
                color_act = QAction("Change Color…", self)
                color_act.triggered.connect(partial(self._change_bookmark_group_color, group_id))
                menu.addAction(color_act)
                del_act = QAction(f"Delete '{item.text().split('  (')[0]}'", self)
                del_act.triggered.connect(partial(self._delete_bookmark_group, group_id))
                menu.addAction(del_act)
        menu.exec(self._bookmark_list.viewport().mapToGlobal(point))

    def _run_media_review_action(self, action: str) -> None:
        """Preferences ▸ Media Browser ▸ This case (moved there 2026-12-12
        from the User Media bookmark row's right-click menu, owner: "these
        can go in the case setting dialog"). 'seen': the User Media files
        marked "Not Relevant"; 'ignored': those the ignore list leaves out
        (both a review grid that selects nothing); 'reset': un-mark every
        "Not Relevant" file of the case."""
        if action == 'reset':
            self._reset_not_relevant_marks()
            return
        self.center_tabs.setCurrentIndex(1)
        if action == 'seen':
            self._show_user_media_seen_files()
        elif action == 'ignored':
            self._show_user_media_ignored_files()

    def _selection_at_risk(self) -> bool:
        """True when there's a live, tick-based selection that a
        bookmark-group switch would silently discard — added 2026-10-01,
        replacing the former dedicated "Select Bookmarked Files"
        right-click action and its own one-off "replace?" dialog with a
        single standing rule applied to every bookmark-group click.
        Empty is never "at risk" regardless of the dirty flag (Deselect
        All, or a case that was never touched, has nothing to lose) —
        see _refresh_file_checked_paths' own mark_dirty parameter for
        where the flag gets set/cleared."""
        return self._selection_dirty and bool(self._checked_folders or self._checked_files)

    def _warn_before_losing_selection(self) -> str:
        """Shown right before a bookmark-group click would replace an
        at-risk live selection — three real choices, per direct
        instruction: 'cancel' (stay as-is), 'save' (persist the current
        ticks under a new, permanent, user-named group first, THEN
        proceed), or 'discard' (proceed, losing the current ticks)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Replace Current Selection?")
        box.setText(
            "You have files/folders ticked that haven't been saved as "
            "their own bookmark group.\n\n"
            "Switching to a different bookmark group will replace them.")
        cancel_btn  = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        save_btn    = box.addButton("Save as New Group…", QMessageBox.ButtonRole.ActionRole)
        discard_btn = box.addButton("Continue Without Saving", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_btn:
            return 'save'
        if clicked is discard_btn:
            return 'discard'
        return 'cancel'

    def _get_paths_for_current_selection(self) -> list[tuple[str, str]]:
        """[(ui_path, display_name)] for the current tick-based
        selection (_checked_folders | _checked_files) — same flatten-to-
        files-at-this-moment convention _get_paths_for_bookmark already
        uses for an ordinary right-click bookmark. Deliberately a plain
        snapshot, not a dynamic folder reference: the archive itself is
        static, so nothing about a checked folder's real content can
        ever change from this point on — only CONTENT DISCOVERED LATER
        (a nested archive extracted, the embedded-media sweep run, a
        LevelDB folder decoded) could add more, and that's handled by
        _auto_tick_new_tree_entries keeping _checked_folders/_checked_files
        themselves accurate as it happens, not by this snapshot being
        dynamic."""
        result: list[tuple[str, str]] = []
        seen: set[str] = set()
        for folder in self._checked_folders:
            for child in self._collect_files_recursive(folder):
                if child not in seen:
                    seen.add(child)
                    result.append((child, child.rsplit('/', 1)[-1]))
        for path in self._checked_files:
            if path not in seen:
                seen.add(path)
                result.append((path, path.rsplit('/', 1)[-1]))
        return result

    def _save_current_selection_as_new_group(self) -> bool:
        """The 'Save as New Group…' branch of _warn_before_losing_selection
        — names and persists the CURRENT tick-based selection as a
        brand-new, permanent bookmark group (never overwriting anything),
        reusing the exact same dialog shape _new_bookmark_group_dialog
        already has, but blocking and returning whether it actually
        saved (so the caller knows whether to proceed with the switch or
        not — _new_bookmark_group_dialog itself is fire-and-forget, built
        for a QAction callback, not for this)."""
        paths = self._get_paths_for_current_selection()
        if not paths:
            self.status_bar.showMessage("Nothing selected to save.")
            return False
        dlg = QDialog(self)
        dlg.setWindowTitle("Save Selection as New Bookmark Group")
        dlg.setModal(True)
        dlg.setMinimumWidth(400)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel(f"Saving the current selection ({len(paths):,} "
                                f"file{'s' if len(paths) != 1 else ''}) as a new group."))
        layout.addWidget(QLabel("Group name (required):"))
        name_edit = QLineEdit()
        name_edit.setPlaceholderText("e.g. Suspect documents")
        layout.addWidget(name_edit)
        layout.addWidget(QLabel("Description (optional):"))
        desc_edit = QTextEdit()
        desc_edit.setFixedHeight(60)
        desc_edit.setPlaceholderText("Purpose or notes about this group…")
        layout.addWidget(desc_edit)
        err_label = error_label()
        layout.addWidget(err_label)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        ok_btn = QPushButton("Save")
        ok_btn.setDefault(True)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(dlg.reject)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        def _try_save():
            name = name_edit.text().strip()
            if not name:
                err_label.setText("Name cannot be blank.")
                return
            desc = desc_edit.toPlainText().strip()
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    group_id = save_bookmark_group(db, name, desc)
                    save_bookmark_entries(db, group_id, paths)
            except Exception as e:
                err_label.setText(str(e))
                return
            dlg.accept()
            self.status_bar.showMessage(
                f"Saved '{name}' with {len(paths):,} "
                f"file{'s' if len(paths) != 1 else ''}", 4000)
            self._refresh_bookmark_panel()
            self._refresh_media_bookmark_badges()
            self._refresh_file_bookmark_colors()

        ok_btn.clicked.connect(_try_save)
        return dlg.exec() == QDialog.DialogCode.Accepted

    def _replace_selection_from_bookmark_entries(self, entries: list) -> None:
        """Replaces the WHOLE tick-based selection (_checked_folders /
        _checked_files) with a bookmark group's own entries — the
        selection-side half of every bookmark-group click, added
        2026-10-01 (folded in from the former dedicated "Select
        Bookmarked Files" right-click action, now just part of an
        ordinary click). Leaves 'Selected only' mode/the current center
        tab untouched — only _show_bookmark_group's own caller decides
        what to show; this method is purely about what ends up ticked.
        Marks the result as freshly loaded from a saved source
        (_selection_dirty = False) — _selection_at_risk() only fires once
        something changes AFTER this point.

        A real race was found and fixed here before this shipped:
        _tick_single_path's own per-path setCheckState(...) fires
        the tree's ordinary itemChanged signal, whose handler
        (on_tree_item_changed) schedules an ASYNC QTimer.singleShot(0,
        self._deferred_rebuild) exactly as a genuine user click would —
        and _deferred_rebuild's own call to _refresh_file_checked_paths()
        defaults mark_dirty=True. That queued callback fires moments
        AFTER this method returns and has already set
        self._selection_dirty = False, silently flipping it back to
        True — making a freshly-loaded group look "dirty" for no reason
        a moment later. blockSignals suppresses only the SIGNAL, never
        the underlying checkbox state itself (still set correctly by
        setCheckState regardless), so the tree renders identically
        either way — it just stops this one bulk-replace from being
        mistaken for an ordinary interactive tick.

        FIXED 2026-10-03, direct report comparing "User Media" against
        a real bookmark group and expecting the same "Selected Files"
        value: this used to call _tick_items_by_path(scope), where
        scope (_bookmark_scope_folders) is every entry's own
        CONTAINING folder — meaning a group bookmarking, say, 3 of a
        folder's 10 files marked that WHOLE folder fully checked
        (_checked_folders), so "Selected Files" silently counted all
        10, not just the 3 actually bookmarked. _bookmark_scope_folders
        was built for "Selected Only" tree-branch NAVIGATION only (per
        its own docstring — "show exactly where those files are"),
        never meant as "mark these folders as part of the selection,"
        but _tick_items_by_path is a dual-purpose function (tree-sync
        AND selection-membership at once) and this caller conflated
        the two. Fixed by only marking LITERAL folder entries as fully
        checked (a real, if now rare, case — old bookmark groups saved
        before "you cannot bookmark a folder per se" shipped can still
        have one) — a plain FILE entry's own containing folder is
        never marked fully checked just to materialize/sync the tree;
        _compute_selected_only_scope (below) already derives the
        correct "Selected Only" branch structure directly from
        _checked_files, with no separate over-inclusive folder-marking
        step needed to make that work."""
        folder_paths = {e['ui_path'] for e in entries if e['ui_path'] in self.folder_map}
        file_paths = {e['ui_path'] for e in entries
                      if e['ui_path'] not in self.folder_map}
        self._deselect_all_files()
        self.tree_model.blockSignals(True)
        try:
            self._checked_folders.update(folder_paths)
            for p in folder_paths:
                self._tick_single_path(p)
        finally:
            self.tree_model.blockSignals(False)
        self._checked_files.update(file_paths)
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths(mark_dirty=False)
        self._selection_dirty = False

    def _auto_tick_new_tree_entries(self, parent_path: str, new_children: list) -> None:
        """If parent_path is already part of the live tick-based
        selection, tick every one of its newly-discovered children too
        — added 2026-10-01. Called right after folder_map[parent_path]
        is first populated/replaced by nested-archive extraction, the
        embedded-media sweep, or a LevelDB/IndexedDB folder decode — the
        only places real content can appear under an already-ticked
        folder mid-session, since the archive itself never changes (see
        _get_paths_for_current_selection's own docstring on why a plain
        snapshot is otherwise sufficient for persistence).

        A folder ticked via _checked_folders already shows its new
        children for free at RENDER time — _rebuild_file_view_from_checked
        reads folder_map live, so nothing here is needed for the
        aggregate view to pick them up. This exists for the two things
        that DON'T fall out of that automatically: the new child's own
        checkbox reading correctly once browsed into directly, and a
        later "Save as New Group" snapshot (_get_paths_for_current_selection)
        actually including it. A cheap no-op the vast majority of the
        time — called at ordinary case-load injection time too, when
        nothing is ticked yet at all.

        Recurses into a newly-added child that's itself a folder (a
        nested archive's own subfolder structure) rather than assuming
        every new child is a leaf file — _is_folder_path is the same
        check this project's own folder/file classification already
        uses everywhere else."""
        if parent_path not in self._checked_folders:
            return
        changed = False
        for child in new_children:
            if self._is_folder_path(child):
                if child not in self._checked_folders:
                    self._checked_folders.add(child)
                    changed = True
                item = self._find_tree_item(child)
                if item is not None and item.isCheckable():
                    item.setCheckState(Qt.CheckState.Checked)
            elif child not in self._checked_files:
                self._checked_files.add(child)
                changed = True
        if changed:
            self._selected_only_scope = self._compute_selected_only_scope()
            self._sync_selected_only_after_scope_change()
            self._refresh_file_checked_paths()

    def _select_user_media_files_and_folders(self, files: set) -> None:
        """Ticks each individual "User Media" file — added 2026-09-27,
        direct follow-up: "the folder[s] that are selected should all
        be ticked and if there are individual file[s] excluded it
        should not be selected[;] this mean[s] in the file browser all
        the same files will be selected and the selected folder tree
        will show the selected folders."

        FIXED 2026-10-03, direct report comparing this against a real
        bookmark group's own behaviour: "I want the user media group
        to behave like other bookmark group[,] that it is the files
        that are recorded in the group... my expectation is that they
        will be the same value [as Selected Files]." The original
        version (see git history) ALSO marked every matched file's own
        CONTAINING FOLDER as fully checked (_checked_folders) — the
        exact same root-cause bug just fixed in
        _replace_selection_from_bookmark_entries (see that method's
        own docstring): marking a folder fully checked means EVERY
        file in it counts as selected, not just the ones this filter
        actually matched, so "Selected Files (N)" included every
        OTHER (non-media) file sharing a folder with a matched one —
        confirmed as the real source of the reported value mismatch,
        not a separate bug.

        Now ticks ONLY the literal matched files — no folder is ever
        marked fully checked here, matching a real bookmark group's
        own corrected behaviour exactly, so the two now agree. Needs
        no explicit tree walk/materialization step at all (unlike a
        folder, a file is never itself a tree node to sync) —
        _refresh_file_checked_paths' own _recompute_partial_folders +
        _refresh_tree_check_states already correctly half-tick
        whichever ancestor folders happen to be materialized, and
        _compute_selected_only_scope already derives the right
        "Selected Only" branch structure straight from _checked_files,
        with no separate folder-marking step needed to make either of
        those work. Cheaper than the original version too — no tree
        walk of any kind, where before there was at least an
        opportunistic _find_tree_item pass per folder."""
        if not self._checked_files and isinstance(files, selection_state.FileSelection):
            self._checked_files = files       # made off the window, folders counted
        else:
            self._checked_files.update(files)
        self.tree_view.viewport().update()
        self._rebuild_file_view_from_checked()
        self._refresh_file_checked_paths()
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()

    def _change_bookmark_group_color(self, group_id: int) -> None:
        """"Change Color…" — added 2026-09-25, the examiner-triggered
        override for a group's own auto-assigned palette color (see
        save_bookmark_group's own docstring). Refreshes both the
        bookmark panel's own swatch icons AND, if a bookmarked file from
        this group happens to be showing right now, the Media Browser's
        own outline color for it — one color, two displays, kept in sync
        rather than needing the examiner to reload anything by hand."""
        if not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                groups = load_bookmark_groups(db)
        except Exception:
            groups = []
        group = next((g for g in groups if g['id'] == group_id), None)
        initial = QColor(group['color']) if group and group.get('color') else QColor(BOOKMARK_COLOR_PALETTE[0])
        color = QColorDialog.getColor(initial, self, "Bookmark Group Color")
        if not color.isValid():
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                update_bookmark_group_color(db, group_id, color.name())
        except Exception as e:
            QMessageBox.warning(self, "Bookmark Error", str(e))
            return
        self._refresh_bookmark_panel()
        self._refresh_media_bookmark_badges()
        self._refresh_file_bookmark_colors()

    def _delete_bookmark_group(self, group_id: int):
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                delete_bookmark_group(db, group_id)
        except Exception as e:
            QMessageBox.warning(self, "Bookmark Error", str(e))
            return
        self._refresh_bookmark_panel()
        self._refresh_media_bookmark_badges()
        self._refresh_file_bookmark_colors()

    def _show_bookmark_group(self, group_id: int):
        """Populate the file browser with entries from a bookmark group,
        AND adopt them as the live tick-based selection — redesigned
        2026-10-01, unifying what used to be two separate gestures (this
        plain click, view-only; and the now-removed right-click "Select
        Bookmarked Files", selection-only) into one: every bookmark-
        group click is now always "this is what I'm looking at AND
        what's ticked," per direct instruction ("i want to change it
        that you do not right click to select file[s;] that this is
        always the behaviour"). Guarded by _selection_at_risk() —
        clicking a DIFFERENT group while there's a live, unsaved
        selection offers Cancel / Save as New Group / Continue Without
        Saving before replacing anything, so a working selection is
        never silently discarded (see _warn_before_losing_selection's
        own docstring for exactly when this fires).

        An EMPTY group (no entries — e.g. just created via "New
        Group…", or every entry since removed) is a complete no-op —
        added 2026-10-01, direct instruction: "if the bookmark groups
        have no content then nothing should happen[,] i.e. do not
        uncheck the selected file[s] or open the dialog." Checked
        BEFORE the at-risk warning (never shown for an empty group —
        there's nothing to replace the current selection WITH) and
        before touching _checked_folders/_checked_files or the File
        Browser view at all — a status-bar message is the only visible
        effect, so a stray click doesn't silently wipe a real working
        selection down to nothing for no reason."""
        if not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                entries = load_bookmark_entries(db, group_id)
                groups  = load_bookmark_groups(db)
        except Exception:
            return
        if not entries:
            group = next((g for g in groups if g['id'] == group_id), None)
            name = group['name'] if group else 'This group'
            self.status_bar.showMessage(f"'{name}' has no bookmarked files.", 4000)
            return

        if self._selection_at_risk():
            choice = self._warn_before_losing_selection()
            if choice == 'cancel':
                return
            if choice == 'save' and not self._save_current_selection_as_new_group():
                return  # the save dialog itself was cancelled
        # Set AFTER replacing the selection, not before — confirmed by a
        # real failure while this shipped: _replace_selection_from_
        # bookmark_entries calls _deselect_all_files() FIRST internally
        # (to clear whatever was ticked before), which itself calls
        # _refresh_file_checked_paths() while _checked_folders/_checked_
        # files are still empty — setting these two attributes any
        # earlier made that intermediate empty-selection moment look
        # like "the group's own files are no longer present," clearing
        # the highlight this exact click was trying to set, before the
        # entries even got ticked. See this attribute's own docstring
        # (__init__) for the full feature.
        self._replace_selection_from_bookmark_entries(entries)
        self._leave_view()                     # a group's files replace the view's
        self._active_bookmark_group_id = group_id
        self._active_bookmark_group_paths = {e['ui_path'] for e in entries}
        # "Only Show Selected" defaults OFF for an ordinary group (see
        # that checkbox's own docstring) — reset on every real group
        # click so it doesn't silently carry over a forced-on state left
        # by a PREVIOUS "User Media" view.
        if getattr(self, '_selected_only_filter_chk', None) is not None:
            self._selected_only_filter_chk.setChecked(False)

        group = next((g for g in groups if g['id'] == group_id), None)
        group_name = group['name'] if group else 'Bookmarks'

        headers = self.file_headers + ['Bookmarked']
        new_model = FileTableModel(headers)
        self._update_filter_columns(headers)
        self.filter_input.clear()
        self.proxy_model.set_filter("", -1)

        batch = []
        for entry in entries:
            ui_path = entry['ui_path']
            meta = self.full_metadata.get(ui_path, {})
            name = (meta.get('_display_name')
                    or entry.get('display_name')
                    or ui_path.rsplit('/', 1)[-1])
            is_folder = ui_path in self.folder_map
            file_type, grey_row, skip = self._classify_entry(ui_path, name, is_folder)
            if skip:
                continue
            fc = self._count_files_recursive(ui_path) if is_folder else -1
            cols = self._build_entry_cols(ui_path, name, meta, is_folder, file_type, fc)
            # Bookmarked timestamp — tool provenance (when the examiner
            # bookmarked this), shown local per _format_tool_ts_local.
            cols.append(_format_tool_ts_local(entry.get('bookmarked_at', '')))
            batch.append((cols, ui_path, fc, is_folder and not grey_row,
                          grey_row, ui_path in self._nested_archive_map
                          or ui_path in self._leveldb_folder_map))

        new_model.append_rows_batch(batch)
        self._view_path = f"{_BM_GROUP_PREFIX}{group_id}"
        self._view_is_recursive = False
        self._view_folder_recursive = False
        self._set_file_model(new_model)
        # the tick rebuild this click started (and that the model swap just
        # cancelled) left "0 items  (listing…)" above the table
        self.table_status_label.setText(f"{len(batch):,} items")
        n = len(entries)
        self.status_bar.showMessage(
            f"Bookmarks: {group_name}  —  {n:,} entr{'y' if n == 1 else 'ies'}")

        # Refresh the Media tab if it's currently visible — added
        # 2026-09-25, direct request: "when the bookmark is selected and
        # you are in media browser if any of the bookmark file[s] they
        # should show here." Same "refresh media tab if it's currently
        # visible" convention on_folder_selected already uses for an
        # ordinary folder click.
        if self.center_tabs.currentIndex() == 1:
            self._load_media_from_file_model()

        # NOTE: a bookmark click still deliberately does NOT touch
        # "Selected only" mode — added 2026-09-26, then REMOVED the same
        # day per direct follow-up: "when the bookmarks are left click it
        # should not check to selected only." That part of the design is
        # UNCHANGED by the 2026-10-01 unification above: this method now
        # also ticks the group's own folders/files (see
        # _replace_selection_from_bookmark_entries), but switching the
        # tree to "Selected only" is still left to the examiner's own
        # manual checkbox, never a side effect of a click.

    def _is_folder_path(self, ui_path: str) -> bool:
        """True if ui_path is a folder (real or empty directory entry)."""
        return ui_path in self.folder_map or self._is_empty_folder_entry(ui_path)

    def _collect_files_recursive(self, folder_path: str) -> list[str]:
        """Return all file paths under folder_path, depth-first, excluding folders."""
        files: list[str] = []
        seen: set[str] = {folder_path}   # also prevents folder_path itself appearing in output
        stack = [folder_path]
        while stack:
            current = stack.pop()
            for child in self.folder_map.get(current, []):
                if child in seen:
                    continue
                seen.add(child)
                if self._is_folder_path(child):
                    stack.append(child)
                else:
                    files.append(child)
        return files

    def _get_paths_for_bookmark(self) -> list[tuple[str, str]]:
        """Return [(ui_path, display_name)] for the current file-browser
        selection. A folder row is never bookmarked AS a folder — its
        own content is, resolved via _resolve_bookmark_file_paths (one
        shared "just this folder" vs. "include subfolders too" choice
        for every selected folder at once, not one dialog per folder;
        see that method's own docstring). Cancelling that choice aborts
        the WHOLE selection, not just the folder rows within it — a
        partial result (the plain files from this selection, silently
        missing whatever the folders would have contributed) could
        easily be mistaken for everything that was asked for.
        """
        result: list[tuple[str, str]] = []
        seen: set[str] = set()
        plain_files: list[str] = []
        folder_paths: set[str] = set()
        for idx in self.file_view.selectionModel().selectedRows():
            src = self.proxy_model.mapToSource(idx)
            ui_path = self.file_model.index(src.row(), 0).data(Qt.ItemDataRole.UserRole)
            if not ui_path or ui_path in seen:
                continue
            seen.add(ui_path)
            if ui_path in self.folder_map:
                folder_paths.add(ui_path)
            else:
                plain_files.append(ui_path)
        if folder_paths:
            resolved = self._resolve_bookmark_file_paths(folder_paths)
            if resolved is None:
                return []
        else:
            resolved = []
        seen2: set[str] = set()
        for ui_path in plain_files + resolved:
            if ui_path not in seen2:
                seen2.add(ui_path)
                result.append((ui_path, ui_path.rsplit('/', 1)[-1]))
        return result

    def _bookmark_submenu(self, menu: 'QMenu', paths, as_submenu: bool = True) -> None:
        """Append bookmark actions (existing groups + "New Group…") to
        *menu*.

        *paths* is either a list of (ui_path, display_name) pairs or a
        zero-arg callable returning one — the callable form defers an
        expensive recursive collection until an action is actually clicked.

        *as_submenu* (default True) nests the items under a "Bookmarks"
        submenu, the shape every right-click context menu here already
        uses. Pass False to add the SAME items directly onto *menu*
        instead — added 2026-09-24 for `_show_bookmark_menu_for_paths`'s
        own standalone popup (the Ctrl+B keyboard-shortcut path, and the
        Media Browser's own right-click menu), where the whole popup IS
        already about bookmarking and a nested "Bookmarks ▶" label on it
        would just be a redundant extra click — reusing this one method
        either way, so there's exactly one implementation of "what
        happens when you pick a bookmark target."
        """
        if not self._case_dir or (not callable(paths) and not paths):
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                groups = load_bookmark_groups(db)
        except Exception:
            groups = []
        target = menu.addMenu("Bookmarks") if as_submenu else menu
        for g in groups:
            act = QAction(f"{g['name']}  ({g['count']:,})", self)
            act.triggered.connect(partial(self._add_to_bookmark_group, paths, g['id']))
            target.addAction(act)
        if groups:
            target.addSeparator()
        new_act = QAction("New Group…", self)
        new_act.triggered.connect(partial(self._new_bookmark_group_dialog, paths))
        target.addAction(new_act)

    def _show_bookmark_menu_for_paths(self, paths) -> None:
        """Pops a small standalone menu (existing groups + "New Group…")
        at the current cursor position for *paths* — the Ctrl+B keyboard-
        shortcut's own equivalent of the right-click "Bookmarks"
        submenu, added 2026-09-24, direct request: "keyboard shortcuts
        that can be used to bookmark a selection of files." Resolves a
        lazy callable itself (rather than passing it straight through to
        `_bookmark_submenu`) purely so an empty selection can show an
        honest status-bar message instead of silently popping an empty
        menu."""
        if not self._case_dir:
            return
        resolved = paths() if callable(paths) else paths
        if not resolved:
            self.status_bar.showMessage("No files selected to bookmark.", 3000)
            return
        menu = QMenu(self)
        self._bookmark_submenu(menu, resolved, as_submenu=False)
        menu.exec(QCursor.pos())

    def _on_bookmark_shortcut(self) -> None:
        """Ctrl+B — bookmark the current selection in whichever of File
        Browser / Media Browser is currently the active center tab.
        Added 2026-09-24, direct request: "this should work in file
        browser and media browser." Quietly does nothing on any other
        tab (Keyword Search/Artifact Viewer results aren't "a file
        selection" in the same sense, and were never part of this
        request)."""
        idx = self.center_tabs.currentIndex()
        if idx == 0:
            paths = self._get_paths_for_bookmark()
        elif idx == 1:
            paths = self._get_media_paths_for_bookmark()
        else:
            return
        self._show_bookmark_menu_for_paths(paths)

    def _add_to_bookmark_group(self, paths, group_id: int):
        """Save *paths* (list or lazy callable) into an existing bookmark group.

        A callable can resolve to [] after the examiner cancels the
        "just this folder / include subfolders" dialog
        (_resolve_bookmark_file_paths) — reported as a plain
        cancellation, not "added 0 files to the group.\""""
        if not self._case_dir:
            return
        if callable(paths):
            paths = paths()
            if not paths:
                self.status_bar.showMessage("Bookmarking cancelled.", 3000)
                return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                save_bookmark_entries(db, group_id, paths)
                groups = load_bookmark_groups(db)
        except Exception as e:
            QMessageBox.warning(self, "Bookmark Error", str(e))
            return
        group = next((g for g in groups if g['id'] == group_id), None)
        name = group['name'] if group else ''
        n = len(paths)
        self.status_bar.showMessage(
            f"Added {n:,} file{'s' if n != 1 else ''} to '{name}'", 4000)
        self._refresh_bookmark_panel()
        self._refresh_media_bookmark_badges()
        self._refresh_file_bookmark_colors()

    def _new_bookmark_group_dialog(self, paths):
        """Show a dialog to name and describe a new bookmark group, then
        save. Same cancellation handling as _add_to_bookmark_group — a
        callable resolving to [] (the folder-choice dialog was
        cancelled) skips straight to a plain status message instead of
        showing a confusing "0 files" naming dialog."""
        if callable(paths):
            paths = paths()
            if not paths:
                self.status_bar.showMessage("Bookmarking cancelled.", 3000)
                return
        dlg = QDialog(self)
        dlg.setWindowTitle("New Bookmark Group")
        dlg.setModal(True)
        dlg.setMinimumWidth(400)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel(f"Creating bookmark group for {len(paths):,} "
                                f"file{'s' if len(paths) != 1 else ''}."))
        layout.addWidget(QLabel("Group name (required):"))
        name_edit = QLineEdit()
        name_edit.setPlaceholderText("e.g. Suspect documents")
        layout.addWidget(name_edit)
        layout.addWidget(QLabel("Description (optional):"))
        desc_edit = QTextEdit()
        desc_edit.setFixedHeight(60)
        desc_edit.setPlaceholderText("Purpose or notes about this group…")
        layout.addWidget(desc_edit)
        err_label = error_label()
        layout.addWidget(err_label)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        ok_btn = QPushButton("Create && Add")
        ok_btn.setDefault(True)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(dlg.reject)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        def _try_create():
            name = name_edit.text().strip()
            if not name:
                err_label.setText("Name cannot be blank.")
                return
            desc = desc_edit.toPlainText().strip()
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    group_id = save_bookmark_group(db, name, desc)
                    save_bookmark_entries(db, group_id, paths)
            except Exception as e:
                err_label.setText(str(e))
                return
            dlg.accept()
            n = len(paths)
            self.status_bar.showMessage(
                f"Created '{name}' with {n:,} file{'s' if n != 1 else ''}", 4000)
            self._refresh_bookmark_panel()
            self._refresh_media_bookmark_badges()
            self._refresh_file_bookmark_colors()

        ok_btn.clicked.connect(_try_create)
        dlg.exec()

    # ── End bookmarks ──────────────────────────────────────────────────────────

    # ── Artifact research status (global knowledge base) ──────────────────────

    def _research_key_for(self, ui_path):
        """Research key for a path, or None if not markable."""
        if not ui_path:
            return None
        return _research.key_for_path(ui_path, ui_path in self.folder_map)

    def _research_row_style(self, ui_path):
        """(QColor|None, tooltip|None) for a tree/table row, memoized.

        Only the stream folder node carries a stream mark's color — the segb
        files inside stay uncolored (their numeric names differ per
        extraction, so the mark belongs to the stream, not the file).
        """
        cache = getattr(self, '_research_row_cache', None)
        if cache is None:
            cache = self._research_row_cache = {}
        hit = cache.get(ui_path)
        if hit is not None:
            return hit
        color = tip = None
        is_folder = ui_path in self.folder_map
        key = rec = None
        if is_folder:
            if _research.is_stream_dir(ui_path):
                key = self._research_key_for(ui_path)
        elif not _research.stream_key(ui_path):
            key = self._research_key_for(ui_path)
        if key:
            rec = _research.get(key)
        if rec:
            dev_ios = self._research_device_ios()
            c = _research.effective_color(rec, dev_ios)
            if c:
                color = QColor(c)
            tip = _research.tooltip_for(key, rec, dev_ios)
        cache[ui_path] = (color, tip)
        return color, tip

    def _research_device_ios(self):
        """This case's iOS version ('' if unknown), cached per case folder.

        Read from device_info in caseresults.db (written asynchronously after
        archive load); the cache is invalidated when the case changes or the
        device-info worker completes.
        """
        cd = self._case_dir
        cached = getattr(self, '_research_ios_cache', None)
        if cached is not None and cached[0] == cd:
            return cached[1]
        ver = ''
        if cd:
            try:
                with closing(_open_results_db(cd)) as db:
                    rows = load_device_info(db)
                ver = next((data for f, data, _s in rows if f == 'iOS Version'), '')
            except Exception:
                ver = ''
        self._research_ios_cache = (cd, ver)
        return ver

    def _research_fg_for_row(self, ui_path):
        return self._research_row_style(ui_path)[0]

    def _nested_archive_times_text(self, archive: str) -> str:
        """The unpacked archive's own file-system times, as the case's
        time setting shows them, e.g. "Created 2024-07-02 10:00:00 UTC,
        Modified ...": when the zip was written on the phone."""
        meta = self.full_metadata.get(archive) or {}
        parts = [f"{h} {self.format_ts(meta.get(k))}" for h, k in self._time_cols
                 if k != 'atime' and meta.get(k)]
        return ', '.join(parts) or 'no time recorded'

    def _local_time_tip_for_row(self, ui_path):
        meta = self.full_metadata.get(ui_path) or {}
        archive = meta.get('_archive_path') or ''
        return ("This time comes from the zip's DOS field inside an unpacked archive. It is "
                "the local clock of whatever made that zip, zone unknown: not UTC, not "
                "converted by the Time setting, and not on the Timeline.\n\n"
                f"The file arrived on the phone inside {archive.rsplit('/', 1)[-1] or 'the archive'}, "
                f"written on the phone: {self._nested_archive_times_text(archive)}.")

    def _update_nested_time_note(self) -> None:
        """The line above the file table when the open folder is inside an
        unpacked archive whose files have only a local DOS time."""
        note = getattr(self, '_nested_time_note', None)
        if note is None:
            return
        path = getattr(self, '_view_path', '') or ''
        archive = next((a for a in getattr(self, '_nested_archive_map', {})
                        if path == a or path.startswith(a + '/')), None)
        n = 0
        if archive:
            cache = self.__dict__.setdefault('_nested_local_counts', {})
            if archive not in cache:
                pre = archive + '/'
                fm_ = self.full_metadata
                cache[archive] = sum(1 for p in fm_ if p.startswith(pre)
                                     and (m := fm_.get(p)) and m.get('mtime_local'))
            n = cache[archive]
        if not n:
            note.setVisible(False)
            return
        note.setText(
            f"⚠ {n:,} file(s) in {archive.rsplit('/', 1)[-1]} have only the zip's own time, "
            f"shown in orange: local to whatever made the zip, zone unknown, not UTC and not "
            f"on the Timeline. They arrived on the phone with the archive, written: "
            f"{self._nested_archive_times_text(archive)}.")
        note.setVisible(True)

    def _research_tip_for_row(self, ui_path):
        return self._research_row_style(ui_path)[1]

    def _research_tree_style(self, item, path):
        """Apply (or clear) research color + tooltip on a tree item."""
        color, tip = self._research_row_style(path)
        item.setData(color, Qt.ItemDataRole.ForegroundRole)
        item.setData(tip, Qt.ItemDataRole.ToolTipRole)

    def _refresh_research_styling(self):
        """Restyle everything after a mark is saved/cleared — no reload."""
        self._research_row_cache = {}
        self._research_ios_cache = None
        if hasattr(self, 'file_view'):
            self.file_view.viewport().update()
        model = getattr(self, 'tree_model', None)
        if model is None:
            return
        stack = [model.invisibleRootItem()]
        while stack:
            it = stack.pop()
            for r in range(it.rowCount()):
                child = it.child(r)
                if child is None:
                    continue
                p = child.data(Qt.ItemDataRole.UserRole)
                if p and p != _TREE_PLACEHOLDER:
                    self._research_tree_style(child, p)
                    stack.append(child)

    def _research_menu_action(self, menu, ui_path):
        """Append a 'Research Status…' action to *menu* if the path is markable."""
        key = self._research_key_for(ui_path)
        if not key:
            return
        rec = _research.get(key)
        if not rec:
            label = "🧪 Research Status…"
        else:
            outcome = _research.OUTCOME_LABELS.get(rec.get('outcome'), '?')
            if _research.staleness(rec, self._research_device_ios()):
                outcome += " — review needed"
            label = f"🧪 Research Status ({outcome})…"
        act = QAction(label, self)
        act.triggered.connect(partial(self._research_status_dialog, ui_path))
        menu.addSeparator()
        menu.addAction(act)

    def _research_status_dialog(self, ui_path):
        """Record research about an artifact: outcome + dated required reason."""
        key = self._research_key_for(ui_path)
        if not key:
            return
        rec = _research.get(key)
        dlg = QDialog(self)
        dlg.setWindowTitle("Research Status")
        dlg.setModal(True)
        dlg.setMinimumWidth(460)
        layout = QVBoxLayout(dlg)
        target = QLabel(f"<b>{_research.key_display(key)}</b>")
        layout.addWidget(target)
        scope = QLabel("Applies to every file of this Biome stream, in all cases."
                       if key.startswith("stream:") else
                       "Applies to every file with this name, in all cases.")
        scope.setStyleSheet("color: #888;")
        layout.addWidget(scope)
        remind = note_label("⚠ " + _research.GOSPEL_NOTE + " " + _research.AGEING_NOTE,
                            style=WARNING_STYLE)
        layout.addWidget(remind)
        if rec:
            assessed = _research.age_text(rec.get('assessed', ''))
            age_col = '#b8860b' if _research.is_stale(rec.get('assessed', '')) else '#666'
            extra = ""
            if rec.get('published'):
                extra += f" · published {rec['published']}"
            if rec.get('ios_versions'):
                extra += f" · tested iOS {rec['ios_versions']}"
            cur = QLabel(
                f"Currently: <b>{_research.OUTCOME_LABELS.get(rec.get('outcome'), '?')}</b>"
                f" — assessed <span style='color:{age_col}'>{assessed}</span>{extra}")
            cur.setWordWrap(True)
            layout.addWidget(cur)
            stale = _research.staleness(rec, self._research_device_ios())
            if stale:
                warn = QLabel("<b>⚠ REVIEW NEEDED for this case:</b><br>• "
                              + "<br>• ".join(stale)
                              + "<br>This mark may no longer apply — do your own "
                                "review before dismissing or relying on this artifact.")
                warn.setWordWrap(True)
                warn.setStyleSheet(
                    "color: #b8860b; border: 1px solid #b8860b; "
                    "border-radius: 4px; padding: 6px;")
                layout.addWidget(warn)
        layout.addWidget(QLabel("Outcome:"))
        radios = {}
        radio_row = QHBoxLayout()
        for oc in _research.OUTCOMES:
            rb = QRadioButton(_research.OUTCOME_LABELS[oc])
            radios[oc] = rb
            radio_row.addWidget(rb)
        radio_row.addStretch()
        layout.addLayout(radio_row)
        initial = rec.get('outcome') if rec else None
        radios.get(initial, radios['unknown']).setChecked(True)
        layout.addWidget(QLabel("Why (required — cite the research or source):"))
        reason_edit = QTextEdit()
        reason_edit.setFixedHeight(80)
        reason_edit.setPlaceholderText(
            "e.g. Covered by <paper/blog>: values only mirror data already in X…")
        if rec:
            reason_edit.setPlainText(rec.get('reason', ''))
        layout.addWidget(reason_edit)
        detail_row = QHBoxLayout()
        ios_col = QVBoxLayout()
        ios_col.addWidget(QLabel("iOS versions the research covered:"))
        ios_edit = QLineEdit()
        ios_edit.setPlaceholderText("e.g. 15, 16–17.2")
        if rec:
            ios_edit.setText(rec.get('ios_versions', ''))
        ios_col.addWidget(ios_edit)
        detail_row.addLayout(ios_col)
        pub_col = QVBoxLayout()
        pub_col.addWidget(QLabel("Research published (date):"))
        pub_edit = QLineEdit()
        pub_edit.setPlaceholderText("e.g. 2024-11")
        if rec:
            pub_edit.setText(rec.get('published', ''))
        pub_col.addWidget(pub_edit)
        detail_row.addLayout(pub_col)
        layout.addLayout(detail_row)
        err_label = error_label()
        layout.addWidget(err_label)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        save_btn = QPushButton("Save")
        save_btn.setDefault(True)
        btn_row.addWidget(save_btn)
        if rec:
            clear_btn = QPushButton("Clear Mark")

            def _clear():
                _research.remove(key)
                dlg.accept()
                self.status_bar.showMessage(
                    f"Research mark cleared — {_research.key_display(key)}", 4000)
                self._refresh_research_styling()
            clear_btn.clicked.connect(_clear)
            btn_row.addWidget(clear_btn)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(dlg.reject)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        def _try_save():
            reason = reason_edit.toPlainText().strip()
            if not reason:
                err_label.setText("Reason cannot be blank — record why for future you.")
                return
            outcome = next(oc for oc, rb in radios.items() if rb.isChecked())
            try:
                _research.upsert(key, outcome, reason,
                                 ios_versions=ios_edit.text(),
                                 published=pub_edit.text())
            except Exception as e:
                err_label.setText(str(e))
                return
            dlg.accept()
            self.status_bar.showMessage(
                f"Research saved: {_research.OUTCOME_LABELS[outcome]} — "
                f"{_research.key_display(key)}", 4000)
            self._refresh_research_styling()
        save_btn.clicked.connect(_try_save)
        dlg.exec()

    # ── End research status ────────────────────────────────────────────────────

    def _on_tree_item_expanded(self, index):
        """Lazy-load children when a tree node is expanded for the first time.

        Population runs in frame-sized batches so folders with tens of
        thousands of immediate children don't freeze the UI.  The placeholder
        guard doubles as re-entry protection: once the placeholder is removed
        a re-fired expanded signal returns early.  _tree_populating is NOT
        held across the async span — it would silently drop user checkbox
        ticks between batches, and new items can't emit spurious itemChanged
        because setCheckState happens before appendRow.

        The scroll position is saved before children are added and restored
        after Qt's internal scrollTo settles, so expanding a node keeps the
        viewport stable.
        """
        hpos = self.tree_view.horizontalScrollBar().value()
        vpos = self.tree_view.verticalScrollBar().value()
        item = self.tree_model.itemFromIndex(index)
        if item is None or item.rowCount() != 1:
            return
        placeholder = item.child(0)
        if placeholder is None or placeholder.data(Qt.ItemDataRole.UserRole) != _TREE_PLACEHOLDER:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path is None:
            return
        if self._selected_chain_expand(item):
            return      # a "Selected Only" chain item: its chain children only
        item.removeRow(0)
        self._populate_tree_children_batched(item, path)
        QTimer.singleShot(0, lambda hpos=hpos, vpos=vpos: (
            self.tree_view.horizontalScrollBar().setValue(hpos),
            self.tree_view.verticalScrollBar().setValue(vpos)
        ))

    def _ensure_children_loaded(self, item):
        """If item still holds only a placeholder, replace it with real children.

        Synchronous by contract: callers (navigate_tree_to_path,
        _expand_to_private_var, _tick_single_path) walk paths level by level
        and need the complete child list before continuing.  If a batched
        expansion for this folder is mid-flight, drain it to completion
        instead of repopulating."""
        path = item.data(Qt.ItemDataRole.UserRole)
        if path is not None and path in self._tree_pending_jobs:
            self._tree_pending_jobs[path]()
            return
        if item.rowCount() == 1:
            placeholder = item.child(0)
            if placeholder and placeholder.data(Qt.ItemDataRole.UserRole) == _TREE_PLACEHOLDER:
                if self._selected_chain_expand(item):
                    return      # a "Selected Only" chain item
                if path is not None:
                    self._tree_populating = True
                    item.removeRow(0)
                    self._populate_tree_children_batched(item, path, synchronous=True)
                    self._tree_populating = False

    def _find_tree_item(self, path: str, root_item=None):
        """Return the tree QStandardItem for *path* if already loaded under
        *root_item*, else None. root_item defaults to "/ [Full Filesystem]"
        (every existing caller's own expectation, unchanged) — pass
        self._selected_root_item to look under "Selected Only" instead,
        added 2026-09-27 for _refresh_tree_check_states, which needs to
        check both roots for an already-materialized item."""
        if root_item is None:
            invisible_root = self.tree_model.invisibleRootItem()
            if invisible_root.rowCount() == 0:
                return None
            root_item = invisible_root.child(0)  # "/ [Full Filesystem]"
        current = root_item
        if not path:
            return current
        for part in (p for p in path.split('/') if p):
            found = None
            for row in range(current.rowCount()):
                child = current.child(row)
                child_path = child.data(Qt.ItemDataRole.UserRole)
                if child_path is not None and child_path.split('/')[-1] == part:
                    found = child
                    break
            if found is None:
                return None
            current = found
        return current

    def _item_has_placeholder(self, item) -> bool:
        """Return True if item's only child is an unloaded placeholder."""
        return (item.rowCount() == 1
                and item.child(0) is not None
                and item.child(0).data(Qt.ItemDataRole.UserRole) == _TREE_PLACEHOLDER)

    def _insert_tree_folder_item(self, parent_item, ui_path: str, check_state):
        """Insert a folder item for *ui_path* under *parent_item* if not already present."""
        for row in range(parent_item.rowCount()):
            child = parent_item.child(row)
            if child.data(Qt.ItemDataRole.UserRole) == ui_path:
                return child
        item = QStandardItem(self._tree_label(ui_path))
        item.setData(ui_path, Qt.ItemDataRole.UserRole)
        item.setEditable(False)
        item.setCheckable(True)
        item.setCheckState(check_state)
        self._research_tree_style(item, ui_path)
        if self.folder_map.get(ui_path):
            placeholder = QStandardItem()
            placeholder.setData(_TREE_PLACEHOLDER, Qt.ItemDataRole.UserRole)
            item.appendRow(placeholder)
        # In sorted position (the order _populate_tree_children_batched uses),
        # not at the end: a container found by a sweep in a folder with
        # thousands of subfolders was easy to miss at the bottom.
        row = parent_item.rowCount()
        for r in range(parent_item.rowCount()):
            other = parent_item.child(r).data(Qt.ItemDataRole.UserRole)
            if isinstance(other, str) and other != _TREE_PLACEHOLDER and other > ui_path:
                row = r
                break
        self._tree_populating = True
        try:
            parent_item.insertRow(row, [item])
        finally:
            self._tree_populating = False
        return item

    def _tree_label(self, ui_path: str) -> str:
        """A folder-tree node's text: its display name, plus " (EM)" for a
        database/plist/web cache record with embedded media inside (owner
        request, 2026-10-23), matching its "(EM)" type in the file list."""
        label = self._display_name(ui_path.split('/')[-1])
        if ui_path in self._embedded_media_containers:
            label += ' (EM)'
        return label

    def _select_file_by_path(self, path: str) -> None:
        """Select and scroll to the file-browser row for *path*, if visible."""
        # the model's path lookup, not a walk through every row (a lazy
        # model would build each row it passed)
        row = self.file_model.row_of_path(path)
        if row >= 0:
            src_idx   = self.file_model.index(row, 0)
            proxy_idx = self.proxy_model.mapFromSource(src_idx)
            if proxy_idx.isValid():
                self.file_view.selectRow(proxy_idx.row())
                self.file_view.scrollTo(
                    proxy_idx, QAbstractItemView.ScrollHint.EnsureVisible)

    def on_tree_item_changed(self, item):
        if self._tree_populating:
            return
        if not item.isCheckable():
            # Qt's itemChanged fires for ANY data-role change on an
            # item, not just CheckStateRole — a non-checkable item
            # (the synthetic "Selected Only" root marker, or anything
            # else that never carries a real checkbox) has nothing to
            # do with selection regardless of what just changed on it.
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path is None or path == _TREE_PLACEHOLDER:
            return
        # Compare against MY OWN authoritative state, not a binary
        # Checked/Unchecked read of Qt's own click outcome — updated
        # 2026-10-02 alongside the folder-checkbox 2/3-click cycle
        # below. This still correctly catches the real, confirmed bug
        # found 2026-10-01 (any unrelated data-role change — e.g.
        # _refresh_research_styling restyling the synthetic "Selected
        # Only" root item — fires itemChanged too, not just a real
        # click): if Qt's reported checkState already matches what
        # _tree_check_state_for says it should be, nothing real
        # changed, so there's nothing to do. Any genuine disagreement
        # (a real click landed, in ANY direction Qt's own non-tristate
        # delegate happened to toggle it to) means it's time to advance
        # the cycle — see _advance_folder_tick_state's own docstring for
        # why the SPECIFIC raw value Qt computed is never trusted, only
        # used as a "something happened" signal.
        if item.checkState() == self._tree_check_state_for(path):
            return
        self._advance_folder_tick_state(path)
        if path in self._checked_folders or path in self._partial_folders:
            # Moved to a MORE-checked state — expand to show what's
            # newly included, same as the old single-click behavior.
            self.tree_view.expand(self.tree_model.indexFromItem(item))
        self.tree_view.viewport().update()
        if not self._rebuild_pending:
            self._rebuild_pending = True
            QTimer.singleShot(0, self._deferred_rebuild)

    def _folder_has_subfolders(self, path: str) -> bool:
        """True if path has at least one real child that's itself a
        folder — added 2026-10-02 alongside the refined folder-tick
        cycle (see _advance_folder_tick_state's own docstring for why
        this distinction matters)."""
        return any(c in self.folder_map for c in self.folder_map.get(path, []))

    def _folder_has_direct_files(self, path: str) -> bool:
        """True if path has at least one real child that's a plain
        FILE (not a subfolder) — added 2026-10-02, a real gap found by
        direct testing: a folder that's a pure CONTAINER of subfolders
        (every direct child is itself a folder, no files of its own —
        a real, not-uncommon shape, e.g. an app's bare data/ directory)
        has nothing for the 'half' step (_checked_files gains this
        folder's own direct files) to actually tick — clicking such a
        folder was a silent, total no-op, since _partial_folders' own
        ancestor walk had nothing new to mark it half FROM. See
        _advance_folder_tick_state's own docstring for how this and
        _folder_has_subfolders together decide whether the 3-state
        cycle even applies."""
        return any(c not in self.folder_map for c in self.folder_map.get(path, []))

    def _tick_folder_full(self, path: str) -> None:
        """path and every descendant folder (_descendant_folders — the
        SAME mechanism the pre-existing right-click 'Tick folder and
        all descendants' already uses) go into _checked_folders,
        covering every file at every depth once the aggregate view
        renders each checked folder's own direct children. Clears any
        shallow-tick leftovers (_checked_files) at every level under
        path — redundant once the folder membership already covers
        them. Shared by the normal cycle's half->full step and the
        leaf-folder none->full direct jump (see
        _advance_folder_tick_state).

        Also tries to COLLAPSE path's own ancestors back to 'full' —
        added 2026-10-02, direct bug report: excluding one child of a
        fully-checked folder correctly demotes it to half
        (_exclude_from_full_ancestor), but re-ticking that SAME child
        back to full again never restored the parent to full, only
        clearing the whole branch down to nothing did. That's because
        _exclude_from_full_ancestor's own 'explode' leaves every
        OTHER sibling individually checked with no record that they
        collectively still add up to 'the whole folder' — re-adding
        the one missing piece needs to actively notice that and
        collapse back, it doesn't happen for free. See
        _try_collapse_full_ancestors for the actual bubble-up check."""
        descendants = self._descendant_folders(path)
        self._checked_folders.update(descendants)
        # Skipped when no file is ticked on its own (nothing to discard):
        # for the root this loop visited all 830k IOS17 entries, ~0.25 s.
        self._drop_ticked_files_under(path)
        self._try_collapse_full_ancestors(path)

    def _drop_ticked_files_under(self, path: str) -> None:
        """Remove every individually ticked file under *path* from
        _checked_files (a full tick or untick of *path* covers them). Goes
        through the ticked files, never the folders' child lists: those
        loops looked at every file under the root, 8.2 s of frozen window
        on 2.19 million entries (2026-11-21)."""
        files = self._checked_files
        if not files:
            return
        if path == '':
            files.clear()
            return
        pre = path + '/'
        files.difference_update([f for f in files if f.startswith(pre)])

    def _try_collapse_full_ancestors(self, path: str) -> None:
        """The reverse of _exclude_from_full_ancestor's own 'explode':
        after *path* (a file or folder) just became fully selected,
        walk UP from its parent and, for each ancestor whose every
        direct child is now itself fully selected (a subfolder in
        _checked_folders, or a file in _checked_files), collapse that
        ancestor back into one compact _checked_folders entry — same
        representation _tick_folder_full itself would have produced
        directly — then keep bubbling to the NEXT ancestor up, since
        completing one level can in turn complete its own parent.
        Added 2026-10-02 to fix the exact gap described above; a no-op
        whenever some sibling is still missing, which is the ordinary
        case for every call site below.

        Direct FILE children are discarded from _checked_files once
        their folder collapses (redundant the instant the folder
        itself is the compact 'full' record — same convention
        _tick_folder_full already follows). A subfolder child is left
        exactly as it is in _checked_folders — every descendant folder
        of a full folder is always separately present there too, by
        this project's own standing convention, so there's nothing to
        remove for it."""
        current = path
        while True:
            parent = current.rsplit('/', 1)[0] if '/' in current else ''
            if not parent or parent not in self.folder_map:
                break
            if parent in self._checked_folders:
                break  # already compact-full; nothing left to bubble into
            children = self.folder_map.get(parent, [])
            if not children:
                break
            complete = True
            for c in children:
                if c in self.folder_map:
                    if c not in self._checked_folders:
                        complete = False
                        break
                elif c not in self._checked_files:
                    complete = False
                    break
            if not complete:
                break
            for c in children:
                if c not in self.folder_map:
                    self._checked_files.discard(c)
            self._checked_folders.add(parent)
            current = parent

    def _untick_folder_entirely(self, path: str) -> None:
        """path and every descendant folder come back out of
        _checked_folders; every direct file under path or any
        descendant comes back out of _checked_files too, so nothing is
        left half-selected underneath path itself. ALSO demotes any
        still-fully-checked ANCESTOR of path (see
        _exclude_from_full_ancestor) — added 2026-10-02, direct
        instruction: excluding path must correctly read as 'half' all
        the way up the tree, not leave an ancestor falsely showing full
        just because ITS OWN _checked_folders membership was never
        touched by this specific removal."""
        descendants = self._descendant_folders(path)
        self._checked_folders.difference_update(descendants)
        # Skipped when no file is ticked on its own (nothing to discard):
        # for the root this loop visited all 830k IOS17 entries, ~0.25 s.
        self._drop_ticked_files_under(path)
        self._exclude_from_full_ancestor(path)

    def _exclude_from_full_ancestor(self, target_path: str) -> None:
        """If some ANCESTOR of target_path is currently fully checked
        (_checked_folders), surgically demote it — and every
        intermediate folder between it and target_path's own parent —
        from a single compact 'full' entry into an expanded,
        per-child representation that excludes ONLY target_path,
        leaving every sibling (file or folder) exactly as selected as
        it was before. Added 2026-10-02, direct instruction: "if a file
        in one of the subfolder is deticked in the file browser view
        then all the folder is that br[a]nch going up the tree will be
        half ticked[;] this would also go if one of the folders [is
        deselected]." target_path itself may be a file (unticked via
        its own File Browser row) or a folder (unticked via its own
        checkbox while a PARENT is independently still full — e.g. a
        descendant folder individually clicked back to 'none' per
        _untick_folder_entirely above).

        A no-op when nothing above target_path is fully checked (the
        ordinary case — most exclusions happen with no full ancestor at
        all) and a no-op when target_path IS itself the fully-checked
        root being unticked directly (that's _untick_folder_entirely's
        own job, not this).

        Once this runs, _recompute_partial_folders' own pre-existing
        ancestor walk (unchanged) correctly renders every demoted
        folder as half — including, if the demoted root itself isn't
        independently checked by anything else, its OWN ancestors
        further up, with no extra code needed here: the walk already
        continues past a removed _checked_folders entry on its own."""
        parts = target_path.split('/')
        ancestors = []
        cur = ''
        for part in parts[:-1]:
            cur = f"{cur}/{part}" if cur else part
            ancestors.append(cur)
        # The TOPMOST (shallowest) checked ancestor, not the nearest —
        # a real bug found by direct testing before this shipped:
        # _tick_folder_full cascades EVERY descendant folder
        # individually into _checked_folders (not just the top node),
        # so target_path's immediate parent AND its grandparent (and so
        # on) can all independently be "full" members at once. Scanning
        # from the nearest ancestor and stopping at the first match
        # (the original draft) only ever demoted the immediate parent,
        # silently leaving a still-independently-full grandparent
        # behind — confirmed wrong against a real archive, where
        # excluding one file left the grandparent falsely showing FULL
        # instead of propagating half all the way up as the user
        # explicitly described.
        full_root = None
        for a in ancestors:
            if a in self._checked_folders:
                full_root = a
                break
        if full_root is None:
            return
        idx = ancestors.index(full_root)
        path_chain = ancestors[idx:] + [target_path]
        for i in range(len(path_chain) - 1):
            node = path_chain[i]
            next_node = path_chain[i + 1]
            self._checked_folders.discard(node)
            for child in self.folder_map.get(node, []):
                if child == next_node:
                    continue  # the branch being excluded INTO — handled by the next iteration (or omitted entirely, at the final step)
                if child in self.folder_map:
                    self._checked_folders.add(child)
                else:
                    self._checked_files.add(child)

    def _ancestor_checked_state(self, path: str) -> "Qt.CheckState":
        """Fallback for the File Browser table's own CheckStateRole
        rendering (FileTableModel._ancestor_check_fn) — called ONLY
        when *path* isn't directly in _checked_folders/_checked_files/
        _partial_folders, to check whether some ANCESTOR folder is
        fully checked, meaning path is covered IMPLICITLY even though
        it was never individually added anywhere. Added 2026-10-02,
        direct instruction: without this, browsing into a fully-ticked
        folder showed every one of its own files as Unchecked, even
        though they're genuinely part of the selection — leaving
        nothing visibly checked for the examiner to click in order to
        exclude one specifically (_exclude_from_full_ancestor)."""
        cur = path
        while '/' in cur:
            cur = cur.rsplit('/', 1)[0]
            if cur in self._checked_folders:
                return Qt.CheckState.Checked
        return Qt.CheckState.Unchecked

    def _deselect_path(self, path: str) -> bool:
        """Removes *path* (a file) from the tick-based selection
        however it's CURRENTLY represented — added 2026-10-03 for the
        Media Browser's "Not Relevant" button, direct follow-up: "can
        you also make it that they become not selected so in [e]ffect
        the selected files number decreases." A plain file can be
        selected two different ways at once (both harmless on their
        own, but both need handling here): a direct _checked_files
        entry (e.g. "Select Bookmarked Files"/"User Media" both add the
        literal file path there), or implicitly via some ANCESTOR
        folder being fully checked (_ancestor_checked_state) — the
        SAME two representations _on_file_row_check_toggled's own file-
        untick branch already has to handle. _exclude_from_full_ancestor
        is a no-op when no ancestor is fully checked, so calling it
        unconditionally alongside the discard is safe regardless of
        which representation (or neither) actually applies.

        Returns True only if *path* was genuinely selected by either
        representation before this call — callers use this to track
        exactly which paths in a batch actually need restoring on an
        Undo, rather than blindly re-adding every path regardless of
        whether it was ever selected to begin with."""
        was_selected = (path in self._checked_files
                        or self._ancestor_checked_state(path) == Qt.CheckState.Checked)
        self._checked_files.discard(path)
        self._exclude_from_full_ancestor(path)
        return was_selected

    def _advance_folder_tick_state(self, path: str) -> None:
        """The folder-checkbox tick cycle — added 2026-10-02, direct
        request: "when you click a folder... it half ticks and select[s]
        only the files of the folder[,] and if you click again it ticks
        all the folder and files." Shared by BOTH the tree's own
        checkbox (on_tree_item_changed) and the File Browser table's own
        checkbox column (_set_folder_checked_from_table), so clicking a
        folder behaves identically regardless of which surface it's
        clicked from — one authoritative place, never two copies that
        could drift.

        The 3-state cycle only applies when a folder has BOTH a direct
        file AND a subfolder of its own — that's the only shape where
        "half" (just my own files) and "full" (my own files PLUS every
        subfolder's content) are actually two different things:
            none -> half   _checked_files gains this folder's own DIRECT
                            file children ONLY (not subfolders, not a
                            deep recursive walk) — "select only the
                            files of the folder." The folder itself is
                            never added to _checked_folders at this
                            stage; _partial_folders' own pre-existing
                            ancestor walk (_recompute_partial_folders)
                            already renders it half-ticked purely from
                            having checked FILES as direct children, so
                            no new state/flag was needed for the visual.
            half -> full    _tick_folder_full — this folder AND every
                            descendant folder.
            full -> none    _untick_folder_entirely.

        Two real shapes collapse to a plain none<->full toggle instead,
        both found and fixed by direct testing, not just reasoned from
        the request's own literal wording:
        - A LEAF folder (only files, or empty — no _folder_has_subfolders)
          — direct follow-up instruction: "if a folder only has files
          then it can only be ticked and unticked from the folder
          tree and the half tick is only obtain[ed] by removing one of
          the files from the selection in the file browser." A
          half-tick only makes sense where there's a real distinction
          between "this folder's own files" and "...PLUS its
          subfolders" — a leaf folder has no such distinction. The ONLY
          way such a folder ever shows half is the DERIVED ancestor
          state produced by individually excluding one of its own
          files via the File Browser's own per-file checkbox
          (_on_file_row_check_toggled -> _exclude_from_full_ancestor).
        - A real, NOT originally anticipated gap found testing against
          the real archive: a folder that's a pure CONTAINER of
          subfolders (_folder_has_subfolders True, but
          _folder_has_direct_files False — e.g. a real app's bare
          data/ directory, every one of its own direct children itself
          a folder) has NOTHING for the 'half' step to tick at all —
          clicking it was a silent, total no-op, since _checked_files
          never gained anything and _partial_folders' own ancestor walk
          had nothing new to mark it half FROM, so a second click never
          reached 'full' either (the folder's own computed state never
          left 'none' to begin with). Same fix as the leaf case: skip
          straight to a plain none<->full toggle.

        Keys off the CURRENT state computed from _checked_folders/
        _partial_folders (both already up to date from before this
        call), never off whatever raw 2-state value Qt's own
        non-tristate checkbox delegate just set the clicked widget to —
        that native toggle only ever serves as "something happened,"
        then gets fully overridden once the caller re-syncs every
        visual from _refresh_file_checked_paths afterward."""
        if path in self._checked_folders:
            state = 'full'
        elif path in self._partial_folders:
            state = 'half'
        else:
            state = 'none'

        if not (self._folder_has_subfolders(path) and self._folder_has_direct_files(path)):
            if state == 'full':
                self._untick_folder_entirely(path)
            else:
                self._tick_folder_full(path)
            return

        if state == 'none':
            for child in self.folder_map.get(path, []):
                if child not in self.folder_map:
                    self._checked_files.add(child)
        elif state == 'half':
            self._tick_folder_full(path)
        else:  # 'full'
            self._untick_folder_entirely(path)

    def _deselect_all_files(self):
        """Untick all folders in the tree and clear the file browser."""
        self._user_media_tick_token = None     # User Media ticks on the way: dropped
        self._checked_folders.clear()
        self._checked_files.clear()
        self.tree_model.blockSignals(True)
        root = self.tree_model.invisibleRootItem()
        self._cascade_check(root, Qt.CheckState.Unchecked)
        self.tree_model.blockSignals(False)
        self.tree_view.viewport().update()
        self._view_is_recursive = False
        self._view_folder_recursive = False
        # Show the highlighted folder if one is selected, otherwise clear
        idx = self.tree_view.currentIndex()
        if idx.isValid():
            self.on_folder_selected(idx)
        else:
            self._set_file_model(FileTableModel(self.file_headers))
            self._update_filter_columns(self.file_headers)
            self._refresh_table_status()
        self._selected_only_scope = set()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()

    def _deferred_rebuild(self):
        self._rebuild_pending = False
        # Fires from on_tree_item_changed's scheduled callback, which
        # happens both for a genuine direct tree click AND for a File
        # Browser table click that got forwarded to the tree's own
        # item.setCheckState(...) (_set_folder_checked_from_table, when
        # the folder is already materialized there) — corrected
        # 2026-10-02, direct follow-up: the "don't yank the view away"
        # rule is about WHICH SURFACE triggered the click, not add vs.
        # remove direction. A genuine tree click (_tick_triggered_by_table
        # still False here) is allowed to jump the File Browser to the
        # aggregate "show what I just selected" view — the original,
        # explicitly wanted behaviour. A table-forwarded click must
        # never change what's currently displayed, so it's skipped (and
        # the flag consumed) instead. _refresh_file_checked_paths below
        # still keeps every checkbox correctly in sync either way.
        if self._tick_triggered_by_table:
            self._tick_triggered_by_table = False
        else:
            self._rebuild_file_view_from_checked()
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()

    def _compute_selected_only_scope(self) -> set:
        """The full 'Selected only' scope: every checked folder, plus the
        containing folder of every individually-ticked FILE (see
        _checked_files' own docstring) — added 2026-09-26 alongside the
        File Browser table's new far-left tickbox column."""
        # from the folders holding ticked files (FileSelection.parents), not
        # file by file: this ran on every tick (2026-12-05)
        return selection_state.scope_of(self._checked_folders, self._checked_files)

    def _refresh_file_checked_paths(self, mark_dirty: bool = True) -> None:
        """Push the current folder+file selection state into the File
        Browser table model's own checkbox rendering, AND refresh the
        tree's own tri-state ("half tick") checkboxes — added 2026-09-26
        (table push) / 2026-09-27 (tri-state), the one shared choke point
        every _checked_folders/_checked_files mutation already funnels
        through (a tree click, Deselect All, "User Media", or the
        table's own checkbox) so both stay correct regardless of which
        mechanism last changed the selection.

        mark_dirty=False is for the one caller that's REPLACING the
        whole selection from an already-saved source (a bookmark group
        click) — added 2026-10-01 for the Selected-Files/bookmark-group
        warning flow: every OTHER caller is an ordinary tick, which
        marks the live selection as not (yet) matching any saved group
        — see _selection_at_risk()."""
        if mark_dirty:
            self._selection_dirty = True
        prev_checked = self._prev_checked_folders_snapshot
        prev_partial = self._partial_folders
        self._recompute_partial_folders()
        changed = (prev_checked ^ self._checked_folders) | (prev_partial ^ self._partial_folders)
        self._prev_checked_folders_snapshot = set(self._checked_folders)
        if hasattr(self, 'file_model'):
            self.file_model.set_checked_paths(
                self._checked_folders | self._checked_files, self._partial_folders,
                self._ancestor_checked_state)
        self._refresh_tree_check_states(changed)
        self._refresh_selected_files_panel_label()
        self._refresh_active_bookmark_group_highlight()

    def _refresh_active_bookmark_group_highlight(self) -> None:
        """Un-highlights the bookmark panel's currently-selected GROUP
        row the moment none of that group's own files are part of the
        live tick-based selection any more — direct report, 2026-10-08:
        clicking a group, then changing the selection some OTHER way
        (clicking "User Media", the "Deselect" button, or unticking via
        the folder tree) left the group still looking selected even
        though the displayed/ticked files no longer had anything to do
        with it. Runs on every _refresh_file_checked_paths call (the
        shared choke point every one of those mechanisms already funnels
        through), so it's checked regardless of which one changed the
        selection.

        Retains the highlight as long as AT LEAST ONE of the group's own
        files/folders is still part of the selection (directly ticked,
        or covered by a fully-ticked ancestor folder) — a partial
        overlap still counts as "this group, modified," not "a
        different selection entirely." Only clears when the overlap
        drops to zero. Deliberately does not ever RE-highlight a group
        once cleared, even if the examiner later re-ticks back to an
        identical selection — this only ever counts down, never back up,
        matching the direct request ("if they are then retain hilight
        otherwise deselect") exactly as asked, not a stronger two-way
        sync."""
        if self._active_bookmark_group_id is None:
            return
        still_present = any(self._path_currently_selected(p)
                            for p in self._active_bookmark_group_paths)
        if still_present:
            return
        self._active_bookmark_group_id = None
        self._active_bookmark_group_paths = set()
        self._bookmark_list.clearSelection()
        self._bookmark_list.setCurrentItem(None)

    def _path_currently_selected(self, path: str) -> bool:
        """True when *path* (a file or folder ui_path) is currently part
        of the live tick-based selection — either directly (in
        _checked_folders/_checked_files) or implicitly, covered by some
        fully-ticked ANCESTOR folder (_ancestor_checked_state; see that
        method's own docstring — _exclude_from_full_ancestor already
        guarantees an individually-excluded file's ancestor chain is
        "exploded" down to exclude it specifically, so this never gives
        a false positive for a file the examiner deliberately unticked
        out of an otherwise-full folder)."""
        if path in self._checked_folders or path in self._checked_files:
            return True
        return self._ancestor_checked_state(path) == Qt.CheckState.Checked

    def _should_apply_selected_only_filter(self) -> bool:
        """True when a folder opened via the "Selected Only" tree should
        have its own FILE list narrowed to just the current selection —
        added 2026-10-08 for the "Only Show Selected" checkbox. Gated on
        self._selected_only_mode (which branch of the tree is currently
        VISIBLE), not on the clicked item's own ancestry — matches the
        "Recursive" checkbox's own scoping, and is correct for the same
        reason: _refresh_folder_view's plain (non-recursive) branch is
        shared by BOTH tree branches, so this must never apply while
        "/ [Full Filesystem]" is what's actually showing, regardless of
        the checkbox's own state."""
        return (self._selected_only_mode
                and getattr(self, '_selected_only_filter_chk', None) is not None
                and self._selected_only_filter_chk.isChecked())

    def _refresh_selected_files_panel_label(self) -> None:
        """Keeps the synthetic 'Selected Files' bookmark-panel row's own
        displayed count (and its "Deselect" button's enabled state) live
        as ticks change — added 2026-10-01, called from
        _refresh_file_checked_paths (the one shared choke point every
        tick already funnels through) rather than a full
        _refresh_bookmark_panel DB round-trip, which would be pure
        waste just to update one label's text.

        Counted in slices when any folder is ticked (_run_in_slices): after
        "Recursively Add All Files" on IOS17's root this count walked all
        830k entries on the GUI thread in one go (1.6 s of frozen window in
        the frozen exe); on _BG_POOL it slowed every tick step after it
        (_count_selected_files_steps). The label reads "counting…" until
        the result lands; a newer refresh stops an older one still
        running."""
        self._selection_count_seq = getattr(self, '_selection_count_seq', 0) + 1
        my_seq = self._selection_count_seq
        if not self._checked_folders:
            self._update_selected_files_row_display(len(self._checked_files))
            return
        folder_map = self.folder_map
        zip_names = self.zip_names
        resolve = self._adapter.resolve

        def _is_folder(p):   # _is_folder_path / _is_empty_folder_entry, inlined
            return p in folder_map or (resolve(p) + "/") in zip_names

        steps = _count_selected_files_steps(set(self._checked_folders),
                                            set(self._checked_files), folder_map, _is_folder)
        btn = getattr(self, '_selected_files_btn', None)
        if btn is not None:
            btn.setText("Selected Files  (counting…)")
        deselect_btn = getattr(self, '_selected_files_deselect_btn', None)
        if deselect_btn is not None:
            deselect_btn.setEnabled(True)   # a folder is ticked

        # In slices on the window thread, not on _BG_POOL: see
        # _count_selected_files_steps. A newer tick stops this one.
        alive = lambda: my_seq == self._selection_count_seq

        def guarded():
            try:
                return (yield from steps)
            except Exception:
                return None              # e.g. tree changed mid-walk

        def done(n):
            if n is None:
                n = self._current_selection_item_count()
            self._update_selected_files_row_display(n)
        _run_in_slices(guarded(), alive, done)

    def _update_selected_files_row_display(self, n_selected: int) -> None:
        """The one place that renders the 'Selected Files' row's own
        count button text and gates its 'Deselect' button — added
        2026-10-01 alongside that button, direct request: "can we have
        a button that sa[y]s deselect[ed] that if pressed will deselect
        the files and change the value to zero." Deselecting with
        nothing selected would be a no-op, so the button is disabled
        rather than left clickable for no reason. A no-op before the
        panel's own widgets exist yet (case not loaded, or mid-rebuild
        between _apply_bookmark_groups calls)."""
        btn = getattr(self, '_selected_files_btn', None)
        if btn is not None:
            btn.setText(f"Selected Files  ({n_selected:,})")
        deselect_btn = getattr(self, '_selected_files_deselect_btn', None)
        if deselect_btn is not None:
            deselect_btn.setEnabled(n_selected > 0)

    def _recompute_partial_folders(self) -> None:
        """Rebuilds self._partial_folders — every folder that ISN'T
        itself fully checked but has, at any depth, a checked descendant
        folder or an individually-ticked file underneath it. Added
        2026-09-27, direct request: "can we have half tick to show that
        something is tick[ed] in the below tree?"

        For each checked/ticked leaf, walks strictly upward from its own
        parent to the root ("", the whole-filesystem level), adding each
        ancestor — stopping early the moment an ancestor is ALREADY in
        _checked_folders, since that ancestor's own ancestors will be
        covered independently when the outer loop reaches IT as its own
        entry in _checked_folders. O(path depth) per leaf — cheap even
        for the "User Media" filter's own real 10,000+-file scale."""
        # Only the top ticked folders (every ticked folder under one of them
        # has the same folders above it: walking up from all 475,533 ticked
        # folders under the root took 1 s, 2026-11-21), and the folders
        # holding ticked files, not each file (12,893 User Media files each
        # walked took 0.2 s; FileSelection.parents, 2026-12-05). Each folder
        # is walked once.
        checked = self._checked_folders
        partial = selection_state.partial_folders_of(
            checked, self._checked_files, _top_scope_paths(checked))
        self._partial_folders = partial

    def _tree_check_state_for(self, path: str) -> "Qt.CheckState":
        """The correct tree checkbox state for *path* — Checked (in
        self._checked_folders), PartiallyChecked (in self._partial_folders
        — see _recompute_partial_folders), or Unchecked. The one shared
        rule every tree-item-creation site and _refresh_tree_check_states
        both use, so they can never silently compute this two different
        ways."""
        if path in self._checked_folders:
            return Qt.CheckState.Checked
        if path in self._partial_folders:
            return Qt.CheckState.PartiallyChecked
        return Qt.CheckState.Unchecked

    def _refresh_tree_check_states(self, paths) -> None:
        """Re-applies the correct Checked/PartiallyChecked/Unchecked
        state to every ALREADY-MATERIALIZED tree item (checked in BOTH
        "/ [Full Filesystem]" and "Selected Only" — the same logical
        folder can have a separate item in each) for each path in
        *paths* — added 2026-09-27 alongside tri-state support. Never
        triggers lazy loading (_find_tree_item only reads what's already
        there) — a folder not yet materialized simply gets the correct
        state at creation time instead, via _tree_check_state_for's other
        callers. A resulting Checked/PartiallyChecked->Unchecked (etc.)
        transition on an item that was never itself in _checked_folders
        still fires on_tree_item_changed, which harmlessly no-ops for it
        (its own `_checked_folders.discard(path)` on a path that's
        already absent) — cheap and safe, not worth adding blockSignals
        complexity to avoid.

        Many paths (ticking the root: every folder, 179,351 on IOS17) are
        matched in one walk over the items the tree has actually loaded,
        instead of one walk from the root per path and root (1.9 s of
        frozen window there). Same items, same states."""
        if len(paths) > 64:
            wanted = paths if isinstance(paths, (set, frozenset)) else set(paths)
            for root in (self._fs_root_item, self._selected_root_item):
                if root is None:
                    continue
                stack = [root]
                while stack:
                    item = stack.pop()
                    p = item.data(Qt.ItemDataRole.UserRole)
                    if p in wanted and item.isCheckable():
                        item.setCheckState(self._tree_check_state_for(p))
                    stack.extend(item.child(r) for r in range(item.rowCount()))
            return
        for p in paths:
            state = self._tree_check_state_for(p)
            for root in (self._fs_root_item, self._selected_root_item):
                if root is None:
                    continue
                item = self._find_tree_item(p, root_item=root)
                if item is not None and item.isCheckable():
                    item.setCheckState(state)

    def _set_folder_checked_from_table(self, path: str, checked: bool) -> None:
        """Tick/untick a FOLDER row's checkbox from the File Browser
        table's own far-left tickbox column — added 2026-09-26, wired
        into the same 2/3-click cycle as the tree 2026-10-02 (see
        _advance_folder_tick_state's own docstring for the full
        none->half->full->none design).

        *checked* is only ever used as a "something happened" signal,
        same reasoning as on_tree_item_changed's own guard — the REAL
        next state is always recomputed from _checked_folders/
        _partial_folders, never trusted from this raw bool (Qt's own
        non-tristate table checkbox delegate only ever reports a binary
        Checked/Unchecked click outcome, which can't by itself express
        "go to half" — only the authoritative cycle logic can).

        Reuses the tree's own checkbox machinery when the folder is
        already materialized there (so the tree's visual state and
        "Selected only" scope sync happen exactly as an ordinary tree
        click would — setting ANY binary state here reliably disagrees
        with whatever _tree_check_state_for currently reports, which is
        all on_tree_item_changed's own guard needs to pick it up and
        run the real cycle), falling back to the same lazy-materializing
        walk _tick_single_path already uses for a folder not yet
        expanded/visible in the tree.

        Either way, this is a FILE BROWSER TABLE click — corrected
        2026-10-02, direct follow-up: a click originating here must
        NEVER change what's currently displayed in the File Browser,
        regardless of whether it's ticking or unticking (the earlier,
        direction-only version of this rule is wrong — see
        _deferred_rebuild's own docstring for the surface-based
        correction). self._tick_triggered_by_table, set right before
        forwarding to the tree, tells _deferred_rebuild to skip its own
        rebuild for the materialized-item branch below; the fallback
        branch never calls _rebuild_file_view_from_checked() at all,
        since it bypasses on_tree_item_changed/_deferred_rebuild
        entirely and is unambiguously table-sourced either way."""
        item = self._find_tree_item(path)
        if item is not None and item.isCheckable():
            self._tick_triggered_by_table = True
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            return  # on_tree_item_changed -> _deferred_rebuild does the rest
        self._advance_folder_tick_state(path)
        self._tick_single_path(path)
        self.tree_view.viewport().update()
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()

    def _on_file_row_check_toggled(self, ui_path: str, is_folder: bool, checked: bool) -> None:
        """FileTableModel.check_toggled's one connected slot (see
        _set_file_model) — added 2026-09-26. A FOLDER row's tick reuses
        the existing tree-checkbox mechanism (_checked_folders, the same
        as ticking it in the tree); a FILE row's tick is tracked
        separately (_checked_files) and only ever feeds "Selected only"
        tree scope, mirroring "Select Bookmarked Files" but for an ad hoc
        pick instead of a saved bookmark.

        Unticking a file that ISN'T directly in _checked_files (it only
        reads as checked because some ANCESTOR folder is fully ticked —
        e.g. browsing into a folder that was promoted to 'full' via the
        tree) now surgically excludes just this one file via
        _exclude_from_full_ancestor — added 2026-10-02, direct
        instruction: "if a file in one of the subfolder is deticked in
        the file browser view then all the folder[s] in that branch
        going up the tree will be half ticked." A plain discard() would
        silently no-op here (the file was never an individual member to
        begin with), leaving the file looking checked forever with no
        way to exclude it specifically.

        Re-ticking a file tries to collapse its ancestors back to
        'full' (_try_collapse_full_ancestors) — added 2026-10-02, the
        other half of the same bug report: a file excluded from a
        fully-checked folder correctly demoted it to half, but
        re-ticking that exact file back never restored the folder to
        full on its own; see that method's own docstring."""
        if is_folder:
            self._set_folder_checked_from_table(ui_path, checked)
            return
        if checked:
            self._checked_files.add(ui_path)
            self._try_collapse_full_ancestors(ui_path)
        elif ui_path in self._checked_files:
            self._checked_files.discard(ui_path)
        else:
            self._exclude_from_full_ancestor(ui_path)
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()

    # ── "Selected only" tree — dual-root, instant-switch design ─────────── #
    # Added 2026-09-26, direct request: "i rec[u]rsively look at one folder
    # and then another but forget to de[s]elect the previous one and then i
    # do not rea[l]ise i am looking at both[,] this is [especially] a
    # problem when looking at the gallery. how about an option to show
    # only the folder tree that you have got file[s] selected to show in
    # the viewer?"
    #
    # REDESIGNED the same day, direct follow-up, after the first version
    # (which filtered/rebuilt the real "/ [Full Filesystem]" tree itself on
    # every toggle via reload_tree_entirely) turned out to have a real,
    # noticeable delay: "there is a pregnant pause as the filter happens[.]
    # can we instead have two list[s] and as the files are s[e]lected they
    # are added to the other list and therefore it is just a qu[i]ck
    # switch? maybe there is a common root and when the file[s] are
    # s[e]lected from the main full filesystem[,] then in the selected
    # file[s] root they are copied there and... [switching] is [just]
    # hiding and showing that branch of the tree?" — exactly what's built
    # below. The real cost in the first version was walking down to each
    # scope path through the SAME lazy population every ordinary folder
    # expand uses — synchronously checking and rejecting every OTHER
    # sibling at each ancestor level (a real folder can have thousands of
    # children — iOS's mobile/Containers/Data/Application/ especially) —
    # repeated once per scope path with no event-loop yield in between,
    # AND destroying/losing whatever the examiner had already expanded in
    # the real tree on every single toggle.
    #
    # Now: "/ [Full Filesystem]" (self._fs_root_item) and "Selected Only"
    # (self._selected_root_item) are TWO permanent, always-present
    # top-level items built once by reload_tree_entirely — the real tree
    # is NEVER rebuilt or filtered by this feature at all any more, so its
    # own expansion state survives every toggle untouched. "Selected Only"
    # is rebuilt (cheaply — see _rebuild_selected_only_children) only when
    # the SCOPE itself changes; switching which one is visible
    # (_apply_selected_only_visibility) is a plain QTreeView.setRowHidden
    # flip — no rebuild, no walk, no per-candidate filtering, genuinely
    # instant regardless of overall archive size.

    def _on_selected_only_toggled(self, checked: bool) -> None:
        """The manual checkbox — always available, at any time, per direct
        request ('the user can switch at any time'), overriding whatever
        the automatic Gallery/File-Browser tab-switch behavior last set."""
        self._apply_selected_only(checked)

    def _on_selected_only_recursive_toggled(self, checked: bool) -> None:
        """Re-renders the currently selected tree folder (if any) so the
        "Recursive" checkbox's effect is visible immediately, rather than
        only on the NEXT folder click — added 2026-10-03. Only re-triggers
        for a real folder selection, never for a placeholder/synthetic
        root marker — on_folder_selected itself decides whether the new
        state actually changes anything (it only matters within "Selected
        Only", regardless of which branch happens to be visible right
        now)."""
        idx = self.tree_view.currentIndex()
        if not idx.isValid():
            return
        item = self.tree_model.itemFromIndex(idx)
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if data is None or data in (_TREE_PLACEHOLDER, _SELECTED_ROOT_MARKER):
            return
        self.on_folder_selected(idx)

    def _on_selected_only_filter_toggled(self, checked: bool) -> None:
        """Re-renders the currently selected tree folder so "Only Show
        Selected"'s effect is visible immediately — identical pattern to
        _on_selected_only_recursive_toggled just above (added alongside
        it, same reasoning: only matters within "Selected Only", so a
        no-op for a placeholder/root-marker selection is correct here
        too)."""
        idx = self.tree_view.currentIndex()
        if not idx.isValid():
            return
        item = self.tree_model.itemFromIndex(idx)
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if data is None or data in (_TREE_PLACEHOLDER, _SELECTED_ROOT_MARKER):
            return
        self.on_folder_selected(idx)

    def _sync_selected_only_after_scope_change(self) -> None:
        """Call right after self._selected_only_scope has just been
        updated (a checkbox ticked/unticked, or Deselect All) — rebuilds
        the (cheap, small) 'Selected Only' tree to match, regardless of
        whether it's currently the visible one, then keeps the mode
        itself honest:
          - turns it OFF automatically the moment the scope becomes empty
            (an empty 'Selected only' view is never useful — nothing left
            to disambiguate);
          - turns it ON automatically while the Media Browser tab is
            already active and the scope just became non-empty — the
            same 'switches to this view automatically' behavior
            _on_center_tab_changed applies on an actual tab switch, here
            covering ticking the FIRST checkbox while already sitting on
            that tab;
          - otherwise leaves the mode as it currently is (just refreshed,
            if it's already on — a plain instant visibility flip either
            way, never a rebuild of the real tree).

        The rebuild itself waits until the branch is shown: while it's
        hidden it's only marked stale, and _apply_selected_only rebuilds
        it before showing it (0.17 s of every root tick on IOS17 went on
        rebuilding a branch nobody was looking at)."""
        if self._selected_only_mode:
            self._rebuild_selected_only_children()
        else:
            self._selected_only_tree_stale = True
        if not self._selected_only_scope:
            if self._selected_only_mode:
                self._apply_selected_only(False)
            return
        if self.center_tabs.currentIndex() == 1 or self._selected_only_mode:
            self._apply_selected_only(True)

    def _selected_only_landmark_sets(self) -> tuple[set[str], set[str]]:
        """Return (container_paths, media_only_paths) — the two landmark
        sets _rebuild_selected_only_children's own auto-expand loop stops
        at, added 2026-10-03, direct request: "by default the tree is
        fold[ed] to the level of the application [string] and the media
        folders so it is easy to navigate the selected files" — i.e. an
        ancestor chain built for a deeply-nested selected file should
        auto-open only down to a meaningful landmark (the app-identifying
        folder, or a recognized media folder), not the full staircase
        down to the file's own parent.

        Both reuse EXISTING canonical location lists rather than a third,
        possibly-drifting copy of these same paths: container_paths is
        exactly FfsAdapter.container_parents() (Data/Application,
        Data/PluginKitPlugin, Shared/AppGroup on iOS; data/data on
        Android) — cur_path one level below one of these IS the app-
        identifying (GUID/bundle-id, or Android package name) folder.
        media_only_paths is FfsAdapter.media_folders() (the scan rules'
        "media_folder" rows: DCIM/PhotoData on iOS, data/media on Android;
        the User Media folder list until it became every scan folder,
        2026-12-12) — cur_path EQUAL to one of these IS the landmark
        itself, not one level below it."""
        container_paths = set(
            self._adapter.container_parents(self.folder_map)) if self._adapter else set()
        media_only_paths = ({p.rstrip('/') for p in self._adapter.media_folders()}
                            - container_paths) if self._adapter else set()
        return container_paths, media_only_paths

    def _rebuild_selected_only_children(self, then=None) -> None:
        """Rebuilds the 'Selected Only' root's own children directly from
        self._selected_only_scope's own path COMPONENTS — never
        enumerates folder_map's other children at ancestor levels (see
        this section's own header comment for the real, measured cost
        that avoids). Cost is proportional only to the scope's own total
        path depth, never overall archive size. Called whenever the
        scope changes, regardless of whether 'Selected Only' is currently
        the visible root, so it's always ready the instant the mode is
        switched on — never touches or rebuilds "/ [Full Filesystem]" at
        all.

        Each ancestor segment on the way to a scope folder gets an item
        whose children are only the ones continuing toward scope folders,
        never its unrelated real siblings (that would defeat the whole
        point of this view). Since 2026-12-05 those items are created only
        where the branch is shown open; a collapsed one holds a placeholder
        that _selected_chain_expand replaces with its chain children (never
        the real folder's), so the cost is what is shown, not the scope. The
        scope folder itself DOES get a real, ordinary lazy-placeholder,
        so its own actual subtree stays fully browsable — matching
        _rebuild_file_view_from_checked's own recursive aggregation. A
        scope folder that happens to be an ANCESTOR of another (rare —
        both explicitly checked independently, checking doesn't cascade
        to descendants by default) gets the real placeholder instead of a
        synthetic child for the deeper one, since it's already reachable
        by ordinary expansion once that placeholder is opened.

        Auto-expansion itself stops at a landmark level (see
        _selected_only_landmark_sets) — every item down to and including
        the scope folder is still reachable (made on opening, or by
        _selected_chain_item for navigation), only whether each one starts
        OPEN is affected. past_landmark tracks
        every path at or below a landmark, independent of creation order
        or whether a given ancestor item was shared with an earlier scope
        path in this same pass (an already-created item still needs its
        own landmark check — it just skips the create step).

        Preserves expand state and the tree's own current selection
        across the rebuild — added 2026-10-05, direct report: every
        tick/untick ANYWHERE in the tree rebuilds this WHOLE branch
        (root.removeRows destroys every existing item), which previously
        reset every ancestor segment back to its bare landmark-folding
        default — discarding any manual expansion the examiner had done
        beyond it, even for a folder completely unrelated to whatever
        was just (un)ticked, and leaving the tree's own selection
        highlight on a now-destroyed item with nothing visibly selected.
        Two fixes, both scoped to the SYNTHETIC ancestor-chain items this
        method itself builds (self._sel_items) — never the real
        content lazily loaded under an already-expanded scope-folder
        leaf, which this same `removeRows` also wipes: restoring THAT
        would mean re-triggering an arbitrarily deep async re-population,
        a materially bigger feature than what was reported. A real,
        already-ticked-but-currently-browsed-deeper folder degrades
        gracefully anyway — the walk below naturally redirects back to
        that scope folder's own top level (still real, still ticked),
        which the examiner can simply re-expand, rather than anything
        crashing or silently vanishing.
        (1) previously_expanded, captured from the OLD tree before it's
        destroyed, re-opens every ancestor item that was manually
        expanded, on top of (never instead of) the landmark-folding
        defaults — except a full_expand leaf, which must never be
        force-expanded here regardless of its prior state (see that
        set's own crash-risk comment below — expanding it schedules an
        async job that can't survive a second rebuild landing before it
        finishes).
        (2) if the tree's own current selection was somewhere under this
        branch, it's restored by path after rebuilding; if that exact
        path no longer exists (it — or an ancestor of it — was the thing
        just removed from scope), walks up to the nearest surviving
        ancestor and navigates there (on_folder_selected), so the
        examiner lands one level up rather than on a stale, orphaned
        view. Never redirects to the synthetic root itself (not a real,
        navigable folder) — if not even the top-level single-segment
        ancestor survives, nothing further happens here; the caller's
        own existing empty-scope handling (turning "Selected only" off)
        takes over in that case."""
        self._selected_only_tree_stale = False
        root = self._selected_root_item
        if then is not None:
            self._sel_plan_then = getattr(self, '_sel_plan_then', []) + [then]
        if root is None:
            self._selected_only_run_then()
            return
        container_paths, media_only_paths = self._selected_only_landmark_sets()
        # The plan (which chain items exist, which scope folders get a real
        # placeholder, what is past a landmark) is worked out off the window
        # (_selected_only_plan): it covers every scope folder, ~100,000 on a
        # phone with 300,000 pictures (1.07 s of frozen window, 2026-12-05).
        # Items are made on the window when it lands, only where the branch
        # is shown open; *then* runs after (e.g. carrying the selection
        # over). Only the newest request lands.
        self._sel_plan_pending = True

        def failed(msg):
            self._sel_plan_pending = False
            startup_log.message('error', f"Selected Only tree could not be built: {msg}")
            self._selected_only_run_then()
        off_window.run('selected only tree', _selected_only_plan, self._selected_only_scope,
                       self.folder_map, container_paths, media_only_paths,
                       done=self._selected_only_apply, failed=failed,
                       still_valid=lambda: self._selected_root_item is root)

    def _selected_only_run_then(self) -> None:
        thens, self._sel_plan_then = getattr(self, '_sel_plan_then', []), []
        for fn in thens:
            fn()

    def _selected_only_apply(self, plan) -> None:
        """Build the "Selected Only" branch from its plan (_selected_only_plan,
        made off the window): see _rebuild_selected_only_children."""
        self._sel_plan_pending = False
        root = self._selected_root_item
        top, chain, full_expand, past_landmark = plan

        # Capture "before" state — the old tree is about to be destroyed.
        previously_expanded: set[str] = set()
        _stack = [root]
        while _stack:
            _item = _stack.pop()
            if _item is not root:
                _p = _item.data(Qt.ItemDataRole.UserRole)
                if (_p and _p != _TREE_PLACEHOLDER
                        and self.tree_view.isExpanded(self.tree_model.indexFromItem(_item))):
                    previously_expanded.add(_p)
            for _row in range(_item.rowCount()):
                _stack.append(_item.child(_row))

        current_path = None
        _cur_idx = self.tree_view.currentIndex()
        if _cur_idx.isValid():
            _cur_item = self.tree_model.itemFromIndex(_cur_idx)
            if _cur_item is not None and self._tree_item_root_is_selected_only(_cur_item):
                _data = _cur_item.data(Qt.ItemDataRole.UserRole)
                if _data and _data != _TREE_PLACEHOLDER:
                    current_path = _data

        self._sel_chain = chain
        self._sel_full_expand = full_expand
        self._sel_items = {'': root}
        to_expand: list = []

        def opens(path: str) -> bool:
            # full_expand leaves are never opened here (see below)
            return path in chain and (path not in past_landmark
                                      or path in previously_expanded)

        self.tree_model.blockSignals(True)
        try:
            root.removeRows(0, root.rowCount())
            if top == ['']:
                # The root itself is ticked: show its real top-level
                # folders under "Selected Only", each loading on expand
                # like the full tree. A placeholder here would hang off
                # the "Selected Only" header itself, whose UserRole is
                # _SELECTED_ROOT_MARKER, not a folder, so expanding it
                # found no children: the branch showed one blank row.
                pending_root_job = self._tree_pending_jobs.get('')
                self._populate_tree_children_batched(root, '', synchronous=True)
                if pending_root_job is not None:
                    # The full tree's own '' job, if one was mid-flight.
                    self._tree_pending_jobs.setdefault('', pending_root_job)
                # Known to the selection restore below, and left
                # collapsed (they load on expand, like the full tree).
                for _r in range(root.rowCount()):
                    _top = root.child(_r)
                    _top_path = _top.data(Qt.ItemDataRole.UserRole)
                    if _top_path:
                        self._sel_items[_top_path] = _top
                        full_expand.add(_top_path)
            else:
                stack = ['']
                while stack:
                    path = stack.pop()
                    for child_path, child in self._selected_chain_make_children(
                            self._sel_items[path], path, opens):
                        if opens(child_path):
                            to_expand.append(child)
                            stack.append(child_path)
        finally:
            self.tree_model.blockSignals(False)
        # A real, confirmed Qt quirk, found 2026-10-05 while testing expand-
        # state restoration specifically against a SECOND (or later) call to
        # this method in the same session — not something the original
        # landmark-folding feature's own first-build-only testing had ever
        # exercised: blockSignals above suppresses the rowsRemoved/
        # rowsInserted notifications QTreeView normally relies on to keep
        # its own internal layout/geometry cache in sync, so after a
        # destroy-and-rebuild, every expand() call below silently fails to
        # register (isExpanded() immediately reads back False) until the
        # view is told to recompute its layout. doItemsLayout() forces
        # exactly that, confirmed directly to fix it — without this call,
        # isExpanded() comes back False for 'data' then 'data/data' then
        # the landmark item (data/data/ch.protonmail.android) in a real
        # second-rebuild test; with it, all three correctly stick.
        self.tree_view.doItemsLayout()
        self.tree_view.expand(self.tree_model.indexFromItem(root))
        # Only chain items are opened here, never a scope folder's own leaf
        # item (full_expand): it carries a REAL, ordinary lazy placeholder,
        # and expanding it here would fire Qt's own `expanded` signal
        # straight into _on_tree_item_expanded, which schedules an ASYNC
        # _populate_tree_children_batched call for THIS item. A real,
        # confirmed crash risk: if the scope changes again (a further
        # checkbox click) before that async job runs, this whole 'Selected
        # Only' subtree gets torn down by this same method's own
        # root.removeRows() above, and the stale job then tries to append a
        # row to an already-deleted QStandardItem ("Internal C++ object
        # (QStandardItem) already deleted", reproduced before that fix).
        # Left collapsed instead — expanding it later by an ordinary user
        # click is completely safe. Deliberately unconditional — NEVER
        # force-expanded here even if it was previously_expanded. An item
        # at or below the app-id/media-folder landmark (past_landmark,
        # 2026-10-03) is left collapsed too, unless the examiner had opened
        # it before (previously_expanded, 2026-10-05).
        for item in to_expand:
            self.tree_view.expand(self.tree_model.indexFromItem(item))

        # Restore or redirect the tree's own current selection — see
        # this method's own docstring, point (2).
        if current_path is not None:
            _item = self._selected_chain_item(current_path)
            if _item is not None:
                self.tree_view.setCurrentIndex(self.tree_model.indexFromItem(_item))
            else:
                _parts = [p for p in current_path.split('/') if p]
                while len(_parts) > 1:
                    _parts.pop()
                    _ancestor_item = self._selected_chain_item('/'.join(_parts))
                    if _ancestor_item is not None:
                        _idx = self.tree_model.indexFromItem(_ancestor_item)
                        self.tree_view.setCurrentIndex(_idx)
                        self.on_folder_selected(_idx)
                        break
        self._selected_only_run_then()

    def _selected_chain_make_children(self, item, path: str, opens=None) -> list:
        """Create *item*'s chain children in the "Selected Only" branch (from
        the plan _rebuild_selected_only_children made): [(path, item)]. A
        child that is a scope folder with subfolders gets the real lazy
        placeholder (its own subtree is browsable); a chain child gets a
        placeholder for its own chain children unless *opens* says it is
        built open now (the caller then builds it)."""
        made = []
        chain, full_expand = self._sel_chain, self._sel_full_expand
        for child_path in chain.get(path, ()):
            child = QStandardItem(self._tree_label(child_path))
            child.setData(child_path, Qt.ItemDataRole.UserRole)
            child.setEditable(False)
            if child_path in self.folder_map:
                child.setCheckable(True)
                child.setCheckState(self._tree_check_state_for(child_path))
                self._research_tree_style(child, child_path)
            if child_path in full_expand or (
                    child_path in chain and not (opens and opens(child_path))):
                placeholder = QStandardItem()
                placeholder.setData(_TREE_PLACEHOLDER, Qt.ItemDataRole.UserRole)
                placeholder.setEditable(False)
                child.appendRow(placeholder)
            item.appendRow(child)
            self._sel_items[child_path] = child
            made.append((child_path, child))
        return made

    def _selected_chain_expand(self, item) -> bool:
        """If *item* is a collapsed chain item of the current "Selected
        Only" branch holding only its placeholder, replace that with its
        chain children (never the real folder's other children) and return
        True; False for any other item (the caller loads real children)."""
        path = item.data(Qt.ItemDataRole.UserRole)
        if (not isinstance(path, str) or path not in getattr(self, '_sel_chain', {})
                or self._sel_items.get(path) is not item):
            return False
        if item.rowCount() == 1 and item.child(0).data(Qt.ItemDataRole.UserRole) == _TREE_PLACEHOLDER:
            item.removeRow(0)
            self._selected_chain_make_children(item, path)
        return True

    def _selected_chain_item(self, path: str):
        """The "Selected Only" item for *path*, creating the collapsed chain
        items on the way to it if needed (not expanded); None if *path* is
        not in the branch."""
        items = getattr(self, '_sel_items', {})
        if path in items:
            return items[path]
        parts = [p for p in path.split('/') if p]
        cur = ''
        for part in parts:
            parent = cur
            cur = f"{cur}/{part}" if cur else part
            if cur not in items:
                parent_item = items.get(parent)
                if parent_item is None or not self._selected_chain_expand(parent_item):
                    return None
                if cur not in items:
                    return None
        return items.get(path)

    def _apply_selected_only_visibility(self) -> None:
        """Instantly switches which of the two top-level tree roots is
        shown — via QTreeView.setRowHidden, never a rebuild of either
        one. Both rows always exist in the model once an archive is
        loaded (see reload_tree_entirely/_rebuild_selected_only_children)
        — this only ever changes which is VISIBLE."""
        if self._fs_root_item is None or self._selected_root_item is None:
            return
        self.tree_view.setRowHidden(self._fs_root_item.row(), QModelIndex(),
                                    self._selected_only_mode)
        self.tree_view.setRowHidden(self._selected_root_item.row(), QModelIndex(),
                                    not self._selected_only_mode)

    def _apply_selected_only(self, enabled: bool) -> None:
        """Flips 'Selected only' mode and instantly swaps which tree root
        is visible — the one place every trigger (the manual checkbox,
        automatic tab-switch behavior, and scope changes while already
        on) funnels through, so the checkbox's own visual state and
        what's actually shown can never drift apart.

        Carries the currently-selected item across every REAL transition
        — see _carry_over_tree_selection's own docstring for the exact
        "same path if it exists there, else nothing" rule. Not a
        transition (enabled already matches the current mode, e.g.
        _sync_selected_only_after_scope_change's own "just refresh"
        calls) skips this entirely, so a redundant call never disturbs
        whatever's already correctly selected."""
        transitioning = enabled != self._selected_only_mode
        if transitioning:
            self._save_tree_selection_for_carryover()
        self._selected_only_mode = enabled
        self._selected_only_chk.blockSignals(True)
        self._selected_only_chk.setChecked(enabled)
        self._selected_only_chk.blockSignals(False)
        self._apply_selected_only_visibility()
        carry = (lambda: self._carry_over_tree_selection(enabled)) if transitioning else None
        if enabled and getattr(self, '_selected_only_tree_stale', False):
            # Deferred by _sync_selected_only_after_scope_change while hidden;
            # built now (off the window), the selection carried over once
            # it is in.
            self._rebuild_selected_only_children(then=carry)
        elif carry is not None:
            if enabled and getattr(self, '_sel_plan_pending', False):
                self._sel_plan_then = getattr(self, '_sel_plan_then', []) + [carry]
            else:
                carry()

    def _save_tree_selection_for_carryover(self) -> None:
        """Records whichever real folder path is currently selected (if
        any — filtering out the placeholder/root-marker sentinels), right
        BEFORE a real 'Selected only' transition — the first half of the
        carry-over rule described in _carry_over_tree_selection's own
        docstring. Originally (2026-09-26) a single shared "what was just
        selected" value, deliberately simplifying away an earlier same-
        day per-branch-memory design — also ALSO records it into
        self._tree_last_selected_path_by_branch, keyed by
        self._selected_only_mode's CURRENT value (the branch being left,
        since this runs before that flag flips) — re-added 2026-10-09,
        direct request, as a fallback for when a straight carry-over
        isn't possible: "if no folder was selected in the other view or
        that folder does not exist in the folder you are going to[,] it
        will go back to the previously selected folder." Both values
        updated together from the exact same read, so they can never
        drift apart."""
        idx = self.tree_view.currentIndex()
        path = None
        if idx.isValid():
            item = self.tree_model.itemFromIndex(idx)
            if item is not None:
                data = item.data(Qt.ItemDataRole.UserRole)
                if data is not None and data not in (_TREE_PLACEHOLDER, _SELECTED_ROOT_MARKER):
                    path = data
        self._tree_last_selected_path = path
        if path is not None:
            self._tree_last_selected_path_by_branch[self._selected_only_mode] = path

    def _carry_over_tree_selection(self, now_selected_only: bool) -> None:
        """Called right after the OTHER branch becomes visible. Tries, in
        order:
          1. The SAME path that was selected just before the switch
             (self._tree_last_selected_path), if it exists in the branch
             now shown — e.g. switching into 'Selected only' with a
             folder that's genuinely still part of the current scope.
          2. Failing that (nothing was selected before the switch, or
             that exact path isn't part of this branch), THIS branch's
             own independently-remembered last selection
             (self._tree_last_selected_path_by_branch), if it's still
             valid — added 2026-10-09, direct request, so switching back
             to a branch lands where the examiner last actually was in
             IT specifically, rather than always landing on nothing just
             because the carry-over candidate didn't apply here.
          3. Selects NOTHING — the original rule's own final fallback,
             unchanged.
        Deliberately does NOT call on_folder_selected/navigate_tree_to_
        path's own tail: this only restores the TREE's own selection, it
        never re-triggers a file-table reload — self._view_path (and
        what the File Browser actually shows) was never changed by this
        toggle in the first place."""
        root_item = self._selected_root_item if now_selected_only else None

        def _try_select(path: str | None) -> bool:
            if not path:
                return False
            item = self._expand_walk_to_path(path, root_item=root_item)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == path:
                idx = self.tree_model.indexFromItem(item)
                # setCurrentIndex alone drives scrolling — see
                # _on_tree_current_changed.
                self.tree_view.setCurrentIndex(idx)
                self._tree_last_selected_path_by_branch[now_selected_only] = path
                return True
            return False

        if _try_select(self._tree_last_selected_path):
            return
        if _try_select(self._tree_last_selected_path_by_branch.get(now_selected_only)):
            return
        self.tree_view.setCurrentIndex(QModelIndex())

    def _on_recent_context_menu(self, point):
        view = self.archive_dropdown.view()
        index = view.indexAt(point)
        if not index.isValid():
            return
        row = index.row()
        path = self.archive_dropdown.itemData(row)
        if not path:
            return
        menu = QMenu(self)
        act = QAction("Remove from recent list", self)
        act.triggered.connect(partial(self._remove_recent, path))
        menu.addAction(act)
        menu.exec(view.viewport().mapToGlobal(point))

    # ── ffs_archives helpers ──────────────────────────────────────────────────

    def _archives_file_path(self) -> str:
        """Return the path to ffs_archives.json — in case root if set, else config/."""
        prefs = _load_prefs()
        root = prefs.get('case_data_root', '').strip()
        if root and os.path.isdir(root):
            return os.path.join(root, 'ffs_archives.json')
        return FFS_ARCHIVES_FILE

    def _load_ffs_archives(self) -> list:
        """Load and return the merged, sorted archive list.

        If a case root is configured, scans it for case folders not already in
        the JSON (identified by the presence of caseresults.db) and adds them,
        reading the zip path from the DB.  Entries whose case_dir no longer
        exists are removed.  Result is sorted by last_opened descending.
        """
        archives_path = self._archives_file_path()
        stored: list = _load_json_file(archives_path, [])

        # Also try the old config location if we moved to case root
        if archives_path != FFS_ARCHIVES_FILE:
            old = _load_json_file(FFS_ARCHIVES_FILE, [])
            known_dirs = {e.get('case_dir') for e in stored}
            for e in old:
                if e.get('case_dir') and e['case_dir'] not in known_dirs:
                    stored.append(e)

        by_case_dir: dict = {e['case_dir']: e for e in stored if e.get('case_dir')}

        # Scan case root for any case folders not already in the list
        prefs = _load_prefs()
        root = prefs.get('case_data_root', '').strip()
        if root and os.path.isdir(root):
            # scandir caches the is_dir result per entry — one directory pass
            # instead of a stat call per name (matters on network case roots).
            with os.scandir(root) as it:
                dir_entries = [e for e in it if e.is_dir()]
            for dir_entry in dir_entries:
                case_dir = dir_entry.path
                if case_dir in by_case_dir:
                    continue
                db_path = os.path.join(case_dir, 'caseresults.db')
                if not os.path.exists(db_path):
                    continue
                # Found a case folder — try to read zip_path from DB
                zip_path = ''
                try:
                    with closing(_open_results_db(case_dir)) as db:
                        rows = load_device_info(db)
                    zip_path = next(
                        (data for field, data, _src in rows if field == 'zip_path'), '')
                except Exception:
                    pass
                entry: dict = {'case_dir': case_dir}
                if zip_path:
                    entry['path'] = zip_path
                by_case_dir[case_dir] = entry

        # Drop entries whose case_dir no longer exists
        result = [e for e in by_case_dir.values() if os.path.isdir(e.get('case_dir', ''))]

        # Sort according to preference
        sort_order = prefs.get('case_sort_order', 'recent')
        if sort_order == 'alphabetical':
            def _alpha_key(e):
                label = e.get('label', '')
                return (label or os.path.basename(e.get('case_dir', '')) or e.get('path', '')).lower()
            result.sort(key=_alpha_key)
        else:
            result.sort(key=lambda e: e.get('last_opened', ''), reverse=True)
        return result

    def _migrate_device_labels(self):
        """One-time migration: copy labels from the old device_labels.json into
        ffs_archives entries, then delete the file."""
        old_file = 'device_labels.json'
        if not os.path.exists(old_file):
            return
        try:
            with open(old_file, 'r', encoding='utf-8') as f:
                old_labels: dict = json.load(f)
        except Exception:
            return
        changed = False
        for entry in self._ffs_archives:
            p = entry.get('path', '')
            if p and not entry.get('label') and p in old_labels:
                entry['label'] = old_labels[p]
                changed = True
        if changed:
            self._save_ffs_archives()
        try:
            os.remove(old_file)
        except OSError:
            pass

    def _archive_entry(self, path: str) -> dict | None:
        """Return the archive entry for *path*, or None if not present."""
        for e in self._ffs_archives:
            if e.get('path') == path:
                return e
        return None

    def _save_ffs_archives(self):
        """Persist the in-memory _ffs_archives list to disk."""
        try:
            with open(self._archives_file_path(), 'w', encoding='utf-8') as f:
                json.dump(self._ffs_archives, f, indent=2)
        except OSError:
            pass

    def _upsert_archive(self, path: str, case_dir: str | None = None):
        """Update or insert an archive entry, stamping last_opened and moving to front."""
        existing = self._archive_entry(path)
        existing_label = existing.get('label', '') if existing else ''
        existing_case  = existing.get('case_dir', '') if existing else ''
        self._ffs_archives = [e for e in self._ffs_archives if e.get('path') != path]
        entry: dict = {
            'path':        path,
            'last_opened': datetime.now(tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S'),
        }
        if case_dir is not None:
            entry['case_dir'] = case_dir
        elif existing_case:
            entry['case_dir'] = existing_case
        if existing_label:
            entry['label'] = existing_label
        self._ffs_archives.insert(0, entry)
        self.recent_paths = [e['path'] for e in self._ffs_archives]
        self._save_ffs_archives()

    def _remove_recent(self, path):
        self._ffs_archives = [e for e in self._ffs_archives if e.get('path') != path]
        self.recent_paths = [e['path'] for e in self._ffs_archives]
        self._save_ffs_archives()
        self.update_dropdown_ui()

    def save_recent_list(self, path):
        if not self._archive_entry(path):
            self._upsert_archive(path, self._case_dir)
        self.update_dropdown_ui()

    def _fetch_and_store_label(self, path):
        entry      = self._archive_entry(path)
        has_label  = bool(entry and entry.get('label'))
        has_db_info = False
        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    has_db_info = bool(load_device_info(db))
            except Exception:
                pass
        if has_label and has_db_info:
            self._update_os_coverage_banner()
            return

        # Reading device info opens the zip — run it off the GUI thread.
        # partial binds the context up front; the signal appends (fields, label).
        # A case-open job on the one case-open lane (the tree waits for it),
        # with the case's own adapter: see _read_device_info.
        case_dir, adapter = self._case_dir, getattr(self, '_adapter', None)
        fut = _CASE_OPEN_POOL.submit(_read_device_info, path, case_dir, adapter)
        self._track_load_job('device information', fut)
        metadata = self.full_metadata

        def _poll():
            if self.full_metadata is not metadata:
                return
            if not fut.done():
                QTimer.singleShot(50, _poll)
                return
            try:
                fields, label = fut.result()
            except Exception:
                fields, label = [], ''
            self._on_device_info_ready(path, case_dir, has_db_info, has_label, fields, label)
        QTimer.singleShot(50, _poll)

    def _on_device_info_ready(self, path, case_dir, has_db_info, has_label,
                              fields, label):
        if case_dir:
            try:
                with closing(_open_results_db(case_dir)) as db:
                    if fields and not has_db_info:
                        save_device_info(db, fields)
                    # Always record which archive this case folder belongs to
                    upsert_device_info_field(db, 'zip_path', path, 'archive')
            except Exception:
                pass
        entry = self._archive_entry(path)
        if entry is not None and not has_label:
            entry['label'] = label
            self._save_ffs_archives()
            self.update_dropdown_ui()
        # iOS version may only now be known — recheck research staleness colors
        self._refresh_research_styling()
        if case_dir == self._case_dir:
            self._update_os_coverage_banner(fields if fields else None)

    def _missing_ut_count(self) -> int:
        """GrayKey entries with no UT block (graykey._parse_entry marks
        them no_ut), counted once per loaded metadata."""
        meta = getattr(self, 'full_metadata', None) or {}
        adapter = getattr(self, '_adapter', None)
        if not meta or adapter is None or adapter.format != adapter.FORMAT_GRAYKEY:
            return 0
        cached = getattr(self, '_missing_ut_cache', None)
        if cached and cached[0] is meta:
            return cached[1]
        # not a loop over every entry: that built each one from the file
        # table on the window thread, 14-35 s at every case open on Windows
        # (B-93, B-95, B-96)
        n = _ft_count_flag(meta, 'no_ut')
        self._missing_ut_cache = (meta, n)
        return n

    def _update_os_coverage_banner(self, fields=None) -> None:
        """Warn when this extraction's OS version is outside the versions
        whose evidence locations were checked (os_coverage.py). *fields*:
        device-info rows; read from the case when not given."""
        banner = getattr(self, '_os_coverage_banner', None)
        if banner is None:
            return
        if not self._case_dir or not getattr(self, 'folder_map', None):
            banner.setVisible(False)
            return
        if fields is None:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    fields = load_device_info(db)
            except Exception:
                fields = []
        platform = 'Android' if self._is_android_archive() else 'iOS'
        version = os_coverage.version_of(fields, platform)
        coverage = os_coverage.warning(platform, version)
        # The locations warning is the last line of Jump to ▾, in red
        # (_show_jump_menu): it is about those locations (owner 2026-12-12).
        self._os_coverage_menu = ((os_coverage.short_warning(platform, version), coverage)
                                  if coverage else None)
        missing = _gk_missing_ut_warning(self._missing_ut_count())
        self._os_coverage_shown = "\n".join(x for x in (missing, coverage) if x) or None
        if missing:
            self._set_header_banner(banner, _gk_missing_ut_short(self._missing_ut_count()),
                                    missing, "#e07b00")
        else:
            banner.setVisible(False)
            self._refresh_banner_seps()

    def _set_header_banner(self, label, short: str, full: str, color: str) -> None:
        """One item of the header row: *short* shown, *full* as its tooltip
        and in the box a click opens (_show_header_banner_detail)."""
        import html
        label.setStyleSheet(f"color: {color}; font-weight: bold; font-size: 12px; padding: 2px 6px;")
        label.setText(f'<a href="detail" style="color: {color}; text-decoration: none;">'
                      f'{html.escape(short)}</a>')
        label.setProperty("full_text", full)
        label.setToolTip(full + "\n\nClick for details.")
        label.setVisible(True)
        self._refresh_banner_seps()

    def _refresh_banner_seps(self) -> None:
        """A separator only between two shown items of the header row."""
        seps = getattr(self, '_banner_seps', None)
        if not seps:
            return
        shown = [self._timestamp_mode_banner.isVisibleTo(self),
                 self._header_scan_banner.isVisibleTo(self),
                 self._os_coverage_banner.isVisibleTo(self)]
        seps[0].setVisible(shown[0] and (shown[1] or shown[2]))
        seps[1].setVisible(shown[2] and (shown[0] or shown[1]))

    def _show_header_banner_detail(self, label, title: str) -> None:
        QMessageBox.information(self, title, label.property("full_text") or label.toolTip())

    def _entry_display(self, entry: dict, prefs: dict) -> str:
        """Build the display string for one archive entry using slot preferences."""
        p  = entry.get('path', '')
        cd = entry.get('case_dir', '')
        if not p:
            label = entry.get('label', '')
            name  = os.path.basename(cd) if cd else '?'
            prefix = f"{label}  —  " if label else ""
            return f"[case folder only]  {prefix}{name}"
        return _format_archive_entry(entry, prefs)

    def update_dropdown_ui(self):
        prefs = _load_prefs()
        self.archive_dropdown.blockSignals(True)
        self.archive_dropdown.clear()
        # Header item — always index 0, not selectable
        self.archive_dropdown.addItem("Cases")
        # module-level names, not imports here: in the built exe every import
        # statement runs PySide's import hook, which waited for Python's lock
        # beside a busy case-open worker (0.44 s of frozen window, 2026-12-06)
        model = self.archive_dropdown.model()
        assert isinstance(model, QStandardItemModel)
        item = model.item(0)
        item.setFlags(item.flags() & ~(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled))
        for entry in self._ffs_archives:
            p  = entry.get('path', '')
            cd = entry.get('case_dir', '')
            display = self._entry_display(entry, prefs)
            self.archive_dropdown.addItem(display, userData=p or cd)
        self.archive_dropdown.setCurrentIndex(0)
        self.archive_dropdown.blockSignals(False)
        # Re-select the currently loaded archive if any
        if self.zip_path:
            for i in range(1, self.archive_dropdown.count()):
                if self.archive_dropdown.itemData(i) == self.zip_path:
                    self.archive_dropdown.setCurrentIndex(i)
                    break

    def _populate_recent_menu(self):
        prefs = _load_prefs()
        self._recent_menu.clear()
        if not self._ffs_archives:
            empty_act = QAction("No cases found", self)
            empty_act.setEnabled(False)
            self._recent_menu.addAction(empty_act)
            return
        for entry in self._ffs_archives:
            p = entry.get('path', '')
            display = self._entry_display(entry, prefs)
            act = QAction(display, self)
            act.setEnabled(bool(p))
            if p:
                act.triggered.connect(partial(self.start_loading, p))
            self._recent_menu.addAction(act)
        self._recent_menu.addSeparator()
        clear_act = QAction("Clear List", self)
        clear_act.triggered.connect(self._clear_recent_list)
        self._recent_menu.addAction(clear_act)

    def _clear_recent_list(self):
        self._ffs_archives.clear()
        self.recent_paths.clear()
        self._save_ffs_archives()
        self.update_dropdown_ui()

    def _retire_worker(self, worker):
        """Stop a QThread without blocking the GUI.

        Disconnects all its signals (so stale results are ignored), requests a
        stop, and keeps a reference until the thread actually finishes — Qt
        aborts if a running QThread is garbage-collected.  Use this instead of
        stop()+wait() when the worker may take seconds to notice the stop
        (e.g. a thumbnail worker inside an ffmpeg call).
        """
        if worker is None or not worker.isRunning():
            return
        # worker.disconnect() with no arguments raises TypeError in PySide6 —
        # it does not disconnect anything (silently swallowed here before,
        # meaning stale signals were never actually being ignored). Disconnect
        # each declared Signal explicitly instead.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for name in dir(type(worker)):
                if isinstance(getattr(type(worker), name, None), Signal):
                    try:
                        getattr(worker, name).disconnect()
                    except (RuntimeError, TypeError):
                        pass
        if hasattr(worker, 'stop'):
            worker.stop()
        else:
            worker.requestInterruption()
        self._retired_workers.append(worker)
        worker.finished.connect(partial(self._reap_retired_worker, worker))

    def _release_worker(self, worker):
        """Let go of a QThread whose results are in (or no longer wanted)
        without Python freeing it before its thread has ended: its result
        signal is sent from inside run(), so the thread is often still
        running when the handler drops the last reference, and Qt aborts
        ("QThread: Destroyed while thread '' is still running": Windows,
        LevelDB indexing, 2026-11-19). Kept in _retired_workers until
        finished, like _retire_worker, but not asked to stop."""
        if worker is None:
            return
        try:
            running = worker.isRunning()
        except RuntimeError:            # already deleted on the C++ side
            return
        if running:
            self._retired_workers.append(worker)
            worker.finished.connect(partial(self._reap_retired_worker, worker))

    def _reap_retired_worker(self, worker):
        try:
            self._retired_workers.remove(worker)
        except ValueError:
            pass
        worker.deleteLater()

    def _stop_all_workers(self):
        """Stop every background QThread gracefully before the window closes.

        Qt aborts with SIGABRT if QThread is destroyed while still running, so
        all workers must be stopped before Python tears down Qt objects.
        Safe to call more than once (closeEvent + atexit both call it).
        """
        if getattr(self, '_workers_stopped', False):
            return
        self._workers_stopped = True

        # MCP server first — it's a daemon thread, but stopping it here means
        # no AI client can read the case mid-teardown.
        try:
            ctl = getattr(self, '_mcp_controller', None)
            if ctl is not None:
                ctl.stop()
        except Exception:
            pass

        def _stop(worker, method='quit'):
            try:
                if worker is None or not worker.isRunning():
                    return
                getattr(worker, method)()
                worker.wait(2000)
            except Exception:
                pass

        _stop(getattr(self, 'worker', None))
        _stop(getattr(self, '_scan_worker', None))
        _stop(getattr(self, '_single_scan_worker', None))
        _stop(getattr(self, '_hex_worker', None))
        _stop(getattr(self, '_device_info_worker', None))
        _stop(getattr(self, '_thumb_worker', None), method='stop')
        _stop(getattr(self, '_media_page_prefetch_worker', None), method='stop')
        _stop(getattr(self, '_art_media_thumb_worker', None), method='stop')
        try:
            import video_decode
            video_decode.shutdown()      # its worker processes (B-86)
            import thumb_decode
            thumb_decode.shutdown()      # the thumbnail worker processes (F-177)
        except Exception:
            pass
        self._timeline_stop_worker()
        # Keyword Search's workers, the Unified Log search among them: a
        # running QThread destroyed with the window aborts Qt, and a search's
        # ffs-unified-log process would be left running (B-100).
        try:
            self._stop_keyword_search()
        except Exception:
            pass
        _stop(getattr(self, 'ex_worker', None), method='cancel')
        _stop(getattr(self, '_sql_preview_worker', None), method='requestInterruption')
        _stop(getattr(self, '_single_file_embedded_worker', None))
        _stop(getattr(self, '_leveldb_index_worker', None), method='requestInterruption')
        for w in list(getattr(self, '_retired_workers', [])):
            # Real, pre-existing bug found 2026-09-24 while verifying the
            # Media Browser's own worker restarts (a page load, or its
            # own next-page background prefetch, each retires/restarts a
            # ThumbnailWorker — see MediaViewerMixin._load_media_page/
            # _prefetch_next_page — so _retired_workers is populated far
            # more often than before this feature existed, making this
            # loop run on close far more routinely than it used to):
            # `_stop(w, has_stop=hasattr(w, 'stop'))` passed a keyword
            # `_stop()`'s own signature (`worker, method='quit'`) doesn't
            # accept at all, raising TypeError inside a Qt eventFilter/
            # closeEvent call chain on EVERY close where a retired worker
            # was present. Fixed to actually pick the right method name,
            # which the variable name (`has_stop`) suggests was the
            # original intent.
            _stop(w, method='stop' if hasattr(w, 'stop') else 'quit')
        # SqlHitInterpretWorker instances (app/keyword_search.py) — kept in
        # a dict, not a single attribute, since more than one "Interpret as
        # SQL Record" click can be in flight at once. Each normally finishes
        # in single-digit-to-tens of milliseconds, well inside the same
        # 2-second wait() budget every other worker here already gets.
        for w in list(getattr(self, '_sql_interpret_workers', {}).values()):
            _stop(w)

    def closeEvent(self, event):
        # Gone from the screen first: stopping the workers waits for them
        # (a Timeline build up to 1.8 s on 2.9 million entries, 2026-12-05),
        # which on a shown window is a frozen window.
        self.hide()
        self._stop_all_workers()
        self._clear_sqlite_preview()
        self._clear_segb_preview()
        super().closeEvent(event)


def _qt_message_handler(msg_type, context, message):
    if "qt.text.font.db" in (context.category or "") and "OpenType support missing" in message:
        return
    if msg_type == QtMsgType.QtWarningMsg:
        startup_log.message('warning', f"Qt warning: {message}")
    elif msg_type in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        startup_log.message('error', f"Qt error: {message}")

if __name__ == "__main__":
    # Must run before any process is spawned (and is essential under PyInstaller,
    # where a spawned child re-launches the exe — freeze_support reroutes it to
    # the worker target instead of opening another GUI window).
    import multiprocessing
    multiprocessing.freeze_support()
    # GIL hand-over: every SQLite call, file read or frozen-build import
    # on the GUI thread releases the GIL, and while a background thread
    # runs Python (case open: the zip index build, snapshot unpack,
    # search index) the GUI thread waits a whole switch interval to get
    # it back. On Windows CPython waits in whole milliseconds and the
    # timer rounds the default 5 ms up to ~15 ms; below 1 ms it asks at
    # once. Measured: 10 case-DB opens on the GUI thread beside one busy
    # thread took 4.2 s at 5 ms (and at 1 ms), 0.03 s at 0.5 ms; in the
    # v0.50.15 exe this was a 3.3 s freeze in on_metadata_ready. Cost:
    # two CPU-bound Python threads together ran ~15% slower.
    # On every platform since 2026-11-18: with the default 5 ms the Mac
    # showed 1-2.3 s window freezes at a 2.5M-entry reopen, at 0.5 ms
    # none over 0.3 s (6 reopens, IOS17 and the synthetic iPhone).
    sys.setswitchinterval(0.0005)
    if sys.platform == "darwin":
        # Dev runs from the bare interpreter inherit Python.app's bundle, so the
        # Dock and menu bar say "Python". Patch the in-memory bundle info before
        # Qt registers with the system. Bundled .app builds don't need this.
        try:
            from Foundation import NSBundle
            _info = (NSBundle.mainBundle().localizedInfoDictionary()
                     or NSBundle.mainBundle().infoDictionary())
            if _info is not None:
                _info["CFBundleName"] = "FFS Explorer"
                _info["CFBundleDisplayName"] = "FFS Explorer"
        except Exception:
            pass
    # Startup log (app/startup_log.py) — the Windows build has no console, so
    # without this a stalled or failed start leaves no trace at all.
    startup_log.setup()
    qInstallMessageHandler(_qt_message_handler)
    # Before the QApplication: the web engine is sealed off from the network
    # and the cache-replay scheme registered (app/cache_replay.py).
    try:
        import cache_replay
        cache_replay.prepare_web_engine()
    except Exception as exc:
        startup_log.message('error', f'cache replay setup failed: {exc}')
    startup_log.step('creating QApplication')
    app = QApplication(sys.argv)
    startup_log.step("QApplication ready")
    app.setApplicationName("FFS Explorer")
    # With the version (app/version.py): Qt appends " - <display name>" to a
    # window title unless the title IS the display name, so the main window
    # (same text) reads "FFS Explorer v0.50.23" once, and dialogs read e.g.
    # "Process Case - FFS Explorer v0.50.23". applicationName stays plain.
    from version import window_title as _window_title
    app.setApplicationDisplayName(_window_title())
    app.setWindowIcon(QIcon(resource_path(os.path.join("resources", "icon.png"))))
    if os.environ.get('FFS_STALL_DEBUG'):
        # Main-thread stall detector: a 50 ms heartbeat that reports whenever
        # the event loop couldn't tick for >150 ms.
        _hb = {'last': time.monotonic()}
        def _stall_tick():
            now = time.monotonic()
            gap_ms = (now - _hb['last']) * 1000
            if gap_ms > 150:
                print(f"[stall] {gap_ms:.0f} ms", file=sys.stderr)
            _hb['last'] = now
        _stall_timer = QTimer()
        _stall_timer.timeout.connect(_stall_tick)
        _stall_timer.start(50)
        # Full garbage-collection passes over 50 ms, so a [stall] line can
        # be matched to one (a pass blocks every thread, the GUI included).
        _gc_start = {}
        def _gc_cb(phase, info):
            if info.get('generation') != 2:
                return
            if phase == 'start':
                _gc_start['t'] = time.perf_counter()
            elif 't' in _gc_start:
                ms = (time.perf_counter() - _gc_start.pop('t')) * 1000
                if ms > 50:
                    print(f"[gc] full pass {ms:.0f} ms", file=sys.stderr)
        gc.callbacks.append(_gc_cb)
    try:
        _apply_worker_processes()
        stage_timing.ENABLED = bool(_load_prefs().get('performance_log', True))
        startup_log.step("worker processes configured")
    except Exception:
        pass
    startup_log.step('building main window')
    window = FastZipBrowser()
    startup_log.step('main window built')
    app.aboutToQuit.connect(startup_log.quitting)
    app.aboutToQuit.connect(window._stop_all_workers)
    atexit.register(window._stop_all_workers)  # runs before Qt's atexit on exception exit
    window.show()
    startup_log.step("main window show() called")
    QTimer.singleShot(0, startup_log.window_shown)
    # The parser scripts' first load (imports) off the window, before any
    # case opens: at case open it froze the window 0.66 s (B-99).
    try:
        import artifact_runner
        artifact_runner.preload_in_background()
        # every pool thread started now, not on a case-open submit
        import media_viewer as _mv
        off_window.warm_pools(_BG_POOL, _CASE_OPEN_POOL, _mv._USER_MEDIA_POOL)
        off_window._ensure_started()
    except Exception:
        pass
    # Scripted freeze check (release gate, scripts/freeze_check.py): only
    # with --freeze-check <plan.json> on the command line.
    import freeze_check
    freeze_check.start_if_asked(window, sys.argv)
    # Freeze logger heartbeat (app/freeze_log.py): a freeze is the GUI thread
    # missing these beats. Parented to the app so it lives all session.
    import freeze_log
    _freeze_beat = QTimer(app)
    _freeze_beat.timeout.connect(freeze_log.beat)
    _freeze_beat.start(int(freeze_log.BEAT_S * 1000))
    sys.exit(app.exec())
