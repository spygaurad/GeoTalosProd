"""Minimal PMTiles v3 reader (https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md).

Reads a single tile with HTTP-range style access, so a tileset in object storage is
served without downloading it. Synchronous (boto3 has no async API): call from
endpoints via ``asyncio.to_thread``. Header and directories are cached in process.

Supported: internal compression none/gzip (what Tippecanoe and go-pmtiles write).
Tile bytes are returned as stored; ``Header.tile_compression`` says how they are
compressed so the caller can set Content-Encoding.
"""

from __future__ import annotations

import gzip
import json
import struct
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

HEADER_LEN = 127
# The spec guarantees header + root directory fit in the first 16 KiB.
_INITIAL_FETCH = 16384
_MAX_DIR_DEPTH = 4
_LEAF_CACHE_SIZE = 256

COMPRESSION_NONE = 1
COMPRESSION_GZIP = 2

TILE_TYPE_MVT = 1

GetRange = Callable[[int, int], bytes]  # (offset, length) -> bytes


class PMTilesError(Exception):
    """The file is not a readable PMTiles v3 archive."""


@dataclass(frozen=True)
class Header:
    root_offset: int
    root_length: int
    metadata_offset: int
    metadata_length: int
    leaf_offset: int
    leaf_length: int
    data_offset: int
    data_length: int
    internal_compression: int
    tile_compression: int
    tile_type: int
    min_zoom: int
    max_zoom: int
    min_lon: float
    min_lat: float
    max_lon: float
    max_lat: float
    center_zoom: int
    center_lon: float
    center_lat: float


def parse_header(raw: bytes) -> Header:
    if len(raw) < HEADER_LEN or raw[:7] != b"PMTiles":
        raise PMTilesError("Not a PMTiles file")
    if raw[7] != 3:
        raise PMTilesError(f"Unsupported PMTiles version {raw[7]} (only v3)")
    (root_off, root_len, meta_off, meta_len, leaf_off, leaf_len, data_off, data_len) = struct.unpack_from(
        "<8Q", raw, 8
    )
    internal, tile_comp, tile_type, min_z, max_z = struct.unpack_from("<5B", raw, 97)
    min_lon, min_lat, max_lon, max_lat = struct.unpack_from("<4i", raw, 102)
    center_zoom = raw[118]
    center_lon, center_lat = struct.unpack_from("<2i", raw, 119)
    return Header(
        root_off, root_len, meta_off, meta_len, leaf_off, leaf_len, data_off, data_len,
        internal, tile_comp, tile_type, min_z, max_z,
        min_lon / 1e7, min_lat / 1e7, max_lon / 1e7, max_lat / 1e7,
        center_zoom, center_lon / 1e7, center_lat / 1e7,
    )


def _decompress(data: bytes, compression: int) -> bytes:
    if compression == COMPRESSION_NONE:
        return data
    if compression == COMPRESSION_GZIP:
        return gzip.decompress(data)
    raise PMTilesError(f"Unsupported internal compression {compression} (only none and gzip)")


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if byte < 0x80:
            return result, pos
        shift += 7


# (tile_id, run_length, length, offset)
Entry = tuple[int, int, int, int]


def decode_directory(raw: bytes) -> list[Entry]:
    count, pos = _varint(raw, 0)
    ids, runs, lengths, offsets = [], [], [], []
    tile_id = 0
    for _ in range(count):
        delta, pos = _varint(raw, pos)
        tile_id += delta
        ids.append(tile_id)
    for _ in range(count):
        v, pos = _varint(raw, pos)
        runs.append(v)
    for _ in range(count):
        v, pos = _varint(raw, pos)
        lengths.append(v)
    for i in range(count):
        v, pos = _varint(raw, pos)
        if v == 0 and i > 0:
            offsets.append(offsets[i - 1] + lengths[i - 1])
        else:
            offsets.append(v - 1)
    return list(zip(ids, runs, lengths, offsets))


def find_entry(entries: list[Entry], tile_id: int) -> Entry | None:
    """The entry covering ``tile_id``, or a leaf-directory pointer (run_length 0)."""
    lo, hi = 0, len(entries) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if entries[mid][0] <= tile_id:
            lo = mid + 1
        else:
            hi = mid - 1
    if hi < 0:
        return None
    entry = entries[hi]
    if entry[1] == 0:
        return entry  # leaf pointer
    if tile_id < entry[0] + entry[1]:
        return entry
    return None


def zxy_to_tileid(z: int, x: int, y: int) -> int:
    if z > 31 or x >= 1 << z or y >= 1 << z:
        raise PMTilesError("Tile outside the zoom level bounds")
    acc = ((1 << (2 * z)) - 1) // 3
    n = 1 << z
    tx, ty = x, y
    d = 0
    s = n // 2
    while s > 0:
        rx = 1 if tx & s else 0
        ry = 1 if ty & s else 0
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:  # rotate
            if rx == 1:
                tx = s - 1 - tx
                ty = s - 1 - ty
            tx, ty = ty, tx
        s //= 2
    return acc + d


class _LRU:
    def __init__(self, size: int) -> None:
        self._size = size
        self._data: OrderedDict = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
                return self._data[key]
        return None

    def put(self, key, value) -> None:
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._size:
                self._data.popitem(last=False)


# Keyed by the archive's cache key (its object key, which is unique per upload).
_roots = _LRU(64)  # key -> (Header, root entries)
_leaves = _LRU(_LEAF_CACHE_SIZE)  # (key, offset, length) -> entries


def forget(cache_key: str) -> None:
    """Drop the cached header and root of an archive (leaf entries age out by LRU)."""
    with _roots._lock:
        _roots._data.pop(cache_key, None)


class PMTilesArchive:
    def __init__(self, cache_key: str, get_range: GetRange) -> None:
        self._key = cache_key
        self._get = get_range

    def _open(self) -> tuple[Header, list[Entry]]:
        cached = _roots.get(self._key)
        if cached is not None:
            return cached
        first = self._get(0, _INITIAL_FETCH)
        header = parse_header(first)
        end = header.root_offset + header.root_length
        raw = first[header.root_offset:end] if end <= len(first) else self._get(
            header.root_offset, header.root_length
        )
        entries = decode_directory(_decompress(raw, header.internal_compression))
        _roots.put(self._key, (header, entries))
        return header, entries

    @property
    def header(self) -> Header:
        return self._open()[0]

    def metadata(self) -> dict:
        header = self.header
        if header.metadata_length == 0:
            return {}
        raw = self._get(header.metadata_offset, header.metadata_length)
        try:
            return json.loads(_decompress(raw, header.internal_compression))
        except (ValueError, OSError) as exc:
            raise PMTilesError(f"Unreadable metadata: {exc}") from exc

    def get_tile(self, z: int, x: int, y: int) -> bytes | None:
        """Raw stored tile bytes, or None when the tileset has no such tile."""
        header, entries = self._open()
        if z < header.min_zoom or z > header.max_zoom:
            return None
        tile_id = zxy_to_tileid(z, x, y)
        for _ in range(_MAX_DIR_DEPTH):
            entry = find_entry(entries, tile_id)
            if entry is None:
                return None
            _, run, length, offset = entry
            if run > 0:
                return self._get(header.data_offset + offset, length)
            ck = (self._key, offset, length)
            leaf = _leaves.get(ck)
            if leaf is None:
                raw = self._get(header.leaf_offset + offset, length)
                leaf = decode_directory(_decompress(raw, header.internal_compression))
                _leaves.put(ck, leaf)
            entries = leaf
        raise PMTilesError("Directory nesting too deep")
