"""FactSales hunt webhook publisher.

The publisher is intentionally best-effort at the hunt lifecycle layer: a failed
HTTP push must not discard a completed hunt.  The caller records the delivery
state on the persisted hunt so operators can retry it without regenerating leads.

Idempotency: the FactSales endpoint keys on the ``Idempotency-Key`` header and
rejects a replay of the same key with 409.  The key is derived from the hunt
(run) id alone, so one run maps to exactly one inbound batch regardless of how
often it is published (retry, resume) or how the payload content changes.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any
from urllib.parse import urlparse

import httpx

from config.settings import get_settings

logger = logging.getLogger(__name__)


def _stable_id(*parts: str) -> str:
    """Build a deterministic external identity from normalized engine fields."""
    raw = "\x1f".join(part.strip().lower() for part in parts if part and part.strip())
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _idempotency_key(hunt_id: str) -> str:
    """Inbound idempotency key, derived from the run id alone.

    FactSales prefers the ``Idempotency-Key`` header and falls back to
    ``body.idempotency_key``; both carry this same value so one run always hits
    the same idempotency record (same key replay -> 409) no matter which field
    the receiver reads.
    """
    return "hunt:" + hunt_id.strip()


def _domain(website: str) -> str | None:
    host = urlparse(website).hostname
    return host.lower() if host else None


def _has_customs_signal(lead: dict[str, Any]) -> bool:
    """True when the lead carries real import/customs data.

    The search agent stores the literal string ``"No data found"`` when it
    could not pull customs records; that placeholder must not be reported as an
    import signal.
    """
    raw = lead.get("customs_data")
    if raw is None or raw is False:
        return False
    if isinstance(raw, str):
        return raw.strip().lower() not in ("", "no data found", "none", "null", "n/a", "-")
    if isinstance(raw, (list, dict)):
        return bool(raw)
    return bool(raw)


def _evidence(lead: dict[str, Any]) -> list[dict[str, str]]:
    evidence: list[dict[str, str]] = []
    for raw in lead.get("evidence", []) or []:
        if not isinstance(raw, dict):
            continue
        source_url = str(raw.get("source_url") or "").strip()
        if not source_url:
            continue
        evidence_type = "import_signal" if _has_customs_signal(lead) else "website_product"
        evidence.append({
            "source_url": source_url,
            "evidence_type": evidence_type,
            "claim": str(raw.get("claim") or "").strip(),
            "confidence": "medium",
        })
    return evidence


def _merge_evidence(
    first: list[dict[str, str]], second: list[dict[str, str]]
) -> list[dict[str, str]]:
    """Union two evidence lists, keeping the first occurrence of each source."""
    merged: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in list(first) + list(second):
        marker = f"{item.get('source_url', '')}\x1f{item.get('claim', '')}"
        if marker in seen:
            continue
        seen.add(marker)
        merged.append(item)
    return merged


def build_payload(
    hunt_id: str,
    leads: list[dict[str, Any]],
    *,
    tenant_id: str,
    source_scope: str,
    last_seen_at: str | None = None,
) -> dict[str, Any]:
    """Map engine leads to FactSales ``HuntResult`` records.

    The engine can surface the same company twice within one run (e.g. the same
    listing reached through two search rounds).  FactSales keeps one row per
    ``(tenant, source, scope, object_type, external_lead_id)``, so two records
    with the same identity in one batch would collide on that unique constraint
    and roll the whole batch back.  Duplicates are therefore folded into one
    record, merging their evidence instead of dropping it.
    """
    records: list[dict[str, Any]] = []
    index: dict[str, int] = {}
    for lead in leads:
        if not isinstance(lead, dict):
            continue
        website = str(lead.get("website") or lead.get("source") or "").strip()
        company = str(lead.get("company_name") or "").strip()
        decision_makers = [
            item for item in lead.get("decision_makers", []) or [] if isinstance(item, dict)
        ]
        person = decision_makers[0] if decision_makers else {}
        person_email = str(person.get("email") or "").strip()
        if not person_email:
            emails = [str(item).strip() for item in lead.get("emails", []) or [] if str(item).strip()]
            person_email = emails[0] if emails else ""

        external_id = _stable_id("hunt", hunt_id, company, website, person_email)
        record = {
            "external_lead_id": external_id,
            "company_name": company or None,
            "company_domain": _domain(website),
            "company_website": website or None,
            "company_country": str(lead.get("country_code") or "").strip() or None,
            "person_full_name": str(person.get("name") or "").strip() or None,
            "person_title": str(person.get("title") or "").strip() or None,
            "person_email": person_email or None,
            "linkedin_url": str(person.get("linkedin") or "").strip() or None,
            "reason": str(lead.get("source_keyword") or "").strip() or None,
            "profile_text": str(lead.get("description") or "").strip() or None,
            "last_seen_at": last_seen_at,
            "evidence": _evidence(lead),
        }
        if external_id in index:
            # Same identity twice in one run: fold into the existing record and
            # keep every distinct piece of evidence.
            existing = records[index[external_id]]
            existing["evidence"] = _merge_evidence(existing["evidence"], record["evidence"])
            continue
        index[external_id] = len(records)
        records.append(record)

    return {
        "tenant_id": tenant_id,
        "source_scope": source_scope,
        "idempotency_key": _idempotency_key(hunt_id),
        "records": records,
    }


async def push_hunt_run(
    hunt_id: str,
    hunt: dict[str, Any],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any] | None:
    """POST a completed hunt to FactSales.

    Returns ``None`` when integration is intentionally unconfigured. HTTP and
    mapping errors are left to the caller so persistence is never swallowed.
    """
    settings = get_settings()
    if not settings.factsales_hunt_webhook_url:
        logger.info("[FactSales] webhook disabled for hunt %s", hunt_id[:8])
        return None
    if not settings.factsales_tenant_id:
        raise RuntimeError("FACTSALES_TENANT_ID is required when FactSales webhook is enabled")

    result = hunt.get("result") or {}
    payload = build_payload(
        hunt_id,
        result.get("leads", []) if isinstance(result.get("leads"), list) else [],
        tenant_id=settings.factsales_tenant_id,
        source_scope=settings.factsales_hunt_source_scope,
        last_seen_at=str(hunt.get("completed_at") or "").strip() or None,
    )
    async with httpx.AsyncClient(
        transport=transport,
        timeout=30.0,
        headers={
            "Content-Type": "application/json",
            "X-Internal-Token": settings.factsales_hunt_internal_token,
            "Idempotency-Key": _idempotency_key(hunt_id),
        },
    ) as client:
        response = await client.post(settings.factsales_hunt_webhook_url, json=payload)
        response.raise_for_status()
        return response.json()


async def publish_hunt_run(
    hunt_id: str,
    hunt: dict[str, Any],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Publish and persist a delivery marker without failing the hunt."""
    try:
        result = await push_hunt_run(hunt_id, hunt, transport=transport)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 409:
            # Same run already delivered (replay/resume): the key is the run id,
            # so this is "already in", not a failure.
            hunt["factsales_push_status"] = "duplicate"
            hunt.pop("factsales_push_error", None)
            logger.info("[Hunt %s] FactSales already delivered (409 replay)", hunt_id[:8])
            return "duplicate"
        hunt["factsales_push_status"] = "failed"
        hunt["factsales_push_error"] = str(exc)[:1000]
        logger.error("[Hunt %s] FactSales push failed: %s", hunt_id[:8], exc)
        return "failed"
    except Exception as exc:
        hunt["factsales_push_status"] = "failed"
        hunt["factsales_push_error"] = str(exc)[:1000]
        logger.error("[Hunt %s] FactSales push failed: %s", hunt_id[:8], exc)
        return "failed"

    if result is None:
        hunt["factsales_push_status"] = "skipped"
        hunt.pop("factsales_push_error", None)
        return "skipped"

    hunt["factsales_push_status"] = "published"
    hunt["factsales_push_response"] = result
    hunt.pop("factsales_push_error", None)
    logger.info("[Hunt %s] FactSales push published", hunt_id[:8])
    return "published"
