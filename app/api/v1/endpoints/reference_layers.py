"""Public reference layers: global, read-only vector tiles shown in the map's
"Reference layers" panel.

Two kinds of source, the same for every organization (no org check on reads, tiles are
publicly cacheable; callers still need a signed-in session):

* Small layers live in PostGIS (the `reference` schema) and are served live by Martin.
  Only the names in REFERENCE_LAYERS are ever forwarded to Martin, so this route can
  never reach the private annotation sources on the same Martin. Ramsar is the one
  today; `PUT /reference-layers/ramsar/data` loads it.
* Large layers are PMTiles files in the MinIO reference-tiles bucket, registered in
  `reference.layers` and read by this API with range requests
  (app/services/pmtiles_reader.py). Adding one needs no Martin change or restart.

Writes are limited to admins of REFERENCE_LAYERS_ADMIN_ORG_ID (any org admin when that
is unset and ENVIRONMENT=development), because the result is visible to every tenant.
"""

import asyncio
import json
import logging
import math
import os
import tempfile
from uuid import UUID, uuid4

import httpx
from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.responses import Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session, require_org_role
from app.config import settings
from app.core.exceptions import bad_request, conflict, not_found
from app.models.reference_layer import ReferenceLayer
from app.models.user import User
from app.schemas.reference_layer import (
    ReferenceLayerAdminRead,
    ReferenceLayerRegister,
    ReferenceLayerUpdate,
    ReferenceUploadInitiate,
    ReferenceUploadInitiated,
)
from app.services import pmtiles_reader as pm
from app.services import reference_layer_service as svc
from app.services.tile_proxy import forward_tile

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/reference-layers", tags=["reference-layers"])

# Martin source ids served live from PostGIS. Add one entry per small layer.
REFERENCE_LAYERS: tuple[str, ...] = (
    "ramsar",  # PostGIS, reference.ramsar
)

# Tilesets only change when a layer is replaced, and a replacement is a new upload with a
# new `v` in the tile URL, so one day is a safe browser cache lifetime.
_CACHE_CONTROL = "public, max-age=86400"
_RAMSAR_MAX_BYTES = 1024**3


async def require_reference_admin(
    org_id: UUID = Depends(require_org_role("org:admin")),
) -> UUID:
    configured = settings.REFERENCE_LAYERS_ADMIN_ORG_ID.strip().lower()
    if configured:
        if str(org_id) != configured:
            raise HTTPException(status_code=403, detail="Only the platform organization can manage reference layers")
    elif settings.ENVIRONMENT != "development":
        raise HTTPException(
            status_code=403,
            detail="Reference layer management is disabled: set REFERENCE_LAYERS_ADMIN_ORG_ID",
        )
    return org_id


def _check_bounds(z: int, x: int, y: int) -> None:
    if x >= 2**z or y >= 2**z:
        raise HTTPException(
            status_code=422,
            detail="Tile coordinates are outside the zoom level bounds",
        )


# ── Reading ───────────────────────────────────────────────────────────────────

@router.get("")
async def list_reference_layers(
    request: Request, db: AsyncSession = Depends(get_session)
) -> dict:
    """Name, title, zoom range, bounds and attribution of each reference layer."""
    client: httpx.AsyncClient = request.app.state.martin_client
    items = []
    for name in REFERENCE_LAYERS:
        try:
            resp = await client.get(f"/{name}")
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            # One missing source should not hide the others.
            logger.warning("Reference layer %s unavailable: %s", name, exc)
            continue
        tilejson = resp.json()
        items.append(
            {
                "name": name,
                "title": tilejson.get("name") or name,
                "description": tilejson.get("description"),
                "attribution": tilejson.get("attribution"),
                "minzoom": tilejson.get("minzoom", 0),
                "maxzoom": tilejson.get("maxzoom", 14),
                "bounds": tilejson.get("bounds"),
                "tile_url": f"/api/v1/reference-layers/{name}/tiles/{{z}}/{{x}}/{{y}}.pbf",
            }
        )

    layers = (
        await db.execute(
            select(ReferenceLayer)
            .where(ReferenceLayer.status == "ready", ReferenceLayer.is_active.is_(True))
            .order_by(ReferenceLayer.title)
        )
    ).scalars()
    for layer in layers:
        items.append(
            {
                "name": layer.name,
                "title": layer.title,
                "description": layer.description,
                "attribution": layer.attribution,
                "minzoom": layer.min_zoom or 0,
                "maxzoom": layer.max_zoom if layer.max_zoom is not None else 14,
                "bounds": layer.bounds,
                # `v` changes when the layer is edited, so browsers refetch after a replacement.
                "tile_url": (
                    f"/api/v1/reference-layers/{layer.name}/tiles/{{z}}/{{x}}/{{y}}.pbf"
                    f"?v={int(layer.updated_at.timestamp())}"
                ),
            }
        )
    return {"items": items}


