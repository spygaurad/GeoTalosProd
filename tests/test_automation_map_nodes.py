from types import SimpleNamespace
from uuid import uuid4

from app.automation.nodes.data_source import (
    execute_search_map_aoi_resources,
)
from app.automation.nodes.ml_annotation import execute_run_inference


class _ExecuteResult:
    def __init__(self, scalars=None, scalar_one=None):
        self._scalars = scalars
        self._scalar_one = scalar_one

    def scalars(self):
        return self

    def all(self):
        return self._scalars or []

    def scalar_one_or_none(self):
        return self._scalar_one


class _FakeSession:
    def __init__(self, objects=None, execute_results=None):
        self.objects = objects or {}
        self.execute_results = list(execute_results or [])
        self.added = []

    def get(self, model, key):
        return self.objects.get((model, key))

    def execute(self, _stmt):
        if not self.execute_results:
            raise AssertionError("Unexpected execute() call")
        return self.execute_results.pop(0)

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        return None


def test_search_map_aoi_resources_returns_selection_and_items():
    from app.models.map import Map

    map_id = uuid4()
    org_id = uuid4()
    dataset_id = uuid4()
    item_id = uuid4()
    vector_set_id = uuid4()
    raster_set_id = uuid4()
    session = _FakeSession(
        objects={
            (Map, map_id): SimpleNamespace(
                id=map_id,
                project=SimpleNamespace(organization_id=org_id),
            )
        },
        execute_results=[
            _ExecuteResult(
                scalars=[
                    SimpleNamespace(
                        id=item_id,
                        dataset_id=dataset_id,
                        stac_item_id="item-a",
                        organization_id=org_id,
                        geometry={
                            "type": "Polygon",
                            "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]],
                        },
                    )
                ]
            ),
            _ExecuteResult(
                scalars=[
                    SimpleNamespace(id=dataset_id, name="Dataset A", stac_collection_id="org-a", created_at=1)
                ]
            ),
            _ExecuteResult(
                scalars=[
                    SimpleNamespace(id=raster_set_id, name="Mask 1", raster_config={"bounds_4326": [0, 0, 1, 1]})
                ]
            ),
            _ExecuteResult(scalars=[vector_set_id]),
            _ExecuteResult(
                scalars=[
                    SimpleNamespace(
                        id=vector_set_id,
                        name="Vectors 1",
                    )
                ]
            ),
        ],
    )

    result = execute_search_map_aoi_resources(
        session,
        {"map_id": str(map_id), "aoi_bbox": [0, 0, 1, 1]},
        {},
    )

    assert result["selection"]["map_id"] == str(map_id)
    assert result["selection"]["dataset_ids"] == [str(dataset_id)]
    assert result["selection"]["vector_annotation_sets"][0]["id"] == str(vector_set_id)
    assert result["selection"]["raster_mask_annotation_sets"][0]["id"] == str(raster_set_id)
    assert result["items"][0]["id"] == str(item_id)


def test_search_map_aoi_resources_is_not_limited_to_map_layers():
    from app.models.map import Map

    map_id = uuid4()
    org_id = uuid4()
    dataset_id = uuid4()
    session = _FakeSession(
        objects={
            (Map, map_id): SimpleNamespace(
                id=map_id,
                project=SimpleNamespace(organization_id=org_id),
            )
        },
        execute_results=[
            _ExecuteResult(
                scalars=[
                    SimpleNamespace(
                        id=uuid4(),
                        dataset_id=dataset_id,
                        stac_item_id="item-stac-wide",
                        organization_id=org_id,
                        geometry={
                            "type": "Polygon",
                            "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]],
                        },
                    )
                ]
            ),
            _ExecuteResult(
                scalars=[
                    SimpleNamespace(id=dataset_id, name="Global Dataset", stac_collection_id="org-global", created_at=1)
                ]
            ),
            _ExecuteResult(scalars=[]),
            _ExecuteResult(scalars=[]),
            _ExecuteResult(scalars=[]),
        ],
    )

    result = execute_search_map_aoi_resources(
        session,
        {"map_id": str(map_id), "aoi_bbox": [0, 0, 1, 1]},
        {},
    )

    assert result["selection"]["dataset_ids"] == [str(dataset_id)]
    assert result["selection"]["datasets"][0]["name"] == "Global Dataset"


def test_run_inference_uses_aoi_from_map_selection(monkeypatch):
    from uuid import UUID

    from app.models.ai_model import AIModel

    delay_calls = []

    def _fake_delay(job_id):
        delay_calls.append(job_id)

    monkeypatch.setattr(
        "app.workers.inference.tasks.run_inference_batch.delay",
        _fake_delay,
    )

    model_id = uuid4()
    session = _FakeSession(objects={(AIModel, UUID(str(model_id))): SimpleNamespace(id=model_id)})
    result = execute_run_inference(
        session,
        {"model_id": str(model_id), "prompt_payload": {"boxes": [[0, 0, 10, 10]]}},
        {
            "items": [{"id": str(uuid4())}],
            "aoi": {"aoi_bbox": [1, 2, 3, 4]},
        },
        organization_id=str(uuid4()),
        run_id=str(uuid4()),
        step_id=str(uuid4()),
    )

    assert result.job_id
    assert delay_calls
    assert session.added[0].config["run_output_config"]["aoi_bbox"] == [1, 2, 3, 4]
    assert session.added[0].config["run_output_config"]["prompt_payload"] == {"boxes": [[0, 0, 10, 10]]}
