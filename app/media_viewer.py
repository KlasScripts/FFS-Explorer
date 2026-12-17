"""media_viewer.py — thumbnail worker, media grid widget, and FastZipBrowser mixin."""

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait

import jp2_decode
from itertools import batched

import video_decode
import thumb_decode
from thumb_decode import (_jp2_to_qimage, _heif_to_qimage, _scale_thumb,  # noqa: F401
                          _image_thumbnail)

from contextlib import closing
from zip_entry import ZipEntry
from db_utils import load_blob, save_blob
from db_utils import (_open_cache_db, _open_results_db, load_embedded_media_hits,
                      mark_media_seen, unmark_media_seen, load_seen_media_paths,
                      load_all_bookmarked_paths, load_bookmark_colors)
from dialog_helpers import note_label
from zip_cd_cache import CachedZipView, load as _zcd_load
import file_browser_presets
import off_window
# MEDIA_EXTENSIONS/VIDEO_THUMB_EXTENSIONS/TEXT_ATTACHMENT_EXTENSIONS/
# sniff_media_kind moved to header_scan.py 2026-08-25 (re-exported here
# unchanged, so existing `from media_viewer import ...` call sites keep
# working) so app_intelligence.py can reuse the same classification
# logic for an accurate media-file count without pulling in this
# module's own PySide6 imports — app_intelligence.py must stay Qt-free
# (used by the MCP server too). See header_scan.py's own comment.
from header_scan import (classify_magic, is_text, TEXT_SIZE_LIMIT,
                         MEDIA_EXTENSIONS, VIDEO_THUMB_EXTENSIONS,
                         GRAPHIC_EXTENSIONS,
                         TEXT_ATTACHMENT_EXTENSIONS, sniff_media_kind)
from PySide6.QtWidgets import (
    QWidget, QLabel, QVBoxLayout,
    QDialog, QHBoxLayout, QPushButton, QSlider, QTextEdit,
    QListView, QAbstractItemView, QStyledItemDelegate, QStyle, QMenu,
    QApplication, QGraphicsView, QGraphicsScene, QGraphicsPixmapItem,
    QButtonGroup, QCheckBox, QMessageBox, QComboBox, QInputDialog,
)
from PySide6.QtGui import (QImage, QImageReader, QPixmap, QFontDatabase, QColor,
                           QPen, QPainter)
from PySide6.QtCore import (Qt, QThread, Signal, QBuffer, QIODevice,
                            QUrl, QAbstractListModel, QModelIndex, QSize, QRect,
                            QSettings, QItemSelectionModel, QTimer, QEvent)

# ── Constants ─────────────────────────────────────────────────────────────────

THUMB_SIZE         = 160   # thumbnail box size in pixels
_THUMB_BATCH_COMMIT = 20   # inserts to accumulate before a single db.commit()
_THUMB_DECODE_THREADS = 4  # ThumbnailWorker's decode pool (see its docstring)
# One background thread for the archive-wide User Media list
# (MediaViewerMixin._user_media_paths_async).
_UM_BLOB_KEY = 'user_media_candidates'   # casecache.db blob (_um_saved_version)
_UM_BLOB_VERSION = '3'   # bump when _user_media_candidate_paths' rule changes
_USER_MEDIA_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ffs-usermedia')
_MEDIA_PAGE_SIZE_DEFAULT = 500

# Deliberately a small, LOCAL copy of ffs-explorer.py's own
# QSettings(_SETTINGS_ORG, _SETTINGS_APP) convention, not an import of it
# — app/ modules never import from ffs-explorer.py (the top-level script),
# same standing rule keyword_search.py's own equivalent copy already
# documents. QSettings itself reads straight from the OS-level store
# either way, so a second, separately-constructed instance here sees
# exactly the same persisted value Preferences ▸ Media Browser writes.
_SETTINGS_ORG = "KlasScripts"
_SETTINGS_APP = "FFS Explorer"

def _media_page_size_pref() -> int:
    """The user's own Media Browser page-size preference (global,
    cross-case) — added 2026-09-24, direct question: "is 500 too small...
    should it be a software preference the user can change?" Read fresh
    each time a folder's media is (re)loaded (MediaViewerMixin.
    _start_thumbnail_load snapshots it into self._media_page_size once
    per folder, not re-read mid-navigation), so a change in Preferences
    takes effect the next time a folder is opened without needing a
    restart."""
    try:
        value = QSettings(_SETTINGS_ORG, _SETTINGS_APP).value(
            'media_page_size', _MEDIA_PAGE_SIZE_DEFAULT, type=int)
        return max(50, int(value))
    except Exception:
        return _MEDIA_PAGE_SIZE_DEFAULT


def _media_hide_seen_pref() -> bool:
    """Whether the Media Browser should hide a file already marked
    "seen" — added 2026-09-24, direct request: "in the setting there
    should be an option to show or hide seen files." Same LOCAL QSettings
    reasoning as _media_page_size_pref above.

    Defaulted to False (show everything) when first built — matching this
    project's general standing rule against silently hiding anything from
    review. Flipped to True 2026-09-25, direct follow-up report that the
    default made "Not Relevant" look broken: "you are not hiding the file
    mark[ed] as not [relevant] after they are marked[;] if i was to go
    back i should only see unmarked and bookmarked files." A file marked
    "Not Relevant" is a deliberate dismissal (unlike, say, an unread
    email), so hiding it — while always leaving a bookmarked file
    visible regardless, see _recompute_media_all_paths and
    _on_media_not_relevant's own exclusion — is the examiner's clearly
    stated intent here, not a silent-hide risk. Still a real, visible
    Preferences checkbox either way, so it can be turned back off."""
    try:
        return bool(QSettings(_SETTINGS_ORG, _SETTINGS_APP).value(
            'media_hide_seen', True, type=bool))
    except Exception:
        return True


# ── Helper functions ──────────────────────────────────────────────────────────

def _load_qimage(data: bytes, ext: str = '') -> QImage | None:
    """Decode raw image bytes into a QImage — the one shared entry point
    both ThumbnailWorker and MediaFullViewDialog._build_image use, added
    2026-09-14 for a real, confirmed gap: Qt's own QImage.loadFromData()
    only decodes HEIC/HEIF when the OS itself supplies a codec. macOS does
    (Apple's ImageIO framework, confirmed working via Qt's platform
    plugin) — Windows, this project's primary shipped target, has none by
    default, confirmed directly (grepped `ffs_explorer.spec`/the Windows
    CI workflow for any bundled HEIC codec: zero hits). Every other real
    format (JPEG/PNG/GIF/etc.) decodes via Qt natively on every platform
    and never reaches the fallback below at all.

    Falls back to `pillow_heif` (registers a Pillow plugin for HEIF, a
    real dependency added specifically for this — see requirements.txt)
    only for a `.heic`/`.heif` extension AND only once Qt's own decode has
    already failed — never attempted for a format Qt already handles, so
    this changes nothing for the common case on any platform.

    Orientation for the pillow_heif route: see _heif_to_qimage (current
    pillow_heif rotates while decoding; rotating again, as an earlier fix
    here did, turned 73 of 137 IOS17 portrait HEIC photos sideways)."""
    # EXIF/TIFF orientation is applied automatically here — added
    # 2026-10-04, direct request: "look at the metadata and if there is
    # information about the orinta[t]ion[,] if it is portrait[,] can [we]
    # turn it so that it is the right way up." A real, confirmed gap for
    # the common (non-HEIC) case, not just a hypothetical ask: the bare
    # QImage.loadFromData(data) convenience method this used to call
    # NEVER reads EXIF orientation at all, on any platform — confirmed
    # directly against two real portrait photos in this project's own
    # Android 14 JoshHickman archive (both real Orientation=6, "rotate
    # 90° CW"): the old path decoded one at 4032x3024 (its raw sensor
    # buffer, landscape-shaped) — a real photo shot in portrait, shown
    # sideways. QImageReader.setAutoTransform(True) is Qt's own built-in
    # mechanism for this (reading via a QBuffer instead of the bare
    # loadFromData call) — re-verified against the same real file: now
    # decodes at 3024x4032, correctly portrait. Benefits every caller of
    # this one shared function — the thumbnail grid AND the full-size
    # viewer both get correctly-oriented images, not just wherever this
    # was reported from.
    if jp2_decode.is_jpeg2000(data):
        return _jp2_to_qimage(data)
    reader = QImageReader()
    buf = QBuffer()
    buf.setData(data)
    buf.open(QIODevice.OpenModeFlag.ReadOnly)
    reader.setDevice(buf)
    reader.setAutoTransform(True)
    img = reader.read()
    if not img.isNull():
        return img
    if ext.lower() not in ('.heic', '.heif'):
        return None
    return _heif_to_qimage(data)


def _video_thumbnail(where, size: int, stopped=lambda: False) -> QImage | None:
    """A *size*-box thumbnail of a video's first decoded frame, decoded in a
    worker process (video_decode: on threads of this process the decoders
    kept Python's lock and the Windows window stayed "Not Responding" for
    minutes, B-86, 2026-12-04). *where* names the bytes: ('slice', zip
    path, data offset, size) for a stored archive entry, so only the
    container index and the first frame are read (0.2-0.7 MB of a 3-102 MB
    IOS17 video), ('file', path) or ('bytes', data). The frame is shrunk by
    libswscale and turned by the stream's display rotation (iPhone portrait
    video is stored 1920x1080 with rotation -90). *stopped()* True: give up
    at once (the view changed)."""
    got = video_decode.result(video_decode.submit(where, 2 * size), stopped)
    if not got:
        return None
    w, h, rgb = got
    qimg = QImage(rgb, w, h, w * 3, QImage.Format.Format_RGB888).copy()
    return _scale_thumb(qimg, size)


# ── Media grid model/delegate/view ──────────────────────────────────────────
#
# Replaced a one-real-QWidget-per-file grid (ClickableThumb container +
# QGridLayout, removed 2026-09-24) after a real, reported freeze: with
# thousands of media files in one folder, building that many QWidgets —
# even batched via QTimer.singleShot so no single frame blocked — still
# left QGridLayout holding every one of them, and a QGridLayout has to
# compute geometry for EVERY child (even ones scrolled far off-screen) to
# know the scroll area's own total size, so both the initial build and
# ongoing scrolling degraded badly well before file counts reached the
# thousands. A QListView in IconMode, backed by a plain QAbstractListModel
# and a QStyledItemDelegate that PAINTS a thumbnail rather than
# constructing a widget for it, is genuinely virtualized by Qt itself —
# only rows that actually intersect the viewport are ever queried/painted,
# so the widget-count problem disappears regardless of folder size. This
# is the same delegate-paints-a-thumbnail technique already established in
# this project for Artifact Report media columns
# (artifact_media.MediaThumbnailDelegate) — see that class for the
# original precedent, just applied to a whole grid (QListView) here
# instead of one column of a QTableView. This part of the design held up
# and is unchanged.
#
# **Loading strategy replaced with pagination, 2026-09-24, direct
# follow-up** ("the new media viewer does not really work... i want the
# viewer to be buttery smooth") — the FIRST fix's own loading half
# (continuous viewport-scroll-triggered fetch/evict, a debounce timer, a
# ThumbnailWorker restarted on every scroll tick) is what didn't hold up
# in practice: real scrolling routinely outran the 100ms debounce and the
# per-tick worker-restart overhead, showing blank cells and visibly
# lagging behind — "smooth" was never actually achieved by that part of
# the design, only the widget-count freeze was fixed. Replaced with the
# user's own proposed design instead: MediaViewerMixin now pages a large
# folder's media list into fixed-size chunks (_MEDIA_PAGE_SIZE = 500,
# matching the user's own number) — pagination only kicks in at all once
# a folder exceeds one page; a smaller folder behaves exactly as before
# (one page, shown in full, no page-nav UI). The CURRENT page's up-to-500
# thumbnails are decoded eagerly, all at once (bounded and fast — no
# viewport tracking needed at that size), while the NEXT page's own
# thumbnails are prefetched in the background the moment the current
# page's own decode finishes (_prefetch_next_page) — landing in the SAME
# MediaGridDelegate pixmap cache a Next click will look in, so paging
# forward is normally an instant, already-decoded reveal rather than a
# fresh wait. MediaGridDelegate's own cache is kept to roughly the
# current page plus its immediate neighbors (evict_except, called on
# every page load) — bounded regardless of how many thousands of files
# the folder holds or how many pages the examiner has paged through in
# one session, the same "smaller amount in memory" goal the first pass
# already established, just achieved by page boundaries instead of
# viewport tracking.


def path_in_folder(folder, path) -> bool:
    """True when *path* is *folder* or a file inside it.
    An empty folder is the filesystem root, which holds every path."""
    if not path:
        return False
    folder = (folder or "").strip("/")
    path = path.strip("/")
    if not folder:
        return True
    return path == folder or path.startswith(folder + "/")


def media_carry_after_folder_jump(folder, selected_media, selected_file, pending, context):
    """What the Media Browser may still remember after *folder* was opened.
    A path from another folder is dropped. A context that is not this
    folder's files is dropped, so the next visit loads this folder
    instead of keeping the previous folder's selection."""
    def keep(path):
        return path if path_in_folder(folder, path) else None

    if context and all(path_in_folder(folder, p) for p in context):
        kept = context
    else:
        kept = None
    return keep(selected_media), keep(selected_file), keep(pending), kept


class MediaFileListModel(QAbstractListModel):
    """Backs the Media Browser's virtualized thumbnail grid — a plain list
    of ui_path strings, nothing per-item beyond that. Populating this (a
    Python list append/dict rebuild) costs nothing worth measuring even
    for tens of thousands of files, unlike the widget-per-file approach it
    replaces; the FILE COUNT was never actually the expensive part."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list[str] = []
        self._row_of: dict[str, int] = {}

    def set_items(self, items: list) -> None:
        self.beginResetModel()
        self._items = list(items)
        self._row_of = {p: i for i, p in enumerate(self._items)}
        self.endResetModel()

    def items(self) -> list:
        return self._items

    def row_of(self, ui_path: str) -> int | None:
        return self._row_of.get(ui_path)

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._items)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._items)):
            return None
        # ToolTipRole deliberately excluded (removed 2026-09-25, direct
        # request: "remove the text that appear[s] if you hover over the
        # media file") -- DisplayRole still carries the full ui_path,
        # used internally (row lookups, click handling) and for the
        # filename shown under each thumbnail (MediaGridDelegate.paint);
        # only the hover POPUP is gone, nothing else reads this role.
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return self._items[index.row()]
        return None


_GRID_CELL_MARGIN = 4
_GRID_NAME_HEIGHT = 18


class MediaGridDelegate(QStyledItemDelegate):
    """Paints one grid cell (thumbnail + elided filename, selection
    highlight) with no per-item widget — see the module-level note above
    for why. `_pixmaps` is a deliberately BOUNDED cache (kept to roughly
    the current page plus its immediate neighbors by
    MediaViewerMixin._load_media_page's own evict_except calls), not one
    entry per file in the folder."""

    def __init__(self, thumb_size: int, parent=None):
        super().__init__(parent)
        self._thumb_size = thumb_size
        self._pixmaps: dict[str, QPixmap] = {}
        # Which ui_paths are currently marked "seen" (2026-09-24, see the
        # Media Browser's own "Not Relevant"/"Undo" feature) — paints a
        # small badge on a shown "seen" file. Only ever matters when the
        # "hide seen files" preference is OFF, since a "seen" file is
        # simply never in the model at all when it's ON — see
        # MediaViewerMixin._recompute_media_all_paths.
        self._seen_paths: set = set()
        # ui_path -> hex color string for a BOOKMARKED file (added
        # 2026-09-25, direct request: "make it clear which images are
        # bookmark[ed]... colour for each bookmark[ed group]") — draws a
        # colored outline around the thumbnail rather than a corner badge,
        # so it reads clearly alongside the (different, corner-badge)
        # "seen" indicator above without the two ever overlapping. See
        # MediaViewerMixin._recompute_media_all_paths's sibling,
        # db_utils.load_bookmark_colors, for how a multi-group file's
        # color is chosen.
        self._bookmark_colors: dict[str, str] = {}
        # Which ui_paths carry "first frame may not show everything"
        # risk (added 2026-10-11, see MediaViewerMixin._has_frame_risk)
        # — paints a small play-triangle badge, bottom-left of the
        # thumbnail, deliberately a different corner from the top-right
        # "seen" checkmark above so the two never overlap on the same
        # file.
        self._video_paths: set = set()
        # ui_path -> why no thumbnail could be made (ThumbnailWorker.
        # thumbnail_failed, 2026-11-01). Drawn in the tile, so a blank tile
        # means only "still loading"; before, a file that never decodes
        # stayed blank for good, indistinguishable from one still loading.
        self._failed: dict[str, str] = {}

    def cell_size(self) -> QSize:
        return QSize(self._thumb_size + _GRID_CELL_MARGIN * 2,
                     self._thumb_size + _GRID_NAME_HEIGHT + _GRID_CELL_MARGIN * 2)

    def set_pixmap(self, ui_path: str, pixmap: QPixmap) -> None:
        self._pixmaps[ui_path] = pixmap

    def set_seen_paths(self, seen: set) -> None:
        self._seen_paths = seen

    def set_bookmark_colors(self, colors: dict) -> None:
        self._bookmark_colors = colors

    def set_video_paths(self, paths: set) -> None:
        self._video_paths = paths

    def set_failed(self, ui_path: str, reason: str) -> None:
        self._failed[ui_path] = reason

    def has_pixmap(self, ui_path: str) -> bool:
        return ui_path in self._pixmaps

    def has_result(self, ui_path: str) -> bool:
        """A thumbnail, or a known reason there is none: nothing to fetch."""
        return ui_path in self._pixmaps or ui_path in self._failed

    def cached_count(self) -> int:
        return len(self._pixmaps)

    def evict_except(self, keep: set) -> None:
        """Drop every cached pixmap NOT in *keep* (the current page plus
        its immediate neighbors — see MediaViewerMixin._load_media_page).
        Safe to call unconditionally on every page load — a still-kept
        pixmap is never touched, and an evicted one just gets
        re-requested (and re-read from the fast on-disk cache) if paged
        back to."""
        for ui_path in [p for p in self._pixmaps if p not in keep]:
            del self._pixmaps[ui_path]

    def clear(self) -> None:
        self._pixmaps.clear()
        self._failed.clear()

    def sizeHint(self, option, index):
        return self.cell_size()

    def paint(self, painter, option, index):
        ui_path = index.data(Qt.ItemDataRole.DisplayRole) or ''
        painter.save()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            painter.fillRect(option.rect, QColor('#1e4080'))
            painter.setPen(QColor('#4d94ff'))
            painter.drawRect(option.rect.adjusted(0, 0, -1, -1))

        img_rect = QRect(option.rect.x() + _GRID_CELL_MARGIN,
                         option.rect.y() + _GRID_CELL_MARGIN,
                         self._thumb_size, self._thumb_size)
        pix = self._pixmaps.get(ui_path)
        if pix and not pix.isNull():
            x = img_rect.x() + (img_rect.width() - pix.width()) // 2
            y = img_rect.y() + (img_rect.height() - pix.height()) // 2
            painter.drawPixmap(x, y, pix)
        elif ui_path in self._failed:
            painter.setPen(QColor('#9e9e9e'))
            painter.setBrush(QColor(128, 128, 128, 40))
            painter.drawRect(img_rect.adjusted(4, 4, -5, -5))
            painter.drawText(img_rect.adjusted(10, 10, -10, -10),
                             Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                             self._failed[ui_path])

        # Bookmark outline (added 2026-09-25) — a colored border around
        # the thumbnail area, in the bookmarking group's own color (see
        # set_bookmark_colors/db_utils.load_bookmark_colors). Drawn
        # whether or not a pixmap has decoded yet, so a still-loading
        # bookmarked file is visibly distinguishable too, not just once
        # its thumbnail appears.
        bookmark_color = self._bookmark_colors.get(ui_path)
        if bookmark_color:
            pen = QPen(QColor(bookmark_color))
            pen.setWidth(3)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(img_rect.adjusted(1, 1, -2, -2))

        # "Seen" badge (added 2026-09-24) — a small translucent green
        # circle + white checkmark, top-right of the thumbnail area. Only
        # ever visible at all when "hide seen files" is OFF, since a seen
        # file is simply absent from the model entirely when it's ON —
        # see MediaViewerMixin._recompute_media_all_paths.
        if ui_path in self._seen_paths:
            badge_size = 18
            badge_rect = QRect(img_rect.right() - badge_size - 2,
                               img_rect.top() + 2, badge_size, badge_size)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(46, 160, 67, 220))
            painter.drawEllipse(badge_rect)
            painter.setPen(QColor('white'))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "✓")

        # Video/frame-risk badge (added 2026-10-11, direct request: "it
        # is easy to miss [an] illegal movie if the first frame is not
        # illegal so it is better for the user to be able to know when
        # they are looking at images vers[us] video") — a small
        # translucent dark circle + white play-triangle, bottom-left of
        # the thumbnail area (the "seen" badge above owns top-right, so
        # the two never collide on the same file).
        if ui_path in self._video_paths:
            badge_size = 18
            badge_rect = QRect(img_rect.left() + 2,
                               img_rect.bottom() - badge_size - 2,
                               badge_size, badge_size)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 170))
            painter.drawEllipse(badge_rect)
            painter.setPen(QColor('white'))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, "▶")

        if ui_path:
            name = ui_path.rsplit('/', 1)[-1]
            name_rect = QRect(option.rect.x(), img_rect.bottom() + 2,
                              option.rect.width(), _GRID_NAME_HEIGHT)
            fm = painter.fontMetrics()
            elided = fm.elidedText(name, Qt.TextElideMode.ElideMiddle,
                                   name_rect.width() - 4)
            painter.setPen(option.palette.highlightedText().color() if selected
                          else option.palette.text().color())
            painter.drawText(name_rect, Qt.AlignmentFlag.AlignHCenter, elided)
        painter.restore()


# ── ZoomableImageView ──────────────────────────────────────────────────────────

class ZoomableImageView(QGraphicsView):
    """A pannable, zoomable full-size image view for MediaFullViewDialog's
    own image preview — added 2026-10-04, direct request: the previous
    QLabel-in-QScrollArea approach always showed an image at its native
    pixel size, so anything larger than the dialog needed scrolling to
    see any of it at all, and resizing the window did nothing to the
    image. This fits the whole image in the window by default, keeps
    doing so as the window is resized (until the examiner zooms
    manually), and adds explicit Zoom In/Out plus double-click-to-zoom
    toward the clicked point.

    QGraphicsView + a single QGraphicsPixmapItem, not a bigger/heavier
    tool — Qt's own transform-based scaling already makes smooth zoom,
    "fit the whole image in the viewport" (fitInView), and "zoom
    centered on the mouse" (setTransformationAnchor(AnchorUnderMouse))
    all built-in, rather than hand-rolled scroll-position arithmetic on
    top of a plain QLabel."""

    _ZOOM_STEP = 1.25
    _MIN_SCALE = 0.02
    _MAX_SCALE = 20.0

    zoom_changed = Signal(float)   # current scale factor, 1.0 == native size

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._pixmap_item: QGraphicsPixmapItem | None = None
        self._rotation = 0   # degrees, always 0/90/180/270 — see rotate_left/right
        # Follows the window size until the examiner zooms manually
        # (a button, double-click, or wheel) — at that point resizing
        # the dialog keeps the chosen zoom level instead of silently
        # snapping back, matching ordinary image-viewer behavior.
        self._auto_fit = True
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        # Click-and-drag panning — necessary, not decorative, once zoom
        # exists at all: without it, anything beyond fit-to-window would
        # leave part of the image permanently out of reach except via
        # the view's own scrollbars.
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)

    def set_image(self, img: QImage) -> None:
        """(Re)populate the scene with *img* and fit it to the current
        viewport — called both for the first image shown and whenever
        MediaFullViewDialog.load_content swaps in a different file.
        *img* has already had its own EXIF/TIFF orientation tag applied
        by _load_qimage (QImageReader.setAutoTransform) — self._rotation
        below is purely an ADDITIONAL, manual rotation on top of that,
        for a file with no orientation tag at all, or when the examiner
        just wants a different view; always reset to 0 for a freshly
        loaded file."""
        self._scene.clear()
        self._rotation = 0
        self._pixmap_item = self._scene.addPixmap(QPixmap.fromImage(img))
        self._pixmap_item.setTransformOriginPoint(
            self._pixmap_item.boundingRect().center())
        self._scene.setSceneRect(self._pixmap_item.boundingRect())
        self._auto_fit = True
        self._fit_to_window()

    def rotate_left(self) -> None:
        """Rotate 90° counter-clockwise — added 2026-10-04 alongside the
        automatic EXIF-orientation fix in _load_qimage: that one corrects
        what the file's own metadata says; these two buttons cover what
        metadata doesn't (no orientation tag at all, or the examiner
        wants a different rotation than the recorded one)."""
        self._set_rotation(self._rotation - 90)

    def rotate_right(self) -> None:
        """Rotate 90° clockwise — see rotate_left's own docstring."""
        self._set_rotation(self._rotation + 90)

    def _set_rotation(self, degrees: int) -> None:
        if self._pixmap_item is None:
            return
        self._rotation = degrees % 360
        self._pixmap_item.setRotation(self._rotation)
        self._scene.setSceneRect(self._pixmap_item.sceneBoundingRect())
        # A rotation changes the image's own effective aspect ratio, so
        # whatever zoom/pan was active no longer points at anything
        # meaningful — always re-fit to the (newly rotated) whole image,
        # same reasoning reset_to_fit's own docstring already gives for
        # the identical "re-establish the baseline" situation.
        self._auto_fit = True
        self._fit_to_window()

    def _fit_to_window(self) -> None:
        if self._pixmap_item is None:
            return
        self.fitInView(self._pixmap_item, Qt.AspectRatioMode.KeepAspectRatio)
        self.zoom_changed.emit(self._current_scale())

    def _current_scale(self) -> float:
        return self.transform().m11()

    def zoom_in(self) -> None:
        self._auto_fit = False
        self._apply_relative_scale(self._ZOOM_STEP)

    def zoom_out(self) -> None:
        self._auto_fit = False
        self._apply_relative_scale(1 / self._ZOOM_STEP)

    def reset_to_fit(self) -> None:
        """"Fit to Window" button — explicitly opts back into the
        continuous auto-fit-on-resize behavior, the only way back once a
        manual zoom has turned it off."""
        self._auto_fit = True
        self._fit_to_window()

    def _apply_relative_scale(self, factor: float) -> None:
        current = self._current_scale()
        if current <= 0:
            return
        target = max(self._MIN_SCALE, min(self._MAX_SCALE, current * factor))
        actual_factor = target / current
        if actual_factor == 1.0:
            return
        self.scale(actual_factor, actual_factor)
        self.zoom_changed.emit(self._current_scale())

    def mouseDoubleClickEvent(self, event) -> None:
        """Zoom in centered on the clicked point — setTransformationAnchor
        (AnchorUnderMouse) already makes self.scale() zoom toward
        whatever's under the cursor, so no manual centering math is
        needed here."""
        if self._pixmap_item is not None:
            self._auto_fit = False
            self._apply_relative_scale(self._ZOOM_STEP)
        super().mouseDoubleClickEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._auto_fit:
            self._fit_to_window()

    def showEvent(self, event) -> None:
        """Re-fit on becoming visible, not just on resize — a freshly
        constructed dialog's view can still have a placeholder (pre-
        layout) size at the moment set_image() first runs, since
        MediaFullViewDialog.__init__ calls load_content() BEFORE its own
        self.resize(760, 680); the resize that follows usually re-fires
        resizeEvent and self-corrects, but relying on that timing alone
        risked a wrong initial fit flashing briefly. Harmless/idempotent
        once auto-fit is already off or the view is already correctly
        fitted."""
        super().showEvent(event)
        if self._auto_fit:
            self._fit_to_window()


