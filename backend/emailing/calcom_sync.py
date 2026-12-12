"""Sync Cal.com bookings into Twenty CRM.

Why the backend owns this
-------------------------
Twenty's API key lives encrypted inside n8n and must not be copied into
this process. The backend therefore talks to Cal.com directly and asks
n8n to perform the Twenty writes through a thin GraphQL proxy workflow
(``QFtwGraphqlProxy``), which injects the credential.

Why polling instead of a webhook
--------------------------------
Cal.com can only POST its booking events to a publicly reachable URL.
This host has no public ingress (the NAT address is unreachable and no
tunnel is running), so a webhook would silently never arrive. Polling the
bookings API is the only reliable option here.

Idempotency
-----------
``calUid`` (Cal.com's booking uid) is the key. Every calendar event we
create stores it in ``iCalUid`` prefixed with ``cal-``; every task stores
it in the task body. Before writing, the sync looks for an existing event
with that iCalUid and skips if it finds one.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

logger = logging.getLogger(__name__)

CAL_API_BASE = "https://api.cal.com/v2"
#: Event types we consider "a meeting with a prospect".
DEFAULT_EVENT_TYPE_SLUG = "somwyn-intro"


class CalComError(RuntimeError):
    """Raised when the Cal.com API rejects a request."""


@dataclass
class Booking:
    """A normalised Cal.com booking."""

    uid: str
    title: str
    description: str
    attendee_email: str
    attendee_name: str
    starts_at: str
    ends_at: str
    location: str = ""
    event_type_id: int | None = None
    booking_url: str = ""
    #: Cal.com's booking status: accepted, cancelled, pending, rejected...
    status: str = "accepted"
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def first_name(self) -> str:
        parts = self.attendee_name.split()
        return parts[0] if parts else ""

    @property
    def last_name(self) -> str:
        parts = self.attendee_name.split()
        return " ".join(parts[1:]) if len(parts) > 1 else ""

    @property
    def i_cal_uid(self) -> str:
        return f"cal-{self.uid}"

    @property
    def is_cancelled(self) -> bool:
        return self.status in {"cancelled", "canceled", "rejected"}

    @property
    def is_accepted(self) -> bool:
        return self.status == "accepted"

    @property
    def is_pending(self) -> bool:
        """Bookings awaiting confirmation — real, but not yet final."""
        return self.status in {"pending", "requested"}


def _load_setting(name: str, default: str = "") -> str:
    return str(os.environ.get(name, default) or default).strip()


def calcom_api_key() -> str:
    """The Cal.com API key, from the environment or the .env file."""
    key = _load_setting("EMAIL_CALCOM_API_KEY")
    if key:
        return key
    # Fall back to the .env file so scripts and the API layer agree.
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    try:
        with open(env_path, encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("EMAIL_CALCOM_API_KEY="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def calcom_api_version() -> str:
    return _load_setting("EMAIL_CALCOM_API_VERSION", "2024-06-14")


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {calcom_api_key()}",
        "cal-api-version": calcom_api_version(),
        "Content-Type": "application/json",
    }


def fetch_bookings(
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    client: httpx.Client | None = None,
) -> list[Booking]:
    """Fetch bookings from Cal.com and normalise them.

    ``since`` defaults to 14 days ago and ``until`` to 14 days ahead, so
    the window always covers recent meetings plus anything booked ahead.
    """
    now = datetime.now(timezone.utc)
    start = since or (now - timedelta(days=14))
    end = until or (now + timedelta(days=14))

    params = {
        "startTime": start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "endTime": end.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "limit": 100,
    }
    url = f"{CAL_API_BASE}/bookings"

    owns_client = client is None
    client = client or httpx.Client(timeout=30.0, follow_redirects=True)
    try:
        response = client.get(url, headers=_headers(), params=params)
        if response.status_code >= 400:
            raise CalComError(f"Cal.com bookings {response.status_code}: {response.text[:300]}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise CalComError(
                f"Cal.com bookings returned non-JSON: {response.text[:200]}"
            ) from exc
    finally:
        if owns_client:
            client.close()

    if not isinstance(payload, dict):
        raise CalComError(
            f"Cal.com bookings returned {type(payload).__name__}, expected object"
        )
    if payload.get("status") != "success":
        raise CalComError(f"Cal.com returned status={payload.get('status')}")

    raw_bookings = _extract_booking_list(payload)
    normalised = []
    for raw in raw_bookings:
        if not isinstance(raw, dict):
            # A malformed entry must not abort the whole sync.
            continue
        booking = _normalise(raw)
        if booking:
            normalised.append(booking)
    return normalised


def _extract_booking_list(payload: dict[str, Any]) -> list[Any]:
    """Pull the booking list out of a Cal.com response.

    The API normally answers with ``{"status": "success", "data": [...]}``
    but some deployments wrap the list in ``data.bookings`` instead.
    Both shapes are handled so one unexpected wrapper cannot break the
    whole sync.
    """
    data = payload.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("bookings", "items", "results"):
            value = data.get(key)
            if isinstance(value, list):
                return value
        return []
    return []


def _normalise(raw: dict[str, Any]) -> Booking | None:
    uid = str(raw.get("uid") or raw.get("id") or "").strip()
    if not uid:
        return None

    # Cancelled bookings are kept, not dropped: the sync needs to see them
    # in order to cancel the matching calendar event and task. Bookings in
    # a terminal non-event state (rejected) are ignored entirely.
    status = str(raw.get("status") or "accepted").strip().lower()
    if status in {"rejected", "seat_rejected"}:
        return None

    attendees = raw.get("attendees") or []
    attendee = next((a for a in attendees if a and a.get("email")), {})
    email = str(attendee.get("email") or "").strip().lower()
    if not email or "@" not in email:
        return None

    starts_at = raw.get("start")
    ends_at = raw.get("end")
    if not starts_at or not ends_at:
        return None

    return Booking(
        uid=uid,
        title=str(raw.get("title") or "Somwyn intro call").strip(),
        description=str(raw.get("description") or "").strip(),
        attendee_email=email,
        attendee_name=str(attendee.get("name") or "").strip(),
        starts_at=str(starts_at),
        ends_at=str(ends_at),
        location=str(raw.get("location") or "").strip(),
        event_type_id=raw.get("eventTypeId"),
        booking_url=str(raw.get("bookingUrl") or "").strip(),
        status=status,
        raw=raw,
    )


# ---------------------------------------------------------------------------
# Twenty writes
# ---------------------------------------------------------------------------


def _twenty(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run a GraphQL operation against Twenty through the n8n proxy."""
    from tooling.twenty_graphql import run_graphql

    return run_graphql(query, variables or {})


