"""Public PMTiles reference layers: object storage access, validation, registry lookup.

The files live in the ``REFERENCE_TILES_BUCKET`` bucket under ``{layer_id}/{filename}``
(or any key registered with ``register``) and are never overwritten. Storage calls are
synchronous like the rest of the storage layer: call them via ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

from botocore.exceptions import ClientError
from sqlalchemy import select

from app.config import settings
from app.db.session import AsyncSessionLocal
from app.models.reference_layer import ReferenceLayer
from app.services import pmtiles_reader as pm
from app.services.storage_service import _s3_client

logger = logging.getLogger(__name__)

PART_SIZE = 50 * 1024 * 1024  # S3 minimum is 5 MiB for every part but the last
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_]{1,62}$")
# Martin-served layers use these names; an uploaded layer must not shadow them.
RESERVED_NAMES = frozenset({"ramsar", "uploads", "register", "admin", "sources"})

_COMPRESSION_NAMES = {pm.COMPRESSION_NONE: "none", pm.COMPRESSION_GZIP: "gzip"}
_TILE_TYPES = {1: "mvt", 2: "png", 3: "jpeg", 4: "webp", 5: "avif"}
CONTENT_TYPES = {
    "mvt": "application/x-protobuf",
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "avif": "image/avif",
}
_GEOMETRY_NAMES = {
    "Point": "Point", "MultiPoint": "Point",
    "LineString": "LineString", "MultiLineString": "LineString",
    "Polygon": "Polygon", "MultiPolygon": "Polygon",
}


def bucket() -> str:
    return settings.REFERENCE_TILES_BUCKET


def ensure_bucket() -> None:
    client = _s3_client()
    try:
        client.head_bucket(Bucket=bucket())
    except ClientError:
        client.create_bucket(Bucket=bucket())


def safe_filename(filename: str) -> str:
    base = filename.rsplit("/", 1)[-1]
    return re.sub(r"[^A-Za-z0-9._-]", "_", base)


# ── Multipart upload (parts are proxied through the API) ─────────────────────

def initiate_multipart(key: str) -> str:
    ensure_bucket()
    resp = _s3_client().create_multipart_upload(
        Bucket=bucket(), Key=key, ContentType="application/octet-stream"
    )
    return resp["UploadId"]


def upload_part(key: str, upload_id: str, part_number: int, data: bytes) -> None:
    _s3_client().upload_part(
        Bucket=bucket(), Key=key, UploadId=upload_id, PartNumber=part_number, Body=data
    )


def complete_multipart(key: str, upload_id: str) -> None:
    client = _s3_client()
    parts = []
    kwargs: dict = {"Bucket": bucket(), "Key": key, "UploadId": upload_id}
    while True:
        resp = client.list_parts(**kwargs)
        parts += [{"PartNumber": p["PartNumber"], "ETag": p["ETag"]} for p in resp.get("Parts", [])]
        if not resp.get("IsTruncated"):
            break
        kwargs["PartNumberMarker"] = resp["NextPartNumberMarker"]
    if not parts:
        raise ValueError("No parts were uploaded")
    client.complete_multipart_upload(
        Bucket=bucket(), Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts}
    )


def abort_multipart(key: str, upload_id: str) -> None:
    try:
        _s3_client().abort_multipart_upload(Bucket=bucket(), Key=key, UploadId=upload_id)
    except ClientError:
        pass  # already aborted or never started


def upload_file(key: str, path: str) -> None:
    """Upload a local file (multipart is automatic for large files)."""
    ensure_bucket()
    _s3_client().upload_file(path, bucket(), key)


def object_size(key: str) -> int | None:
    try:
        return _s3_client().head_object(Bucket=bucket(), Key=key)["ContentLength"]
    except ClientError:
        return None


# ── Reading ───────────────────────────────────────────────────────────────────

def _range_getter(key: str) -> pm.GetRange:
    client = _s3_client()

    def get(offset: int, length: int) -> bytes:
        resp = client.get_object(
            Bucket=bucket(), Key=key, Range=f"bytes={offset}-{offset + length - 1}"
        )
        return resp["Body"].read()

    return get


def archive(key: str) -> pm.PMTilesArchive:
    return pm.PMTilesArchive(f"{bucket()}/{key}", _range_getter(key))


def get_tile(key: str, z: int, x: int, y: int) -> bytes | None:
    return archive(key).get_tile(z, x, y)


@dataclass
class Inspection:
    size_bytes: int | None
    min_zoom: int
    max_zoom: int
    bounds: list[float]
    center: list[float]
    tile_type: str
    tile_compression: str
    vector_layers: list | None
    geometry_type: str | None
    name: str | None
    description: str | None
    attribution: str | None


def _geometry_type(meta: dict) -> str | None:
    """Point / LineString / Polygon, or Mixed, from Tippecanoe's tilestats."""
    found = {
        _GEOMETRY_NAMES.get(layer.get("geometry"))
        for layer in (meta.get("tilestats") or {}).get("layers", [])
    } - {None}
    if not found:
        return None
    return found.pop() if len(found) == 1 else "Mixed"


