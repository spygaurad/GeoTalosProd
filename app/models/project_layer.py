import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ProjectLayer(Base):
    """A project's link to a public reference layer, with the project's own style and filter.

    The global layer and its tiles are never changed; styling and filtering happen in the
    browser. Style precedence: map_layers.style_override, then this row's style_override,
    then reference.layers.default_style.
    """

    __tablename__ = "project_layers"

    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    reference_layer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("reference.layers.id", ondelete="CASCADE"), primary_key=True
    )
    style_override: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    filter: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    added_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