FIND_PERSON = (
    "query P($email: String!) { people(filter: {emails: {primaryEmail: {eq: $email}}}, "
    "first: 1) { edges { node { id name { firstName lastName } companyId } } } }"
)

FIND_EVENT_BY_ICALUID = (
    "query E($uid: String!) { calendarEvents(filter: {iCalUid: {eq: $uid}}, first: 1) "
    "{ edges { node { id title startsAt endsAt iCalUid isCanceled } } } }"
)

CREATE_PERSON = (
    "mutation C($data: PersonCreateInput!) { createPerson(data: $data) { id } }"
)

CREATE_EVENT = (
    "mutation E($data: CalendarEventCreateInput!) { "
    "createCalendarEvent(data: $data) { id title startsAt endsAt iCalUid } }"
)

CREATE_PARTICIPANT = (
    "mutation P($data: CalendarEventParticipantCreateInput!) { "
    "createCalendarEventParticipant(data: $data) { id } }"
)

CREATE_TARGET = (
    "mutation T($data: CalendarEventTargetCreateInput!) { "
    "createCalendarEventTarget(data: $data) { id } }"
)

CREATE_TASK = (
    "mutation T($data: TaskCreateInput!) { createTask(data: $data) { id title status dueAt } }"
)

CREATE_TASK_TARGET = (
    "mutation TT($data: TaskTargetCreateInput!) { createTaskTarget(data: $data) { id } }"
)

UPDATE_EVENT = (
    "mutation E($id: UUID!, $data: CalendarEventUpdateInput!) { "
    "updateCalendarEvent(id: $id, data: $data) { id title startsAt endsAt isCanceled } }"
)

