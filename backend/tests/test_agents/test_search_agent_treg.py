"""Tests for the treg channels in agents/search_agent.py.

Network is fully mocked: TregPeopleSearchTool / TregWebSearchTool are replaced
with fakes, and the email verifier's treg call is mocked at _treg_verify.
get_settings inside search_agent is replaced with a plain namespace whose
attributes are real strings — this also exercises the isinstance(str) gate.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agents.search_agent import _treg_enabled, search_node


def _settings(**overrides) -> SimpleNamespace:
    base = dict(
        search_concurrency=4,
        brave_api_key="",
        exa_api_key="",
        firecrawl_api_key="",
        youcom_api_key="",
        tavily_api_key="",
        serper_api_key="",
        treg_api_key="test-key",
        treg_base_url="https://treg.to",
        treg_web_search_fallback=True,
        treg_web_search_max_cost=0.01,
        treg_people_search_max_cost=0.02,
        treg_people_search_limit=5,
        treg_email_verify_max_cost=0.01,
        treg_email_verify_strict=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _state(**overrides) -> dict:
    state = {
        "keywords": ["solar distributors germany"],
        "target_regions": [],
        "search_results": [],
        "seen_urls": [],
        "leads": [],
        "keyword_search_stats": {},
    }
    state.update(overrides)
    return state


def _person(name="Max Mustermann", email="max@solargmbh.de", domain="solargmbh.de", title="CEO"):
    return {
        "name": name, "title": title, "company": "Solar GmbH",
        "company_domain": domain, "email": email,
        "linkedin": "https://linkedin.com/in/max", "location": "Berlin", "country": "DE",
    }


# ── Gate ──────────────────────────────────────────────────────────────────────


class TestGate:
    def test_magic_mock_key_is_rejected(self):
        from unittest.mock import MagicMock

        assert _treg_enabled(MagicMock()) is False  # never fire paid calls from tests

    def test_string_key_accepted(self):
        assert _treg_enabled(SimpleNamespace(treg_api_key="k")) is True

    def test_empty_string_rejected(self):
        assert _treg_enabled(SimpleNamespace(treg_api_key="")) is False


# ── People channel → leads ────────────────────────────────────────────────────


class TestPeopleChannel:
    async def test_people_become_leads_with_email_verification(self, monkeypatch):
        monkeypatch.setenv("SEARCH_CHANNELS", "treg_people")
        monkeypatch.setattr("agents.search_agent.get_settings", lambda: _settings())

        # one valid, one invalid email — the invalid row must be dropped
        async def fake_verify(email, *a, **kw):
            payload = (
                {"output": {"status": "valid"}, "raw": {"mx_record": "mx.x"}, "_treg": {}}
                if email == "max@solargmbh.de"
                else {"output": {"status": "invalid"}, "raw": {}, "_treg": {}}
            )
            return payload, 0.001

        monkeypatch.setattr("tools.email_verifier._treg_verify", fake_verify)

        fake_tool = SimpleNamespace(search=AsyncMock(return_value={
            "people": [_person(), _person(name="Bad", email="dead@nobody.invalid")],
            "served_by": "quickenrich",
            "cost_usd": 0.0,
        }))

        def fake_factory(settings, budget=None):
            return fake_tool

        import tools.treg_people_search as tps
        monkeypatch.setattr(tps, "TregPeopleSearchTool", fake_factory)

        result = await search_node(_state())

        leads = result["leads"]
        assert len(leads) == 1  # invalid-email person dropped entirely
        lead = leads[0]
        assert lead["company_name"] == "Solar GmbH"
        assert lead["emails"] == ["max@solargmbh.de"]
        assert lead["decision_makers"][0]["email_status"] == "valid"
        assert lead["priority_tier"] == "high"
        assert result["keyword_search_stats"]["solar distributors germany"]["leads_found"] == 1

    async def test_person_merges_into_existing_lead_same_domain(self, monkeypatch):
        monkeypatch.setenv("SEARCH_CHANNELS", "treg_people")
        monkeypatch.setattr("agents.search_agent.get_settings", lambda: _settings())

        async def fake_verify(email, *a, **kw):
            return {"output": {"status": "valid"}, "raw": {"mx_record": "mx"}, "_treg": {}}, 0.001

        monkeypatch.setattr("tools.email_verifier._treg_verify", fake_verify)
        monkeypatch.setattr(
            "tools.treg_people_search.TregPeopleSearchTool",
            lambda settings, budget=None: SimpleNamespace(search=AsyncMock(return_value={
                "people": [_person()],
                "served_by": "quickenrich",
                "cost_usd": 0.0,
            })),
        )

        existing = {
            "company_name": "Solar GmbH",
            "website": "https://www.solargmbh.de",
            "emails": ["info@solargmbh.de"],
            "decision_makers": [{"name": "Anna", "title": "CTO", "email": "", "linkedin": "", "source_url": ""}],
        }
        result = await search_node(_state(leads=[existing]))

        assert len(result["leads"]) == 1  # merged, not duplicated
        merged = result["leads"][0]
        assert merged["decision_makers"][0]["name"] == "Anna"
        assert merged["decision_makers"][1]["email"] == "max@solargmbh.de"
        assert "max@solargmbh.de" in merged["emails"]
        assert merged["priority_tier"] == "high"

    async def test_duplicate_person_not_merged_twice(self, monkeypatch):
        monkeypatch.setenv("SEARCH_CHANNELS", "treg_people")
        monkeypatch.setattr("agents.search_agent.get_settings", lambda: _settings())

        async def fake_verify(email, *a, **kw):
            return {"output": {"status": "valid"}, "raw": {"mx_record": "mx"}, "_treg": {}}, 0.001

        monkeypatch.setattr("tools.email_verifier._treg_verify", fake_verify)
        monkeypatch.setattr(
            "tools.treg_people_search.TregPeopleSearchTool",
            lambda settings, budget=None: SimpleNamespace(search=AsyncMock(return_value={
                "people": [_person()],
                "served_by": "quickenrich",
                "cost_usd": 0.0,
            })),
        )

        existing = {
            "company_name": "Solar GmbH",
            "website": "https://solargmbh.de",
            "emails": ["max@solargmbh.de"],
            "decision_makers": [{"name": "Max Mustermann", "title": "CEO", "email": "max@solargmbh.de",
                                 "linkedin": "", "source_url": ""}],
        }
        result = await search_node(_state(leads=[existing]))
        assert len(result["leads"][0]["decision_makers"]) == 1  # no duplicate dm


# ── Web fallback ──────────────────────────────────────────────────────────────


class TestWebFallback:
    async def test_fallback_fires_for_empty_keywords(self, monkeypatch):
        monkeypatch.setenv("SEARCH_CHANNELS", "tavily")  # tavily key empty → no tasks at all
        monkeypatch.setattr("agents.search_agent.get_settings", lambda: _settings(tavily_api_key=""))

        async def fake_search(self, query, *, num=10, gl="", hl=""):
            return [{"title": "TregHit", "url": "https://hit.com", "snippet": "s"}]

        import tools.treg_web_search as tws
        monkeypatch.setattr(tws.TregWebSearchTool, "search", fake_search)

        result = await search_node(_state())

        sources = [r["source"] for r in result["search_results"]]
        assert "treg_web_fallback" in sources
        assert result["search_results"][0]["link"] == "https://hit.com"

    async def test_fallback_skipped_when_disabled(self, monkeypatch):
        monkeypatch.setenv("SEARCH_CHANNELS", "tavily")
        monkeypatch.setattr(
            "agents.search_agent.get_settings",
            lambda: _settings(tavily_api_key="", treg_web_search_fallback=False),
        )

        result = await search_node(_state())
        assert result["search_results"] == []

    async def test_no_fallback_when_channels_healthy(self, monkeypatch):
        monkeypatch.setenv("SEARCH_CHANNELS", "tavily")
        monkeypatch.setattr("agents.search_agent.get_settings", lambda: _settings(tavily_api_key="fake-key"))

        import tools.tavily_search as ts

        class FakeTavily:
            def __init__(self, settings=None):
                self.search = AsyncMock(return_value=[
                    {"title": "R", "link": "https://r.com", "snippet": "s"}
                ])

        monkeypatch.setattr(ts, "TavilySearchTool", FakeTavily)

        web_fired = []

        async def fake_search(self, query, *, num=10, gl="", hl=""):
            web_fired.append(query)
            return []

        import tools.treg_web_search as tws
        monkeypatch.setattr(tws.TregWebSearchTool, "search", fake_search)

        result = await search_node(_state())
        assert web_fired == []  # healthy channels → no treg spend
        assert result["search_results"][0]["source"] == "tavily_web"
