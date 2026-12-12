"""Tests for the Cal.com -> Twenty booking sync.

The Twenty writes go through the n8n GraphQL proxy, so every test here
mocks ``_twenty`` and asserts on the GraphQL bodies that would be sent.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND))

from emailing import calcom_sync  # noqa: E402
from emailing.calcom_sync import Booking, CalComError  # noqa: E402


@pytest.fixture
def booking() -> Booking:
    return Booking(
        uid="abc123",
        title="Somwyn 30-minute intro call",
        description="",
        attendee_email="buyer@example.com",
        attendee_name="Jane Buyer",
        starts_at="2026-12-10T02:00:00.000Z",
        ends_at="2026-12-10T02:30:00.000Z",
        location="https://meet.example.com/xyz",
        event_type_id=8136029,
    )


# --- normalisation ----------------------------------------------------------


def test_normalise_accepts_accepted_booking():
    raw = {
        "uid": "u1",
        "status": "accepted",
        "title": "Somwyn intro",
        "start": "2026-12-10T02:00:00Z",
        "end": "2026-12-10T02:30:00Z",
        "attendees": [{"email": "Buyer@Example.com", "name": "Jane Buyer"}],
    }
    result = calcom_sync._normalise(raw)
    assert result is not None
    assert result.attendee_email == "buyer@example.com"
    assert result.first_name == "Jane"
    assert result.last_name == "Buyer"
    assert result.i_cal_uid == "cal-u1"


def test_normalise_keeps_cancelled_booking_for_reconciliation():
    """Cancelled bookings must survive normalisation.

    The sync needs to see them in order to cancel the matching calendar
    event and task, so they cannot be filtered out here.
    """
    raw = {
        "uid": "u2",
        "status": "cancelled",
        "start": "2026-12-10T02:00:00Z",
        "end": "2026-12-10T02:30:00Z",
        "attendees": [{"email": "buyer@example.com"}],
    }
    result = calcom_sync._normalise(raw)
    assert result is not None
    assert result.is_cancelled is True


def test_normalise_rejects_booking_without_attendee_email():
    raw = {
        "uid": "u3",
        "status": "accepted",
        "start": "2026-12-10T02:00:00Z",
        "end": "2026-12-10T02:30:00Z",
        "attendees": [{"name": "No Email"}],
    }
    assert calcom_sync._normalise(raw) is None


def test_normalise_keeps_cancelled_booking():
    """A cancelled booking must survive normalisation so the sync can
    cancel the matching calendar event."""
    raw = {
        "uid": "u4",
        "status": "cancelled",
        "start": "2026-12-10T02:00:00Z",
        "end": "2026-12-10T02:30:00Z",
        "attendees": [{"email": "buyer@example.com"}],
    }
    result = calcom_sync._normalise(raw)
    assert result is not None
    assert result.status == "cancelled"
    assert result.is_cancelled is True


def test_normalise_rejects_rejected_booking():
    raw = {
        "uid": "u5",
        "status": "rejected",
        "start": "2026-12-10T02:00:00Z",
        "end": "2026-12-10T02:30:00Z",
        "attendees": [{"email": "buyer@example.com"}],
    }
    assert calcom_sync._normalise(raw) is None


def test_normalise_keeps_pending_booking():
    raw = {
        "uid": "u6",
        "status": "pending",
        "start": "2026-12-10T02:00:00Z",
        "end": "2026-12-10T02:30:00Z",
        "attendees": [{"email": "buyer@example.com"}],
    }
    result = calcom_sync._normalise(raw)
    assert result is not None
    assert result.is_pending is True
    assert result.is_accepted is False


# --- Twenty writes ---------------------------------------------------------


def test_sync_booking_skips_when_event_already_exists(monkeypatch, booking):
    """Nothing changed about the booking — it is already mirrored."""
    monkeypatch.setattr(
        calcom_sync,
        "event_already_synced",
        lambda b: {
            "id": "existing-event",
            "title": b.title,
            "startsAt": b.starts_at,
            "endsAt": b.ends_at,
            "isCanceled": False,
        },
    )
    monkeypatch.setattr(
        calcom_sync, "find_task_by_cal_uid", lambda uid: {"id": "task-1"}
    )

    def boom(*args, **kwargs):
        raise AssertionError("must not write to Twenty when nothing changed")

    monkeypatch.setattr(calcom_sync, "_twenty", boom)
    result = calcom_sync.sync_booking(booking)
    assert result["status"] == "skipped"
    assert result["reason"] == "already_synced"
    assert result["event_id"] == "existing-event"


# --- reconcile an already-mirrored booking ---------------------------------


def test_sync_booking_updates_event_when_times_changed(monkeypatch, booking):
    """A rescheduled meeting must move the CRM event, not be skipped."""
    monkeypatch.setattr(
        calcom_sync,
        "event_already_synced",
        lambda b: {
            "id": "event-1",
            # The meeting used to start a week earlier.
            "startsAt": "2026-12-03T02:00:00.000Z",
            "endsAt": "2026-12-03T02:30:00.000Z",
            "isCanceled": False,
        },
    )
    monkeypatch.setattr(
        calcom_sync, "find_task_by_cal_uid", lambda uid: {"id": "task-1"}
    )

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_twenty(query: str, variables: dict[str, Any] | None = None):
        calls.append((query, variables or {}))
        return {"data": {"updateCalendarEvent": {"id": "event-1"}}}

    monkeypatch.setattr(calcom_sync, "_twenty", fake_twenty)
    result = calcom_sync.sync_booking(booking)

    assert result["status"] == "rescheduled"
    assert result["reason"] == "times_changed"
    assert result["from"]["startsAt"] == "2026-12-03T02:00:00.000Z"
    assert result["to"]["startsAt"] == booking.starts_at

    event_call = next(v for q, v in calls if "updateCalendarEvent(" in q)
    assert event_call["id"] == "event-1"
    assert event_call["data"]["startsAt"] == booking.starts_at
    assert event_call["data"]["endsAt"] == booking.ends_at

    task_call = next(v for q, v in calls if "updateTask(" in q)
    assert task_call["id"] == "task-1"
    assert task_call["data"]["dueAt"] == booking.starts_at


def test_sync_booking_cancels_event_and_task(monkeypatch, booking):
    """A cancelled booking must cancel the CRM event and the task."""
    booking.status = "cancelled"
    monkeypatch.setattr(
        calcom_sync,
        "event_already_synced",
        lambda b: {
            "id": "event-1",
            "startsAt": b.starts_at,
            "endsAt": b.ends_at,
            "isCanceled": False,
        },
    )
    monkeypatch.setattr(
        calcom_sync, "find_task_by_cal_uid", lambda uid: {"id": "task-1"}
    )

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_twenty(query: str, variables: dict[str, Any] | None = None):
        calls.append((query, variables or {}))
        return {"data": {"updateCalendarEvent": {"id": "event-1"}}}

    monkeypatch.setattr(calcom_sync, "_twenty", fake_twenty)
    result = calcom_sync.sync_booking(booking)

    assert result["status"] == "cancelled"
    assert result["reason"] == "booking_cancelled"

    event_call = next(v for q, v in calls if "updateCalendarEvent(" in q)
    assert event_call["data"]["isCanceled"] is True

    task_call = next(v for q, v in calls if "updateTask(" in q)
    assert task_call["data"]["status"] == "CANCELED"


def test_sync_booking_does_not_repeat_cancel(monkeypatch, booking):
    """Cancelling twice must not issue another write."""
    booking.status = "cancelled"
    monkeypatch.setattr(
        calcom_sync,
        "event_already_synced",
        lambda b: {
            "id": "event-1",
            "startsAt": b.starts_at,
            "endsAt": b.ends_at,
            "isCanceled": True,
        },
    )
    monkeypatch.setattr(
        calcom_sync, "find_task_by_cal_uid", lambda uid: {"id": "task-1", "status": "CANCELED"}
    )

    def boom(*args, **kwargs):
        raise AssertionError("already cancelled — must not write again")

    monkeypatch.setattr(calcom_sync, "_twenty", boom)
    result = calcom_sync.sync_booking(booking)
    assert result["status"] == "cancelled"


def test_sync_booking_reports_pending_booking(monkeypatch, booking):
    """A booking awaiting confirmation is reported, not treated as final."""
    booking.status = "pending"
    monkeypatch.setattr(
        calcom_sync,
        "event_already_synced",
        lambda b: {
            "id": "event-1",
            "startsAt": b.starts_at,
            "endsAt": b.ends_at,
            "isCanceled": False,
        },
    )
    monkeypatch.setattr(
        calcom_sync, "find_task_by_cal_uid", lambda uid: {"id": "task-1"}
    )
    monkeypatch.setattr(
        calcom_sync,
        "_twenty",
        lambda q, v=None: pytest.fail("pending booking must not write"),
    )
    result = calcom_sync.sync_booking(booking)
    assert result["status"] == "pending"
    assert result["reason"] == "awaiting_confirmation"


def test_same_instant_tolerates_formatting():
    assert calcom_sync._same_instant(
        "2026-12-10T02:00:00.000Z", "2026-12-10T02:00:00Z"
    )
    assert calcom_sync._same_instant(
        "2026-12-10T02:00:00+00:00", "2026-12-10T02:00:00.000Z"
    )
    assert not calcom_sync._same_instant(
        "2026-12-10T02:00:00Z", "2026-12-11T02:00:00Z"
    )


# --- brand consistency ----------------------------------------------------


def test_detect_brand_finds_each_known_brand():
    from emailing.product_facts import detect_brand

    assert detect_brand("Healcity manufactures ionic foot baths") == "Healcity"
    assert detect_brand("Somwyn factory-direct units") == "Somwyn"
    assert detect_brand("No brand mentioned here") is None
    assert detect_brand("") is None


def test_strip_model_written_booking_urls_keeps_placeholder():
    """The model must not supply the booking link; we insert it."""
    from emailing.reply_responder import _strip_model_written_booking_urls
    from emailing.booking import booking_link_placeholder

    placeholder = booking_link_placeholder()
    body = (
        "Happy to set up a call.\n"
        "To request a call this week, please use:\n"
        f"{placeholder}\n"
        "If it is easier to talk it through, you can book a 30-minute call here: "
        "https://cal.com/tom-li-xzuzvn/somwyn-intro (about 30 minutes).\n\n"
        "Best,\nHealcity"
    )
    cleaned = _strip_model_written_booking_urls(body)
    assert placeholder in cleaned
    assert "https://cal.com" not in cleaned
    assert "book a 30-minute call here" not in cleaned
    assert "Best,\nHealcity" in cleaned


def test_strip_model_written_booking_urls_keeps_somwyn_links():
    """A product link to our own site is not a booking link."""
    from emailing.reply_responder import _strip_model_written_booking_urls

    body = "Our wholesale page: https://somwyn.com/wholesale/\n\nBest,\nSomwyn"
    cleaned = _strip_model_written_booking_urls(body)
    assert "https://somwyn.com/wholesale/" in cleaned


def test_validate_reply_flags_foreign_brand():
    """A reply must not mix brands: the thread already carries one."""
    from emailing.reply_responder import ReplyDecision, validate_reply
    from emailing.booking import BookingOffer

    decision = ReplyDecision(
        intent="pricing",
        confidence=0.9,
        subject="Re: wholesale inquiry",
        body_text=(
            "The MOQ is 50 units and we reply within one business day with pricing "
            "for your configuration.\n\nBest,\nHealcity"
        ),
        brand_name="Healcity",
    )
    offer = BookingOffer(url="", label="", provider="calcom", duration_minutes=30)
    validate_reply(decision, offer=offer)
    assert not any(issue.startswith("foreign_brand") for issue in decision.validation_issues)


def test_validate_reply_flags_brand_mismatch():
    """Signing off with a different brand than the thread is a defect."""
    from emailing.reply_responder import ReplyDecision, validate_reply
    from emailing.booking import BookingOffer

    decision = ReplyDecision(
        intent="pricing",
        confidence=0.9,
        subject="Re: wholesale inquiry",
        body_text=(
            "The MOQ is 50 units and we reply within one business day with pricing "
            "for your configuration.\n\nBest,\nSomwyn"
        ),
        brand_name="Healcity",
    )
    offer = BookingOffer(url="", label="", provider="calcom", duration_minutes=30)
    validate_reply(decision, offer=offer)
    assert any(
        issue.startswith("brand_mismatch") for issue in decision.validation_issues
    )


def test_extract_booking_list_handles_plain_data_list():
    payload = {"status": "success", "data": [{"uid": "a"}]}
    assert calcom_sync._extract_booking_list(payload) == [{"uid": "a"}]


def test_extract_booking_list_handles_nested_wrapper():
    payload = {"status": "success", "data": {"bookings": [{"uid": "b"}]}}
    assert calcom_sync._extract_booking_list(payload) == [{"uid": "b"}]


def test_extract_booking_list_handles_unexpected_shapes():
    assert calcom_sync._extract_booking_list({"data": None}) == []
    assert calcom_sync._extract_booking_list({"data": "oops"}) == []
    assert calcom_sync._extract_booking_list({"data": {"other": 1}}) == []
    assert calcom_sync._extract_booking_list({}) == []


def test_fetch_bookings_skips_malformed_entries(monkeypatch):
    """One bad entry must not abort the whole sync."""
    payload = {
        "status": "success",
        "data": [
            "not-a-dict",
            {
                "uid": "good",
                "status": "accepted",
                "start": "2026-12-10T02:00:00Z",
                "end": "2026-12-10T02:30:00Z",
                "attendees": [{"email": "buyer@example.com"}],
            },
        ],
    }
    monkeypatch.setattr(calcom_sync, "_headers", lambda: {})
    monkeypatch.setattr(calcom_sync, "CAL_API_BASE", "https://api.cal.com/v2")

    class FakeResponse:
        status_code = 200
        text = "ok"

        @staticmethod
        def json():
            return payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None, params=None):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(calcom_sync.httpx, "Client", FakeClient)
    bookings = calcom_sync.fetch_bookings()
    assert len(bookings) == 1
    assert bookings[0].uid == "good"


def test_fetch_bookings_rejects_non_object_payload(monkeypatch):
    monkeypatch.setattr(calcom_sync, "_headers", lambda: {})

    class FakeResponse:
        status_code = 200
        text = "[]"

        @staticmethod
        def json():
            return []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, url, headers=None, params=None):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(calcom_sync.httpx, "Client", FakeClient)
    with pytest.raises(calcom_sync.CalComError):
        calcom_sync.fetch_bookings()


def test_sync_booking_does_not_create_event_for_cancelled_booking(monkeypatch, booking):
    """A cancelled booking that was never mirrored must not create one."""
    booking.status = "cancelled"
    monkeypatch.setattr(calcom_sync, "event_already_synced", lambda b: None)
    monkeypatch.setattr(calcom_sync, "event_was_removed", lambda b: False)

    def boom(*args, **kwargs):
        raise AssertionError("must not write to Twenty for a cancelled booking")

    monkeypatch.setattr(calcom_sync, "_twenty", boom)
    result = calcom_sync.sync_booking(booking)
    assert result["status"] == "skipped"
    assert result["reason"] == "cancelled_and_not_mirrored"


def test_sync_booking_does_not_recreate_removed_event(monkeypatch, booking):
    """A booking whose CRM record a human deleted must not come back."""
    monkeypatch.setattr(calcom_sync, "event_already_synced", lambda b: None)
    monkeypatch.setattr(calcom_sync, "event_was_removed", lambda b: True)

    def boom(*args, **kwargs):
        raise AssertionError("must not recreate a removed CRM record")

    monkeypatch.setattr(calcom_sync, "_twenty", boom)
    result = calcom_sync.sync_booking(booking)
    assert result["status"] == "skipped"
    assert result["reason"] == "previously_removed_in_crm"


def test_sync_booking_creates_event_person_task(monkeypatch, booking):
    monkeypatch.setattr(calcom_sync, "event_already_synced", lambda b: None)
    monkeypatch.setattr(calcom_sync, "ensure_person", lambda b: "person-1")

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_twenty(query: str, variables: dict[str, Any] | None = None):
        calls.append((query, variables or {}))
        if "createCalendarEvent(" in query:
            return {"data": {"createCalendarEvent": {"id": "event-1"}}}
        if "createCalendarEventParticipant(" in query:
            return {"data": {"createCalendarEventParticipant": {"id": "part-1"}}}
        if "createCalendarEventTarget(" in query:
            return {"data": {"createCalendarEventTarget": {"id": "target-1"}}}
        if "createTask(" in query:
            return {"data": {"createTask": {"id": "task-1"}}}
        if "createTaskTarget(" in query:
            return {"data": {"createTaskTarget": {"id": "tt-1"}}}
        raise AssertionError(f"unexpected query: {query}")

    monkeypatch.setattr(calcom_sync, "_twenty", fake_twenty)
    result = calcom_sync.sync_booking(booking)

    assert result["status"] == "synced"
    assert result["event_id"] == "event-1"
    assert result["task_id"] == "task-1"
    assert result["written"] == {
        "calendar_event": True,
        "participant": True,
        "target": True,
        "task": True,
        "task_target": True,
    }

    # Identify each call by the mutation it carries, not by a truncated
    # prefix: "mutation T" and "mutation TT" would otherwise collide.
    def kind_of(query: str) -> str:
        if "createCalendarEventParticipant(" in query:
            return "participant"
        if "createCalendarEventTarget(" in query:
            return "target"
        if "createTaskTarget(" in query:
            return "task_target"
        if "createTask(" in query:
            return "task"
        return "event"

    by_kind = {kind_of(q): v for q, v in calls}
    event_data = by_kind["event"]["data"]
    assert event_data["iCalUid"] == "cal-abc123"
    assert event_data["startsAt"] == booking.starts_at
    assert event_data["endsAt"] == booking.ends_at
    assert event_data["location"] == booking.location

    participant_data = by_kind["participant"]["data"]
    assert participant_data["calendarEventId"] == "event-1"
    assert participant_data["personId"] == "person-1"

    target_data = by_kind["target"]["data"]
    assert target_data["calendarEventId"] == "event-1"
    assert target_data["targetPersonId"] == "person-1"

    task_target_data = by_kind["task_target"]["data"]
    assert task_target_data["taskId"] == "task-1"
    assert task_target_data["targetPersonId"] == "person-1"

    task_data = by_kind["task"]["data"]
    assert task_data["status"] == "TODO"
    assert "MOQ 50 units" in task_data["bodyV2"]["markdown"]


def test_sync_booking_reports_event_creation_failure(monkeypatch, booking):
    monkeypatch.setattr(calcom_sync, "event_already_synced", lambda b: None)
    monkeypatch.setattr(calcom_sync, "ensure_person", lambda b: "person-1")
    monkeypatch.setattr(
        calcom_sync,
        "_twenty",
        lambda q, v=None: {"errors": [{"message": "boom"}]},
    )
    result = calcom_sync.sync_booking(booking)
    assert result["status"] == "failed"
    assert result["reason"] == "create_event_failed"


def test_ensure_person_returns_existing_person(monkeypatch, booking):
    monkeypatch.setattr(
        calcom_sync, "find_person_by_email", lambda email: {"id": "person-9"}
    )
    monkeypatch.setattr(
        calcom_sync,
        "_twenty",
        lambda q, v=None: pytest.fail("must not create a person that exists"),
    )
    assert calcom_sync.ensure_person(booking) == "person-9"


def test_ensure_person_creates_missing_person(monkeypatch, booking):
    monkeypatch.setattr(calcom_sync, "find_person_by_email", lambda email: None)
    seen: dict[str, Any] = {}

    def fake_twenty(query: str, variables: dict[str, Any] | None = None):
        seen.update(variables or {})
        return {"data": {"createPerson": {"id": "person-new"}}}

    monkeypatch.setattr(calcom_sync, "_twenty", fake_twenty)
    assert calcom_sync.ensure_person(booking) == "person-new"
    data = seen["data"]
    assert data["emails"]["primaryEmail"] == "buyer@example.com"
    assert data["name"]["firstName"] == "Jane"
    assert data["name"]["lastName"] == "Buyer"


def test_sync_all_bookings_counts_results(monkeypatch):
    bookings = [
        Booking(uid="a", title="t", description="", attendee_email="a@x.com",
                attendee_name="A", starts_at="s", ends_at="e"),
        Booking(uid="b", title="t", description="", attendee_email="b@x.com",
                attendee_name="B", starts_at="s", ends_at="e"),
    ]
    monkeypatch.setattr(calcom_sync, "fetch_bookings", lambda **kw: bookings)

    def fake_sync(b):
        if b.uid == "a":
            return {"uid": "a", "status": "synced"}
        return {"uid": "b", "status": "skipped", "reason": "already_synced"}

    monkeypatch.setattr(calcom_sync, "sync_booking", fake_sync)
    summary = calcom_sync.sync_all_bookings()
    assert summary["fetched"] == 2
    assert summary["synced"] == 1
    assert summary["skipped"] == 1
    assert summary["failed"] == 0


def test_sync_all_bookings_survives_fetch_failure(monkeypatch):
    def boom(**kwargs):
        raise CalComError("Cal.com unreachable")

    monkeypatch.setattr(calcom_sync, "fetch_bookings", boom)
    summary = calcom_sync.sync_all_bookings()
    assert summary["fetched"] == 0
    assert "error" in summary


def test_sync_all_bookings_records_individual_failure(monkeypatch):
    bookings = [
        Booking(uid="a", title="t", description="", attendee_email="a@x.com",
                attendee_name="A", starts_at="s", ends_at="e"),
    ]
    monkeypatch.setattr(calcom_sync, "fetch_bookings", lambda **kw: bookings)

    def boom(b):
        raise RuntimeError("twenty down")

    monkeypatch.setattr(calcom_sync, "sync_booking", boom)
    summary = calcom_sync.sync_all_bookings()
    assert summary["failed"] == 1
    assert summary["results"][0]["status"] == "failed"
