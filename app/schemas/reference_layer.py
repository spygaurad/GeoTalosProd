from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.services.reference_layer_meta import DefaultStyle, LayerAttribute, LayerDescriptor, LayerStyle
from app.services.reference_layer_service import NAME_RE, RESERVED_NAMES


class _LayerFields(BaseModel):
    name: str = Field(description="URL-safe id: lowercase letters, digits and underscores")
    title: str = Field(min_length=1, max_length=200)
    description: str | None = None
    attribution: str | None = Field(default=None, description="Shown on the map; falls back to the file's metadata")
    license: str | None = None
    source_url: str | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v) or v in RESERVED_NAMES:
            raise ValueError(
                "name must be 2-63 chars of lowercase letters, digits or underscore, "
                f"starting with a letter or digit, and not one of {sorted(RESERVED_NAMES)}"
            )
        return v


class ReferenceUploadInitiate(_LayerFields):
    filename: str
    file_size: int = Field(gt=0)

    @field_validator("filename")
    @classmethod
    def _filename(cls, v: str) -> str:
        if not v.lower().endswith(".pmtiles"):
            raise ValueError("Only .pmtiles files can be uploaded")
        return v


class ReferenceUploadInitiated(BaseModel):
    layer_id: UUID
    upload_id: str
    part_size: int
    total_parts: int


class ReferenceLayerRegister(_LayerFields):
    s3_key: str = Field(description="Key of a .pmtiles object already in the reference-tiles bucket")


class ReferenceLayerUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    attribution: str | None = None
    license: str | None = None
    source_url: str | None = None
    is_active: bool | None = None
    descriptor: LayerDescriptor | None = None
    default_style: DefaultStyle | None = None
    source_key: str | None = Field(default=None, description="Key of a reference source; null unlinks it")


# ── Sources ───────────────────────────────────────────────────────────────────

Commercial = Literal["yes", "no", "unclear"]
Access = Literal["download", "api", "portal", "restricted"]


class SourceLicense(BaseModel):
    attribution: str = Field(min_length=1, description="Exact attribution string to show")
    terms_url: str | None = None
    spdx: str | None = Field(default=None, description="SPDX id when the licence has one, e.g. CC-BY-4.0")

    model_config = {"extra": "allow"}


class SourceFields(BaseModel):
    publisher: str | None = Field(default=None, min_length=1)
    url: str | None = None
    access: Access | None = Field(
        default=None,
        description="download: files can be fetched directly; api: a query API; portal: manual "
        "download from a website; restricted: needs an agreement or account, link to it only",
    )
    version: str | None = None
    fetched: date | None = None
    license: SourceLicense | None = None
    commercial: Commercial | None = Field(default=None, description="May a commercial service redistribute it")
    note: str | None = None
    checksums: dict[str, str] | None = None


class SourceCreate(SourceFields):
    key: str
    publisher: str = Field(min_length=1)
    license: SourceLicense

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("key must be 2-63 chars of lowercase letters, digits or underscore")
        return v


class SourceUpdate(SourceFields):
    pass


class SourceRead(BaseModel):
    id: UUID
    key: str
    publisher: str
    url: str | None
    access: str
    version: str | None
    fetched: date | None
    license: dict
    commercial: str
    note: str | None
    checksums: dict | None = None

    model_config = {"from_attributes": True}


class SourceSummary(BaseModel):
    """What every map shows about where a layer came from."""

    key: str
    publisher: str
    url: str | None
    access: str
    version: str | None
    license: dict
    commercial: str

    model_config = {"from_attributes": True}


# ── Layers ────────────────────────────────────────────────────────────────────

class ReferenceLayerRead(BaseModel):
    """A published layer as the map needs it: how to draw it and what its attributes are."""

    id: UUID
    name: str
    title: str
    description: str | None
    attribution: str | None
    license: str | None
    source_url: str | None
    kind: str = Field(description="pmtiles (file in object storage) or postgis (live from the database)")
    format: str = Field(description="Tile format: mvt for vector tiles, png/jpeg/webp/avif for raster")
    geometry_type: str | None = Field(description="Point, LineString, Polygon or Mixed (vector only)")
    minzoom: int
    maxzoom: int
    bounds: list[float] | None
    vector_layers: list[dict] | None = Field(
        description="Layer ids inside the tiles and each one's attribute fields {name: type}"
    )
    tile_url: str = Field(description="API-relative template with {z}/{x}/{y}")
    # From the descriptor
    geometry: str | None = Field(default=None, description="point, line or polygon")
    attributes: list[LayerAttribute] = []
    default_weight: str | None = None
    count_max: int | None = None
    style: DefaultStyle | None = Field(default=None, description="Default map style; overrides win over it")
    density_tile_url: str | None = Field(default=None, description="Heatmap point tiles, when the layer has them")
    source: SourceSummary | None = None


class ReferenceLayerAdminRead(BaseModel):
    id: UUID
    name: str
    title: str
    description: str | None
    attribution: str | None
    license: str | None
    source_url: str | None
    kind: str
    format: str | None = Field(default=None, validation_alias="tile_type")
    geometry_type: str | None = None
    s3_key: str | None
    size_bytes: int | None
    status: str
    is_active: bool
    error: str | None
    min_zoom: int | None
    max_zoom: int | None
    bounds: list[float] | None
    descriptor: dict = {}
    default_style: dict = {}
    source_id: UUID | None = None
    density_of: UUID | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True, "populate_by_name": True}


# ── Project links ─────────────────────────────────────────────────────────────

class ProjectLayerUpsert(BaseModel):
    style_override: LayerStyle | None = Field(
        default=None, description="Only the fields to override; omitted keeps the current override"
    )
    filter: dict | None = Field(
        default=None, description="Attribute filter applied in the browser, e.g. {\"pais\": [\"Peru\"]}"
    )


class ProjectLayerRead(BaseModel):
    project_id: UUID
    reference_layer_id: UUID
    name: str
    style_override: dict
    filter: dict | None
    added_at: datetime
    updated_at: datetime


class CatalogSeedReport(BaseModel):
    sources: list[str] = Field(description="Source keys created or updated")
    layers: list[str] = Field(description="Layers created or updated")
    missing_files: list[str] = Field(description="PMTiles files the manifest names that are not in the bucket")
