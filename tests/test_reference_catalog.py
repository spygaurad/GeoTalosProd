"""The catalog seed manifest and its loading into the registry.

The registry session is faked: rows are kept in dicts keyed by layer name / source key,
which is all seed_from_manifest looks them up by.
"""

import copy
import uuid
from unittest.mock import MagicMock

import pytest
import yaml

from app.models.reference_layer import ReferenceLayer, ReferenceSource
from app.services import reference_catalog as catalog
from app.services import reference_layer_service as svc

MANIFEST = catalog.load_manifest()


class FakeDB:
    def __init__(self, layers=()):
        self.rows = {ReferenceLayer: {l.name: l for l in layers}, ReferenceSource: {}}

    async def execute(self, stmt):
        entity = stmt.column_descriptions[0]["entity"]
        result = MagicMock()
        result.scalar_one_or_none.return_value = self.rows[entity].get(stmt.whereclause.right.value)
        return result

    def add(self, obj):
        self.rows[type(obj)][obj.name if isinstance(obj, ReferenceLayer) else obj.key] = obj

    async def flush(self):
        for table in self.rows.values():
            for obj in table.values():
                if obj.id is None:
                    obj.id = uuid.uuid4()


def _inspection(key):
    return svc.Inspection(
        size_bytes=10, min_zoom=0, max_zoom=12, bounds=[-80, -20, -40, 10], center=[-60, -5, 4],
        tile_type="mvt", tile_compression="gzip", vector_layers=[{"id": key}], geometry_type="Polygon",
        name=None, description=None, attribution=None,
    )


def _ramsar():
    return ReferenceLayer(id=uuid.uuid4(), name="ramsar", title="Ramsar Sites", kind="postgis", status="ready",
                          is_active=True)


# --- the manifest itself --------------------------------------------------------


def test_every_layer_has_a_complete_manifest_entry():
    for name, layer in MANIFEST["layers"].items():
        assert set(layer) == {"source", "descriptor", "style", "build"}, name
        source = layer["source"]
        for key in ("publisher", "url", "version", "fetched", "license", "commercial", "sha256"):
            assert source[key], f"{name}: {key}"
        assert source["commercial"] in ("yes", "no", "unclear"), name
        assert source["license"]["attribution"] and source["license"]["terms_url"], name
        assert all(len(h) == 64 for h in source["sha256"].values()), name


@pytest.mark.parametrize("name", sorted(MANIFEST["layers"]))
def test_every_descriptor_and_style_is_valid(name):
    descriptor, style = catalog._validated(name, MANIFEST["layers"][name])
    assert style["colour"].startswith("#")
    assert "density" not in descriptor  # a heatmap tileset is its own registry row


def test_postgis_layers_in_the_manifest_are_martin_reference_functions():
    postgis = {n for n, l in MANIFEST["layers"].items() if l["build"].get("serve") == "postgis"}
    assert postgis <= catalog.martin_reference_functions()


def test_source_inventory_records_are_complete():
    inventory = catalog.MANIFEST.with_name("source_inventory.yaml")
    candidates = yaml.safe_load(inventory.read_text(encoding="utf-8"))["candidates"]

    assert 20 <= len(candidates) <= 30
    for name, entry in candidates.items():
        source = entry["source"]
        assert source["commercial"] in ("yes", "no", "unclear"), name
        assert source["url"].startswith("https://"), name
        assert source["license"]["terms_url"].startswith("https://"), name


# --- seeding --------------------------------------------------------------------


async def test_seed_registers_every_built_layer_with_its_catalog_fields():
    db = FakeDB([_ramsar()])

    report = await catalog.seed_from_manifest(db, MANIFEST, inspect=_inspection)

    layers = db.rows[ReferenceLayer]
    assert report.missing_files == []
    assert set(report.sources) == set(MANIFEST["layers"])
    assert set(report.layers) == set(layers)
    mining, heat = layers["raisg_mining"], layers["raisg_mining_density"]
    assert mining.kind == "pmtiles" and mining.s3_key == "raisg_mining.pmtiles" and mining.status == "ready"
    assert mining.default_style["colour"] == "#c2410c"
    assert {"name": "area_sig_ha", "label": "Area", "kind": "number", "unit": "ha", "weight": True} in mining.descriptor["attributes"]
    assert heat.density_of == mining.id and heat.s3_key == "raisg_mining_density.pmtiles"
    source = db.rows[ReferenceSource]["raisg_mining"]
    assert mining.source_id == source.id and source.commercial == "unclear" and source.access == "portal"
    assert mining.attribution == source.license["attribution"]
    # The PostGIS layer keeps its row and gains the catalog fields.
    ramsar = layers["ramsar"]
    assert ramsar.kind == "postgis" and ramsar.s3_key is None
    assert ramsar.default_style["colour"] == "#1d4ed8" and ramsar.source_id == db.rows[ReferenceSource]["ramsar"].id
    assert db.rows[ReferenceSource]["gadm"].commercial == "no"


async def test_files_not_in_the_bucket_are_reported_not_created():
    from botocore.exceptions import ClientError

    def inspect(key):
        if key.startswith("gadm"):
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        return _inspection(key)

    db = FakeDB([_ramsar()])
    report = await catalog.seed_from_manifest(db, MANIFEST, inspect=inspect)

    assert report.missing_files == ["gadm.pmtiles"]
    assert "gadm" not in db.rows[ReferenceLayer] and "gadm" not in report.layers


async def test_rerun_keeps_the_file_and_visibility_but_updates_the_style():
    db = FakeDB([_ramsar()])
    await catalog.seed_from_manifest(db, MANIFEST, inspect=_inspection)
    mining = db.rows[ReferenceLayer]["raisg_mining"]
    mining.is_active = False  # hidden by an admin
    changed = copy.deepcopy(MANIFEST)
    changed["layers"]["raisg_mining"]["style"]["colour"] = "#000000"

    def never(key):
        raise AssertionError("existing layers are not re-inspected")

    await catalog.seed_from_manifest(db, changed, inspect=never)

    assert db.rows[ReferenceLayer]["raisg_mining"] is mining
    assert mining.is_active is False and mining.s3_key == "raisg_mining.pmtiles"
    assert mining.default_style["colour"] == "#000000"


async def test_postgis_layer_without_a_row_is_reported():
    report = await catalog.seed_from_manifest(FakeDB(), MANIFEST, inspect=_inspection)

    assert "ramsar" not in report.layers
    assert any(m.startswith("ramsar") for m in report.missing_files)


@pytest.mark.parametrize(
    "path,value",
    [
        (("style", "colour"), "red"),
        (("style", "rules"), [{"field": "x"}]),  # neither equals nor not_match
        (("descriptor", "default_weight"), "nombre"),  # not a weight attribute
        (("descriptor", "geometry"), "hexagon"),
    ],
)
async def test_invalid_manifest_entries_are_refused(path, value):
    bad = copy.deepcopy(MANIFEST)
    bad["layers"]["raisg_mining"][path[0]][path[1]] = value

    with pytest.raises(catalog.ManifestError, match="raisg_mining"):
        await catalog.seed_from_manifest(FakeDB([_ramsar()]), bad, inspect=_inspection)
