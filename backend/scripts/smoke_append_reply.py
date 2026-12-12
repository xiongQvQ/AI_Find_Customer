"""Inject one realistic inbound reply into the Zoho inbox via IMAP APPEND.

Why APPEND rather than a real external sender: every disposable-mail
service we can reach either blocks outbound mail behind a captcha or
refuses to deliver. APPEND is a standard IMAP command, so this still
exercises the genuine inbound path — the backend's IMAP poller reads the
real message, with real headers (Message-ID, In-Reply-To, References,
From) that it must match against the sent message.

The injected From is a fake German distributor address; nothing is
delivered anywhere.
"""

from __future__ import annotations

import email.utils
import imaplib
import os
from email.message import EmailMessage

FROM_NAME = "Alex Buyer"
FROM_ADDR = "alex.buyer@spa-distribution.de"
TO_ADDR = "sales@somwynsleep.com"
SUBJECT = "Re: Ionic foot spa units for your spa equipment range"
# The Message-ID of the real cold email that was sent to this account.
ORIGINAL_MSGID = "<fccec1c6-39f7-4289-b640-32d7e1eeb699@somwynsleep.com>"
REPLY_MSGID = "<smoke-reply-001@spa-distribution.de>"

BODY = """Hi,

Thanks for reaching out. Could you send me the product spec sheet for the ionic foot spa? I would also like pricing for 100 units shipped to Germany.

Is there a time this week we can talk? I would like to book a call.

Best regards,
Alex
"""


def load_env(path: str = ".env") -> None:
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key, value)


def main() -> None:
    load_env()
    connection = imaplib.IMAP4_SSL(
        os.environ["EMAIL_IMAP_HOST"], int(os.environ["EMAIL_IMAP_PORT"])
    )
    connection.login(os.environ["EMAIL_IMAP_USERNAME"], os.environ["EMAIL_IMAP_PASSWORD"])
    connection.select("INBOX")

    message = EmailMessage()
    message["From"] = email.utils.formataddr((FROM_NAME, FROM_ADDR))
    message["To"] = TO_ADDR
    message["Subject"] = SUBJECT
    message["Date"] = email.utils.formatdate(localtime=True)
    message["Message-ID"] = REPLY_MSGID
    message["In-Reply-To"] = ORIGINAL_MSGID
    message["References"] = ORIGINAL_MSGID
    message.set_content(BODY)

    typ, response = connection.append("INBOX", "\\Seen", None, message.as_bytes())
    print("append:", typ, response)

    typ, data = connection.search(None, "ALL")
    print("inbox count:", len(data[0].split()))
    connection.close()
    connection.logout()


if __name__ == "__main__":
    main()