def inspect(key: str) -> Inspection:
    """Validate that ``key`` is a PMTiles v3 file (vector or raster tiles) we can serve.

    Raises ``pm.PMTilesError`` (not a usable tileset) or ``ClientError`` (no such object).
    """
    pm.forget(f"{bucket()}/{key}")  # a fresh read, never a stale cached header
    arch = archive(key)
    header = arch.header
    if header.tile_type not in _TILE_TYPES:
        raise pm.PMTilesError("Unknown tile type: only vector (MVT) and png/jpeg/webp/avif tiles are supported")
    if header.tile_compression not in _COMPRESSION_NAMES:
        raise pm.PMTilesError("Tile compression must be gzip or none")
    if header.internal_compression not in _COMPRESSION_NAMES:
        raise pm.PMTilesError("Directory compression must be gzip or none")
    # arch.header already decoded the root directory, so a corrupt file fails above.
    meta = arch.metadata()
    tile_type = _TILE_TYPES[header.tile_type]
    return Inspection(
        size_bytes=object_size(key),
        min_zoom=header.min_zoom,
        max_zoom=header.max_zoom,
        bounds=[header.min_lon, header.min_lat, header.max_lon, header.max_lat],
        center=[header.center_lon, header.center_lat, float(header.center_zoom)],
        tile_type=tile_type,
        tile_compression=_COMPRESSION_NAMES[header.tile_compression],
        vector_layers=meta.get("vector_layers") if tile_type == "mvt" else None,
        geometry_type=_geometry_type(meta) if tile_type == "mvt" else None,
        name=meta.get("name"),
        description=meta.get("description"),
        attribution=meta.get("attribution"),
    )


def apply_inspection(layer: ReferenceLayer, info: Inspection) -> None:
    layer.size_bytes = info.size_bytes
    layer.min_zoom = info.min_zoom
    layer.max_zoom = info.max_zoom
    layer.bounds = info.bounds
    layer.center = info.center
    layer.tile_type = info.tile_type
    layer.tile_compression = info.tile_compression
    layer.vector_layers = info.vector_layers
    layer.geometry_type = info.geometry_type
    layer.description = layer.description or info.description
    layer.attribution = layer.attribution or info.attribution
    layer.status = "ready"
    layer.is_active = True
    layer.error = None
    layer.upload_id = None


# ── Registry lookup for the tile route (no DB hit per tile) ──────────────────

@dataclass(frozen=True)
class ServedLayer:
    kind: str  # pmtiles | postgis
    key: str | None
    tile_compression: str
    tile_type: str = "mvt"
    # Changes whenever the layer's data does. Sent to Martin as ?v= because Martin caches
    # tiles by full URL; without it a reloaded layer would keep serving the old tiles.
    version: int = 0

    @property
    def content_type(self) -> str:
        return CONTENT_TYPES.get(self.tile_type, "application/octet-stream")


_TTL = 30.0  # seconds; a change in another worker shows up within this
_cache: dict[str, tuple[float, ServedLayer | None]] = {}


def invalidate_cache() -> None:
    _cache.clear()


async def served_layer(name: str) -> ServedLayer | None:
    hit = _cache.get(name)
    if hit is not None and hit[0] > time.monotonic():
        return hit[1]
    async with AsyncSessionLocal() as session:  # the reference schema has no RLS
        layer = (
            await session.execute(
                select(ReferenceLayer).where(
                    ReferenceLayer.name == name,
                    ReferenceLayer.status == "ready",
                    ReferenceLayer.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
    value = (
        ServedLayer(
            layer.kind,
            layer.s3_key,
            layer.tile_compression or "none",
            layer.tile_type or "mvt",
            int(layer.updated_at.timestamp()),
        )
        if layer
        else None
    )
    _cache[name] = (time.monotonic() + _TTL, value)
    return value
