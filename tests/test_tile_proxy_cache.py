"""cached_forward_tile stores tiles gzipped and serves them per Accept-Encoding;
cached_raster_tile stores titiler tiles as sent, with their media type and a TTL."""

import gzip
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from app.services.tile_proxy import cached_forward_tile, cached_raster_tile, raster_cache_key

BODY = b"mvt" * 100


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.ttl = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key] = value
        self.ttl[key] = ex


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


PNG = b"\x89PNG" + b"pixels" * 100


def _raster_client(status=200):
    response = httpx.Response(
        status, content=PNG if status == 200 else b"",
        headers={"content-type": "image/webp"} if status == 200 else {},
    )
    return AsyncMock(get=AsyncMock(return_value=response))


async def _raster(cache, client, url="/collections/c/items/i/tiles/WebMercatorQuad/1/2/3@1x.webp?assets=data"):
    return await cached_raster_tile(cache, client, url, ttl=600, default_content_type="image/png")


async def test_raster_miss_stores_media_type_and_bytes_with_ttl():
    cache, client = FakeRedis(), _raster_client()

    first = await _raster(cache, client)
    second = await _raster(cache, client)

    key = raster_cache_key("/collections/c/items/i/tiles/WebMercatorQuad/1/2/3@1x.webp?assets=data")
    assert cache.data[key] == b"image/webp\n" + PNG
    assert cache.ttl[key] == 600
    assert first.body == second.body == PNG
    assert second.media_type == "image/webp"
    assert "content-encoding" not in second.headers
    assert (first.headers["x-tile-cache"], second.headers["x-tile-cache"]) == ("miss", "hit")
    client.get.assert_awaited_once()


async def test_raster_render_options_are_separate_entries():
    cache, client = FakeRedis(), _raster_client()

    await _raster(cache, client, "/t/1/2/3.png?assets=data&rescale=0,1000")
    await _raster(cache, client, "/t/1/2/3.png?assets=data&rescale=0,3000")

    assert client.get.await_count == 2
    assert len(cache.data) == 2


async def test_raster_empty_tile_is_cached_as_204():
    cache, client = FakeRedis(), _raster_client(204)

    first = await _raster(cache, client)
    second = await _raster(cache, client)

    assert first.status_code == second.status_code == 204
    client.get.assert_awaited_once()


async def test_raster_upstream_error_is_not_cached():
    cache, client = FakeRedis(), _raster_client(500)

    for _ in range(2):
        with pytest.raises(HTTPException) as err:
            await _raster(cache, client)
        assert err.value.status_code == 502

    assert cache.data == {}
    assert client.get.await_count == 2


async def test_raster_cache_down_falls_back_to_titiler():
    from redis.exceptions import ConnectionError as RedisConnectionError

    cache, client = FakeRedis(), _raster_client()
    cache.get = AsyncMock(side_effect=RedisConnectionError("down"))
    cache.set = AsyncMock(side_effect=RedisConnectionError("down"))

    response = await _raster(cache, client)

    assert response.body == PNG