# ── MediaFullViewDialog ────────────────────────────────────────────────────────

class MediaFullViewDialog(QDialog):
    """Full-size image display, or video playback with basic transport
    controls. Two call sites, both non-modal (shown via .show(), not
    .exec(), so the underlying grid/table stays interactive while this is
    open) and both follow the examiner's selection into an already-open
    dialog via load_content rather than making them close and reopen for
    every file:

    - Media Browser's own thumbnail grid (MediaViewerMixin, this file):
      double-click a thumbnail to open, single-clicking a DIFFERENT
      thumbnail while the dialog is open swaps its content to that file.
    - Artifact Report media-column cells (artifact_viewer.py's
      ArtifactViewerMixin, added first, 2026-09-02): double-click a
      media-column cell to open, selecting a different row swaps it.

    Originally lived in artifact_media.py (the Artifact Viewer's own
    module) since that was the first caller; moved here 2026-09-14 when
    Media Browser grew its own call site — media_viewer.py is the more
    fundamental module (artifact_media.py already imports sniff_media_kind
    from here), so this avoids a circular import rather than needing one,
    and it's arguably more at home next to the thumbnail grid it now also
    serves directly. artifact_viewer.py imports it from here unchanged."""

    def __init__(self, ui_path: str, data: bytes, parent=None):
        super().__init__(parent)
        self._tmpdir = None
        self._player = None
        self._audio_output = None
        self._webview = None
        self._scrub_timer = None
        self._scrub_video_widget = None
        self._is_playing = lambda: False
        QVBoxLayout(self)
        self.load_content(ui_path, data)
        self.resize(760, 680)

    SIDE_BY_SIDE = "Side by side"
    # Emitted with the mode the examiner clicked in the bar (not when a
    # caller calls load_row), so the owner can keep its hex panel on the
    # same picture. It is the button's own mode, never a fallback load_row
    # remapped it to: a fallback is not the examiner's choice.
    mode_chosen = Signal(str)

    def _choose_mode(self, mode: str) -> None:
        self.load_row(self._row_items, mode)
        self.mode_chosen.emit(mode)

    def _teardown_content(self) -> None:
        """Stop whatever the PREVIOUS content needed (a running
        QMediaPlayer, a temp-file copy) before rebuilding."""
        if self._scrub_timer is not None:
            self._scrub_timer.stop()
            self._scrub_timer.deleteLater()
            self._scrub_timer = None
        self._scrub_video_widget = None
        if self._player is not None:
            self._player.stop()
            if os.name == 'nt':
                tmp_path = self._player.source().toLocalFile()
                if tmp_path:
                    try:
                        os.chmod(tmp_path, 0o600)
                    except OSError:
                        pass
            self._player.setSource(QUrl())
            self._player.deleteLater()
            self._player = None
        if self._audio_output is not None:
            self._audio_output.deleteLater()
            self._audio_output = None
        if self._tmpdir:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None
        self._webview = None   # old QWebEngineView (if any) is deleted below

    def load_content(self, ui_path: str, data: bytes) -> None:
        """(Re)build this dialog's content for *ui_path*/*data* — used both
        by __init__ (first open) and by a caller's own row/thumbnail
        selection handler to follow selection into an already-open dialog.
        A single file with no row context: no picture bar (see load_row
        for a report row that holds more than one picture)."""
        self._row_items = []
        self._row_mode = None
        self._wanted_mode = None
        self._teardown_content()
        self.setWindowTitle(ui_path.rsplit('/', 1)[-1] or ui_path)
        layout = self.layout()
        self._clear_layout(layout)
        self._build_any(layout, ui_path, data)

    def load_row(self, items: list, mode: str | None) -> None:
        """Show one report row's pictures. *items*: [(column label,
        ui_path, data)] for every non-empty media column of the row, in
        column order. *mode*: a column label, or SIDE_BY_SIDE.

        Added 2026-11-15 (examiner request): with more than one picture
        per row the viewer used to show one of them with nothing saying
        which, and on a row change always fell back to the first column.
        Now a bar names every picture in the row, the one on screen is
        named in a caption and in the window title, and the caller keeps
        the examiner's chosen column (current_mode) across rows. If the
        chosen column is empty on this row, the caption says so and the
        first picture is shown instead."""
        self._row_items = list(items)
        # What was asked for, kept apart from what is shown: a row that
        # lacks the chosen picture shows another one, and the next row
        # must go back to the examiner's choice, not stay on the fallback.
        self._wanted_mode = mode
        labels = [lbl for lbl, _p, _d in items]
        missing = None
        if mode == self.SIDE_BY_SIDE and len(items) < 2:
            missing, mode = mode, (labels[0] if labels else None)
        elif mode not in labels and mode != self.SIDE_BY_SIDE:
            if mode:
                missing = mode
            mode = labels[0] if labels else None
        self._row_mode = mode
        self._teardown_content()
        layout = self.layout()
        self._clear_layout(layout)
        if not items:
            layout.addWidget(QLabel("This row has no picture."))
            return
        if len(items) > 1:
            bar = QHBoxLayout()
            bar.addWidget(QLabel(f"This row has {len(items)} pictures:"))
            for lbl in labels + [self.SIDE_BY_SIDE]:
                b = QPushButton(lbl)
                b.setCheckable(True)
                b.setChecked(lbl == mode)
                b.clicked.connect(lambda _c=False, m=lbl: self._choose_mode(m))
                bar.addWidget(b)
            bar.addStretch()
            layout.addLayout(bar)
        note = (f"  (no {missing} on this row)" if missing and missing != self.SIDE_BY_SIDE
                else ("  (only one picture on this row)" if missing else ""))
        if mode == self.SIDE_BY_SIDE:
            self.setWindowTitle(f"Side by side — {', '.join(labels)}")
            panes = QHBoxLayout()
            for lbl, ui_path, data in items:
                pane = QVBoxLayout()
                cap = QLabel(f"<b>{lbl}</b> — {ui_path.rsplit('/', 1)[-1]}{self._px(data)}")
                cap.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                pane.addWidget(cap)
                ext = os.path.splitext(ui_path)[1].lower()
                if sniff_media_kind(ext, data) == 'image':
                    self._build_image(pane, data, ext)
                else:
                    pane.addWidget(QLabel("Not an image — choose its button above to view it."))
                panes.addLayout(pane, 1)
            layout.addLayout(panes, 1)
            if self.width() < 1200:
                self.resize(1400, max(self.height(), 700))
            return
        lbl, ui_path, data = next(it for it in items if it[0] == mode)
        name = ui_path.rsplit('/', 1)[-1] or ui_path
        self.setWindowTitle(f"{lbl} — {name}")
        cap = QLabel(f"Showing: <b>{lbl}</b> — {name}{self._px(data)}{note}")
        cap.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(cap)
        sub = QVBoxLayout()
        layout.addLayout(sub, 1)
        self._build_any(sub, ui_path, data)

    @staticmethod
    def _px(data: bytes) -> str:
        """' (W×H px)' from the file's own header, or '' if unreadable."""
        from PySide6.QtCore import QBuffer, QByteArray
        buf = QBuffer()
        buf.setData(QByteArray(data))
        size = QImageReader(buf).size()
        return f" ({size.width()}\u00d7{size.height()} px)" if size.isValid() else ""

    def current_mode(self) -> str | None:
        """The column label (or SIDE_BY_SIDE) on screen, None outside row mode."""
        return getattr(self, '_row_mode', None)

    def wanted_mode(self) -> str | None:
        """The mode the examiner chose (or the caller asked for), even when
        this row lacks it and current_mode() is a fallback. None outside
        row mode."""
        return getattr(self, '_wanted_mode', None) if self.current_mode() else None

    def _build_any(self, layout, ui_path: str, data: bytes) -> None:
        ext = os.path.splitext(ui_path)[1].lower()
        # Sniff (not just extension) for the same reason ThumbnailWorker
        # does: a generic filename (e.g. Google Messages' MMS cache files,
        # always named "..._part_N_.bin" regardless of real content)
        # carries no usable extension.
        kind = sniff_media_kind(ext, data)
        if kind in ('video', 'audio'):
            self._build_playback(layout, ui_path, data, video=kind == 'video')
        elif kind == 'webpage':
            self._build_webpage(layout, ui_path, data)
        elif kind == 'text':
            self._build_text(layout, data)
        elif kind == 'image':
            self._build_image(layout, data, ext)
        else:
            # 'pdf', or a byte-for-byte unrecognized attachment — no
            # in-app renderer for either (see 2026-08-21 decision: adding
            # PDF rendering means a new dependency in a forensic tool's
            # chain of custody, not taken lightly). Honest "not supported"
            # panel instead of pretending an image decode was attempted.
            self._build_unsupported(layout, ui_path, data, kind)

    @staticmethod
    def _clear_layout(layout) -> None:
        """Recursively tear down every widget/nested-layout *layout*
        currently holds — plain QVBoxLayout.count()/takeAt(0) is only
        one level deep, and _build_video's own transport-controls row
        (layout.addLayout(controls)) needs the recursive case too."""
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
                continue
            child_layout = item.layout()
            if child_layout is not None:
                MediaFullViewDialog._clear_layout(child_layout)
                child_layout.deleteLater()

    def _build_image(self, layout, data: bytes, ext: str = '') -> None:
        """A zoomable, resize-to-fit image view (ZoomableImageView) plus a
        small Zoom Out / current-% / Zoom In / "Fit to Window" / Rotate
        Left / Rotate Right controls row — replaced the previous fixed-
        native-size QLabel/QScrollArea pair 2026-10-04, direct request:
        a large image used to need scrolling to see any of it, and the
        window's own resize had no effect on it at all. *img* itself
        already comes back from _load_qimage with its own EXIF/TIFF
        orientation tag auto-applied (same request, same day) — the
        rotate buttons are an ADDITIONAL manual rotation on top of that,
        not a replacement for it."""
        img = _load_qimage(data, ext)
        if img is None:
            layout.addWidget(QLabel(
                "Could not decode this file as an image — it may be an "
                "unsupported format, or not actually image data."))
            return

        view = ZoomableImageView()
        layout.addWidget(view, 1)

        controls = QHBoxLayout()
        zoom_out_btn = QPushButton("−")
        zoom_out_btn.setToolTip("Zoom out")
        zoom_out_btn.setFixedWidth(32)
        zoom_out_btn.clicked.connect(view.zoom_out)
        zoom_label = QLabel("100%")
        zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        zoom_label.setMinimumWidth(56)
        zoom_in_btn = QPushButton("+")
        zoom_in_btn.setToolTip("Zoom in")
        zoom_in_btn.setFixedWidth(32)
        zoom_in_btn.clicked.connect(view.zoom_in)
        fit_btn = QPushButton("Fit to Window")
        fit_btn.setToolTip("Reset zoom so the whole image fits the window, "
                           "and keep it fitted as the window is resized")
        fit_btn.clicked.connect(view.reset_to_fit)
        rotate_left_btn = QPushButton("⟲")
        rotate_left_btn.setToolTip("Rotate 90° left")
        rotate_left_btn.setFixedWidth(32)
        rotate_left_btn.clicked.connect(view.rotate_left)
        rotate_right_btn = QPushButton("⟳")
        rotate_right_btn.setToolTip("Rotate 90° right")
        rotate_right_btn.setFixedWidth(32)
        rotate_right_btn.clicked.connect(view.rotate_right)
        view.zoom_changed.connect(lambda s: zoom_label.setText(f"{s * 100:.0f}%"))
        controls.addWidget(zoom_out_btn)
        controls.addWidget(zoom_label)
        controls.addWidget(zoom_in_btn)
        controls.addSpacing(12)
        controls.addWidget(fit_btn)
        controls.addSpacing(12)
        controls.addWidget(rotate_left_btn)
        controls.addWidget(rotate_right_btn)
        hint = QLabel("Double-click the image to zoom in on that spot")
        hint.setStyleSheet("color: gray;")
        controls.addStretch()
        controls.addWidget(hint)
        layout.addLayout(controls)

        view.set_image(img)

    def _build_text(self, layout, data: bytes) -> None:
        view = QTextEdit()
        view.setReadOnly(True)
        view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        view.setPlainText(data.decode('utf-8', errors='replace'))
        layout.addWidget(view)

    def _build_webpage(self, layout, ui_path: str, data: bytes) -> None:
        """Render a Chrome Offline Pages .mhtml/.mht archive as an actual
        page — QWebEngineView understands MHTML's multipart/related
        structure (inline images/CSS as separate MIME parts) natively,
        which the plain-text view (_build_text, still used for every
        other TEXT_ATTACHMENT_EXTENSIONS kind) can't render at all, just
        show as raw MIME source.

        Needs a real local file, same reason _build_video does: WebEngine
        parses the archive by loading a file:// URL, not from an in-memory
        buffer — setHtml() only understands plain HTML, not this
        multipart format. Same read-only scratch-copy pattern (the
        archive itself is never written to; removed in closeEvent()).

        JavaScript and remote/network access are explicitly OFF — this is
        a forensic snapshot, not a live page: nothing here should execute
        embedded script from evidence, and an MHTML archive is by
        definition self-contained (every real resource is already inline
        in the file), so disabling remote fetches costs no legitimate
        rendering — it only stops something in the archive silently
        reaching out to the network (a beacon/tracking pixel, or simply
        an unwanted signal that this specific evidence is being reviewed
        right now) the moment an examiner opens it."""
        from PySide6.QtWebEngineCore import QWebEngineSettings
        from PySide6.QtWebEngineWidgets import QWebEngineView

        self._tmpdir = tempfile.mkdtemp(prefix='ffs_media_')
        tmp_path = os.path.join(
            self._tmpdir, os.path.basename(ui_path) or 'page.mhtml')
        with open(tmp_path, 'wb') as f:
            f.write(data)
        os.chmod(tmp_path, 0o444)

        view = QWebEngineView()
        settings = view.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
        view.setUrl(QUrl.fromLocalFile(tmp_path))
        layout.addWidget(view, 1)
        self._webview = view   # keep a reference so it isn't GC'd mid-render

    def _build_unsupported(self, layout, ui_path: str, data: bytes,
                           kind: str | None) -> None:
        """PDF, or anything sniff_media_kind couldn't classify at all —
        no in-app renderer for either, so say so plainly rather than
        showing a false 'could not decode as image' error."""
        label = 'PDF document' if kind == 'pdf' else 'Unrecognized file type'
        layout.addWidget(note_label(
            f"{label} — {len(data):,} bytes\n\n"
            "No in-app preview for this attachment yet. Use File ▸ Export, "
            "or the Hex tab, to inspect it."))
        layout.addStretch(1)

    def _build_playback(self, layout, ui_path: str, data: bytes, *, video: bool) -> None:
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

        # QMediaPlayer needs a seekable local file; the archive itself is
        # never written to — this is a scratch copy in a locked-down temp
        # dir, chmod'd read-only, removed in closeEvent().
        self._tmpdir = tempfile.mkdtemp(prefix='ffs_media_')
        tmp_path = os.path.join(self._tmpdir, os.path.basename(ui_path) or 'attachment')
        with open(tmp_path, 'wb') as f:
            f.write(data)
        os.chmod(tmp_path, 0o444)

        self._player = QMediaPlayer(self)
        self._audio_output = QAudioOutput(self)
        self._player.setAudioOutput(self._audio_output)
        if video:
            from PySide6.QtMultimediaWidgets import QVideoWidget

            video_widget = QVideoWidget()
            layout.addWidget(video_widget, 1)
            self._player.setVideoOutput(video_widget)

        controls = QHBoxLayout()
        play_btn = QPushButton("Play")

        def _toggle():
            if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._player.pause()
            else:
                self._player.play()
        play_btn.clicked.connect(_toggle)

        def _sync_btn(state):
            play_btn.setText(
                "Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "Play")
        self._player.playbackStateChanged.connect(_sync_btn)

        # Bound here (not referenced via self._player.PlaybackState in
        # eventFilter/_on_scrub_tick below) since QMediaPlayer itself is
        # only ever imported locally in this method, not at module scope
        # — same lazy-import convention the project already uses for
        # QtMultimedia, kept deliberately rather than forcing it in for
        # this feature alone.
        self._is_playing = lambda: (
            self._player is not None
            and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)

        slider = QSlider(Qt.Orientation.Horizontal)
        self._video_duration_ms = 0

        def _on_duration(d):
            self._video_duration_ms = d
            slider.setRange(0, d)
        self._player.durationChanged.connect(_on_duration)

        def _sync_slider(pos):
            if not slider.isSliderDown():
                slider.setValue(pos)
        self._player.positionChanged.connect(_sync_slider)
        slider.sliderMoved.connect(self._player.setPosition)

        controls.addWidget(play_btn)
        controls.addWidget(slider, 1)
        layout.addLayout(controls)
        error_label = QLabel()
        error_label.setWordWrap(True)
        error_label.hide()
        layout.addWidget(error_label)

        def _show_error(_error, detail):
            error_label.setText(f"Could not play this attachment. {detail}")
            error_label.show()
            play_btn.setEnabled(False)
            slider.setEnabled(False)

        self._player.errorOccurred.connect(_show_error)
        self._player.setSource(QUrl.fromLocalFile(tmp_path))
        if not video:
            return
        self._player.play()

        # Hover-scrub (Griffeye-style "run the cursor across the frame to
        # fast-forward/rewind") — added 2026-10-11, direct request: "put
        # your curssor over the top of a view in the media browser and it
        # then scrolls through exstracted thumbnails so it is like fast
        # forwarding through the video," explicitly asked to explore this
        # via "playing with the playspeed" (real seeking) rather than
        # pre-extracting thumbnails — confirmed feasible since QMediaPlayer
        # already seeks on a real local scratch file via setPosition(),
        # which this reuses rather than a second, parallel PyAV decode
        # path. Position-mapped, matching the user's own description of
        # Griffeye's real behavior ("far left start... middle... halfway
        # through... based on the l[e]ngth of the video") — far simpler
        # and more standard than a velocity-integrated playhead, and it's
        # what was actually confirmed, not guessed.
        #
        # NOT a hard teleport straight to the hovered position, though —
        # direct refinement: "it needs to go to that point relativ[el]y
        # quickly... but not so quick that it is silly." _on_scrub_tick
        # advances self._scrub_current_ms toward the live mouse-mapped
        # target by at most a per-tick cap derived from
        # _SCRUB_MIN_FULL_SWEEP_MS, so sweeping the ENTIRE width of even a
        # very long video takes at least that long in real time — giving
        # a genuine "fast-forwarding through" sweep across the
        # intervening frames (via ordinary, cheap forward/backward SEEKS,
        # ticked at a fixed wall-clock rate) rather than an instant cut,
        # while a short clip still snaps to-position almost immediately
        # since the whole clip is short. "Backward" needs no special
        # case at all — it's just a seek to a smaller position than the
        # one before it, which setPosition already does correctly; this
        # also sidesteps real, confirmed cross-backend unreliability of
        # QMediaPlayer's own negative setPlaybackRate for true reverse
        # DECODE, never attempted here.
        #
        # Only engages while the player is PAUSED (not mid hover-tick
        # while _toggle's "Play" is active) — deliberate, so a mouse
        # merely resting over a video the examiner pressed Play on
        # doesn't hijack real playback and audio out from under them;
        # scrubbing is a preview/triage action for a stopped clip, not a
        # second control layer fighting the first.
        self._scrub_target_frac: float | None = None
        self._scrub_current_ms: float = 0.0
        video_widget.setMouseTracking(True)
        video_widget.installEventFilter(self)
        self._scrub_video_widget = video_widget
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setInterval(self._SCRUB_TICK_MS)
        self._scrub_timer.timeout.connect(self._on_scrub_tick)
        self._scrub_timer.start()

    # Wall-clock floor for sweeping the FULL width of even the longest
    # clip — see _build_video's own comment above for the direct request
    # this answers. Deliberately a few seconds, not sub-second: fast
    # enough to read as "fast-forwarding," slow enough that intervening
    # frames are actually visible rather than a blur/skip.
    _SCRUB_MIN_FULL_SWEEP_MS = 2500
    _SCRUB_TICK_MS = 40   # ~25 polls/sec — paced by this timer, not the
                          # raw mouseMoveEvent flood, so a fast swipe
                          # across the bar can't spam the media backend
                          # with more seeks than it can keep up with.

    def eventFilter(self, obj, event) -> bool:
        if obj is self._scrub_video_widget and self._player is not None:
            et = event.type()
            if et == QEvent.Type.MouseMove:
                if not self._is_playing() and self._video_duration_ms > 0:
                    if self._scrub_target_frac is None:
                        # First move after (re)engaging scrub mode — start
                        # the sweep from wherever the clip actually sits,
                        # not from 0, so re-hovering a clip paused midway
                        # doesn't jump-cut back to the start first.
                        self._scrub_current_ms = float(self._player.position())
                    w = obj.width() or 1
                    self._scrub_target_frac = min(1.0, max(0.0, event.position().x() / w))
            elif et == QEvent.Type.Leave:
                self._scrub_target_frac = None
        return super().eventFilter(obj, event)

    def _on_scrub_tick(self) -> None:
        if self._scrub_target_frac is None or self._player is None:
            return
        if self._is_playing():
            return
        target_ms = self._scrub_target_frac * self._video_duration_ms
        max_step = (self._video_duration_ms / self._SCRUB_MIN_FULL_SWEEP_MS) * self._SCRUB_TICK_MS
        delta = target_ms - self._scrub_current_ms
        if abs(delta) <= max_step:
            self._scrub_current_ms = target_ms
        else:
            self._scrub_current_ms += max_step if delta > 0 else -max_step
        # A real re-seek has its own decode/render cost — skip one that
        # wouldn't move the displayed frame anyway (sub-frame distance).
        if abs(self._scrub_current_ms - self._player.position()) >= 15:
            self._player.setPosition(int(self._scrub_current_ms))

    def closeEvent(self, event) -> None:
        self._teardown_content()
        super().closeEvent(event)


# ── ThumbnailWorker ───────────────────────────────────────────────────────────

class ThumbnailWorker(QThread):
    """Loads thumbnails from the cache DB or the ZIP, emits (ui_path, QImage).

    Cache hits are served from casecache.db's thumbnails table in this
    thread. Misses are read, decoded, shrunk and JPEG-encoded in worker
    processes (thumb_decode, F-177): this thread only hands each file over
    (by its offset in the archive, never read here) and turns the finished
    pixels into a QImage, so a page of pictures or videos decoding never
    holds Python's lock against the window (B-86, B-98). Stopping cancels
    the files not started. All SQLite access stays on this thread. If the
    worker processes can't decode (thumb_decode.available()), the files are
    decoded on a small pool of threads here (_THUMB_DECODE_THREADS), as
    before."""
    thumbnail_ready = Signal(str, object)   # ui_path, QImage
    thumbnail_failed = Signal(str, str)     # ui_path, why there is no thumbnail (shown in the tile)
    finished_all    = Signal()

    # The texts thumbnail_failed sends.
    WHY_UNREADABLE = "Can't be read"
    WHY_EMPTY = "Empty file (0 bytes)"
    WHY_NOT_MEDIA = "Not a picture or video"
    WHY_UNDECODABLE = "Can't decode"

    def __init__(self, zip_path, items, path_resolver, thumb_size, zip_info_map,
                 cache_dir=None, local_path_overrides=None):
        super().__init__()
        self.zip_path        = zip_path
        self.items           = items
        self.path_resolver   = path_resolver
        self.thumb_size      = thumb_size
        self.zip_info_map    = zip_info_map
        self.cache_dir       = cache_dir
        # {ui_path: real_local_absolute_path} for a SYNTHETIC vpath that
        # isn't itself absolute (unlike a parser-generated file's own
        # ui_path, e.g. chrome_favicons.py's, which already handles the
        # local case via a bare os.path.isabs(ui_path) check below) but
        # still has real bytes sitting on local disk rather than inside
        # the archive — added 2026-09-22 for embedded-media hits browsed
        # via their container's own File Browser folder (as opposed to
        # the standalone "Embedded Media" button, which already passes
        # real absolute paths as ui_path and needed no change here).
        self.local_path_overrides = local_path_overrides or {}
        self._stop           = False

    def stop(self):
        self._stop = True

    def _is_stopped(self) -> bool:
        return self._stop

    @staticmethod
    def _encode_jpeg(img):
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, 'JPEG', 85)
        data = bytes(buf.data())
        buf.close()
        return data

    def _locate(self, ui_path, view):
        """(physical, file_size, entry, real_path) for *ui_path*, or None.
        entry is a ZipEntry for an archive file; real_path a local file."""
        # A parser-generated local file (e.g. chrome_favicons.py's own
        # extracted .png, chrome_cache.py's .mhtml) is never an archive
        # entry -- path_resolver()/the zip's own namelist have nothing to
        # resolve it against. Same os.path.isabs() convention
        # hex_viewer._read_zip_bytes already uses for the identical
        # reason. A SYNTHETIC vpath (e.g. an embedded-media hit browsed via
        # its container's own File Browser folder) isn't itself absolute,
        # but local_path_overrides still names its real local file —
        # checked first since it's the more specific case.
        real_path = self.local_path_overrides.get(ui_path)
        if real_path is not None or os.path.isabs(ui_path):
            real_path = real_path or ui_path
            try:
                return real_path, os.path.getsize(real_path), None, real_path
            except OSError:
                return None
        physical = self.path_resolver(ui_path)
        file_size = self.zip_info_map.get(physical, 0)
        if view is None:
            return physical, file_size, None, None
        try:
            info = view.getinfo(physical)
        except KeyError:
            return physical, file_size, None, None
        return physical, file_size, ZipEntry(self.zip_path, physical, info), None

    def _decode(self, ext, entry, real_path):
        """Read and decode one uncached file: (thumbnail QImage, None), or
        (None, why) with one of the WHY_* texts. Runs on the decode pool."""
        size = self.thumb_size
        try:
            if real_path is not None:
                if os.path.getsize(real_path) == 0:
                    return None, self.WHY_EMPTY
                with open(real_path, 'rb') as lf:
                    kind = sniff_media_kind(ext, b'') or sniff_media_kind(ext, lf.read(4096))
                    if kind == 'video':
                        img = _video_thumbnail(('file', real_path), size, self._is_stopped)
                        return img, (None if img is not None else self.WHY_UNDECODABLE)
                    if kind != 'image':
                        return None, self.WHY_NOT_MEDIA
                    lf.seek(0)
                    data = lf.read()
            elif entry is not None:
                if entry.file_size == 0:
                    return None, self.WHY_EMPTY
                kind = sniff_media_kind(ext, b'') or sniff_media_kind(ext, entry.read(4096))
                if kind == 'video':
                    if self._stop:
                        return None, self.WHY_UNDECODABLE
                    if entry.is_stored:
                        where = ('slice', self.zip_path, entry.data_offset, entry.file_size)
                    else:
                        where = ('bytes', entry.read())
                    img = _video_thumbnail(where, size, self._is_stopped)
                    return img, (None if img is not None else self.WHY_UNDECODABLE)
                if kind != 'image':
                    return None, self.WHY_NOT_MEDIA
                data = entry.read()
            else:
                return None, self.WHY_UNREADABLE
        except Exception:
            return None, self.WHY_UNREADABLE
        img = _image_thumbnail(data, ext, size)
        return img, (None if img is not None else self.WHY_UNDECODABLE)

    def _cached_blobs(self, db, batch) -> dict:
        cached = {}
        if db is not None:
            placeholders = ','.join('?' * len(batch))
            try:
                for r in db.execute(
                    f'SELECT ui_path, file_size, data FROM thumbnails '
                    f'WHERE thumb_size=? AND ui_path IN ({placeholders})',
                    (self.thumb_size, *batch)
                ):
                    cached[(r[0], r[1])] = r[2]
            except sqlite3.Error:
                pass
        return cached

    def _misses(self, batch, view, db):
        """Emit the batch's cached thumbnails and unreadable files; yield
        (ui_path, file_size, ext, entry, real_path) for the rest."""
        cached = self._cached_blobs(db, batch)
        for ui_path in batch:
            loc = self._locate(ui_path, view)
            if loc is None:
                self.thumbnail_failed.emit(ui_path, self.WHY_UNREADABLE)
                continue
            physical, file_size, entry, real_path = loc
            ext = os.path.splitext(physical)[1].lower()
            blob = cached.get((ui_path, file_size))
            if blob:
                img = QImage()
                if img.loadFromData(blob):
                    self.thumbnail_ready.emit(ui_path, img)
                    continue
            yield ui_path, file_size, ext, entry, real_path

    def _where(self, entry, real_path):
        """How a worker process reads the file: by offset in the archive
        (stored entries, which is every file of a main FFS archive), whole
        bytes for a compressed one, or a local file. None: unreadable."""
        if real_path is not None:
            return ('file', real_path)
        if entry is None:
            return None
        if entry.is_stored:
            return ('slice', self.zip_path, entry.data_offset, entry.file_size)
        return ('bytes', entry.read())

    def _run_in_processes(self, view, db, pending, flush, n_batch) -> bool:
        """Misses made in thumb_decode's worker processes. False if stopped.

        When a worker dies (a file crashed its decoder) or is ended (stuck
        past TIMEOUT_S), every file in flight in that pool comes back
        BROKEN, not only the one to blame: labelling them all "Can't decode"
        marked good files wrong (21 of 24 in a test). So a broken file is
        tried again with the others, and after a second break on its own,
        where only its own crash can break it; only then is it labelled."""
        for batch in batched(list(self.items), n_batch):
            if self._stop:
                return False
            items = []
            for ui_path, file_size, ext, entry, real_path in self._misses(batch, view, db):
                if real_path is None and entry is not None and entry.file_size == 0:
                    self.thumbnail_failed.emit(ui_path, self.WHY_EMPTY)
                    continue
                try:
                    where = self._where(entry, real_path)
                except Exception:
                    where = None
                if where is None:
                    self.thumbnail_failed.emit(ui_path, self.WHY_UNREADABLE)
                    continue
                items.append((ui_path, file_size, ext, where))
            breaks: dict = {}
            todo = items
            while todo:
                together = [it for it in todo if breaks.get(it[0], 0) < 2]
                alone = [it for it in todo if breaks.get(it[0], 0) >= 2]
                broke = self._decode_group(together, db, pending, flush) if together else []
                if broke is None:
                    return False
                for it in alone:
                    again = self._decode_group([it], db, pending, flush)
                    if again is None:
                        return False
                    if again:       # broke its worker on its own: this file
                        self.thumbnail_failed.emit(it[0], self.WHY_UNDECODABLE)
                for it in broke:
                    breaks[it[0]] = breaks.get(it[0], 0) + 1
                todo = broke
        return True

    def _decode_group(self, items, db, pending, flush):
        """Decode *items* (ui_path, file_size, ext, where) in the worker
        processes, emitting each result; the items whose worker broke are
        returned (to try again), or None if stopped."""
        futures = {}
        for it in items:
            fut = thumb_decode.submit(it[3], it[2], self.thumb_size, db is not None)
            if fut is None:
                self.thumbnail_failed.emit(it[0], self.WHY_UNREADABLE)
                continue
            futures[fut] = it
        broke = []
        running_since: dict = {}
        while futures:
            if self._stop:
                for f in futures:
                    f.cancel()
                return None
            done, _ = wait(futures, timeout=0.2, return_when=FIRST_COMPLETED)
            now = time.monotonic()
            for f in futures:
                if f not in done and f.running():
                    running_since.setdefault(f, now)
            if not done and thumb_decode.stuck(running_since, now):
                thumb_decode.drop_pool(kill=True)   # everything in it comes back BROKEN
            for fut in done:
                it = futures.pop(fut)
                running_since.pop(fut, None)
                res = thumb_decode.outcome(fut)
                if res == thumb_decode.BROKEN:
                    broke.append(it)
                    continue
                ui_path, file_size = it[0], it[1]
                img, why, jpeg = thumb_decode.unpack(res)
                if img is None:
                    self.thumbnail_failed.emit(ui_path, why or self.WHY_UNDECODABLE)
                    continue
                self.thumbnail_ready.emit(ui_path, img)
                if db is not None and jpeg:
                    pending.append((ui_path, file_size, self.thumb_size, jpeg))
                    if len(pending) >= _THUMB_BATCH_COMMIT:
                        flush()
        return broke

    def _run_in_threads(self, view, db, pending, flush, n_batch) -> bool:
        """Misses decoded on threads of this process (thumb_decode
        unavailable). False if stopped."""
        # JPEG 2000 decodes in worker processes (jp2_decode): these
        # threads only wait for them, one per worker, so several decode
        # at once without holding up the other pictures
        jp2_pool = ThreadPoolExecutor(max_workers=max(1, jp2_decode.PROCESSES),
                                      thread_name_prefix='ffs-thumb-jp2')
        with jp2_pool, ThreadPoolExecutor(max_workers=_THUMB_DECODE_THREADS,
                                          thread_name_prefix='ffs-thumb') as pool:
            for batch in batched(list(self.items), n_batch):
                if self._stop:
                    pool.shutdown(wait=False, cancel_futures=True)
                    jp2_pool.shutdown(wait=False, cancel_futures=True)
                    return False
                futures = {}
                for ui_path, file_size, ext, entry, real_path in self._misses(batch, view, db):
                    target = jp2_pool if ext in jp2_decode.EXTENSIONS else pool
                    fut = target.submit(self._decode, ext, entry, real_path)
                    futures[fut] = (ui_path, file_size)
                for fut in as_completed(futures):
                    if self._stop:
                        pool.shutdown(wait=False, cancel_futures=True)
                        jp2_pool.shutdown(wait=False, cancel_futures=True)
                        return False
                    ui_path, file_size = futures[fut]
                    img, why = fut.result()
                    if img is None:
                        self.thumbnail_failed.emit(ui_path, why or self.WHY_UNDECODABLE)
                        continue
                    self.thumbnail_ready.emit(ui_path, img)
                    if db is not None:
                        jpeg = self._encode_jpeg(img)
                        if jpeg:
                            pending.append((ui_path, file_size, self.thumb_size, jpeg))
                            if len(pending) >= _THUMB_BATCH_COMMIT:
                                flush()
        return True

    def run(self):
        use_cache = bool(self.cache_dir)
        db = _open_cache_db(self.cache_dir) if use_cache else None
        _DB_BATCH = 50   # items per DB query — small so first thumbnails emit fast

        try:
            if db is not None:
                _purge_outdated_thumbnails(db)
            pending = []

            # Read via the local .zcd central-directory cache only — never
            # a raw zipfile.ZipFile on the main archive (this project's
            # own standing Convention has no exception for this case,
            # even to avoid a dropped thumbnail). The main FFS archive
            # itself is never compressed, so this is a direct offset seek
            # per entry. _view stays None when cache_dir is missing or the
            # cache isn't built yet — such an item simply gets no
            # thumbnail, the same honest skip as any unreadable file.
            _view = None
            if self.cache_dir:
                infos = _zcd_load(self.zip_path, self.cache_dir)
                if infos is not None:
                    _view = CachedZipView(self.zip_path, infos)

            def _flush():
                if db is not None and pending:
                    try:
                        db.executemany(
                            'INSERT OR REPLACE INTO thumbnails '
                            '(ui_path,file_size,thumb_size,data) '
                            'VALUES (?,?,?,?)', pending)
                        db.commit()
                    except sqlite3.Error:
                        pass
                    pending.clear()

            if thumb_decode.available():
                if not self._run_in_processes(_view, db, pending, _flush, _DB_BATCH):
                    return
            elif not self._run_in_threads(_view, db, pending, _flush, _DB_BATCH):
                return
            _flush()
        finally:
            if db is not None:
                db.close()
        self.finished_all.emit()


