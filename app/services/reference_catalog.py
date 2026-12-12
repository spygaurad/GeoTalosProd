"""The public reference catalog as data: listing, the Martin allowlist and manifest seeding.

Layers, their descriptors, default styles and sources all live in the registry
(reference.layers, reference.sources). ``scripts/reference_layers/catalog_seed.yaml``
is only the seed: ``seed_from_manifest`` upserts it into the registry, so a fresh stack
or a newly built layer needs no code change, and platform admins edit the rows after.

Run the seed inside the API container:

    docker compose exec api python -m app.services.reference_catalog
"""

from __future__ import annotations

import asyncio
import functools
import logging
from datetime import date
from pathlib import Path
from typing import Callable

import yaml
from botocore.exceptions import ClientError
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.reference_layer import ReferenceLayer, ReferenceSource
from app.schemas.reference_layer import CatalogSeedReport, SourceSummary
from app.services import pmtiles_reader as pm
from app.services import reference_layer_service as svc
from app.services.reference_layer_meta import DefaultStyle, LayerDescriptor

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "scripts" / "reference_layers" / "catalog_seed.yaml"
MARTIN_CONFIG = ROOT / "infra" / "docker" / "martin" / "config.yaml"


class ManifestError(ValueError):
    pass


# ── Martin allowlist ──────────────────────────────────────────────────────────

@functools.cache
def martin_reference_functions(path: Path = MARTIN_CONFIG) -> frozenset[str]:
    """Martin function sources in the ``reference`` schema: the only Martin ids a
    reference layer row may name. Martin also serves private sources (annotation sets,
    org uploads), so the tile route never forwards anything else. A missing config
    fails closed: no PostGIS layer is served."""
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError:
        logger.warning("Martin config %s not found: no PostGIS reference layers are served", path)
        return frozenset()
    functions = ((config.get("postgres") or {}).get("functions") or {})
    return frozenset(name for name, f in functions.items() if (f or {}).get("schema") == "reference")


# ── Listing ───────────────────────────────────────────────────────────────────

def tile_url(layer: ReferenceLayer) -> str:
    url = f"/api/v1/reference-layers/{layer.name}/tiles/{{z}}/{{x}}/{{y}}.pbf"
    # `v` changes when the layer is edited or its data reloaded, so browsers refetch.
    return f"{url}?v={int(layer.updated_at.timestamp())}"


async def listed_layers(db: AsyncSession) -> list[tuple[ReferenceLayer, ReferenceLayer | None, ReferenceSource | None]]:
    """Published layers with their heatmap tileset and source, by title."""
    ready = (ReferenceLayer.status == "ready", ReferenceLayer.is_active.is_(True))
    rows = (await db.execute(select(ReferenceLayer).where(*ready).order_by(ReferenceLayer.title))).scalars().all()
    density = {r.density_of: r for r in rows if r.density_of is not None}
    source_ids = {r.source_id for r in rows if r.source_id is not None}
    sources = {}
    if source_ids:
        sources = {
            s.id: s
            for s in (await db.execute(select(ReferenceSource).where(ReferenceSource.id.in_(source_ids)))).scalars()
        }
    return [(r, density.get(r.id), sources.get(r.source_id)) for r in rows if r.density_of is None]


def public_view(layer: ReferenceLayer, density: ReferenceLayer | None, source: ReferenceSource | None) -> dict:
    descriptor = layer.descriptor or {}
    return {
        "id": layer.id,
        "name": layer.name,
        "title": layer.title,
        "description": layer.description,
        "attribution": layer.attribution,
        "license": layer.license,
        "source_url": layer.source_url,
        "kind": layer.kind,
        "format": layer.tile_type or "mvt",
        "geometry_type": layer.geometry_type,
        "minzoom": layer.min_zoom or 0,
        "maxzoom": layer.max_zoom if layer.max_zoom is not None else 14,
        "bounds": layer.bounds,
        "vector_layers": layer.vector_layers,
        "tile_url": tile_url(layer),
        "geometry": descriptor.get("geometry"),
        "attributes": descriptor.get("attributes", []),
        "default_weight": descriptor.get("default_weight"),
        "count_max": descriptor.get("count_max"),
        "style": layer.default_style or None,
        "density_tile_url": tile_url(density) if density else None,
        "source": SourceSummary.model_validate(source) if source else None,
    }


# ── Manifest seeding ──────────────────────────────────────────────────────────

def load_manifest(path: Path = MANIFEST) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _source_values(entry: dict) -> dict:
    src = entry["source"]
    fetched = src.get("fetched")
    if isinstance(fetched, str):
        fetched = date.fromisoformat(fetched)
    return {
        "publisher": src["publisher"],
        "url": src.get("url"),
        "access": src.get("access") or ("download" if src.get("download") else "portal"),
        "version": src.get("version"),
        "fetched": fetched,
        "license": dict(src["license"]),
        "commercial": src["commercial"],
        "note": src.get("note"),
        "checksums": src.get("sha256"),
    }


