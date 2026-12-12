"""GBIF records of threatened species (IUCN CR and EN), with heatmap tiles.

The build uses the pinned snapshot in SRC/gbif_threatened. GBIF is a live API, so
`--snapshot` takes a new one into a dated folder, SRC/gbif_threatened-<date>, and prints its
checksums. To use it, move its files to gbif_threatened/ and update the manifest.

It uses the public search API (no account), one query per country and year since 2000, inside a
box around the Amazon: the API stops at 100,000 records per query and gets slow when paging
deep. A country file that already exists is skipped, so a stopped run can be started again.
ponytail: search API pages, fine for ~150k records. For a citable dataset (a DOI) or VU as
well, use the GBIF download API with an account.
"""

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

from common import SRC, main

API = "https://api.gbif.org/v1/occurrence/search"
COUNTRIES = ("BO", "BR", "CO", "EC", "GF", "GY", "PE", "SR", "VE")
BOX = "POLYGON((-80 -20,-44 -20,-44 6,-80 6,-80 -20))"
PAGE = 300
KEEP = ("species", "family", "class", "iucnRedListCategory", "year", "basisOfRecord", "license", "datasetKey")


def query(country: str, year: int, offset: int) -> dict:
    params = [
        ("country", country), ("geometry", BOX), ("iucnRedListCategory", "CR"), ("iucnRedListCategory", "EN"),
        ("hasCoordinate", "true"), ("hasGeospatialIssue", "false"), ("occurrenceStatus", "PRESENT"),
        ("year", str(year)), ("limit", str(PAGE)), ("offset", str(offset)),
    ]
    url = f"{API}?{urllib.parse.urlencode(params)}"
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "geotalos-reference-layers"}), timeout=60) as r:
                return json.load(r)
        except OSError:
            time.sleep(2**attempt)
    raise RuntimeError(f"GBIF did not answer: {url}")


def feature(rec: dict) -> dict | None:
    lon, lat = rec.get("decimalLongitude"), rec.get("decimalLatitude")
    if lon is None or lat is None:
        return None
    props = {k: rec.get(k) for k in KEEP}
    props["category"] = props.pop("iucnRedListCategory")
    props["gbif_id"] = rec.get("key")
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": props}


def snapshot() -> list[Path]:
    out = SRC / f"gbif_threatened-{time.strftime('%Y-%m-%d')}"
    out.mkdir(parents=True, exist_ok=True)
    for c in COUNTRIES:
        target = out / f"{c}.geojsonl"
        if target.exists():
            print(f"{c}: already there, skipped", flush=True)
            continue
        n = 0
        part = target.with_suffix(".part")
        with part.open("w", encoding="utf-8") as f:
            for year in range(2000, time.gmtime().tm_year + 1):
                offset = 0
                while True:
                    page = query(c, year, offset)
                    for rec in page["results"]:
                        feat = feature(rec)
                        if feat:
                            f.write(json.dumps(feat, ensure_ascii=False) + "\n")
                            n += 1
                    offset += PAGE
                    if page.get("endOfRecords") or offset >= 100_000:
                        break
                    time.sleep(0.2)  # be polite to the public API
        part.rename(target)
        print(f"{c}: {n} records", flush=True)
    return [out / f"{c}.geojsonl" for c in COUNTRIES]


if __name__ == "__main__":
    main("species", snapshot=snapshot)
