"""Tests for tools/email_verifier.py — treg routed verification + MX fallback.

Note: get_settings() returns a cached global Settings instance shared across
the whole test session. Every mutation here goes through monkeypatch so the
original values are restored automatically — never assign directly.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from config.settings import get_settings
from tools.email_verifier import EmailVerifierTool, _map_treg_result


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _treg_payload(status: str, substatus: str = "", **raw_extra) -> dict:
    return {
        "output": {"valid": status == "valid", "status": status},
        "raw": {
            "email": "x",
            "status": status,
            "substatus": substatus,
            "mx_record": "mx.example.com",
            "is_domain_catch_all": False,
            "is_disposable": False,
            "is_role_account": False,
            "email_provider": "Google",
            **raw_extra,
        },
        "_treg": {"served_by": "orbisearch.people.email.verify"},
    }


def _enable_treg(monkeypatch) -> None:
    """Point the cached settings at treg with a fake key (auto-restored)."""
    monkeypatch.setattr(get_settings(), "treg_api_key", "test-key")


# ── Syntax gate ───────────────────────────────────────────────────────────────


class TestSyntaxGate:
    async def test_bad_syntax_returns_early_without_treg_call(self, monkeypatch):
        _enable_treg(monkeypatch)
        mock = AsyncMock(return_value=(_treg_payload("valid"), 0.001))
        monkeypatch.setattr("tools.email_verifier._treg_verify", mock)

        result = await EmailVerifierTool().verify("not-an-email")

        assert result["valid_syntax"] is False
        assert result["is_deliverable"] is False
        mock.assert_not_awaited()


# ── treg path ─────────────────────────────────────────────────────────────────


class TestTregPath:
    async def test_invalid_is_not_deliverable(self, monkeypatch):
        _enable_treg(monkeypatch)
        payload = _treg_payload("invalid", "mailbox_not_found")
        monkeypatch.setattr(
            "tools.email_verifier._treg_verify",
            AsyncMock(return_value=(payload, 0.00124)),
        )

        r = await EmailVerifierTool().verify("billgates@microsoft.com")

        assert r["verification_source"] == "treg"
        assert r["verification_status"] == "invalid"
        assert r["sub_status"] == "mailbox_not_found"
        assert r["is_deliverable"] is False
        assert r["cost_usd"] == 0.00124
        assert r["treg_served_by"] == "orbisearch.people.email.verify"

    async def test_valid_is_deliverable(self, monkeypatch):
        _enable_treg(monkeypatch)
        monkeypatch.setattr(
            "tools.email_verifier._treg_verify",
            AsyncMock(return_value=(_treg_payload("valid"), 0.0)),
        )

        r = await EmailVerifierTool().verify("someone@acme.com")

        assert r["is_deliverable"] is True

    async def test_catch_all_kept_in_non_strict_mode(self, monkeypatch):
        _enable_treg(monkeypatch)
        monkeypatch.setattr(get_settings(), "treg_email_verify_strict", False)
        monkeypatch.setattr(
            "tools.email_verifier._treg_verify",
            AsyncMock(return_value=(_treg_payload("catch_all"), 0.002)),
        )

        r = await EmailVerifierTool().verify("ceo@corp.com")

        assert r["verification_status"] == "catch_all"
        assert r["is_deliverable"] is True  # kept, flagged

    async def test_catch_all_dropped_in_strict_mode(self, monkeypatch):
        _enable_treg(monkeypatch)
        monkeypatch.setattr(get_settings(), "treg_email_verify_strict", True)
        monkeypatch.setattr(
            "tools.email_verifier._treg_verify",
            AsyncMock(return_value=(_treg_payload("catch_all"), 0.002)),
        )

        r = await EmailVerifierTool().verify("ceo@corp.com")

        assert r["is_deliverable"] is False

    async def test_no_api_key_skips_treg(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "treg_api_key", "")
        mock = AsyncMock()
        monkeypatch.setattr("tools.email_verifier._treg_verify", mock)
        monkeypatch.setattr(
            "tools.email_verifier._get_mx_records", lambda domain: ["mx1.example.com"]
        )

        r = await EmailVerifierTool().verify("someone@acme.com")

        mock.assert_not_awaited()
        assert r["is_deliverable"] is True  # legacy MX behaviour
        assert "verification_source" not in r


# ── Fallback ──────────────────────────────────────────────────────────────────


class TestFallback:
    async def test_treg_failure_falls_back_to_mx(self, monkeypatch):
        _enable_treg(monkeypatch)
        monkeypatch.setattr(
            "tools.email_verifier._treg_verify", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(
            "tools.email_verifier._get_mx_records", lambda domain: ["mx1.example.com"]
        )

        r = await EmailVerifierTool().verify("someone@acme.com")

        assert r["is_deliverable"] is True  # MX found -> legacy deliverable
        assert r["has_mx"] is True
        assert "verification_source" not in r  # not a treg verdict


# ── Batch dedupe ──────────────────────────────────────────────────────────────


class TestBatchDedupe:
    async def test_duplicate_emails_verified_once(self, monkeypatch):
        _enable_treg(monkeypatch)
        mock = AsyncMock(return_value=(_treg_payload("valid"), 0.001))
        monkeypatch.setattr("tools.email_verifier._treg_verify", mock)

        results = await EmailVerifierTool().verify_batch(
            ["A@Acme.com", "a@acme.com ", "b@acme.com"]
        )

        assert len(results) == 3  # order preserved
        assert all(r["is_deliverable"] for r in results)
        assert mock.await_count == 2  # A@Acme.com deduped with a@acme.com


# ── Mapping ───────────────────────────────────────────────────────────────────


class TestMapTregResult:
    def test_full_mapping(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "treg_email_verify_strict", False)
        payload = _treg_payload(
            "risky",
            "role_account",
            is_role_account=True,
            is_domain_catch_all=True,
        )
        r = _map_treg_result("x@y.com", payload, 0.005)

        assert r["email"] == "x@y.com"
        assert r["valid_syntax"] is True
        assert r["verification_status"] == "risky"
        assert r["sub_status"] == "role_account"
        assert r["is_role_account"] is True
        assert r["is_catch_all_domain"] is True
        assert r["mx_records"] == ["mx.example.com"]
        assert r["cost_usd"] == 0.005

    def test_empty_status_defaults_to_unknown_behaviour(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "treg_email_verify_strict", False)
        payload = {"output": {}, "raw": {}, "_treg": {}}
        r = _map_treg_result("x@y.com", payload, 0.0)

        assert r["verification_status"] == "unknown"
        assert r["is_deliverable"] is True  # non-strict default


# ── _make_http_client socks degradation ───────────────────────────────────────


class TestHttpClient:
    def test_client_creation_does_not_raise(self):
        from tools.email_verifier import _make_http_client

        client = _make_http_client()
        assert client is not None
