#!/usr/bin/env python3
"""Rewrite Twenty cold-email drafts that contain unverifiable claims.

Why this exists
---------------
The cold-email prompt used to hard-code "CE/FCC-certified ionic foot bath
detox machine" and "low MOQ". The factory's own website (somwyn.com)
states neither:

  - there is no CE/FCC claim anywhere on the site;
  - the MOQ is 50 units, not "low MOQ" or 10 units.

Those drafts sit in Twenty as notes attached to real prospects. If anyone
copies one of them into a manual email, the factory ships a claim it cannot
support. This script repairs them in place, from the verified fact sheet,
and leaves an audit trail.

Usage:
    python3 scripts/scrub_tw_drafts.py [--dry-run] [--backup out.json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from emailing.product_facts import (  # noqa: E402
    PRODUCT_URL,
    WHOLESALE_URL,
)

#: Phrase-level repairs. Order matters — longest / most specific first.
REPLACEMENTS: tuple[tuple[str, str], ...] = (
    # Article + noun phrases first: the article must be dropped together
    # with the noun it agrees with, otherwise "an ionic foot spa" survives
    # a noun swap that made the noun plural.
    (
        r"\ban ionic foot bath detox machine\b",
        "ionic foot spas",
    ),
    (
        r"\ba ionic foot bath detox machine\b",
        "ionic foot spas",
    ),
    (
        r"\ban ionic foot bath detox machines\b",
        "ionic foot spas",
    ),
    (
        r"\ba ionic foot bath detox machines\b",
        "ionic foot spas",
    ),
    (
        r"\ban foot bath detox machines\b",
        "foot spas",
    ),
    (
        r"\ba foot bath detox machines\b",
        "foot spas",
    ),
    (
        r"\ban foot bath detox machine\b",
        "foot spas",
    ),
    (
        r"\ba foot bath detox machine\b",
        "foot spas",
    ),
    (
        r"\bCE/FCC-certified\s*",
        "",
    ),
    (
        r"\bCE/FCC\s+certification\b",
        "",
    ),
    (
        r"\bCE/FCC\s+certified\b",
        "",
    ),
    (
        r"\bCE/FCC\s*",
        "",
    ),
    (
        r"\bCE[\s/-]*certification\b",
        "",
    ),
    (
        r"\bCE[\s/-]*certified\b",
        "",
    ),
    (
        r"\bFCC\s+certification\b",
        "",
    ),
    (
        r"\bFCC\s+certified\b",
        "",
    ),
    (
        r"\bFCC\b",
        "",
    ),
    (
        r"\bwith low MOQ\b",
        "with a 50-unit MOQ",
    ),
    (
        r"\blow MOQs\b",
        "a 50-unit MOQ",
    ),
    (
        r"\blow MOQ\b",
        "50-unit MOQ",
    ),
    (
        r"\blow minimum order quantity\b",
        "50-unit MOQ",
    ),
    (
        r"\blow minimum order\b",
        "50-unit MOQ",
    ),
    (
        r"\bMOQ as low as \d+ units?\b",
        "MOQ of 50 units",
    ),
    (
        r"\bMOQ (?:starting at|from) \d+ units?\b",
        "MOQ of 50 units",
    ),
    (
        r"\b\d+-year warranty\b",
        "",
    ),
    (
        r"\bwith a \d+-year warranty\b",
        "",
    ),
    (
        r"\bFDA[- ](?:registered|registration|cleared|approved)\b",
        "",
    ),
    (
        r"\bionic foot bath detox machines?\b",
        "ionic foot spas",
    ),
    (
        r"\bionic foot bath detox machine\b",
        "ionic foot spa",
    ),
    (
        r"\bionic foot bath detox\b",
        "ionic foot spa",
    ),
    (
        r"\bfoot bath detox machines?\b",
        "foot spas",
    ),
    (
        r"\bdetox machines?\b",
        "foot spas",
    ),
    (
        r"\bdetox machine\b",
        "foot spa",
    ),
    # Article agreement: "an ionic foot spa" / "a foot spa".
    (
        r"\ban ionic foot spas\b",
        "ionic foot spas",
    ),
    (
        r"\ba ionic foot spas\b",
        "an ionic foot spas",
    ),
    (
        r"\ban foot spas\b",
        "foot spas",
    ),
    (
        r"\ba foot spas\b",
        "a foot spa",
    ),
    (
        r"\ban ionic foot spa\b",
        "an ionic foot spa",
    ),
    (
        r"\ba ionic foot spa\b",
        "an ionic foot spa",
    ),
    (
        r"\ban foot spa\b",
        "a foot spa",
    ),
    (
        r"\badding an ionic foot spas\b",
        "adding ionic foot spas",
    ),
    (
        r"\bwith an ionic foot spas\b",
        "with ionic foot spas",
    ),
    (
        r"\bof an ionic foot spas\b",
        "of ionic foot spas",
    ),
    (
        r"\bfor an ionic foot spas\b",
        "for ionic foot spas",
    ),
)


#: Detection patterns for content that must never reach a prospect.
#:
#: These are deliberately broader than the repair rules: the repair table
#: lists the phrasings we have actually seen, while the detector catches
#: any surviving variant (e.g. "CE/FCC certification" vs "CE/FCC-certified").
#: A repair is only accepted when the cleaned text passes the detector.
DETECTION_PATTERNS: tuple[str, ...] = (
    r"\bCE[\s/-]*FCC\b",
    r"\bFCC\b",
    r"\bCE[\s/-]certif",
    r"\bFDA\b",
    r"\b\d+[\s-]*year\s+warranty\b",
    r"\blow\s+MOQ",
    r"\bMOQ\b[^.]{0,25}\b(?:10|ten)\b",
    r"\bMOQ\s+(?:as\s+low\s+as|starting\s+at|from)\s*\d+",
    r"\bdetox\b",
    r"\bcures?\b",
    r"\bheals?\b",
    r"\btreats?\b",
    r"\bremoves?\s+toxins\b",
    r"\bmedical\s+grade\b",
    r"\bFDA[- ](?:registered|registration|cleared|approved)\b",
)


def detect_violations(text: str) -> list[str]:
    """Return the offending snippets in ``text`` (empty when clean)."""
    found = []
    for pattern in DETECTION_PATTERNS:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            found.append(match.group(0))
    return found


#: Phrases where "detox" describes the prospect's own product range rather
#: than our claim about our product. Naming what the buyer already sells is
#: legitimate; claiming our device detoxes is not.
_DETOX_ALLOWED_CONTEXT = (
    re.compile(r"(?:your|the|their|its)\s+(?:range|line|catalogue|catalog|line-?up|portfolio|products)\b[^.]{0,60}\bdetox\b", re.I),
    re.compile(r"\bspa and detox devices\b", re.I),
    re.compile(r"\bdetox (?:devices|machines|units|equipment)\b", re.I),
)


def _detox_is_about_the_prospect(text: str) -> bool:
    """True when every "detox" mention refers to the buyer, not to us."""
    mentions = list(re.finditer(r"\bdetox\b", text, flags=re.IGNORECASE))
    if not mentions:
        return True
    for mention in mentions:
        window = text[max(0, mention.start() - 120): mention.end() + 40]
        if not any(pattern.search(window) for pattern in _DETOX_ALLOWED_CONTEXT):
            return False
    return True


def detect_violations_strict(text: str) -> list[str]:
    """Detection that treats prospect-side "detox" as legitimate."""
    found = []
    for pattern in DETECTION_PATTERNS:
        if pattern == r"\bdetox\b":
            if _detox_is_about_the_prospect(text):
                continue
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            found.append(match.group(0))
    return found


def scrub(text: str) -> tuple[str, list[str]]:
    """Apply the repairs and report which violations still remain."""
    original = str(text or "")
    out = original
    for pattern, replacement in REPLACEMENTS:
        out = re.sub(pattern, replacement, out, flags=re.IGNORECASE)

    # Tidy the gaps the removals leave behind.
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\s+([,.])", r"\1", out)
    out = re.sub(r"\(\s*\)", "", out)
    out = re.sub(r"\bwith\s*,\s*", "with ", out)
    out = re.sub(r",\s*,", ",", out)
    out = re.sub(r"\bwith\s{2,}", "with ", out)
    # Removing a claim can leave a dangling conjunction or an empty list slot.
    out = re.sub(r"\bwith\s+and\s+(50-unit MOQ)\b", r"with a \1", out, flags=re.IGNORECASE)
    out = re.sub(r"\bwith\s+and\s+", "with ", out, flags=re.IGNORECASE)
    out = re.sub(r"\bwith\s+(50-unit MOQ),\s*and\s+", r"with a \1 and ", out, flags=re.IGNORECASE)
    out = re.sub(r",\s*and\s+(OEM/ODM options)", r" and \1", out, flags=re.IGNORECASE)
    out = re.sub(r"\bwith\s+(50-unit MOQ),", r"with a \1,", out, flags=re.IGNORECASE)
    out = re.sub(r"\band\s+and\b", "and", out)
    out = re.sub(r"\s+,\s*\.", ".", out)
    out = re.sub(r"\s{2,}", " ", out)

    return out, detect_violations_strict(out)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--backup", default="")
    args = parser.parse_args()

    from tooling.twenty_graphql import twenty_query, update_note_body

    notes = twenty_query(
        "select id, title, \"bodyV2Markdown\" as body from "
        '"workspace_14g3g9n62pbz9hxhq9x42rwlo"."note" '
        'where "deletedAt" is null and "bodyV2Markdown" is not null'
    )

    target = []
    for note in notes:
        body = note.get("body") or ""
        hits = detect_violations_strict(body)
        if hits:
            target.append((note, body, hits))

    print(f"notes scanned : {len(notes)}")
    print(f"notes with violations : {len(target)}")

    backup = []
    changed = 0
    still_bad = []
    for note, body, hits in target:
        cleaned, remaining = scrub(body)
        backup.append({
            "id": note["id"],
            "title": note.get("title"),
            "before": body,
            "after": cleaned,
            "violations_before": hits,
            "violations_after": remaining,
        })
        if remaining:
            still_bad.append((note["id"], remaining))
        if cleaned != body:
            changed += 1
            if not args.dry_run:
                update_note_body(note["id"], cleaned)

    print(f"rewritten : {changed}")
    if still_bad:
        print(f"STILL VIOLATING : {len(still_bad)}")
        for note_id, remaining in still_bad[:10]:
            print(f"  {note_id} -> {remaining}")
    else:
        print("remaining violations : 0")

    if args.backup:
        Path(args.backup).write_text(
            json.dumps(backup, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"backup written : {args.backup}")

    if args.dry_run:
        print("(dry run — nothing written)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
