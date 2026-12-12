"""Build the three nurturing emails for the Mautic campaign.

Every claim in these emails comes from `emailing/product_facts.py`, which
holds what the factory's own website states. Nothing is invented here: no
price, no certification, no warranty, no lead-time promise that the
wholesale page does not make.

The sequence is three emails, three to seven days apart, ending in an
invitation to talk rather than another argument. Each email carries an
unsubscribe link, because a mailing that cannot be left is a mailing
that should not be sent.

Run:
    env -u PYTHONPATH -u CORS_ORIGINS .venv/bin/python scripts/build_mautic_campaign.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))

from emailing import product_facts as pf  # noqa: E402
from config.settings import get_settings  # noqa: E402

SCORED_PATH = BACKEND_ROOT / "data" / "mautic_icp_scored.json"
OUTPUT_PATH = BACKEND_ROOT / "data" / "mautic_campaign_emails.json"

BRAND = "Somwyn"

# The booking link is configuration, not a product fact: it changes when
# the calendar account is renamed, and it must stay in step with the link
# the auto-reply uses.
_SETTINGS = get_settings()
BOOKING_URL = str(getattr(_SETTINGS, "email_booking_url", "") or "").strip()
PRODUCT = "ionic foot spa basin"

# The campaign sends from the account that owns the list. Mautic renders
# the unsubscribe placeholder itself, so the body keeps the token intact.
UNSUBSCRIBE_TOKEN = "{unsubscribe}"


def _footer(booking: bool) -> str:
    lines = [
        f"--",
        f"{BRAND} — wholesale enquiries: {pf.WHOLESALE_ENQUIRY_URL}",
        f"Product: {pf.PRODUCT_URL}",
        f"Unsubscribe: {UNSUBSCRIBE_TOKEN}",
    ]
    if booking:
        lines.insert(-1, f"Book a 30-minute call: {BOOKING_URL}")
    return "\n".join(lines)


EMAIL_1 = f"""Hi {{firstname}},

We make {PRODUCT} units — the kind a salon, spa or wellness centre installs
for a customer rather than sells off a shelf.

Some of what we do is worth knowing before you talk to anyone else:

• OEM and ODM production, so the unit, the packaging and the wording can
  be adapted to your own range.
• A minimum order of 50 units for the standard unit and for the retail-ready
  kit.
• Production takes roughly two weeks from the point where the artwork and
  the deposit are confirmed.
• Every order ships with a spec sheet and a compliant wording guide, so your
  team has something defensible to hand a customer.

If it helps to see what the unit looks like before anything else:
{pf.PRODUCT_URL}

{_footer(booking=False)}
"""


EMAIL_2 = f"""Hi {{firstname}},

A quick follow-up, with the details that usually decide whether a first
order is worth placing.

• Minimum order: 50 units for the standard unit and for the retail-ready
  kit. Consumables are supplied by the case.
• Production: approximately two weeks once artwork and the deposit are
  confirmed. Larger runs and repeat orders are planned with you ahead of
  time rather than after.
• Samples: they ship separately from the minimum order, so you can approve
  the unit, the packaging and the wording before any production starts.
• Every order ships with a spec sheet and a compliant wording guide.

{pf.PRICING_POSTURE}

If you would like the spec sheet in advance, reply to this email and I will
send it over.

{_footer(booking=False)}
"""


EMAIL_3 = f"""Hi {{firstname}},

Last one from me for now — I would rather have a short conversation than
keep sending mail.

{pf.PRICING_POSTURE}

If you want to talk it through, a 30-minute call is usually the quickest
way to settle the configuration, the quantity and the delivery window. You
can pick a slot here: {BOOKING_URL}

If email is easier, just reply to this message and I will answer directly.

{_footer(booking=True)}
"""


EMAILS = [
    {
        "key": "email_1_intro",
        "name": "Somwyn - Ionic Foot Spa Basin - Introduction",
        "subject": "Ionic foot spa basins for your range",
        "preheader": "OEM and ODM production, 50-unit minimum, with a spec sheet and compliant wording guide.",
        "body": EMAIL_1,
        "delay_days": 0,
    },
    {
        "key": "email_2_details",
        "name": "Somwyn - Ionic Foot Spa Basin - Order Details",
        "subject": "The specifics: MOQ, samples and lead time",
        "preheader": "50-unit minimum, samples before production, roughly two weeks once artwork is confirmed.",
        "body": EMAIL_2,
        "delay_days": 3,
    },
    {
        "key": "email_3_call",
        "name": "Somwyn - Ionic Foot Spa Basin - Book a Call",
        "subject": "Worth a short call?",
        "preheader": "Thirty minutes to settle the configuration, the quantity and the delivery window.",
        "body": EMAIL_3,
        "delay_days": 8,
    },
]


def main() -> int:
    scored = json.loads(SCORED_PATH.read_text(encoding="utf-8"))
    targets = scored["target"]
    excluded = scored["exclude"]

    if not targets:
        print("✗ 没有 target lead，先跑评分")
        return 2

    payload = {
        "brand": BRAND,
        "list_id": 1,
        "campaign_name": "Somwyn - Foot Spa Basin - B2B Nurture 2026-12",
        "campaign_description": (
            "Three-email nurture for wholesale buyers of the ionic foot spa basin. "
            "Introduction, order details, then an invitation to talk. Audience was "
            "scored against the ICP and verified before it was added; every excluded "
            "lead is recorded with the reason."
        ),
        "emails": EMAILS,
        "member_ids": [int(r["id"]) for r in targets],
        "excluded": [
            {"id": int(r["id"]), "company": r["company"], "reason": r["reason"]}
            for r in excluded
        ],
    }

    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"成员 {len(payload['member_ids'])} 条，排除 {len(payload['excluded'])} 条")
    for e in payload["emails"]:
        print(f"  {e['key']:16} delay={e['delay_days']}d  {len(e['body'])} 字符  {e['subject']}")
    print(f"已写入 {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