@router.get("/{name}/tiles/{z}/{x}/{y}.pbf", response_class=Response)
async def get_reference_layer_tile(
    name: str,
    request: Request,
    z: int = Path(..., ge=0, le=22),
    x: int = Path(..., ge=0),
    y: int = Path(..., ge=0),
) -> Response:
    if name in REFERENCE_LAYERS:
        _check_bounds(z, x, y)
        response = await forward_tile(
            request.app.state.martin_client,
            f"/{name}/{z}/{x}/{y}",
            default_content_type="application/x-protobuf",
        )
        response.headers["Cache-Control"] = _CACHE_CONTROL
        return response

    served = await svc.served_layer(name)
    if served is None:
        raise HTTPException(status_code=404, detail="Reference layer not found")
    _check_bounds(z, x, y)
    try:
        data = await asyncio.to_thread(svc.get_tile, served.key, z, x, y)
    except (ClientError, pm.PMTilesError, OSError) as exc:
        logger.error("Reference tile read failed layer=%s: %s", name, exc)
        raise HTTPException(status_code=502, detail="Tile storage unavailable") from exc
    if data is None:
        return Response(status_code=204, headers={"Cache-Control": _CACHE_CONTROL})
    headers = {"Cache-Control": _CACHE_CONTROL}
    if served.tile_compression == "gzip":
        headers["Content-Encoding"] = "gzip"
    return Response(content=data, media_type="application/x-protobuf", headers=headers)


# ── Management (platform admins) ──────────────────────────────────────────────

@router.get("/admin", response_model=list[ReferenceLayerAdminRead])
async def list_all_reference_layers(
    _admin: UUID = Depends(require_reference_admin),
    db: AsyncSession = Depends(get_session),
):
    """Every uploaded layer, including inactive and failed ones."""
    rows = await db.execute(select(ReferenceLayer).order_by(ReferenceLayer.created_at.desc()))
    return list(rows.scalars())


async def _get_layer(db: AsyncSession, name: str) -> ReferenceLayer:
    layer = (
        await db.execute(select(ReferenceLayer).where(ReferenceLayer.name == name))
    ).scalar_one_or_none()
    if layer is None:
        raise not_found("Reference layer")
    return layer


@router.post("/uploads", response_model=ReferenceUploadInitiated, status_code=status.HTTP_201_CREATED)
async def initiate_reference_upload(
    payload: ReferenceUploadInitiate,
    _admin: UUID = Depends(require_reference_admin),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
):
    """Start a multipart upload of a .pmtiles file.

    Upload each part (PART_SIZE bytes, the last may be smaller) with
    `PUT /reference-layers/uploads/{layer_id}/parts/{n}`, then call `.../complete`.
    The layer is invisible until `complete` has validated the file.
    """
    if payload.file_size > settings.REFERENCE_LAYER_MAX_BYTES:
        raise bad_request(f"File is larger than {settings.REFERENCE_LAYER_MAX_BYTES} bytes")
    total_parts = math.ceil(payload.file_size / svc.PART_SIZE)
    if total_parts > 10000:
        raise bad_request("File needs more than 10000 parts")

    layer_id = uuid4()
    key = f"{layer_id}/{svc.safe_filename(payload.filename)}"
    layer = ReferenceLayer(
        id=layer_id,
        name=payload.name,
        title=payload.title,
        description=payload.description,
        attribution=payload.attribution,
        license=payload.license,
        source_url=payload.source_url,
        s3_key=key,
        status="uploading",
        is_active=False,
        uploaded_by_user_id=user.id,
    )
    db.add(layer)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise conflict(f"A reference layer named '{payload.name}' already exists") from exc

    layer.upload_id = await asyncio.to_thread(svc.initiate_multipart, key)
    await db.commit()
    return ReferenceUploadInitiated(
        layer_id=layer_id,
        upload_id=layer.upload_id,
        part_size=svc.PART_SIZE,
        total_parts=total_parts,
    )


