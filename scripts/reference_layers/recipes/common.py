"""Shared steps of the reference layer recipes: fetch, clean, tile.

Every setting comes from ../catalog_seed.yaml. A recipe runs inside the image of
../Dockerfile with these folders (environment variables):

    SRC   the source downloads, laid out as in the manifest's sha256 paths
    WORK  scratch space for the cleaned GeoJSONL
    OUT   the .pmtiles files and one <layer>.json of metadata
"""

import argparse
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from pmtiles_stats import stats  # noqa: E402

MANIFEST = HERE.parent / "catalog_seed.yaml"
SRC = Path(os.environ.get("SRC", "/src"))
WORK = Path(os.environ.get("WORK", "/work"))
OUT = Path(os.environ.get("OUT", "/out"))


def layer(name: str) -> dict:
    return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))["layers"][name]


def run(*cmd: object) -> None:
    subprocess.run([str(c) for c in cmd], check=True)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def fetch(name: str, entry: dict) -> None:
    """Make sure every pinned source file is there and unchanged. A missing file is
    downloaded when the manifest has a `download` base URL; otherwise the saved snapshot
    must be put in SRC. A file only gets its final name once its checksum is right."""
    source = entry["source"]
    for rel, expected in source["sha256"].items():
        path = SRC / rel
        candidate = path
        if not path.exists():
            if "download" not in source:
                sys.exit(f"{name}: put the saved snapshot at SRC/{rel} (this version cannot be downloaded again)")
            url = source["download"] + path.name
            print(f"{name}: downloading {url}", flush=True)
            path.parent.mkdir(parents=True, exist_ok=True)
            candidate = path.with_name(path.name + ".part")
            urllib.request.urlretrieve(url, candidate)
        actual = _sha256(candidate)
        if actual != expected:
            sys.exit(f"{name}: {candidate} has sha256 {actual}, the manifest pins {expected}")
        if candidate != path:
            candidate.rename(path)


def work_dir(name: str, tile_only: bool) -> Path:
    d = WORK / name
    if not tile_only:
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True, exist_ok=True)
    return d


def ogr(out: Path, source: str, *args: object) -> None:
    """ogr2ogr to GeoJSON text sequence, with invalid geometry repaired."""
    run("ogr2ogr", "-f", "GeoJSONSeq", out, source, *args, "-oo", "OGR_GEOJSON_MAX_OBJ_SIZE=0")


def clean(name: str, build: dict) -> None:
    """One GeoJSONL per input file in WORK/<name>, keeping only the listed fields."""
    c = build["clean"]
    precision = c.get("precision", 15)
    for item in build["inputs"]:
        for path in sorted(glob.glob(str(SRC / item["file"]))):
            stem = item.get("as") or Path(path).stem
            if "member" in item:
                source = f"/vsizip/{path}/{item['member']}"
            elif path.endswith(".gz"):
                source = f"/vsigzip/{path}"
            else:
                source = path
            extra = [item["layer"]] if "layer" in item else []
            ogr(WORK / name / f"{stem}.geojsonl", source, *extra, "-makevalid", "-select", c["select"],
                "-nln", name, "-lco", f"COORDINATE_PRECISION={precision}", *c["args"])


def _inputs(name: str) -> list[Path]:
    files = sorted((WORK / name).glob("*.geojsonl"))
    if not files:
        sys.exit(f"{name}: nothing cleaned in {WORK / name}")
    return files


def tile(name: str, build: dict, attribution: str) -> Path:
    t = build["tile"]
    out = OUT / f"{name}.pmtiles"
    # 250 KB gzipped tile cap (the 500 KB default is too heavy for a browser at low zoom).
    # When a tile is too big, drop the smallest features first and simplify harder below
    # maxzoom. The manifest args go last, so a layer can override these.
    run("tippecanoe", "-q", "-o", out, "--force", "-l", name, "-n", t["title"], "-N", t["description"],
        f"--attribution={attribution}", "-Z0", f"-z{t['maxzoom']}", "--drop-smallest-as-needed",
        "--simplification=4", "--simplify-only-low-zooms", "-M", "250000", "-P", *t["args"], *_inputs(name))
    return out


def density(name: str, weight: object, tile_only: bool) -> Path:
    """Heatmap tiles: one point per polygon (a point inside it) with its weight `w`,
    summed into clusters at low zoom."""
    dense = f"{name}_density"
    folder = work_dir(dense, tile_only)
    if not tile_only:
        for f in _inputs(name):
            ogr(folder / f.name, str(f), "-dialect", "SQLite", "-sql",
                f'SELECT ST_PointOnSurface(geometry) AS geometry, CAST({weight} AS REAL) AS w FROM "{f.stem}"')
    out = OUT / f"{dense}.pmtiles"
    run("tippecanoe", "-q", "-o", out, "--force", "-l", dense, "-n", dense, "-Z0", "-z12", "-r1",
        "--cluster-distance=10", "--accumulate-attribute=w:sum", *_inputs(dense))
    return out


def write_metadata(name: str, entry: dict, outputs: list[Path]) -> None:
    source = entry["source"]
    meta = {
        "layer": name,
        "source": {k: source[k] for k in ("publisher", "url", "version", "fetched", "sha256")},
        "license": source["license"],
        "commercial": source["commercial"],
        "outputs": {},
    }
    for path in outputs:
        item = {"file_bytes": path.stat().st_size, "sha256": _sha256(path)}
        if path.suffix == ".pmtiles":
            item |= {"features": stats(path)["features"][path.stem]}
        else:
            with path.open(encoding="utf-8") as f:
                item |= {"features": sum(1 for _ in f)}
        meta["outputs"][path.name] = item
    (OUT / f"{name}.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")


def main(name: str, cleaner=clean, snapshot=None, argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=f"Build the {name} reference layer.")
    p.add_argument("--tile-only", action="store_true", help="reuse the cleaned GeoJSONL in WORK")
    if snapshot:
        p.add_argument("--snapshot", action="store_true", help="take a new snapshot of the live source, then stop")
    args = p.parse_args(argv)
    tile_only = args.tile_only
    entry = layer(name)
    if snapshot and args.snapshot:
        print("New sha256 values for catalog_seed.yaml (update `fetched` too):")
        for path in snapshot():
            print(f"      {path.relative_to(SRC)}: {_sha256(path)}")
        return
    build = entry["build"]
    OUT.mkdir(parents=True, exist_ok=True)
    fetch(name, entry)
    work_dir(name, tile_only)
    if not tile_only:
        cleaner(name, build)
    if build.get("serve") == "postgis":  # served from the database: load_ramsar.sh loads it
        outputs = _inputs(name)
        outputs = [Path(shutil.copy(f, OUT / f.name)) for f in outputs]
    else:
        outputs = [tile(name, build, entry["source"]["license"]["attribution"])]
        if "density" in build:
            outputs.append(density(name, build["density"]["weight"], tile_only))
    write_metadata(name, entry, outputs)
