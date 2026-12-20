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
import bisect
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
from worker_lifecycle import WorkerLifecycleMixin
from file_actions import FileActionsMixin  # noqa: E402
from process_results import ProcessResultsMixin, _set_metadata_many, _read_attachment_links  # noqa: E402
from mcp_toggle import McpToggleMixin  # noqa: E402
from process_launch import ProcessLaunchMixin  # noqa: E402
from file_preview import FilePreviewMixin  # noqa: E402
from file_view import FileViewMixin  # noqa: E402
from folder_tree import FolderTreeMixin  # noqa: E402
from selection_ticks import SelectionTicksMixin  # noqa: E402
from case_open import CaseOpenMixin, _CaseLockOverlay  # noqa: E402
from bookmark_panel import BookmarkPanelMixin  # noqa: E402
import startup_log
from dialog_helpers import (FlowLayout, button_row, error_label, note_label, show_item_checkboxes,
                            WARNING_STYLE, NOTE_STYLE, ACTIVE_COLOR, ERROR_COLOR)
from artifact_db import load_artifact_results
from zip_reader import read_nested_entry
from zip_cd_cache import (CachedZipView, is_valid as _cd_cache_valid,
                          matches_archive as _cd_matches_archive,
                          save as _cd_cache_save, load as _cd_cache_load,
                          compute_data_offsets as _compute_data_offsets,
                          sidecar_hash as _cd_sidecar_hash,
                          cache_path as _cd_cache_path,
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
                             qInstallMessageHandler, QtMsgType, QEvent, QObject, QItemSelectionModel)
from PySide6.QtCore import QSettings as _QSettings
from file_table import fields_of as _ft_fields_of, any_set as _ft_any_set, ZipPaths as _ft_ZipPaths
from file_table import count_flag as _ft_count_flag
import file_table
import off_window
import photo_assets
import selection_state
startup_log.step('Qt and app modules loaded')


# Load-snapshot cache: the complete result of a first archive load, stored in
# casecache.db so re-opens skip the CD parse, metadata read, and derivations.
# _SNAPSHOT_KEY / _SNAPSHOT_VERSION are imported from ffs_metadata (single
# source of truth, shared with the subprocess parser).

from selection_state import _TREE_PLACEHOLDER, _BM_ROOT, _SELECTED_ROOT_MARKER  # noqa: E402  (moved, same names)
from bookmark_tree import _BM_GROUP_PREFIX, _SELECTED_FILES_SENTINEL  # noqa: E402  (moved, same names)


from selection_state import _TREE_COL_MIN  # noqa: E402  (moved, same name)

# _SYSTEM_METADATA_NAMES and _UUID_RE now live in ffs_metadata.py (Qt-free,
# shared with the subprocess parser).  _UUID_RE is imported back above.

# The jump menu's iOS locations now live in evidence_shortcuts.py (each
# with its per-version candidates; see EVIDENCE_LOCATIONS.md).
from evidence_shortcuts import IOS_SHORTCUTS as FORENSIC_SHORTCUTS  # noqa: E402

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
    # The build's own model code (SM-S536DL): what a camera writes in EXIF.
    if raw_model and raw_model != model:
        fields.append(('Hardware ID', raw_model, raw_model_src))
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