async def _uploading_layer(db: AsyncSession, layer_id: UUID) -> ReferenceLayer:
    layer = await db.get(ReferenceLayer, layer_id)
    if layer is None or layer.status != "uploading" or not layer.upload_id:
        raise not_found("Reference layer upload")
    return layer


@router.put("/uploads/{layer_id}/parts/{part_number}", status_code=status.HTTP_200_OK)
async def upload_reference_part(
    layer_id: UUID,
    part_number: int,
    request: Request,
    _admin: UUID = Depends(require_reference_admin),
    db: AsyncSession = Depends(get_session),
):
    """Proxy one raw part to object storage (the browser never talks to MinIO)."""
    if not 1 <= part_number <= 10000:
        raise HTTPException(status_code=422, detail="part_number must be 1-10000")
    layer = await _uploading_layer(db, layer_id)
    data = await request.body()
    if not data:
        raise HTTPException(status_code=422, detail="Request body must not be empty")
    if len(data) > svc.PART_SIZE * 2:
        raise HTTPException(status_code=413, detail="Part is too large")
    await asyncio.to_thread(svc.upload_part, layer.s3_key, layer.upload_id, part_number, data)
    return {"part_number": part_number, "bytes": len(data)}


@router.post("/uploads/{layer_id}/complete", response_model=ReferenceLayerAdminRead)
async def complete_reference_upload(
    layer_id: UUID,
    _admin: UUID = Depends(require_reference_admin),
    db: AsyncSession = Depends(get_session),
):
    """Finish the upload, validate the PMTiles file and publish the layer."""
    layer = await _uploading_layer(db, layer_id)
    try:
        await asyncio.to_thread(svc.complete_multipart, layer.s3_key, layer.upload_id)
        info = await asyncio.to_thread(svc.inspect, layer.s3_key)
    except (ValueError, ClientError, pm.PMTilesError, OSError) as exc:
        layer.status = "failed"
        layer.error = str(exc)[:500]
        layer.upload_id = None
        await db.commit()
        raise HTTPException(status_code=422, detail=f"Upload rejected: {layer.error}") from exc
    svc.apply_inspection(layer, info)
    await db.commit()
    svc.invalidate_cache()
    await db.refresh(layer)
    return layer


@router.delete("/uploads/{layer_id}", status_code=status.HTTP_204_NO_CONTENT)
async def abort_reference_upload(
    layer_id: UUID,
    _admin: UUID = Depends(require_reference_admin),
    db: AsyncSession = Depends(get_session),
):
    layer = await _uploading_layer(db, layer_id)
    await asyncio.to_thread(svc.abort_multipart, layer.s3_key, layer.upload_id)
    layer.status = "failed"
    layer.error = "Upload aborted"
    layer.upload_id = None
    await db.commit()


@router.post("/register", response_model=ReferenceLayerAdminRead, status_code=status.HTTP_201_CREATED)
async def register_reference_layer(
    payload: ReferenceLayerRegister,
    _admin: UUID = Depends(require_reference_admin),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
):
    """Publish a .pmtiles object that is already in the reference-tiles bucket."""
    try:
        info = await asyncio.to_thread(svc.inspect, payload.s3_key)
    except ClientError as exc:
        raise bad_request(f"No object '{payload.s3_key}' in the reference-tiles bucket") from exc
    except pm.PMTilesError as exc:
        raise bad_request(str(exc)) from exc

    layer = ReferenceLayer(
        id=uuid4(),
        name=payload.name,
        title=payload.title,
        description=payload.description,
        attribution=payload.attribution,
        license=payload.license,
        source_url=payload.source_url,
        s3_key=payload.s3_key,
        uploaded_by_user_id=user.id,
    )
    svc.apply_inspection(layer, info)
    db.add(layer)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise conflict(f"A reference layer named '{payload.name}' already exists") from exc
    svc.invalidate_cache()
    await db.refresh(layer)
    return layer