# Thumbnails saved before the HEIC double-rotation and video-rotation fixes
# (v0.50.16 and earlier) can be sideways; each case drops them once so they
# are made again. Recorded in casecache.db's processing_registry (ui_path ''),
# so a schema rebuild — which deletes the thumbnails anyway — needs nothing.
_THUMB_CACHE_LOGIC = '2'
_thumb_cache_checked: set = set()


def _purge_outdated_thumbnails(db) -> None:
    """Delete every cached thumbnail made by an older thumbnail decoder, once
    per case (see _THUMB_CACHE_LOGIC). Runs in a write transaction, so two
    workers starting together can't both purge after one has refilled."""
    key = db.execute('PRAGMA database_list').fetchone()[2]
    if key in _thumb_cache_checked:
        return
    try:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute(
            "SELECT logic_version FROM processing_registry "
            "WHERE ui_path='' AND capability='thumbnail_cache'").fetchone()
        if row is None or row[0] != _THUMB_CACHE_LOGIC:
            db.execute('DELETE FROM thumbnails')
            db.execute(
                "INSERT OR REPLACE INTO processing_registry "
                "(ui_path, capability, logic_version) "
                "VALUES ('', 'thumbnail_cache', ?)", (_THUMB_CACHE_LOGIC,))
        db.commit()
        _thumb_cache_checked.add(key)
    except sqlite3.Error:
        try:
            db.rollback()
        except sqlite3.Error:
            pass


# ── Mixin ─────────────────────────────────────────────────────────────────────

def _file_type_of(ui_path: str, overrides) -> str:
    """The File Browser's Type for a media path ('Picture', 'Graphic',
    'Video', ...): extension first, else the header scan's type
    (MediaViewerMixin._file_type_for's rule, usable off the window)."""
    ext = os.path.splitext(ui_path)[1].lower()
    if ext in GRAPHIC_EXTENSIONS:
        return 'Graphic'
    if ext in VIDEO_THUMB_EXTENSIONS:
        return 'Video'
    if ext in MEDIA_EXTENSIONS:
        return 'Picture'
    return overrides.get(ui_path, 'Other')


def _kind_of(ui_path: str, overrides, kind_types: dict) -> str:
    """'picture' | 'video' | 'graphics' (MediaViewerMixin._media_kind's rule)."""
    ft = _file_type_of(ui_path, overrides)
    for kind in ('graphics', 'video', 'picture'):
        if ft in kind_types[kind]:
            return kind
    return 'picture'


def _collapse_duplicates(paths, dup_files) -> list:
    """*paths* with each confirmed duplicate group (same md5 in *dup_files*)
    reduced to its first copy in *paths*' order: the one definition of
    "Hide Duplicates" (grid, "User Media (N · M to review)")."""
    if not dup_files:
        return list(paths)
    kept, out = set(), []
    for p in paths:
        info = dup_files.get(p)
        if info is not None:
            if info['md5'] in kept:
                continue
            kept.add(info['md5'])
        out.append(p)
    return out


def _media_list_compute(spec: dict) -> dict:
    """The Media Browser's active list from the folder's full one (run off
    the window by MediaViewerMixin._recompute_media_all_paths): duplicates
    collapsed, seen files left out, the kind filter and its sort. On a big
    case this is hundreds of thousands of paths (0.1-0.15 s of frozen
    window on IOS17's User Media, 2026-12-05); every step works in pieces
    or in Python, never one call over the whole list (off_window)."""
    all_paths = spec['paths']
    deduped = (_collapse_duplicates(all_paths, spec['dup_files']) if spec['hide_dups']
               else list(all_paths))
    out = {'hidden_by_dup': len(all_paths) - len(deduped)}
    if spec['hide_seen']:
        seen = spec['seen']
        paths = [p for p in deduped if p not in seen]
    else:
        paths = deduped
    out['hidden_by_seen'] = len(deduped) - len(paths)
    kind = spec['kind']
    if kind != 'all':
        overrides, kind_types = spec['overrides'], spec['kind_types']
        before = len(paths)
        paths = [p for p in paths if _kind_of(p, overrides, kind_types) == kind]
        out['hidden_by_type'] = before - len(paths)
        meta, sort_key = spec['metadata'], spec['sort_key']
        get_value = getattr(meta, 'get_value', None)
        if get_value is not None:
            keys = [get_value(p, sort_key) or 0 for p in paths]
        else:
            keys = [(meta.get(p) or {}).get(sort_key) or 0 for p in paths]
        order = off_window.sorted_chunked(range(len(paths)), key=keys.__getitem__,
                                          reverse=spec['sort_desc'])
        paths = [paths[i] for i in order]
    else:
        out['hidden_by_type'] = 0
    out['paths'] = paths
    return out