from photo_assets import _compute_photo_flags, _build_photo_index  # noqa: E402  (moved, same names)
# Header-scan tier counts live in app/header_counts.py (the first-open parse
# process counts and saves them).
from header_counts import (  # noqa: E402
    _header_candidate_matches, _header_tier_counts, _header_tier_counts_cached,
    _add_tier_counts, _TIER_COUNTS_KEY, _TIER_COUNTS_VERSION,
)
# Moved out of this file (2026-12-14); imported back so every old name works.
from filter_sort_preset_dialog import FilterSortPresetDialog
from import_bookmarks_dialog import ImportBookmarksWorker, ImportBookmarksDialog
from media_list_dialogs import _ask_skip_reason, EmbeddedMediaSkipListDialog, UserMediaIgnoreListDialog
from single_file_embedded_media import SingleFileEmbeddedMediaWorker, SingleFileEmbeddedMediaDialog
from export_progress_dialog import ExportProgressDialog
from bg_pools import _BG_POOL, _CASE_OPEN_POOL
import app_prefs   # app_prefs._EMBEDDED_MEDIA_PROCESSES: _apply_worker_processes rebinds it there
from app_prefs import _SETTINGS_ORG, _SETTINGS_APP, _DEFAULT_CASE_NAME_SLOTS, CASE_SLOT_OPTIONS, _load_prefs, _save_prefs, _apply_worker_processes, _worker_setting_text, _FFS_SIZE_CACHE, _slot_value, _format_archive_entry, _format_tool_ts_local
from header_scan_helpers import _HEADER_SCAN_TIER_LABELS, _HEADER_SCAN_TIER_COVERAGE, _confirm_tier3, _show_scan_folders_dialog, _count_header_candidates, HEADER_SCAN_STOPPED_KEY, _save_ignore_list_used, _save_header_scan_count, _upgrade_header_scan_count, _header_scan_staleness, _classify_header_scan_results
from path_change_check import _wait_off_window, _do_path_change_check
from case_settings_dialog import CaseSettingsDialog
from preferences_dialog import PreferencesDialog
from process_stage_workers import _run_stage, _StageThread, HeaderScanWorker, SingleFileScanWorker, NestedArchiveWorker, _SHA256_HEX_RE, _integrity_sidecar_path, _PDF_ESCAPES, _pdf_unescape, _extract_sidecar_hashes, IntegrityCheckWorker, EmbeddedMediaScanWorker, MediaMetadataScanWorker, DuplicateDetectionWorker, LevelDbIndexWorker
from process_dialog import ProcessDialog
from extractor_worker import _WIN_BAD_CHARS, _WIN_RESERVED, _sanitize_export_rel, _fs_path, ExtractorWorker
from file_table_model import _EXIF_HEADERS, _ACQ_HASH_HEADERS, _META_COL_HEADERS, _meta_col_keys_for, _NO_DATA_VALUES, _FILTER_CHUNK, _HEADER_TOOLTIPS, _sorted_rows_and_lists, _sorted_rows, FileTableModel
from lazy_selection_model import FRAME_BUDGET_SECS, _LazyRows, _PathCells, _PathsOf, _run_in_slices, _SLICE, _sorted_in_slices, _sorted_order_in_slices, LazySelectionModel
from zip_metadata_worker import _PARSE_TAILS, wait_for_parse_tail, _recover_nested_records, _android_user_data_for, _CHILD_ONLY_ERRORS, _OpenCancelled, _end_process_tree, _nested_inject_plan, _embedded_names_outdated, _ems_cache_body_files, _embedded_inject_plan, ZipMetadataWorker


# File-browser columns appended for images matched in the Photos Metadata
# artifact results (Hidden and Trashed are merged into 'Status' to keep the
# browser compact).
from photo_assets import _PHOTO_HEADERS  # noqa: E402  (moved, same name)


from file_table_model import _LINKED_REPORT_HEADER, _format_attachment_links, _INODE_HEADER, _format_inode, _LINK_COUNT_HEADER, _format_link_count, _DUPLICATE_COUNT_HEADER, _MD5_HEADER, _APPLE_COCOA_EPOCH_OFFSET  # noqa: E402  (moved, same names)


from duplicate_scan import _format_duplicate_cols, _duplicate_groups_for, _without_hidden_captures, _split_duplicate_results  # noqa: E402  (moved, same names)
from selection_state import _selected_only_plan, _top_scope_paths, _count_selected_files, _count_selected_files_steps  # noqa: E402  (moved, same names)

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


def _sorted_chunked(items: list) -> list:
    """sorted(items), for a background thread (off_window.sorted_chunked:
    one sort of 475,000 paths held Python's lock, freezing the window)."""
    return off_window.sorted_chunked(items)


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


def _labels_never_widen(window) -> None:
    """A one-line QLabel is at least as wide as its text, so a long path or
    summary line made its pane, and the window, as wide as the text
    (2026-12-11 sweep of every tab: the preview's file-path line wanted
    980 px, the Database tab's table line and the report's deleted-records
    line more). Each label in the main window, made now or later, gets a
    minimum width of 1, unless it set its own: it keeps its full width
    while there is room and is cut off when there is not, and the dividers
    can still be dragged. Run by FastZipBrowser.event before each relayout
    of the window. It was a Python event filter on the whole application
    until 2026-12-15: every event of every object then went through
    PySide's wrapper lookup, which crashed (access violation) on an object
    being torn down while a web view was checking cached pages."""
    for label in window.findChildren(QLabel):
        if label.minimumWidth() == 0 and label.window() is window:
            label.setMinimumWidth(1)


class _TreeRowSpacing(QStyledItemDelegate):
    """Folder tree rows a little taller than the text: they were close
    together (owner 2026-12-11). Every row the same height, so the tree's
    setUniformRowHeights still holds."""
    EXTRA = 6

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(size.height() + self.EXTRA)
        return size


