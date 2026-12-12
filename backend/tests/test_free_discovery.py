"""Tests for the free-source discovery layer.

The network is stubbed at the ``_route`` boundary so these run offline and
assert the contract that matters:

* zero-first source ordering (free endpoints before paid ones),
* the hard per-hunt budget ceiling,
* no fallback to a paid provider when free sources come up dry,
* correct Volza slug selection for the electrolysis foot-bath keywords,
* correct device-keyword semantics (no spa-service noise),
* domain-matched e-mail extraction.
"""

from __future__ import annotations

import pytest

from tools.free_discovery import (
    Budget,
    FreeDiscoveryTool,
    _company_from_title,
    _extract_emails,
    _is_junk_domain,
    _is_marketplace,
    _is_relevant_device_company,
    _keyword_core,
    _keyword_phrases,
    _word_in,
    _normalize_domain,
    _volza_slugs_for,
    cities_for_country,
)


class _Settings:
    """Minimal settings stub — every attribute the tool reads."""

    treg_api_key = "test-token"
    treg_base_url = "https://treg.to"
    free_discovery_max_cost_per_hunt = 0.05
    free_discovery_max_cost_per_call = 0.003
    free_discovery_email_max_cost = 0.03
    free_discovery_email_max_cost_per_call = 0.01
    free_discovery_limit = 25
    free_discovery_use_companies = True
    free_discovery_use_serp = True
    free_discovery_use_maps = True
    free_discovery_use_directories = True
    free_discovery_use_exhibitors = True
    free_discovery_use_customs = True


# ── pure helpers ───────────────────────────────────────────────────────────


def test_normalize_domain_strips_scheme_www_and_path():
    assert _normalize_domain("https://WWW.Hymbas.com/x?y=1") == "hymbas.com"
    assert _normalize_domain("  http://foo.co.uk/  ") == "foo.co.uk"
    assert _normalize_domain("") == ""


def test_junk_domains_are_rejected():
    assert _is_junk_domain("w3.org") is True
    assert _is_junk_domain("sentry.io") is True
    assert _is_junk_domain("schema.org") is True
    assert _is_junk_domain("amazon.com") is True
    assert _is_junk_domain("hymbas.com") is False
    assert _is_junk_domain("") is True
    assert _is_junk_domain("localhost") is True


def test_marketplace_hosts_are_detected():
    assert _is_marketplace("www.amazon.com") is True
    assert _is_marketplace("shop.example.com") is False


def test_extract_emails_keeps_only_domain_matches_and_prefers_generic():
    text = "mail SALES@Hymbas.com or bob@other.com or info@hymbas.com or x@sub.hymbas.com"
    mails = _extract_emails(text, "hymbas.com")
    assert "sales@hymbas.com" in mails
    assert "info@hymbas.com" in mails
    assert "bob@other.com" not in mails          # different domain
    assert "x@sub.hymbas.com" in mails           # subdomain counts
    # Generic mailboxes (info@, sales@, ...) rank ahead of personal ones.
    assert mails.index("sales@hymbas.com") < mails.index("x@sub.hymbas.com")
    assert mails.index("info@hymbas.com") < mails.index("x@sub.hymbas.com")


def test_cities_for_country_known_and_unknown():
    assert cities_for_country("US")[0] == "Miami, FL"
    assert cities_for_country("us")[0] == "Miami, FL"
    assert cities_for_country("ZZ") == []
    assert cities_for_country("") == []


def test_company_from_title_strips_suffixes():
    assert _company_from_title(
        "ReviveCleansePRO Ionic Detox Foot Bath - Body Balance System", "bodybalancesystemonline.com"
    ) == "ReviveCleansePRO Ionic Detox Foot Bath"
    assert _company_from_title("Ionic foot bath | Amazon.com", "amazon.com") == "Ionic foot bath"
    assert _company_from_title("", "foo.com") == "foo.com"


# ── device semantics: the whole point of the keyword fix ───────────────────


def test_relevant_device_company_accepts_device_sellers():
    assert _is_relevant_device_company(
        "Aqua Chi Foot Bath", "detox foot spa, bath detox foot ionic", "aquachifootbath.com"
    ) is True
    assert _is_relevant_device_company(
        "Rexcon", "major distributor of A-Justa-Foot", "rexcon.com.au"
    ) is True


