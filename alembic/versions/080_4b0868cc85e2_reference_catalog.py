"""Reference catalog: sources, descriptors and default styles in the registry, project links.

Everything that described a public layer in code (the layer list, attribute descriptors,
default styles, heatmap tilesets, source and licence) becomes data:

* reference.sources: where a layer's data came from, its licence and whether it may be
  used commercially. Global like the rest of the reference schema (no RLS); only the
  platform organization writes it.
* reference.layers gains source_id, descriptor (geometry, attributes, heatmap weights),
  default_style, and density_of: a heatmap point tileset is its own row pointing at the
  layer it draws, and is never listed on its own.
* project_layers: a project's link to a public layer with its own style override and
  filter. Projects restyle a layer without touching the global row or its tiles
  (style precedence: map_layers.style_override, then project_layers.style_override,
  then reference.layers.default_style).

The per-organization styles of public layers in reference_layer_styles are retired
(styling is per project now); the table keeps the styles of org uploads ("upload:<name>").

Revision ID: 4b0868cc85e2
Revises: 8b2d4f6a1c93
Create Date: 2026-12-12
"""
from alembic import op

revision = "4b0868cc85e2"
down_revision = "8b2d4f6a1c93"
branch_labels = None
depends_on = None

_ORG = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"
_IN_ORG = f"project_id IN (SELECT id FROM projects WHERE organization_id = {_ORG})"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE reference.sources (
            id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            key         text NOT NULL UNIQUE CHECK (key ~ '^[a-z0-9][a-z0-9_]{1,62}$'),
            publisher   text NOT NULL,
            url         text,
            access      text NOT NULL DEFAULT 'download'
                        CHECK (access IN ('download', 'api', 'portal', 'restricted')),
            version     text,
            fetched     date,
            license     jsonb NOT NULL DEFAULT '{}'::jsonb,
            commercial  text NOT NULL DEFAULT 'unclear' CHECK (commercial IN ('yes', 'no', 'unclear')),
            note        text,
            checksums   jsonb,
            created_at  timestamptz NOT NULL DEFAULT now(),
            updated_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "ALTER TABLE reference.layers "
        "ADD COLUMN source_id uuid REFERENCES reference.sources(id) ON DELETE SET NULL, "
        "ADD COLUMN descriptor jsonb NOT NULL DEFAULT '{}'::jsonb, "
        "ADD COLUMN default_style jsonb NOT NULL DEFAULT '{}'::jsonb, "
        "ADD COLUMN density_of uuid REFERENCES reference.layers(id) ON DELETE CASCADE"
    )
    op.execute("CREATE INDEX idx_reference_layers_density_of ON reference.layers (density_of)")

    op.execute(
        """
        CREATE TABLE project_layers (
            project_id          uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            reference_layer_id  uuid NOT NULL REFERENCES reference.layers(id) ON DELETE CASCADE,
            style_override      jsonb NOT NULL DEFAULT '{}'::jsonb,
            filter              jsonb,
            added_by            uuid REFERENCES users(id) ON DELETE SET NULL,
            added_at            timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (project_id, reference_layer_id)
        )
        """
    )
    op.execute("CREATE INDEX idx_project_layers_layer ON project_layers (reference_layer_id)")
    op.execute("ALTER TABLE project_layers ENABLE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY project_layers_select ON project_layers FOR SELECT TO app_user USING ({_IN_ORG})")
    op.execute(f"CREATE POLICY project_layers_insert ON project_layers FOR INSERT TO app_user WITH CHECK ({_IN_ORG})")
    op.execute(
        f"CREATE POLICY project_layers_update ON project_layers FOR UPDATE TO app_user "
        f"USING ({_IN_ORG}) WITH CHECK ({_IN_ORG})"
    )
    op.execute(f"CREATE POLICY project_layers_delete ON project_layers FOR DELETE TO app_user USING ({_IN_ORG})")

    op.execute("DELETE FROM reference_layer_styles WHERE layer NOT LIKE 'upload:%'")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS project_layers")
    op.execute("DROP INDEX IF EXISTS reference.idx_reference_layers_density_of")
    op.execute(
        "ALTER TABLE reference.layers DROP COLUMN IF EXISTS density_of, DROP COLUMN IF EXISTS default_style, "
        "DROP COLUMN IF EXISTS descriptor, DROP COLUMN IF EXISTS source_id"
    )
    op.execute("DROP TABLE IF EXISTS reference.sources")
