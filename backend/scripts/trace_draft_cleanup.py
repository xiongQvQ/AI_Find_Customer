"""Trace the reply draft before and after the booking-URL cleanup.

Answers one question: does the model sometimes write the booking URL
itself, and is that URL removed before the reply goes out?
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    os.environ.setdefault(key, value)

os.environ["EMAIL_REPLY_AUTO_RESPONSE_ENABLED"] = "true"
os.environ["EMAIL_REPLY_AUTO_RESPONSE_MIN_CONFIDENCE"] = "0.5"

from emailing import reply_responder
import emailing.reply_response_runner as runner_module
from emailing.store import EmailStore


class Recorder:
    def __init__(self):
        self.sent = []

    async def __call__(self, account, **kwargs):
        self.sent.append(kwargs)
        return {"ok": True, "provider": "recorder", "provider_message_id": "<recorded>"}


def main() -> None:
    original_draft = reply_responder.draft_reply

    async def traced(*args, **kwargs):
        decision = await original_draft(*args, **kwargs)
        print("=== body after draft (post-cleanup) ===")
        print(decision.body_text)
        print("=== contains a booking URL?", "cal.com" in decision.body_text)
        print()
        return decision

    reply_responder.draft_reply = traced
    runner_module.draft_reply = traced

    store = EmailStore("email_automation.db")
    account = store.get_account("default")

    connection = sqlite3.connect("email_automation.db")
    connection.row_factory = sqlite3.Row
    sequence = connection.execute(
        "SELECT id, lead_email FROM lead_email_sequences"
        " WHERE lead_email = 'info@discountspaequipment.com'"
    ).fetchone()
    message = connection.execute(
        "SELECT id, subject, provider_message_id FROM email_messages"
        " WHERE sequence_id = ? AND status = 'sent' LIMIT 1",
        (sequence["id"],),
    ).fetchone()

    now = datetime.now(timezone.utc).isoformat()
    event_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO email_reply_events (id, sequence_id, message_id, from_email, subject,"
        " snippet, received_at, raw_ref, created_at, in_reply_to, reference_ids,"
        " inbound_message_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            event_id,
            sequence["id"],
            message["id"],
            sequence["lead_email"],
            message["subject"] or "Re: inquiry",
            "Please send the spec sheet and pricing for 100 units. Can we book a call this week?",
            now,
            f"smoke:{event_id}",
            now,
            message["provider_message_id"] or "",
            message["provider_message_id"] or "",
            f"<trace-{event_id}@example.com>",
        ),
    )
    connection.commit()
    connection.close()

    sender = Recorder()
    result = asyncio.run(runner_module.run_reply_response_once(store, account, sender=sender))
    print("runner:", result)
    if sender.sent:
        print()
        print("=== final body handed to the sender ===")
        print(sender.sent[0]["body_text"])
        print()
        print("final body contains a booking URL?", "cal.com" in sender.sent[0]["body_text"])

    connection = sqlite3.connect("email_automation.db")
    connection.execute("DELETE FROM email_reply_responses")
    connection.execute("DELETE FROM email_reply_events WHERE id = ?", (event_id,))
    connection.commit()
    connection.close()


if __name__ == "__main__":
    main()