def test_relevant_device_company_rejects_spa_services():
    # A massage parlour that happens to say "foot spa" is not a buyer.
    assert _is_relevant_device_company(
        "Relax Massage Parlour", "we offer foot spa and pedicure treatments", "relax.com"
    ) is False
    assert _is_relevant_device_company(
        "Electrolysis Hair Removal Studio", "permanent hair removal electrolysis", "studio.com"
    ) is False


def test_relevant_device_company_requires_some_signal():
    assert _is_relevant_device_company("Acme Corp", "we make industrial widgets", "acme.com") is False


# ── keywords are variables: the same code must work for any product ───────


def test_keyword_core_strips_buyer_role_and_generic_nouns():
    assert _keyword_core("ionic cleanse foot bath machine") == [
        "ionic", "cleanse", "foot", "bath",
    ]
    assert _keyword_core("solar inverter distributor") == ["solar", "inverter"]
    assert _keyword_core("herbal supplement wholesaler") == ["herbal", "supplement"]


def test_keyword_phrases_are_ordered_most_specific_first():
    assert _keyword_phrases("ionic cleanse foot bath machine")[0] == "ionic cleanse foot bath"
    assert _keyword_phrases("solar inverter") == ["solar inverter"]


def test_fragments_are_derived_from_the_keyword_not_hardcoded():
    """The structured search must query whatever product was asked for."""
    assert FreeDiscoveryTool._fragments_for("solar inverter") == ["solar inverter"]
    assert FreeDiscoveryTool._fragments_for("herbal supplement") == ["herbal supplement"]
    # A foot-bath keyword still resolves to foot-bath fragments.
    assert "foot detox" in FreeDiscoveryTool._fragments_for("foot detox machine")


def test_relevance_filter_follows_the_given_keyword():
    """Same text, different product keyword -> different verdict."""
    assert _is_relevant_device_company(
        "Acme Solar", "we wholesale pv inverters", "acmesolar.com", "solar inverter"
    ) is True
    # That solar company is irrelevant when we hunt foot baths. The
    # structured-company source passes require_product=True, so a bare
    # "wholesale" cannot carry a record that never names the product.
    assert _is_relevant_device_company(
        "Acme Solar", "we wholesale pv inverters", "acmesolar.com",
        "ionic cleanse foot bath", require_product=True,
    ) is False
    # Pre-filtered sources (web search / Maps) keep the looser rule, but
    # the service-noise guard still fires.
    assert _is_relevant_device_company(
        "Acme Solar", "we wholesale pv inverters", "acmesolar.com",
        "ionic cleanse foot bath",
    ) is True


def test_require_product_blocks_buyer_role_only_records():
    """A company record that only says 'wholesale' is not a product match."""
    assert _is_relevant_device_company(
        "Acme Trading", "we wholesale consumer goods", "acmetrading.com",
        "ionic cleanse foot bath", require_product=True,
    ) is False
    assert _is_relevant_device_company(
        "Acme Trading", "we wholesale ionic cleanse foot baths", "acmetrading.com",
        "ionic cleanse foot bath", require_product=True,
    ) is True


def test_relevance_filter_rejects_service_noise_for_other_products():
    assert _is_relevant_device_company(
        "Nail Bar", "we do pedicure and massage treatments", "nailbar.com", "foot detox machine"
    ) is False


def test_volza_slug_falls_back_to_generic_slugify_for_unknown_products():
    """A product we never measured must still produce a usable slug."""
    slugs = _volza_slugs_for("solar inverter distributor")
    assert "solar-inverter" in slugs
    # And the foot-bath table still wins for the foot-bath product.
    assert _volza_slugs_for("detox footspa")[0] == "detox-foot-bath"


# ── relevance filter: the real-world cases that were measured ─────────────


