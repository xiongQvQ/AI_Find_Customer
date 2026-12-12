"""Jina Reader must fail fast and not get stuck on a stale connection.

Two failure modes bit us in real hunts:

1. ``httpx.AsyncClient(timeout=60)`` applies to the CONNECT phase too, so
   one unreachable target cost 3 x 60s + backoff (~3.5 min) and stalled the
   whole ReAct loop — a hunt spent 7 minutes on a single insight stage.
2. A pooled httpx connection can go stale against the WSL host proxy and
   then fail forever, because every retry reuses the same dead socket.
   The fix is to retry that request on a brand-new connection.

Note: a "direct" fallback (trust_env=False) is useless here — r.jina.ai is
DNS-poisoned in this network, so only the proxy path can reach it.
"""
import httpx
import pytest

import tools.jina_reader as jr
from tools.jina_reader import JinaReaderTool


class _Resp:
    status_code = 200
    text = "# hello"

    def raise_for_status(self):
        return None


@pytest.mark.asyncio
async def test_stale_connection_is_retried_on_a_fresh_one(monkeypatch):
    tool = JinaReaderTool()
    calls = {"n": 0}

    class _PooledClient:
        async def get(self, url, headers=None):
            calls["n"] += 1
            raise httpx.ConnectError("stale pooled socket")

    async def _pooled():
        return _PooledClient()

    monkeypatch.setattr(tool, "_get_client", _pooled)

    created = {"n": 0}

    class _GoodClient:
        async def get(self, url, headers=None):
            return _Resp()

        async def aclose(self):
            return None

    def _tracking_client(*a, **kw):
        created["n"] += 1
        return _GoodClient()

    monkeypatch.setattr(jr.httpx, "AsyncClient", _tracking_client)

    out = await tool.read("https://example.com")
    assert out == "# hello"
    assert calls["n"] == 1, "the pooled client is tried first"
    assert created["n"] == 1, "the retry must use a brand-new connection"


@pytest.mark.asyncio
async def test_http_status_error_does_not_trigger_a_retry(monkeypatch):
    """A 404 is a real answer — it must NOT burn a second connection."""
    tool = JinaReaderTool()
    calls = {"n": 0}

    class _PooledClient:
        async def get(self, url, headers=None):
            calls["n"] += 1
            req = httpx.Request("GET", url)
            resp = httpx.Response(404, request=req)
            raise httpx.HTTPStatusError("404", request=req, response=resp)

    async def _pooled():
        return _PooledClient()

    monkeypatch.setattr(tool, "_get_client", _pooled)

    created = {"n": 0}

    def _tracking(*a, **kw):
        created["n"] += 1
        raise AssertionError("must not open a second connection on an HTTP status error")

    monkeypatch.setattr(jr.httpx, "AsyncClient", _tracking)

    with pytest.raises(httpx.HTTPStatusError):
        await tool.read("https://example.com")
    assert calls["n"] == 1
    assert created["n"] == 0


def test_connect_timeout_is_short():
    """The connect phase must be fast — this is what stalled the hunt."""
    import inspect
    src = inspect.getsource(jr)
    assert "connect=10.0" in src
    assert "timeout=60.0" not in src
