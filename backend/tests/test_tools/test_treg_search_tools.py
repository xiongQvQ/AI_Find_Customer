"""Tests for tools/treg_web_search.py + tools/treg_people_search.py.

All network is mocked at the _treg_post boundary — no real calls, no spend.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from config.settings import get_settings
from tools.treg_people_search import TregPeopleSearchTool, _normalize_person, _parse_people
from tools.treg_web_search import TregWebSearchTool, _parse_web_results


def _enable_treg(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "treg_api_key", "test-key")


# ── Web search tool ───────────────────────────────────────────────────────────


class TestTregWebSearch:
    async def test_search_normalizes_rows(self, monkeypatch):
        _enable_treg(monkeypatch)
        payload = {
            "output": {"results": [
                {"title": "A", "url": "https://a.com", "snippet": "sa"},
                {"title": "B", "link": "https://b.com", "description": "sb"},
                "garbage-row",
            ]},
            "_treg": {"served_by": "tinyfish.web.search"},
        }
        monkeypatch.setattr(
            "tools.treg_web_search._treg_post",
            AsyncMock(return_value=(payload, 0.0)),
        )
        tool = TregWebSearchTool()
        results = await tool.search("solar distributor germany", num=10, gl="de")

        assert results[0] == {"title": "A", "link": "https://a.com", "snippet": "sa", "position": 1}
        assert results[1]["link"] == "https://b.com"
        assert results[1]["snippet"] == "sb"
        assert len(results) == 2  # garbage skipped

    async def test_search_raises_when_treg_down(self, monkeypatch):
        _enable_treg(monkeypatch)
        monkeypatch.setattr(
            "tools.treg_web_search._treg_post", AsyncMock(return_value=None)
        )
        tool = TregWebSearchTool()
        with pytest.raises(RuntimeError):
            await tool.search("query")

    def test_requires_string_key(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "treg_api_key", "")
        with pytest.raises(ValueError):
            TregWebSearchTool()

    def test_geo_hint_appended_to_query(self, monkeypatch):
        _enable_treg(monkeypatch)
        captured = {}

        async def fake_post(base_url, api_key, endpoint, body, max_cost, budget=None):
            captured.update(body)
            return ({"output": {"results": []}}, 0.0)

        monkeypatch.setattr("tools.treg_web_search._treg_post", fake_post)
        tool = TregWebSearchTool()

        import asyncio
        asyncio.run(tool.search("query text", gl="de", hl="de"))
        assert captured["q"] == "query text de de"


# ── People search tool ────────────────────────────────────────────────────────


class TestTregPeopleSearch:
    async def test_search_normalizes_people(self, monkeypatch):
        _enable_treg(monkeypatch)
        payload = {
            "output": {"people": [
                {
                    "name": "Max Mustermann",
                    "title": "CEO",
                    "company": "Solar GmbH",
                    "domain": "solargmbh.de",
                    "email": "Max@SolarGmbH.de",
                    "linkedin_url": "https://linkedin.com/in/max",
                    "country": "de",
                },
                {"name": "", "email": ""},  # dropped: no name and no email
            ]},
            "_treg": {"served_by": "quickenrich.people.search"},
        }
        mock = AsyncMock(return_value=(payload, 0.0))
        monkeypatch.setattr("tools.treg_people_search._treg_post", mock)

        tool = TregPeopleSearchTool()
        out = await tool.search(q="solar distributors germany", country="de", limit=5)

        assert out["served_by"] == "quickenrich.people.search"
        assert len(out["people"]) == 1
        p = out["people"][0]
        assert p["name"] == "Max Mustermann"
        assert p["email"] == "max@solargmbh.de"  # lowercased
        assert p["company_domain"] == "solargmbh.de"
        assert p["linkedin"] == "https://linkedin.com/in/max"
        assert p["country"] == "DE"

        body = mock.call_args.args[3]
        assert body["q"] == "solar distributors germany"
        assert body["country"] == "DE"
        assert body["limit"] == 5

    async def test_limit_defaults_from_settings(self, monkeypatch):
        _enable_treg(monkeypatch)
        monkeypatch.setattr(get_settings(), "treg_people_search_limit", 3)
        captured = {}

        async def fake_post(base_url, api_key, endpoint, body, max_cost, budget=None):
            captured.update(body)
            return ({"output": {"people": []}}, 0.0)

        monkeypatch.setattr("tools.treg_people_search._treg_post", fake_post)
        await TregPeopleSearchTool().search(title="CEO")
        assert captured["limit"] == 3
        assert captured["title"] == "CEO"

    def test_normalize_strips_url_prefix_from_domain(self):
        p = _normalize_person({"name": "X", "website": "https://www.acme.com/about"})
        assert p["company_domain"] == "acme.com"


# ── Parse helpers ─────────────────────────────────────────────────────────────


class TestParseHelpers:
    def test_parse_web_results_empty(self):
        assert _parse_web_results({}) == []
        assert _parse_web_results({"output": {}}) == []

    def test_parse_people_falls_back_to_results_key(self):
        payload = {"output": {"results": [{"name": "Y", "email": "y@x.com"}]}, "_treg": {}}
        people, served = _parse_people(payload)
        assert len(people) == 1
        assert served == ""
