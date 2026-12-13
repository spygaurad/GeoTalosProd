"""Tile URLs use the address the browser reached the API on, but only configured ones."""

import pytest

from app.config import settings
from app.core import public_url
from app.main import app


@pytest.fixture(autouse=True)
def _urls(monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_API_URL", "http://localhost:8010")
    monkeypatch.setattr(settings, "PUBLIC_API_ALT_URLS", ["http://52.91.111.214:4170"])


def test_configured_proxy_host_is_used():
    token = public_url.set_from_request("http", "52.91.111.214:4170")
    try:
        assert public_url.public_api_base() == "http://52.91.111.214:4170"
    finally:
        public_url.reset(token)
    assert public_url.public_api_base() == "http://localhost:8010"


@pytest.mark.parametrize("scheme,host", [("http", "evil.example"), ("https", "52.91.111.214:4170"), ("http", None)])
def test_unknown_or_forged_hosts_fall_back(scheme, host):
    assert public_url.set_from_request(scheme, host) is None
    assert public_url.public_api_base() == "http://localhost:8010"


@pytest.fixture()
def echo_route():
    async def echo():
        return {"base": public_url.public_api_base()}

    app.add_api_route("/__test_public_base", echo)
    yield
    app.router.routes = [r for r in app.router.routes if getattr(r, "path", None) != "/__test_public_base"]


@pytest.mark.parametrize(
    "headers,expected",
    [
        ({"Host": "52.91.111.214:4170"}, "http://52.91.111.214:4170"),
        ({"Host": "evil.example"}, "http://localhost:8010"),
        ({"Host": "52.91.111.214:4170", "X-Forwarded-Proto": "https"}, "http://localhost:8010"),
    ],
)
def test_middleware_sets_the_base_per_request(client, echo_route, headers, expected):
    assert client.get("/__test_public_base", headers=headers).json() == {"base": expected}
