"""Tests for inbound reply classification, drafting gates and auto-reply execution.

The auto-reply path sends unreviewed mail to real customers, so the tests
focus on the gates that must hold: wrong intent never gets a reply, a
forbidden claim never gets sent, one inbound reply never produces two
outbound replies, and a meeting request never goes out without a real
booking link.
"""

import asyncio
import uuid

import pytest

from emailing.booking import (
    BookingOffer,
    booking_link_placeholder,
    render_booking_placeholder,
    resolve_booking_offer,
)
from emailing.product_facts import find_forbidden_claims, product_facts_block
from emailing.reply_responder import (
    AUTO_REPLY_INTENTS,
    INTENT_MEETING,
    INTENT_NOT_INTERESTED,
    INTENT_PRICING,
    INTENT_PRODUCT_INFO,
    INTENT_QUESTION,
    INTENT_UNKNOWN,
    ReplyDecision,
    _coerce_intent,
    _extract_json_object,
    build_reply_result,
    classify_intent,
    draft_reply,
    validate_reply,
)
from emailing.reply_response_runner import run_reply_response_once
from emailing.store import EmailStore


# --- fakes ---------------------------------------------------------------


class FakeLLM:
    """Returns canned JSON for classification and drafting, in order."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def generate(self, prompt, *, system="", temperature=None, max_tokens=None, response_format=None):
        self.calls.append({"prompt": prompt, "system": system})
        if not self.responses:
            raise AssertionError("FakeLLM ran out of responses")
        return self.responses.pop(0)

    async def close(self):
        return None


class FakeSettings:
    def __init__(self, **overrides):
        self.email_reply_auto_response_enabled = True
        self.email_reply_auto_response_min_confidence = 0.6
        self.email_reply_auto_response_daily_limit = 10
        self.email_reply_auto_response_since = ""
        self.email_booking_enabled = False
        self.email_booking_url = ""
        self.email_booking_provider = "calcom"
        self.email_booking_label = "book a 30-minute call"
        self.email_booking_duration_minutes = 30
        self.email_from_name = "Somwyn"
        for key, value in overrides.items():
            setattr(self, key, value)


class FakeSender:
    def __init__(self, ok=True):
        self.sent = []
        self.ok = ok

    async def __call__(self, account, *, to_email, subject, body_text, reply_to="", thread_key="", in_reply_to=None, references=None, brand=""):
        self.sent.append(
            {
                "to_email": to_email,
                "subject": subject,
                "body_text": body_text,
                "reply_to": reply_to,
                "thread_key": thread_key,
                "in_reply_to": in_reply_to,
                "references": references,
                "brand": brand,
            }
        )
        if not self.ok:
            return {"ok": False, "error": "smtp_rejected", "error_type": "temporary_failure"}
        return {"ok": True, "provider_message_id": f"<{uuid.uuid4()}@somwynsleep.com>"}


@pytest.fixture()
def store(tmp_path):
    store = EmailStore(str(tmp_path / "email_automation.db"))
    store.init_db()
    return store


def _seed_sequence_with_sent_message(store, lead_email="buyer@acme.com"):
    campaign_id = "camp-1"
    sequence_id = "seq-1"
    now = "2026-12-01T00:00:00+00:00"
    store.create_campaign(
        {
            "id": campaign_id,
            "hunt_id": "hunt-1",
            "email_account_id": "default",
            "name": "test",
            "status": "active",
            "language_mode": "auto_by_region",
            "default_language": "en",
            "fallback_language": "en",
            "tone": "professional",
            "step1_delay_days": 0,
            "step2_delay_days": 3,
            "step3_delay_days": 3,
            "min_fit_score": 0.6,
            "min_contactability_score": 0.45,
            "created_at": now,
            "updated_at": now,
        }
    )
    store.create_sequence(
        {
            "id": sequence_id,
            "campaign_id": campaign_id,
            "hunt_id": "hunt-1",
            "lead_key": "acme",
            "lead_email": lead_email,
            "lead_name": "Jane Buyer",
            "decision_maker_name": "Jane Buyer",
            "decision_maker_title": "Purchasing Manager",
            "locale": "en_US",
            "generation_mode": "personalized",
            "template_id": "",
            "template_group": "",
            "template_usage_index": 0,
            "template_max_send_count": 0,
            "status": "running",
            "current_step": 1,
            "stop_reason": "",
            "replied_at": "",
            "last_sent_at": now,
            "next_scheduled_at": "",
            "created_at": now,
            "updated_at": now,
        }
    )
    store.create_message(
        {
            "id": "msg-1",
            "sequence_id": sequence_id,
            "step_number": 1,
            "goal": "intro",
            "locale": "en_US",
            "subject": "Somwyn factory-direct foot bath supply - wholesale inquiry",
            "body_text": "hello",
            "status": "sent",
            "scheduled_at": now,
            "sent_at": now,
            "provider_message_id": "<sent-1@somwynsleep.com>",
            "thread_key": "tk-1",
            "failure_reason": "",
            "created_at": now,
            "updated_at": now,
        }
    )
    return campaign_id, sequence_id


def _seed_reply_event(store, sequence_id, from_email="buyer@acme.com", subject="Re: wholesale inquiry", snippet="Could you send the catalogue?"):
    event_id = str(uuid.uuid4())
    store.create_reply_event(
        {
            "id": event_id,
            "sequence_id": sequence_id,
            "message_id": "msg-1",
            "from_email": from_email,
            "subject": subject,
            "snippet": snippet,
            "received_at": "2026-12-01T10:00:00+00:00",
            "raw_ref": f"imap:{event_id}",
            "created_at": "2026-12-01T10:00:00+00:00",
        }
    )
    return event_id


# --- JSON / intent parsing ------------------------------------------------


def test_extract_json_object_handles_fenced_and_prose():
    assert _extract_json_object('```json\n{"intent":"pricing"}\n```') == {"intent": "pricing"}
    assert _extract_json_object('Sure! {"intent":"pricing","confidence":0.9} hope that helps') == {
        "intent": "pricing",
        "confidence": 0.9,
    }
    assert _extract_json_object("no json here") is None
    assert _extract_json_object("") is None


def test_extract_json_object_handles_braces_inside_strings():
    payload = _extract_json_object('{"intent":"question","reason":"asks about {MOQ}"}')
    assert payload is not None
    assert payload["intent"] == "question"


def test_coerce_intent_maps_synonyms():
    assert _coerce_intent("catalog") == INTENT_PRODUCT_INFO
    assert _coerce_intent("quote") == INTENT_PRICING
    assert _coerce_intent("demo") == INTENT_MEETING
    assert _coerce_intent("Meeting-Request") == INTENT_MEETING
    assert _coerce_intent("nonsense") == INTENT_UNKNOWN
    assert _coerce_intent(None) == INTENT_UNKNOWN


# --- product facts / compliance -------------------------------------------


def test_fact_sheet_states_real_moq_and_no_certification():
    block = product_facts_block()
    assert "50 units" in block
    assert "somwyn.com/wholesale" in block
    # The factory does not claim CE/FCC — the fact sheet must not either.
    assert find_forbidden_claims(block) == []


def test_forbidden_claims_catch_hallucinated_certifications():
    hits = find_forbidden_claims(
        "We manufacture CE/FCC-certified units with a 10-year warranty, FDA registered, MOQ starting at 10 units."
    )
    assert hits, "certification/warranty/MOQ claims must be flagged"


def test_forbidden_claims_clean_text_passes():
    clean = (
        "The ionic foot basin is available from 50 units with about two weeks production. "
        "Every order ships with a spec sheet and a compliant wording guide. "
        "Our wholesale programme is at somwyn.com/wholesale."
    )
    assert find_forbidden_claims(clean) == []


def test_factory_disclaimer_is_not_flagged_as_a_claim():
    """The factory's own disclaimer quotes "cure" — the guard must not reject it.

    This is the wording guide that ships with every order, so a reply that
    reproduces it must pass validation.
    """
    disclaimer = (
        "This device is not intended to diagnose, treat, cure, or prevent any disease. "
        "These statements have not been evaluated by the FDA."
    )
    assert find_forbidden_claims(disclaimer) == []


def test_medical_claim_still_caught_after_disclaimer_stripping():
    """Stripping the disclaimer must not open a hole for real claims."""
    text = (
        "This device is not intended to diagnose, treat, cure, or prevent any disease. "
        "It detoxifies your body and removes toxins from your bloodstream."
    )
    hits = find_forbidden_claims(text)
    assert hits, "a real detox/body claim must still be flagged"


# --- booking offer ---------------------------------------------------------


def test_resolve_booking_offer_disabled_returns_unavailable():
    offer = resolve_booking_offer(FakeSettings())
    assert offer.available is False
    assert offer.url == ""


def test_resolve_booking_offer_enabled_returns_url():
    offer = resolve_booking_offer(FakeSettings(email_booking_enabled=True, email_booking_url="https://cal.com/somwyn/call"))
    assert offer.available is True
    assert offer.url == "https://cal.com/somwyn/call"


def test_render_booking_placeholder_swaps_token_for_url():
    offer = BookingOffer(url="https://cal.com/somwyn/call", label="book a call", provider="calcom", duration_minutes=30)
    body = "Happy to chat.\n\n[[BOOKING_LINK]]\n\nBest"
    rendered = render_booking_placeholder(body, offer)
    assert "[[BOOKING_LINK]]" not in rendered
    assert "https://cal.com/somwyn/call" in rendered


def test_render_booking_placeholder_drops_token_when_unavailable():
    offer = BookingOffer(url="", label="book a call", provider="calcom", duration_minutes=30)
    rendered = render_booking_placeholder("Happy to chat.\n\n[[BOOKING_LINK]]", offer)
    assert "[[BOOKING_LINK]]" not in rendered
    assert "http" not in rendered


# --- classification --------------------------------------------------------


def test_classify_intent_reads_pricing():
    llm = FakeLLM(['{"intent":"pricing","confidence":0.92,"reason":"asks for price list"}'])
    decision = asyncio.run(
        classify_intent(llm, inbound_subject="Re: wholesale", inbound_snippet="What is your price for 100 units?")
    )
    assert decision.intent == INTENT_PRICING
    assert decision.confidence == 0.92
    assert decision.needs_pricing is True


def test_classify_intent_unparseable_is_unknown():
    llm = FakeLLM(["I am not JSON at all"])
    decision = asyncio.run(classify_intent(llm, inbound_subject="s", inbound_snippet="x"))
    assert decision.intent == INTENT_UNKNOWN
    assert decision.skip_reason == "classification_unparseable"


# --- validation gate -------------------------------------------------------


def _decision(intent, subject="Re: wholesale inquiry", body="Some body text here that is long enough to pass the length check for sure."):
    decision = ReplyDecision(intent=intent, confidence=0.9, subject=subject, body_text=body)
    decision.needs_pricing = intent == INTENT_PRICING
    decision.needs_catalog = intent == INTENT_PRODUCT_INFO
    decision.needs_meeting = intent == INTENT_MEETING
    return decision


def test_validate_blocks_forbidden_claims():
    decision = _decision(INTENT_QUESTION, body="We build CE/FCC-certified units with a 10-year warranty, very popular.")
    validate_reply(decision, offer=BookingOffer("", "l", "calcom", 30))
    assert decision.should_send is False
    assert any("forbidden_claims" in issue for issue in decision.validation_issues)


def test_validate_blocks_meeting_without_booking_link():
    decision = _decision(INTENT_MEETING, body="Happy to set up a call to discuss volumes and destinations.")
    validate_reply(decision, offer=BookingOffer("", "l", "calcom", 30))
    assert decision.should_send is False
    assert "booking_unavailable_for_meeting_intent" in decision.validation_issues


def test_validate_blocks_meeting_missing_placeholder():
    decision = _decision(INTENT_MEETING, body="Happy to set up a call to discuss volumes and destinations.")
    offer = BookingOffer("https://cal.com/somwyn/call", "book a call", "calcom", 30)
    validate_reply(decision, offer=offer)
    assert decision.should_send is False
    assert "booking_link_missing" in decision.validation_issues


def test_validate_allows_meeting_with_placeholder_and_offer():
    decision = _decision(
        INTENT_MEETING,
        body="Happy to set up a call to discuss volumes and destinations.\n\n[[BOOKING_LINK]]",
    )
    offer = BookingOffer("https://cal.com/somwyn/call", "book a call", "calcom", 30)
    validate_reply(decision, offer=offer)
    assert decision.validation_issues == []
    assert decision.should_send is True


def test_validate_blocks_hallucinated_url():
    decision = _decision(
        INTENT_PRODUCT_INFO,
        body="Please see our catalogue at https://some-other-vendor.com/catalog which has everything you need.",
    )
    validate_reply(decision, offer=BookingOffer("", "l", "calcom", 30))
    assert decision.should_send is False
    assert any(issue.startswith("unexpected_url") for issue in decision.validation_issues)


def test_validate_blocks_pricing_reply_without_moq_or_posture():
    decision = _decision(
        INTENT_PRICING,
        body="Sure, happy to help with pricing for your configuration and quantity and destination country.",
    )
    validate_reply(decision, offer=BookingOffer("", "l", "calcom", 30))
    assert decision.should_send is False
    assert "pricing_posture_missing" in decision.validation_issues
    assert "moq_missing" in decision.validation_issues


def test_validate_requires_catalog_link_for_catalog_intent():
    decision = _decision(INTENT_PRODUCT_INFO, body="The retail-ready kit contains a basin, soak and cards, 50 units MOQ, one business day.")
    validate_reply(decision, offer=BookingOffer("", "l", "calcom", 30))
    assert decision.should_send is False
    assert "catalog_link_missing" in decision.validation_issues


# --- build result ----------------------------------------------------------


def test_build_reply_result_prefixes_subject_and_renders_booking():
    decision = _decision(
        INTENT_MEETING,
        subject="Book a call",
        body="Happy to talk.\n\n[[BOOKING_LINK]]",
    )
    offer = BookingOffer("https://cal.com/somwyn/call", "book a call", "calcom", 30)
    result = build_reply_result(
        decision,
        offer=offer,
        from_name="Somwyn",
        from_email="sales@somwynsleep.com",
        to_email="buyer@acme.com",
    )
    assert result["subject"].startswith("Re:")
    assert "[[BOOKING_LINK]]" not in result["body_text"]
    assert "https://cal.com/somwyn/call" in result["body_text"]
    assert result["to_email"] == "buyer@acme.com"


# --- end-to-end runner -----------------------------------------------------


def _run_runner(monkeypatch, store, llm, sender, settings=None):
    from emailing import reply_response_runner as runner

    monkeypatch.setattr(runner, "get_settings", lambda: settings or FakeSettings())
    return asyncio.run(
        runner.run_reply_response_once(
            store,
            {"id": "default", "from_name": "Somwyn", "from_email": "sales@somwynsleep.com", "reply_to": "sales@somwynsleep.com"},
            sender=sender,
            llm_factory=lambda: llm,
        )
    )


def test_runner_sends_reply_for_pricing_intent(monkeypatch, store):
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="What is your price for 100 units?")

    llm = FakeLLM(
        [
            '{"intent":"pricing","confidence":0.95,"reason":"asks for price"}',
            '{"subject":"Re: wholesale inquiry","body":"We reply within one business day with pricing for your configuration, quantity and destination. The MOQ is 50 units and production runs about two weeks. Shall I prepare a quote?"}',
        ]
    )
    sender = FakeSender()
    result = _run_runner(monkeypatch, store, llm, sender)

    assert result["answered"] == 1
    assert len(sender.sent) == 1
    assert sender.sent[0]["to_email"] == "buyer@acme.com"
    assert "50 units" in sender.sent[0]["body_text"]

    responses = store.list_reply_responses()
    assert len(responses) == 1
    assert responses[0]["status"] == "sent"
    assert responses[0]["intent"] == INTENT_PRICING


def test_draft_reply_retries_once_on_empty_body():
    """The model sometimes returns an empty body; one retry fixes it."""
    from emailing.reply_responder import ReplyDecision, draft_reply

    llm = FakeLLM([
        '{"subject":"Re: inquiry","body":""}',
        '{"subject":"Re: inquiry","body":"The MOQ is 50 units and we reply within one business day with pricing for your configuration."}',
    ])
    decision = ReplyDecision(intent="pricing", confidence=0.9)
    asyncio.run(
        draft_reply(
            llm,
            decision,
            inbound_subject="Re: inquiry",
            inbound_snippet="What is your price?",
        )
    )
    assert decision.skip_reason == ""
    assert "MOQ is 50 units" in decision.body_text
    assert len(llm.calls) == 2  # first draft was empty, second succeeded


def test_draft_reply_gives_up_after_two_empty_bodies():
    """Two empty drafts in a row are handed to a human, not sent."""
    from emailing.reply_responder import ReplyDecision, draft_reply

    llm = FakeLLM([
        '{"subject":"Re: inquiry","body":""}',
        '{"subject":"Re: inquiry","body":""}',
    ])
    decision = ReplyDecision(intent="pricing", confidence=0.9)
    asyncio.run(
        draft_reply(
            llm,
            decision,
            inbound_subject="Re: inquiry",
            inbound_snippet="What is your price?",
        )
    )
    assert decision.skip_reason == "draft_empty"
    assert decision.body_text == ""


def test_runner_sets_thread_headers_on_the_outbound_reply(monkeypatch, store):
    """The auto-reply must carry In-Reply-To/References.

    Without them the customer's next reply has no thread anchor and
    reply-detection falls back to subject matching.

    RFC 5322: In-Reply-To names the message being answered — the
    customer's own message — and References lists the whole chain from
    our original outbound message to their reply.
    """
    _, sequence_id = _seed_sequence_with_sent_message(store)
    event_id = _seed_reply_event(store, sequence_id, snippet="What is your price?")
    with store._connect() as conn:
        conn.execute(
            "UPDATE email_reply_events SET in_reply_to = ?, reference_ids = ?,"
            " inbound_message_id = ? WHERE id = ?",
            (
                "<sent-1@somwynsleep.com>",
                "<sent-1@somwynsleep.com> <inbound-1@buyer.com>",
                "<inbound-1@buyer.com>",
                event_id,
            ),
        )

    llm = FakeLLM(
        [
            '{"intent":"pricing","confidence":0.95,"reason":"asks for price"}',
            '{"subject":"Re: wholesale inquiry","body":"The MOQ is 50 units and we reply within one business day with pricing for your configuration and quantity."}',
        ]
    )
    sender = FakeSender()
    result = _run_runner(monkeypatch, store, llm, sender)

    assert result["answered"] == 1
    sent = sender.sent[0]
    # Anchored to the customer's message, not to our earlier outbound one.
    assert sent["in_reply_to"] == "<inbound-1@buyer.com>"
    assert sent["references"]
    assert sent["references"].split() == [
        "<sent-1@somwynsleep.com>",
        "<inbound-1@buyer.com>",
    ]


def test_runner_deduplicates_reference_ids(monkeypatch, store):
    """A repeated Message-ID must not appear twice in References."""
    _, sequence_id = _seed_sequence_with_sent_message(store)
    event_id = _seed_reply_event(store, sequence_id, snippet="What is your price?")
    with store._connect() as conn:
        conn.execute(
            "UPDATE email_reply_events SET in_reply_to = ?, reference_ids = ?,"
            " inbound_message_id = ? WHERE id = ?",
            (
                "<sent-1@somwynsleep.com>",
                "<sent-1@somwynsleep.com> <sent-1@somwynsleep.com>",
                "<inbound-1@buyer.com>",
                event_id,
            ),
        )

    llm = FakeLLM(
        [
            '{"intent":"pricing","confidence":0.95,"reason":"asks for price"}',
            '{"subject":"Re: wholesale inquiry","body":"The MOQ is 50 units and we reply within one business day with pricing for your configuration and quantity."}',
        ]
    )
    sender = FakeSender()
    _run_runner(monkeypatch, store, llm, sender)

    references = sender.sent[0]["references"].split()
    assert references.count("<sent-1@somwynsleep.com>") == 1
    assert references == ["<sent-1@somwynsleep.com>", "<inbound-1@buyer.com>"]


def test_runner_falls_back_to_inbound_in_reply_to_when_no_message_id(monkeypatch, store):
    """Records stored before the inbound Message-ID was captured still
    anchor to the original thread."""
    _, sequence_id = _seed_sequence_with_sent_message(store)
    event_id = _seed_reply_event(store, sequence_id, snippet="What is your price?")
    with store._connect() as conn:
        conn.execute(
            "UPDATE email_reply_events SET in_reply_to = ?, reference_ids = ?,"
            " inbound_message_id = '' WHERE id = ?",
            (
                "<sent-1@somwynsleep.com>",
                "<sent-1@somwynsleep.com>",
                event_id,
            ),
        )

    llm = FakeLLM(
        [
            '{"intent":"pricing","confidence":0.95,"reason":"asks for price"}',
            '{"subject":"Re: wholesale inquiry","body":"The MOQ is 50 units and we reply within one business day with pricing for your configuration and quantity."}',
        ]
    )
    sender = FakeSender()
    _run_runner(monkeypatch, store, llm, sender)

    assert sender.sent[0]["in_reply_to"] == "<sent-1@somwynsleep.com>"


def test_runner_skips_not_interested(monkeypatch, store):
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="Not relevant to us, thanks.")

    llm = FakeLLM(['{"intent":"not_interested","confidence":0.9,"reason":"rejects"}'])
    sender = FakeSender()
    result = _run_runner(monkeypatch, store, llm, sender)

    assert result["answered"] == 0
    assert sender.sent == []
    assert store.list_reply_responses()[0]["status"] == "skipped"


def test_runner_holds_forbidden_reply_as_draft(monkeypatch, store):
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="What is your price?")

    llm = FakeLLM(
        [
            '{"intent":"pricing","confidence":0.95,"reason":"asks for price"}',
            '{"subject":"Re: quote","body":"We are CE/FCC-certified with a 10-year warranty. The MOQ is 50 units and we reply within one business day with pricing."}',
        ]
    )
    sender = FakeSender()
    result = _run_runner(monkeypatch, store, llm, sender)

    assert result["answered"] == 0
    assert result["drafted"] == 1
    assert sender.sent == [], "a reply with forbidden claims must never be sent"
    response = store.list_reply_responses()[0]
    assert response["status"] == "drafted"
    assert "forbidden_claims" in response["validation_issues"]


def test_runner_does_not_reply_twice_to_same_inbound(monkeypatch, store):
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="What is your price?")

    llm = FakeLLM(
        [
            '{"intent":"pricing","confidence":0.95,"reason":"asks for price"}',
            '{"subject":"Re: quote","body":"The MOQ is 50 units and we reply within one business day with pricing for your configuration and quantity."}',
        ]
    )
    sender = FakeSender()
    first = _run_runner(monkeypatch, store, llm, sender)
    assert first["answered"] == 1
    assert len(sender.sent) == 1

    # A second run must find nothing pending.
    llm2 = FakeLLM([])
    second = _run_runner(monkeypatch, store, llm2, sender)
    assert second["checked"] == 0
    assert second["answered"] == 0
    assert len(sender.sent) == 1, "one inbound reply must never produce two outbound replies"


def test_runner_respects_disabled_flag(monkeypatch, store):
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="What is your price?")

    llm = FakeLLM([])
    sender = FakeSender()
    settings = FakeSettings(email_reply_auto_response_enabled=False)
    result = _run_runner(monkeypatch, store, llm, sender, settings=settings)

    assert result["enabled"] is False
    assert result["answered"] == 0
    assert sender.sent == []


def test_runner_skips_low_confidence(monkeypatch, store):
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="maybe?")

    llm = FakeLLM(['{"intent":"pricing","confidence":0.3,"reason":"unclear"}'])
    sender = FakeSender()
    result = _run_runner(monkeypatch, store, llm, sender)

    assert result["answered"] == 0
    assert sender.sent == []
    assert store.list_reply_responses()[0]["status"] == "skipped"


def test_runner_never_answers_a_suppressed_lead(monkeypatch, store):
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="What is your price?")
    store.add_suppression(
        "buyer@acme.com",
        reason="unsubscribe",
        source="reply_detection",
        raw_ref="imap:x",
        sequence_id=sequence_id,
        created_at="2026-12-01T10:00:00+00:00",
    )

    llm = FakeLLM([])
    sender = FakeSender()
    result = _run_runner(monkeypatch, store, llm, sender)

    assert result["checked"] == 0
    assert sender.sent == []


def test_runner_records_send_failure(monkeypatch, store):
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="What is your price?")

    llm = FakeLLM(
        [
            '{"intent":"pricing","confidence":0.95,"reason":"asks for price"}',
            '{"subject":"Re: quote","body":"The MOQ is 50 units and we reply within one business day with pricing for your configuration and quantity."}',
        ]
    )
    sender = FakeSender(ok=False)
    result = _run_runner(monkeypatch, store, llm, sender)

    assert result["failed"] == 1
    assert result["answered"] == 0
    response = store.list_reply_responses()[0]
    assert response["status"] == "failed"
    assert response["error"]


# --- safety gates: baseline and own-address --------------------------------


def test_runner_ignores_replies_older_than_the_baseline(monkeypatch, store):
    """Historical reply events must never be answered retroactively.

    The production database holds old self-test replies; enabling auto-
    response without a baseline would mail answers to months-old events.
    """
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="What is your price?")

    llm = FakeLLM([])
    sender = FakeSender()
    settings = FakeSettings(email_reply_auto_response_since="2099-01-01T00:00:00+00:00")
    result = _run_runner(monkeypatch, store, llm, sender, settings=settings)

    assert result["checked"] == 0
    assert result["answered"] == 0
    assert sender.sent == []
    assert result["baseline"] == "2099-01-01T00:00:00+00:00"


def test_runner_answers_replies_after_the_baseline(monkeypatch, store):
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(store, sequence_id, snippet="What is your price?")

    llm = FakeLLM(
        [
            '{"intent":"pricing","confidence":0.95,"reason":"asks for price"}',
            '{"subject":"Re: quote","body":"The MOQ is 50 units and we reply within one business day with pricing for your configuration and quantity."}',
        ]
    )
    sender = FakeSender()
    settings = FakeSettings(email_reply_auto_response_since="2000-01-01T00:00:00+00:00")
    result = _run_runner(monkeypatch, store, llm, sender, settings=settings)

    assert result["checked"] == 1
    assert result["answered"] == 1
    assert len(sender.sent) == 1


def test_runner_never_replies_to_our_own_address(monkeypatch, store):
    """A delivery self-test arrives from our own from_email — never answer it."""
    _, sequence_id = _seed_sequence_with_sent_message(store)
    _seed_reply_event(
        store,
        sequence_id,
        from_email="sales@somwynsleep.com",
        snippet="This is a delivery-chain self-test for our own outbound pipeline.",
    )

    llm = FakeLLM([])
    sender = FakeSender()
    result = _run_runner(monkeypatch, store, llm, sender)

    assert result["answered"] == 0
    assert sender.sent == []
    # The LLM must not even be consulted for our own address.
    assert llm.calls == []
    assert store.list_reply_responses() == []