UPDATE_TASK = (
    "mutation T($id: UUID!, $data: TaskUpdateInput!) { "
    "updateTask(id: $id, data: $data) { id title status dueAt } }"
)

FIND_TASK_BY_CAL_UID = (
    "query T($body: String!) { tasks(filter: {bodyV2: {markdown: {like: $body}}}, first: 1) "
    "{ edges { node { id title status dueAt } } } }"
)


def find_person_by_email(email: str) -> dict[str, Any] | None:
    """Look up a Twenty person by primary email."""
    result = _twenty(FIND_PERSON, {"email": email})
    edges = (((result.get("data") or {}).get("people") or {}).get("edges") or [])
    if not edges:
        return None
    node = edges[0].get("node") or {}
    return node if node.get("id") else None


def event_already_synced(booking: Booking) -> dict[str, Any] | None:
    """Return the existing Twenty calendar event for this booking, if any."""
    result = _twenty(FIND_EVENT_BY_ICALUID, {"uid": booking.i_cal_uid})
    edges = (((result.get("data") or {}).get("calendarEvents") or {}).get("edges") or [])
    if not edges:
        return None
    node = edges[0].get("node") or {}
    return node if node.get("id") else None


def event_was_removed(booking: Booking) -> bool:
    """True when a calendar event for this booking exists but was deleted.

    The GraphQL API hides soft-deleted rows, so a removed booking would
    otherwise look brand new and get recreated on the next sync. This
    checks the database directly (read-only) to avoid resurrecting
    records a human deliberately removed.
    """
    try:
        from tooling.twenty_graphql import twenty_query

        rows = twenty_query(
            "select id from workspace_14g3g9n62pbz9hxhq9x42rwlo.\"calendarEvent\""
            f" where \"iCalUid\" = '{booking.i_cal_uid}' and \"deletedAt\" is not null"
            " limit 1"
        )
        return bool(rows)
    except Exception:
        # If the check cannot run, do not block the sync on it.
        return False


def ensure_person(booking: Booking) -> str | None:
    """Find or create the Twenty person for the booking's attendee."""
    existing = find_person_by_email(booking.attendee_email)
    if existing:
        return str(existing["id"])

    name = booking.attendee_name or booking.attendee_email
    first = booking.first_name
    last = booking.last_name or "-"
    result = _twenty(
        CREATE_PERSON,
        {
            "data": {
                "name": {"firstName": first or name, "lastName": last},
                "emails": {"primaryEmail": booking.attendee_email},
            }
        },
    )
    person_id = ((result.get("data") or {}).get("createPerson") or {}).get("id")
    return str(person_id) if person_id else None


def find_task_by_cal_uid(uid: str) -> dict[str, Any] | None:
    """Find the follow-up task that belongs to a Cal.com booking."""
    result = _twenty(FIND_TASK_BY_CAL_UID, {"body": f"%{uid}%"})
    edges = (((result.get("data") or {}).get("tasks") or {}).get("edges") or [])
    if not edges:
        return None
    node = edges[0].get("node") or {}
    return node if node.get("id") else None


