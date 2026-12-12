"""Meeting booking links for inbound replies.

Design
------
A booking link is a plain URL the customer clicks to self-serve a slot.
Two providers are supported:

- ``calcom``  — a Cal.com event type link (e.g. https://cal.com/somwyn/wholesale-call).
  No API key is needed to publish a booking link; the customer books on Cal.com's
  own page and Cal.com sends its own confirmation.
- ``google``  — a Google Calendar appointment-schedule page (the "Book a meeting"
  scheduling page tied to a Google account). Also keyless.

Why link-based rather than API-integrated
------------------------------------------
An API-integrated calendar (Cal.com API + webhook -> Twenty calendarEvent)
needs OAuth, a paid plan for team webhooks, and a second live dependency.
The link gets the customer booked in the same round trip with zero new
credentials, and it is what the customer asked for ("客户点了自己约").

The link is also the ONLY part that can be embedded in an email body. So the
booking capability lives here as a pure string provider, and the reply agent
only ever sees a URL. If we later add Cal.com webhooks, that is a separate
module and does not change the reply agent.

Configuration
-------------
``EMAIL_BOOKING_URL``       — the booking link to embed (blank = no booking offered).
``EMAIL_BOOKING_PROVIDER``  — "calcom" | "google" | "custom" (label only).
``EMAIL_BOOKING_ENABLED``   — master switch.
``EMAIL_BOOKING_LABEL``     — the link text shown to the customer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

DEFAULT_LABEL = "book a 30-minute call"
DEFAULT_DURATION_MINUTES = 30


@dataclass(frozen=True)
class BookingOffer:
    """A resolved booking offer, ready to embed in an email body."""

    url: str
    label: str
    provider: str
    duration_minutes: int

    @property
    def available(self) -> bool:
        return bool(self.url)


def resolve_booking_offer(settings: Any) -> BookingOffer:
    """Build the booking offer from settings.

    Returns an unavailable offer when booking is disabled or unconfigured, so
    callers never have to branch on None.
    """
    url = str(getattr(settings, "email_booking_url", "") or "").strip()
    enabled = bool(getattr(settings, "email_booking_enabled", False))
    provider = str(getattr(settings, "email_booking_provider", "") or "custom").strip().lower()
    label = str(getattr(settings, "email_booking_label", "") or "").strip() or DEFAULT_LABEL
    duration = int(getattr(settings, "email_booking_duration_minutes", DEFAULT_DURATION_MINUTES) or DEFAULT_DURATION_MINUTES)

    if not enabled or not url:
        return BookingOffer(url="", label=label, provider=provider, duration_minutes=duration)
    return BookingOffer(url=url, label=label, provider=provider, duration_minutes=duration)


def booking_sentence(offer: BookingOffer) -> str:
    """One-line, ready-to-use sentence that embeds the booking link.

    Plain text only — the email pipeline sends text/plain bodies.
    """
    if not offer.available:
        return ""
    return (
        f"If it is easier to talk it through, you can {offer.label} here: {offer.url} "
        f"(about {offer.duration_minutes} minutes)."
    )


def booking_link_placeholder() -> str:
    """Marker the reply agent leaves in place of a booking link.

    The agent is told to emit this token; the renderer swaps it for the real
    URL only when one is configured. This keeps the LLM from ever inventing
    a URL — a hallucinated booking link is worse than no link at all.
    """
    return "[[BOOKING_LINK]]"


def render_booking_placeholder(body: str, offer: BookingOffer) -> str:
    """Replace the placeholder token with the real booking sentence."""
    token = booking_link_placeholder()
    text = str(body or "")
    if token not in text:
        return text
    if not offer.available:
        # Drop the sentence cleanly instead of leaving a dangling token.
        return text.replace(token, "").replace("  ", " ").strip()
    return text.replace(token, booking_sentence(offer))
