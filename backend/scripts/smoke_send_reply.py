"""Send one real reply from the throwaway mail.tm inbox.

Used to smoke-test the inbound path end to end: a real customer-style
reply goes out to sales@somwynsleep.com, and the backend's IMAP poller
picks it up, classifies it and drafts a response.

The recipient is our own sales address and the sender is a disposable
mail.tm account, so no real prospect is contacted.
"""

from __future__ import annotations

import json
import urllib.request

API = "https://api.mail.tm"
TOKEN = open("/tmp/mailtm_token.txt", encoding="utf-8").read().strip()
ADDRESS = open("/tmp/mailtm_addr.txt", encoding="utf-8").read().strip()
INBOUND_MSGID = open("/tmp/inbound_msgid.txt", encoding="utf-8").read().strip()

BODY = """Hi,

Thanks for reaching out. Could you send me the product spec sheet for the ionic foot spa? I would also like to know pricing for 100 units shipped to Germany.

Is there a time this week we can talk? I would like to book a call.

Best regards,
Alex
"""


def post(path: str, payload: dict[str, object]) -> dict[str, object]:
    request = urllib.request.Request(
        f"{API}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> None:
    result = post(
        "/messages",
        {
            "from": {"address": ADDRESS, "name": "Alex Buyer"},
            "to": [{"address": "sales@somwynsleep.com", "name": "Somwyn"}],
            "subject": "Re: Ionic foot spa units for your spa equipment range",
            "text": BODY,
            "inReplyTo": INBOUND_MSGID,
        },
    )
    print("sent id      :", result.get("id"))
    print("msgid        :", result.get("msgid"))
    print("inReplyTo    :", result.get("inReplyTo"))
    print("subject      :", result.get("subject"))


if __name__ == "__main__":
    main()