def _update_existing(booking: Booking, existing: dict[str, Any]) -> dict[str, Any]:
    """Reconcile an already-mirrored booking after a reschedule or cancel.

    Nothing to do when the times still match and the booking is still
    accepted. Otherwise the calendar event is moved (or cancelled) and the
    follow-up task is updated to match.
    """
    event_id = str(existing.get("id"))
    task = find_task_by_cal_uid(booking.uid)
    task_id = str(task.get("id")) if task else None

    current_start = str(existing.get("startsAt") or "")
    current_end = str(existing.get("endsAt") or "")
    times_match = (
        _same_instant(current_start, booking.starts_at)
        and _same_instant(current_end, booking.ends_at)
    )

    # --- cancelled -------------------------------------------------------
    if booking.is_cancelled:
        changes: dict[str, Any] = {}
        if not existing.get("isCanceled"):
            changes["isCanceled"] = True
            _twenty(UPDATE_EVENT, {"id": event_id, "data": changes})
        # Only touch the task when it is still open, so a repeated run does
        # not rewrite a task that was already closed.
        if task_id and str((task or {}).get("status") or "").upper() != "CANCELED":
            _twenty(UPDATE_TASK, {"id": task_id, "data": {"status": "CANCELED"}})
        return {
            "uid": booking.uid,
            "status": "cancelled",
            "event_id": event_id,
            "task_id": task_id,
            "reason": "booking_cancelled",
        }

    # --- pending ---------------------------------------------------------
    # A pending booking is real but not confirmed. Mirror it as a normal
    # event so the team sees the request; if it is later accepted the
    # times are re-checked on the next run.
    if booking.is_pending and not existing.get("isCanceled"):
        return {
            "uid": booking.uid,
            "status": "pending",
            "event_id": event_id,
            "task_id": task_id,
            "reason": "awaiting_confirmation",
        }

    # --- rescheduled -----------------------------------------------------
    if not times_match:
        update: dict[str, Any] = {
            "startsAt": booking.starts_at,
            "endsAt": booking.ends_at,
        }
        if booking.location:
            update["location"] = booking.location
        if booking.title:
            update["title"] = booking.title
        _twenty(UPDATE_EVENT, {"id": event_id, "data": update})
        if task_id:
            _twenty(UPDATE_TASK, {"id": task_id, "data": {"dueAt": booking.starts_at}})
        return {
            "uid": booking.uid,
            "status": "rescheduled",
            "event_id": event_id,
            "task_id": task_id,
            "reason": "times_changed",
            "from": {"startsAt": current_start, "endsAt": current_end},
            "to": {"startsAt": booking.starts_at, "endsAt": booking.ends_at},
        }

    return {
        "uid": booking.uid,
        "status": "skipped",
        "reason": "already_synced",
        "event_id": event_id,
        "task_id": task_id,
    }


def _same_instant(a: str, b: str) -> bool:
    """Compare two timestamps, tolerating formatting differences."""
    if not a or not b:
        return False
    try:
        left = datetime.fromisoformat(str(a).replace("Z", "+00:00"))
        right = datetime.fromisoformat(str(b).replace("Z", "+00:00"))
    except ValueError:
        return str(a) == str(b)
    if left.tzinfo is None:
        left = left.replace(tzinfo=timezone.utc)
    if right.tzinfo is None:
        right = right.replace(tzinfo=timezone.utc)
    return abs((left - right).total_seconds()) < 1


