"""Repair the queued cold-email bodies that carry invented content.

Two defects reached the queue and would have gone out on 2026-12-04:

1. A fabricated signature — a personal name, a job title, a 555 phone
   number, an email address and a website that all point at
   ``healcity.com``. That domain is a real, unrelated third-party site
   ("Heal City — Health, Fitness and Lifestyle Online Magazine"), so the
   mail would have pointed the prospect at a stranger's website and
   addressed mail to a stranger's inbox.

2. A MOQ of 10 units where the factory's wholesale page states 50. The
   claim was written as "Our standard wholesale MOQ is 10 units per
   order", which the phrase blacklist did not match.

The bodies are repaired here rather than by regenerating them: the copy
was already reviewed, and a regeneration would change what the prospect
would read for reasons unrelated to the defect.

Historical rows that were already sent are NOT touched — they are the
audit record of what the prospect actually received.

Run:
    env -u PYTHONPATH .venv/bin/python scripts/repair_queued_bodies.py
    env -u PYTHONPATH .venv/bin/python scripts/repair_queued_bodies.py --dry-run
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))

from emailing.body_cleanup import clean_email_body  # noqa: E402
from emailing.product_facts import detect_brand, find_forbidden_claims  # noqa: E402

DB_PATH = BACKEND_ROOT / "email_automation.db"

# Phrasings that state a minimum order quantity. The real one is 50
# units; any other number next to MOQ is a claim we never made.
MOQ_SENTENCE_PATTERN = re.compile(
    r"(Our\s+(?:standard\s+)?(?:wholesale\s+)?minimum\s+order\s+(?:quantity\s+)?is\s+"
    r"|Our\s+(?:standard\s+)?(?:wholesale\s+)?MOQ\s+is\s+"
    r"|The\s+(?:minimum\s+order\s+(?:quantity\s+)?|MOQ)\s+is\s+"
    r"|MOQ\s+(?:is|of)\s+)"
    r"\d+\s*(?:units?|pieces?|pcs?)\b",
    re.IGNORECASE,
)

REPLACEMENT_SENTENCE = "Our standard wholesale MOQ is 50 units per order."

# Facts we are allowed to state, taken from the wholesale page.
KNOWN_FACTS = {
    "50": "50 units",
}


def repair_moq(body: str) -> tuple[str, list[str]]:
    """Replace any wrong MOQ quantity with the real one."""
    notes: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        quantity = match.group(0)
        number = re.search(r"\d+", quantity).group(0)
        if number in KNOWN_FACTS:
            return quantity
        notes.append(f"MOQ {number} -> 50")
        prefix = match.group(1)
        return f"{prefix}{KNOWN_FACTS['50']}"

    repaired = MOQ_SENTENCE_PATTERN.sub(_replace, body)
    return repaired, notes


def repair_body(body: str, subject: str, *, known_emails: set[str]) -> tuple[str, list[str]]:
    """Repair one body: MOQ first, then the signature."""
    text, moq_notes = repair_moq(body)

    brand = detect_brand(f"{subject}\n{text}") or ""
    cleaned, removed = clean_email_body(
        text,
        brand=brand,
        known_emails=known_emails,
    )

    notes = list(moq_notes)
    notes.extend(removed)
    return cleaned, notes


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    # Addresses we genuinely send from — exempt from the signature
    # cleanup, so our own reply address is not stripped.
    known_emails = set()
    for row in conn.execute(
        "SELECT from_email, reply_to, smtp_username FROM email_accounts"
    ):
        for key in ("from_email", "reply_to", "smtp_username"):
            value = row[key]
            if value:
                known_emails.add(str(value).strip())
    if not known_emails:
        known_emails = {"sales@somwynsleep.com"}

    rows = conn.execute(
        """SELECT m.id, m.step_number, m.subject, m.body_text, m.status,
                  s.lead_email
             FROM email_messages m
             JOIN lead_email_sequences s ON s.id = m.sequence_id
            WHERE m.status = 'pending'
            ORDER BY s.lead_email, m.step_number"""
    ).fetchall()

    print(f"待修复 pending 消息: {len(rows)} 条")
    print(f"已知真实邮箱: {sorted(known_emails)}")
    print()

    changed = 0
    for row in rows:
        body = row["body_text"] or ""
        subject = row["subject"] or ""
        repaired, notes = repair_body(body, subject, known_emails=known_emails)

        before_claims = find_forbidden_claims(body)
        after_claims = find_forbidden_claims(repaired)

        status = "修" if repaired != body else "—"
        print(f"[{status}] {row['lead_email']} step{row['step_number']}")
        if notes:
            for note in notes:
                print(f"      - {note}")
        if before_claims:
            print(f"      修复前违规: {before_claims}")
        if after_claims:
            print(f"      ⚠ 修复后仍违规: {after_claims}")
        if not notes and repaired == body:
            print("      无需修改")

        if repaired != body:
            changed += 1
            if not args.dry_run:
                conn.execute(
                    "UPDATE email_messages SET body_text = ?, updated_at = ? WHERE id = ?",
                    (repaired, "2026-12-02T22:30:00+00:00", row["id"]),
                )

    print()
    if args.dry_run:
        print("DRY RUN：未写库")
        conn.rollback()
    else:
        conn.commit()
        print(f"已更新 {changed} 条")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
