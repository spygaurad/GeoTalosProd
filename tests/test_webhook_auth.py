"""The Clerk webhook relay is accepted only with the configured internal key."""

import pytest
from fastapi import HTTPException

from app.api.v1.endpoints import webhooks


@pytest.mark.parametrize("configured, sent", [
    ("secret-key", None),
    ("secret-key", ""),
    ("secret-key", "wrong-key"),
    ("", ""),  # an unset key must not let an empty header through
    ("", None),
])
def test_missing_or_wrong_key_is_401(monkeypatch, configured, sent):
    monkeypatch.setattr(webhooks.settings, "INTERNAL_API_KEY", configured)
    with pytest.raises(HTTPException) as err:
        webhooks._verify_internal_key(sent)
    assert err.value.status_code == 401


def test_configured_key_is_accepted(monkeypatch):
    monkeypatch.setattr(webhooks.settings, "INTERNAL_API_KEY", "secret-key")
    webhooks._verify_internal_key("secret-key")
