"""Full end-to-end re-verification with the corrected thread semantics.

Steps:
  1. append a fresh inbound reply to the Zoho inbox (IMAP APPEND)
  2. run the real IMAP detection
  3. run the real reply pipeline (classification, grounding, gate, SMTP)
  4. print the resulting outbound headers

The injected From is a fake distributor address; the recipient of our
reply is that fake address, so nothing reaches a real person.
"""

from __future__ import annotations

import asyncio
import email.utils
import imaplib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from email.message import EmailMessage

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    os.environ.setdefault(key, value)

os.environ["EMAIL_REPLY_AUTO_RESPONSE_ENABLED"] = "true"
os.environ["EMAIL_REPLY_AUTO_RESPONSE_MIN_CONFIDENCE"] = "0.5"

FROM_ADDR = "alex.buyer@spa-distribution.de"
FROM_NAME = "Alex Buyer"
TO_ADDR = "sales@somwynsleep.com"
ORIGINAL_MSGID = "<fccec1c6-39f7-4289-b640-32d7e1eeb699@somwynsleep.com>"
REPLY_MSGID = "<smoke-reply-002@spa-distribution.de>"

BODY = """Hi,

Could you send me the spec sheet for the ionic foot spa? I would also like pricing for 100 units shipped to Germany.

Is there a time this week we can talk? I would like to book a call.

Best regards,
Alex
"""


def append_reply() -> None:
    connection = imaplib.IMAP4_SSL(
        os.environ["EMAIL_IMAP_HOST"], int(os.environ["EMAIL_IMAP_PORT"])
    )
    connection.login(os.environ["EMAIL_IMAP_USERNAME"], os.environ["EMAIL_IMAP_PASSWORD"])
    connection.select("INBOX")

    message = EmailMessage()
    message["From"] = email.utils.formataddr((FROM_NAME, FROM_ADDR))
    message["To"] = TO_ADDR
    message["Subject"] = "Re: Ionic foot spa units for your spa equipment range"
    message["Date"] = email.utils.formatdate(localtime=True)
    message["Message-ID"] = REPLY_MSGID
    message["In-Reply-To"] = ORIGINAL_MSGID
    message["References"] = ORIGINAL_MSGID
    message.set_content(BODY)

    typ, response = connection.append("INBOX", "\\Seen", None, message.as_bytes())
    print("append:", typ, response)
    connection.close()
    connection.logout()


def main() -> None:
    append_reply()
    print()

    from emailing.store import EmailStore
    from emailing.reply_detector import run_reply_detection_once
    from emailing.reply_response_runner import run_reply_response_once

    store = EmailStore("email_automation.db")
    account = store.get_account("default")
    now = datetime.now(timezone.utc).isoformat()

    detected = asyncio.run(run_reply_detection_once(store, account, now_iso=now))
    print("detection:", json.dumps(detected, ensure_ascii=False))

    connection = sqlite3.connect("email_automation.db")
    connection.row_factory = sqlite3.Row
    row = connection.execute(
        "SELECT id, from_email, in_reply_to, reference_ids, inbound_message_id"
        " FROM email_reply_events ORDER BY received_at DESC LIMIT 1"
    ).fetchone()
    connection.close()
    print("latest event:", dict(row))
    print()

    result = asyncio.run(run_reply_response_once(store, account))
    print("runner:", json.dumps(result, ensure_ascii=False))
    print()

    connection = sqlite3.connect("email_automation.db")
    connection.row_factory = sqlite3.Row
    for row in connection.execute(
        "SELECT intent, confidence, status, subject, body_text, validation_issues,"
        " provider_message_id FROM email_reply_responses ORDER BY created_at DESC LIMIT 1"
    ):
        print("--- recorded response ---")
        for key in row.keys():
            print(f"  {key}: {row[key]}")
    connection.close()


if __name__ == "__main__":
    main()
