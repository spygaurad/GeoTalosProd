"""Publish local .pmtiles files as reference layers (upload to MinIO + register).

Run inside the api container, which has the storage and database settings:

    docker compose exec api python scripts/reference_layers/ingest_pmtiles.py
    docker compose exec api python scripts/reference_layers/ingest_pmtiles.py data/reference-tiles/mrds.pmtiles

With no arguments it takes every data/reference-tiles/*.pmtiles. The layer name is the
file name without the extension; title, description and attribution come from the
file's own metadata (Tippecanoe writes them). Files already registered by that name are
skipped, so it is safe to rerun. The same operation over HTTP is
POST /api/v1/reference-layers/uploads (or /register for a file already in the bucket).
"""

import asyncio
import glob
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from sqlalchemy import select  # noqa: E402

from app.db.session import AsyncSessionLocal  # noqa: E402
from app.models.reference_layer import ReferenceLayer  # noqa: E402
from app.services import pmtiles_reader as pm  # noqa: E402
from app.services import reference_layer_service as svc  # noqa: E402


async def ingest(path: str) -> str:
    filename = os.path.basename(path)
    name = filename.removesuffix(".pmtiles").lower()
    if not svc.NAME_RE.match(name) or name in svc.RESERVED_NAMES:
        return f"{filename}: skipped, '{name}' is not a valid layer name"

    async with AsyncSessionLocal() as session:
        if (await session.execute(select(ReferenceLayer.id).where(ReferenceLayer.name == name))).first():
            return f"{name}: already registered, skipped"

        layer_id = uuid.uuid4()
        key = f"{layer_id}/{svc.safe_filename(filename)}"
        await asyncio.to_thread(svc.upload_file, key, path)
        try:
            info = await asyncio.to_thread(svc.inspect, key)
        except pm.PMTilesError as exc:
            return f"{name}: rejected ({exc}); the uploaded object {key} was left in the bucket"

        layer = ReferenceLayer(
            id=layer_id, name=name, title=info.name or name.replace("_", " ").title(), s3_key=key
        )
        svc.apply_inspection(layer, info)
        session.add(layer)
        await session.commit()
        mib = (info.size_bytes or 0) / 1024**2
        return f"{name}: published ({mib:.0f} MiB, zoom {info.min_zoom}-{info.max_zoom}, {info.tile_compression})"


async def main(paths: list[str]) -> int:
    paths = paths or sorted(glob.glob("data/reference-tiles/*.pmtiles"))
    if not paths:
        print("No .pmtiles files found in data/reference-tiles/")
        return 1
    failed = 0
    for path in paths:
        try:
            print(await ingest(path), flush=True)
        except Exception as exc:  # keep going with the other files
            failed += 1
            print(f"{os.path.basename(path)}: failed: {exc}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
