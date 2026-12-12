"""Re-run the reply pipeline for one inbound event with LLM tracing.

The response table is cleared first so the run is not skipped by the
idempotency guard, and every LLM response is printed so we can see what
the model actually returned.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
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

from tools.llm_client import LLMTool  # noqa: E402

_original_generate = LLMTool.generate


async def _traced_generate(self, prompt, **kwargs):
    raw = await _original_generate(self, prompt, **kwargs)
    print(f"[TRACE] model={self.model} rawlen={len(str(raw))}")
    print("[TRACE] raw:", str(raw)[:1200])
    print()
    return raw


LLMTool.generate = _traced_generate

from emailing.store import EmailStore  # noqa: E402
from emailing.reply_response_runner import run_reply_response_once  # noqa: E402


def main() -> None:
    connection = sqlite3.connect("email_automation.db")
    connection.execute("DELETE FROM email_reply_responses")
    connection.commit()
    connection.close()
    print("cleared email_reply_responses")
    print()

    store = EmailStore("email_automation.db")
    account = store.get_account("default")
    result = asyncio.run(run_reply_response_once(store, account))
    print("=== result ===", result)
    print()

    connection = sqlite3.connect("email_automation.db")
    connection.row_factory = sqlite3.Row
    for row in connection.execute(
        "SELECT intent, confidence, status, subject, body_text, validation_issues, error"
        " FROM email_reply_responses"
    ):
        print("-" * 55)
        for key in row.keys():
            print(f"  {key}: {row[key]}")
    connection.close()


if __name__ == "__main__":
    main()
