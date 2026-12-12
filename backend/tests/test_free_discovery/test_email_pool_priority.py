"""Site probes must not starve the registry.

Measured failure (2026-11-29): a hunt scraped 63 company sites and got
ZERO addresses. The site probes charged the ``email`` pool, and 63 probes
at ~$0.00025-0.00075 each drained the whole $0.03 email pool before a
single registry lookup could run.

The registry (``tomba.companies.emails.list``, $0.0089) is the ONLY source
measured to reliably return a real address (3/3 domains the free triage
flagged). So the email pool must be reserved for it.

Two rules are enforced here:
  1. Site probes charge the TOTAL pool, not the email pool.
  2. The registry runs BEFORE the site probes.
"""
import asyncio

import pytest

from tools.free_discovery import Budget, FreeDiscoveryTool


class _Route:
    """Records every routed call and what pool it charged."""

    def __init__(self, registry_by_domain=None, triage_by_domain=None):
        self.calls = []
        self.registry_by_domain = registry_by_domain or {}
        self.triage_by_domain = triage_by_domain or {}

    async def __call__(self, endpoint, **kw):
        pool = kw.get("pool", "total")
        self.calls.append((endpoint, pool))
        params = kw.get("params") or {}
        domain = params.get("domain", "")
        if endpoint == "tomba.companies.emails.count":
            total = self.triage_by_domain.get(domain, 0)
            return ({"data": {"total": total}}, 0.0)
        if endpoint == "tomba.companies.emails.list":
            mails = self.registry_by_domain.get(domain, [])
            return ({"data": {"emails": [{"email": m} for m in mails]}}, 0.0089)
        if endpoint == "crawl4ai.web.scrape":
            return ({"html": "<html><a href='mailto:site@%s'>x</a></html>" % domain}, 0.00025)
        return ({}, 0.0)


def _tool(route, budget=None):
    tool = FreeDiscoveryTool.__new__(FreeDiscoveryTool)
    tool.budget = budget or Budget(limit_usd=0.05, email_limit_usd=0.03)
    tool._settings = type("S", (), {
        "free_discovery_email_site_probes": 25,
        "free_discovery_email_registry_max": 3,
        "free_discovery_email_concurrency": 6,
        "free_discovery_email_probe_without_triage": True,
        "free_discovery_email_max_cost_per_call": 0.01,
        "treg_base_url": "https://treg.to",
        "treg_api_key": "k",
    })()
    tool._route = route
    return tool


def _cand(domain, snippet="", category=""):
    c = type("C", (), {})()
    c.domain = domain
    c.known_emails = 0
    c.email = ""
    c.emails = []
    c.snippet = snippet
    c.category = category
    c.source = "test"
    return c


def test_site_probes_charge_the_total_pool_not_the_email_pool():
    """A site probe must not debit the registry's budget."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.03)
    route = _Route()
    tool = _tool(route, budget)

    async def scrape(url):
        payload, cost = await tool._route(
            "crawl4ai.web.scrape",
            body={"url": url, "format": "html"}, method="POST",
            max_cost=0.0005, pool="total",
        )
        return (payload or {}).get("html", ""), cost

    # What the tool must do: charge TOTAL.
    from tools.free_discovery import FreeDiscoveryTool as FT
    src = FT._emails_from_website.__code__
    pool_consts = [c for c in src.co_consts if c == "email"]
    assert not pool_consts, (
        "_emails_from_website must not charge the email pool — the registry "
        "needs that budget"
    )


def test_registry_runs_before_site_probes():
    """The registry must be attempted before any site scrape."""
    route = _Route(
        registry_by_domain={"good.com": ["sales@good.com"]},
        triage_by_domain={"good.com": 3, "bad.com": 0},
    )
    tool = _tool(route)

    cands = [_cand("good.com"), _cand("bad.com")]

    async def fake_site(domain):
        route.calls.append(("crawl4ai.web.scrape", "total"))
        return []

    async def fake_registry(domain):
        route.calls.append(("tomba.companies.emails.list", "email"))
        mails = route.registry_by_domain.get(domain, [])
        return mails

    tool._emails_from_website = fake_site
    tool._emails_from_registry = fake_registry

    async def triage(domain):
        route.calls.append(("tomba.companies.emails.count", "total"))
        return route.triage_by_domain.get(domain, 0)

    tool._email_triage = triage

    asyncio.run(tool._enrich_emails(cands))

    endpoints = [c[0] for c in route.calls]
    assert endpoints.count("tomba.companies.emails.list") == 1, \
        "the registry must be tried for the domain triage flagged"
    registry_idx = endpoints.index("tomba.companies.emails.list")
    scrape_idx = endpoints.index("crawl4ai.web.scrape")
    assert registry_idx < scrape_idx, \
        "the registry must run BEFORE the site probes"


def test_registry_result_lands_on_the_candidate():
    """The address the registry returns must reach the candidate."""
    route = _Route(
        registry_by_domain={"good.com": ["sales@good.com"]},
        triage_by_domain={"good.com": 3},
    )
    tool = _tool(route)
    cands = [_cand("good.com")]

    async def fake_site(domain):
        return []

    async def fake_registry(domain):
        return route.registry_by_domain.get(domain, [])

    async def triage(domain):
        return route.triage_by_domain.get(domain, 0)

    tool._emails_from_website = fake_site
    tool._emails_from_registry = fake_registry
    tool._email_triage = triage

    asyncio.run(tool._enrich_emails(cands))

    assert cands[0].email == "sales@good.com"
    assert cands[0].emails == ["sales@good.com"]


def test_triage_only_domain_falls_back_to_the_site():
    """A domain the triage did NOT flag still gets the cheap site probe."""
    route = _Route(triage_by_domain={"bad.com": 0})
    tool = _tool(route)
    cands = [_cand("bad.com")]

    async def fake_site(domain):
        route.calls.append(("crawl4ai.web.scrape", "total"))
        return ["hi@bad.com"]

    async def fake_registry(domain):
        route.calls.append(("tomba.companies.emails.list", "email"))
        return []

    async def triage(domain):
        return 0

    tool._emails_from_website = fake_site
    tool._emails_from_registry = fake_registry
    tool._email_triage = triage

    asyncio.run(tool._enrich_emails(cands))

    assert cands[0].email == "hi@bad.com"
    assert not any(c[0] == "tomba.companies.emails.list" for c in route.calls), \
        "the registry must NOT be spent on a domain the triage says has no address"
