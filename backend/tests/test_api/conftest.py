"""Shared fixtures for the API test suite.

The API is protected by `API_ACCESS_TOKEN`. When that token is
configured, every request must present it — including requests coming
from the test client, whose host is "testclient". The production `.env`
does configure a token, so without this fixture the whole API suite fails
with 401 before it ever reaches the code under test.

Tests that specifically exercise the token behaviour set their own value
via `monkeypatch` and are unaffected: this fixture only clears the
setting when the test has not overridden it.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _disable_api_access_token(monkeypatch):
    """Clear the configured API token so local test requests are allowed."""
    from config.settings import get_settings

    settings = get_settings()
    if settings.api_access_token:
        monkeypatch.setattr(settings, "api_access_token", "")
    yield