# (name, description, expected_relevant) — captured from live runs.
_FOOTBATH_CASES = [
    ("The ionSpa", "Discover ionSpa's trusted ionic foot baths for natural detox and energy balance. Over 25 years of innovation.", True),
    ("body balance system", "Body Balance System is a family run manufacturer of high end wellness products. We specialize in ionic foot bath machines.", True),
    ("Aqua Chi Foot Bath", "detox foot spa, bath detox foot ionic", True),
    ("Hymbas", "OPTIMUM Detox Footbath | Ionic Technology | Distributor - Detox Footbath Units (USA made)", True),
    ("GR8 Solutions", "Ion Cleanse Detox Footbaths - the Ion Cleanse creates precisely the same environment as the walk along the beach", True),
    ("Aqua Chi Machine", "Premium Ionic Detox Foot Bath for Home Use - Discover the ultimate ionic foot detox system", True),
    ("Better Health Company", "That's why our Ionic Cleanse Foot Bath kits are complete and ready to use.", True),
    ("Rexcon", "major distributor of A-Justa-Foot ion cleansing foot bath units", True),
    ("Carpet Cleanse", "carpet cleanse if a professional carpet & upholstery cleaning company serving manhattan, ks & surrounding areas", False),
    ("showerbouquet.com", "discover xl bath sponge pouf sets with plush mesh loofahs - exfoliate & cleanse with soothing luffa", False),
    ("Ionic Epic simply FABRIC footwear", "leave no footprint! organic-vegan-biodegradable-sustainable footwear", False),
    ("the goddess and the moon", "psychic readings, tish owen, metaphysical, classes, ionic foot spa, oxygen bar, past life regression", False),
    ("inner peace and wellness center", "We offer Infrared sauna and ionic foot detox treatments. Listed are some products for sale.", False),
    ("Renew Wellness Spa", "renew wellness spa is a holistic beauty and wellness day spa company based in memphis", False),
    ("Water HealthHolistic Service Center", "holistic wellness nutrition health formula reflexology foot massage alkaline oxygen", False),
    ("Nail Bar NYC", "manicure pedicure and spa treatments", False),
]


@pytest.mark.parametrize("name,description,expected", _FOOTBATH_CASES)
def test_footbath_relevance_on_real_live_samples(name, description, expected):
    """Real candidates from a live run — keep them all, drop the noise."""
    assert _is_relevant_device_company(
        name, description, "example-site.com", "ionic cleanse foot bath",
        require_product=True,
    ) is expected


def test_footprint_is_not_a_foot():
    """'footprint'/'footwear' must not count as 'foot'."""
    assert _word_in("leave no footprint! sustainable footwear", "foot") is False
    assert _word_in("we sell the foot bath unit", "foot") is True
    # A compound still counts: "footbath" IS a foot bath.
    assert _word_in("Detox Footbath Units", "foot") is True
    assert _word_in("Detox Footbaths", "bath") is True


def test_service_noise_plural_forms_are_caught():
    """'treatments' must match the 'treatment' marker, 'saunas' the 'sauna'."""
    assert _word_in("we offer sauna treatments", "sauna") is True
    assert _word_in("we offer sauna treatments", "treatment") is True
    assert _word_in("we offer sauna treatments", "treatments") is True


def test_service_noise_words_are_defined_once():
    """A duplicated module-level list would silently shadow the real one."""
    import tools.free_discovery as mod
    src = open(mod.__file__).read()
    assert src.count("SERVICE_NOISE_WORDS: tuple[str, ...] = (") == 1
    assert "sauna" in mod.SERVICE_NOISE_WORDS
    assert "treatment" in mod.SERVICE_NOISE_WORDS


# ── hunt-level budget: one ceiling for the whole hunt, two pools ───────────


def test_budget_pools_are_independent():
    """The email ceiling must not eat the discovery ceiling (and vice versa)."""
    from tools.free_discovery import Budget
    b = Budget(limit_usd=0.05, email_limit_usd=0.03)
    b.charge(0.02, "email")
    b.charge(0.02, "total")
    assert b.spent_usd == 0.02
    assert b.email_spent_usd == 0.02
    assert b.total_spent == 0.04
    # 0.02 + 0.0089 still fits both pools
    assert b.allow(0.0089, "email") is True
    assert b.allow(0.0089, "total") is True


def test_email_pool_ceiling_blocks_expensive_registry_calls():
    """Once the email ceiling is hit, the $0.0089 registry call must not run."""
    from tools.free_discovery import Budget
    b = Budget(limit_usd=0.05, email_limit_usd=0.01)
    b.charge(0.01, "email")
    assert b.allow(0.0089, "email") is False
    # discovery is still allowed
    assert b.allow(0.0002, "total") is True


