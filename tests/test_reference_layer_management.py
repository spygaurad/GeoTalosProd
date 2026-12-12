"""Reference-layer registry routes: admin guard, validation, PMTiles tile route, Ramsar mapping."""

import gzip
from unittest.mock import AsyncMock

import pytest

from app.api.v1.endpoints import reference_layers as rl
from app.config import settings
from app.services import reference_layer_service as svc

_ORG = "00000000-0000-0000-0000-000000000001"  # the conftest org


@pytest.fixture(autouse=True)
def _clean_cache():
    svc.invalidate_cache()
    yield
    svc.invalidate_cache()


@pytest.fixture()
def admin_org(monkeypatch):
    monkeypatch.setattr(settings, "PLATFORM_ORG_ID", _ORG)


def test_tile_for_registered_layer_reads_pmtiles(client, monkeypatch):
    monkeypatch.setattr(svc, "served_layer", AsyncMock(return_value=svc.ServedLayer("pmtiles", "k/a.pmtiles", "gzip", "mvt")))
    stored = gzip.compress(b"mvt-bytes")
    monkeypatch.setattr(svc, "get_tile", lambda key, z, x, y: stored if (key, z, x, y) == ("k/a.pmtiles", 3, 5, 2) else None)

    ok = client.get("/api/v1/reference-layers/cofopri/tiles/3/5/2.pbf")
    assert ok.status_code == 200
    assert ok.headers["content-encoding"] == "gzip"
    assert ok.content == b"mvt-bytes"  # the client undoes the gzip, as a browser does
    assert ok.headers["content-type"] == "application/x-protobuf"
    assert ok.headers["cache-control"] == "public, max-age=86400"

    raw = client.get("/api/v1/reference-layers/cofopri/tiles/3/5/2.pbf", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in raw.headers and raw.content == b"mvt-bytes"  # unzipped for this client

    empty = client.get("/api/v1/reference-layers/cofopri/tiles/3/0/0.pbf")
    assert empty.status_code == 204


def test_tile_for_unknown_or_hidden_layer_is_404(client, monkeypatch):
    monkeypatch.setattr(svc, "served_layer", AsyncMock(return_value=None))
    assert client.get("/api/v1/reference-layers/nope/tiles/0/0/0.pbf").status_code == 404


def test_tile_out_of_bounds_for_registered_layer(client, monkeypatch):
    monkeypatch.setattr(svc, "served_layer", AsyncMock(return_value=svc.ServedLayer("pmtiles", "k", "gzip", "mvt")))
    assert client.get("/api/v1/reference-layers/cofopri/tiles/2/4/0.pbf").status_code == 422


def test_storage_failure_is_a_502(client, monkeypatch):
    from botocore.exceptions import ClientError

    def boom(*a):
        raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "x"}}, "GetObject")

    monkeypatch.setattr(svc, "served_layer", AsyncMock(return_value=svc.ServedLayer("pmtiles", "k", "gzip", "mvt")))
    monkeypatch.setattr(svc, "get_tile", boom)
    assert client.get("/api/v1/reference-layers/cofopri/tiles/0/0/0.pbf").status_code == 502


def test_management_is_forbidden_when_no_platform_org_configured(client, monkeypatch):
    monkeypatch.setattr(settings, "PLATFORM_ORG_ID", "")
    monkeypatch.setattr(settings, "REFERENCE_LAYERS_ADMIN_ORG_ID", "")
    monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
    r = client.post("/api/v1/reference-layers/register", json={"name": "abc", "title": "t", "s3_key": "k"})
    assert r.status_code == 403


_OTHER = "11111111-1111-1111-1111-111111111111"


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("get", "/api/v1/reference-layers/admin", None),
        ("post", "/api/v1/reference-layers/register", {"name": "abc", "title": "t", "s3_key": "k"}),
        ("post", "/api/v1/reference-layers/uploads", {"name": "abc", "title": "t", "filename": "a.pmtiles", "file_size": 1}),
        ("patch", "/api/v1/reference-layers/ramsar", {"title": "x"}),
        ("put", "/api/v1/reference-layers/ramsar/data", None),
        ("post", "/api/v1/reference-layers/admin/seed", None),
        ("post", "/api/v1/reference-layers/admin/sources",
         {"key": "abc", "publisher": "P", "license": {"attribution": "A"}}),
        ("patch", "/api/v1/reference-layers/admin/sources/abc", {"note": "x"}),
    ],
)
def test_every_catalog_write_is_forbidden_for_other_orgs(client, monkeypatch, method, path, body):
    monkeypatch.setattr(settings, "PLATFORM_ORG_ID", _OTHER)
    kwargs = {"json": body} if body is not None else {}
    assert getattr(client, method)(path, **kwargs).status_code == 403


def test_old_admin_org_setting_still_works(client, monkeypatch):
    monkeypatch.setattr(settings, "PLATFORM_ORG_ID", "")
    monkeypatch.setattr(settings, "REFERENCE_LAYERS_ADMIN_ORG_ID", _OTHER)
    assert client.get("/api/v1/reference-layers/admin").status_code == 403


@pytest.mark.parametrize("name", ["Bad Name", "a", "ramsar", "uploads", "x" * 64, "-lead"])
def test_upload_rejects_bad_names(client, admin_org, name):
    r = client.post(
        "/api/v1/reference-layers/uploads",
        json={"name": name, "title": "t", "filename": "a.pmtiles", "file_size": 10},
    )
    assert r.status_code == 422


