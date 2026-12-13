"""Public base URL of the API, as the browser that sent the current request sees it.

Tile URLs handed to browsers (TileJSON, tile configs) must point at an address the browser
can reach. The API is reached both directly (http://localhost:8010 in development) and
through the public proxy (which keeps the browser's Host header), so the base is taken from
the request when it is one of the configured public URLs, and ``PUBLIC_API_URL`` otherwise
(unknown hosts, Celery tasks). A forged Host header can therefore never put another host
into a URL.
"""

from contextvars import ContextVar, Token

from app.config import settings

_current: ContextVar[str | None] = ContextVar("public_api_base", default=None)


def _allowed() -> set[str]:
    bases = [settings.PUBLIC_API_URL, *settings.PUBLIC_API_ALT_URLS]
    return {b.rstrip("/").lower() for b in bases if b}


def set_from_request(scheme: str, host: str | None) -> Token | None:
    """Use ``scheme://host`` as this request's public base when it is configured."""
    if not host:
        return None
    candidate = f"{scheme}://{host}".lower()
    if candidate not in _allowed():
        return None
    return _current.set(candidate)


def reset(token: Token | None) -> None:
    if token is not None:
        _current.reset(token)


def public_api_base() -> str:
    """Base URL (no trailing slash) to prefix ``/api/v1/...`` paths given to browsers."""
    return (_current.get() or settings.PUBLIC_API_URL).rstrip("/")