def test_hunt_budget_is_shared_across_rounds():
    """The same hunt_id must get the SAME Budget object on every round.

    A per-round budget would authorise max_rounds x the ceiling and blow
    through the account balance.
    """
    from tools.free_discovery import get_hunt_budget, release_hunt_budget
    try:
        b1 = get_hunt_budget("hunt-abc", limit_usd=0.05, email_limit_usd=0.03)
        b1.charge(0.04, "total")
        b2 = get_hunt_budget("hunt-abc", limit_usd=0.05, email_limit_usd=0.03)
        assert b2 is b1
        assert b2.spent_usd == 0.04
        assert round(b2.remaining(), 6) == 0.01
        # a different hunt gets its own budget
        b3 = get_hunt_budget("hunt-xyz", limit_usd=0.05, email_limit_usd=0.03)
        assert b3 is not b1
    finally:
        release_hunt_budget("hunt-abc")
        release_hunt_budget("hunt-xyz")


def test_hunt_budget_ceiling_blocks_further_spend():
    """Once the hunt ceiling is hit, later rounds must not spend more."""
    from tools.free_discovery import get_hunt_budget, release_hunt_budget
    try:
        b = get_hunt_budget("hunt-cap", limit_usd=0.01, email_limit_usd=0.01)
        b.charge(0.01, "total")
        assert b.allow(0.0002, "total") is False
    finally:
        release_hunt_budget("hunt-cap")


# ── Volza slug selection ───────────────────────────────────────────────────


def test_volza_slug_prefers_device_specific_slugs():
    assert _volza_slugs_for("ionic cleanse")[0] == "ion-cleanse"
    assert _volza_slugs_for("ion cleanse machine")[0] == "ion-cleanse"
    assert _volza_slugs_for("foot detox machine")[0] == "foot-detox-machine"
    assert _volza_slugs_for("detox foot spa")[0] == "detox-foot-bath"


def test_volza_slug_token_overlap_for_free_text():
    slugs = _volza_slugs_for("ionic cleanse foot bath")
    assert "ion-cleanse" in slugs
    assert "ionic-foot-bath" in slugs
    # The noisy catch-all must be absent entirely for a device keyword.
    assert "foot-bath" not in slugs
    assert "foot-bath-machine" in slugs


def test_volza_slug_never_returns_generic_first():
    for kw in ("ionic foot bath", "foot detox machine", "ion cleanse"):
        assert _volza_slugs_for(kw)[0] != "foot-bath"


# ── budget ─────────────────────────────────────────────────────────────────


def test_budget_blocks_calls_over_the_ceiling():
    b = Budget(limit_usd=0.01)
    assert b.allow(0.005) is True
    b.charge(0.005)
    assert b.allow(0.005) is True
    b.charge(0.005)
    assert b.allow(0.005) is False
    assert b.remaining() == pytest.approx(0.0)


def test_budget_unlimited_when_limit_zero():
    b = Budget(limit_usd=0.0)
    b.charge(1.0)
    assert b.allow(1.0) is True


# ── the tool ───────────────────────────────────────────────────────────────


def _tool(monkeypatch, responses, budget=None):
    tool = FreeDiscoveryTool(_Settings(), budget=budget)
    calls: list[tuple[str, float]] = []

    async def fake_route(endpoint, *, params=None, body=None, method="GET",
                         max_cost=None, budget=None, pool="total"):
        calls.append((endpoint, max_cost))
        payload = responses.get(endpoint)
        if payload is None:
            return None, 0.0
        if callable(payload):
            return payload(params, body), 0.0
        return payload, 0.0

    monkeypatch.setattr(tool, "_route", fake_route)
    return tool, calls


def _dry_sources(monkeypatch, tool, skip: tuple[str, ...] = ()):
    """Silence the noisy sources. Names in ``skip`` keep the real implementation."""
    async def dry(*a, **k):
        return []
    for name in ("_source_company_db", "_source_serp_vendors", "_source_customs",
                 "_source_local", "_source_directory", "_source_exhibitors"):
        if name in skip:
            continue
        monkeypatch.setattr(tool, name, dry)


