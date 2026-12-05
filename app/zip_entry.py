"""zip_entry.py — lightweight wrapper around a single zip archive entry.

ZipEntry is the object passed to every viewer.  It encapsulates the two
read strategies so callers never have to know which one applies:

* ZIP_STORED   → seek directly into the raw zip file (zero decompression).
* ZIP_DEFLATED → read from the same offset and inflate, CRC checked.
  Rare in the main FFS archive, which is stored uncompressed.
"""

import struct
import zipfile
import zlib

from zip_reader import thread_handle


class ZipEntry:
    """A handle to one file inside a zip archive."""

    __slots__ = ('zip_path', 'physical_path', '_file_size',
                 '_compress_type', '_header_offset', '_data_offset',
                 '_compress_size', '_crc', '_flags', '_zinfo')

    def __init__(self, zip_path: str, physical_path: str,
                 zinfo: zipfile.ZipInfo) -> None:
        self.zip_path      = zip_path
        self.physical_path = physical_path
        self._file_size    = zinfo.file_size
        self._compress_type = zinfo.compress_type
        # data_offset is resolved lazily from the local header
        self._header_offset = zinfo.header_offset
        self._data_offset: int | None = None
        self._compress_size = getattr(zinfo, 'compress_size', None)
        self._crc = getattr(zinfo, 'CRC', None)
        self._flags = getattr(zinfo, 'flag_bits', 0) or 0
        self._zinfo = zinfo

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def file_size(self) -> int:
        return self._file_size

    @property
    def is_stored(self) -> bool:
        return self._compress_type == zipfile.ZIP_STORED

    # ── Offset resolution ─────────────────────────────────────────────────────

    @property
    def data_offset(self) -> int:
        """Byte offset of the raw entry data within the zip file.

        Computed once from the local file header
        (header_offset + 30 + filename_len + extra_len)."""
        if self._data_offset is None:
            fh = thread_handle(self.zip_path)
            if fh is not None:
                self._resolve_data_offset(fh)
            else:
                with open(self.zip_path, 'rb') as f:
                    self._resolve_data_offset(f)
        return self._data_offset

    def _resolve_data_offset(self, f) -> int:
        """Resolve data_offset from the local header using the already-open
        handle *f* (so a first read() costs one open, not two)."""
        if self._data_offset is None:
            f.seek(self._header_offset + 26)
            fname_len, extra_len = struct.unpack('<HH', f.read(4))
            self._data_offset = self._header_offset + 30 + fname_len + extra_len
        return self._data_offset

    # ── Reading ───────────────────────────────────────────────────────────────

    def open(self):
        """Open a bounded, CRC-checked stream at this entry's indexed offset."""
        if self._flags & 0x1:
            raise NotImplementedError("encrypted zip entry")
        source = open(self.zip_path, 'rb')
        try:
            source.seek(self._resolve_data_offset(source))
            return zipfile.ZipExtFile(source, 'r', self._zinfo, close_fileobj=True)
        except BaseException:
            source.close()
            raise

    def read(self, limit: int | None = None) -> bytes:
        """Return up to *limit* bytes from the start of the entry.

        Uses a direct file seek for STORED entries; falls back to
        zipfile decompression for compressed entries."""
        size = self._file_size if limit is None else min(self._file_size, limit)
        if self.is_stored:
            # A worker thread reuses its own handle (zip_reader.thread_handle:
            # one open per thread, not per file — the cost that made bulk
            # stages slow on Windows); seeks every time, so it's safe.
            fh = thread_handle(self.zip_path)
            if fh is not None:
                fh.seek(self._resolve_data_offset(fh))
                return fh.read(size)
            with open(self.zip_path, 'rb') as f:
                f.seek(self._resolve_data_offset(f))
                return f.read(size)
        return self._read_compressed(size, whole=limit is None or limit >= self._file_size)

    _CHUNK = 1 << 20

    def _read_compressed(self, size: int, whole: bool) -> bytes:
        """A compressed entry's first *size* bytes, read from this entry's
        own offset (review of the first open, 2026-11-28). It was opened by
        name through zipfile, which reads the archive's whole directory
        again and, for a name stored twice (A-72), gives the copy last in
        the directory, not this one; an earlier capture's own name
        ("x [capture 1 of 2].db") was not found at all. Deflate is inflated
        here, CRC checked when the whole entry is read (zipfile's check);
        any other method goes through zipfile with this entry's own record."""
        if self._flags & 0x1:
            raise NotImplementedError("encrypted zip entry")
        if self._compress_type != zipfile.ZIP_DEFLATED or self._compress_size is None:
            return self._read_other_method(size)
        out = bytearray()
        d = zlib.decompressobj(-15)
        fh = thread_handle(self.zip_path)
        own = fh is None
        if own:
            fh = open(self.zip_path, 'rb')
        try:
            pos = self._resolve_data_offset(fh)
            left = self._compress_size
            while left > 0 and len(out) < size:
                fh.seek(pos)
                chunk = fh.read(min(self._CHUNK, left))
                if not chunk:
                    raise zipfile.BadZipFile("truncated compressed entry")
                pos += len(chunk)
                left -= len(chunk)
                out += d.decompress(chunk, size - len(out))
                while d.unconsumed_tail and len(out) < size:
                    out += d.decompress(d.unconsumed_tail, size - len(out))
            if len(out) < size:
                out += d.flush()[:size - len(out)]
        finally:
            if own:
                fh.close()
        data = bytes(out[:size])
        if whole:
            if len(data) != self._file_size:
                raise zipfile.BadZipFile("compressed entry is shorter than its stored size")
            if self._crc is not None and (zlib.crc32(data) & 0xFFFFFFFF) != self._crc:
                raise zipfile.BadZipFile(f"Bad CRC-32 for file {self.physical_path!r}")
        return data

    def _read_other_method(self, size: int) -> bytes:
        """bzip2/LZMA and the like (never seen in an FFS archive): zipfile
        decompresses, given a record for this entry's own offset with its
        stored name, so the copy read is this one (zipfile still reads the
        archive's directory first: slow, but only for these methods)."""
        zi = zipfile.ZipInfo(getattr(self._zinfo, 'orig_filename', self.physical_path))
        for a in ('header_offset', 'file_size', 'compress_size', 'compress_type',
                  'CRC', 'flag_bits'):
            setattr(zi, a, getattr(self._zinfo, a))
        zi.extra = b''
        with zipfile.ZipFile(self.zip_path) as z:
            with z.open(zi) as f:
                return f.read(size)

    def read_at(self, offset: int, limit: int) -> bytes:
        """Read *limit* bytes starting at *offset* within the entry data.

        Only supported for ZIP_STORED entries — raises ValueError otherwise.
        Used by the hex viewer to page in additional data on scroll."""
        if not self.is_stored:
            raise ValueError("read_at requires a ZIP_STORED entry")
        fh = thread_handle(self.zip_path)
        if fh is not None:
            fh.seek(self._resolve_data_offset(fh) + offset)
            return fh.read(limit)
        with open(self.zip_path, 'rb') as f:
            f.seek(self._resolve_data_offset(f) + offset)
            return f.read(limit)

