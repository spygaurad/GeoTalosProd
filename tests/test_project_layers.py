"""Project links to public layers: per-project style overrides and filters, validated
against the layer's descriptor. The global row is never written."""

import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from app.api.deps import get_session
from app.api.v1.endpoints import project_layers as pl
from app.models.project_layer import ProjectLayer
from app.models.reference_layer import ReferenceLayer
from app.services.project_service import ProjectService

_PROJECT = uuid.uuid4()
_MINING = ReferenceLayer(
    id=uuid.uuid4(), name="raisg_mining", title="Mining", kind="pmtiles", status="ready", is_active=True,
    descriptor={
        "geometry": "polygon",
        "attributes": [
            {"name": "nombre", "label": "Name"},
            {"name": "pais", "label": "Country", "kind": "category"},
            {"name": "area_sig_ha", "label": "Area", "kind": "number", "weight": True},
        ],
    },
    default_style={"colour": "#c2410c", "weight": 1},
)


@pytest.fixture()
def layer(client, monkeypatch):
    """The project exists in the caller's org and raisg_mining is published with heatmap tiles."""
    monkeypatch.setattr(ProjectService, "get_project", AsyncMock())
    monkeypatch.setattr(pl, "_published_layer", AsyncMock(return_value=_MINING))
    monkeypatch.setattr(pl, "_has_density", AsyncMock(return_value=True))
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)
    statements = []

    async def session():
        db = MagicMock()

        async def execute(stmt):
            statements.append(stmt)
            if stmt.is_insert:
                db.stored = stmt.compile(dialect=postgresql.dialect()).params
            result = MagicMock()
            stored = getattr(db, "stored", {})
            result.scalar_one.return_value = ProjectLayer(
                project_id=_PROJECT, reference_layer_id=_MINING.id,
                style_override=stored.get("style_override") or {}, filter=stored.get("filter"),
                added_at=now, updated_at=now,
            )
            return result

        db.execute = execute
        db.commit = AsyncMock()
        db.refresh = AsyncMock()
        yield db

    client.app.dependency_overrides[get_session] = session
    return statements


def _put(client, body, name="raisg_mining"):
    return client.put(f"/api/v1/projects/{_PROJECT}/reference-layers/{name}", json=body)


def test_link_with_style_and_filter(client, layer):
    body = {
        "style_override": {"colour": "#112233", "mode": "heatmap", "heatmap": {"weight": "area_sig_ha"}},
        "filter": {"pais": ["Peru", "Brasil"], "area_sig_ha": {"min": 10}},
    }

    response = _put(client, body)

    assert response.status_code == 200, response.text
    out = response.json()
    assert out["name"] == "raisg_mining" and out["reference_layer_id"] == str(_MINING.id)
    assert out["style_override"] == body["style_override"]
    assert out["filter"] == body["filter"]
    insert = layer[0]
    assert insert.table.name == "project_layers"  # only the project's link is written


def test_link_without_a_body_just_adds_the_layer(client, layer):
    response = _put(client, {})

    assert response.status_code == 200, response.text
    assert response.json()["style_override"] == {}


@pytest.mark.parametrize(
    "body",
    [
        {"style_override": {"colour": "red"}},
        {"style_override": {"opacity": 2}},
        {"style_override": {"mode": "hexbin"}},
        {"style_override": {"unknown": 1}},
        {"style_override": {"heatmap": {"weight": "nombre"}}},  # not a weight attribute
        {"filter": {"missing_attribute": ["x"]}},
        {"filter": {"pais": "Peru"}},  # neither a list nor {min, max}
        {"filter": {"area_sig_ha": {"above": 3}}},
    ],
)
def test_bad_style_or_filter_is_refused(client, layer, body):
    assert _put(client, body).status_code == 422
    assert layer == []  # nothing written


def test_heatmap_needs_heatmap_tiles(client, layer, monkeypatch):
    monkeypatch.setattr(pl, "_has_density", AsyncMock(return_value=False))

    response = _put(client, {"style_override": {"mode": "heatmap"}})

    assert response.status_code == 422
    assert "no heatmap tiles" in response.text


def test_unknown_layer_is_404(client, monkeypatch):
    from app.core.exceptions import not_found

    monkeypatch.setattr(ProjectService, "get_project", AsyncMock())
    monkeypatch.setattr(pl, "_published_layer", AsyncMock(side_effect=not_found("Reference layer")))

    assert _put(client, {}, name="nope").status_code == 404


def test_project_of_another_org_is_404(client, monkeypatch):
    from app.core.exceptions import not_found

    monkeypatch.setattr(ProjectService, "get_project", AsyncMock(side_effect=not_found("Project")))

    assert client.get(f"/api/v1/projects/{_PROJECT}/reference-layers").status_code == 404
    assert _put(client, {}).status_code == 404
