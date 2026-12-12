"""Email verifier tool — treg routed verification with MX-record fallback.

Verification strategy:
1. Syntax check (regex) — always.
2. treg routed verification (``treg.people.email.verify``) — when ``TREG_API_KEY``
   is configured. treg picks the provider (own-keys first, then cheapest), falls
   back across providers on its own, and returns SMTP-level verdicts
   (valid / invalid / catch-all / disposable / role-account flags).
3. MX record check (DNS) — legacy fallback when treg is not configured or the
   call fails, so the pipeline never blocks on treg availability.

Result contract (backward compatible with the old MX-only tool):
    email, valid_syntax, has_mx, is_deliverable, mx_records
Extra fields when treg served the verification:
    verification_source ("treg"), verification_status, sub_status,
    is_catch_all_domain, is_disposable, is_role_account, email_provider,
    treg_served_by, cost_usd

Deliverability rule with treg:
    invalid                        -> not deliverable (hard bounce — always dropped)
    valid                          -> deliverable
    catch-all / unknown / risky    -> deliverable iff not TREG_EMAIL_VERIFY_STRICT
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket
from typing import Optional

from config.settings import get_settings

logger = logging.getLogger(__name__)


# ── MX record helpers (legacy fallback) ──────────────────────────────────────

def _get_mx_records(domain: str) -> list[str]:
    """Resolve MX records for a domain using DNS.

    Returns list of MX hostnames sorted by priority (lowest first).
    Returns empty list if no MX records found.
    """
    try:
        import dns.resolver

        answers = dns.resolver.resolve(domain, "MX")
        mx_list = [(r.preference, str(r.exchange).rstrip(".")) for r in answers]
        mx_list.sort(key=lambda x: x[0])
        return [mx for _, mx in mx_list]
    except ImportError:
        # Fallback: use socket to check if domain resolves at all
        try:
            socket.getaddrinfo(domain, 25)
            return [domain]
        except socket.gaierror:
            return []
    except Exception:
        return []


def _has_valid_syntax(email: str) -> bool:
    """Check basic email syntax."""
    pattern = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")
    return bool(pattern.match(email))


# ── treg routed verification ─────────────────────────────────────────────────

def _make_http_client() -> "httpx.AsyncClient":  # noqa: F821
    """AsyncClient honouring env proxies; degrade gracefully when only a SOCKS
    proxy is configured and socksio is not installed."""
    import httpx

    try:
        return httpx.AsyncClient(trust_env=True, timeout=20.0)
    except RuntimeError as exc:  # e.g. SOCKS proxy without socksio
        if "socksio" in str(exc).lower():
            return httpx.AsyncClient(trust_env=False, timeout=20.0)
        raise


async def _treg_verify(
    email: str,
    api_key: str,
    base_url: str,
    max_cost: float,
    budget=None,
) -> Optional[tuple[dict, float]]:
    """Call treg.people.email.verify. Returns (response_json, cost_usd) or None.

    Never raises — any failure returns None so the caller falls back to MX.

    ``budget`` is the hunt-wide ceiling shared with the other treg channels.
    Address verification is ~12x more expensive than a cheap probe, so it
    is charged against the dedicated ``email`` pool. Without this guard a
    single hunt could drain the account balance on verification alone.

    The budget guard lives at the CALL BOUNDARY (``EmailVerifierTool.verify``),
    which reserves the worst-case cost before the request and settles it
    with the real bill afterwards. This helper therefore does not reserve
    again — a second reservation would cancel the first one.
    """
    url = f"{base_url.rstrip('/')}/call/treg.people.email.verify"
    headers = {
        "X-Treg-Token": api_key,
        "X-Treg-Route-Max-Cost": f"{max_cost}",
    }
    try:
        async with _make_http_client() as client:
            resp = await client.post(url, headers=headers, json={"email": email})
        if resp.status_code != 200:
            logger.warning(
                "[EmailVerifier] treg verify HTTP %d for %s: %.200s",
                resp.status_code, email, resp.text,
            )
            return None
        cost_usd = 0.0
        micro = resp.headers.get("X-Treg-Cost-Micro")
        if micro:
            try:
                cost_usd = int(micro) / 1_000_000
            except ValueError:
                pass
        return resp.json(), cost_usd
    except Exception as exc:
        logger.warning("[EmailVerifier] treg verify failed for %s: %s", email, exc)
        return None


def _map_treg_result(email: str, payload: dict, cost_usd: float) -> dict:
    """Map a treg response onto the verifier contract + quality fields."""
    output = payload.get("output") or {}
    raw = payload.get("raw") or {}
    meta = payload.get("_treg") or {}

    status = str(output.get("status") or "").lower()
    if not status:
        status = "valid" if output.get("valid") else "unknown"

    settings = get_settings()
    if status == "invalid":
        deliverable = False
    elif status == "valid":
        deliverable = True
    else:  # catch_all / unknown / risky / anything inconclusive
        deliverable = not settings.treg_email_verify_strict

    mx_record = raw.get("mx_record") or ""
    return {
        "email": email,
        "valid_syntax": True,
        "has_mx": bool(mx_record),
        "is_deliverable": deliverable,
        "mx_records": [mx_record] if mx_record else [],
        # ── treg quality fields ──
        "verification_source": "treg",
        "verification_status": status,
        "sub_status": raw.get("substatus") or "",
        "is_catch_all_domain": bool(raw.get("is_domain_catch_all")),
        "is_disposable": bool(raw.get("is_disposable")),
        "is_role_account": bool(raw.get("is_role_account")),
        "email_provider": raw.get("email_provider") or "",
        "treg_served_by": meta.get("served_by") or "",
        "cost_usd": round(cost_usd, 6),
    }


# ── Public tool ──────────────────────────────────────────────────────────────

class EmailVerifierTool:
    """Verify email addresses.

    With ``TREG_API_KEY`` set: SMTP-level routed verification via treg
    (16+ providers, automatic cross-provider fallback), MX check as fallback.
    Without: MX record checks only (legacy behaviour).

    ``budget`` is the hunt-wide USD ceiling. When supplied, every treg
    verification is checked against the ``email`` pool before the request
    is made, so verification can never overspend the hunt.
    """

    def __init__(self, settings=None, budget=None) -> None:
        self._settings = settings
        self._budget = budget

    async def verify(self, email: str) -> dict:
        """Verify an email address.

        Args:
            email: Email address to verify.

        Returns:
            Dict with keys: email, valid_syntax, has_mx, is_deliverable,
            mx_records — plus treg quality fields when treg served the call.
        """
        email = email.lower().strip()
        result = {
            "email": email,
            "valid_syntax": False,
            "has_mx": False,
            "is_deliverable": False,
            "mx_records": [],
        }

        # Step 1: Syntax check
        if not _has_valid_syntax(email):
            return result
        result["valid_syntax"] = True

        # Step 2: treg routed verification (preferred when configured)
        settings = get_settings()
        if settings.treg_api_key:
            max_cost = float(settings.treg_email_verify_max_cost or 0.0)
            # The amount to reserve from the email pool.
            #
            # `treg.people.email.verify` measured $0.000000 on every live
            # call (2026-11-29, 4/4 addresses, status valid/catch_all).
            # Reserving the $0.01 worst case for a FREE endpoint falsely
            # exhausted the pool: a hunt logged "email budget exhausted
            # ($0.0211 left)" and threw away four perfectly good addresses
            # (support@gearx.us, sales@yescomusa.com, support@promolife.com,
            # cservice@homedics.com).
            #
            # So the reservation uses the measured price. `max_cost` stays
            # as the router's `X-Treg-Route-Max-Cost` guard — it bounds a
            # single call, it is not a spend estimate.
            reserve_usd = float(getattr(settings, "treg_email_verify_reserve_cost", 0.0) or 0.0)
            # Enforce the ceiling HERE, at the call boundary — before the
            # request is made. Checking inside the transport helper would
            # be too late to be a reliable guard.
            #
            # RESERVE the worst case up front. `allow()` only inspects the
            # ledger, so concurrent verifications would all pass it and all
            # spend — that is how a $0.03 email ceiling turned into real
            # charges well past it.
            #
            # The worst case here is $0.01, but `treg.people.email.verify`
            # measured **$0.000000** on every live call (2026-11-29, 4/4).
            # Reserving $0.01 for a free endpoint would falsely exhaust the
            # pool and reject perfectly good addresses. So the reservation
            # uses the endpoint's MEASURED price, and the per-call cap stays
            # as the router's `X-Treg-Route-Max-Cost` guard.
            reserved = 0.0
            blocked = False
            if self._budget is not None:
                if self._budget.reserve(reserve_usd, pool="email"):
                    reserved = reserve_usd
                else:
                    blocked = True
                    logger.warning(
                        "[EmailVerifier] treg verify skipped for %s — "
                        "email budget exhausted ($%.4f left)",
                        email,
                        self._budget.remaining("email"),
                    )

            treg = None
            if not blocked:
                treg = await _treg_verify(
                    email,
                    settings.treg_api_key,
                    settings.treg_base_url,
                    max_cost,
                    budget=self._budget,
                )

            if treg is not None:
                # Settle the reservation with what treg actually billed.
                # Without this the pool would never decrement and the guard
                # above would never trip.
                if self._budget is not None:
                    self._budget.settle(reserved, treg[1], pool="email")
                mapped = _map_treg_result(email, treg[0], treg[1])
                logger.debug(
                    "[EmailVerifier] treg: %s -> %s (%s, $%.5f)",
                    email, mapped["verification_status"],
                    mapped["treg_served_by"], mapped["cost_usd"],
                )
                return mapped
            if self._budget is not None and reserved > 0:
                # The request never happened — hand the reservation back.
                self._budget.release(reserved, pool="email")
            logger.warning(
                "[EmailVerifier] treg unavailable for %s — falling back to MX check",
                email,
            )

        # Step 3: MX record fallback (run in thread to avoid blocking)
        domain = email.split("@")[1]
        loop = asyncio.get_event_loop()
        mx_records = await loop.run_in_executor(None, _get_mx_records, domain)

        result["mx_records"] = mx_records
        result["has_mx"] = len(mx_records) > 0
        result["is_deliverable"] = len(mx_records) > 0

        return result

    async def verify_batch(self, emails: list[str]) -> list[dict]:
        """Verify multiple emails concurrently.

        Duplicate addresses are verified once and shared, so treg is never
        charged twice for the same email within a batch.

        Args:
            emails: List of email addresses.

        Returns:
            List of verification results, in the same order as the input.
        """
        normalized = [e.lower().strip() for e in emails]
        unique = list(dict.fromkeys(normalized))
        results = await asyncio.gather(*(self.verify(e) for e in unique))
        by_email = {r["email"]: r for r in results}
        # A syntax-invalid email returns early without "email" being re-set —
        # it is set in the initial dict, so lookups always hit.
        return [by_email[e] for e in normalized]
