"""cached_forward_tile stores tiles gzipped and serves them per Accept-Encoding."""

import gzip
from unittest.mock import AsyncMock

import httpx

from app.services.tile_proxy import cached_forward_tile

BODY = b"mvt" * 100


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


def _client(status=200):
    return AsyncMock(get=AsyncMock(return_value=httpx.Response(status, content=BODY if status == 200 else b"")))


async def _tile(cache, client, accept_gzip):
    return await cached_forward_tile(
        cache, "k", client, "/u", content_type="application/x-protobuf", accept_gzip=accept_gzip
    )


async def test_miss_stores_gzip_and_hit_skips_upstream():
    cache, client = FakeRedis(), _client()

    first = await _tile(cache, client, True)
    second = await _tile(cache, client, True)

    assert gzip.decompress(cache.data["k"]) == BODY
    assert len(cache.data["k"]) < len(BODY)
    assert first.body == second.body == cache.data["k"]
    assert second.headers["content-encoding"] == "gzip"
    client.get.assert_awaited_once()


async def test_client_without_gzip_gets_plain_bytes_from_the_cache():
    cache, client = FakeRedis(), _client()
    await _tile(cache, client, True)

    plain = await _tile(cache, client, False)

    assert plain.body == BODY
    assert "content-encoding" not in plain.headers


async def test_empty_tile_is_cached_as_204():
    cache, client = FakeRedis(), _client(204)

    first = await _tile(cache, client, True)
    second = await _tile(cache, client, True)

    assert first.status_code == second.status_code == 204
    assert cache.data["k"] == b""
    client.get.assert_awaited_once()
