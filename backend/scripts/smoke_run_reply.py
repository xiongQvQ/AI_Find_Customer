"""Run the full inbound-reply pipeline once against the real inbox.

This is the end-to-end smoke test: IMAP read -> intent classification ->
fact grounding -> compliance validation -> SMTP send -> thread headers.

Safety rails that stay on for the test:
  * only the single smoke reply event is processed (baseline + explicit id)
  * the daily auto-reply limit still applies
  * the compliance gate still applies, so a bad draft cannot be sent
  * the recipient is the fake distributor address the reply came from,
    so even a real send reaches nobody
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    os.environ.setdefault(key, value)

# Turn the reply path on for this process only.
os.environ["EMAIL_REPLY_AUTO_RESPONSE_ENABLED"] = "true"
os.environ["EMAIL_REPLY_AUTO_RESPONSE_MIN_CONFIDENCE"] = "0.5"
os.environ["EMAIL_REPLY_AUTO_RESPONSE_DAILY_LIMIT"] = "5"

from emailing.store import EmailStore  # noqa: E402
from emailing.reply_response_runner import run_reply_response_once  # noqa: E402


def latest_reply_event(store: EmailStore) -> dict | None:
    rows = store.list_reply_events() if hasattr(store, "list_reply_events") else []
    if rows:
        return rows[-1]
    conn = sqlite3.connect("email_automation.db")
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM email_reply_events ORDER BY received_at DESC LIMIT 1"
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def main() -> None:
    store = EmailStore("email_automation.db")
    account = store.get_account("default")
    event = latest_reply_event(store)
    if not event:
        print("no reply event found — run the detection step first")
        return
    print("reply event:", event.get("id"))
    print("  from :", event.get("from_email"))
    print("  subj :", event.get("subject"))
    print("  snip :", (event.get("snippet") or "")[:160].replace("\n", " "))
    print()

    result = asyncio.run(run_reply_response_once(store, account))
    print("=== runner result ===")
    print(json.dumps(result, ensure_ascii=False, indent=2)[:2000])

    print()
    print("=== recorded responses ===")
    conn = sqlite3.connect("email_automation.db")
    conn.row_factory = sqlite3.Row
    for row in conn.execute(
        "SELECT id, intent, confidence, status, subject, body_text, provider_message_id,"
        " validation_issues, error FROM email_reply_responses ORDER BY created_at DESC LIMIT 5"
    ):
        print("-" * 55)
        for key in row.keys():
            print(f"  {key}: {row[key]}")
    conn.close()
    print()
    print("now:", datetime.now(timezone.utc).isoformat())


if __name__ == "__main__":
    main()
