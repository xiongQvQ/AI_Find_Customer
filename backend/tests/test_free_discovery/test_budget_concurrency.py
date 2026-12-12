"""The hunt budget ceiling must hold under concurrency.

Measured failure (2026-11-29): a hunt with a $0.05 ceiling spent $0.057148
on treg — 14.3% over. The cause was a check-then-act race:

    allow()   -> only INSPECTS the ledger, does not spend
    ...       -> await the HTTP request (60ms+)
    charge()  -> finally records the real cost

Six concurrent site probes all passed `allow()` before the first response
landed, so each one went on to spend. The ceiling was advisory, not a
ceiling.

The fix reserves the worst-case cost BEFORE the request and settles it
with the real bill afterwards, so a concurrent caller must fit in
``limit - spent - reserved``.
"""
import asyncio

import pytest

from tools.free_discovery import Budget


def test_concurrent_reservations_cannot_exceed_the_ceiling():
    """20 concurrent callers, $0.01 each, $0.05 ceiling -> at most 5 proceed."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.0)

    # Every caller reserves first, then "spends" — exactly the sequence
    # the routed calls perform.
    async def one_call():
        if not budget.reserve(0.01):
            return False
        await asyncio.sleep(0)  # yield, like awaiting the HTTP response
        budget.settle(0.01, 0.01)
        return True

    async def main():
        return await asyncio.gather(*[one_call() for _ in range(20)])

    results = asyncio.run(main())
    assert sum(results) == 5, "exactly 5 calls may fit in a $0.05 ceiling"
    assert budget.total_spent == pytest.approx(0.05)
    assert budget.total_spent <= budget.limit_usd


def test_allow_alone_does_not_spend():
    """`allow()` must not move the ledger — only reserve/settle do."""
    budget = Budget(limit_usd=0.05)
    assert budget.allow(0.01) is True
    assert budget.total_spent == 0.0
    assert budget.total_committed == 0.0


def test_reservation_blocks_the_next_caller():
    """An in-flight reservation must be visible to the next caller."""
    budget = Budget(limit_usd=0.05)
    assert budget.reserve(0.04) is True
    # 0.05 - 0.04 = 0.01 left, so a 0.02 call must be refused.
    assert budget.reserve(0.02) is False
    assert budget.reserve(0.01) is True


def test_settle_returns_the_unused_reservation():
    """The cap is a worst case; the real cost is usually lower."""
    budget = Budget(limit_usd=0.05)
    budget.reserve(0.01)
    budget.settle(0.01, 0.00025)
    assert budget.total_spent == pytest.approx(0.00025)
    # The unused $0.00975 must be available again.
    assert budget.remaining() == pytest.approx(0.05 - 0.00025)


def test_release_returns_the_whole_reservation():
    """A call that never happened must cost nothing."""
    budget = Budget(limit_usd=0.05)
    budget.reserve(0.02)
    budget.release(0.02)
    assert budget.total_spent == 0.0
    assert budget.total_committed == 0.0
    assert budget.remaining() == pytest.approx(0.05)


def test_email_pool_is_still_a_sub_limit_of_the_total():
    """The email ceiling cannot be exceeded by borrowing from the total."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.03)
    assert budget.reserve(0.03, pool="email") is True
    # Email pool full even though $0.02 of the total ceiling is still free.
    assert budget.reserve(0.001, pool="email") is False


def test_total_ceiling_wins_over_a_loose_email_pool():
    """A call must fit the total ceiling too, not just its own pool."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.10)
    assert budget.reserve(0.04, pool="email") is True
    # The email pool has room, the total ceiling does not.
    assert budget.reserve(0.02, pool="email") is False


def test_concurrent_email_verifications_stay_in_the_email_pool():
    """The email pool has the same race as the total pool."""
    budget = Budget(limit_usd=0.05, email_limit_usd=0.03)

    async def one_verify():
        if not budget.reserve(0.01, pool="email"):
            return False
        await asyncio.sleep(0)
        budget.settle(0.01, 0.007, pool="email")
        return True

    async def main():
        return await asyncio.gather(*[one_verify() for _ in range(10)])

    results = asyncio.run(main())
    assert sum(results) == 3, "at most 3 verifications fit in a $0.03 pool"
    assert budget.email_spent_usd <= 0.03


def test_remaining_reflects_reservations():
    """`remaining()` is what the logs report — it must include in-flight."""
    budget = Budget(limit_usd=0.05)
    budget.reserve(0.03)
    assert budget.remaining() == pytest.approx(0.02)
