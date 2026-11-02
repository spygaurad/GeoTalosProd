"""Registry of uploaded PMTiles reference layers (reference.layers).

One row per uploaded tileset. The file itself lives in the MinIO reference-tiles
bucket under {layer_id}/{filename} and is never overwritten; a new upload is a new
layer. The API reads the file with range requests (app/services/pmtiles_reader.py),
so adding a layer needs no Martin change or restart. Global and read-only for
ordinary users: no RLS, like the rest of the reference schema.

Revision ID: 3f6a9c1d7e52
Revises: e2a9b6d4c1f7
Create Date: 2026-11-02
"""
from alembic import op

revision = "3f6a9c1d7e52"
down_revision = "e2a9b6d4c1f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE reference.layers (
            id                  uuid PRIMARY KEY,
            name                text NOT NULL UNIQUE
                                CHECK (name ~ '^[a-z0-9][a-z0-9_]{1,62}$'),
            title               text NOT NULL,
            description         text,
            attribution         text,
            license             text,
            source_url          text,
            s3_key              text NOT NULL,
            size_bytes          bigint,
            status              text NOT NULL DEFAULT 'uploading'
                                CHECK (status IN ('uploading', 'ready', 'failed')),
            is_active           boolean NOT NULL DEFAULT false,
            upload_id           text,
            error               text,
            min_zoom            integer,
            max_zoom            integer,
            bounds              double precision[],
            center              double precision[],
            tile_type           text,
            tile_compression    text,
            vector_layers       jsonb,
            uploaded_by_user_id uuid REFERENCES public.users(id) ON DELETE SET NULL,
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("GRANT SELECT ON reference.layers TO martin_reader")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS reference.layers")
