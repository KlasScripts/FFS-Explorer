"""Benchmark capture-wide native Firehose type filtering on macOS."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path
import ctypes
import struct
from time import perf_counter

CHUNK = struct.Struct("<IIQ")
SHORT = struct.Struct("<H")
FIREHOSE = 0x6001
CHUNKSET = 0x600D
TYPES = {"activity": 2, "trace": 3, "log": 4, "signpost": 6, "loss": 7}
MAX_BLOCK = 16 * 1024 * 1024


@lru_cache(maxsize=1)
def decoder():
    library = ctypes.CDLL("/usr/lib/libcompression.dylib")
    decode = library.compression_decode_buffer
    decode.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.c_int,
    ]
    decode.restype = ctypes.c_size_t
    return decode


def chunks(data, *, inner=False):
    offset = 0
    while offset + CHUNK.size <= len(data):
        tag, _, size = CHUNK.unpack_from(data, offset)
        start = offset + CHUNK.size
        end = start + size
        if end > len(data):
            raise ValueError(f"Truncated chunk at offset {offset}")
        yield tag, start, end
        offset = end + (-size % 8)
        if inner and end != offset and end + CHUNK.size <= len(data):
            next_tag, _, next_size = CHUNK.unpack_from(data, end)
            if next_tag in (0x6001, 0x6002, 0x6003, 0x6004):
                if end + CHUNK.size + next_size <= len(data):
                    offset = end


def count_firehose(data, start, end):
    public_size, = SHORT.unpack_from(data, start + 16)
    cursor = start + 32
    limit = start + 16 + public_size
    if limit < cursor or limit > end:
        raise ValueError("Invalid Firehose public data length")
    counts = Counter()
    while cursor + 24 <= limit:
        event = data[cursor]
        if event == 0:
            break
        payload_size, = SHORT.unpack_from(data, cursor + 22)
        next_event = cursor + 24 + ((payload_size + 7) & ~7)
        if cursor + 24 + payload_size > limit:
            raise ValueError("Truncated Firehose record")
        counts[event] += 1
        cursor = next_event
    return counts


def scan_file(path):
    counts = Counter()
    blocks = errors = 0
    data = path.read_bytes()
    output = ctypes.create_string_buffer(MAX_BLOCK)
    for tag, start, end in chunks(data):
        if tag != CHUNKSET:
            continue
        blocks += 1
        payload = data[start:end]
        marker = payload[:4]
        if marker.startswith(b"ZBM"):
            algorithm = 0x702
        elif marker in (b"bv41", b"bv4-"):
            algorithm = 0x100
        else:
            errors += 1
            continue
        size = decoder()(output, len(output), payload, len(payload), None, algorithm)
        if not 0 < size < len(output):
            errors += 1
            continue
        decoded = output[:size]
        try:
            block_counts = Counter()
            for inner_tag, inner_start, inner_end in chunks(decoded, inner=True):
                if inner_tag == FIREHOSE:
                    block_counts.update(count_firehose(decoded, inner_start, inner_end))
        except (struct.error, ValueError):
            errors += 1
        else:
            counts.update(block_counts)
    return blocks, errors, counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--type", choices=TYPES, default="signpost")
    args = parser.parse_args()
    files = sorted(args.capture.rglob("*.tracev3"))
    if not files or min(args.workers) < 1:
        parser.error("supply a capture with trace files and positive worker counts")

    reference = None
    for workers in args.workers:
        started = perf_counter()
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(scan_file, files))
        elapsed = perf_counter() - started
        if reference is None:
            reference = results
        elif results != reference:
            raise RuntimeError("Worker counts returned different results")
        blocks = sum(result[0] for result in results)
        errors = sum(result[1] for result in results)
        matches = sum(result[2][TYPES[args.type]] for result in results)
        print(
            f"{workers} workers  {elapsed:.3f}s  {blocks:,} blocks  "
            f"{matches:,} {args.type} records  {errors:,} unreadable blocks",
            flush=True,
        )
    if errors:
        parser.exit(1, "The recorded counts are incomplete.\n")


if __name__ == "__main__":
    main()
