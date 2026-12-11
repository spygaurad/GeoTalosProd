"""Feature counts and tile sizes of .pmtiles files, read straight from the file (no stack needed).

    python3 scripts/reference_layers/pmtiles_stats.py FILE.pmtiles ... > stats.json
    python3 scripts/reference_layers/pmtiles_stats.py --compare before.json after.json

``--compare`` fails when a feature count differs or a size differs by more than 2%.
"""

import gzip
import json
import struct
import sys
from pathlib import Path

TOLERANCE = 0.02


def _varint(b: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        n |= (b[i] & 0x7F) << shift
        shift += 7
        i += 1
        if b[i - 1] < 0x80:
            return n, i


def _directory(raw: bytes) -> list[tuple[int, int, int, int]]:
    """(tile_id, run_length, length, offset) entries of one PMTiles v3 directory."""
    b = gzip.decompress(raw)
    n, i = _varint(b, 0)
    cols: list[list[int]] = []
    for _ in range(4):
        col = []
        for _ in range(n):
            v, i = _varint(b, i)
            col.append(v)
        cols.append(col)
    deltas, runs, lengths, offsets = cols
    out, tile_id = [], 0
    for k in range(n):
        tile_id += deltas[k]
        offset = out[k - 1][3] + out[k - 1][2] if offsets[k] == 0 and k else offsets[k] - 1
        out.append((tile_id, runs[k], lengths[k], offset))
    return out


def _zoom(tile_id: int) -> int:
    z, first = 0, 0
    while tile_id >= first + 4**z:
        first += 4**z
        z += 1
    return z


def stats(path: Path) -> dict:
    with path.open("rb") as f:
        head = f.read(127)
        if head[:7] != b"PMTiles" or head[7] != 3:
            raise ValueError(f"{path} is not a PMTiles v3 file")
        root_off, root_len, meta_off, meta_len, leaf_off = struct.unpack_from("<5Q", head, 8)

        def read(offset: int, length: int) -> bytes:
            f.seek(offset)
            return f.read(length)

        meta = json.loads(gzip.decompress(read(meta_off, meta_len)))
        zooms: dict[int, dict] = {}
        pending = [(root_off, root_len)]
        while pending:
            for tile_id, run, length, offset in _directory(read(*pending.pop())):
                if run == 0:  # pointer to a leaf directory
                    pending.append((leaf_off + offset, length))
                    continue
                z = zooms.setdefault(_zoom(tile_id), {"tiles": 0, "bytes": 0, "max_bytes": 0})
                z["tiles"] += run
                z["bytes"] += length * run
                z["max_bytes"] = max(z["max_bytes"], length)
    return {
        "features": {x["layer"]: x["count"] for x in meta.get("tilestats", {}).get("layers", [])},
        "file_bytes": path.stat().st_size,
        "zooms": {str(z): zooms[z] for z in sorted(zooms)},
    }


def compare(before: dict, after: dict) -> list[str]:
    problems = []

    def close(label: str, a: int, b: int) -> None:
        if abs(a - b) > TOLERANCE * max(a, 1):
            problems.append(f"{label}: {a} -> {b}")

    for name, old in before.items():
        new = after.get(name)
        if new is None:
            problems.append(f"{name}: not built")
            continue
        if old["features"] != new["features"]:
            problems.append(f"{name} features: {old['features']} -> {new['features']}")
        close(f"{name} file bytes", old["file_bytes"], new["file_bytes"])
        if set(old["zooms"]) != set(new["zooms"]):
            problems.append(f"{name} zooms: {list(old['zooms'])} -> {list(new['zooms'])}")
        for z in set(old["zooms"]) & set(new["zooms"]):
            for key in ("tiles", "bytes", "max_bytes"):
                close(f"{name} z{z} {key}", old["zooms"][z][key], new["zooms"][z][key])
    return problems


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["--compare"]:
        found = compare(*(json.loads(Path(p).read_text()) for p in args[1:3]))
        print("\n".join(found) or "match")
        sys.exit(1 if found else 0)
    print(json.dumps({Path(p).stem: stats(Path(p)) for p in args}, indent=1))