@pytest.mark.asyncio
async def test_discover_uses_free_endpoints_first(monkeypatch):
    """The discover() orchestration must reach the router via a free source."""
    responses = {
        "tomba.companies.search.reveal": {
            "data": {"companies": [
                {"name": "Aqua Chi Foot Bath", "website_url": "aquachifootbath.com",
                 "country": "US", "state": "Colorado", "city": "Longmont",
                 "description": "detox foot spa, bath detox foot ionic",
                 "total_emails": 1},
            ]},
        },
    }
    tool, calls = _tool(monkeypatch, responses)

    # Silence every source except the structured company search, which keeps
    # its real implementation so it actually reaches the router.
    _dry_sources(monkeypatch, tool, skip=("_source_company_db",))
    monkeypatch.setattr(tool, "_email_triage", lambda d: _zero())
    monkeypatch.setattr(tool, "_emails_from_website", lambda d: _zero())

    results = await tool.discover("ionic cleanse foot bath", country="US")

    assert results[0]["title"] == "Aqua Chi Foot Bath"
    assert results[0]["link"] == "https://aquachifootbath.com"
    assert results[0]["snippet"]
    # The structured company search is the free core — it must be called.
    assert "tomba.companies.search.reveal" in [c[0] for c in calls]
    # And it must never have been the paid name= variant.
    assert "treg.companies.search" not in [c[0] for c in calls]


async def _one_company():
    from tools.free_discovery import Candidate
    return [Candidate(
        company="Aqua Chi Foot Bath", website="https://aquachifootbath.com",
        domain="aquachifootbath.com", country="US", source="free_companies",
        snippet="detox foot spa, bath detox foot ionic",
    )]


async def _zero():
    return 0


@pytest.mark.asyncio
async def test_discover_returns_empty_when_all_sources_dry(monkeypatch):
    """No free result must never trigger a paid fallback."""
    tool, calls = _tool(monkeypatch, {})
    _dry_sources(monkeypatch, tool)

    results = await tool.discover("ionic cleanse foot bath", country="US")

    assert results == []
    paid = [c for c in calls if c[0] in {
        "treg.people.search", "treg.web.search", "hunter.companies.emails",
        "treg.companies.search",
    }]
    assert paid == []


@pytest.mark.asyncio
async def test_budget_ceiling_stops_further_calls(monkeypatch):
    """The real _route must refuse a call that would exceed the ceiling.

    This exercises the actual gate (not a stubbed _route), so we stub the
    HTTP client instead and assert no request ever leaves the process.
    """
    tool = FreeDiscoveryTool(_Settings(), budget=Budget(limit_usd=0.0001))

    requested: list[str] = []

    class _Resp:
        status_code = 200
        headers = {"X-Treg-Cost-Micro": "0"}
        text = "{}"

        def json(self):
            return {}

    class _Client:
        async def request(self, method, url, headers=None, params=None, json=None):
            requested.append(url)
            return _Resp()

    async def fake_client():
        return _Client()

    monkeypatch.setattr(tool, "_get_client", fake_client)

    # cap 0.01 > remaining budget 0.0001 → must be refused before any HTTP.
    payload, cost = await tool._route(
        "tomba.companies.emails.list", params={"domain": "x.com"}, max_cost=0.01
    )
    assert payload is None
    assert cost == 0.0
    assert requested == []

    # A call within the ceiling is allowed through.
    payload, cost = await tool._route(
        "tomba.companies.emails.count", params={"domain": "x.com"}, max_cost=0.00005
    )
    assert payload == {}
    assert len(requested) == 1


@pytest.mark.asyncio
async def test_email_prefers_website_scrape_over_paid_route(monkeypatch):
    tool, calls = _tool(monkeypatch, {})

    async def triage(domain):
        return 5
    async def site(domain):
        return ["sales@acme.com"]
    async def registry(domain):
        raise AssertionError("paid route must not run when the site yielded an address")

    monkeypatch.setattr(tool, "_email_triage", triage)
    monkeypatch.setattr(tool, "_emails_from_website", site)
    monkeypatch.setattr(tool, "_emails_from_registry", registry)

    from tools.free_discovery import Candidate
    cand = Candidate(company="Acme", domain="acme.com", website="https://acme.com")
    mail = await tool._enrich_email(cand)

    assert mail == "sales@acme.com"
    assert "sales@acme.com" in cand.snippet
    assert "Contact e-mail" in cand.snippet


@pytest.mark.asyncio
async def test_email_falls_back_to_paid_route_only_after_cheap_paths(monkeypatch):
    tool, calls = _tool(monkeypatch, {})

    async def triage(domain):
        return 5
    async def site(domain):
        return []
    async def registry(domain):
        return ["known@acme.com"]

    monkeypatch.setattr(tool, "_email_triage", triage)
    monkeypatch.setattr(tool, "_emails_from_website", site)
    monkeypatch.setattr(tool, "_emails_from_registry", registry)

    from tools.free_discovery import Candidate
    cand = Candidate(company="Acme", domain="acme.com")
    assert await tool._enrich_email(cand) == "known@acme.com"


