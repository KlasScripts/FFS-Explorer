"""Make a SYNTHETIC iPhone extraction with a real-world amount of pictures,
for load and freeze testing (never evidence).

    venv/Scripts/python scripts/make_synthetic_media_case.py \
        --base "<synthetic or public FFS zip>" --out "<new folder>/EXTRACTION_FFS.zip" \
        [--pictures 300000] [--seed 1]

Every entry of *base* is copied (its contents too when under 1 MB, so the
synthetic iPhone's few real files come along). A picture or video the base
holds EMPTY (the synthetic iPhone's are all empty) gets real content of its
own type (JPEG, PNG, GIF, HEIC, MOV, MP4), and its size in the file
metadata is set to match, so no picture is a 0-byte file. Then
*--pictures* small, distinct, decodable pictures are added where phones
keep them:

  * ~60% camera roll   private/var/mobile/Media/DCIM/1NNAPPLE/IMG_NNNN.JPG
    (1,000 a folder; 1 in 4 a HEIC, 1 in 10 a PNG screenshot, 1 in 20 a
    short MOV video)
  * ~25% WhatsApp      Shared/AppGroup/<id>/Message/Media/<chat>/<a>/<b>/<uuid>.jpg
    (1 in 8 a byte-identical copy of a camera picture: duplicate groups)
  * ~10% app caches    Data/Application/<id>/Library/Caches/<app>/<hash>.jpg
  * ~5%  graphics      small PNG/GIF icons and stickers in app folders

JPEGs carry EXIF DateTimeOriginal (most with OffsetTimeOriginal), so the
EXIF and Timeline stages have work. HEIC needs pillow-heif and the videos
PyAV (both in the project's venv).
Use only a synthetic or public base image. A README is written next to the
zip saying what it is.
"""
from __future__ import annotations

import argparse
import io
import shutil
import struct
import os
import random
import sys
import time
import uuid
import zipfile
from datetime import datetime, timedelta

import msgpack
from PIL import Image, ImageDraw

ROOT = 'filesystem1/private/var/mobile'
FS = 'filesystem1/'
META = 'metadata1/metadata.msgpack'     # per-file times and sizes, keyed below FS
SMALL = 1 << 20
MAP32 = bytes([0xDF])                   # msgpack map32 marker


def _jpeg(rnd: random.Random, when: datetime, offset: str | None) -> bytes:
    """A distinct 64x64 picture: a gradient and a few shapes from *rnd*."""
    img = Image.new('RGB', (64, 64), tuple(rnd.randrange(256) for _ in range(3)))
    d = ImageDraw.Draw(img)
    for _ in range(4):
        x0, y0 = rnd.randrange(48), rnd.randrange(48)
        d.rectangle([x0, y0, x0 + rnd.randrange(4, 16), y0 + rnd.randrange(4, 16)],
                    fill=tuple(rnd.randrange(256) for _ in range(3)))
    exif = Image.Exif()
    ifd = exif.get_ifd(0x8769)
    ifd[0x9003] = when.strftime('%Y:%m:%d %H:%M:%S')       # DateTimeOriginal
    if offset:
        ifd[0x9011] = offset                                 # OffsetTimeOriginal
    exif[0x8769] = ifd
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=70, exif=exif.tobytes())
    return out.getvalue()


def _png(rnd: random.Random, size: int = 32, kind: str = 'PNG') -> bytes:
    img = Image.new('RGB', (size, size), tuple(rnd.randrange(256) for _ in range(3)))
    ImageDraw.Draw(img).ellipse([4, 4, size - 4, size - 4],
                                fill=tuple(rnd.randrange(256) for _ in range(3)))
    out = io.BytesIO()
    img.save(out, kind)
    return out.getvalue()


def _heic(rnd: random.Random) -> bytes:
    import pillow_heif
    pillow_heif.register_heif_opener()
    img = Image.new('RGB', (64, 64), tuple(rnd.randrange(256) for _ in range(3)))
    ImageDraw.Draw(img).rectangle([8, 8, 40, 40], fill=tuple(rnd.randrange(256) for _ in range(3)))
    out = io.BytesIO()
    img.save(out, 'HEIF')
    return out.getvalue()


