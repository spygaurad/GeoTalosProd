from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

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
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True, "populate_by_name": True}
