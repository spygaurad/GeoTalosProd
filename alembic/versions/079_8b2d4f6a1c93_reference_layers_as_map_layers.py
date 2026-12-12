"""Reference layers as map layers: registry metadata, Ramsar row, map_layers link.

reference.layers gains what the map panels need (kind, geometry type, field schema is
already in vector_layers) and Ramsar becomes a registry row served live by Martin
(kind 'postgis'), so every reference layer has an id and is listed the same way.

map_layers gets reference_layer_id and the source_type 'reference_layer', so a
reference layer is saved with the map and restored like an annotation set.

The ck_map_layers_source constraint differs between databases (some carry extra
source types from other branches), so it is extended in place: the existing
expression is read, one OR branch is appended, and the original is kept in the
constraint's comment for the downgrade.

Revision ID: 8b2d4f6a1c93
Revises: 3f6a9c1d7e52
Create Date: 2026-11-02
"""
import re

import sqlalchemy as sa
from alembic import op

revision = "8b2d4f6a1c93"
down_revision = "3f6a9c1d7e52"
branch_labels = None
depends_on = None

_CONSTRAINT = "ck_map_layers_source"
_BRANCH = "((source_type)::text = 'reference_layer'::text AND reference_layer_id IS NOT NULL)"

_RAMSAR_FIELDS = (
    '{"ramsarid": "Number", "officialna": "String", "iso3": "String", '
    '"country_en": "String", "area_off": "Number"}'
)
_RAMSAR_ATTRIBUTION = (
    '<a href="https://rsis.ramsar.org">Ramsar Sites © Convention on Wetlands, RSIS</a> '
    '(<a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>), modified'
)


def _constraint_expr(conn) -> str | None:
    row = conn.execute(
        sa.text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = :name AND conrelid = 'public.map_layers'::regclass"
        ),
        {"name": _CONSTRAINT},
    ).fetchone()
    if row is None:
        return None
    return re.sub(r"^CHECK\s*", "", row[0])  # "(expr)"


def upgrade() -> None:
    # ── registry ──────────────────────────────────────────────────────────────
    op.execute("ALTER TABLE reference.layers ADD COLUMN kind text NOT NULL DEFAULT 'pmtiles'")
    op.execute(
        "ALTER TABLE reference.layers ADD CONSTRAINT ck_reference_layers_kind "
        "CHECK (kind IN ('pmtiles', 'postgis'))"
    )
    op.execute("ALTER TABLE reference.layers ADD COLUMN geometry_type text")
    op.execute("ALTER TABLE reference.layers ALTER COLUMN s3_key DROP NOT NULL")
    op.execute(
        "ALTER TABLE reference.layers ADD CONSTRAINT ck_reference_layers_pmtiles_key "
        "CHECK (kind <> 'pmtiles' OR s3_key IS NOT NULL)"
    )
    op.execute(
        f"""
        INSERT INTO reference.layers
            (id, name, title, description, attribution, license, source_url, kind, s3_key,
             status, is_active, min_zoom, max_zoom, tile_type, tile_compression,
             geometry_type, vector_layers)
        VALUES
            (gen_random_uuid(), 'ramsar', 'Ramsar Sites',
             'Wetlands of International Importance, published boundaries',
             '{_RAMSAR_ATTRIBUTION}', 'CC BY 4.0', 'https://rsis.ramsar.org', 'postgis', NULL,
             'ready', true, 0, 14, 'mvt', 'none', 'Polygon',
             '[{{"id": "ramsar", "fields": {_RAMSAR_FIELDS}}}]'::jsonb)
        ON CONFLICT (name) DO NOTHING
        """
    )

    # ── map_layers link ───────────────────────────────────────────────────────
    op.execute(
        "ALTER TABLE public.map_layers ADD COLUMN reference_layer_id uuid "
        "REFERENCES reference.layers(id) ON DELETE CASCADE"
    )
    op.execute("CREATE INDEX idx_map_layers_reference_layer ON public.map_layers (reference_layer_id)")
    op.execute(
        "CREATE UNIQUE INDEX uq_map_layers_reference_layer ON public.map_layers (map_id, reference_layer_id) "
        "WHERE source_type = 'reference_layer'"
    )
    conn = op.get_bind()
    expr = _constraint_expr(conn)
    if expr is not None:
        original = expr.replace("'", "''")
        op.execute(f"ALTER TABLE public.map_layers DROP CONSTRAINT {_CONSTRAINT}")
        op.execute(
            f"ALTER TABLE public.map_layers ADD CONSTRAINT {_CONSTRAINT} CHECK ({expr} OR {_BRANCH})"
        )
        op.execute(f"COMMENT ON CONSTRAINT {_CONSTRAINT} ON public.map_layers IS '{original}'")


def downgrade() -> None:
    conn = op.get_bind()
    op.execute("DELETE FROM public.map_layers WHERE source_type = 'reference_layer'")
    row = conn.execute(
        sa.text(
            "SELECT obj_description(oid, 'pg_constraint') FROM pg_constraint "
            "WHERE conname = :name AND conrelid = 'public.map_layers'::regclass"
        ),
        {"name": _CONSTRAINT},
    ).fetchone()
    original = row[0] if row else None
    op.execute(f"ALTER TABLE public.map_layers DROP CONSTRAINT IF EXISTS {_CONSTRAINT}")
    op.execute("DROP INDEX IF EXISTS public.uq_map_layers_reference_layer")
    op.execute("DROP INDEX IF EXISTS public.idx_map_layers_reference_layer")
    op.execute("ALTER TABLE public.map_layers DROP COLUMN IF EXISTS reference_layer_id")
    if original:
        op.execute(f"ALTER TABLE public.map_layers ADD CONSTRAINT {_CONSTRAINT} CHECK ({original})")

    op.execute("DELETE FROM reference.layers WHERE kind = 'postgis'")
    op.execute("ALTER TABLE reference.layers DROP CONSTRAINT IF EXISTS ck_reference_layers_pmtiles_key")
    op.execute("ALTER TABLE reference.layers ALTER COLUMN s3_key SET NOT NULL")
    op.execute("ALTER TABLE reference.layers DROP COLUMN IF EXISTS geometry_type")
    op.execute("ALTER TABLE reference.layers DROP CONSTRAINT IF EXISTS ck_reference_layers_kind")
    op.execute("ALTER TABLE reference.layers DROP COLUMN IF EXISTS kind")