def _video(rnd: random.Random, fmt: str) -> bytes:
    """A distinct one-second 64x64 video (fmt 'mov' or 'mp4')."""
    import av
    out = io.BytesIO()
    c = av.open(out, 'w', format=fmt)
    st = c.add_stream('mpeg4', rate=10)
    st.width = st.height = 64
    st.pix_fmt = 'yuv420p'
    base = tuple(rnd.randrange(256) for _ in range(3))
    for i in range(10):
        frame = av.VideoFrame.from_image(
            Image.new('RGB', (64, 64), (base[0], (base[1] + i * 20) % 256, base[2])))
        for pk in st.encode(frame):
            c.mux(pk)
    for pk in st.encode():
        c.mux(pk)
    c.close()
    return out.getvalue()


def _fill(rnd: random.Random, ext: str, when: datetime) -> bytes | None:
    """Content for an empty base picture/video of type *ext*, or None."""
    if ext in ('.jpg', '.jpeg'):
        return _jpeg(rnd, when, None)
    if ext == '.png':
        return _png(rnd, 32)
    if ext == '.gif':
        return _png(rnd, 24, 'GIF')
    if ext == '.heic':
        return _heic(rnd)
    if ext in ('.mov', '.mp4'):
        return _video(rnd, ext[1:])
    return None