@router.patch("/{name}", response_model=ReferenceLayerAdminRead)
async def update_reference_layer(
    name: str,
    payload: ReferenceLayerUpdate,
    _admin: UUID = Depends(require_reference_admin),
    db: AsyncSession = Depends(get_session),
):
    """Edit the label fields, or hide/show a layer with `is_active`.

    The file is never deleted (stored files are immutable); a hidden layer just stops
    being listed and served.
    """
    layer = await _get_layer(db, name)
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("is_active") and layer.status != "ready":
        raise bad_request("Only a layer whose upload completed can be activated")
    for field, value in changes.items():
        setattr(layer, field, value)
    await db.commit()
    svc.invalidate_cache()
    await db.refresh(layer)
    return layer


# ── Ramsar (PostGIS) ──────────────────────────────────────────────────────────

def _first(props: dict, *names: str):
    lowered = {k.lower(): v for k, v in props.items()}
    for n in names:
        if lowered.get(n) is not None:
            return lowered[n]
    return None


def ramsar_row(feature: dict) -> dict | None:
    """Map one GeoJSON feature to a reference.ramsar row, or None to skip it.

    Accepts the shapefile's short column names and the WFS full names.
    """
    geom = feature.get("geometry")
    if not geom or geom.get("type") not in ("Polygon", "MultiPolygon"):
        return None
    props = feature.get("properties") or {}
    ramsarid = _first(props, "ramsarid", "ramsar_id")
    area = _first(props, "area_off", "area_official", "area")
    return {
        "ramsarid": int(ramsarid) if ramsarid is not None else None,
        "officialna": _first(props, "officialna", "officialname", "official_name", "site_name"),
        "iso3": _first(props, "iso3"),
        "country_en": _first(props, "country_en", "country"),
        "area_off": float(area) if area is not None else None,
        "geom": json.dumps(geom),
    }


def _read_geojson(path: str) -> list[dict]:
    with open(path, "rb") as fh:
        data = json.load(fh)
    if data.get("type") != "FeatureCollection":
        raise ValueError("Expected a GeoJSON FeatureCollection")
    return data.get("features", [])


@router.put("/ramsar/data")
async def load_ramsar(
    request: Request,
    _admin: UUID = Depends(require_reference_admin),
    db: AsyncSession = Depends(get_session),
):
    """Replace reference.ramsar with the polygons in the request body (GeoJSON FeatureCollection).

    Streams the body to a temp file, then loads it in one transaction: the old rows
    stay in place if anything fails. Geometry is repaired in PostGIS and a simplified
    copy (about 1 km) is built for low zooms. Martin serves the result live, so it is
    visible immediately.
    """
    fd, path = tempfile.mkstemp(suffix=".geojson")
    try:
        size = 0
        with os.fdopen(fd, "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > _RAMSAR_MAX_BYTES:
                    raise HTTPException(status_code=413, detail="File is too large")
                out.write(chunk)
        try:
            features = await asyncio.to_thread(_read_geojson, path)
        except ValueError as exc:  # includes json.JSONDecodeError
            raise bad_request(f"Invalid GeoJSON: {exc}") from exc
    finally:
        os.unlink(path)

    rows = [r for r in map(ramsar_row, features) if r is not None]
    if not rows:
        raise bad_request("No Polygon or MultiPolygon features found")

    await db.execute(text("TRUNCATE reference.ramsar RESTART IDENTITY"))
    insert = text(
        """
        INSERT INTO reference.ramsar (ramsarid, officialna, iso3, country_en, area_off, geom)
        VALUES (:ramsarid, :officialna, :iso3, :country_en, :area_off,
                ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(:geom), 4326)), 3)))
        """
    )
    for i in range(0, len(rows), 200):
        await db.execute(insert, rows[i : i + 200])
    await db.execute(
        text(
            "UPDATE reference.ramsar SET geom_s = "
            "ST_Multi(ST_SimplifyPreserveTopology(geom, 0.01)) WHERE geom_s IS NULL"
        )
    )
    await db.commit()
    return {"loaded": len(rows), "skipped": len(features) - len(rows)}
