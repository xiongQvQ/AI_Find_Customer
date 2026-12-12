"""Clean unfilled placeholders out of the queued (not yet sent) emails.

The sender now strips them on the way out, so this is not required for
correctness — it keeps the stored copy honest, which matters when
someone reads the queue to decide what to approve.
"""

from __future__ import annotations

import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from emailing.body_cleanup import clean_email_body, find_placeholders


def main() -> None:
    connection = sqlite3.connect("email_automation.db")
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT id, sequence_id, step_number, status, body_text FROM email_messages"
        " WHERE status != 'sent'"
    ).fetchall()

    cleaned_count = 0
    for row in rows:
        body = row["body_text"] or ""
        found = find_placeholders(body)
        if not found:
            continue
        cleaned, removed = clean_email_body(
            body, from_name="Somwyn", from_email="sales@somwynsleep.com"
        )
        connection.execute(
            "UPDATE email_messages SET body_text = ?, updated_at = ? WHERE id = ?",
            (cleaned, "2026-12-02T00:00:00+00:00", row["id"]),
        )
        cleaned_count += 1
        print(
            f"  seq={row['sequence_id'][:8]} step={row['step_number']} "
            f"status={row['status']} → removed {removed}"
        )

    connection.commit()
    print(f"\ncleaned {cleaned_count} queued messages")

    print("\n=== 复核：待发邮件里还有没有占位符 ===")
    remaining = 0
    for row in connection.execute(
        "SELECT id, body_text FROM email_messages WHERE status != 'sent'"
    ):
        found = find_placeholders(row["body_text"] or "")
        if found:
            remaining += 1
            print(f"  {row['id']}: {found}")
    print("remaining:", remaining)

    print("\n=== 复核：已发送邮件的历史记录（不改动，仅记录） ===")
    for row in connection.execute(
        "SELECT sequence_id, step_number, body_text FROM email_messages WHERE status = 'sent'"
    ):
        found = find_placeholders(row["body_text"] or "")
        if found:
            print(f"  seq={row['sequence_id'][:8]} step={row['step_number']} → {found}")

    connection.close()


if __name__ == "__main__":
    main()
