"""Email verification must spend from the hunt-wide budget.

Verification via treg is the most expensive call in the pipeline (an
SMTP-level check vs a $0.0002 search probe). It used to call treg with
no ceiling at all, so a hunt that extracted many leads could drain the
account balance on verification alone.

These tests use the REAL ``tools.free_discovery.Budget`` rather than a
stub. An earlier stub diverged from production semantics — it treated a
zero limit as "no budget" while production treats it as "unlimited" —
and that divergence hid the bug below for a whole test cycle.
"""
import pytest

import tools.email_verifier as ev
from tools.email_verifier import EmailVerifierTool
from tools.free_discovery import Budget


def _settings(reserve_cost: float = 0.0):
    return type("S", (), {
        "treg_api_key": "key",
        "treg_base_url": "https://treg.to",
        "treg_email_verify_max_cost": 0.01,
        "treg_email_verify_reserve_cost": reserve_cost,
        "treg_email_verify_strict": False,
    })()


@pytest.mark.asyncio
async def test_verification_is_skipped_when_email_budget_exhausted(monkeypatch):
    """A PAID verification must not be made when the pool cannot fit it."""
    # A $0.01 reservation against a $0.005 pool -> refused before the call.
    budget = Budget(limit_usd=0.05, email_limit_usd=0.005)
    calls = []

    async def _fake_verify(*a, **kw):
        calls.append(a)
        return None

    monkeypatch.setattr(ev, "_treg_verify", _fake_verify)
    monkeypatch.setattr(ev, "get_settings", lambda: _settings(reserve_cost=0.01))

    result = await EmailVerifierTool(budget=budget).verify("someone@example.com")

    assert calls == [], "treg must NOT be called when the email budget is exhausted"
    # Falls back to MX, so the result is still usable — just not treg-backed.
    assert result.get("verification_source") != "treg"


@pytest.mark.asyncio
async def test_budget_guard_trips_after_the_pool_drains(monkeypatch):
    """After enough PAID verifications the pool must stop further spend."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.012)
    calls = []

    async def _fake_verify(email, api_key, base_url, max_cost, budget=None):
        calls.append(email)
        return ({"output": {"status": "valid"}, "raw": {"mx_record": "mx.example.com"}}, 0.007)

    monkeypatch.setattr(ev, "_treg_verify", _fake_verify)
    monkeypatch.setattr(ev, "get_settings", lambda: _settings(reserve_cost=0.01))

    tool = EmailVerifierTool(budget=budget)
    await tool.verify("a@example.com")
    assert len(calls) == 1

    # Pool now holds $0.005 — the next $0.01 request must be refused.
    await tool.verify("b@example.com")
    assert len(calls) == 1, "second verification must be blocked by the pool"


@pytest.mark.asyncio
async def test_verification_charges_the_email_pool(monkeypatch):
    """The pool must be debited with what treg actually billed."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.05)

    async def _fake_verify(email, api_key, base_url, max_cost, budget=None):
        return ({"output": {"status": "valid"}, "raw": {"mx_record": "mx.example.com"}}, 0.007)

    monkeypatch.setattr(ev, "_treg_verify", _fake_verify)
    monkeypatch.setattr(ev, "get_settings", lambda: _settings(reserve_cost=0.01))

    result = await EmailVerifierTool(budget=budget).verify("someone@example.com")

    assert result.get("verification_source") == "treg"
    assert budget.email_spent_usd == pytest.approx(0.007)
    assert budget.remaining("email") == pytest.approx(0.05 - 0.007)


@pytest.mark.asyncio
async def test_no_budget_means_no_guard(monkeypatch):
    """Without a budget the tool must behave exactly as before."""
    calls = []

    async def _fake_verify(*a, **kw):
        calls.append(a)
        return None

    monkeypatch.setattr(ev, "_treg_verify", _fake_verify)
    monkeypatch.setattr(ev, "get_settings", _settings)

    await EmailVerifierTool().verify("someone@example.com")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_free_endpoint_does_not_falsely_exhaust_the_pool(monkeypatch):
    """Reserving the $0.01 worst case for a FREE endpoint rejected valid addresses.

    `treg.people.email.verify` measured $0.000000 on every live call
    (2026-11-29, 4/4 addresses). A hunt logged "email budget exhausted
    ($0.0211 left)" and discarded four good addresses, because each call
    reserved $0.01 from a pool with only $0.0211 left — two calls fit,
    the third did not. The reservation must use the MEASURED price.
    """
    budget = Budget(limit_usd=0.05, email_limit_usd=0.03)
    # Pretend one registry lookup already spent $0.0089 of the pool.
    budget.charge(0.0089, pool="email")
    calls = []

    async def _fake_verify(email, api_key, base_url, max_cost, budget=None):
        calls.append(email)
        return ({"output": {"status": "valid"}, "raw": {"mx_record": "mx"}}, 0.0)

    monkeypatch.setattr(ev, "_treg_verify", _fake_verify)
    monkeypatch.setattr(ev, "get_settings", lambda: _settings(reserve_cost=0.0))

    tool = EmailVerifierTool(budget=budget)
    for email in ("a@example.com", "b@example.com", "c@example.com", "d@example.com"):
        await tool.verify(email)

    assert len(calls) == 4, (
        "a free verification must not be blocked by a pool that still has "
        "room — the reservation must use the measured price, not the cap"
    )


@pytest.mark.asyncio
async def test_reservation_is_returned_when_the_call_never_happens(monkeypatch):
    """A failed treg call must hand the reservation back, not burn it."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.05)

    async def _fake_verify(*a, **kw):
        return None  # transport failure -> None

    monkeypatch.setattr(ev, "_treg_verify", _fake_verify)
    monkeypatch.setattr(ev, "get_settings", lambda: _settings(reserve_cost=0.01))

    await EmailVerifierTool(budget=budget).verify("someone@example.com")

    assert budget.email_reserved_usd == pytest.approx(0.0)
    assert budget.email_spent_usd == pytest.approx(0.0)
    assert budget.remaining("email") == pytest.approx(0.05)
