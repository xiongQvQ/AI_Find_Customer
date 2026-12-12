"""Global test isolation.

The production backend runs with a populated `.env` in the backend
directory. `Settings` is a pydantic BaseSettings that reads from that
file, so any test that constructs `Settings(...)` without naming every
field inherits whatever the live environment has — including real API
keys.

That is not hypothetical. `tests/test_tools/test_web_search.py` builds
a Settings with only `tavily_api_key` set, so it inherited the live
`YOUCOM_API_KEY`, built a You.com backend pool, and the round-robin
scheduler called the real You.com API during the test run. The failure
was reported as "str object has no attribute get" and the live key
appeared in the pytest output.

Two rules follow, and this module enforces both:

1. Tests must never reach a live API. A test that means to exercise a
   backend has to say so by patching the search function.
2. A test must never see a credential. Clear the environment for every
   test so a missing field is an empty string, not a live key.

The clearing is deliberately generous: any environment variable whose
name looks like a key, secret, token or password is removed, plus the
specific search-backend variables that the tools read. The tests that
need a particular value set it themselves, in the test.
"""

import os

import pytest


# Environment variables that must never leak into a test.
# Search backends first: these are the ones that caused the live call.
_SEARCH_BACKEND_VARS = (
    "TAVILY_API_KEY",
    "YOUCOM_API_KEY",
    "SERPER_API_KEY",
    "JINA_API_KEY",
    "BRAVE_API_KEY",
    "EXA_API_KEY",
    "FIRECRAWL_API_KEY",
    "TREG_API_KEY",
    "TREG_BASE_URL",
)

# Anything matching these patterns is a credential by name.
_SECRET_PATTERNS = (
    "_API_KEY",
    "_APIKEY",
    "_SECRET",
    "_TOKEN",
    "_PASSWORD",
    "_PASSWD",
    "_CREDENTIAL",
    "API_KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
)

# Variables that must survive the sweep because they are configuration
# rather than secrets, and tests or the app legitimately read them.
_KEEP = {
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "PYTHONPATH",
    "PYTHONHASHSEED",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "TEMP",
    "TMP",
}


def _is_secret(name: str) -> bool:
    upper = name.upper()
    if upper in _KEEP:
        return False
    if upper in _SEARCH_BACKEND_VARS:
        return True
    return any(pattern in upper for pattern in _SECRET_PATTERNS)


@pytest.fixture(autouse=True)
def _isolate_credentials(monkeypatch):
    """Remove every credential-shaped environment variable for one test.

    The API token is the one that matters most here: `api_access_token`
    guards the HTTP API, and with the live value present every
    TestClient request returns 401 instead of exercising the route.
    """
    for name in list(os.environ):
        if _is_secret(name):
            monkeypatch.delenv(name, raising=False)

    # Clearing the process environment is not enough: `Settings` is a
    # pydantic BaseSettings whose model_config names the .env file, and
    # that path is resolved when the class body is executed — at import
    # time, long before this fixture can patch a function. Point the
    # config at a path that does not exist so pydantic falls back to
    # the field defaults instead of the file values.
    from config.settings import Settings

    monkeypatch.setitem(Settings.model_config, "env_file", "")

    yield
