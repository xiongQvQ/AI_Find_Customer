"""Budget guards on the treg-backed channels.

The account balance is small (cents), and people search costs ~$0.007 a
call. Without a hunt-wide ceiling, one hunt can spend the whole balance.
These tests pin the guard at the single choke point every treg call
passes through.
"""
import pytest

from tools.free_discovery import Budget
from tools.treg_web_search import _treg_post


class _Resp:
    status_code = 200
    headers = {"X-Treg-Cost-Micro": "7000"}
    text = "{}"

    def json(self):
        return {"ok": True}


class _Client:
    def __init__(self):
        self.calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        self.calls += 1
        return _Resp()


@pytest.fixture
def fake_client(monkeypatch):
    client = _Client()

    def _make(timeout=None):
        return client

    monkeypatch.setattr("tools.treg_web_search._make_http_client", _make)
    return client


async def test_call_is_skipped_when_budget_exhausted(fake_client):
    budget = Budget(limit_usd=0.001, email_limit_usd=0.0)
    # max_cost 0.02 > remaining 0.001 -> refused before any HTTP
    out = await _treg_post("https://x", "k", "treg.people.search", {}, 0.02, budget=budget)
    assert out is None
    assert fake_client.calls == 0, "must not spend once the ceiling is reached"
    assert budget.spent_usd == 0.0


async def test_cost_is_charged_to_the_budget(fake_client):
    budget = Budget(limit_usd=0.05, email_limit_usd=0.0)
    out = await _treg_post("https://x", "k", "treg.web.search", {}, 0.01, budget=budget)
    assert out is not None
    payload, cost = out
    assert cost == pytest.approx(0.007)
    assert budget.spent_usd == pytest.approx(0.007)
    assert budget.calls == 1


async def test_second_call_refused_after_ceiling(fake_client):
    # The guard authorises against the call's COST CEILING (max_cost), not
    # the eventual charge, so a call is refused the moment it could take
    # the spend past the limit.
    budget = Budget(limit_usd=0.015, email_limit_usd=0.0)
    await _treg_post("https://x", "k", "treg.web.search", {}, 0.01, budget=budget)
    assert fake_client.calls == 1
    assert budget.spent_usd == pytest.approx(0.007)
    # 0.007 spent + 0.01 ceiling = 0.017 > 0.015 -> the next call is refused
    out = await _treg_post("https://x", "k", "treg.web.search", {}, 0.01, budget=budget)
    assert out is None
    assert fake_client.calls == 1
    assert budget.spent_usd == pytest.approx(0.007)


async def test_no_budget_means_no_guard(fake_client):
    # Tools constructed without a budget must still work (e.g. direct use).
    out = await _treg_post("https://x", "k", "treg.web.search", {}, 0.01, budget=None)
    assert out is not None
