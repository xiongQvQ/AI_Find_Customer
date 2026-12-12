"""Execute automatic replies to inbound customer email.

This is the piece that turns a detected inbound reply into a sent reply.
It is deliberately separate from ``reply_detector`` (which only classifies
and suppresses) so that detection can keep working even when auto-response
is switched off, misconfigured, or the LLM is down.

Safety model
------------
Auto-reply sends unreviewed mail to real customers, so every path that
leads to a send has a gate:

1. The feature flag must be on.
2. The intent must be one of the answerable intents.
3. The classifier's confidence must meet the configured threshold.
4. The daily limit must not be exhausted.
5. The reply must pass the compliance validator (no invented certifications,
   no medical claims, no hallucinated URLs, required facts present).
6. A booking request needs a real booking link configured.

If any gate fails, the reply is recorded as a draft with the reason, and a
human can review it. Nothing is silently dropped.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from config.settings import get_settings
from emailing.booking import resolve_booking_offer
from emailing.email_sender import send_email
from emailing.product_facts import detect_brand
from emailing.reply_responder import (
    AUTO_REPLY_INTENTS,
    ReplyDecision,
    classify_intent,
    draft_reply,
    validate_reply,
)
from emailing.store import EmailStore
from tools.llm_client import LLMTool

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _day_start_iso() -> str:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


async def run_reply_response_once(
    store: EmailStore,
    account: dict[str, Any],
    *,
    now_iso: str | None = None,
    sender: Callable[..., Any] = send_email,
    llm_factory: Callable[[], LLMTool] | None = None,
) -> dict[str, Any]:
    """Answer pending inbound replies once.

    Picks up reply events that have no recorded response yet, classifies
    them, drafts a reply, validates it, and sends it when every gate passes.
    """
    settings = get_settings()
    current = now_iso or _now_iso()

    result: dict[str, Any] = {
        "enabled": bool(settings.email_reply_auto_response_enabled),
        "checked": 0,
        "answered": 0,
        "drafted": 0,
        "skipped": 0,
        "failed": 0,
    }

    if not bool(settings.email_reply_auto_response_enabled):
        result["skipped_reason"] = "auto_response_disabled"
        return result

    baseline = str(getattr(settings, "email_reply_auto_response_since", "") or "").strip()
    pending = _pending_reply_events(store, since_iso=baseline)
    result["checked"] = len(pending)
    result["baseline"] = baseline
    if not pending:
        return result

    daily_limit = int(getattr(settings, "email_reply_auto_response_daily_limit", 10) or 10)
    sent_today = store.count_reply_responses_since("sent", since_iso=_day_start_iso())
    remaining = max(0, daily_limit - sent_today)
    if remaining <= 0:
        result["skipped_reason"] = "daily_limit_reached"
        result["skipped"] = len(pending)
        return result

    offer = resolve_booking_offer(settings)
    min_confidence = float(getattr(settings, "email_reply_auto_response_min_confidence", 0.6) or 0.6)

    llm: LLMTool | None = None
    if llm_factory is not None:
        llm = llm_factory()
    else:
        llm = LLMTool(model_type="email", agent="reply_response")

    try:
        for event in pending:
            if remaining <= 0:
                result["skipped"] += 1
                continue

            decision = await _answer_one(
                llm=llm,
                store=store,
                account=account,
                event=event,
                offer=offer,
                min_confidence=min_confidence,
                sender=sender,
                current=current,
            )

            if decision.get("status") == "sent":
                result["answered"] += 1
                remaining -= 1
            elif decision.get("status") == "drafted":
                result["drafted"] += 1
            elif decision.get("status") == "failed":
                result["failed"] += 1
            else:
                result["skipped"] += 1
    finally:
        if llm_factory is None:
            try:
                await llm.close()
            except Exception:
                logger.exception("[ReplyResponse] failed to close LLM client")

    return result


def _pending_reply_events(store: EmailStore, *, since_iso: str = "") -> list[dict[str, Any]]:
    """Inbound replies that have no response record yet.

    Only unanswered, non-suppressed events qualify: a reply we already
    answered, or one that opted out, must never be answered again.

    ``since_iso`` is the enable-time baseline. Historical reply events
    (self-tests, enquiries already handled by a human) predate the feature
    and must never be answered retroactively.
    """
    query = (
        "SELECT e.* FROM email_reply_events e "
        "LEFT JOIN email_reply_responses r ON r.reply_event_id = e.id "
        "WHERE r.id IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM email_suppressions s WHERE lower(s.email) = lower(e.from_email)) "
    )
    params: list[Any] = []
    if since_iso:
        query += "AND e.received_at >= ? "
        params.append(since_iso)
    query += "ORDER BY e.received_at ASC"
    with store._connect() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def _is_self_address(from_email: str, account: dict[str, Any]) -> bool:
    """True when the inbound mail came from one of our own addresses.

    The delivery self-test writes inbound events with our own from_email.
    Answering those would mail ourselves, so they are filtered out
    regardless of the baseline setting.
    """
    sender = str(from_email or "").strip().lower()
    if not sender:
        return True
    own = {
        str(account.get("from_email", "") or "").strip().lower(),
        str(account.get("reply_to", "") or "").strip().lower(),
        str(account.get("smtp_username", "") or "").strip().lower(),
        str(account.get("imap_username", "") or "").strip().lower(),
    }
    own.discard("")
    return sender in own


async def _answer_one(
    *,
    llm: LLMTool,
    store: EmailStore,
    account: dict[str, Any],
    event: dict[str, Any],
    offer: Any,
    min_confidence: float,
    sender: Callable[..., Any],
    current: str,
) -> dict[str, Any]:
    """Classify, draft, validate and (maybe) send one reply."""
    event_id = str(event.get("id", ""))
    from_email = str(event.get("from_email", "") or "")
    subject = str(event.get("subject", "") or "")
    snippet = str(event.get("snippet", "") or "")
    sequence_id = str(event.get("sequence_id", "") or "")

    sequence = store.get_sequence(sequence_id) if sequence_id else None
    lead_name = str((sequence or {}).get("lead_name", "") or "")
    company_name = str((sequence or {}).get("decision_maker_title", "") or "")
    original_subject = ""
    sent_message_id = ""
    brand_name = ""
    if sequence:
        messages = store.list_messages_for_sequence(sequence_id)
        if messages:
            original_subject = str(messages[0].get("subject", "") or "")
            sent_message_id = str(messages[0].get("provider_message_id", "") or "")
            # Keep the brand consistent with the thread the prospect already
            # received: a reply to a Healcity email must not sign off as
            # Somwyn, and vice versa.
            brand_name = detect_brand(
                "\n".join(
                    str(message.get("body_text", "") or "")
                    for message in messages
                )
            ) or ""

    if _is_self_address(from_email, account):
        # Our own address — a delivery self-test or a loopback. Never reply,
        # and never spend an LLM call on it.
        logger.info("[ReplyResponse] skipped own-address inbound %s", from_email)
        return {"status": "skipped", "intent": "self_address", "reason": "self_address"}

    decision: ReplyDecision = await classify_intent(
        llm,
        inbound_subject=subject,
        inbound_snippet=snippet,
    )

    if decision.intent not in AUTO_REPLY_INTENTS:
        return _record_skipped(store, event_id, sequence_id, from_email, decision)

    if decision.confidence < min_confidence:
        decision.skip_reason = f"confidence_below_threshold:{decision.confidence:.2f}"
        return _record_skipped(store, event_id, sequence_id, from_email, decision)

    await draft_reply(
        llm,
        decision,
        inbound_subject=subject,
        inbound_snippet=snippet,
        lead_name=lead_name,
        company_name=company_name,
        reply_to_original_subject=original_subject,
        brand_name=brand_name,
    )

    validate_reply(decision, offer=offer)

    response_id = str(uuid.uuid4())
    record: dict[str, Any] = {
        "id": response_id,
        "reply_event_id": event_id,
        "sequence_id": sequence_id,
        "lead_email": from_email,
        "intent": decision.intent,
        "confidence": float(decision.confidence),
        "reason": decision.reason,
        "subject": decision.subject,
        "body_text": decision.body_text,
        "status": "drafted",
        "validation_issues": "|".join(decision.validation_issues),
        "provider_message_id": "",
        "error": decision.skip_reason or "",
        "created_at": current,
        "updated_at": current,
    }
    store.create_reply_response(record)

    if not decision.should_send:
        logger.info(
            "[ReplyResponse] held for review — intent=%s issues=%s",
            decision.intent,
            ",".join(decision.validation_issues),
        )
        return {"status": "drafted", "response_id": response_id, "issues": decision.validation_issues}

    from emailing.reply_responder import build_reply_result

    payload = build_reply_result(
        decision,
        offer=offer,
        from_name=str(account.get("from_name", "") or settings_from_name()),
        from_email=str(account.get("from_email", "") or ""),
        to_email=from_email,
    )
    try:
        send_result = await sender(
            account,
            to_email=payload["to_email"],
            subject=payload["subject"],
            body_text=payload["body_text"],
            reply_to=str(account.get("reply_to", "") or ""),
            thread_key=subject,
            in_reply_to=_build_in_reply_to(event),
            references=_build_references(event, sent_message_id),
            brand=brand_name,
        )
    except Exception:
        logger.exception("[ReplyResponse] send raised for %s", from_email)
        store.update_reply_response(
            response_id,
            status="failed",
            updated_at=current,
            error="send_exception",
        )
        return {"status": "failed", "response_id": response_id}

    if not send_result.get("ok"):
        store.update_reply_response(
            response_id,
            status="failed",
            updated_at=current,
            error=str(send_result.get("error", "") or "send_failed"),
        )
        return {"status": "failed", "response_id": response_id}

    store.update_reply_response(
        response_id,
        status="sent",
        updated_at=current,
        provider_message_id=str(send_result.get("provider_message_id", "") or ""),
        error="",
    )
    logger.info(
        "[ReplyResponse] sent reply to %s (intent=%s confidence=%.2f)",
        from_email,
        decision.intent,
        decision.confidence,
    )
    return {"status": "sent", "response_id": response_id, "intent": decision.intent}


def settings_from_name() -> str:
    settings = get_settings()
    return str(getattr(settings, "email_from_name", "") or "Somwyn")


def _build_references(event: dict[str, Any], sent_message_id: str) -> str | None:
    """Build the References header for a reply.

    References must list the thread from oldest to newest: our original
    outbound message, then the customer's inbound reply. Order matters —
    mail clients use the last entry as the thread anchor.

    Entries are de-duplicated: many senders quote the same Message-ID in
    both In-Reply-To and References, and repeating it makes some clients
    treat the reply as a new thread.
    """
    parts: list[str] = []

    def _add(value: str) -> None:
        cleaned = str(value or "").strip()
        if cleaned and cleaned not in parts:
            parts.append(cleaned)

    _add(sent_message_id)
    _add(str(event.get("inbound_message_id", "") or ""))
    for ref in str(event.get("reference_ids", "") or "").split():
        _add(ref)
    if not parts:
        return None
    return " ".join(parts)


def _build_in_reply_to(event: dict[str, Any]) -> str | None:
    """Pick the Message-ID our reply should answer.

    RFC 5322: In-Reply-To names the message being replied to. That is the
    customer's own message, not our earlier outbound one. Falling back to
    the inbound In-Reply-To keeps older records (recorded before the
    inbound Message-ID was stored) anchored to the original thread.
    """
    inbound_message_id = str(event.get("inbound_message_id", "") or "").strip()
    if inbound_message_id:
        return inbound_message_id
    return str(event.get("in_reply_to", "") or "").strip() or None


def _record_skipped(
    store: EmailStore,
    event_id: str,
    sequence_id: str,
    from_email: str,
    decision: ReplyDecision,
) -> dict[str, Any]:
    """Record a reply we deliberately did not answer."""
    current = _now_iso()
    store.create_reply_response({
        "id": str(uuid.uuid4()),
        "reply_event_id": event_id,
        "sequence_id": sequence_id,
        "lead_email": from_email,
        "intent": decision.intent,
        "confidence": float(decision.confidence),
        "reason": decision.reason,
        "subject": "",
        "body_text": "",
        "status": "skipped",
        "validation_issues": "",
        "provider_message_id": "",
        "error": decision.skip_reason or f"intent_not_auto_replied:{decision.intent}",
        "created_at": current,
        "updated_at": current,
    })
    return {"status": "skipped", "intent": decision.intent, "reason": decision.skip_reason}