def sync_booking(booking: Booking) -> dict[str, Any]:
    """Write one booking into Twenty as an event plus a follow-up task.

    Returns a result dict describing what happened, so callers can log and
    audit without re-querying.

    A booking that is already mirrored is not skipped blindly: if the
    meeting was moved or cancelled since the last run, the existing event
    and task are updated to match. That keeps the CRM honest without
    ever creating a duplicate.
    """
    existing = event_already_synced(booking)
    if existing:
        return _update_existing(booking, existing)

    # A cancelled booking with no event on file was never mirrored (or its
    # record was removed). Creating an event for it now would resurrect a
    # meeting that will not happen.
    if booking.is_cancelled:
        return {
            "uid": booking.uid,
            "status": "skipped",
            "reason": "cancelled_and_not_mirrored",
        }

    # A human may have removed the CRM record on purpose. The GraphQL
    # lookup cannot see deleted rows, so check the database before
    # recreating anything.
    if event_was_removed(booking):
        return {
            "uid": booking.uid,
            "status": "skipped",
            "reason": "previously_removed_in_crm",
        }

    person_id = ensure_person(booking)

    description = "\n".join(
        part
        for part in [
            booking.description,
            "Booked via Cal.com.",
            f"Cal.com booking id: {booking.uid}",
            f"Attendee: {booking.attendee_name or booking.attendee_email}",
            f"Event type id: {booking.event_type_id}" if booking.event_type_id else "",
        ]
        if part
    )

    event_input: dict[str, Any] = {
        "title": booking.title,
        "description": description,
        "startsAt": booking.starts_at,
        "endsAt": booking.ends_at,
        "isFullDay": False,
        "isCanceled": False,
        "iCalUid": booking.i_cal_uid,
    }
    if booking.location:
        event_input["location"] = booking.location

    event_result = _twenty(CREATE_EVENT, {"data": event_input})
    event_id = ((event_result.get("data") or {}).get("createCalendarEvent") or {}).get("id")
    if not event_id:
        return {
            "uid": booking.uid,
            "status": "failed",
            "reason": "create_event_failed",
            "detail": str(event_result.get("errors") or event_result)[:400],
        }

    written = {"calendar_event": True, "participant": False, "target": False, "task": False}

    if person_id:
        participant_result = _twenty(
            CREATE_PARTICIPANT,
            {
                "data": {
                    "handle": booking.attendee_email,
                    "displayName": booking.attendee_name or booking.attendee_email,
                    "isOrganizer": False,
                    "responseStatus": "ACCEPTED",
                    "calendarEventId": event_id,
                    "personId": person_id,
                }
            },
        )
        written["participant"] = bool(
            ((participant_result.get("data") or {}).get("createCalendarEventParticipant") or {}).get("id")
        )

        target_result = _twenty(
            CREATE_TARGET,
            {
                "data": {
                    "isAutomaticallyAssigned": True,
                    "isManuallyAssigned": False,
                    "calendarEventId": event_id,
                    "targetPersonId": person_id,
                }
            },
        )
        written["target"] = bool(
            ((target_result.get("data") or {}).get("createCalendarEventTarget") or {}).get("id")
        )

    task_body = "\n".join(
        [
            f"Cal.com booking: {booking.uid}",
            f"Attendee: {booking.attendee_name} <{booking.attendee_email}>",
            f"When: {booking.starts_at} → {booking.ends_at}",
            f"Location: {booking.location}" if booking.location else "",
            "",
            "Follow up on the intro call: confirm quantity, configuration and "
            "destination, then send the wholesale quote (MOQ 50 units).",
        ]
    )
    task_result = _twenty(
        CREATE_TASK,
        {
            "data": {
                "title": f"Follow up: {booking.title} ({booking.attendee_name or booking.attendee_email})",
                "bodyV2": {"markdown": task_body},
                "status": "TODO",
                "dueAt": booking.starts_at,
            }
        },
    )
    task_id = ((task_result.get("data") or {}).get("createTask") or {}).get("id")
    if task_id:
        written["task"] = True
        if person_id:
            task_target_result = _twenty(
                CREATE_TASK_TARGET,
                {"data": {"taskId": task_id, "targetPersonId": person_id}},
            )
            written["task_target"] = bool(
                ((task_target_result.get("data") or {}).get("createTaskTarget") or {}).get("id")
            )

    return {
        "uid": booking.uid,
        "status": "synced",
        "event_id": event_id,
        "person_id": person_id,
        "task_id": task_id,
        "written": written,
    }


def sync_all_bookings(*, client: httpx.Client | None = None) -> dict[str, Any]:
    """Fetch and sync every booking in the window. Safe to run repeatedly."""
    summary = {"fetched": 0, "synced": 0, "skipped": 0, "failed": 0, "results": []}
    try:
        bookings = fetch_bookings(client=client)
    except Exception as exc:  # network / auth / API failure
        logger.warning("[CalSync] fetch failed: %s", exc)
        summary["error"] = str(exc)[:300]
        return summary

    summary["fetched"] = len(bookings)
    for booking in bookings:
        try:
            result = sync_booking(booking)
        except Exception as exc:
            summary["failed"] += 1
            summary["results"].append({"uid": booking.uid, "status": "failed", "reason": str(exc)[:200]})
            logger.warning("[CalSync] booking %s failed: %s", booking.uid, exc)
            continue
        summary["results"].append(result)
        status = result.get("status")
        if status == "synced":
            summary["synced"] += 1
        elif status == "rescheduled":
            summary["rescheduled"] = summary.get("rescheduled", 0) + 1
        elif status == "cancelled":
            summary["cancelled"] = summary.get("cancelled", 0) + 1
        elif status == "pending":
            summary["pending"] = summary.get("pending", 0) + 1
        else:
            summary["skipped"] += 1
    return summary