class FastZipBrowser(QMainWindow, HexViewerMixin, MediaViewerMixin, KeywordSearchMixin, BookmarkViewMixin, ArtifactViewerMixin, TimelineViewerMixin, SqliteViewerMixin, SegbViewerMixin, LevelDbViewerMixin, TimestampDisplayMixin, WorkerLifecycleMixin, BookmarkPanelMixin, CaseOpenMixin, SelectionTicksMixin, FolderTreeMixin, FileViewMixin, FilePreviewMixin, ProcessLaunchMixin, McpToggleMixin, ProcessResultsMixin, FileActionsMixin):  # type: ignore[reportIncompatibleMethodOverride]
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
        # While a bookmark view is what was just opened, the Media Browser
        # shows that view's media (possibly none). It must not keep the
        # previous folder's selection and present it as the bookmarks.
        self._bookmark_media_hold = False
        self._bookmark_media_paths: list = []
        self._bm_opening_folder = False
        self._bm_last_row = None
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
        # One bar so the Bookmarks tab can hide the folder-tree controls
        # and bring them back with the tree on the File Browser.
        self._folder_tree_bar = QWidget()
        tree_top = QHBoxLayout(self._folder_tree_bar)
        tree_top.setContentsMargins(0, 0, 0, 0)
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
        left_layout.addWidget(self._folder_tree_bar)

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
        # B-85: a filter rebuilds the rows (Qt drops the selection) and a
        # sort moves them: the file that was current is noted before, and
        # selected and scrolled to after
        self._file_keep_path = None
        self.proxy_model.modelAboutToBeReset.connect(self._note_current_file)
        self.proxy_model.layoutChanged.connect(self._scroll_to_current_file)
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
        # The file table. Bookmarks are their own centre tab, not a second
        # page in this stack (the stack stays so a listing can still ask
        # for the file table).
        from PySide6.QtWidgets import QStackedWidget
        self._file_stack = QStackedWidget()
        self._file_stack.addWidget(self.file_view)
        self._bookmark_tab = self._bm_build_summary()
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
        self._BOOKMARKS_TAB_INDEX = self.center_tabs.addTab(self._bookmark_tab, "Bookmarks")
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





    # A cell counts as "no data" when blank, or '---' (a timestamp that isn't
    # set). '0' is real data (e.g. a zero-byte file's size).
    _NO_DATA_VALUES = _NO_DATA_VALUES


    # ── Column ordering & per-folder layouts (persisted) ──────────────────────


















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





    def _bundle_for_path(self, path):
        """Return the bundle ID for the nearest GUID ancestor of path, or None."""
        parts = [p for p in path.split('/') if p]
        for part in parts:
            if part in self.guid_to_bundle:
                return self.guid_to_bundle[part]
        return None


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
        # The folder tree and Selected Files belong to the File Browser.
        # The Bookmarks tab hides both; every other tab that shows this
        # column puts them back.
        self._bm_file_browser_chrome(index != getattr(self, "_BOOKMARKS_TAB_INDEX", -1))
        if index == 1:
            # A bookmark view was just opened: show its media (or none),
            # never the folder that happened to be open before.
            if self._bm_take_media_tab():
                return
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
        elif index == getattr(self, "_BOOKMARKS_TAB_INDEX", -1):
            # First visit lists every bookmark. A group or branch already
            # chosen keeps that list and puts its preview back.
            if self._bm_summary_key is None:
                self._bm_show_all()
            else:
                self._bm_resync_preview()

    _TIME_HEADERS = ('Created', 'Changed', 'Modified')









    _FOLDER_TYPE_NAMES = {'Folder', 'Empty Folder', 'Folder - Metadata Only'}

    # Types _classify_entry gives that are not in the extension table
    _EXTRA_TYPE_NAMES = ('Web Cache', 'Other', 'Archive', 'LevelDB', 'Not in Zip')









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
                    # whether it has the .zcd copy; its hash is read off the
                    # window by _do_path_change_check (a full read, v0.50.152)
                    has_sidecar = os.path.isfile(_cd_cache_path(zip_path, new_case))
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



    def ensure_and_open_export_dir(self):
        if not self.zip_path: return
        dest_dir = self._get_export_dir()
        try:
            os.makedirs(dest_dir, exist_ok=True)
            self.open_path(dest_dir)
        except OSError as e:
            self.status_bar.showMessage(f"Cannot open export folder: {e}")







    # ── Checkbox-driven file-view helpers ──────────────────────────────── #



    # The first page of a recursive view is shown at this many paths.
    _LAZY_FIRST_PAGE = 2000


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

    def event(self, event):
        # before Qt lays the window out again: a label added since gives way
        # (_labels_never_widen) instead of widening the window
        if event.type() == QEvent.Type.LayoutRequest:
            _labels_never_widen(self)
        return super().event(event)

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

    def closeEvent(self, event):
        # Gone from the screen first: stopping the workers waits for them
        # (a Timeline build up to 1.8 s on 2.9 million entries, 2026-12-05),
        # which on a shown window is a frozen window.
        self.hide()
        self._stop_all_workers()
        self._clear_sqlite_preview()
        self._clear_segb_preview()
        super().closeEvent(event)
        # The main window closing ends the app, whatever else is open: an
        # off-screen helper window (page thumbnails, page validation) counted
        # as open and kept a closed app running (v0.50.150 test, 2026-12-14).
        if event.isAccepted():
            QApplication.instance().quit()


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
        _prefs_now = _load_prefs()
        stage_timing.ENABLED = bool(_prefs_now.get('performance_log', True))
        import freeze_log
        freeze_log.ENABLED = bool(_prefs_now.get('freeze_log', False))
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
