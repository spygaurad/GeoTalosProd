"""Seed annotation schemas (with class colors) for the Sudd flood / LULC datasets.

    python -m scripts.seed_flood_lulc_schemas --org-id <uuid> [--annual-dataset-id <uuid>] [--apply]

Idempotent: schemas are matched by name. Colors live in each class's Style
(fillColor); the map derives raster class colors from them at render time.
LULC class definitions are from the MAPSS/FZS "Sudd Landscape - Land Use and
Land Cover 2018 and 2024" technical report (v1.1), raster values 1-10.
"""
from __future__ import annotations

import argparse
import asyncio
import uuid

from sqlalchemy import select, text

from app.db.session import AsyncSessionLocal
from app.models.annotation_class import AnnotationClass
from app.models.annotation_schema import AnnotationSchema
from app.models.dataset import Dataset
from app.models.dataset_item import DatasetItem
from app.models.style import Style

POLY = ["Polygon", "MultiPolygon"]

SCHEMAS: list[dict] = [
    {
        "name": "Flood Extent (Sudd)",
        "description": "Binary flood extent from MODIS land-surface-temperature maps (Nov-Feb dry season). Raster value 1 = flooded.",
        "classes": [
            {"name": "Not flooded", "value": 0, "color": "#C9B79C",
             "description": "Pixel classified as not flooded (LST above the threshold)."},
            {"name": "Flooded", "value": 1, "color": "#1F77B4",
             "description": "Pixel classified as flooded (LST below the bimodal-histogram threshold)."},
        ],
    },
    {
        "name": "Flood Class (Sudd monthly)",
        "description": "Monthly MODIS-optical flood classes (2000-2018, Di Vittorio). Only the main wetland connected to the Nile system was analyzed; 2019+ floods are not covered. Raster value 0 = not analyzed (permanently dry per baseline land cover).",
        "classes": [
            {"name": "Not analyzed (assumed dry)", "value": 0, "color": "#9E9E9E",
             "description": "Not analyzed for flooding: permanently dry according to the baseline land cover map."},
            {"name": "Not flooded (analyzed)", "value": 1, "color": "#E0D8B0",
             "description": "Analyzed for flooding on this date and not flooded."},
            {"name": "Seasonally flooded", "value": 2, "color": "#2EC4B6",
             "description": "Flooded on the date of the image."},
            {"name": "Permanently flooded", "value": 3, "color": "#0B3C8C",
             "description": "Permanently flooded, from the baseline land cover map."},
        ],
    },
    {
        "name": "Sudd LULC (MAPSS/FZS)",
        "description": "Sudd Landscape land use / land cover, 10 classes, Sentinel-2 20 m, 2018 and 2024 (MAPSS for FZS). Raster values 1-10; 0 = no data.",
        "classes": [
            {"name": "Agriculture", "value": 1, "color": "#E8D44D",
             "description": "Cropped or cultivated land: subsistence farms, fields, smallholder agriculture."},
            {"name": "Bare land", "value": 2, "color": "#C9B79C",
             "description": "Exposed soil, sand, sediment or mud; riverbanks, sandbars, eroded or sparsely vegetated areas."},
            {"name": "Built-up", "value": 3, "color": "#D62728",
             "description": "Villages, towns, homesteads, cattle camps, roads, airstrips and other built structures."},
            {"name": "Flooded vegetation", "value": 4, "color": "#17BECF",
             "description": "Seasonally or temporarily inundated grasses, sedges and reeds with vegetation visible above water."},
            {"name": "Grassland", "value": 5, "color": "#B8D86B",
             "description": "Non-flooded grass/herbaceous cover with <10% tree cover."},
            {"name": "Open water", "value": 6, "color": "#1F4E9E",
             "description": "Permanent or semi-permanent water: rivers, channels, lagoons, oxbow lakes, pools."},
            {"name": "Riverine vegetation", "value": 7, "color": "#2CA02C",
             "description": "Floating, emergent and woody vegetation along rivers and channels."},
            {"name": "Savanna", "value": 8, "color": "#D9A441",
             "description": "Grasses with scattered trees, 10-30% tree cover."},
            {"name": "Wetland", "value": 9, "color": "#7B4FA3",
             "description": "Permanently inundated/waterlogged papyrus, Typha, reeds and marsh vegetation."},
            {"name": "Woodland", "value": 10, "color": "#1B5E20",
             "description": "Non-flooded, relatively continuous woody canopy."},
        ],
    },
]