def _guid(rnd: random.Random) -> str:
    return str(uuid.UUID(int=rnd.getrandbits(128))).upper()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--base', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--pictures', type=int, default=300_000)
    ap.add_argument('--seed', type=int, default=1)
    a = ap.parse_args()
    if os.path.exists(a.out):
        print(f'{a.out} exists: not overwritten')
        return 2
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    rnd = random.Random(a.seed)
    t0 = time.monotonic()
    tmp = a.out + '.part'
    with zipfile.ZipFile(a.base) as src, zipfile.ZipFile(tmp, 'w', zipfile.ZIP_STORED,
                                                         allowZip64=True) as dst:
        infos = src.infolist()
        print(f'copying {len(infos):,} base entries')
        base_sizes: dict = {}               # metadata key -> size of a filled base file
        for k, info in enumerate(infos):
            if info.filename == META:
                continue                    # written at the end, with the new files
            data = src.read(info) if 0 < info.file_size <= SMALL else b''
            name = info.filename
            if not data and name.startswith(FS) and not name.endswith('/'):
                filled = _fill(rnd, os.path.splitext(name)[1].lower(),
                               datetime(*info.date_time))
                if filled is not None:
                    data = filled
                    base_sizes[name[len(FS):]] = len(data)
            zi = zipfile.ZipInfo(info.filename, info.date_time)
            zi.external_attr = info.external_attr
            dst.writestr(zi, data)
            if k % 250_000 == 0:
                print(f'  {k:,}  {time.monotonic() - t0:.0f} s')
        written = {i.filename for i in infos}
        new_meta = []                       # (key, entry) for every added file/folder
        inode = [9_000_000_000]

        def meta_entry(size: int, when: datetime, folder: bool) -> dict:
            ns = int(when.timestamp()) * 1_000_000_000
            inode[0] += 1
            return {'atime': ns, 'uid': 501, 'btime': ns, 'size': size, 'gid': 501,
                    'inode': inode[0], 'ctime': ns, 'links': 2 if folder else 1,
                    'mtime': ns, 'mode': 16877 if folder else 33188, 'prot': 3,
                    'xattr': {}}

        def add(path: str, data: bytes, when: datetime) -> None:
            if path in written:
                return
            written.add(path)
            folder = path.rsplit('/', 1)[0] + '/'
            while folder not in written and folder.count('/') > 1:
                written.add(folder)
                dst.writestr(zipfile.ZipInfo(folder, when.timetuple()[:6]), b'')
                new_meta.append((folder[len(FS):-1], meta_entry(64, when, True)))
                folder = folder[:-1].rsplit('/', 1)[0] + '/'
            dst.writestr(zipfile.ZipInfo(path, when.timetuple()[:6]), data)
            new_meta.append((path[len(FS):], meta_entry(len(data), when, False)))

        n = a.pictures
        n_cam, n_wa, n_cache = int(n * 0.60), int(n * 0.25), int(n * 0.10)
        n_gfx = n - n_cam - n_wa - n_cache
        start = datetime(2019, 1, 1)
        offsets = ['+01:00', '+02:00', '-05:00', None]
        camera = []
        print(f'adding {n:,} pictures: camera {n_cam:,}, WhatsApp {n_wa:,}, '
              f'app caches {n_cache:,}, graphics {n_gfx:,}')
        for k in range(n_cam):
            when = start + timedelta(minutes=k * 7 + rnd.randrange(5))
            folder = f'{ROOT}/Media/DCIM/{100 + k // 1000}APPLE'
            if k % 20 == 19:
                path, data = f'{folder}/IMG_{k % 10000:04d}.MOV', _video(rnd, 'mov')
            elif k % 10 == 9:
                path, data = f'{folder}/IMG_{k % 10000:04d}.PNG', _png(rnd, 48)
            elif k % 4 == 3:
                path, data = f'{folder}/IMG_{k % 10000:04d}.HEIC', _heic(rnd)
            else:
                path, data = f'{folder}/IMG_{k % 10000:04d}.JPG', _jpeg(rnd, when, rnd.choice(offsets))
                if len(camera) < 20_000:          # a pool for WhatsApp's copies
                    camera.append(data)
            add(path, data, when)
            if k % 50_000 == 0:
                print(f'  camera {k:,}  {time.monotonic() - t0:.0f} s')
        wa = f'{ROOT}/Containers/Shared/AppGroup/{_guid(rnd)}/Message/Media'
        chats = [f'{rnd.randrange(10**11, 10**12)}@s.whatsapp.net' for _ in range(400)]
        for k in range(n_wa):
            when = start + timedelta(minutes=k * 13 + rnd.randrange(9))
            data = (rnd.choice(camera) if camera and k % 8 == 7
                    else _jpeg(rnd, when, rnd.choice(offsets)))
            h = uuid.UUID(int=rnd.getrandbits(128))
            path = f'{wa}/{rnd.choice(chats)}/{h.hex[0]}/{h.hex[1]}/{h}.jpg'
            add(path, data, when)
        apps = [f'{ROOT}/Containers/Data/Application/{_guid(rnd)}/Library/Caches/{name}'
                for name in ('com.hackemist.SDImageCache/default', 'fsCachedData',
                             'ImageCache', 'com.facebook.Fresco', 'Snapshots/media')]
        for k in range(n_cache):
            when = start + timedelta(minutes=k * 31)
            path = f'{rnd.choice(apps)}/{rnd.getrandbits(128):032x}.jpg'
            add(path, _jpeg(rnd, when, None), when)
        for k in range(n_gfx):
            when = start + timedelta(hours=k)
            kind = 'GIF' if k % 5 == 4 else 'PNG'
            path = f'{rnd.choice(apps)}/stickers/{k:07d}.{kind.lower()}'
            add(path, _png(rnd, 24, kind), when)
        # The base's file metadata after a new entry count (a map32
        # header: 0xdf + count): byte for byte, or entry by entry when
        # filled base files need their sizes set; then the added files.
        print(f'writing {META} (+{len(new_meta):,} entries, '
              f'{len(base_sizes):,} base sizes set)')
        with src.open(META) as f_in, dst.open(zipfile.ZipInfo(META, (2024, 1, 13, 0, 0, 0)),
                                             'w', force_zip64=True) as f_out:
            head = f_in.read(5)
            if head[:1] != MAP32:
                raise SystemExit('the base metadata map has no map32 header')
            n_base = struct.unpack('>I', head[1:])[0]
            f_out.write(MAP32 + struct.pack('>I', n_base + len(new_meta)))
            packer = msgpack.Packer(use_bin_type=True)
            if base_sizes:
                # Each entry's bytes copied as they are; only an entry whose
                # size changes is unpacked and packed again (unpacking and
                # packing all 2.5 million in Python took over an hour).
                raw = f_in.read()
                unp = msgpack.Unpacker(raw=False, strict_map_key=False, max_buffer_size=0)
                unp.feed(raw)
                for _ in range(n_base):
                    start = unp.tell()
                    key = unp.unpack()
                    if key in base_sizes:
                        entry = unp.unpack()
                        if isinstance(entry, dict):
                            entry['size'] = base_sizes[key]
                        f_out.write(packer.pack(key))
                        f_out.write(packer.pack(entry))
                    else:
                        unp.skip()
                        f_out.write(raw[start:unp.tell()])
                del raw
            else:
                shutil.copyfileobj(f_in, f_out, 8 << 20)
            for key, entry in new_meta:
                f_out.write(packer.pack(key))
                f_out.write(packer.pack(entry))
        print(f'writing the central directory ({len(written):,} entries)')
    os.replace(tmp, a.out)
    with open(os.path.join(os.path.dirname(os.path.abspath(a.out)), 'README.txt'), 'w',
              encoding='utf-8') as f:
        f.write(f'SYNTHETIC iPhone extraction for load and freeze testing, made by '
                f'scripts/make_synthetic_media_case.py from {os.path.basename(a.base)} '
                f'with {n:,} generated pictures (seed {a.seed}). Not evidence.\n')
    print(f'done in {time.monotonic() - t0:.0f} s: {a.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
