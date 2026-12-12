import json

import httpx
import pytest

from config.settings import get_settings
from integration.factsales import build_payload, publish_hunt_run


@pytest.fixture(autouse=True)
def _clear_settings_cache(monkeypatch):
    for name in (
        "FACTSALES_HUNT_WEBHOOK_URL",
        "FACTSALES_HUNT_INTERNAL_TOKEN",
        "FACTSALES_TENANT_ID",
        "FACTSALES_HUNT_SOURCE_SCOPE",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_build_payload_maps_engine_lead_to_factsales_contract():
    payload = build_payload(
        "hunt-1",
        [{
            "company_name": " Example Factory ",
            "website": "https://Example.Factory/about",
            "country_code": "CN",
            "description": "A supplier",
            "source_keyword": "factory distributor",
            "emails": ["buyer@example.factory"],
            "decision_makers": [{
                "name": "Jane Doe",
                "title": "Owner",
                "email": "jane@example.factory",
                "linkedin": "https://linkedin.com/in/jane",
            }],
            "evidence": [
                {"claim": "product page", "source_url": "https://example.factory/product"},
                {"claim": "missing url"},
            ],
            "customs_data": "2025 shipments",
        }],
        tenant_id="11111111-1111-4111-8111-111111111111",
        source_scope="ai-hunter",
    )

    assert payload["tenant_id"] == "11111111-1111-4111-8111-111111111111"
    assert payload["source_scope"] == "ai-hunter"
    # Idempotency is keyed by run id only, so one run maps to one inbound batch.
    assert payload["idempotency_key"] == "hunt:hunt-1"
    record = payload["records"][0]
    assert record["company_name"] == "Example Factory"
    assert record["company_domain"] == "example.factory"
    assert record["company_country"] == "CN"
    assert record["person_email"] == "jane@example.factory"
    assert record["profile_text"] == "A supplier"
    assert record["last_seen_at"] is None
    assert record["evidence"] == [{
        "source_url": "https://example.factory/product",
        "evidence_type": "import_signal",
        "claim": "product page",
        "confidence": "medium",
    }]


def test_build_payload_key_is_stable_when_content_changes():
    """Same run id, different payload content -> same idempotency key."""
    first = build_payload(
        "hunt-2", [{"company_name": "A"}],
        tenant_id="11111111-1111-4111-8111-111111111111", source_scope="ai-hunter",
    )
    second = build_payload(
        "hunt-2", [{"company_name": "B"}, {"company_name": "C"}],
        tenant_id="11111111-1111-4111-8111-111111111111", source_scope="ai-hunter",
    )
    assert first["idempotency_key"] == second["idempotency_key"] == "hunt:hunt-2"
    assert first["records"] != second["records"]


def test_build_payload_carries_last_seen_at_and_placeholder_customs():
    payload = build_payload(
        "hunt-3",
        [{
            "company_name": "Placeholder Factory",
            "website": "https://placeholder.example/about",
            "country_code": "VN",
            "customs_data": "No data found",
            "evidence": [{"claim": "about page", "source_url": "https://placeholder.example/about"}],
        }],
        tenant_id="11111111-1111-4111-8111-111111111111",
        source_scope="ai-hunter",
        last_seen_at="2026-12-12T04:32:43+00:00",
    )
    record = payload["records"][0]
    assert record["last_seen_at"] == "2026-12-12T04:32:43+00:00"
    # "No data found" is a placeholder, not an import signal.
    assert record["evidence"][0]["evidence_type"] == "website_product"


def test_build_payload_folds_duplicate_identities_and_merges_evidence():
    """The same company twice in one run must become one record.

    FactSales keeps one row per external_lead_id; two identical records in one
    batch would collide on that unique constraint and roll the batch back.
    """
    lead = {
        "company_name": "Duplicate Factory",
        "website": "https://duplicate.example/about",
        "country_code": "VN",
        "evidence": [{"claim": "about page", "source_url": "https://duplicate.example/about"}],
    }
    other = {
        "company_name": "Duplicate Factory",
        "website": "https://duplicate.example/about",
        "country_code": "VN",
        "evidence": [{"claim": "product page", "source_url": "https://duplicate.example/products"}],
    }
    payload = build_payload(
        "hunt-dup",
        [lead, other],
        tenant_id="11111111-1111-4111-8111-111111111111",
        source_scope="ai-hunter",
    )

    assert len(payload["records"]) == 1
    record = payload["records"][0]
    # Both evidence entries survive the fold.
    assert [item["claim"] for item in record["evidence"]] == ["about page", "product page"]
    # The idempotency key is still the run id alone.
    assert payload["idempotency_key"] == "hunt:hunt-dup"


@pytest.mark.asyncio
async def test_publish_marks_response_and_failure(monkeypatch):
    monkeypatch.setenv("FACTSALES_HUNT_WEBHOOK_URL", "https://factsales.invalid/webhook")
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", "test-token")
    monkeypatch.setenv("FACTSALES_TENANT_ID", "11111111-1111-4111-8111-111111111111")

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Internal-Token"] == "test-token"
        assert request.headers["Idempotency-Key"] == "hunt:hunt-1"
        body = json.loads(request.content)
        assert body["idempotency_key"] == "hunt:hunt-1"
        assert body["records"][0]["company_name"] == "Example Factory"
        return httpx.Response(201, json={"success": True, "data": {"run_id": "run-1"}})

    transport = httpx.MockTransport(ok_handler)
    hunt = {"result": {"leads": [{"company_name": "Example Factory", "website": "https://example.factory"}]}}
    assert await publish_hunt_run("hunt-1", hunt, transport=transport) == "published"
    assert hunt["factsales_push_status"] == "published"

    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    hunt = {"result": {"leads": []}}
    assert await publish_hunt_run(
        "hunt-2", hunt, transport=httpx.MockTransport(fail_handler)
    ) == "failed"
    assert hunt["factsales_push_status"] == "failed"
    assert "503" in hunt["factsales_push_error"]


@pytest.mark.asyncio
async def test_publish_treats_replay_as_duplicate_not_failure(monkeypatch):
    monkeypatch.setenv("FACTSALES_HUNT_WEBHOOK_URL", "https://factsales.invalid/webhook")
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", "test-token")
    monkeypatch.setenv("FACTSALES_TENANT_ID", "11111111-1111-4111-8111-111111111111")

    def replay_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Idempotency-Key"] == "hunt:hunt-4"
        return httpx.Response(409, json={"code": "idempotency_replayed"})

    hunt = {"result": {"leads": [{"company_name": "Example Factory"}]}}
    assert await publish_hunt_run(
        "hunt-4", hunt, transport=httpx.MockTransport(replay_handler)
    ) == "duplicate"
    assert hunt["factsales_push_status"] == "duplicate"
    assert "factsales_push_error" not in hunt


@pytest.mark.asyncio
async def test_publish_skips_when_unconfigured(monkeypatch):
    monkeypatch.delenv("FACTSALES_HUNT_WEBHOOK_URL", raising=False)
    hunt = {}
    assert await publish_hunt_run("hunt-5", hunt) == "skipped"
    assert hunt["factsales_push_status"] == "skipped"