class MediaViewerMixin:
    """Methods and setup for the media-browser tab.

    Designed to be mixed into FastZipBrowser (QMainWindow).
    Accesses instance attributes set by FastZipBrowser.__init__ and _setup_media_tab.
    """

    # How many files make up one page — pagination only kicks in at all
    # once a folder's media count exceeds this; direct request, 2026-09-24:
    # "the page[nation] would only kick if there was more th[a]n 500 media
    # files selected" (the number itself was also the user's own). Now a
    # user preference (Preferences ▸ Media Browser, _media_page_size_pref
    # above) rather than a fixed constant — see that function's own
    # docstring for the direct follow-up that prompted this. self.
    # _media_page_size (set below in _setup_media_tab, re-snapshotted per
    # folder load in _start_thumbnail_load) is what every other method in
    # this class actually reads; _MEDIA_PAGE_SIZE_DEFAULT is only the
    # fallback used before the first real folder is ever loaded.

    def _setup_media_tab(self, status_style: str) -> QWidget:
        """Build the media-browser tab widget and initialise all media instance state.
        Returns the tab QWidget to be added to center_tabs.

        Uses a virtualized QListView grid (MediaFileListModel/
        MediaGridDelegate, both above) rather than one real QWidget per
        file, PLUS pagination (_load_media_page and friends) rather than
        loading a whole huge folder's thumbnails at once — see the
        module-level comment block above for the two real, separate
        fixes this represents (2026-09-24: the initial widget-count
        freeze fix, then the follow-up "does not really work... i want
        the viewer to be buttery smooth" replacing this class's own
        first loading strategy with the user's own proposed page-based
        one)."""
        self._thumb_worker: ThumbnailWorker | None = None
        self._media_page_prefetch_worker: ThumbnailWorker | None = None
        self._selected_media_path: str | None = None
        self._pending_media_selection: str | None = None
        self._media_full_dialog: MediaFullViewDialog | None = None
        self._media_context    = None
        self._media_total_files: int | None = None
        self._media_sort_desc: str = ""
        # The FULL folder's own media list (every page), vs. _media_model
        # which only ever holds the CURRENTLY DISPLAYED page — see
        # _load_media_page.
        self._media_all_paths: list = []
        self._media_page_index: int = 0
        self._media_page_size: int = _MEDIA_PAGE_SIZE_DEFAULT
        # The full context's own resolver maps, computed once per folder
        # load (cheap — no I/O, just dict comprehensions over already-
        # in-memory metadata) and reused by every page's own
        # ThumbnailWorker (both the current page's and the next page's
        # background prefetch) afterward.
        self._media_zip_info_map: dict = {}
        self._media_local_overrides: dict = {}

        # "Not Relevant"/seen-tracking state (added 2026-09-24 — see
        # CLAUDE.md's own Media Browser Conventions entry). All four are
        # (re)populated per folder load in _start_thumbnail_load, never
        # stale across folders. _media_all_paths_unfiltered is the TRUE
        # full folder list (every media file); _media_all_paths (above)
        # is the ACTIVE list after the hide-seen filter, if any, is
        # applied — see _recompute_media_all_paths.
        self._media_all_paths_unfiltered: list = []
        self._media_seen_paths: set = set()
        self._media_bookmarked_paths: set = set()
        self._media_hide_seen: bool = False
        # Picture/Video toggle (added 2026-10-11, direct request) —
        # 'all' | 'picture' | 'video', applied in
        # _recompute_media_all_paths alongside the hide-seen filter
        # above. Deliberately a LIVE, per-tab toggle rather than a
        # Preferences setting like hide-seen is: "a button to move
        # between video and picture" — the examiner wants to switch
        # mid-review, not dig into Preferences first.
        self._media_type_filter: str = 'all'
        # Set for real by _recompute_media_all_paths — see its own
        # comment for why these are tracked separately (a type-filter
        # reduction must never be mislabeled as a seen-filter one in the
        # status line).
        self._media_hidden_by_seen: int = 0
        self._media_hidden_by_type: int = 0
        # "Hide Duplicates" (moved here 2026-10-17 from the File Browser,
        # direct correction: "the hiding only happends when view the
        # selected files in the media browser... it only affect how many
        # files are present in that view"). Ticked by default; applied
        # in _recompute_media_all_paths. A per-session toggle, like the
        # Picture/Video one — not reset on folder change.
        self._media_hide_duplicates: bool = True
        self._active_view: dict | None = None    # the view shown (_open_view)
        self._media_hidden_by_dup: int = 0
        self._media_last_seen_batch: list | None = None
        self._media_last_seen_batch_page: int = 0
        # Which of the last "Not Relevant" batch's paths were actually
        # part of the tick-based selection before being deselected —
        # added 2026-10-03, see _on_media_not_relevant's own docstring.
        # Only these are re-added on Undo, not the whole batch blindly.
        self._media_last_seen_batch_deselected: list = []
        # ui_path -> hex color for a bookmarked file's grid outline
        # (added 2026-09-25) — see MediaGridDelegate.set_bookmark_colors
        # and db_utils.load_bookmark_colors.
        self._media_bookmark_colors: dict = {}

        self._media_model = MediaFileListModel()
        self._media_delegate = MediaGridDelegate(THUMB_SIZE)

        self._media_status = QLabel("Select a folder to view media")
        self._media_status.setStyleSheet(status_style)

        # Embedded-media sweep review button (added 2026-09-22 — see
        # app/embedded_media_scan.py and CLAUDE.md's own "Embedded-media
        # sweep" Conventions entry). Deliberately reuses this SAME grid/
        # ThumbnailWorker/MediaFullViewDialog pipeline rather than a
        # bespoke viewer — every extracted hit's `extracted_path` is a
        # real local absolute path, and this pipeline already handles
        # os.path.isabs() paths transparently (built earlier for Chrome
        # Cache Media/Favicons' own parser-generated local files), so no
        # changes were needed to the thumbnail/full-view code itself.
        self._media_showing_embedded = False
        self._embedded_media_btn = QPushButton("Embedded Media")
        self._embedded_media_btn.setVisible(False)
        self._embedded_media_btn.clicked.connect(self._show_embedded_media_hits)
        # True while a view's files (User Media, Web Cache Media, any view:
        # _show_view_files) or a review grid are shown rather than a folder;
        # ffs-explorer.py's _on_center_tab_changed then leaves the grid as
        # it is on a tab switch. Opening a folder (_load_media_from_file_model)
        # clears it. (A status-row button 2026-09-27, a bookmark-panel row
        # 2026-10-03, the Views dropdown since 2026-12-12.)
        self._media_showing_user_only = False

        # Picture/Video/Graphics preset toggle (added 2026-10-11, direct
        # request: "it is easy to miss [an] illegal movie if the first
        # frame is not illegal so it is better for the user to be able
        # to know when they are looking at images vers[us] video,"
        # extended the same day with a "Graphics" preset — see
        # _media_kind's own docstring for what each bucket means and
        # _MEDIA_TYPE_PRESETS above for each one's own filter+sort).
        # Four exclusive, checkable buttons rather than a dropdown — the
        # point is a fast, visible-at-a-glance mode switch mid-review,
        # not a settings choice.
        self._media_type_all_btn = QPushButton("All")
        self._media_type_picture_btn = QPushButton("Pictures")
        self._media_type_video_btn = QPushButton("Videos")
        self._media_type_graphics_btn = QPushButton("Graphics")
        self._media_type_group = QButtonGroup(self)
        self._media_type_group.setExclusive(True)
        self._media_type_buttons = {
            self._media_type_all_btn: 'all',
            self._media_type_picture_btn: 'picture',
            self._media_type_video_btn: 'video',
            self._media_type_graphics_btn: 'graphics',
        }
        for btn in self._media_type_buttons:
            btn.setCheckable(True)
            self._media_type_group.addButton(btn)
        self._media_type_all_btn.setChecked(True)
        self._media_type_group.buttonClicked.connect(self._on_media_type_filter_changed)

        self._media_hide_dup_chk = QCheckBox("Duplicates")
        self._media_hide_dup_chk.setChecked(self._media_hide_duplicates)
        self._media_hide_dup_chk.setToolTip(
            "Shows one thumbnail per confirmed duplicate group (same MD5) "
            "in this view — the File Browser still lists every copy.\n"
            "Bookmarking a file while this is on bookmarks every copy of "
            "it, wherever it is in the archive.\n"
            "Has no effect until Process Case's duplicate detection has "
            "been run at least once.")
        self._media_hide_dup_chk.toggled.connect(self._on_media_hide_duplicates_toggled)
        # "Hide: Duplicates Seen" (owner 2026-12-12): Seen was a Preferences
        # setting, and the User Media / Web Cache lists ignored it. Here both
        # sit where reviewing happens and every list obeys them; a view sets
        # both to its own default (_set_active_view), and with no view they
        # are the remembered setting (_media_hide_seen_pref).
        self._media_hide_seen_chk = QCheckBox("Seen")
        self._media_hide_seen_chk.setChecked(_media_hide_seen_pref())
        self._media_hide_seen_chk.setToolTip(
            "Hide files already marked \"Not Relevant\" (seen). A bookmarked "
            "file is always shown.\nOff: they are shown dimmed.")
        self._media_hide_seen_chk.toggled.connect(self._on_media_hide_seen_toggled)

        status_row = QHBoxLayout()
        status_row.addWidget(self._media_status, 1)
        status_row.addWidget(QLabel("Hide:"))
        status_row.addWidget(self._media_hide_dup_chk)
        status_row.addWidget(self._media_hide_seen_chk)
        status_row.addWidget(self._media_type_all_btn)
        status_row.addWidget(self._media_type_picture_btn)
        status_row.addWidget(self._media_type_video_btn)
        status_row.addWidget(self._media_type_graphics_btn)
        status_row.addWidget(self._embedded_media_btn)
        status_row_widget = QWidget()
        status_row_widget.setLayout(status_row)

        # Page navigation row. Two independently-visible groups within
        # ONE row widget (see _update_media_page_nav_visibility) — Prev/
        # label/Next only appear once a folder is genuinely paginated
        # (unchanged original behavior), but Undo/"Not Relevant" show
        # whenever the folder has ANY real media at all, even just one
        # file — added 2026-10-04, direct request: "i need to have the
        # not relevant button on the bottom even when there is not
        # enough images to make it worth[]while to have a next and
        # previous[,] because if there is only one image in a folder i
        # want to be able to say not relevant." The whole row was
        # previously hidden as a unit whenever a folder wasn't paginated
        # (n_pages <= 1), which made "Not Relevant" completely
        # unreachable for a single-image folder — exactly this gap.
        self._media_page_prev_btn = QPushButton("◀ Prev")
        self._media_page_prev_btn.clicked.connect(self._on_media_prev_page)
        self._media_page_label = QLabel("")
        self._media_page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._media_page_next_btn = QPushButton("Next ▶")
        self._media_page_next_btn.clicked.connect(self._on_media_next_page)
        # No scroll-to-bottom requirement (removed 2026-09-25, direct
        # request: "make it that the next button works all the time") —
        # see _update_media_next_button_enabled's own docstring.
        self._media_page_next_btn.setToolTip(
            "Go to the next page (a bookmarked file is shown when you go "
            "back, not here)")
        # "Not Relevant ▶" / "↺ Undo" — added 2026-09-24 (as "Not
        # Interested"), renamed 2026-09-25 direct request: a button that
        # marks every file on the CURRENT page (except any bookmarked one
        # — a bookmark is itself a statement that the file IS of
        # interest) as "seen" and moves on, plus an Undo for the last such
        # batch. Visible whenever the folder has ANY real media at all —
        # NOT scoped to "only when paginated" any more (see
        # _update_media_page_nav_visibility — a direct follow-up request
        # closed that original gap for a single-image folder). Greyed
        # out until scrolled to the bottom of the page, same as "Next" —
        # see _update_media_next_button_enabled, which now drives both.
        # For the one-image case this was added for, the content already
        # fits with nothing to scroll (_update_media_next_button_enabled
        # treats `maximum() <= 0` as already-at-the-bottom), so the
        # button is enabled immediately — but a single PAGE can still
        # hold many items (up to the page-size preference) that need
        # scrolling through first, same gate as always in that case.
        self._media_not_relevant_btn = QPushButton("Not Relevant ▶")
        self._media_not_relevant_btn.setToolTip(
            "Mark every file on this page as seen (except bookmarked "
            "ones) and move to the next page — scroll to the bottom of "
            "this page to enable")
        self._media_not_relevant_btn.clicked.connect(
            self._on_media_not_relevant)
        self._media_undo_seen_btn = QPushButton("↺ Undo")
        self._media_undo_seen_btn.setToolTip(
            "Undo the last \"Not Relevant\" batch")
        self._media_undo_seen_btn.setEnabled(False)
        self._media_undo_seen_btn.clicked.connect(self._on_media_undo_seen)
        # Order: Prev | (label) | Undo | Not Relevant | Next — direct
        # request, 2026-09-25 ("i would like it to be undo 'Not Relevant'
        # Next").
        page_nav_row = QHBoxLayout()
        page_nav_row.addWidget(self._media_page_prev_btn)
        page_nav_row.addWidget(self._media_page_label, 1)
        page_nav_row.addWidget(self._media_undo_seen_btn)
        page_nav_row.addWidget(self._media_not_relevant_btn)
        page_nav_row.addWidget(self._media_page_next_btn)
        self._media_page_nav_widget = QWidget()
        self._media_page_nav_widget.setLayout(page_nav_row)
        self._media_page_nav_widget.setVisible(False)

        self._media_view = QListView()
        self._media_view.setModel(self._media_model)
        self._media_view.setItemDelegate(self._media_delegate)
        self._media_view.setViewMode(QListView.ViewMode.IconMode)
        self._media_view.setResizeMode(QListView.ResizeMode.Adjust)
        self._media_view.setMovement(QListView.Movement.Static)
        self._media_view.setFlow(QListView.Flow.LeftToRight)
        self._media_view.setWrapping(True)
        self._media_view.setUniformItemSizes(True)
        self._media_view.setGridSize(self._media_delegate.cell_size())
        self._media_view.setSpacing(4)
        # ExtendedSelection (not SingleSelection) — added 2026-09-24 for
        # bookmarking a multi-file selection ("keyboard shortcuts that
        # can be used to bookmark a selection of files... this should
        # work in file browser and media browser"). A plain click still
        # behaves exactly as before (selects just that one item, clearing
        # any others) — Qt's own default ExtendedSelection behavior for
        # an unmodified click; Ctrl/Shift-click add to or range-extend
        # the selection, same convention as the File Browser's own table.
        self._media_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._media_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._media_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._media_view.clicked.connect(self._on_media_item_clicked)
        self._media_view.doubleClicked.connect(self._on_media_item_double_clicked)
        self._media_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._media_view.customContextMenuRequested.connect(self._show_media_context_menu)
        # "Next" is gated on having scrolled to the bottom of the current
        # page — see _update_media_next_button_enabled's own docstring.
        # valueChanged catches an actual scroll; rangeChanged catches a
        # resize or the page's own content finishing layout, either of
        # which can change what "at the bottom" means without the user
        # having scrolled at all.
        self._media_view.verticalScrollBar().valueChanged.connect(
            self._update_media_next_button_enabled)
        self._media_view.verticalScrollBar().rangeChanged.connect(
            self._update_media_next_button_enabled)

        media_tab = QWidget()
        media_tab_layout = QVBoxLayout(media_tab)
        media_tab_layout.setContentsMargins(0, 4, 0, 0)
        media_tab_layout.setSpacing(2)
        media_tab_layout.addWidget(self._build_media_view_row())
        media_tab_layout.addWidget(status_row_widget)
        media_tab_layout.addWidget(self._media_view, stretch=1)
        media_tab_layout.addWidget(self._media_page_nav_widget)
        return media_tab

    def _refresh_embedded_media_button(self):
        """Shows/labels the "Embedded Media" button with the real current
        hit count, or hides it entirely when there are none — same "never
        show a choice that doesn't apply yet" convention the ProcessDialog
        scope controls already follow. Cheap (COUNT query), safe to call
        on every case load and after a scan finishes."""
        count = 0
        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    count = db.execute(
                        'SELECT COUNT(*) FROM embedded_media_hits').fetchone()[0]
            except Exception:
                count = 0
        self._embedded_media_btn.setVisible(count > 0)
        self._embedded_media_btn.setText(f"Embedded Media ({count:,})")

    def _show_embedded_media_hits(self):
        """Loads every recorded embedded-media hit into the SAME
        thumbnail grid a folder's media normally uses — see this
        method's own module-level Conventions entry for why no new
        thumbnail/full-view code was needed. Sets _media_showing_embedded
        so _on_center_tab_changed's own tab-switch reload logic (which
        compares against the CURRENT FOLDER's media files) leaves this
        view alone rather than silently reverting to the last-selected
        folder the next time the examiner switches tabs away and back;
        cleared by _load_media_from_file_model itself, the moment the
        examiner picks an ordinary folder again.

        Uses the SAME synthetic vpaths _inject_embedded_media already
        computed (container/display_name, with per-container name
        collisions already disambiguated) as the grid's own ui_path for
        each item — added 2026-09-23, direct follow-up: this used to pass
        each hit's raw content-hash extracted_path (e.g.
        ".../embedded_media/95/9535bf70....jpg") straight through as
        ui_path, so the status bar (_select_media_item's own
        `self.status_bar.showMessage(ui_path)`) and every tooltip showed
        a meaningless hash filename instead of the real
        "<container>/<display_name>" path an identical click coming from
        the File Browser hierarchy already shows. Re-injecting here
        (cheap — a DB read plus dict rebuilding, same cost
        _refresh_embedded_media_button's own COUNT query already pays
        every time this button is shown) rather than trusting whatever
        the last injection happened to leave in place keeps this button
        correct even if it's clicked in the same session a scan just
        finished, before any other trigger has re-run it."""
        if not self._case_dir:
            return
        self._inject_embedded_media()
        media_paths = [
            vpath
            for container in sorted(self._embedded_media_containers)
            for vpath in self.folder_map.get(container, [])
            if os.path.isfile(self.full_metadata.get(vpath, {}).get(
                '_embedded_media_source', ''))
            # Excludes a genuinely 0-byte hit — same "don't show it in the
            # viewer" rule _is_media_file applies to an ordinary folder's
            # media; a 0-byte extracted file can never decode to a real
            # thumbnail either way.
            and self.full_metadata.get(vpath, {}).get('size', 0) > 0
        ]
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                recovered = sum(1 for h in load_embedded_media_hits(db) if h.get('recovered'))
        except Exception:
            recovered = 0
        self._bookmark_media_hold = False
        self._media_showing_embedded = True
        self._media_context = tuple(media_paths)
        # _start_thumbnail_load (below) renders the final status text
        # ("{count} media file(s) of {total} file(s){sort_desc}")
        # immediately -- model population needs no decode wait, see that
        # method's own docstring -- so this is passed through rather than
        # set directly here.
        sort_desc = (f" from the embedded-media sweep"
                    + (f" — {recovered:,} recovered from deleted content"
                       if recovered else ""))
        # Reset the Picture/Video/Graphics toggle — see
        # _load_media_from_file_model's own docstring for why switching
        # to any different view (an ordinary folder OR, as here, a whole
        # alternate aggregate view) must never leave a stale type filter
        # from whatever was last browsed silently hiding everything.
        self._media_type_filter = 'all'
        self._media_type_all_btn.setChecked(True)
        self._start_thumbnail_load(media_paths, len(media_paths), sort_desc)

    def _user_media_candidate_paths(self, keys=None) -> list[str]:
        """Every real media file across the WHOLE archive sitting
        under one of FastZipBrowser._user_media_include_prefixes()'s
        own default user-content locations — the RAW candidate set,
        before either the ignore-list or seen-status exclusion is
        applied. Factored out 2026-10-03 (previously inlined in
        _user_media_paths) so that function and the two "review what
        got excluded" actions below (_user_media_seen_paths/
        _user_media_ignored_paths, for the right-click "Show Media
        Marked 'Not Relevant'"/"Show Media Excluded by Ignore List"
        actions) all agree on exactly what counts as a User Media
        LOCATION candidate in the first place — one shared definition,
        never three copies that could drift apart on what "a user
        media location" even means.

        Folder-level excludes belong to user_media_ignore_list.py (its
        own folder-prefix entries, added via that right-click menu),
        applied downstream in _user_media_paths() — NOT here. A second,
        separate "user_media_exclude" field was briefly added to
        scan_rules.py on 2026-10-10 then reverted the same day, direct
        correction: it duplicated this already-working, already-UI-
        wired mechanism rather than surfacing it."""
        prefixes = self._user_media_include_prefixes()
        # the scan folders' own confirmed-noise subfolders (scan_excludes) are
        # out of User Media too, as they are out of every Process Case stage
        adapter = getattr(self, '_adapter', None)
        excludes = tuple(adapter.scan_excludes()) if adapter is not None else ()
        # Media extracted from web cache records (cached site images, ads,
        # thumbnails) isn't user-created content — left out of User Media by
        # owner decision, 2026-10-22; still visible inside each record.
        cache_children = getattr(self, '_cache_media_children', frozenset())
        # and the files holding only such a record's body (a Firefox entry, a
        # WebKit -blob and its Blobs/ copy): the same picture, shown once,
        # as the record's child (2026-12-12)
        cache_bodies = getattr(self, '_cache_body_files', frozenset())
        # _is_user_media_path's own test, checked FIRST and in C (one set
        # lookup + one startswith(tuple)): most entries sit outside these
        # folders, so the costlier media check now runs only on the rest.
        # Same list either way; on IOS17 this scan was ~1.2 s of the
        # reopen's GUI-thread time (the User Media count).
        import scan_rules
        norm = [p.rstrip('/') for p in prefixes]
        exact, starts = scan_rules.folder_match(norm)    # '' (whole partition): every path
        folder_map = self.folder_map
        # Kept until what it reads changes, in memory and in casecache.db
        # (_um_saved_version): it changes only when files are added
        # (nested archives unpacked, media carved) or re-typed (header scan,
        # LevelDB), all Process Case runs, or when the locations change.
        # Built at every case open and panel refresh it cost ~4-6.5 s on 2.19
        # million entries (2026-11-22). The ignore list and seen files are
        # applied after (_user_media_paths), fresh each time.
        overrides = getattr(self, '_header_type_overrides', None) or {}
        n_keys = len(self.full_metadata) if keys is None else len(keys)   # as scanned
        memo_key = (id(self.full_metadata), n_keys, id(folder_map), len(folder_map),
                    tuple(prefixes), excludes, id(cache_children), len(cache_children),
                    id(cache_bodies), len(cache_bodies),
                    id(overrides), len(overrides))
        memo = getattr(self, '_um_candidates_memo', None)
        if memo is not None and memo[0] == memo_key:
            return list(memo[1])
        saved_as = self._um_saved_version(list(prefixes) + ['-' + e for e in excludes],
                                          n_keys, folder_map, cache_children, overrides)
        if saved_as:
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    raw = load_blob(db, _UM_BLOB_KEY, saved_as)
                if raw is not None:
                    found = json.loads(raw)
                    self._um_candidates_memo = (memo_key, found)
                    return list(found)
            except Exception:
                pass
        # the file table's USER_MEDIA bits, made at the first-open parse
        # (file_table.user_media_paths; None when they can't answer: then
        # the folders are walked as before)
        import file_table
        under = None if keys is not None else file_table.user_media_paths(
            self.full_metadata, prefixes)
        if under is None:
            under = self._user_media_files_under(norm, folder_map)
        if under is None:
            # *keys*: a list of full_metadata's keys taken on the GUI thread, so
            # this can run on _USER_MEDIA_POOL without iterating a dict the GUI
            # thread may be adding to (lookups are safe; iteration isn't).
            under = (p for p in (self.full_metadata if keys is None else keys)
                     if p in exact or p.startswith(starts))
        found = sorted(
            p for p in under
            if p not in folder_map
            and p not in cache_children
            and p not in cache_bodies
            and not (excludes and p.startswith(excludes))
            and self._is_media_file(p)
        )
        self._um_candidates_memo = (memo_key, found)
        if saved_as:
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    save_blob(db, _UM_BLOB_KEY, saved_as, json.dumps(found).encode())
            except Exception:
                pass
        return list(found)

    def _user_media_files_under(self, roots, folder_map):
        """Every file key at or under *roots*, from the folder tree (only
        those folders' child lists are read), plus files added this session
        (full_metadata.top) under them; None for a plain-dict file list
        (no file table), where the caller scans every key instead. The same
        keys as that scan: every file of the file table sits in its
        folder's child list (the tree is built from them)."""
        md = self.full_metadata
        top = getattr(md, 'top', None)
        if top is None:
            return None
        out = set()
        for root in roots:
            if root in folder_map:
                stack = [root]
                while stack:
                    for c in folder_map.get(stack.pop(), ()):
                        if c in folder_map:
                            stack.append(c)
                        else:
                            out.add(c)
            elif root in md:
                out.add(root)
        import scan_rules
        exact, starts = scan_rules.folder_match(roots)
        out.update(p for p in list(top) if (p in exact or p.startswith(starts)) and p in md)
        return out

    def _um_saved_version(self, prefixes, n_keys, folder_map, cache_children, overrides):
        """The version the saved User Media candidates are stored under:
        the file table, how many files and folders the case has now, the
        locations, the web-cache files, the header-type results, and the
        case's newest run-log row (every Process Case stage adds one).
        None when the case has no file table (nothing is saved then)."""
        table = getattr(self.full_metadata, 'table', None)
        case_dir = getattr(self, '_case_dir', None)
        if table is None or not case_dir:
            return None
        try:
            with closing(_open_results_db(case_dir)) as db:
                last_run = db.execute("SELECT MAX(id) FROM run_log").fetchone()[0] or 0
        except Exception:
            return None
        where = hashlib.sha1(repr(sorted(prefixes)).encode()).hexdigest()[:12]
        return (f"{_UM_BLOB_VERSION}|{os.path.basename(table.path)}|{n_keys}|{len(folder_map)}|"
                f"{where}|{len(cache_children)}|{len(overrides)}|{last_run}")

    def _user_media_paths_async(self, callback, purpose: str, include_seen: bool = False) -> None:
        """Build _user_media_paths() on _USER_MEDIA_POOL and call
        callback(paths) back on the GUI thread. In the v0.50.17 exe on
        IOS17 the synchronous build froze the window ~1.6 s at every case
        open (the bookmark panel's count) and 1.5-2 s on a click of the
        row. *purpose* ('panel', 'click') keeps one sequence per caller: a
        newer request of the same purpose supersedes an older one, without
        cancelling the other caller's. Dropped if another case was opened
        meanwhile; built on the GUI thread instead if the background build
        fails (e.g. the folder tree changed under it)."""
        seqs = self.__dict__.setdefault('_user_media_seqs', {})
        seq = seqs[purpose] = seqs.get(purpose, 0) + 1
        metadata = self.full_metadata
        # a copy, iterated on the worker: a C-level list of a dict (~10 ms
        # for 830k entries), or the file table's cheap copy (file_table.py),
        # whose paths are read in full only by the worker
        keys = metadata.copy() if hasattr(metadata, 'table') else list(metadata)
        # the panel's list is built on the case-open lane when the window
        # has one, after the other case-open jobs, not beside them
        pool = (getattr(self, '_case_open_pool', None) or _USER_MEDIA_POOL
                if purpose == 'panel' else _USER_MEDIA_POOL)
        fut = pool.submit(self._user_media_paths, keys, include_seen)
        if purpose == 'panel' and hasattr(self, '_track_load_job'):
            self._track_load_job('User Media list', fut)

        def _poll():
            if seqs.get(purpose) != seq or self.full_metadata is not metadata:
                return
            if not fut.done():
                QTimer.singleShot(20, _poll)
                return
            try:
                paths = fut.result()
            except Exception:
                paths = self._user_media_paths(include_seen=include_seen)
            callback(paths)

        QTimer.singleShot(5, _poll)

    def _user_media_paths(self, keys=None, include_seen: bool = False) -> list[str]:
        """The real, shared list of every User Media LOCATION candidate
        (_user_media_candidate_paths) that is NEITHER on
        user_media_ignore_list.py's own list NOR already marked
        "seen" — one function (2026-10-03) for both the User Media
        view's files and its "to review" count in the Views dropdown
        (ffs-explorer.py's _refresh_view_counts), so the two can't drift.
        A plain in-memory dict scan plus one small SELECT, cheap enough
        to re-run on every panel refresh (bookmark add/delete/color-
        change, case load, and — added 2026-10-03 — every "Not
        Relevant"/"Undo" click, since marking or unmarking a file as
        seen is exactly what changes this count) — never on every
        tick.

        Direct clarification, 2026-10-03: ""[this] button is me[a]nt
        to show all the files that are in the locations... designated
        as user media that the user has not yet viewed" — the seen
        exclusion is therefore UNCONDITIONAL here, never gated by the
        "hide seen files" Media Browser preference the way an ordinary
        folder's own grid is (_recompute_media_all_paths) — this
        entry's whole purpose is "what's left to review," so it always
        excludes seen content regardless of that separate, general
        display toggle.

        Reads the seen-set FRESH from caseresults.db rather than
        self._media_seen_paths — that attribute is only ever populated
        once some folder has actually been loaded in the Media Browser
        this session (_start_thumbnail_load), so it can be stale/empty
        when this is called from the bookmark panel before the examiner
        has ever visited that tab, or after reopening a case with
        already-seen files persisted from an earlier session."""
        ignored = self._shared_ignore_test()
        # include_seen: the view's "Hide Seen" is off (the files marked
        # "Not Relevant" are shown too, dimmed by the grid)
        seen_paths = set() if include_seen else self._load_seen_media_paths_fresh()
        return [
            p for p in self._user_media_candidate_paths(keys)
            if not ignored(p) and p not in seen_paths
        ]

    def _shared_ignore_test(self):
        """The shared ignore list as one test (FfsAdapter.ignore_test: the
        same one the header scan, zips and the embedded-media sweep use)."""
        adapter = getattr(self, '_adapter', None)
        test = adapter.ignore_test() if adapter is not None else None
        return test or (lambda _p: False)

    def _load_seen_media_paths_fresh(self) -> set:
        """A small shared helper — read caseresults.db's own current
        seen-set directly, never the possibly-stale/empty
        self._media_seen_paths (see _user_media_paths' own docstring
        for exactly why). Factored out 2026-10-03 once a second real
        caller (_user_media_seen_paths) needed the identical read."""
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                return load_seen_media_paths(conn)
        except Exception:
            return set()

    def _user_media_seen_paths(self) -> list[str]:
        """User Media LOCATION candidates that have been marked "seen"
        (i.e. dismissed via "Not Relevant") — added 2026-10-03, direct
        request: a right-click review action "to show the user all the
        media files that were classed as user media files but the
        user has indicated are [ir]relevant," so a "Not Relevant" click
        made in haste can be double-checked later rather than simply
        vanishing from view for good."""
        seen_paths = self._load_seen_media_paths_fresh()
        return [p for p in self._user_media_candidate_paths() if p in seen_paths]

    def _user_media_ignored_paths(self) -> list[str]:
        """User Media LOCATION candidates excluded by
        user_media_ignore_list.py's own list — either a direct file
        entry or a folder-level entry covering it — added 2026-10-03,
        direct request: a right-click review action to "check the
        file[s] [the examiner has] ignored and check that the location
        [they have] decided will never have user data is in fact
        correct." Lets a folder-level "this will never have real user
        content" judgment be sanity-checked against what it's actually
        hiding, not just trusted forever once made."""
        ignored = self._shared_ignore_test()
        return [p for p in self._user_media_candidate_paths() if ignored(p)]

    def _web_cache_media_paths(self, include_seen: bool = False) -> list[str]:
        """Media from web cache records (A-75) not yet marked "seen" and not
        on the User Media ignore list: the "Web Cache Media" view's files.
        include_seen: as _user_media_paths."""
        ignored = self._shared_ignore_test()
        seen_paths = set() if include_seen else self._load_seen_media_paths_fresh()
        return sorted(
            p for p in getattr(self, '_cache_media_children', ()) or ()
            if p not in seen_paths and not ignored(p))

    def _show_view_files(self, media_paths: list, list_name: str, sort_desc: str,
                         view: dict, tab: str = 'media') -> None:
        """The last step of opening a view (_open_view): select *media_paths*
        and show them in the Media Browser (*tab* 'media') or the File
        Browser ('files'). Formerly the User Media / Web Cache Media
        bookmark rows' click (2026-10-03 to 2026-12-12), and the same steps:

        - nothing found: a status message, nothing changed, nothing asked;
        - unsaved ticks: the bookmark groups' "Replace Current Selection?"
          (_selection_at_risk / _warn_before_losing_selection; Cancel does
          nothing at all, not even change tabs);
        - "Only Show Selected" on: the point is showing only these files,
          also in a folder opened from the Selected Only tree (2026-10-08);
        - each FILE ticked, never a folder (a ticked folder would select
          every other file in it too, 2026-10-03), made off the window;
        - the selection marked unchanged, so moving on to a bookmark group
          asks only if it was changed since."""
        self.status_bar.clearMessage()
        if not media_paths:
            self.status_bar.showMessage(
                f"\"{list_name}\" has no not-yet-viewed files right now.", 4000)
            return
        if self._selection_at_risk():
            choice = self._warn_before_losing_selection()
            if choice == 'cancel':
                return
            if choice == 'save' and not self._save_current_selection_as_new_group():
                return
        # no bookmark group is the one shown any more (see that
        # attribute's docstring, ffs-explorer.py's __init__)
        self._active_bookmark_group_id = None
        self._active_bookmark_group_paths = set()
        self._bookmark_media_hold = False
        if getattr(self, '_selected_only_filter_chk', None) is not None:
            self._selected_only_filter_chk.setChecked(True)
        self._deselect_all_files()
        self._set_active_view(view)
        if tab == 'files':
            self.center_tabs.setCurrentIndex(0)
            self._apply_view_to_file_browser(view)
        else:
            self.center_tabs.setCurrentIndex(1)
            self._media_showing_user_only = True
            self._media_context = tuple(media_paths)
            self._apply_view_media_filter(view)
            self._update_view_line()
            self._start_thumbnail_load(media_paths, len(media_paths), sort_desc)
        # The ticks: the selection set (with its folders counted) is made
        # off the window and swapped in when it lands; made here it was
        # ~0.12 s of frozen window for 312,783 files (2026-12-05).
        # dropped if the selection is reset meanwhile (_deselect_all_files
        # clears the token) or another case is open
        token = self._user_media_tick_token = object()
        case_dir = self._case_dir

        def ticked(selection):
            self._select_user_media_files_and_folders(selection)
            self._selection_dirty = False
        import selection_state
        off_window.run('user media ticks', selection_state.FileSelection, media_paths,
                       done=ticked,
                       still_valid=lambda: (getattr(self, '_user_media_tick_token', None) is token
                                            and self._case_dir == case_dir))
        self._selection_dirty = False

    # ── Views (app/file_browser_presets.py, owner 2026-12-12) ───────────────
    # A view is a preset that says where to look as well as what to show:
    # choosing one replaces the selection with the files it finds, as the
    # former User Media / Web Cache Media bookmark rows did (and through the
    # same steps: _show_view_files). It needs the Process Case
    # stages its result depends on (file_browser_presets.required_stages):
    # missing ones are offered first, and the view opens when they are done.

    _VIEW_STAGE_LABELS = {
        file_browser_presets.STAGE_HEADER_SCAN: "Header scan: Standard (every file except folders that hold no user data)",
        file_browser_presets.STAGE_EMBEDDED_MEDIA: "Embedded media sweep",
        file_browser_presets.STAGE_DUPLICATES: "Duplicate detection (for Hide Duplicates)",
    }

    def _ignore_list_rerun_needed(self, stage: str) -> bool:
        """True when the embedded-media sweep last ran with an ignore-list
        entry that has since been taken off the list: the files under it
        were never read, so it must run again (ffs-explorer.py
        _save_ignore_list_used). A case processed before the list was shared
        (no record) left nothing out. The header scan reads ignored files
        too (2026-12-12), so it is never asked for here."""
        from db_utils import load_case_setting
        if stage != file_browser_presets.STAGE_EMBEDDED_MEDIA:
            return False
        import user_media_ignore_list
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                raw = load_case_setting(db, f'{stage}_ignore_list', '')
            used = set(json.loads(raw)) if raw else set()
        except Exception:
            return False
        return bool(used - set(user_media_ignore_list.load()))

    def _view_stage_on_record(self, stage: str) -> bool:
        """True when this case has run Process Case's *stage* (the records
        Process Case itself reads to tick or untick its boxes)."""
        import process_stages
        from db_utils import load_case_setting, load_run_history
        try:
            if self._ignore_list_rerun_needed(stage):
                return False
            if stage == file_browser_presets.STAGE_EMBEDDED_MEDIA:
                return process_stages.embedded_media_on_record(self._case_dir)
            with closing(_open_results_db(self._case_dir)) as db:
                if stage == file_browser_presets.STAGE_HEADER_SCAN:
                    # Standard (2) or Everything (3): the older Tier 1 read only
                    # unknown-extension files, so a renamed picture was missed
                    return int(load_case_setting(db, 'header_scan_complete_tier', '0') or 0) >= 2
                if stage == file_browser_presets.STAGE_DUPLICATES:
                    return any(r['complete'] for r in load_run_history(db, 'duplicate_detection'))
        except Exception:
            return False
        return True

    def _view_missing_stages(self, view: dict) -> list:
        return [st for st in file_browser_presets.required_stages(view)
                if not self._view_stage_on_record(st)]

    def _open_view_by_name(self, name: str, tab: str = 'media') -> None:
        view = file_browser_presets.find(name)
        if file_browser_presets.is_view(view):
            self._open_view(view, tab)

    def _open_view(self, view: dict, tab: str = 'media') -> None:
        """Choose *view*: process first if it needs it (asked; No leaves
        everything as it was), then its files are found and shown in the
        Media Browser (*tab* 'media') or the File Browser ('files')."""
        if not self._case_dir:
            return
        missing = self._view_missing_stages(view)
        if missing:
            if not self._ask_process_for_view(view, missing):
                return
            self._open_process_dialog(
                preselect_header_scan=file_browser_presets.STAGE_HEADER_SCAN in missing,
                preselect_embedded_media=file_browser_presets.STAGE_EMBEDDED_MEDIA in missing)
            # opened when what the run added has been loaded (the tree, the
            # injected media), if the stages are now on record
            self._open_view_when_idle(view, tab, self._case_dir)
            return
        self._find_view_paths(view, lambda paths: self._show_view(view, paths, tab))

    def _ask_process_for_view(self, view: dict, missing: list) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Process the case first")
        box.setText(f"\"{view['name']}\" needs the case to be processed first.")
        box.setInformativeText(
            "Not run yet on this case:\n"
            + "\n".join(f"  • {self._VIEW_STAGE_LABELS.get(st, st)}" for st in missing)
            + "\n\nOpen Process Case now? The view opens when it has finished.")
        yes = box.addButton("Process Case…", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Not Now", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(yes)
        box.exec()
        return box.clickedButton() is yes

    def _open_view_when_idle(self, view: dict, tab: str, case_dir: str) -> None:
        if self._case_dir != case_dir:
            return
        running = getattr(self, '_load_jobs_running', None)
        if running is not None and running():
            QTimer.singleShot(200, lambda: self._open_view_when_idle(view, tab, case_dir))
            return
        missing = self._view_missing_stages(view)
        if missing:
            self.status_bar.showMessage(
                f"\"{view['name']}\" not opened: still not run: "
                + ", ".join(self._VIEW_STAGE_LABELS.get(st, st) for st in missing), 8000)
            return
        self._find_view_paths(view, lambda paths: self._show_view(view, paths, tab))

    def _find_view_paths(self, view: dict, callback) -> None:
        """callback(paths): the files *view* selects, before its filter."""
        include_seen = not view.get('hide_seen', True)
        src = file_browser_presets.view_source(view)
        if src == file_browser_presets.SOURCE_USER_MEDIA:
            self.status_bar.showMessage(f"Finding {view['name']}…")
            self._user_media_paths_async(callback, 'click', include_seen=include_seen)
        elif src == file_browser_presets.SOURCE_WEB_CACHE:
            callback(self._web_cache_media_paths(include_seen=include_seen))
        else:
            callback(self._view_folder_files(view))

    def _view_folder_files(self, view: dict) -> list:
        """Every file under the view's folders that this case has (a folder
        missing from this case adds nothing), without the ignore list:
        that list belongs to User Media."""
        folder_map = self.folder_map
        out: list = []
        seen: set = set()
        for folder in (view.get('source') or {}).get('folders') or []:
            folder = folder.rstrip('/')
            if folder in folder_map:
                files = self._collect_files_recursive(folder)
            elif folder in self.full_metadata:
                files = [folder]
            else:
                continue
            for f in files:
                if f not in seen:
                    seen.add(f)
                    out.append(f)
        return out

    def _show_view(self, view: dict, paths: list, tab: str) -> None:
        src = file_browser_presets.view_source(view)
        desc = {file_browser_presets.SOURCE_USER_MEDIA: " from known user-created locations",
                file_browser_presets.SOURCE_WEB_CACHE: " from web cache records"}.get(
                    src, f" from the folders of \"{view['name']}\"")
        self._show_view_files(paths, view['name'], desc, view, tab)

    def _reset_views_for_new_case(self) -> None:
        """Another case is opening: no view is shown and the counts are
        the old case's."""
        self._active_view = None
        if getattr(self, '_view_count_labels', None) is not None:
            self._view_count_labels.clear()
            self._refresh_media_view_combo()
            self._update_view_line()

    def _set_active_view(self, view: dict | None) -> None:
        """The view now shown (None: none). A view puts its Hide Duplicates
        and Hide Seen settings on the ticks; with none, Seen goes back to
        the remembered setting. Nothing is re-loaded here."""
        self._active_view = dict(view) if view else None
        if hasattr(self, '_media_hide_dup_chk'):
            if view is not None:
                self._set_tick_quietly(self._media_hide_dup_chk,
                                       bool(view.get('hide_duplicates', True)))
                self._media_hide_duplicates = self._media_hide_dup_chk.isChecked()
            self._set_tick_quietly(self._media_hide_seen_chk,
                                   bool(view.get('hide_seen', True)) if view is not None
                                   else _media_hide_seen_pref())
        self._sync_media_view_combo()
        self._update_view_line()

    @staticmethod
    def _set_tick_quietly(chk, on: bool) -> None:
        chk.blockSignals(True)
        chk.setChecked(on)
        chk.blockSignals(False)

    def _leave_view(self, message: str | None = None) -> None:
        """No view any more (the selection and the ticks stay as they are)."""
        if getattr(self, '_active_view', None) is None:
            return
        name = self._active_view['name']
        self._active_view = None
        self._set_tick_quietly(self._media_hide_seen_chk, _media_hide_seen_pref())
        self._sync_media_view_combo()
        self._update_view_line()
        self.status_bar.showMessage(message or f"Left the view \"{name}\".", 6000)

    def _view_default_media_kind(self, view: dict) -> str:
        types = set((view.get('type_filter') or {}).get('types') or [])
        for kind, name in self._SORT_PRESET_NAME_FOR_KIND.items():
            preset = file_browser_presets.find(name)
            if types and preset and set((preset.get('type_filter') or {}).get('types') or []) == types:
                return kind
        return 'all'

    def _view_is_changed(self, view: dict) -> bool:
        return (self._media_type_filter != self._view_default_media_kind(view)
                or self._media_hide_dup_chk.isChecked() != bool(view.get('hide_duplicates', True))
                or self._media_hide_seen_chk.isChecked() != bool(view.get('hide_seen', True)))

    # ── the Views row (Media Browser) ──

    def _build_media_view_row(self) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.addWidget(QLabel("View:"))
        self._media_view_combo = QComboBox()
        self._media_view_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._media_view_combo.setToolTip(
            "A view selects the files it finds (and ticks them) and shows them "
            "with its own filter. Make and edit views with the File Browser's "
            "preset Edit / New.")
        self._media_view_combo.activated.connect(self._on_media_view_chosen)
        lay.addWidget(self._media_view_combo)
        self._media_view_folders_btn = QPushButton("Folders…")
        self._media_view_folders_btn.setFlat(True)
        self._media_view_folders_btn.setToolTip("Show which folders this view looks in.")
        self._media_view_folders_btn.clicked.connect(self._show_view_folders)
        lay.addWidget(self._media_view_folders_btn)
        self._media_view_line = QLabel()
        self._media_view_line.setTextFormat(Qt.TextFormat.RichText)
        self._media_view_line.linkActivated.connect(self._on_view_line_link)
        self._media_view_line.setMinimumWidth(1)
        lay.addWidget(self._media_view_line, 1)
        self._view_count_labels: dict = {}
        self._refresh_media_view_combo()
        return row

    def _refresh_media_view_combo(self) -> None:
        combo = getattr(self, '_media_view_combo', None)
        if combo is None:
            return
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("No view: folders and selection as chosen", None)
        for v in file_browser_presets.views():
            combo.addItem(self._view_count_labels.get(v['name'], v['name']), v['name'])
        combo.blockSignals(False)
        self._sync_media_view_combo()

    def _sync_media_view_combo(self) -> None:
        combo = getattr(self, '_media_view_combo', None)
        if combo is None:
            return
        view = getattr(self, '_active_view', None)
        i = combo.findData(view['name']) if view else 0
        combo.blockSignals(True)
        combo.setCurrentIndex(max(i, 0))
        combo.blockSignals(False)
        self._media_view_folders_btn.setEnabled(view is not None)

    def _set_view_count_label(self, name: str, label: str) -> None:
        """A view's dropdown text with its counts (e.g. "User Media
        (13,457 · 10,707 to review)"), filled in once counted."""
        labels = getattr(self, '_view_count_labels', None)
        if labels is None:
            return
        labels[name] = label
        combo = self._media_view_combo
        i = combo.findData(name)
        if i >= 0:
            combo.setItemText(i, label)

    def _on_media_view_chosen(self, index: int) -> None:
        name = self._media_view_combo.itemData(index)
        if name is None:
            self._leave_view()
        else:
            self._open_view_by_name(name, 'media')
        # a Cancel (selection prompt, processing) leaves the view as it was
        QTimer.singleShot(0, self._sync_media_view_combo)

    def _update_view_line(self) -> None:
        line = getattr(self, '_media_view_line', None)
        if line is None:
            return
        view = getattr(self, '_active_view', None)
        if view is None:
            line.setText("")
            return
        kind = self._media_type_filter
        filt = {'all': 'All', 'picture': 'Pictures', 'video': 'Videos',
                'graphics': 'Graphics'}.get(kind, kind)
        changed = self._view_is_changed(view)
        parts = [f"filter: {filt}" + (" (changed)" if changed else "")]
        links = ['<a href="reset">Reset</a>'] if changed else []
        links.append('<a href="save">Save as View…</a>')
        line.setText("  ·  ".join(parts) + "  &nbsp;" + "  ".join(links))

    def _on_view_line_link(self, link: str) -> None:
        view = getattr(self, '_active_view', None)
        if view is None:
            return
        if link == 'reset':
            fresh = file_browser_presets.find(view['name']) or view
            self._open_view(fresh, 'media')
        elif link == 'save':
            self._save_as_view(view)

    def _save_as_view(self, view: dict) -> None:
        """A new view: the shown view's source, with the filter and Hide
        ticks as they are now."""
        name, ok = QInputDialog.getText(self, "Save as View", "Name of the new view:",
                                        text=f"{view['name']} (copy)")
        name = (name or "").strip()
        if not ok or not name:
            return
        if file_browser_presets.find(name) is not None:
            QMessageBox.warning(self, "Save as View",
                                f"There is already a filter or view named \"{name}\".")
            return
        kind = self._media_type_filter
        preset = file_browser_presets.find(self._SORT_PRESET_NAME_FOR_KIND.get(kind, ''))
        new = {k: v for k, v in view.items() if k != 'builtin'}
        new.update(name=name, kind=file_browser_presets.KIND_VIEW,
                   type_filter=(preset or {}).get('type_filter') if kind != 'all' else None,
                   hide_duplicates=self._media_hide_dup_chk.isChecked(),
                   hide_seen=self._media_hide_seen_chk.isChecked())
        file_browser_presets.upsert(new)
        self._active_view = new
        self._refresh_views_everywhere()
        self._update_view_line()

    def _refresh_views_everywhere(self) -> None:
        """After a view is added, edited or deleted."""
        self._refresh_media_view_combo()
        if hasattr(self, '_refresh_preset_combo'):
            self._refresh_preset_combo(select=getattr(self, '_active_preset_name', None))

    def _show_view_folders(self) -> None:
        view = getattr(self, '_active_view', None)
        if view is None:
            return
        src = file_browser_presets.view_source(view)
        if (src in (file_browser_presets.SOURCE_USER_MEDIA, file_browser_presets.SOURCE_WEB_CACHE)
                and hasattr(self, '_show_user_media_folders')):
            self._show_user_media_folders()     # Preferences ▸ Media & Views
            return
        folders = (view.get('source') or {}).get('folders') or []
        lines = [f"{f}" + ("" if f.rstrip('/') in self.folder_map or f in self.full_metadata
                           else "   (not on this case)") for f in folders]
        text = "\n".join(lines) or "No folders."
        QMessageBox.information(self, f"{view['name']}: where it looks", text)

    def _on_media_hide_seen_toggled(self, checked: bool) -> None:
        """Hide Seen: with no view it is the remembered setting; in a view
        it is the view's own (until Reset / Save as View). The User Media
        and Web Cache lists leave seen files out when they are made, so a
        view's list is made again with them in (or out)."""
        if getattr(self, '_active_view', None) is None:
            try:
                QSettings(_SETTINGS_ORG, _SETTINGS_APP).setValue('media_hide_seen', bool(checked))
            except Exception:
                pass
        self._media_hide_seen = checked
        self._update_view_line()
        view = getattr(self, '_active_view', None)
        if view is not None and self._media_showing_user_only:
            src = file_browser_presets.view_source(view)
            if src != file_browser_presets.SOURCE_FOLDERS:
                probe = dict(view, hide_seen=checked)

                def reload(paths, name=view['name']):
                    if (getattr(self, '_active_view', None) or {}).get('name') != name:
                        return
                    self._media_context = tuple(paths)
                    kind = self._media_type_filter
                    self._start_thumbnail_load(paths, len(paths), self._media_sort_desc)
                    self._media_type_filter = kind
                self._find_view_paths(probe, reload)
                return
        if self._media_all_paths_unfiltered:
            self._recompute_media_all_paths(then=lambda: (self._load_media_page(0),
                                                          self._update_media_status_text()))

    def _apply_view_media_filter(self, view: dict | None) -> None:
        """The Picture/Video/Graphics button matching the view's type filter
        (one of the three built-in filters), else All."""
        self._media_type_filter = 'all'
        btn = self._media_type_all_btn
        types = set(((view or {}).get('type_filter') or {}).get('types') or [])
        for kind, name in getattr(self, '_SORT_PRESET_NAME_FOR_KIND', {}).items():
            preset = file_browser_presets.find(name)
            if types and preset and set((preset.get('type_filter') or {}).get('types') or []) == types:
                self._media_type_filter = kind
                btn = getattr(self, f'_media_type_{kind}_btn', btn)
        btn.setChecked(True)

    def _show_user_media_seen_files(self) -> None:
        """Preferences ▸ Media Browser ▸ "Show Media Marked 'Not
        Relevant'" (the User Media bookmark row's right-click until
        2026-12-12) — added 2026-10-03, direct request:
        a review action "to show the user all the media files that
        were classed as user media files but the user has indicated
        are [ir]relevant," so a "Not Relevant" click made in haste (or
        just worth a second look later) can be double-checked rather
        than vanishing from view for good. A pure REVIEW action —
        deliberately does NOT tick/select anything (unlike "User
        Media" itself), since the point here is only to look, not to
        build a selection out of content already dismissed as not
        worth reviewing.

        force_show_seen=True on the _start_thumbnail_load call —
        FIXED 2026-10-03, a real, confirmed bug: without it, the
        "hide seen files" preference (ON by default) filtered every
        single result right back out, since this view's entire
        result IS the seen set — see _start_thumbnail_load's own
        docstring for the full root-cause writeup."""
        media_paths = self._user_media_seen_paths()
        self._bookmark_media_hold = False
        self._media_showing_user_only = True
        self._media_context = tuple(media_paths)
        sort_desc = " marked \"Not Relevant\" in known user-created locations"
        self._media_type_filter = 'all'
        self._media_type_all_btn.setChecked(True)
        self._start_thumbnail_load(media_paths, len(media_paths), sort_desc,
                                   force_show_seen=True)

    def _show_user_media_ignored_files(self) -> None:
        """Preferences ▸ Media Browser ▸ "Show Media Excluded by Ignore
        List" (the User Media bookmark row's right-click until
        2026-12-12) — added 2026-10-03, direct
        request: a review action to "check the file[s] [the examiner
        has] ignored and check that the location [they have] decided
        will never have user data is in fact correct." Covers BOTH
        real ignore shapes (user_media_ignore_list.is_ignored already
        handles either) — an individual file ignored directly, or a
        whole folder ignored as "this will never have real user
        content," letting that judgment call be sanity-checked against
        what it's actually hiding rather than trusted forever once
        made. Same pure-REVIEW shape as _show_user_media_seen_files —
        no ticking/selecting.

        force_show_seen=True for the same reason
        _show_user_media_seen_files now passes it — an ignored file
        that ALSO happens to be marked seen must still show up here
        (this view is about ignore-status, not seen-status; the two
        are independent), not be silently dropped by the "hide seen
        files" preference."""
        media_paths = self._user_media_ignored_paths()
        self._bookmark_media_hold = False
        self._media_showing_user_only = True
        self._media_context = tuple(media_paths)
        sort_desc = " excluded by the User Media ignore list"
        self._media_type_filter = 'all'
        self._media_type_all_btn.setChecked(True)
        self._start_thumbnail_load(media_paths, len(media_paths), sort_desc,
                                   force_show_seen=True)

    def _is_media_file(self, ui_path: str) -> bool:
        """True if ui_path counts as media — either by extension (the
        common, cheap case) or by its header-scan-derived type override
        (added 2026-09-23, direct report: "the media viewer only uses
        file ext to determine if the file is a media file... even though
        we have scanned the headers and labeled them as media files").
        Confirmed real before fixing: _header_type_overrides is exactly
        the same magic-byte-derived dict the File Browser's own Type
        column already reads (_classify_entry), populated by a Tier
        1/2/3 header scan for a file whose extension is missing or
        wrong — every MEDIA_EXTENSIONS check in this project used to
        skip it. The single shared predicate here (not a copy per call
        site — same "one shared predicate, never two that could drift"
        principle _header_candidate_matches already established) is
        used by _load_media_from_file_model below AND by
        ffs-explorer.py's own _on_center_tab_changed, which computes an
        equivalent "what does the Media Browser currently show" tuple to
        decide whether a tab switch needs a reload — those two
        computations silently disagreeing would either skip a needed
        reload or force an unneeded one.

        Once a path passes this gate, the actual thumbnail decode
        already handles it correctly regardless of extension —
        ThumbnailWorker calls sniff_media_kind(ext, data) with the real
        bytes already loaded, and that function's own magic-byte
        fallback needed no change.

        Also excludes a genuinely 0-byte file — direct request,
        2026-09-24: "if there are 0 byte files do not show them in the
        viewer." A 0-byte file can never decode to a real thumbnail
        (nothing for ThumbnailWorker to read), so it would only ever show
        as a permanent blank cell; checked here, in the one shared
        predicate, rather than as a separate filter in
        _load_media_from_file_model alone, so ffs-explorer.py's own
        _on_center_tab_changed keeps computing the identical "what should
        the grid show" set this docstring already requires — a size
        check added in only one of the two places would silently
        reintroduce exactly the kind of drift this predicate exists to
        prevent."""
        if not self._is_media_type(ui_path):
            return False
        return self.full_metadata.get(ui_path, {}).get('size', 0) > 0

    def _is_media_type(self, ui_path: str) -> bool:
        """The type half of _is_media_file (extension, or header-scan type);
        the other half is a size above 0."""
        if os.path.splitext(ui_path)[1].lower() in MEDIA_EXTENSIONS:
            return True
        return self._header_type_overrides.get(ui_path) in ('Picture', 'Graphic', 'Video')

    # Extensions that carry the "first frame may not show everything"
    # risk the grid badge (set_video_paths) warns about — real video
    # formats AND gif (an animated GIF has the exact same risk, even
    # though it's bucketed as 'graphics', not 'video', for the type
    # filter above — these are deliberately two SEPARATE questions:
    # "what review bucket does this belong in" vs "could this thumbnail
    # be hiding something its first frame doesn't show"). Independent of
    # the Type-based Picture/Graphic/Video split below — this badge has
    # never been, and still isn't, driven by a preset.
    _FRAME_RISK_EXTENSIONS = VIDEO_THUMB_EXTENSIONS | {'.gif'}

    # Preset name (app/file_browser_presets.py) that owns each bucket's
    # own sort order — see _preset_sort.
    _SORT_PRESET_NAME_FOR_KIND = {'picture': 'Pictures', 'video': 'Videos', 'graphics': 'Graphics'}
    _SORT_HEADER_TO_RAW_KEY = {'Modified': 'mtime', 'Created': 'btime',
                              'Changed': 'ctime', 'Size (Bytes)': 'size'}

    # Fallback Type set per bucket, read from the shared File Browser
    # preset store first (_preset_types) — these only matter when that
    # store can't be read, or a preset was deleted/edited into having no
    # type_filter at all. 'Graphic'/'Picture'/'Video' are real Type
    # column values (ffs-explorer.py's _EXT_TO_TYPE, header_scan.py's
    # classify_magic) — see _file_type_for.
    _FALLBACK_KIND_TYPES = {'graphics': frozenset({'Graphic'}),
                            'video':    frozenset({'Video'}),
                            'picture':  frozenset({'Picture'})}

    def _preset_sort(self, name: str, fallback: tuple) -> tuple:
        """(raw_metadata_key, descending) from preset *name*'s own first
        sort level, mapped via _SORT_HEADER_TO_RAW_KEY — or *fallback* if
        that preset/sort level is missing or its column isn't one of the
        four this raw-metadata-keyed sort can express (Name/App/Path/Type
        have no raw numeric equivalent to sort fast on here)."""
        try:
            preset = file_browser_presets.find(name)
            if preset:
                for sl in preset.get('sort', []):
                    raw_key = self._SORT_HEADER_TO_RAW_KEY.get(sl.get('column'))
                    if raw_key:
                        return (raw_key, bool(sl.get('descending')))
        except Exception:
            pass
        return fallback

    def _preset_types(self, name: str, fallback: frozenset) -> frozenset:
        """The real Type set from File Browser preset *name*'s own File
        Type checklist (its 'type_filter'), or *fallback* if that preset
        is missing, has no type_filter (e.g. edited into a different
        shape), or the store can't be read."""
        try:
            preset = file_browser_presets.find(name)
            if preset:
                tf = preset.get('type_filter')
                if tf and tf.get('types'):
                    return frozenset(tf['types'])
        except Exception:
            pass
        return fallback

    def _resolve_media_type_sets(self) -> None:
        """Refreshes the Type sets _media_kind() buckets by, from the
        SAME shared store the File Browser's own preset dropdown edits
        (app/file_browser_presets.py) — added 2026-10-11 ("this is were
        the video,graphics,picture preset are and they can be altered"),
        revised the same day from an extension-list lookup to a Type-set
        lookup once the presets themselves switched from a Name/
        ends_with text filter to the File Type checklist, direct
        request: "i do not want you to use ext for the filter i want
        you to seperate out png and gif into graphic type both via the
        ext and the header scan[,] so that the filter only need to use
        the type without filltering further and missing some images."
        Called once per _recompute_media_all_paths() pass
        (file_browser_presets.load() is itself mtime-cached, so this is
        one cheap stat() call, not a real re-parse) rather than inside
        _media_kind() itself, which runs in a per-file loop over
        potentially thousands of paths."""
        self._kind_types = {
            kind: self._preset_types(name, self._FALLBACK_KIND_TYPES[kind])
            for kind, name in self._SORT_PRESET_NAME_FOR_KIND.items()
        }

    def _file_type_for(self, ui_path: str) -> str:
        """The same 'Picture'/'Graphic'/'Video'/... Type value the File
        Browser's own Type column would show for ui_path — reimplemented
        here (rather than imported from ffs-explorer.py's _EXT_TO_TYPE)
        since this app/ module can't import back from the top-level
        script. Extension first; for an extensionless file, falls back
        to the same header-scan-derived override dict the File Browser's
        own _classify_entry already falls back to for an 'Other'
        extension — so a PNG/GIF recovered only by magic bytes gets
        'Graphic' here too, not 'Picture', now that header_scan.
        classify_magic's own signature table makes that same split (see
        header_scan.py's _SIGNATURES)."""
        return _file_type_of(ui_path, self._header_type_overrides)

    def _media_kind(self, ui_path: str) -> str:
        """'picture' | 'video' | 'graphics' for the Picture/Video/
        Graphics preset toggle — added 2026-10-11, direct request: "it
        is easy to miss [an] illegal movie if the first frame is not
        illegal so it is better for the user to be able to know when
        they are looking at images vers[us] video," revised the same day
        to add the 'graphics' bucket, then again to classify by the real
        Type value (_file_type_for) checked against each preset's own
        Type set (_resolve_media_type_sets) instead of an extension list,
        once PNG/GIF got their own 'Graphic' Type (both by extension AND
        by header-scan magic bytes — see header_scan.py's _SIGNATURES)
        specifically so this never again has to fall back to guessing
        from an extension list and risk missing an image, per direct
        request. Only ever called on a path _is_media_file already said
        yes to, so there's always a real answer either way.

        Relies on _resolve_media_type_sets having already set
        self._kind_types for this pass (done once at the top of
        _recompute_media_all_paths, the only real caller) — falls back
        to _FALLBACK_KIND_TYPES if called before that (e.g. a future
        caller that forgets to)."""
        return _kind_of(ui_path, self._header_type_overrides,
                        getattr(self, '_kind_types', self._FALLBACK_KIND_TYPES))

    def _has_frame_risk(self, ui_path: str) -> bool:
        """True if ui_path's thumbnail might not show the whole story —
        drives the grid's own video-play badge, independent of
        _media_kind's Type-based bucketing (see _FRAME_RISK_EXTENSIONS'
        own comment for why GIF is in both but a true video extension
        never counts as 'graphics')."""
        ext = os.path.splitext(ui_path)[1].lower()
        if ext in self._FRAME_RISK_EXTENSIONS:
            return True
        if ext in MEDIA_EXTENSIONS or ext in GRAPHIC_EXTENSIONS:
            return False
        return self._header_type_overrides.get(ui_path) == 'Video'

    def _file_model_media(self) -> tuple[tuple, int]:
        """(media paths, file count) of the File Browser's visible rows, in
        their order: one pass, kept by the model until its rows change
        (FileTableModel.cached) or the folders or header-scan types do.
        Shared by the tab-switch check (_on_center_tab_changed) and
        _load_media_from_file_model, which each made their own pass over
        every row before: 10 s per switch on 2.19 million rows."""
        model = self.file_model
        self._install_media_flagger(model)
        return model.flagged_rows()

    def _install_media_flagger(self, model) -> None:
        """Give a File Browser model the per-row "is media" flag, worked out
        as its rows are added (FileTableModel.set_row_flagger), so a tab
        switch only reads it. Called when a model is installed and before
        reading; worked out again when the header-scan types change.

        The flag is _is_media_file for a file row, with the size taken from
        the row's own Size cell (written from the same size field) rather
        than the file table: per row, the file-table reads made the first
        switch take 36 s on 1.56 million rows (2026-11-21)."""
        over = self._header_type_overrides
        sc = model._size_col

        def flag(r):
            if r[2] >= 0:                      # a folder (its file count)
                return False
            if sc < 0 or sc >= len(r[0]):
                return self._is_media_file(r[1])
            return (self._is_media_type(r[1])
                    and r[0][sc].replace(',', '').strip('0 ') != '')
        model.set_row_flagger(flag, (id(over), len(over)))
        if hasattr(model, 'set_path_flagger') and sc >= 0:
            # The same flag from the path, without building the row
            # (LazySelectionModel): a file row's Size cell is its size
            # field written with commas (_build_entry_cols), so "the cell
            # is not 0" is "the size is not 0"; a folder is never media.
            meta = self.full_metadata
            size = getattr(meta, 'get_size', lambda p: meta.get(p, {}).get('size', 0))

            def path_flag(p, is_folder):
                return not is_folder and self._is_media_type(p) and bool(size(p))
            model.set_path_flagger(path_flag, (id(over), len(over)))

    def _load_media_from_file_model(self):
        """Load the media tab using exactly the current visible file model
        rows. Also exits the Embedded Media/User Media alternate views —
        picking an ordinary folder (or an aggregate/bookmark view) is
        what "picks an ordinary folder again" means in each feature's own
        docstring.

        Resets the Picture/Video/Graphics preset toggle back to "All" —
        added 2026-10-11, direct bug report: a Videos/Pictures/Graphics
        selection made in one folder used to silently carry over to the
        NEXT folder navigated to, with no visible indicator — a folder
        with no matching files then rendered as "shows nothing," read as
        the whole feature being broken rather than a stale filter still
        being active ("i want it like before to show the media files in
        that location[,] i just want to be able to filter for video,
        picture or graphics or all in that folder"). Every real call site
        of this method IS a fresh "picked a folder" moment (same-folder
        refreshes — "Not Relevant"/Undo — go straight through
        _recompute_media_all_paths/_load_media_page instead, never back
        through here), so resetting unconditionally on every call is
        correct, not just a narrow special case."""
        self._bookmark_media_hold = False
        self._media_showing_embedded = False
        self._media_showing_user_only = False
        # inside a view (a folder of its Selected Only tree) the filter
        # chosen stays on (owner 2026-12-12); a folder outside it has left
        # the view already (on_folder_selected)
        if getattr(self, '_active_view', None) is None:
            self._media_type_filter = 'all'
            self._media_type_all_btn.setChecked(True)
        model = self.file_model

        media_context, total_files = self._file_model_media()
        media_paths = list(media_context)

        self._media_context = media_context

        if 0 <= model._sort_col < len(model._headers):
            arrow = "↑" if model._sort_order == Qt.SortOrder.AscendingOrder else "↓"
            sort_desc = f", sorted by {model._headers[model._sort_col]} {arrow}"
        else:
            sort_desc = ""

        self._start_thumbnail_load(media_paths, total_files, sort_desc)

    def _start_thumbnail_load(self, media_paths, total_files=None, sort_desc="",
                              force_show_seen: bool = False):
        """Records *media_paths* as the folder's own FULL media list
        (_media_all_paths — not necessarily what's shown, once paginated)
        and loads the first page (or the page containing a pending File-
        Browser-driven selection, if one's waiting). See _load_media_page
        for the actual per-page work; this method's own job is just the
        once-per-folder-load setup (resolver maps, the overall status
        text, retiring any stale workers from the previous folder).

        *force_show_seen* — added 2026-10-03, a real bug found by
        direct report: "when i [click the] not relevant option[,]
        noting was displayed in the media gall[e]ry." Root cause: this
        method always re-reads the "hide seen files" preference
        (`_media_hide_seen_pref()`, ON by default) and
        `_recompute_media_all_paths()` then unconditionally filters
        OUT every path already in `_media_seen_paths` — correct for an
        ordinary folder, but catastrophic for
        `_show_user_media_seen_files`'s own review grid, whose ENTIRE
        result set is, by definition, already-seen files: with the
        default preference on, every single one got filtered right
        back out, leaving the grid genuinely empty — not a display
        bug, the active list itself really was emptied. Pass True to
        force `_media_hide_seen` off for THIS load (and therefore this
        whole view, until the examiner navigates to an ordinary folder
        — _load_media_from_file_model resets it back to the real
        preference on its own next call), so a file's own seen-status
        is never used to hide it from a view whose entire point is to
        show files BY their seen (or ignored) status."""
        self._retire_worker(self._thumb_worker)
        self._thumb_worker = None
        self._retire_worker(self._media_page_prefetch_worker)
        self._media_page_prefetch_worker = None
        self._media_delegate.clear()
        self._selected_media_path = None
        self._media_all_paths_unfiltered = list(media_paths)
        # A "Not Relevant" batch only ever applies to the folder it was
        # clicked in — a fresh folder load starts with nothing to undo.
        self._media_last_seen_batch = None
        self._media_undo_seen_btn.setEnabled(False)
        # Snapshotted once per folder load, not re-read mid-navigation —
        # see _media_page_size_pref's own docstring for why.
        self._media_page_size = _media_page_size_pref()
        self._media_hide_seen = False if force_show_seen else self._media_hide_seen_chk.isChecked()

        if not media_paths or not self.zip_path:
            self._media_all_paths = []
            self._media_seen_paths = set()
            self._media_bookmarked_paths = set()
            self._media_bookmark_colors = {}
            self._media_delegate.set_seen_paths(set())
            self._media_delegate.set_bookmark_colors({})
            self._media_delegate.set_video_paths(set())
            self._media_page_index = 0
            self._media_model.set_items([])
            self._update_media_page_nav_visibility(paginated=False)
            self._media_status.setText(
                "No media files" if self.zip_path else "Select a folder to view media")
            self._clear_hex_preview()
            return

        # Loaded fresh from caseresults.db on every folder load (not
        # cached across folders) — cheap (three small SELECTs) and means a
        # "Not Relevant"/bookmark change made elsewhere in the same
        # session is always picked up correctly here.
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                self._media_seen_paths = load_seen_media_paths(conn)
                self._media_bookmarked_paths = load_all_bookmarked_paths(conn)
                self._media_bookmark_colors = load_bookmark_colors(conn)
        except Exception:
            self._media_seen_paths = set()
            self._media_bookmarked_paths = set()
            self._media_bookmark_colors = {}
        self._media_delegate.set_seen_paths(self._media_seen_paths)
        self._media_delegate.set_bookmark_colors(self._media_bookmark_colors)

        self._media_total_files = total_files
        self._media_sort_desc   = sort_desc

        # Built per fetched page (_media_zip_info_for), not here for every
        # media file: 31,696 lookups (IOS17 Selected Only mobile/) were a
        # visible part of the freeze when the grid filled.
        self._media_zip_info_map = {}
        # Embedded-media hits browsed via their container's own File
        # Browser folder (as opposed to the standalone "Embedded Media"
        # button, which already passes real absolute paths and needs no
        # override) — see ThumbnailWorker's own local_path_overrides
        # docstring.
        # An embedded-media file is added while the app runs
        # (_inject_embedded_media), after the case's file table was written
        # (ZipMetadataWorker packs it before anything is injected), so with
        # file_table.FileList it is always in the in-memory layer (`top`).
        # Only that layer is searched: reading every media file's record
        # took 6.8 s for 316,716 media files (2026-11-21).
        meta = self.full_metadata
        layer = getattr(meta, 'top', None)
        if layer is not None:
            wanted = set(media_paths) if layer else ()
            self._media_local_overrides = {
                p: src for p, m in layer.items()
                if p in wanted and (src := (m or {}).get('_embedded_media_source'))
            }
        else:
            self._media_local_overrides = {
                p: src for p in media_paths
                if (src := meta.get(p, {}).get('_embedded_media_source'))
            }

        def show_first_page():
            self._update_media_status_text()
            target_page = 0
            pending = self._pending_media_selection
            if pending:
                try:
                    target_page = self._media_all_paths.index(pending) // self._media_page_size
                except ValueError:
                    pending = None
            self._load_media_page(target_page)
            if pending:
                self._select_media_item(pending)
            self._pending_media_selection = None
        # the active list is made off the window; the page shows when it
        # lands. Until then the grid is empty (never the previous folder's
        # files under this folder's name).
        self._media_all_paths = []
        self._media_model.set_items([])
        self._recompute_media_all_paths(then=show_first_page)

    # FALLBACK sort per Picture/Video/Graphics button (added 2026-10-11,
    # direct request: "a sort fa[c]tion like excel were you can set
    # multiple sorts... save this as a setting that can be quickly
    # used[;] for example picture could be one and that would have
    # pictures and sort[ed] by newest first... for graphic[s] size may
    # be the one[,] as... the bigger one[s] are more likel[y] to have
    # value if any do"). Each preset is (sort_key, descending). 'all' has
    # no preset-driven sort at all (files stay in whatever order
    # _media_all_paths_unfiltered already built them in — unaffected by
    # this feature).
    #
    # Superseded as the PRIMARY source by _preset_sort reading the real,
    # editable File Browser preset (app/file_browser_presets.py) once
    # editing one there was asked to affect this button too — see
    # _resolve_media_type_sets' own comment for the same story on the
    # Video/Graphics Type sets. This dict is what's used when that store
    # can't be read, or the matching preset has no sort level on a
    # column this raw-metadata-keyed sort can express.
    _MEDIA_TYPE_PRESETS = {
        'picture':  ('mtime', True),   # newest first
        'video':    ('mtime', True),   # newest first
        'graphics': ('size', True),    # biggest first
    }

    def _collapse_duplicate_paths(self, paths) -> list:
        """*paths* with each confirmed duplicate group (same md5,
        self._duplicate_files) reduced to its FIRST copy in *paths*' own
        order — the one shared definition of "Hide Duplicates", used by
        _recompute_media_all_paths for the grid and by ffs-explorer.py's
        bookmark panel for "User Media (N · M to review)", so the two
        numbers can never disagree."""
        return _collapse_duplicates(paths, getattr(self, '_duplicate_files', {}))

    def _update_media_status_text(self) -> None:
        """The Media Browser status line ("N media file(s) of M file(s),
        sorted by ... (x hidden as seen, ...)") — factored out of
        _start_thumbnail_load 2026-10-17 so the "Hide Duplicates" toggle
        can refresh its own count without a full folder reload."""
        total_files = self._media_total_files
        of_total = f" of {total_files:,} file(s)" if total_files is not None else ""
        notes = []
        if self._media_hidden_by_dup:
            notes.append(f"{self._media_hidden_by_dup:,} duplicate(s) hidden")
        if self._media_hidden_by_seen:
            notes.append(f"{self._media_hidden_by_seen:,} hidden as seen")
        if self._media_hidden_by_type:
            notes.append(f"{self._media_hidden_by_type:,} not "
                         f"{self._media_type_filter}")
        hidden_note = f" ({', '.join(notes)})" if notes else ""
        self._media_status.setText(
            f"{len(self._media_all_paths_unfiltered):,} media file(s)"
            f"{of_total}{self._media_sort_desc}{hidden_note}")

    def _on_media_hide_duplicates_toggled(self, checked: bool) -> None:
        """"Hide Duplicates" checkbox handler — same live re-apply as
        the Picture/Video toggle: recompute the active list from the
        folder's unfiltered one, back to page 0, refresh the status
        count. Only stores the flag if nothing is loaded yet."""
        self._media_hide_duplicates = checked
        self._update_view_line()
        # "User Media (N · M to review)" depends on this flag too.
        if hasattr(self, '_refresh_view_counts'):
            self._refresh_view_counts()
        if not self._media_all_paths_unfiltered:
            return
        self._recompute_media_all_paths(then=lambda: (self._load_media_page(0),
                                                      self._update_media_status_text()))

    def _recompute_media_all_paths(self, then=None) -> None:
        """Re-derives the ACTIVE _media_all_paths from the folder's TRUE
        full list (_media_all_paths_unfiltered) plus the current seen-set
        and the "hide seen files" preference — added 2026-09-24 for the
        Media Browser's "Not Relevant" feature. Called at folder load
        and again after any seen-state change (mark/undo) so the hide-seen
        filter is always LIVE within a browsing session, not just applied
        once when the folder was first opened.

        Also applies the Picture/Video/Graphics preset (added
        2026-10-11) — both its type filter and its own sort order (see
        _MEDIA_TYPE_PRESETS, now only the FALLBACK — _preset_types/
        _preset_sort read the real, editable version from the shared
        File Browser preset store first) — same "always live within a
        session" treatment, called again by the toggle's own click
        handlers. This is the ONE place both a folder's own
        file-model-driven load (_load_media_from_file_model) and every
        alternate aggregate view (User Media, Embedded Media) funnel
        through before anything reaches the grid, so the preset's
        filter+sort apply identically regardless of which one populated
        _media_all_paths_unfiltered — direct request: "if a user used
        the selected view to select a folder then the folder should
        show the media files in that folder that meet the filter type
        and will be sorted in the described manner.\""""
        # "Hide Duplicates" (2026-10-17) runs FIRST: each confirmed
        # duplicate group (same md5, self._duplicate_files) keeps only its
        # first copy IN THIS VIEW'S OWN LIST — never an archive-wide pick,
        # which would hide a file entirely from a folder that only holds
        # a non-chosen copy. Running before the seen filter means a group
        # whose shown copy is already "Not Relevant" stays gone, rather
        # than another copy surfacing to be reviewed all over again.
        # The seen and type reductions are counted SEPARATELY (2026-10-11:
        # a lingering Videos filter's reduction was mislabelled "hidden as
        # seen"). All of it runs off the window (_media_list_compute,
        # off_window, 2026-12-05); *then* runs on the window once the new
        # list is in place. Only the newest request lands, and only for the
        # same folder list and case.
        all_paths = self._media_all_paths_unfiltered
        kind = self._media_type_filter
        spec = {'paths': all_paths, 'hide_dups': self._media_hide_duplicates,
                'dup_files': getattr(self, '_duplicate_files', {}) or {},
                'hide_seen': self._media_hide_seen, 'seen': self._media_seen_paths,
                'kind': kind, 'overrides': self._header_type_overrides,
                'metadata': self.full_metadata}
        if kind != 'all':
            self._resolve_media_type_sets()
            spec['kind_types'] = dict(self._kind_types)
            spec['sort_key'], spec['sort_desc'] = self._preset_sort(
                self._SORT_PRESET_NAME_FOR_KIND[kind], self._MEDIA_TYPE_PRESETS[kind])
        case_dir = self._case_dir

        def landed(out):
            self._media_hidden_by_dup = out['hidden_by_dup']
            self._media_hidden_by_seen = out['hidden_by_seen']
            self._media_hidden_by_type = out['hidden_by_type']
            self._media_all_paths = out['paths']
            if then is not None:
                then()

        def failed(msg):
            self._media_status.setText(f"The media list could not be made: {msg.splitlines()[0]}")
        self._media_status.setText(f"Updating the list of {len(all_paths):,} media file(s)…")
        off_window.run('media list', _media_list_compute, spec, done=landed, failed=failed,
                       still_valid=lambda: (self._media_all_paths_unfiltered is all_paths
                                            and self._case_dir == case_dir))

    def _on_media_type_filter_changed(self, button) -> None:
        """Picture/Video/Graphics preset toggle click handler — added
        2026-10-11. Takes effect immediately on the CURRENTLY loaded
        folder (no reload of the underlying file list needed, same as
        the hide-seen filter's own live re-apply), resets to page 0
        since the filtered+resorted set is effectively a new view."""
        self._media_type_filter = self._media_type_buttons.get(button, 'all')
        self._update_view_line()
        self._recompute_media_all_paths(then=lambda: (self._load_media_page(0),
                                                      self._update_media_status_text()))

    def _refresh_media_bookmark_badges(self) -> None:
        """Re-reads bookmark state from caseresults.db and updates the
        currently-displayed grid's own outline colors — added 2026-09-25,
        called from ffs-explorer.py after any bookmark add/delete/color
        change so the Media Browser reflects it immediately, without
        needing a full folder reload (which would also needlessly re-run
        the seen-state query and reset scroll position). A cheap no-op
        when there's no case open yet, or the tab has never loaded
        anything."""
        if not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                self._media_bookmarked_paths = load_all_bookmarked_paths(conn)
                self._media_bookmark_colors = load_bookmark_colors(conn)
        except Exception:
            return
        self._media_delegate.set_bookmark_colors(self._media_bookmark_colors)
        self._media_view.viewport().update()

    def _update_media_page_nav_visibility(self, paginated: bool) -> None:
        """Drives the page-nav row's own visibility, and the visibility
        of its Prev/label/Next sub-widgets specifically — added
        2026-10-04 to split "is this folder paginated" from "is there a
        real review action (Undo/Not Relevant) available," which used to
        be the same single True/False (the whole row only ever appeared
        once a folder had more than one page). Direct request: "i need
        to have the not relevant button on the bottom even when there is
        not enough images to make it worth[]while to have a next and
        previous[,] because if there is only one image in a folder i
        want to be able to say not relevant."

        Checks self._media_all_paths_unfiltered (the folder's TRUE full
        media list) rather than the possibly-already-filtered
        self._media_all_paths — a folder whose every file has just been
        marked "Not Relevant" (so the ACTIVE/filtered list is empty when
        "hide seen files" is on) should still show Undo, not vanish the
        one way back out of that action. Undo/"Not Relevant" themselves
        are never explicitly hidden here — only the row's own overall
        visibility, and Prev/label/Next, are controlled by this method;
        each button's ENABLED state (greyed out vs. clickable) is a
        separate, already-existing concern handled elsewhere (_update_
        media_next_button_enabled, and the explicit disable in
        _load_media_page's own total==0 branch)."""
        has_content = bool(self._media_all_paths_unfiltered)
        self._media_page_nav_widget.setVisible(paginated or has_content)
        self._media_page_prev_btn.setVisible(paginated)
        self._media_page_label.setVisible(paginated)
        self._media_page_next_btn.setVisible(paginated)

    def _load_media_page(self, page_index: int, include_bookmarks: bool = True) -> None:
        """Loads page *page_index* (_MEDIA_PAGE_SIZE files at a time) —
        the core of the "buttery smooth" redesign, 2026-09-24, direct
        follow-up to the first (viewport-tracking) loading strategy not
        actually working well in practice: "the new media viewer does not
        really work... what do you think about [pagination]... i want the
        viewer to be buttery smooth." Eagerly decodes the WHOLE current
        page at once (bounded to _MEDIA_PAGE_SIZE, so this is always a
        small, fast, predictable batch — no viewport tracking needed at
        this size) and, once that finishes, starts prefetching the NEXT
        page's own thumbnails in the background (_prefetch_next_page) so
        a later Next click is normally an instant, already-decoded
        reveal. MediaGridDelegate's pixmap cache is trimmed to roughly
        this page plus its immediate neighbors on every call — bounded
        regardless of how many pages the examiner has paged through in
        one session, the same "smaller amount in memory" goal as before,
        just anchored to page boundaries instead of the viewport.

        *include_bookmarks* (added 2026-09-25, direct request: "when you
        go not relevant or next the bookmark files should not be visable
        in the new screen of content[;] they should be viewable if you
        go back") — False for the two FORWARD-advancing actions only
        (_on_media_next_page, and both branches of _on_media_not_relevant)
        strips any bookmarked path out of what's actually DISPLAYED on
        this load, so a bookmarked file never shows up mixed into freshly
        -advanced content. Every other caller (the initial folder-load
        page, _on_media_prev_page, _select_media_item jumping to a
        pending selection's own page) passes True, the default — "going
        back" (or simply arriving, not advancing) always shows the FULL
        page, bookmarks included, since neither of those is "new content"
        being skipped past. This is a DISPLAY-only filter: the page's own
        slice boundaries (start/end), its prefetch/eviction set, and its
        "showing A–B of N" label are all still computed from the true,
        unfiltered page_items — only what actually lands in
        self._media_model changes — so paging BACK to this exact page
        index later still finds every bookmarked file exactly where it
        naturally sits, no separate bookmark-only view needed: if there
        are more bookmarked files than fit on one page, they're simply
        spread across however many of the ordinary pages they naturally
        fall on, each one revealed the same way once visited via Back."""
        total = len(self._media_all_paths)
        if total == 0:
            self._media_page_index = 0
            self._media_model.set_items([])
            self._media_delegate.set_video_paths(set())
            # Not paginated (nothing active to page through) — but the
            # row itself still shows, and stays reachable for "Undo", if
            # the folder has real media hidden-as-seen by the filter
            # (_update_media_page_nav_visibility checks the TRUE
            # unfiltered list, not this now-empty active one). "Not
            # Relevant" itself is explicitly disabled here since there's
            # nothing currently active to mark — _update_media_next_
            # button_enabled's own identical total==0 branch isn't
            # reached from this early return.
            self._update_media_page_nav_visibility(paginated=False)
            self._media_not_relevant_btn.setEnabled(False)
            return

        page_size = self._media_page_size
        n_pages = max(1, -(-total // page_size))   # ceil division
        page_index = max(0, min(page_index, n_pages - 1))
        self._media_page_index = page_index

        self._retire_worker(self._thumb_worker)
        self._thumb_worker = None
        self._retire_worker(self._media_page_prefetch_worker)
        self._media_page_prefetch_worker = None

        start = page_index * page_size
        end = min(total, start + page_size)
        page_items = self._media_all_paths[start:end]

        # Keep this page, the previous one (a quick Back shouldn't
        # re-decode), and the next one (already being prefetched below) —
        # evict everything else so memory stays bounded to roughly 3
        # pages regardless of how far the examiner has paged.
        keep = set(page_items)
        if start > 0:
            keep |= set(self._media_all_paths[max(0, start - page_size):start])
        if end < total:
            keep |= set(self._media_all_paths[end:min(total, end + page_size)])
        self._media_delegate.evict_except(keep)

        # DISPLAY-only bookmark filter — see include_bookmarks' own
        # docstring paragraph above. page_items itself (used below for
        # to_fetch/the "showing A–B of N" label, and above for
        # eviction/prefetch) is deliberately left untouched.
        display_items = page_items if include_bookmarks else [
            p for p in page_items if p not in self._media_bookmarked_paths]
        self._media_model.set_items(display_items)
        # Video badge (added 2026-10-11, same feature as the Picture/
        # Video/Graphics toggle above) — scoped to just this page's own
        # items, not the whole folder, same bounded-cost principle as
        # the pixmap cache's own per-page eviction above. Uses
        # _has_frame_risk, NOT _media_kind == 'video' — a GIF gets this
        # badge too even though its preset bucket is 'graphics'.
        self._media_delegate.set_video_paths(
            {p for p in display_items if self._has_frame_risk(p)})
        self._media_view.scrollToTop()

        paginated = n_pages > 1
        self._update_media_page_nav_visibility(paginated)
        # "Back" is always available once page_index > 0 — direct
        # request, 2026-09-24: "they can go back at any time." "Next" is
        # gated on having scrolled to the bottom of THIS page
        # (_update_media_next_button_enabled, wired to the scrollbar's
        # own valueChanged/rangeChanged in _setup_media_tab) — "only let
        # the user move to next page when they are at the bottom."
        self._media_page_prev_btn.setEnabled(page_index > 0)
        self._update_media_next_button_enabled()

        to_fetch = [p for p in page_items if not self._media_delegate.has_result(p)]
        if paginated:
            if to_fetch:
                self._media_page_label.setText(
                    f"Page {page_index + 1} of {n_pages} — loading "
                    f"{len(to_fetch):,} thumbnail(s)…")
            else:
                self._media_page_label.setText(
                    f"Page {page_index + 1} of {n_pages} (showing "
                    f"{start + 1:,}–{end:,} of {total:,})")

        if to_fetch:
            worker = ThumbnailWorker(
                self.zip_path, to_fetch, self._adapter.resolve, THUMB_SIZE,
                self._media_zip_info_for(to_fetch), cache_dir=self._case_dir,
                local_path_overrides=self._media_local_overrides)
            worker.thumbnail_ready.connect(self._on_thumbnail_ready)
            worker.thumbnail_failed.connect(self._on_thumbnail_failed)
            worker.finished_all.connect(self._on_page_decode_finished)
            self._thumb_worker = worker
            worker.start()
        else:
            self._prefetch_next_page()

    def _on_page_decode_finished(self) -> None:
        """The current page's own ThumbnailWorker has decoded everything
        it was asked to (thumbnail_ready already updated the grid as each
        one finished) — update the page label to its final "showing A-B
        of N" text and start prefetching the next page. Only ever
        connected to the CURRENT page's own worker, whose signals
        _retire_worker already fully disconnects the moment a newer page
        load supersedes it, so this never fires late for a page the
        examiner has since navigated away from."""
        total = len(self._media_all_paths)
        page_size = self._media_page_size
        n_pages = max(1, -(-total // page_size))
        page_index = self._media_page_index
        start = page_index * page_size
        end = min(total, start + page_size)
        if n_pages > 1:
            self._media_page_label.setText(
                f"Page {page_index + 1} of {n_pages} (showing "
                f"{start + 1:,}–{end:,} of {total:,})")
        self._prefetch_next_page()

    def _prefetch_next_page(self) -> None:
        """Starts decoding the NEXT page's own thumbnails in the
        background while the CURRENT page is what's actually on screen —
        direct request, 2026-09-24: "for the next page it is already
        cach[e]ing them while you are viewing the first page." Results
        land in MediaGridDelegate's own pixmap cache
        (_on_prefetch_thumbnail_ready) but never touch the model (these
        items aren't the currently displayed page), so a later Next click
        (_load_media_page) finds them already decoded and reveals near-
        instantly rather than waiting on a fresh decode."""
        total = len(self._media_all_paths)
        page_size = self._media_page_size
        next_start = (self._media_page_index + 1) * page_size
        if next_start >= total:
            return   # already on the last page
        next_end = min(total, next_start + page_size)
        next_items = self._media_all_paths[next_start:next_end]
        to_fetch = [p for p in next_items if not self._media_delegate.has_result(p)]
        if not to_fetch:
            return

        self._retire_worker(self._media_page_prefetch_worker)
        worker = ThumbnailWorker(
            self.zip_path, to_fetch, self._adapter.resolve, THUMB_SIZE,
            self._media_zip_info_for(to_fetch), cache_dir=self._case_dir,
            local_path_overrides=self._media_local_overrides)
        worker.thumbnail_ready.connect(self._on_prefetch_thumbnail_ready)
        worker.thumbnail_failed.connect(self._media_delegate.set_failed)
        self._media_page_prefetch_worker = worker
        worker.start()

    def _media_zip_info_for(self, ui_paths) -> dict:
        """{physical name: size} for the files one ThumbnailWorker fetches
        (a page, at most _media_page_size), the cache check's size key."""
        resolve, meta = self._adapter.resolve, self.full_metadata
        return {resolve(p): meta.get(p, {}).get('size', 0) for p in ui_paths}

    def _on_prefetch_thumbnail_ready(self, ui_path, img) -> None:
        self._media_delegate.set_pixmap(ui_path, QPixmap.fromImage(img))

    def _update_media_next_button_enabled(self) -> None:
        """Gates "Not Relevant" on having scrolled to the bottom of the
        CURRENT page. "Next" itself is NOT gated on scroll position —
        direct follow-up, 2026-09-25, reversing the 2026-09-24 design
        this method originally implemented ("only let the user move to
        next page when they are at the bottom"): "make it that the next
        button works all the time[;] it is only the not relevant that
        require you to see all the files." "Next" is now enabled
        whenever there IS a further page to go to, full stop — the only
        thing it still shares with "Not Relevant" is being driven from
        this one method (kept name aside — this is still fundamentally
        the page-nav enabled-state update, not renamed a second time in
        the same session for a name that's now slightly stale).

        "Back" has no gate at all (see _load_media_page's own
        unconditional `page_index > 0` check) — always available once
        there IS a previous page, and always lands at the top of it
        (_load_media_page's own scrollToTop).

        "At the bottom" (for "Not Relevant") tolerates a couple of pixels
        of rounding (an exact `value() == maximum()` can be flaky
        depending on how Qt rounds the last frame's own geometry) and
        treats a page whose content fits entirely within the viewport
        (nothing to scroll, `maximum() <= 0`) as already at the bottom —
        the examiner has necessarily already seen everything on such a
        page, so there's no real "keep scrolling" gate left to apply.
        Also exempt whenever the CURRENT page shows one item or none at
        all (self._media_model.rowCount() <= 1) — added 2026-10-04,
        direct request ("if there is only one image in a folder i want
        to be able to say not relevant"): a single thumbnail+label cell
        (186px) can be a few pixels taller than a genuinely small/
        unmaximized window's own grid viewport, confirmed directly
        against a real deliberately-small window (177px viewport,
        scrollbar maximum=9 for exactly one item) — the gate's own
        purpose (make sure every DISTINCT item has actually been seen
        before a bulk dismissal) doesn't apply at all when there's only
        one item to begin with; scrolling that sliver would only reveal
        more of the SAME already-visible thumbnail, never a second,
        unseen one. "Not Relevant" is deliberately NOT also gated on "is
        there a next page" — the LAST page still has real content worth
        dismissing even though there's nowhere further to advance to."""
        total = len(self._media_all_paths)
        if total == 0:
            self._media_page_next_btn.setEnabled(False)
            self._media_not_relevant_btn.setEnabled(False)
            return
        page_size = self._media_page_size
        n_pages = max(1, -(-total // page_size))
        self._media_page_next_btn.setEnabled(self._media_page_index < n_pages - 1)
        sb = self._media_view.verticalScrollBar()
        at_bottom = (sb.maximum() <= 0 or sb.value() >= sb.maximum() - 2
                    or self._media_model.rowCount() <= 1)
        self._media_not_relevant_btn.setEnabled(at_bottom)

    def _on_media_prev_page(self) -> None:
        if self._media_page_index > 0:
            self._load_media_page(self._media_page_index - 1)

    def _on_media_next_page(self) -> None:
        page_size = self._media_page_size
        n_pages = max(1, -(-len(self._media_all_paths) // page_size))
        if self._media_page_index < n_pages - 1:
            # include_bookmarks=False — advancing into new content should
            # never surface a bookmarked file; see _load_media_page's own
            # docstring. Going back (_on_media_prev_page, above) always
            # shows them.
            self._load_media_page(self._media_page_index + 1, include_bookmarks=False)

    def _on_media_not_relevant(self) -> None:
        """"Not Relevant ▶" (named "Not Interested" until 2026-09-25,
        renamed by direct request) — added 2026-09-24: marks every file
        on the CURRENT page as seen, except any bookmarked one (a
        bookmark is itself a statement that the file IS of interest — it
        should never become hidden by "hide seen files" as a side effect
        of a bulk dismissal), then moves on. Greyed out until scrolled to
        the bottom of the page — see _update_media_next_button_enabled,
        which drives this button's own enabled state too, same condition
        as "Next".

        "Moves on" means: if the hide-seen filter is ON (the default
        since 2026-09-25 — see _media_hide_seen_pref's own docstring),
        the newly-seen files simply disappear from the active list and
        reloading THIS SAME page index naturally reveals whatever now
        slides into that slot (a deliberate simplification — no
        special-case "advance" logic needed); if the filter is OFF (the
        examiner has turned the preference back off), the marked files
        stay visible (now badged) and the view advances to the next page
        as a plain, literal "move to the next page" action.

        The whole current page, not a partial one — Undo therefore always
        reverts exactly the batch this one click just marked, matching
        the literal request as closely as its own wording allows ("undo a
        hide of the last file they hide" is read here as the last BATCH,
        since marking only ever happens in whole-page batches, never
        per-file).

        With "Hide Duplicates" on, each marked file's hidden copies (same
        md5, self._duplicate_groups) are marked too — added 2026-10-17,
        direct answer "yes" to "should 'Not Relevant' mark every copy of
        a duplicate while Hide Duplicates is ticked?" Otherwise a copy
        dismissed here resurfaces for review in another folder/view. A
        bookmarked copy is still never marked. The copies join the same
        batch, so Undo reverts them along with the shown files."""
        page_size = self._media_page_size
        start = self._media_page_index * page_size
        end = min(len(self._media_all_paths), start + page_size)
        page_items = self._media_all_paths[start:end]
        shown_to_mark = [p for p in page_items if p not in self._media_bookmarked_paths]
        if not shown_to_mark:
            self.status_bar.showMessage(
                "Nothing to mark — every file on this page is bookmarked")
            return
        to_mark = list(shown_to_mark)
        if self._media_hide_duplicates:
            dup_files = getattr(self, '_duplicate_files', {})
            dup_groups = getattr(self, '_duplicate_groups', {})
            already = set(to_mark)
            for p in shown_to_mark:
                info = dup_files.get(p)
                if info is None:
                    continue
                for copy in dup_groups.get(info['md5'], ()):
                    if copy not in already and copy not in self._media_bookmarked_paths:
                        already.add(copy)
                        to_mark.append(copy)
        n_copies = len(to_mark) - len(shown_to_mark)

        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                mark_media_seen(conn, to_mark)
        except Exception:
            self.status_bar.showMessage("Could not save — see console for details")
            return

        self._media_seen_paths.update(to_mark)
        self._media_delegate.set_seen_paths(self._media_seen_paths)
        self._media_last_seen_batch = to_mark
        # Recorded BEFORE navigating away, so Undo can return to the page
        # this batch actually came from rather than wherever "Not
        # Relevant" left the view afterward (a real bug found during
        # verification: with hide-seen OFF, marking page N advances to
        # page N+1, and Undo used to just reload "the current page" —
        # i.e. N+1 — never actually showing the just-restored files).
        self._media_last_seen_batch_page = self._media_page_index
        self._media_undo_seen_btn.setEnabled(True)

        # Also deselect each marked file from the tick-based selection —
        # added 2026-10-03, direct follow-up: "can you also make it
        # that they become not selected so in [e]ffect the selected
        # files number decreases." Only the subset actually selected
        # beforehand is recorded (_deselect_path's own return value),
        # so Undo restores exactly those, not the whole batch blindly —
        # most files marked "Not Relevant" were never ticked at all
        # (e.g. browsing "User Media" without having ticked anything),
        # and _deselect_path is a safe no-op for those either way.
        deselected = [p for p in to_mark if self._deselect_path(p)]
        self._media_last_seen_batch_deselected = deselected
        if deselected:
            self._selected_only_scope = self._compute_selected_only_scope()
            self._sync_selected_only_after_scope_change()
            self._refresh_file_checked_paths()

        n_skipped = len(page_items) - len(shown_to_mark)
        notes = []
        if n_copies:
            notes.append(f"plus {n_copies:,} hidden duplicate cop"
                         f"{'y' if n_copies == 1 else 'ies'}")
        if n_skipped:
            notes.append(f"{n_skipped} bookmarked file(s) left as-is")
        note = f" ({'; '.join(notes)})" if notes else ""
        self.status_bar.showMessage(
            f"Marked {len(shown_to_mark):,} file(s) as seen{note}")

        # include_bookmarks=False in both branches — this button always
        # advances into new/next content, so a bookmarked file should
        # never appear on the resulting page either way; see
        # _load_media_page's own docstring.
        if self._media_hide_seen:
            self._recompute_media_all_paths(then=lambda: (
                self._load_media_page(self._media_page_index, include_bookmarks=False),
                self._update_media_status_text()))
        else:
            self._load_media_page(self._media_page_index + 1, include_bookmarks=False)
        # The views' "to review" counts (Views dropdown) leave out seen
        # files (_user_media_paths), so marking a page changes them now.
        self._refresh_view_counts()

    def _on_media_undo_seen(self) -> None:
        """Reverts exactly the last "Not Relevant" batch — added
        2026-09-24, direct request: "a button that allows the user to
        undo a hide... so error can be undone." Never partial, never more
        than the one most recent click's own batch."""
        batch = self._media_last_seen_batch
        if not batch:
            return

        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                unmark_media_seen(conn, batch)
        except Exception:
            self.status_bar.showMessage("Could not undo — see console for details")
            return

        self._media_seen_paths.difference_update(batch)
        self._media_delegate.set_seen_paths(self._media_seen_paths)
        self._media_last_seen_batch = None
        self._media_undo_seen_btn.setEnabled(False)
        self.status_bar.showMessage(f"Undid — {len(batch):,} file(s) no longer marked seen")

        # Re-select exactly the paths _on_media_not_relevant actually
        # deselected (never the whole batch — most of it was likely
        # never selected at all) — added 2026-10-03, same follow-up as
        # that method's own deselection. A plain _checked_files re-add
        # is sufficient regardless of whether a path was originally
        # covered via a fully-checked ancestor folder rather than its
        # own direct entry — it renders identically checked either way.
        if self._media_last_seen_batch_deselected:
            self._checked_files.update(self._media_last_seen_batch_deselected)
            self._media_last_seen_batch_deselected = []
            self._selected_only_scope = self._compute_selected_only_scope()
            self._sync_selected_only_after_scope_change()
            self._refresh_file_checked_paths()

        page = self._media_last_seen_batch_page
        if self._media_hide_seen:
            self._recompute_media_all_paths(then=lambda: (self._load_media_page(page),
                                                          self._update_media_status_text()))
        else:
            self._load_media_page(page)
        # undoing a "seen" mark changes the views' "to review" counts too
        self._refresh_view_counts()

    def _on_thumbnail_ready(self, ui_path, img):
        row = self._media_model.row_of(ui_path)
        if row is None:
            return   # stale -- page/folder changed since this was requested
        self._media_delegate.set_pixmap(ui_path, QPixmap.fromImage(img))
        self._media_repaint_soon()

    def _media_repaint_soon(self) -> None:
        """One redraw of the grid for all the thumbnails of the next 0.15 s:
        one per thumbnail kept the window busy for as long as a page was
        loading (B-86)."""
        if not getattr(self, '_media_repaint_due', False):
            self._media_repaint_due = True
            QTimer.singleShot(150, self._media_repaint)

    def _media_repaint(self) -> None:
        self._media_repaint_due = False
        self._media_view.viewport().update()

    def _on_thumbnail_failed(self, ui_path, why):
        """No thumbnail for this file: the tile says why (see
        MediaGridDelegate._failed) instead of staying blank."""
        self._media_delegate.set_failed(ui_path, why)
        self._media_repaint_soon()

    def _on_media_item_clicked(self, index) -> None:
        """A plain click behaves as it always has (select just this one
        item via _select_media_item). A Ctrl/Shift-click — extending a
        multi-selection, added 2026-09-24 for bookmarking a selection of
        files — instead only syncs the shared side panels
        (_sync_media_side_panels) to whichever item was just clicked,
        WITHOUT calling _select_media_item's own setCurrentIndex.
        Confirmed directly, not assumed: setCurrentIndex collapses an
        already-multi-selected set of items back down to just the one
        passed to it, even though it's called separately from the
        selection Qt's own mouse handling has already built by the time
        this `clicked` signal fires — checking QApplication.
        keyboardModifiers() here is what actually distinguishes the two
        cases, since the `clicked` signal itself carries no modifier
        info of its own."""
        ui_path = index.data(Qt.ItemDataRole.DisplayRole)
        if not ui_path:
            return
        modifiers = QApplication.keyboardModifiers()
        if modifiers & (Qt.KeyboardModifier.ControlModifier |
                       Qt.KeyboardModifier.ShiftModifier):
            self._sync_media_side_panels(ui_path)
        else:
            self._select_media_item(ui_path)

    def _sync_media_side_panels(self, ui_path: str) -> None:
        """The non-selection-model side effects of picking a media item —
        status bar, File Browser sync, hex preview, following an already-
        open full-view dialog. Split out of _select_media_item 2026-09-24
        so a Ctrl/Shift-click (extending a multi-selection) can update
        these without also calling setCurrentIndex, which would otherwise
        collapse the multi-selection back down to one item — see
        _on_media_item_clicked's own docstring for how that was confirmed,
        not assumed."""
        self._selected_media_path = ui_path
        # Display only -- self._display_path (ffs-explorer.py) substitutes
        # an iOS container GUID segment with its resolved bundle ID, added
        # 2026-09-25, direct request: "so a user can easily see which app
        # it is from." Every call below still gets the real ui_path (GUID
        # intact) -- this only changes what's shown in the status bar.
        self.status_bar.showMessage(self._display_path(ui_path))
        self._select_file_in_table(ui_path)
        self._load_media_item_preview(ui_path)
        self._media_sync_open_dialog(ui_path)

    def _load_media_item_preview(self, ui_path: str) -> None:
        """The bottom panel for one Media Browser item. Media that is not an
        archive entry (web cache, database/plist BLOBs, nested archives,
        LevelDB) is read from where the case keeps it, as the File Browser
        does: the plain hex load resolved it as a zip name and showed
        "Cannot preview: '<path>'" (v0.50.150 test, 2026-12-14)."""
        if ui_path in getattr(self, '_nested_virtual_paths', ()):
            self._load_virtual_entry_preview(ui_path)
        else:
            self._load_hex_preview(ui_path)

    def _select_media_item(self, ui_path: str) -> None:
        """Selects *ui_path* in the grid — updates QListView's own
        selection (so the delegate paints the highlight; no manual
        set_selected bookkeeping needed the way the old widget-per-item
        grid required) and scrolls it into view — plus the same side
        effects a click always had (_sync_media_side_panels). Used both
        by a direct (unmodified) click and by a pending File-Browser-
        driven selection landing here with no click ever having happened
        — both cases WANT a single-item selection, unlike the Ctrl/Shift-
        click case _on_media_item_clicked handles separately.

        Since pagination (2026-09-24), *ui_path* may belong to the
        folder's own full media list (_media_all_paths) without being on
        the CURRENTLY DISPLAYED page — switches to whichever page
        actually contains it first (_load_media_page) rather than
        silently no-op'ing the way a bare model lookup would."""
        row = self._media_model.row_of(ui_path)
        if row is None:
            try:
                global_index = self._media_all_paths.index(ui_path)
            except ValueError:
                return
            self._load_media_page(global_index // self._media_page_size)
            row = self._media_model.row_of(ui_path)
            if row is None:
                return
        idx = self._media_model.index(row)
        self._media_view.setCurrentIndex(idx)
        self._media_view.scrollTo(idx, QAbstractItemView.ScrollHint.EnsureVisible)
        self._sync_media_side_panels(ui_path)

    def _on_media_item_double_clicked(self, index) -> None:
        ui_path = index.data(Qt.ItemDataRole.DisplayRole)
        if ui_path:
            self._open_media_full_view(ui_path)

    def _get_media_paths_for_bookmark(self) -> list:
        """[(ui_path, display_name)] for the Media Browser's own current
        selection — the Media Browser equivalent of ffs-explorer.py's
        `_get_paths_for_bookmark` (File Browser), added 2026-09-24, direct
        request: "make it that a user can bookmark media file[s] in the
        media browser via right click... this should work in file
        browser and media browser." Scoped to whatever's selected on the
        CURRENTLY DISPLAYED PAGE only — selection can't span pages in the
        first place, since paging (2026-09-24) replaces the grid's own
        model entirely on every page change.

        With "Hide Duplicates" on, each selected file that belongs to a
        confirmed duplicate group (self._duplicate_groups, same md5)
        expands to EVERY member of that group, hidden copies included —
        added 2026-10-17, direct request: "if the hide duplicate is
        active and in the media viewer you selected a file with
        duplicates all the duplicates are bookmarked as in practise we
        want to have less media files to review visually but if there is
        one that is important we want to know all the locations that it
        apears." With it off every copy is already visible and
        individually selectable, so the selection is taken as-is.
        Driven by the Media Browser's own checkbox
        (self._media_hide_duplicates) since 2026-10-17."""
        expand = getattr(self, '_media_hide_duplicates', False)
        dup_files = getattr(self, '_duplicate_files', {})
        dup_groups = getattr(self, '_duplicate_groups', {})
        result: list = []
        seen: set = set()
        for index in self._media_view.selectionModel().selectedIndexes():
            ui_path = index.data(Qt.ItemDataRole.DisplayRole)
            if not ui_path:
                continue
            members = [ui_path]
            if expand and ui_path in dup_files:
                members = dup_groups.get(dup_files[ui_path]['md5'], members)
            for p in members:
                if p not in seen:
                    seen.add(p)
                    result.append((p, p.rsplit('/', 1)[-1]))
        return result

    def _show_media_context_menu(self, pos) -> None:
        """Right-click "Bookmarks" menu for the Media Browser grid —
        added 2026-09-24, direct request: "make it that a user can
        bookmark media file[s] in the media browser via right click."
        Right-clicking an item that ISN'T already part of the current
        selection replaces the selection with just that one first —
        ordinary file-manager convention, so the menu always visibly acts
        on whatever's actually selected; right-clicking WITHIN an
        existing multi-selection leaves it untouched, so a multi-file
        bookmark works via right-click too, not just Ctrl+B."""
        index = self._media_view.indexAt(pos)
        if index.isValid() and not self._media_view.selectionModel().isSelected(index):
            self._media_view.setCurrentIndex(index)
            self._media_view.selectionModel().select(
                index, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        paths = self._get_media_paths_for_bookmark()
        if not paths:
            return
        menu = QMenu(self._media_view)
        # Jump to the report row(s) that mention the clicked item (2026-10-23,
        # owner request) — the same links as the File Browser's "Linked
        # Report" column. With Hide Duplicates on, *paths* already includes
        # the item's hidden copies, so a copy's links are offered too.
        if index.isValid():
            clicked = index.data(Qt.ItemDataRole.DisplayRole)
            group = [p for p, _ in paths] if len(self._media_view.selectionModel().selectedIndexes()) == 1 \
                else [clicked]
            if self._add_report_link_actions(menu, group):
                menu.addSeparator()
            if clicked and self._timeline_add_time_menu(menu, self._timeline_file_times(clicked)):
                menu.addSeparator()
        self._bookmark_submenu(menu, paths)
        menu.exec(self._media_view.viewport().mapToGlobal(pos))

    def _open_media_full_view(self, ui_path: str) -> None:
        """Open the full-size image/video viewer for *ui_path* — non-modal
        (.show(), not .exec()) and tracked on self so a plain single-click
        selecting a DIFFERENT thumbnail can keep swapping this same open
        dialog's content instead of it blocking the grid (see
        _media_sync_open_dialog, called from _select_media_item above),
        same "open viewer follows selection" convention artifact_viewer.py's
        Report table already established for its own media columns. A
        second double-click while one is already open reuses that same
        window (load_content + raise) rather than stacking another."""
        data = self._read_zip_bytes(ui_path)
        if data is None:
            self.status_bar.showMessage(f"File not found in archive: {ui_path}", 5000)
            return

        dialog = self._media_full_dialog
        if dialog is not None and dialog.isVisible():
            dialog.load_content(ui_path, data)
            dialog.raise_()
            dialog.activateWindow()
            return
        dialog = MediaFullViewDialog(ui_path, data, parent=self)
        dialog.finished.connect(self._on_media_full_dialog_closed)
        self._media_full_dialog = dialog
        dialog.show()

    def _on_media_full_dialog_closed(self, _result=None) -> None:
        self._media_full_dialog = None

    def _media_sync_open_dialog(self, ui_path: str) -> None:
        """If the full-size viewer is currently open, keep it following
        thumbnail selection: swap its content to whatever was just clicked
        instead of leaving it showing the previous file. Silently does
        nothing if no dialog is open — a plain click elsewhere in the app
        shouldn't pop it open, only a double-click (_open_media_full_view)
        or a further single-click while it's already showing."""
        dialog = self._media_full_dialog
        if dialog is None or not dialog.isVisible():
            return
        data = self._read_zip_bytes(ui_path)
        if data is None:
            return
        dialog.load_content(ui_path, data)

    def _resync_media_hex_preview(self) -> None:
        """Restore Media Browser's own last-selected file's hex into the
        shared bottom panel on switching back to this tab, or clear it if
        nothing has been selected here yet — same reasoning as the other
        three tabs' resyncs (see "Per-tab state on switching" in
        CLAUDE.md). Needed as its own call, separate from _select_media_item
        above: the existing thumbnail-grid reload logic in
        _on_center_tab_changed only re-selects when a FILE BROWSER
        selection is pending sync into Media Browser — a plain "switch
        back to Media Browser, nothing changed, no pending File Browser
        selection" pass touches neither, which would otherwise leave
        whatever another tab last put in the shared panel showing here
        instead. Checks _media_all_paths (the whole folder), not just the
        currently displayed page's own model — a selection on a page the
        examiner has since paged away from is still a real, restorable
        selection, not a stale one."""
        if self._selected_media_path and \
                self._selected_media_path in self._media_all_paths:
            self._load_media_item_preview(self._selected_media_path)
        else:
            self._clear_hex_preview()