def _validated(name: str, entry: dict) -> tuple[dict, dict]:
    descriptor = {k: v for k, v in (entry.get("descriptor") or {}).items() if k != "density"}
    try:
        descriptor = LayerDescriptor.model_validate(descriptor).model_dump(exclude_none=True)
        style = DefaultStyle.model_validate(entry["style"]).model_dump(exclude_none=True)
    except (ValidationError, KeyError) as exc:
        raise ManifestError(f"{name}: {exc}") from exc
    for attr in descriptor["attributes"]:
        # Keep the stored JSON small: drop the defaults the UI assumes anyway.
        for key, default in (("kind", "text"), ("weight", False)):
            if attr.get(key) == default:
                del attr[key]
    if not style.get("rules"):
        style.pop("rules", None)
    return descriptor, style


async def _upsert_source(db: AsyncSession, key: str, values: dict) -> ReferenceSource:
    source = (await db.execute(select(ReferenceSource).where(ReferenceSource.key == key))).scalar_one_or_none()
    if source is None:
        source = ReferenceSource(key=key, **values)
        db.add(source)
    else:
        for field, value in values.items():
            setattr(source, field, value)
    await db.flush()
    return source


async def _tileset(
    db: AsyncSession,
    name: str,
    key: str,
    inspect: Callable[[str], svc.Inspection],
    missing: list[str],
    **fields,
) -> ReferenceLayer | None:
    """The registry row of a PMTiles file in the bucket, created from the file when new."""
    layer = (await db.execute(select(ReferenceLayer).where(ReferenceLayer.name == name))).scalar_one_or_none()
    if layer is None:
        try:
            info = await asyncio.to_thread(inspect, key)
        except (ClientError, pm.PMTilesError, OSError) as exc:
            logger.info("Catalog seed: %s not usable: %s", key, exc)
            missing.append(key)
            return None
        layer = ReferenceLayer(name=name, kind="pmtiles", s3_key=key, title=fields.pop("title"))
        svc.apply_inspection(layer, info)
        db.add(layer)
    for field, value in fields.items():
        setattr(layer, field, value)
    await db.flush()
    return layer


async def seed_from_manifest(
    db: AsyncSession,
    manifest: dict,
    inspect: Callable[[str], svc.Inspection] = svc.inspect,
) -> CatalogSeedReport:
    """Upsert every manifest layer, its heatmap tileset and its source into the registry.

    Existing rows keep their file, status and visibility; only the catalog fields
    (source, descriptor, default style, labels) are replaced. A new PMTiles layer is
    registered from ``<name>.pmtiles`` in the reference-tiles bucket (where
    upload_pmtiles.sh puts it); a file that is not there is reported, not an error.
    A PostGIS layer must already have its registry row and Martin function.
    Does not commit.
    """
    layers = (manifest or {}).get("layers")
    if not isinstance(layers, dict) or not layers:
        raise ManifestError("The manifest has no layers")
    report = CatalogSeedReport(sources=[], layers=[], missing_files=[])
    for name, entry in layers.items():
        if not svc.NAME_RE.match(name):
            raise ManifestError(f"{name}: not a valid layer name")
        descriptor, style = _validated(name, entry)
        try:
            source = await _upsert_source(db, name, _source_values(entry))
        except KeyError as exc:
            raise ManifestError(f"{name}: source is missing {exc}") from exc
        report.sources.append(name)

        build = entry.get("build") or {}
        tile = build.get("tile") or {}
        fields = {
            "source_id": source.id,
            "descriptor": descriptor,
            "default_style": style,
            "attribution": source.license.get("attribution"),
            "license": source.license.get("spdx"),
            "source_url": source.url,
        }
        if tile.get("description"):
            fields["description"] = tile["description"]
        if build.get("serve") == "postgis":
            layer = (await db.execute(select(ReferenceLayer).where(ReferenceLayer.name == name))).scalar_one_or_none()
            if layer is None or layer.kind != "postgis" or name not in martin_reference_functions():
                report.missing_files.append(f"{name} (PostGIS layer without a registry row or Martin function)")
                continue
            for field, value in fields.items():
                setattr(layer, field, value)
            await db.flush()
        else:
            title = tile.get("title") or name.replace("_", " ").title()
            layer = await _tileset(
                db, name, f"{name}.pmtiles", inspect, report.missing_files, title=title, **fields
            )
            if layer is None:
                continue
        report.layers.append(name)

        if "density" in build:
            dense = f"{name}_density"
            heat = await _tileset(
                db, dense, f"{dense}.pmtiles", inspect, report.missing_files,
                title=f"{layer.title} (heatmap)", density_of=layer.id, source_id=source.id,
                attribution=layer.attribution,
            )
            if heat is not None:
                report.layers.append(dense)
    return report


async def _main() -> None:
    from app.db.session import AsyncSessionLocal

    async with AsyncSessionLocal() as db:  # the reference schema has no RLS
        report = await seed_from_manifest(db, load_manifest())
        await db.commit()
    svc.invalidate_cache()
    print(report.model_dump_json(indent=1))


if __name__ == "__main__":
    asyncio.run(_main())
