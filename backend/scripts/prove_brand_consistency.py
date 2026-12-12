"""Verify that an auto-reply keeps the brand of the thread it answers.

The three live campaigns went out under the Healcity brand. If a prospect
from one of those replies, the auto-reply must sign off as Healcity — a
thread that starts Healcity and continues Somwyn reads as two unrelated
companies writing to the same customer.

Nothing is sent: the sender is replaced with a recorder, and the LLM is
the real one, so the whole classification → draft → validate path runs.
"""

from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    os.environ.setdefault(key, value)

os.environ["EMAIL_REPLY_AUTO_RESPONSE_ENABLED"] = "true"
os.environ["EMAIL_REPLY_AUTO_RESPONSE_MIN_CONFIDENCE"] = "0.5"

import sqlite3

from emailing.store import EmailStore
from emailing.reply_response_runner import run_reply_response_once
from emailing.product_facts import detect_brand


class RecordingSender:
    """Captures the outbound message instead of sending it."""

    def __init__(self):
        self.sent = []

    async def __call__(self, account, **kwargs):
        self.sent.append(kwargs)
        return {"ok": True, "provider": "recorder", "provider_message_id": "<recorded>"}


def find_healcity_sequence(store: EmailStore) -> tuple[str, str]:
    connection = sqlite3.connect("email_automation.db")
    connection.row_factory = sqlite3.Row
    for row in connection.execute(
        "SELECT id, lead_email FROM lead_email_sequences WHERE id != 'seq-self'"
    ):
        messages = store.list_messages_for_sequence(row["id"])
        body = "\n".join(str(m.get("body_text") or "") for m in messages)
        if detect_brand(body) == "Healcity":
            connection.close()
            return str(row["id"]), str(row["lead_email"])
    connection.close()
    raise SystemExit("no Healcity sequence found")


def main() -> None:
    store = EmailStore("email_automation.db")
    account = store.get_account("default")
    sequence_id, lead_email = find_healcity_sequence(store)
    print("sequence :", sequence_id)
    print("lead     :", lead_email)
    print()

    # Create a reply event that looks like the prospect asking for details.
    connection = sqlite3.connect("email_automation.db")
    connection.row_factory = sqlite3.Row
    event = connection.execute(
        "SELECT id, subject, provider_message_id FROM email_messages"
        " WHERE sequence_id = ? AND status = 'sent' ORDER BY step_number LIMIT 1",
        (sequence_id,),
    ).fetchone()
    connection.close()

    import uuid
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    event_id = str(uuid.uuid4())
    connection = sqlite3.connect("email_automation.db")
    connection.execute(
        "INSERT INTO email_reply_events (id, sequence_id, message_id, from_email, subject,"
        " snippet, received_at, raw_ref, created_at, in_reply_to, reference_ids,"
        " inbound_message_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            event_id,
            sequence_id,
            str(event["id"]),
            lead_email,
            str(event["subject"] or "Re: inquiry"),
            "Could you send me the product spec sheet and pricing for 100 units? "
            "I would also like to book a call this week.",
            now,
            f"smoke:{event_id}",
            now,
            str(event["provider_message_id"] or ""),
            str(event["provider_message_id"] or ""),
            f"<brand-check-{event_id}@example.com>",
        ),
    )
    connection.commit()
    connection.close()
    print("injected reply event:", event_id)
    print()

    sender = RecordingSender()
    result = asyncio.run(run_reply_response_once(store, account, sender=sender))
    print("runner:", result)
    print()

    if not sender.sent:
        print("RESULT: no reply was produced (the draft was held for review)")
    else:
        body = sender.sent[0]["body_text"]
        used = detect_brand(body)
        print("RESULT: brand used in the reply =", used)
        print("        expected                = Healcity")
        print("        body:")
        for line in body.splitlines():
            print("          ", line)
        if used != "Healcity":
            print("        VERDICT: FAIL — the reply changed brand mid-thread")
        else:
            print("        VERDICT: PASS — brand stays consistent with the thread")

    connection = sqlite3.connect("email_automation.db")
    connection.execute("DELETE FROM email_reply_responses")
    connection.execute("DELETE FROM email_reply_events WHERE id = ?", (event_id,))
    connection.commit()
    connection.close()
    print()
    print("cleaned up the injected event")


if __name__ == "__main__":
    main()
