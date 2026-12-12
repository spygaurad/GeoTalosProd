import uuid
from datetime import datetime

from datetime import date

from sqlalchemy import BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import ARRAY, DOUBLE_PRECISION, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ReferenceSource(Base):
    """Where public data came from, its licence and whether it may be used commercially."""

    __tablename__ = "sources"
    __table_args__ = {"schema": "reference"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    key: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    publisher: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # download | api | portal | restricted (restricted: link to the source only)
    access: Mapped[str] = mapped_column(String, nullable=False, server_default="download")
    version: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched: Mapped[date | None] = mapped_column(Date, nullable=True)
    # {attribution, terms_url, spdx?}
    license: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    commercial: Mapped[str] = mapped_column(String, nullable=False, server_default="unclear")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    checksums: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ReferenceLayer(Base):
    """A public layer (global, no RLS): a PMTiles tileset in the reference-tiles bucket or a
    PostGIS layer served live by Martin."""

    __tablename__ = "layers"
    __table_args__ = {"schema": "reference"}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    attribution: Mapped[str | None] = mapped_column(Text, nullable=True)
    license: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # pmtiles: object in the reference-tiles bucket. postgis: served live by Martin, no file.
    kind: Mapped[str] = mapped_column(String, nullable=False, server_default="pmtiles")
    s3_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False, server_default="uploading")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    upload_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    min_zoom: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_zoom: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bounds: Mapped[list[float] | None] = mapped_column(ARRAY(DOUBLE_PRECISION), nullable=True)
    center: Mapped[list[float] | None] = mapped_column(ARRAY(DOUBLE_PRECISION), nullable=True)
    # mvt | png | jpeg | webp | avif
    tile_type: Mapped[str | None] = mapped_column(String, nullable=True)
    # Point | LineString | Polygon | Mixed, from the tileset metadata (vector only)
    geometry_type: Mapped[str | None] = mapped_column(String, nullable=True)
    tile_compression: Mapped[str | None] = mapped_column(String, nullable=True)
    vector_layers: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reference.sources.id", ondelete="SET NULL"), nullable=True
    )
    # What the UI shows about the features: geometry, attributes, heatmap weights.
    descriptor: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    default_style: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    # Set on a heatmap point tileset: the layer it draws. Such rows are never listed.
    density_of: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reference.layers.id", ondelete="CASCADE"), nullable=True
    )
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
