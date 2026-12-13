"""Collection and mosaic tiles are served only for collections the caller's org owns."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import HTTPException

from app.api.v1.endpoints import tiles

SEARCH_ID = "26f7e255a1e320e6fcd901aa3f02d282"
OWN = "org-1-dataset-a"
OTHER = "org-2-dataset-b"


def _db(owned_count):
    db = MagicMock()
    db.scalar = AsyncMock(return_value=owned_count)
    return db


async def test_owned_collections_pass():
    await tiles._require_org_collections(_db(2), "org", {OWN, "org-1-dataset-c"})


@pytest.mark.parametrize("collections, owned", [({OWN, OTHER}, 1), ({OTHER}, 0), (set(), 0)])
async def test_foreign_or_missing_collections_are_404(collections, owned):
    with pytest.raises(HTTPException) as err:
        await tiles._require_org_collections(_db(owned), "org", collections)
    assert err.value.status_code == 404


@pytest.fixture()
def titiler(monkeypatch):
    calls = []

    def upstream(request):
        calls.append(request.url.path)
        if request.url.path == f"/searches/{SEARCH_ID}/info":
            return httpx.Response(200, json={"search": {"search": {"collections": [OWN, OTHER]}}})
        return httpx.Response(404, json={"detail": "not found"})

    client = httpx.AsyncClient(base_url="http://titiler", transport=httpx.MockTransport(upstream))
    monkeypatch.setattr(tiles, "_get_proxy_client", lambda: client)
    monkeypatch.setattr(tiles, "_search_collections_cache", {})
    return calls


async def test_search_collections_are_read_once(titiler):
    assert await tiles._search_collections(SEARCH_ID) == {OWN, OTHER}
    assert await tiles._search_collections(SEARCH_ID) == {OWN, OTHER}
    assert titiler == [f"/searches/{SEARCH_ID}/info"]


@pytest.mark.parametrize("searchid", ["0" * 32, "../collections", "ABC"])
async def test_unknown_or_malformed_search_is_404(titiler, searchid):
    with pytest.raises(HTTPException) as err:
        await tiles._search_collections(searchid)
    assert err.value.status_code == 404
