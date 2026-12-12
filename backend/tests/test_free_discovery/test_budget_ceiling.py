"""The hunt budget must be a hard ceiling, not two independent ones.

The total pool (discovery probes) and the email pool (address resolution)
used to be checked independently, so one hunt could spend
``max_cost_per_hunt`` PLUS the whole email pool — $0.08 with the shipped
defaults. That is more than the account balance, and a real hunt drained
it. The email pool must be a sub-limit of the hunt-wide ceiling.
"""
import pytest

from tools.free_discovery import Budget


def test_email_pool_cannot_exceed_the_total_ceiling():
    budget = Budget(limit_usd=0.05, email_limit_usd=0.03)
    # Burn most of the total pool on discovery.
    budget.charge(0.048, "total")
    # The email pool still has $0.03 of headroom, but the hunt-wide
    # ceiling only has $0.002 left.
    assert budget.remaining("email") == pytest.approx(0.03)
    assert budget.remaining() == pytest.approx(0.002)
    assert budget.allow(0.01, "email") is False
    assert budget.allow(0.002, "email") is True


def test_total_pool_still_works():
    budget = Budget(limit_usd=0.05, email_limit_usd=0.03)
    assert budget.allow(0.04, "total") is True
    budget.charge(0.04, "total")
    assert budget.allow(0.02, "total") is False
    assert budget.allow(0.01, "total") is True


def test_email_pool_ceiling_still_applies():
    """The tighter email ceiling must still bind on its own."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.01)
    assert budget.allow(0.005, "email") is True
    budget.charge(0.008, "email")
    # Email pool exhausted ($0.01 limit) even though total has room.
    assert budget.allow(0.005, "email") is False
    assert budget.allow(0.005, "total") is True


def test_total_spend_never_exceeds_the_ceiling():
    """Simulate a mixed hunt: probes + site scrapes, in any order."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.03)
    spent = 0.0
    for cost, pool in [
        (0.00025, "total"), (0.00025, "total"), (0.00025, "email"),
        (0.00025, "email"), (0.00025, "email"), (0.0089, "email"),
        (0.00025, "total"), (0.00025, "total"),
    ]:
        if budget.allow(cost, pool):
            budget.charge(cost, pool)
            spent += cost
        else:
            break
    assert budget.total_spent <= 0.05 + 1e-9
    assert budget.total_spent == pytest.approx(spent)


def test_unlimited_pool_still_respects_the_ceiling():
    """email_limit_usd=0 means 'no separate email cap', not 'free money'."""
    budget = Budget(limit_usd=0.02, email_limit_usd=0.0)
    budget.charge(0.019, "total")
    assert budget.allow(0.005, "email") is False
    assert budget.allow(0.001, "email") is True
