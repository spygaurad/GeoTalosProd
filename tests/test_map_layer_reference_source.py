"""map_layers accepts a reference layer as a source: exactly reference_layer_id, nothing else."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.map_layer import MapLayerCreate


def _payload(**kw):
    base = dict(name="Ramsar", layer_type="vector", source_type="reference_layer", reference_layer_id=uuid4())
    base.update(kw)
    return MapLayerCreate(**base)


def test_reference_layer_source_is_valid():
    layer = _payload()
    assert layer.source_type == "reference_layer" and layer.reference_layer_id


def test_reference_layer_requires_its_id():
    with pytest.raises(ValidationError, match="reference_layer_id is required"):
        _payload(reference_layer_id=None)


@pytest.mark.parametrize("extra", [{"dataset_id": uuid4()}, {"annotation_set_id": uuid4()}, {"stac_item_id": "x"}, {"tile_service_url": "http://t"}])
def test_reference_layer_rejects_other_sources(extra):
    with pytest.raises(ValidationError, match="Only reference_layer_id"):
        _payload(**extra)


def test_other_sources_do_not_accept_a_reference_id():
    # An annotation_set layer carrying a reference id is not a valid combination either.
    with pytest.raises(ValidationError):
        MapLayerCreate(
            name="x", layer_type="annotation", source_type="annotation_set",
            annotation_set_id=uuid4(), reference_layer_id=uuid4(),
        )