@pytest.mark.asyncio
async def test_email_skips_paid_route_when_triage_finds_nothing(monkeypatch):
    tool, calls = _tool(monkeypatch, {})

    async def triage(domain):
        return 0
    async def site(domain):
        return []
    async def registry(domain):
        raise AssertionError("paid route must not run when triage is empty")

    monkeypatch.setattr(tool, "_email_triage", triage)
    monkeypatch.setattr(tool, "_emails_from_website", site)
    monkeypatch.setattr(tool, "_emails_from_registry", registry)

    from tools.free_discovery import Candidate
    cand = Candidate(company="Acme", domain="acme.com")
    assert await tool._enrich_email(cand) == ""


# ── Volza markdown parsing ─────────────────────────────────────────────────


def test_parse_volza_extracts_company_and_shipment_stats():
    md = """
## Foot bath buyers — fact sheet

### LAARCOURIER EXPRESS S A

Last active April 2024

**305**import shipments of foot bath

**36**suppliers in 2 countries

#### Recent shipments
"""
    rows = FreeDiscoveryTool._parse_volza(md, "foot-bath-machine", "foot detox machine")
    assert len(rows) == 1
    assert rows[0].company == "LAARCOURIER EXPRESS S A"
    assert "305 import shipment" in rows[0].snippet
    assert "36 supplier" in rows[0].snippet
    assert "Last active April 2024" in rows[0].snippet
    assert rows[0].source == "free_customs"


def test_parse_volza_handles_singular_supplier():
    md = """
### TOO BONANZA TRADING

**7**import shipments of ion cleanse

**1**supplier in 1 country
"""
    rows = FreeDiscoveryTool._parse_volza(md, "ion-cleanse", "ionic cleanse")
    assert rows[0].company == "TOO BONANZA TRADING"
    assert "7 import shipment" in rows[0].snippet


def test_parse_directory_markdown_pairs_names_with_websites():
    md = """
#### Cliniko

https://www.cliniko.com/ Cliniko is a complete practice management application

#### Bailey Instruments

https://baileyinstruments.co.uk/ Bailey Instruments has supplied podiatry
"""
    rows = FreeDiscoveryTool._parse_directory_markdown(md, "ionic cleanse")
    names = {r.company for r in rows}
    assert "Cliniko" in names
    cliniko = next(r for r in rows if r.company == "Cliniko")
    assert cliniko.domain == "cliniko.com"
    assert cliniko.website == "https://www.cliniko.com/"


def test_parse_directory_markdown_skips_junk_domains():
    md = """
#### Tracker

https://www.w3.org/tracker something
"""
    rows = FreeDiscoveryTool._parse_directory_markdown(md, "ionic cleanse")
    assert rows and rows[0].domain == ""
    assert rows[0].website == ""


# ── structured company search parsing ──────────────────────────────────────


@pytest.mark.asyncio
async def test_company_db_maps_rows_to_candidates(monkeypatch):
    payload = {
        "data": {"companies": [
            {
                "name": "Aqua Chi Foot Bath", "website_url": "aquachifootbath.com",
                "country": "US", "state": "Colorado", "city": "Longmont",
                "street_address": "1416 Clover Creek Dr",
                "industry": "Wellness", "company_size": "1-10",
                "description": "detox foot spa, bath detox foot ionic",
                "total_emails": 1,
            },
            {
                # A massage parlour — must be filtered out.
                "name": "Relax Spa", "website_url": "relaxspa.com",
                "country": "US", "description": "foot spa and pedicure massage salon",
            },
        ]},
    }
    tool, calls = _tool(monkeypatch, {"tomba.companies.search.reveal": payload})
    rows = await tool._source_company_db("ionic cleanse foot bath", "US", ["foot detox"])
    assert len(rows) == 1
    row = rows[0]
    assert row.company == "Aqua Chi Foot Bath"
    assert row.domain == "aquachifootbath.com"
    assert row.country == "US"
    assert "Longmont" in row.address
    assert "1 known e-mail" in row.evidence
    assert calls[0][0] == "tomba.companies.search.reveal"
