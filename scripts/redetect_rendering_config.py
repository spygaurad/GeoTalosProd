"""Re-detect rendering_config for existing dataset items and update the app DB.

Used to fix datasets whose raster was auto-classified wrongly at ingest time
(e.g. categorical flood masks stored as float64 were treated as DEM/terrain).

    python -m scripts.redetect_rendering_config --dataset-id <uuid> [--dataset-id ...]
        [--segmentation] [--apply]

Without --apply nothing is written. With --segmentation the dataset is switched
to ``dataset_type = segmentation_mask`` so rendering uses a discrete class
colormap (0 = transparent). Existing ``class_map`` bindings are preserved.
Only the app DB is updated; pgSTAC item content is not touched.
"""
from __future__ import annotations

import argparse
import uuid

import rasterio
from rasterio.env import Env
from sqlalchemy import select

from app.core.enums import DatasetType
from app.models.dataset import Dataset
from app.models.dataset_item import DatasetItem
from app.workers.db import WorkerSession
from app.workers.ingestion.rasterio_utils import _extract_rendering_config, _vsi_path
from app.workers.ingestion.tasks import _gdal_env_for_worker


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset-id", action="append", required=True)
    ap.add_argument("--segmentation", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    gdal_env = _gdal_env_for_worker()
    with WorkerSession() as session:
        for did in args.dataset_id:
            ds = session.get(Dataset, uuid.UUID(did))
            if ds is None:
                print(f"{did}: not found")
                continue
            dtype = DatasetType.SEGMENTATION_MASK.value if args.segmentation else ds.dataset_type
            items = session.execute(
                select(DatasetItem).where(
                    DatasetItem.dataset_id == ds.id, DatasetItem.is_active.is_(True)
                )
            ).scalars().all()
            print(f"{ds.name}: {len(items)} items -> dataset_type={dtype}")

            best_rc: dict | None = None
            all_values: set[int] = set()
            for it in items:
                with Env(**gdal_env), rasterio.open(_vsi_path(it.s3_uri)) as src:
                    rc = _extract_rendering_config(src, "data", dtype)
                old_rc = (it.properties_cache or {}).get("rendering_config") or {}
                if old_rc.get("class_map"):
                    rc["class_map"] = old_rc["class_map"]
                all_values.update(rc.get("class_values") or [])
                if best_rc is None or len(rc.get("class_values") or []) > len(best_rc.get("class_values") or []):
                    best_rc = rc
                if args.apply:
                    props = dict(it.properties_cache or {})
                    props["rendering_config"] = rc
                    it.properties_cache = props

            print(f"  class values seen across items: {sorted(all_values)}")
            if args.apply and best_rc is not None:
                # Dataset-level config uses the union of class values so the legend is complete.
                best_rc = dict(best_rc)
                if all_values:
                    best_rc["class_values"] = sorted(all_values)
                meta = dict(ds.metadata_ or {})
                meta["rendering_config"] = best_rc
                ds.metadata_ = meta
                ds.dataset_type = dtype
        if args.apply:
            session.commit()
            print("applied")
        else:
            session.rollback()
            print("dry run (no changes written)")


if __name__ == "__main__":
    main()
