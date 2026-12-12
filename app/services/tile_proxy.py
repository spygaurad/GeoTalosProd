import gzip
import hashlib
import logging

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import Response
from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


async def forward_tile(
    client: httpx.AsyncClient,
    url: str,
    *,
    default_content_type: str,
) -> Response:
    """Fetch tile bytes after the caller has checked access."""
    try:
        resp = await client.get(url)
    except httpx.RequestError as exc:
        logger.error("Tile service connection failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="Tile service unavailable",
        ) from exc

    if resp.status_code == 204:
        return Response(status_code=204)

    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="Tile not found")

    if resp.status_code >= 400:
        logger.warning(
            "Tile service error: status=%s body=%s",
            resp.status_code,
            resp.text[:500],
        )
        raise HTTPException(
            status_code=502,
            detail="Tile service error",
        )

    content_type = (
        resp.headers.get("content-type", default_content_type)
        .split(";")[0]
        .strip()
    )

    headers = {
        name: resp.headers[name]
        for name in ("cache-control", "etag", "last-modified")
        if name in resp.headers
    }

    # HTTPX may decompress the body; Response calculates its actual length.
    return Response(
        content=resp.content,
        status_code=200,
        media_type=content_type,
        headers=headers,
    )


def _gzip_response(body: bytes, content_type: str, accept_gzip: bool) -> Response:
    """Serve gzip ``body`` as is to clients that accept gzip, else decompressed."""
    if accept_gzip:
        return Response(
            content=body,
            media_type=content_type,
            headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
        )
    return Response(
        content=gzip.decompress(body),
        media_type=content_type,
        headers={"Vary": "Accept-Encoding"},
    )


async def cached_forward_tile(
    cache: Redis | None,
    key: str,
    client: httpx.AsyncClient,
    url: str,
    *,
    content_type: str,
    accept_gzip: bool = True,
) -> Response:
    """forward_tile() behind a Redis cache keyed by the caller.

    The caller must check access first and put everything that changes the
    bytes (org, set, version, z/x/y) in ``key``. Only 200 and 204 responses are
    stored; an empty value means 204. Tiles are stored gzipped and sent as is to
    clients that accept gzip, so a cache hit costs no CPU. Redis errors fall
    back to the upstream.
    """
    if cache is not None:
        try:
            cached = await cache.get(key)
        except (RedisError, OSError) as exc:
            logger.warning("Tile cache read failed: %s", exc)
        else:
            if cached is not None:
                if not cached:
                    return Response(status_code=204)
                return _gzip_response(cached, content_type, accept_gzip)

    response = await forward_tile(client, url, default_content_type=content_type)
    if response.status_code == 200:
        stored = gzip.compress(response.body, compresslevel=6)
        result = _gzip_response(stored, response.media_type or content_type, accept_gzip)
    else:
        stored = b""
        result = response

    if cache is not None:
        try:
            await cache.set(key, stored)
        except (RedisError, OSError) as exc:
            logger.warning("Tile cache write failed: %s", exc)
    return result


def raster_cache_key(url: str) -> str:
    """Cache key for a titiler URL (path plus every render option in the query)."""
    return "rtile:" + hashlib.sha256(url.encode()).hexdigest()[:40]


async def cached_raster_tile(
    cache: Redis | None,
    client: httpx.AsyncClient,
    url: str,
    *,
    ttl: int,
    default_content_type: str,
) -> Response:
    """forward_tile() for titiler raster tiles behind a Redis cache.

    The caller must check access first. Raster tiles are already compressed
    images, so they are stored as sent, after their media type and a newline;
    an empty value means 204. Every hit or miss is marked in ``X-Tile-Cache``.
    Redis errors fall back to the upstream.
    """
    key = raster_cache_key(url)
    if cache is not None:
        try:
            cached = await cache.get(key)
        except (RedisError, OSError) as exc:
            logger.warning("Raster tile cache read failed: %s", exc)
        else:
            if cached is not None:
                if not cached:
                    return Response(status_code=204, headers={"X-Tile-Cache": "hit"})
                media_type, _, body = cached.partition(b"\n")
                return Response(
                    content=body, media_type=media_type.decode(), headers={"X-Tile-Cache": "hit"}
                )

    response = await forward_tile(client, url, default_content_type=default_content_type)
    response.headers["X-Tile-Cache"] = "miss"
    if cache is not None:
        stored = (
            (response.media_type or default_content_type).encode() + b"\n" + response.body
            if response.status_code == 200
            else b""
        )
        try:
            await cache.set(key, stored, ex=ttl)
        except (RedisError, OSError) as exc:
            logger.warning("Raster tile cache write failed: %s", exc)
    return response


def gzip_if_accepted(request: Request, response: Response) -> Response:
    """Gzip a vector tile on the way out when the client accepts it.

    Martin gzips its tiles, but httpx unzips them in forward_tile(), so without
    this the browser gets raw MVT (3 to 5 times larger). Raster tiles are already
    compressed images and should not go through here.
    """
    if (
        response.status_code != 200
        or "content-encoding" in response.headers
        or len(response.body) < 1024
        or "gzip" not in request.headers.get("accept-encoding", "")
    ):
        return response
    body = gzip.compress(response.body, compresslevel=5)
    response.body = body
    response.headers["content-length"] = str(len(body))
    response.headers["content-encoding"] = "gzip"
    response.headers["vary"] = "Accept-Encoding"
    return response
