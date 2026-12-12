"""Public reference-layer routes: registry listing, Martin allowlist, bounds, auth and headers.

Martin and the registry are mocked; only registered layers that are Martin functions in
the reference schema may reach Martin.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from app.middleware import clerk_auth
from app.models.reference_layer import ReferenceLayer, ReferenceSource
from app.services import reference_catalog as catalog
from app.services import reference_layer_service as svc

_RAMSAR = svc.ServedLayer("postgis", None, "none", "mvt")


def _rows(monkeypatch, rows):
    """The registry query returns ``rows``: (layer, heatmap tileset, source) triples."""
    monkeypatch.setattr(catalog, "listed_layers", AsyncMock(return_value=rows))


def _layer(**kw) -> ReferenceLayer:
    base = dict(
        id=uuid4(), name="ramsar", title="Ramsar Sites", description="Wetlands", attribution="RSIS (CC BY 4.0)",
        license="CC BY 4.0", source_url="https://rsis.ramsar.org", kind="postgis", s3_key=None,
        status="ready", is_active=True, min_zoom=0, max_zoom=14, bounds=None, tile_type="mvt",
        geometry_type="Polygon", vector_layers=[{"id": "ramsar", "fields": {"iso3": "String"}}],
        updated_at=datetime(2026, 11, 2, tzinfo=timezone.utc),
    )
    base.update(kw)
    return ReferenceLayer(**base)


@pytest.fixture()
def martin(client, monkeypatch):
    """Ramsar is the one registered Martin layer; Martin returns tile bytes for any tile URL."""

    async def served(name):
        return _RAMSAR if name == "ramsar" else None

    monkeypatch.setattr(svc, "served_layer", AsyncMock(side_effect=served))
    mock = AsyncMock(
        return_value=httpx.Response(200, content=b"mvt-bytes", headers={"content-type": "application/x-protobuf"})
    )
    monkeypatch.setattr(client.app.state.martin_client, "get", mock)
    return mock


def test_allowed_layer_tile(client, martin):
    response = client.get("/api/v1/reference-layers/ramsar/tiles/8/139/64.pbf")

    assert response.status_code == 200, response.text
    assert response.content == b"mvt-bytes"
    assert response.headers["content-type"] == "application/x-protobuf"
    assert response.headers["cache-control"] == "public, max-age=86400"
    martin.assert_awaited_once_with("/ramsar/8/139/64?v=0")


@pytest.mark.parametrize("name", ["unknown", "annotation_set_mvt", "datasets", "feature_layers"])
def test_non_registered_names_never_reach_martin(client, martin, name):
    response = client.get(f"/api/v1/reference-layers/{name}/tiles/8/139/64.pbf")

    assert response.status_code == 404
    martin.assert_not_called()


def test_postgis_layer_outside_the_martin_allowlist_never_reaches_martin(client, monkeypatch):
    # A registry row can name any source; only reference-schema functions reach Martin.
    monkeypatch.setattr(svc, "served_layer", AsyncMock(return_value=svc.ServedLayer("postgis", None, "none")))
    martin = AsyncMock()
    monkeypatch.setattr(client.app.state.martin_client, "get", martin)

    response = client.get("/api/v1/reference-layers/annotation_set_mvt/tiles/8/139/64.pbf")

    assert response.status_code == 404
    martin.assert_not_called()


@pytest.mark.parametrize("z,x,y", [(8, 256, 0), (8, 0, 256), (23, 0, 0), (-1, 0, 0)])
def test_out_of_bounds_tiles_never_reach_martin(client, martin, z, x, y):
    response = client.get(f"/api/v1/reference-layers/ramsar/tiles/{z}/{x}/{y}.pbf")

    assert response.status_code == 422
    martin.assert_not_called()


def test_empty_tile_is_204(client, martin):
    martin.return_value = httpx.Response(204)

    response = client.get("/api/v1/reference-layers/ramsar/tiles/8/0/0.pbf")

    assert response.status_code == 204
    assert response.content == b""


def test_tile_without_token_is_rejected(client, martin, monkeypatch):
    monkeypatch.setattr(clerk_auth.settings, "ENVIRONMENT", "production")

    response = client.get("/api/v1/reference-layers/ramsar/tiles/8/139/64.pbf")

    assert response.status_code == 401
    martin.assert_not_called()


def test_list_describes_each_layer_for_the_map(client, monkeypatch):
    raster = _layer(
        name="landcover", title="Land cover", kind="pmtiles", s3_key="x/landcover.pmtiles", tile_type="png",
        geometry_type=None, vector_layers=None, min_zoom=2, max_zoom=9, bounds=[-80.0, -20.0, -60.0, 5.0],
    )
    _rows(monkeypatch, [(_layer(), None, None), (raster, None, None)])

    response = client.get("/api/v1/reference-layers")

    assert response.status_code == 200, response.text
    ramsar, cover = response.json()["items"]
    assert ramsar["name"] == "ramsar" and ramsar["kind"] == "postgis" and ramsar["format"] == "mvt"
    assert ramsar["geometry_type"] == "Polygon"
    assert ramsar["license"] == "CC BY 4.0" and ramsar["source_url"] == "https://rsis.ramsar.org"
    assert ramsar["vector_layers"] == [{"id": "ramsar", "fields": {"iso3": "String"}}]
    assert ramsar["tile_url"].startswith("/api/v1/reference-layers/ramsar/tiles/{z}/{x}/{y}.pbf?v=")
    assert cover["format"] == "png" and cover["kind"] == "pmtiles" and cover["vector_layers"] is None
    assert (cover["minzoom"], cover["maxzoom"], cover["bounds"]) == (2, 9, [-80.0, -20.0, -60.0, 5.0])
    assert cover["tile_url"].startswith("/api/v1/reference-layers/landcover/tiles/{z}/{x}/{y}.pbf?v=")
    assert cover["id"]
    assert ramsar["style"] is None and ramsar["attributes"] == [] and ramsar["source"] is None


def test_list_carries_descriptor_style_heatmap_and_source(client, monkeypatch):
    mining = _layer(
        name="raisg_mining", title="Mining", kind="pmtiles", s3_key="raisg_mining.pmtiles",
        descriptor={
            "geometry": "polygon",
            "attributes": [{"name": "area_sig_ha", "label": "Area", "kind": "number", "unit": "ha", "weight": True}],
            "count_max": 500,
        },
        default_style={"colour": "#c2410c", "weight": 1, "fill": True, "fill_opacity": 0.2},
    )
    heat = _layer(name="raisg_mining_density", title="Mining (heatmap)", kind="pmtiles", density_of=mining.id)
    source = ReferenceSource(
        id=uuid4(), key="raisg_mining", publisher="RAISG", url="https://www.raisg.org/en/maps/", access="portal",
        version="snapshot", license={"attribution": "RAISG", "terms_url": "https://www.raisg.org/en/maps/"},
        commercial="unclear",
    )
    _rows(monkeypatch, [(mining, heat, source)])

    item = client.get("/api/v1/reference-layers").json()["items"][0]

    assert item["geometry"] == "polygon" and item["count_max"] == 500
    assert item["attributes"][0]["weight"] is True and item["attributes"][0]["unit"] == "ha"
    assert item["style"]["colour"] == "#c2410c" and item["style"]["fill"] is True
    assert item["density_tile_url"].startswith("/api/v1/reference-layers/raisg_mining_density/tiles/")
    assert item["source"] == {
        "key": "raisg_mining", "publisher": "RAISG", "url": "https://www.raisg.org/en/maps/", "access": "portal",
        "version": "snapshot", "license": {"attribution": "RAISG", "terms_url": "https://www.raisg.org/en/maps/"},
        "commercial": "unclear",
    }


def test_list_is_empty_without_layers(client, monkeypatch):
    _rows(monkeypatch, [])

    response = client.get("/api/v1/reference-layers")

    assert response.status_code == 200
    assert response.json() == {"items": []}


def test_large_martin_tile_is_gzipped_when_accepted(client, martin):
    """httpx unzips Martin's gzip, so the API must zip vector tiles again on the way out."""
    body = b"mvt" * 2000
    martin.return_value = httpx.Response(200, content=body, headers={"content-type": "application/x-protobuf"})

    zipped = client.get("/api/v1/reference-layers/ramsar/tiles/8/139/64.pbf", headers={"Accept-Encoding": "gzip"})
    assert zipped.headers["content-encoding"] == "gzip"
    assert zipped.content == body  # httpx unzips it back
    assert int(zipped.headers["content-length"]) < len(body)

    raw = client.get("/api/v1/reference-layers/ramsar/tiles/8/139/64.pbf", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in raw.headers
    assert raw.content == body


def test_martin_allowlist_is_the_reference_functions_in_its_config():
    assert catalog.martin_reference_functions() == frozenset({"ramsar"})


def test_missing_martin_config_allows_nothing(tmp_path):
    assert catalog.martin_reference_functions(tmp_path / "nope.yaml") == frozenset()


def test_martin_url_carries_the_layer_version(client, monkeypatch):
    # Martin caches by URL; the version makes a reloaded layer's tiles a new cache entry.
    monkeypatch.setattr(
        svc, "served_layer", AsyncMock(return_value=svc.ServedLayer("postgis", None, "none", "mvt", 1793595823))
    )
    martin = AsyncMock(return_value=httpx.Response(200, content=b"x"))
    monkeypatch.setattr(client.app.state.martin_client, "get", martin)

    client.get("/api/v1/reference-layers/ramsar/tiles/3/2/4.pbf")

    martin.assert_awaited_once_with("/ramsar/3/2/4?v=1793595823")
