"""Build tiny PMTiles v3 archives in memory for tests (no pmtiles package needed)."""

import gzip
import json
import struct

from app.services.pmtiles_reader import zxy_to_tileid


def _varint(n: int) -> bytes:
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def _directory(entries: list[tuple[int, int, int, int]]) -> bytes:
    """entries: (tile_id, run_length, length, offset), sorted by tile_id."""
    out = _varint(len(entries))
    prev = 0
    for tid, *_ in entries:
        out += _varint(tid - prev)
        prev = tid
    for _, run, _, _ in entries:
        out += _varint(run)
    for _, _, length, _ in entries:
        out += _varint(length)
    for i, (_, _, length, offset) in enumerate(entries):
        if i > 0 and offset == entries[i - 1][3] + entries[i - 1][2]:
            out += _varint(0)
        else:
            out += _varint(offset + 1)
    return out


def build_pmtiles(
    tiles: dict[tuple[int, int, int], bytes],
    *,
    metadata: dict | None = None,
    tile_type: int = 1,
    tile_compression: int = 2,
    use_leaf: bool = False,
) -> bytes:
    ordered = sorted((zxy_to_tileid(*zxy), data) for zxy, data in tiles.items())
    blob = b""
    entries = []
    for tid, data in ordered:
        stored = gzip.compress(data) if tile_compression == 2 else data
        entries.append((tid, 1, len(stored), len(blob)))
        blob += stored

    leaf = b""
    if use_leaf:
        leaf = gzip.compress(_directory(entries))
        root = gzip.compress(_directory([(entries[0][0], 0, len(leaf), 0)]))
    else:
        root = gzip.compress(_directory(entries))
    meta = gzip.compress(json.dumps(metadata or {}).encode())

    zooms = [z for z, _, _ in tiles]
    root_off = 127
    meta_off = root_off + len(root)
    leaf_off = meta_off + len(meta)
    data_off = leaf_off + len(leaf)
    header = b"PMTiles" + bytes([3])
    header += struct.pack(
        "<8Q", root_off, len(root), meta_off, len(meta), leaf_off, len(leaf), data_off, len(blob)
    )
    header += struct.pack("<3Q", len(entries), len(entries), len(entries))
    header += struct.pack("<5B", 1, 2, tile_compression, tile_type, min(zooms))
    header = header[:101] + bytes([max(zooms)])
    header += struct.pack("<4i", -1800000000, -850000000, 1800000000, 850000000)
    header += bytes([0]) + struct.pack("<2i", 0, 0)
    assert len(header) == 127, len(header)
    return header + root + meta + leaf + blob