async def _ctx(db, org_id: str) -> None:
    # SET LOCAL is lost after each service commit, so set it before every unit of work.
    await db.execute(text("select set_config('app.current_org_id', :o, true), set_config('app.current_role', 'org:admin', true)"), {"o": org_id})


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--org-id", required=True)
    ap.add_argument("--annual-dataset-id")
    ap.add_argument("--monthly-dataset-id")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    org = uuid.UUID(args.org_id)
    created: dict[str, dict] = {}

    async with AsyncSessionLocal() as db:
        for spec in SCHEMAS:
            await _ctx(db, args.org_id)
            schema = (await db.execute(select(AnnotationSchema).where(
                AnnotationSchema.organization_id == org, AnnotationSchema.name == spec["name"],
                AnnotationSchema.deleted_at.is_(None)))).scalar_one_or_none()
            if schema is None:
                print(f"create schema: {spec['name']} ({len(spec['classes'])} classes)")
                if not args.apply:
                    continue
                schema = AnnotationSchema(organization_id=org, name=spec["name"], description=spec["description"],
                                          geometry_types=POLY, version=1)
                db.add(schema)
                await db.commit()
                await _ctx(db, args.org_id)
            else:
                print(f"schema exists: {spec['name']}")
            existing = {c.name: c for c in (await db.execute(
                select(AnnotationClass).where(AnnotationClass.schema_id == schema.id))).scalars()}
            created[spec["name"]] = {"schema_id": schema.id, "classes": {}}
            for c in spec["classes"]:
                cls = existing.get(c["name"])
                if cls is None:
                    style = Style(organization_id=org, name=f"{c['name']} style", type="polygon",
                                  definition={"fillColor": c["color"], "fillOpacity": 0.5,
                                              "strokeColor": c["color"], "strokeWidth": 1})
                    db.add(style)
                    await db.flush()
                    cls = AnnotationClass(schema_id=schema.id, name=c["name"], style_id=style.id,
                                          properties={"description": c["description"], "raster_value": c["value"]})
                    db.add(cls)
                    await db.commit()
                    await _ctx(db, args.org_id)
                created[spec["name"]]["classes"][c["value"]] = cls.id

        # (dataset id, schema name, raster values mapped to classes, values hidden by default)
        bindings = [
            (args.annual_dataset_id, "Flood Extent (Sudd)", [0, 1], [0]),
            (args.monthly_dataset_id, "Flood Class (Sudd monthly)", [0, 1, 2, 3], [0, 1]),
        ]
        for dataset_id, schema_name, values, hidden in bindings:
            if not (args.apply and dataset_id):
                continue
            await _ctx(db, args.org_id)
            did = uuid.UUID(dataset_id)
            ds = await db.get(Dataset, did)
            sc = created[schema_name]
            class_map = {"schema_id": str(sc["schema_id"]), "band_index": 1, "nodata_value": None,
                         "value_class_map": {str(v): str(sc["classes"][v]) for v in values},
                         "hidden_values": [str(v) for v in hidden]}
            meta = dict(ds.metadata_ or {})
            rc = dict(meta.get("rendering_config") or {})
            rc["class_map"] = class_map
            meta["rendering_config"] = rc
            ds.metadata_ = meta
            items = (await db.execute(select(DatasetItem).where(
                DatasetItem.dataset_id == did, DatasetItem.is_active.is_(True)))).scalars().all()
            for it in items:
                props = dict(it.properties_cache or {})
                irc = dict(props.get("rendering_config") or {})
                irc["class_map"] = class_map
                props["rendering_config"] = irc
                it.properties_cache = props
            await db.commit()
            print(f"bound {schema_name} on dataset {did} ({len(items)} items)")
    if not args.apply:
        print("dry run (nothing written)")


if __name__ == "__main__":
    asyncio.run(main())
