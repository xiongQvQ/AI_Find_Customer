"""Score the Mautic leads against the ICP, with a reason for each verdict.

The leads in the ``Somwyn_B2B_V1`` list were gathered by a broad search
for wellness and beauty buyers, so they are not all the same kind of
company. Some are distributors of salon and spa equipment — the kind
of customer that resells an ionic foot basin. Others are consumer
brands that happen to sell wellness products, or medical suppliers
whose catalogue has nothing to do with foot baths.

Sending a wholesale foot-bath offer to a consumer brand is not a
slightly-off message; it is a message that reveals the list was
assembled without understanding what a distributor is. So the list is
scored before any campaign is built.

The judgement is made by the model rather than by a keyword list
because the signal is in what a company does, not in the words in its
name. "Holland Beauty Company" and "Higherdose" differ by nothing
lexical; they differ by what they sell. Every verdict carries the
reason it was reached, so the split can be argued with rather than
merely trusted.

Nothing is removed here. The output is a proposal: each lead lands in
one of three tiers, and the exclusion list is written out for review.

Run:
    env -u PYTHONPATH .venv/bin/python scripts/score_mautic_leads.py
    env -u PYTHONPATH .venv/bin/python scripts/score_mautic_leads.py --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))

from tools.llm_client import LLMTool  # noqa: E402

LEADS_PATH = BACKEND_ROOT / "data" / "mautic_list1_leads.json"
OUTPUT_PATH = BACKEND_ROOT / "data" / "mautic_icp_scored.json"

TIER_TARGET = "target"
TIER_MAYBE = "maybe"
TIER_EXCLUDE = "exclude"

SYSTEM = """You judge whether a company is a good buyer for a wholesale \
ionic foot spa basin.

The manufacturer (Somwyn / Healcity) sells ionic foot detox spa basins \
to businesses that resell or install them: beauty and salon equipment \
distributors, spa and pedicure supply houses, wellness equipment \
wholesalers, medical and physiotherapy equipment suppliers, and \
equipment wholesalers serving hotels, gyms and spas.

What makes a company a good buyer:
- They resell, distribute or install equipment for other businesses, or \
buy in volume to resell.
- Their existing range includes salon, spa, pedicure, beauty, massage, \
physiotherapy or wellness equipment.
- They have a wholesale, B2B, or distribution model.

What makes a company a bad buyer:
- They are a consumer brand selling their own branded products to \
end customers (supplement brands, skincare brands, D2C wellness apps). \
They do not resell other manufacturers' equipment.
- They are a marketplace, an online retailer of many unrelated products, \
or an affiliate/reseller-of-record site.
- They are a clinic, spa or salon that only buys for its own use.
- They are a manufacturer of an unrelated product category.

When you are unsure, say so. "maybe" is a legitimate and useful answer \
for a company whose business you cannot tell from its name alone, and \
it is better than a confident wrong answer. Do not guess a country or \
any detail not given to you."""

PROMPT = """Company: {company}
Email: {email}
Contact: {contact}

Judge this company as a wholesale buyer for an ionic foot spa basin.

Reply with JSON only:
{{
  "tier": "target" | "maybe" | "exclude",
  "reason": "one sentence, under 25 words, saying what they do and why that places them there",
  "category": "what they sell, in under 6 words"
}}"""


async def score_one(llm: LLMTool, lead: dict, *, attempts: int = 3) -> dict:
    """Score one lead, retrying when the model comes back empty.

    The model sometimes returns nothing for a given input — a bare
    newline pair rather than a JSON object. Left alone that lands in
    "maybe" and quietly shrinks the target list, so an empty reply is
    retried before it is accepted as a verdict.
    """
    prompt = PROMPT.format(
        company=lead.get("company", ""),
        email=lead.get("email", ""),
        contact=lead.get("name", "") or "(not known)",
    )

    last_error = ""
    for attempt in range(attempts):
        try:
            raw = await llm.generate(
                prompt,
                system=SYSTEM,
                temperature=0.0,
                # The model reasons before it answers, and the reasoning
                # is billed against the same budget as the answer. A
                # budget sized for the JSON alone is spent on thinking,
                # the reply comes back truncated to nothing, and the lead
                # lands in "maybe" for no reason but a budget.
                max_tokens=2000,
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # noqa: BLE001
            last_error = f"scoring failed: {exc}"[:200]
            continue

        payload = _extract_json(raw)
        if payload:
            tier = str(payload.get("tier", "")).strip().lower()
            if tier not in {TIER_TARGET, TIER_MAYBE, TIER_EXCLUDE}:
                tier = TIER_MAYBE
            return {
                **lead,
                "tier": tier,
                "reason": str(payload.get("reason", ""))[:200],
                "category": str(payload.get("category", ""))[:80],
                "attempts": attempt + 1,
            }

        last_error = "model returned no usable JSON"

    return {
        **lead,
        "tier": TIER_MAYBE,
        "reason": last_error[:200],
        "category": "",
        "attempts": attempts,
    }


def _extract_json(raw: str) -> dict:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("```")[1] if "```" in text[3:] else text[3:]
        if text.startswith("json"):
            text = text[4:]
        text = text.strip().strip("`")
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        return {}
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return {}


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not LEADS_PATH.exists():
        print(f"✗ 缺少 {LEADS_PATH}")
        return 2

    leads = json.loads(LEADS_PATH.read_text(encoding="utf-8"))
    print(f"待判定 lead: {len(leads)} 条")
    print()

    llm = LLMTool(model_type="email", agent="mautic_icp_scoring")
    scored: list[dict] = []
    try:
        for index, lead in enumerate(leads, 1):
            result = await score_one(llm, lead)
            scored.append(result)
            mark = {TIER_TARGET: "✓", TIER_MAYBE: "?", TIER_EXCLUDE: "×"}.get(result["tier"], "?")
            print(f"  [{mark}] {index:>2}/{len(leads)} {result['company'][:44]:46} {result.get('category', '')[:26]}")
    finally:
        await llm.close()

    targets = [r for r in scored if r["tier"] == TIER_TARGET]
    maybes = [r for r in scored if r["tier"] == TIER_MAYBE]
    excludes = [r for r in scored if r["tier"] == TIER_EXCLUDE]

    print()
    print(f"target  {len(targets):>2} 条 — 可进入 campaign")
    print(f"maybe   {len(maybes):>2} 条 — 需人工判断")
    print(f"exclude {len(excludes):>2} 条 — 建议排除")
    print()

    for title, group in (("TARGET", targets), ("MAYBE", maybes), ("EXCLUDE", excludes)):
        if not group:
            continue
        print(f"=== {title} ===")
        for r in group:
            print(f"  {r['id']:>3} {r['company'][:44]:46} {r['reason'][:80]}")
        print()

    if args.dry_run:
        print("DRY RUN：未写文件")
        return 0

    OUTPUT_PATH.write_text(
        json.dumps(
            {
                "scored_at": "2026-12-03T13:00:00+00:00",
                "counts": {
                    "target": len(targets),
                    "maybe": len(maybes),
                    "exclude": len(excludes),
                },
                "target": targets,
                "maybe": maybes,
                "exclude": excludes,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"已写入 {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
