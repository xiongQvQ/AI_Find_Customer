"""Show the placeholder cleanup against the real body that was sent."""

from __future__ import annotations

import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from emailing.body_cleanup import clean_email_body, find_placeholders

BODIES = [
    (
        "as sent to info@discountspaequipment.com",
        "Dear Discount Spa Equipment team,\n"
        "\n"
        "I noticed your company specializes in wellness and spa equipment distribution "
        "across the Los Angeles area. Given your focus on spa and wellness equipment, "
        "I wanted to reach out about a potential addition to your catalog.\n"
        "\n"
        "Healcity manufactures ionic detox foot bath machines and accessories currently "
        "available for wholesale distribution. With products currently unavailable on "
        "Amazon, this represents a white space opportunity for distributors looking to "
        "establish or expand their presence in the ionic detox foot spa market.\n"
        "\n"
        "Our product line includes home-use ionic foot spa systems, portable options, "
        "and replacement ion arrays to support recurring revenue streams.\n"
        "\n"
        "Would Healcity ionic detox products be a fit for your current catalog and "
        "customer base? Would you be open to a brief call this week to discuss wholesale "
        "terms?\n"
        "\n"
        "Best regards,\n"
        "[Your Name]\n"
        "[Your Title]\n"
        "Healcity\n"
        "[Phone Number]\n"
        "[Email Address]",
    ),
    (
        "single-line signature",
        "Hello,\n\nWe supply foot spa units wholesale.\n\n"
        "Best regards,\n[Your Name] | [Title] | Healcity | [Phone] | [Email]",
    ),
    (
        "labeled signature lines",
        "Hello,\n\nWe supply foot spa units wholesale.\n\n"
        "Best regards,\n[Your Name]\nProduct Sourcing Specialist\nHealcity Wholesale Division\n"
        "Email: [Your Email]\nPhone: [Your Phone]",
    ),
    (
        "placeholder in the body text",
        "Dear team,\n\nAs agreed on our call, please send pricing to [Your Email].\n\n"
        "Best regards,\nSomwyn Team",
    ),
]


def main() -> None:
    print("=== 真实坏邮件（ID 28）净化结果 ===")
    cleaned, removed = clean_email_body(
        BODIES[0][1], from_name="Somwyn", from_email="sales@somwynsleep.com"
    )
    print(cleaned)
    print()
    print("removed:", removed)
    print("still has placeholder?", bool(find_placeholders(cleaned)))
    print("=" * 60)

    for label, body in BODIES[1:]:
        cleaned, removed = clean_email_body(
            body, from_name="Somwyn", from_email="sales@somwynsleep.com"
        )
        print(f"=== {label} ===")
        print(cleaned)
        print("removed:", removed)
        print("still has placeholder?", bool(find_placeholders(cleaned)))
        print("-" * 60)

    print("=== DB 里还有多少待发邮件带占位符 ===")
    connection = sqlite3.connect("email_automation.db")
    connection.row_factory = sqlite3.Row
    for row in connection.execute(
        "SELECT sequence_id, step_number, status FROM email_messages"
        " WHERE status != 'sent'"
    ):
        message = connection.execute(
            "SELECT body_text FROM email_messages WHERE sequence_id = ? AND step_number = ?",
            (row["sequence_id"], row["step_number"]),
        ).fetchone()
        found = find_placeholders(message["body_text"] or "")
        if found:
            print(
                f"  seq={row['sequence_id'][:8]} step={row['step_number']} "
                f"status={row['status']} → {found}"
            )
    connection.close()


if __name__ == "__main__":
    main()
