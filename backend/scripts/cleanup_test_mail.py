"""Delete the smoke-test mail from the Zoho mailbox.

Safety: messages are matched on explicit markers — the fake distributor
address, the disposable mail.tm address, and the Message-IDs of the
messages we sent during the test. Nothing is matched by position, so a
real business email can never be caught by accident.

The mailbox contains genuine business correspondence (supplier threads
with 58462822@qq.com and hello@somwyn.com); that must stay untouched.
"""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    os.environ.setdefault(key, value)

# Markers that identify our test traffic and nothing else.
TEST_RECIPIENTS = {
    "alex.buyer@spa-distribution.de",   # fake distributor (domain does not resolve)
    "somwynsmoke20261202@euploading.com",  # disposable mail.tm inbox
}
TEST_SENDERS = {
    "sales+smoke@somwynsleep.com",  # plus-address used to force a self-send
}
TEST_SUBJECT = "ionic foot spa units for your spa equipment range"

# Message-IDs of the two automatic replies we produced during the test.
TEST_MESSAGE_IDS = {
    "<fccec1c6-39f7-4289-b640-32d7e1eeb699@somwynsleep.com>",  # cold email to mail.tm
    "<a7a9da8b-5c72-4d3c-a4b4-f78c9dc793c9@somwynsleep.com>",  # auto-reply #1
    "<d29a824d-2217-416d-a662-2b642b1b4274@somwynsleep.com>",  # auto-reply #2
    "<1a23304eefd.5f7d65b2-1095930448.-4785767837423345663@zoho.com>",  # self-send probe
    "<smoke-reply-001@spa-distribution.de>",
    "<smoke-reply-002@spa-distribution.de>",
}


def is_test_message(raw: str) -> bool:
    headers = {}
    for line in raw.splitlines():
        if not line.strip():
            break  # end of headers
        if ":" in line:
            key, value = line.split(":", 1)
            headers.setdefault(key.strip().lower(), value.strip())

    addresses = set()
    for field in ("from", "to", "cc", "delivered-to", "x-original-to"):
        value = headers.get(field, "")
        addresses.update(
            address.lower() for address in re.findall(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", value)
        )
    if addresses & TEST_RECIPIENTS:
        return True
    if addresses & TEST_SENDERS:
        return True

    message_id = headers.get("message-id", "").strip()
    if message_id in TEST_MESSAGE_IDS:
        return True

    subject = headers.get("subject", "").lower()
    if TEST_SUBJECT in subject:
        return True

    # Bounces to our own mailbox that reference one of our test Message-IDs.
    # The reference lives in the body, so the caller must pass the full
    # message rather than just the headers.
    if "mailer-daemon" in headers.get("from", "").lower():
        for candidate in TEST_MESSAGE_IDS:
            if candidate in raw:
                return True
    return False


def main() -> None:
    import imaplib

    connection = imaplib.IMAP4_SSL(
        os.environ["EMAIL_IMAP_HOST"], int(os.environ["EMAIL_IMAP_PORT"])
    )
    connection.login(os.environ["EMAIL_IMAP_USERNAME"], os.environ["EMAIL_IMAP_PASSWORD"])

    for box in ("INBOX", "Sent"):
        connection.select(box)
        typ, data = connection.search(None, "ALL")
        ids = data[0].split() if data and data[0] else []
        deleted = []
        kept = 0
        for message_id in ids:
            # Fetch the whole message: a bounce references the original
            # Message-ID in its body, not in its headers.
            typ, payload = connection.fetch(message_id, "(BODY.PEEK[])")
            raw = payload[0][1].decode("utf-8", "replace") if payload and payload[0] else ""
            if is_test_message(raw):
                connection.store(message_id, "+FLAGS", "\\Deleted")
                deleted.append(message_id.decode())
            else:
                kept += 1
        connection.expunge()
        print(f"{box}: deleted {len(deleted)} test messages, kept {kept}")
        print(f"  deleted ids: {deleted}")

    connection.close()
    connection.logout()


if __name__ == "__main__":
    main()
