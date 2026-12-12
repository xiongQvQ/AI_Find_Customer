"""Inbound reply intent classification and automatic reply drafting.

This is the inbound counterpart of ``agents/email_craft_agent.py``. Cold
emails and replies are different jobs:

- A cold email pitches to a stranger, so it may reference positioning.
- A reply answers one specific person who already asked something, so it
  must answer THAT question and nothing else, and it must not re-pitch.

Separate modules, separate prompts, separate intent routing. Reusing the
cold-email prompt for replies produces catalog-freeze replies to a pricing
question — exactly the failure mode that makes automated replies a liability.

Pipeline
--------
1. ``classify_intent`` — LLM returns one of the fixed intent labels.
2. ``draft_reply`` — LLM writes the reply against the verified fact sheet
   plus the booking link placeholder.
3. ``validate_reply`` — hard compliance gate on the generated text.
   Any forbidden certification/warranty/medical claim is rejected.
4. The caller sends it. Nothing here sends mail itself, so the send path
   keeps its own logging, rate limits and threading.

Intents
-------
``product_info``     wants the catalogue / spec sheet / product details
``pricing``          wants price, MOQ, or a quote
``meeting``          wants a call / demo / to talk
``question``         some other question about the product or the business
``not_interested``   bounce / not relevant
``unsubscribe``      opt-out (handled by the detector's suppression path)
``unknown``          too short or too ambiguous to act on

``product_info``, ``pricing``, ``meeting`` and ``question`` all get an
auto-reply. ``not_interested`` and ``unknown`` do not — silence is the
correct answer to both.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from emailing import product_facts
from emailing.booking import BookingOffer, booking_link_placeholder
from emailing.product_facts import (
    BUYER_FAQ,
    KNOWN_BRANDS,
    PRICING_POSTURE,
    detect_brand,
    find_forbidden_claims,
    forbidden_claims_note,
    product_facts_block,
)

logger = logging.getLogger(__name__)

INTENT_PRODUCT_INFO = "product_info"
INTENT_PRICING = "pricing"
INTENT_MEETING = "meeting"
INTENT_QUESTION = "question"
INTENT_NOT_INTERESTED = "not_interested"
INTENT_UNSUBSCRIBE = "unsubscribe"
INTENT_UNKNOWN = "unknown"

ALL_INTENTS = (
    INTENT_PRODUCT_INFO,
    INTENT_PRICING,
    INTENT_MEETING,
    INTENT_QUESTION,
    INTENT_NOT_INTERESTED,
    INTENT_UNSUBSCRIBE,
    INTENT_UNKNOWN,
)

#: Intents that get an automatic reply. Everything else is left to a human.
AUTO_REPLY_INTENTS = frozenset({INTENT_PRODUCT_INFO, INTENT_PRICING, INTENT_MEETING, INTENT_QUESTION})

#: Intents that must also carry the booking link.
BOOKING_INTENTS = frozenset({INTENT_MEETING})

#: Intents that must carry the wholesale/pricing facts.
PRICING_INTENTS = frozenset({INTENT_PRICING, INTENT_PRODUCT_INFO})

_MIN_REPLY_BODY_CHARS = 40
_MAX_REPLY_BODY_CHARS = 1800


@dataclass
class ReplyDecision:
    """The outcome of classifying one inbound reply."""

    intent: str = INTENT_UNKNOWN
    confidence: float = 0.0
    reason: str = ""
    needs_catalog: bool = False
    needs_pricing: bool = False
    needs_meeting: bool = False
    raw_intent: str = ""
    subject: str = ""
    body_text: str = ""
    validation_issues: list[str] = field(default_factory=list)
    should_send: bool = False
    skip_reason: str = ""
    #: The brand the thread is written in. Empty means "not decided yet",
    #: in which case the current brand is assumed.
    brand_name: str = ""


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Pull the first JSON object out of an LLM response.

    Models wrap JSON in prose or fences even when told not to; the reply
    path cannot fail on that, so we find the outermost balanced braces.
    """
    cleaned = str(text or "").strip()
    if not cleaned:
        return None
    fenced = re.search(r"```(?:json)?\s*(.+?)```", cleaned, flags=re.DOTALL)
    if fenced:
        cleaned = fenced.group(1).strip()
    start = cleaned.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(cleaned)):
        char = cleaned[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                candidate = cleaned[start : index + 1]
                try:
                    parsed = json.loads(candidate)
                except json.JSONDecodeError:
                    return None
                return parsed if isinstance(parsed, dict) else None
    return None


def _coerce_intent(value: Any) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if text in ALL_INTENTS:
        return text
    # Common synonyms the model reaches for.
    aliases = {
        "catalog": INTENT_PRODUCT_INFO,
        "catalogue": INTENT_PRODUCT_INFO,
        "spec": INTENT_PRODUCT_INFO,
        "specs": INTENT_PRODUCT_INFO,
        "spec_sheet": INTENT_PRODUCT_INFO,
        "product": INTENT_PRODUCT_INFO,
        "price": INTENT_PRICING,
        "quote": INTENT_PRICING,
        "pricing_request": INTENT_PRICING,
        "cost": INTENT_PRICING,
        "call": INTENT_MEETING,
        "demo": INTENT_MEETING,
        "meeting_request": INTENT_MEETING,
        "talk": INTENT_MEETING,
        "chat": INTENT_MEETING,
        "schedule": INTENT_MEETING,
        "appointment": INTENT_MEETING,
        "not_interested": INTENT_NOT_INTERESTED,
        "no_interest": INTENT_NOT_INTERESTED,
        "reject": INTENT_NOT_INTERESTED,
        "decline": INTENT_NOT_INTERESTED,
        "opt_out": INTENT_UNSUBSCRIBE,
        "optout": INTENT_UNSUBSCRIBE,
        "stop": INTENT_UNSUBSCRIBE,
        "other": INTENT_QUESTION,
        "general_question": INTENT_QUESTION,
    }
    return aliases.get(text, INTENT_UNKNOWN)


_CLASSIFY_SYSTEM = """You classify inbound B2B email replies to a wholesale supplier.

Return STRICT JSON only, no prose, no code fences:
{"intent": "<one label>", "confidence": <0.0-1.0>, "reason": "<max 15 words>"}

Labels and what they mean:
- product_info: wants the catalogue, spec sheet, product details, photos, or what the kit contains.
- pricing: wants price, pricing, MOQ, quote, landed cost, or a formal quotation.
- meeting: wants a call, demo, video chat, or to talk/schedule something.
- question: a question that is none of the above (fit, shipping to my country, private label, warranty).
- not_interested: a bounce, a rejection, "not relevant", "we do not carry this".
- unsubscribe: asks to stop receiving emails, or opts out.
- unknown: too short, too ambiguous, or a message with no clear request.

Choose the SINGLE most specific label. If a message asks several things, choose the one that needs the most work first (pricing > meeting > product_info > question).
If the message is a short thank-you or an auto-bounce, use not_interested.
If the message has no request at all, use unknown."""


def _classify_prompt(inbound_subject: str, inbound_snippet: str) -> str:
    return (
        "Classify this inbound email reply.\n\n"
        f"Subject: {inbound_subject or '(no subject)'}\n\n"
        f"Body:\n{(inbound_snippet or '(empty)')[:1500]}\n"
    )


async def classify_intent(
    llm: Any,
    *,
    inbound_subject: str,
    inbound_snippet: str,
) -> ReplyDecision:
    """Classify one inbound reply into a fixed intent label."""
    decision = ReplyDecision()
    try:
        raw = await llm.generate(
            _classify_prompt(inbound_subject, inbound_snippet),
            system=_CLASSIFY_SYSTEM,
            temperature=0.0,
            # The model reasons before it answers, and the reasoning is
            # billed against the same budget as the answer. A budget
            # small enough for the JSON alone is spent entirely on
            # thinking, the reply comes back empty, and the classifier
            # reports "unparseable" for a question it had understood.
            max_tokens=2000,
            response_format={"type": "json_object"},
        )
    except Exception:
        logger.exception("[ReplyAgent] intent classification failed")
        decision.skip_reason = "classification_failed"
        return decision

    payload = _extract_json_object(raw)
    if not payload:
        decision.skip_reason = "classification_unparseable"
        return decision

    decision.raw_intent = str(payload.get("intent", "") or "")
    decision.intent = _coerce_intent(payload.get("intent"))
    try:
        decision.confidence = float(payload.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        decision.confidence = 0.0
    decision.reason = str(payload.get("reason", "") or "")[:200]
    decision.needs_catalog = decision.intent == INTENT_PRODUCT_INFO
    decision.needs_pricing = decision.intent == INTENT_PRICING
    decision.needs_meeting = decision.intent == INTENT_MEETING

    if decision.intent == INTENT_UNKNOWN and decision.confidence < 0.5:
        decision.skip_reason = "low_confidence_unknown"
    return decision


_DRAFT_SYSTEM = """You write one reply email from a wholesale supplier to a prospect who just replied to our outreach.

Rules:
1. Answer EXACTLY what they asked. Do not re-pitch, do not restate the original cold email, do not add a second pitch paragraph.
2. Use ONLY the FACT SHEET below for product facts, MOQ, lead time, OEM/ODM and pricing posture. If the fact sheet does not state something, do not state it.
3. Price: we do not publish a price list. Tell them we reply within one business day with pricing for their configuration, quantity, destination and delivery window, and offer to prepare a quote.
4. Certification, warranty length and medical/detox outcomes: do not claim them. If they ask about certifications, say the spec sheet and compliant wording guide ship with every order and offer to send them.
5. Keep it under 150 words, plain text, 2-4 short paragraphs. No subject line in the body. No bullet-point walls. No emoji.
6. Sign off with the brand name given in the task section. Do not invent a person's name, phone number or title — sign off with the team name only. Do not mention any other brand.
7. If the meeting intent applies, place the literal token [[BOOKING_LINK]] on its own line where the booking link should go. Never write a URL yourself.
8. Do not use "detox" as a claim about what the product does to a body. Describing the product as an ionic foot spa is fine; promising toxin removal, healing or treatment is not.

Return STRICT JSON only:
{"subject": "<reply subject, <= 90 chars>", "body": "<the reply body>"}"""

_INTENT_BRIEF = {
    INTENT_PRODUCT_INFO: "They asked for the catalogue / spec sheet / product details. Describe what the configuration contains, give the MOQ and lead time, point them at the wholesale page, and offer to send the spec sheet and the compliant wording guide.",
    INTENT_PRICING: "They asked about price / MOQ / a quote. State the MOQ of 50 units and roughly two weeks production, state that we reply within one business day with pricing for their configuration, quantity, destination and delivery window, and offer to prepare a quote for their volume.",
    INTENT_MEETING: "They want to talk. Confirm you are happy to set up a call, and put the [[BOOKING_LINK]] token on its own line so they can pick a slot. Briefly say what the call will cover (their volume, destination and configuration).",
    INTENT_QUESTION: "They asked a specific question that is not about price or the catalogue. Answer it from the FACT SHEET if the fact sheet covers it; otherwise say you will confirm and come back with the details. Do not guess.",
}


def _draft_prompt(
    decision: ReplyDecision,
    *,
    inbound_subject: str,
    inbound_snippet: str,
    lead_name: str,
    company_name: str,
    reply_to_original_subject: str,
    brand_name: str = "",
) -> str:
    brief = _INTENT_BRIEF.get(decision.intent, _INTENT_BRIEF[INTENT_QUESTION])
    faq_hint = ""
    if decision.intent == INTENT_QUESTION:
        for keyword, answer in BUYER_FAQ:
            if keyword in (inbound_snippet or "").lower():
                faq_hint = f"\n\nA verified answer for this exact question:\n{answer}"
                break

    return (
        f"FACT SHEET\n{product_facts_block()}\n\n"
        f"{forbidden_claims_note()}\n\n"
        f"PRICING POSTURE: {PRICING_POSTURE}\n"
        f"{faq_hint}\n\n"
        f"--- THE INBOUND REPLY ---\n"
        f"Subject: {inbound_subject or '(no subject)'}\n"
        f"Original subject we replied to: {reply_to_original_subject or '(unknown)'}\n"
        f"Body:\n{(inbound_snippet or '(empty)')[:1500]}\n\n"
        f"--- WHO YOU ARE WRITING TO ---\n"
        f"Name: {lead_name or '(unknown)'}\n"
        f"Company: {company_name or '(unknown)'}\n\n"
        f"--- YOUR TASK ---\n{brief}\n"
        f"Reply subject: keep it a reply — start with \"Re:\" and reuse the original subject line where natural.\n"
        f"Sign off as {brand_name or product_facts.BRAND}. Do not mention any other brand name.\n"
    )


async def draft_reply(
    llm: Any,
    decision: ReplyDecision,
    *,
    inbound_subject: str,
    inbound_snippet: str,
    lead_name: str = "",
    company_name: str = "",
    reply_to_original_subject: str = "",
    brand_name: str = "",
) -> ReplyDecision:
    """Draft the reply body for a classified intent."""
    if decision.intent not in AUTO_REPLY_INTENTS:
        decision.skip_reason = f"intent_not_auto_replied:{decision.intent}"
        return decision

    # Remember the brand the thread runs in, so validation can check that
    # the drafted body did not drift to another name.
    decision.brand_name = brand_name or product_facts.BRAND

    prompt = _draft_prompt(
        decision,
        inbound_subject=inbound_subject,
        inbound_snippet=inbound_snippet,
        lead_name=lead_name,
        company_name=company_name,
        reply_to_original_subject=reply_to_original_subject,
        brand_name=brand_name,
    )

    # The model occasionally returns an empty body. One retry clears it in
    # practice; without the retry a real prospect's reply would sit in the
    # approval queue for no good reason.
    #
    # The retry also raises the token budget. An empty body is usually not
    # model flakiness: this model reasons before it answers and the
    # reasoning is billed against the same budget, so a budget sized for
    # the JSON alone gets spent on thinking and the answer arrives
    # truncated to nothing. Retrying with the same budget would fail the
    # same way.
    last_reason = ""
    for attempt in range(2):
        try:
            raw = await llm.generate(
                prompt,
                system=_DRAFT_SYSTEM,
                temperature=0.4 if attempt == 0 else 0.6,
                max_tokens=1200 if attempt == 0 else 2500,
                response_format={"type": "json_object"},
            )
        except Exception:
            logger.exception("[ReplyAgent] reply drafting failed")
            decision.skip_reason = "draft_failed"
            return decision

        payload = _extract_json_object(raw)
        if not payload:
            last_reason = "draft_unparseable"
            continue

        subject = str(payload.get("subject", "") or "").strip()
        body = str(payload.get("body", "") or "").strip()
        if not body:
            last_reason = "draft_empty"
            continue

        decision.subject = subject
        decision.body_text = body
        decision.body_text = _strip_model_written_booking_urls(decision.body_text)
        return decision

    decision.skip_reason = last_reason or "draft_empty"
    return decision


def _strip_model_written_booking_urls(body: str) -> str:
    """Remove booking URLs the model wrote itself.

    The booking link is inserted from [[BOOKING_LINK]] after drafting, so
    a URL the model wrote is either wrong or a duplicate of the link we
    are about to insert. Leaving both in produces a reply with two ways
    to book, one of them the model's own.

    In practice models usually emit the placeholder correctly, so this
    is a safety net rather than the normal path. Product links to
    somwyn.com are never touched.
    """
    if not body:
        return body
    placeholder = booking_link_placeholder()
    kept: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped and placeholder not in stripped:
            has_booking_url = re.search(
                r"https?://[^\s]*(?:cal\.com|google\.com)[^\s]*", stripped
            )
            if has_booking_url:
                continue
        kept.append(line)
    cleaned = "\n".join(kept)
    # A line that only introduced the booking link now has nothing after
    # it; drop it so the reader does not see a dangling colon.
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def validate_reply(decision: ReplyDecision, *, offer: BookingOffer) -> ReplyDecision:
    """Hard gate on a drafted reply. Returns the decision with issues filled in.

    A reply that fails validation is NOT sent. It stays in the queue for a
    human. Unreviewed outbound mail is the whole risk of auto-reply, so the
    gate is deliberately strict: unknown facts and missing required content
    both block the send.
    """
    issues: list[str] = []
    body = decision.body_text or ""

    if len(body) < _MIN_REPLY_BODY_CHARS:
        issues.append("body_too_short")
    if len(body) > _MAX_REPLY_BODY_CHARS:
        issues.append("body_too_long")

    forbidden = find_forbidden_claims(body)
    if forbidden:
        issues.append("forbidden_claims:" + "|".join(sorted(set(forbidden))))

    if decision.subject and len(decision.subject) > 120:
        issues.append("subject_too_long")
    if not decision.subject:
        issues.append("subject_missing")

    if decision.needs_meeting and offer.available and booking_link_placeholder() not in body:
        issues.append("booking_link_missing")
    if decision.needs_meeting and not offer.available:
        # No booking link configured — a meeting request must not be answered
        # as if a slot were offered.
        issues.append("booking_unavailable_for_meeting_intent")

    if decision.needs_pricing and "one business day" not in body.lower():
        issues.append("pricing_posture_missing")
    if decision.needs_pricing and "50 units" not in body:
        issues.append("moq_missing")

    if decision.needs_catalog and "somwyn.com/wholesale" not in body:
        issues.append("catalog_link_missing")

    # Brand consistency: the reply must use the same brand the thread
    # already used. Mixing names in one thread reads as two unrelated
    # companies writing to the same customer.
    expected_brand = decision.brand_name or product_facts.BRAND
    used_brand = detect_brand(body)
    if used_brand and used_brand != expected_brand:
        issues.append(f"brand_mismatch:{used_brand}!={expected_brand}")
    for other in KNOWN_BRANDS:
        if other == expected_brand:
            continue
        if re.search(rf"\b{re.escape(other)}\b", body, flags=re.IGNORECASE):
            issues.append(f"foreign_brand:{other}")

    # A hallucinated URL is the worst possible failure here — the customer
    # would land on someone else's site.
    urls = re.findall(r"https?://[^\s<>\"')]+", body)
    for url in urls:
        if "somwyn.com" not in url and "cal.com" not in url and "google.com" not in url:
            issues.append(f"unexpected_url:{url[:60]}")

    decision.validation_issues = issues
    decision.should_send = not issues
    if issues:
        decision.skip_reason = "validation_failed"
    return decision


def build_reply_result(
    decision: ReplyDecision,
    *,
    offer: BookingOffer,
    from_name: str,
    from_email: str,
    to_email: str,
) -> dict[str, Any]:
    """Assemble the final send payload for a validated reply."""
    from emailing.booking import render_booking_placeholder

    body = render_booking_placeholder(decision.body_text, offer)
    subject = decision.subject or "Re: your enquiry"
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    return {
        "to_email": to_email,
        "subject": subject[:120],
        "body_text": body,
        "from_name": from_name,
        "from_email": from_email,
        "intent": decision.intent,
        "confidence": decision.confidence,
        "reason": decision.reason,
    }