def test_upload_rejects_non_pmtiles_filename(client, admin_org):
    r = client.post(
        "/api/v1/reference-layers/uploads",
        json={"name": "abc", "title": "t", "filename": "a.mbtiles", "file_size": 10},
    )
    assert r.status_code == 422


def test_upload_rejects_oversized_file(client, admin_org, monkeypatch):
    monkeypatch.setattr(settings, "REFERENCE_LAYER_MAX_BYTES", 100)
    r = client.post(
        "/api/v1/reference-layers/uploads",
        json={"name": "abc", "title": "t", "filename": "a.pmtiles", "file_size": 101},
    )
    assert r.status_code == 400


def test_register_rejects_a_missing_object(client, admin_org, monkeypatch):
    from botocore.exceptions import ClientError

    def missing(key):
        raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "x"}}, "GetObject")

    monkeypatch.setattr(svc, "inspect", missing)
    r = client.post("/api/v1/reference-layers/register", json={"name": "abc", "title": "t", "s3_key": "nope.pmtiles"})
    assert r.status_code == 400


def test_register_rejects_a_non_pmtiles_object(client, admin_org, monkeypatch):
    from app.services import pmtiles_reader as pm

    def bad(key):
        raise pm.PMTilesError("Not a PMTiles file")

    monkeypatch.setattr(svc, "inspect", bad)
    r = client.post("/api/v1/reference-layers/register", json={"name": "abc", "title": "t", "s3_key": "x.pmtiles"})
    assert r.status_code == 400
    assert "PMTiles" in r.json()["detail"]


def test_inspect_accepts_mvt_and_rejects_unknown_tile_type(monkeypatch):
    from app.services import pmtiles_reader as pm
    from tests.pmtiles_builder import build_pmtiles

    def serve(blob):
        monkeypatch.setattr(svc, "_range_getter", lambda key: (lambda off, ln: blob[off : off + ln]))
        monkeypatch.setattr(svc, "object_size", lambda key: len(blob))

    serve(build_pmtiles({(0, 0, 0): b"a", (2, 1, 1): b"b"}, metadata={"name": "N", "attribution": "A", "vector_layers": [{"id": "l"}]}))
    info = svc.inspect("good.pmtiles")
    assert (info.min_zoom, info.max_zoom, info.tile_compression, info.attribution) == (0, 2, "gzip", "A")
    assert info.bounds == [-180.0, -85.0, 180.0, 85.0]

    serve(build_pmtiles({(0, 0, 0): b"a"}, tile_type=0))
    with pytest.raises(pm.PMTilesError):
        svc.inspect("unknown.pmtiles")


def test_ramsar_row_maps_shapefile_and_wfs_names():
    poly = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}
    short = rl.ramsar_row({"geometry": poly, "properties": {"ramsarid": "7", "officialna": "A", "iso3": "PER", "country_en": "Peru", "area_off": "12.5"}})
    assert short["ramsarid"] == 7 and short["officialna"] == "A" and short["area_off"] == 12.5
    full = rl.ramsar_row({"geometry": poly, "properties": {"RAMSAR_ID": 8, "OfficialName": "B", "Country": "Nepal"}})
    assert full["ramsarid"] == 8 and full["officialna"] == "B" and full["country_en"] == "Nepal"


def test_ramsar_row_skips_non_polygons():
    assert rl.ramsar_row({"geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": {}}) is None
    assert rl.ramsar_row({"geometry": None, "properties": {}}) is None


def test_raster_tile_is_served_with_its_image_type_and_no_content_encoding(client, monkeypatch):
    monkeypatch.setattr(
        svc, "served_layer", AsyncMock(return_value=svc.ServedLayer("pmtiles", "k/c.pmtiles", "none", "png"))
    )
    monkeypatch.setattr(svc, "get_tile", lambda key, z, x, y: b"\x89PNG-bytes")

    r = client.get("/api/v1/reference-layers/landcover/tiles/1/0/0.pbf")

    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert "content-encoding" not in r.headers
    assert r.content == b"\x89PNG-bytes"


def test_inspect_reports_geometry_type_and_raster_format(monkeypatch):
    from tests.pmtiles_builder import build_pmtiles

    def serve(blob):
        monkeypatch.setattr(svc, "_range_getter", lambda key: (lambda off, ln: blob[off : off + ln]))
        monkeypatch.setattr(svc, "object_size", lambda key: len(blob))

    meta = {"vector_layers": [{"id": "a", "fields": {"n": "String"}}], "tilestats": {"layers": [{"geometry": "MultiPolygon"}]}}
    serve(build_pmtiles({(0, 0, 0): b"a"}, metadata=meta))
    assert svc.inspect("v.pmtiles").geometry_type == "Polygon"

    mixed = {"tilestats": {"layers": [{"geometry": "Point"}, {"geometry": "LineString"}]}}
    serve(build_pmtiles({(0, 0, 0): b"a"}, metadata=mixed))
    assert svc.inspect("m.pmtiles").geometry_type == "Mixed"

    serve(build_pmtiles({(0, 0, 0): b"png"}, tile_type=2, tile_compression=1))
    raster = svc.inspect("r.pmtiles")
    assert (raster.tile_type, raster.tile_compression, raster.geometry_type, raster.vector_layers) == ("png", "none", None, None)
