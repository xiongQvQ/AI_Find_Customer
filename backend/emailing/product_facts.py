"""Somwyn product facts for outbound email and reply generation.

Every fact here was verified against somwyn.com on 2026-12-01 (the retail +
wholesale pages). It is the ONLY source an email generator may draw on for
product claims, MOQ, lead time and pricing posture.

Why this file exists
--------------------
The hunt's LLM-generated `insight.value_propositions` contain certification
claims ("CE/FCC-certified", "FDA establishment registration", "10-year
warranty", "MOQ as low as 10 units") that the factory's own website does
not make and in fact contradicts:

  - somwyn.com/wholesale/ states the MOQ is 50 units, not 10.
  - The same page states: "We do not supply or authorise unsupported
    body-removal, medical-outcome or certification claims."
  - The product page carries only the standard FDA *disclaimer*
    ("these statements have not been evaluated by the FDA"), which is not
    an FDA registration or clearance.

So cold-email generation must never lift certification/warranty/MOQ claims
out of the insight block, and replies must not repeat them either. This
module is the allow-listed ground truth that replaces them.
"""

from __future__ import annotations

import re
from typing import Any

# --- Public links (verified live) -----------------------------------------
WHOLESALE_URL = "https://somwyn.com/wholesale/"
PRODUCT_URL = "https://somwyn.com/product/ionic-foot-detox-spa/"
CONTACT_URL = "https://somwyn.com/contact/"
WHOLESALE_ENQUIRY_URL = "https://somwyn.com/contact/"

# --- Legal entity (exact string from the wholesale page) ------------------
LEGAL_ENTITY = "广东氢弦科技有限公司 (Somwyn)"
LEGAL_ADDRESS = "2501 Ventura County, Suite 101, Oxnard, CA 93036, United States"

# --- Brand names ----------------------------------------------------------
# The current brand, verified on somwyn.com.
BRAND = "Somwyn"

# Older campaigns went out under the Healcity brand (the Amazon listing
# the hunts were based on). A prospect who received a Healcity email and
# replies to it must not be answered as Somwyn — the reply has to carry
# the same brand the thread already uses, otherwise the thread reads as if
# two unrelated companies are writing to them.
LEGACY_BRANDS = ("Healcity",)

# Brand names that may appear in outbound copy, in priority order.
KNOWN_BRANDS = (BRAND,) + LEGACY_BRANDS


def detect_brand(text: str) -> str | None:
    """Return the brand a piece of outbound copy is written in.

    Longest match wins so a future brand containing another brand name
    does not get mis-detected.
    """
    if not text:
        return None
    lowered = text.lower()
    for brand in sorted(KNOWN_BRANDS, key=len, reverse=True):
        if brand.lower() in lowered:
            return brand
    return None

# --- Configurations and MOQ (verbatim from the wholesale page) ------------
# Configuration -> (MOQ, lead time)
CONFIGURATIONS: dict[str, dict[str, str]] = {
    "standard_unit": {
        "label": "The ionic foot basin on its own",
        "moq": "50 units",
        "lead_time": "Approximately 2 weeks",
    },
    "retail_ready_kit": {
        "label": "Retail-ready kit: basin + soak + acupressure card + breathing card + guided audio",
        "moq": "50 units",
        "lead_time": "Approximately 2 weeks",
    },
    "consumables": {
        "label": "Replacement ion arrays, mineral soak blend",
        "moq": "By case, supplied with a production run",
        "lead_time": "Ships with production",
    },
}

# --- OEM / ODM capabilities (verbatim list) ------------------------------
OEM_CAPABILITIES: tuple[str, ...] = (
    "Logo — on the unit, on packaging, and on the printed materials",
    "Packaging — retail-ready cartons and inserts",
    "Multilingual manual — including the acupressure and breathing cards in your language",
    "Custom array housing — private-label housing for the ion module",
    "Compliance materials — a spec sheet and a compliant wording guide ship with every order",
)

# --- Order flow (verbatim, 4 steps) ---------------------------------------
ORDER_STEPS: tuple[str, ...] = (
    "Step 1 Enquiry & spec — we reply within one business day with pricing, the spec sheet and the wording guide",
    "Step 2 Sample & approve — samples ship separately from the MOQ; approve the unit, packaging and wording before production",
    "Step 3 Production — roughly two weeks once artwork and the deposit are confirmed",
    "Step 4 Freight & documents — shipping options we can actually serve for your destination and port, plus commercial documents",
)

# --- Retail product spec (from the product page) -------------------------
RETAIL_PRODUCT = {
    "name": "Somwyn Warm Soak Ritual Spa with TENS Massage",
    "sku": "SOM-FS-001",
    "retail_price": "$99.99",
    "session": "30-minute session",
    "features": (
        "2-in-1: warm ionic foot bath plus TENS acupressure massage in one unit",
        "5 ion modes with live hydrogen ion concentration (ppb) on the LCD panel",
        "8 massage techniques, self-adhesive electrode pads for neck, back, joints, legs and feet",
    ),
}

# --- Compliance posture (this is the part that must never be softened) ----
COMPLIANCE_RULES: tuple[str, ...] = (
    "Every order ships with a spec sheet and a compliant wording guide. That guide is a whitelist "
    "and blacklist: it lists the claims you may and may not make about the product.",
    "We do not supply or authorise unsupported body-removal, medical-outcome or certification claims, "
    "and we will not put our name to a listing that breaks that rule.",
    "The product is a general wellness device. It is not intended to diagnose, treat, cure, or prevent "
    "any disease, and these statements have not been evaluated by the FDA.",
)

# Claims that must never appear in an outbound email. These come from the
# LLM insight block, which hallucinates industry-standard certifications the
# factory has not been verified to hold.
FORBIDDEN_CLAIM_PATTERNS: tuple[str, ...] = (
    r"\bCE[\s/-]*FCC[\s/-]*certified\b",
    r"\bCE[\s/-]*certified\b",
    r"\bFCC[\s/-]*certified\b",
    r"\bFDA[\s-]*(establishment\s+)?(registered|registration|cleared|approved)\b",
    r"\b\d+[\s-]*year\s+warranty\b",
    r"\bFDA[\s-]*(and|,)\s*(CE|FCC)\b",
    r"\bcertified\b",
    r"\bMOQ\s+(as\s+low\s+as|starting\s+at|from)\s*\d+\b",
    r"\bcures?\b",
    r"\bheals?\b",
    r"\btreats?\s+the\b",
    r"\bremoves?\s+toxins\b",
    r"\bdetoxifies\b",
    r"\bmedical\s+grade\b",
)

# The single number that is allowed to appear next to MOQ. The
# wholesale page states 50 units for the standard unit and the
# retail-ready kit, and says nothing about a 10-unit minimum, so a
# blacklist of MOQ phrasings only enumerates the ways a model can
# phrase a wrong number. This is a whitelist instead: any MOQ that
# names a quantity other than the real one is a violation, whatever
# sentence it sits in.
MOQ_QUANTITY_PATTERN = re.compile(
    r"\bMOQ\b[^.!?\n]{0,40}?\b(\d{1,4})\s*(?:units?|pieces?|pcs?)\b",
    re.IGNORECASE,
)

# Quantities the factory actually offers. Consumables are supplied by
# the case, so they have no unit minimum at all.
ALLOWED_MOQ_QUANTITIES = frozenset({"50"})

# --- Buyer-facing answers used by the reply agent ------------------------
BUYER_FAQ: tuple[tuple[str, str], ...] = (
    (
        "minimum order",
        "50 units for the standard unit and the retail-ready kit. Consumables are supplied by the case. "
        "Samples can be ordered on their own, before you commit to a run.",
    ),
    (
        "production time",
        "Approximately two weeks from the point where the artwork and deposit are confirmed. Larger runs and "
        "peak periods take longer — tell us your delivery window and we will say honestly whether we can hit it.",
    ),
    (
        "compliance paperwork",
        "Every order ships with a spec sheet and a compliant wording guide. That guide is a whitelist and "
        "blacklist: it lists the claims you may and may not make about the product. We do not supply or "
        "authorise unsupported body-removal, medical-outcome or certification claims.",
    ),
    (
        "private label",
        "Yes. Logo on the unit and packaging, retail-ready cartons and inserts, a multilingual manual and "
        "cards, and a custom array housing are all available as OEM or ODM. Send us your artwork or a "
        "reference and we will tell you what is realistic at your volume.",
    ),
    (
        "shipping",
        "We price the shipping options we can genuinely serve for your destination and port. Give us the "
        "country, the city and the volume, and we will come back with the options and landed cost. We will "
        "not quote a route we have not shipped on.",
    ),
    (
        "consumables",
        "Yes. The replacement ion array and the mineral soak blend are designed to be reorderable, so a "
        "distributor can keep resupplying rather than selling a one-off unit. Tell us your expected monthly "
        "volume and we will price a schedule.",
    ),
)

PRICING_POSTURE = (
    "We do not publish a price list. We reply within one business day of your enquiry with pricing for "
    "your configuration, quantity, destination country and delivery window, together with the spec sheet "
    "and the compliant wording guide."
)


def product_facts_block() -> str:
    """Render the ground-truth facts as a prompt-ready block."""
    lines: list[str] = []
    lines.append("FACT SHEET — Somwyn factory-direct ionic foot spa line (source: somwyn.com, verified 2026-12-01)")
    lines.append("")
    lines.append("Configurations and MOQ:")
    for cfg in CONFIGURATIONS.values():
        lines.append(f"- {cfg['label']} | MOQ {cfg['moq']} | lead time {cfg['lead_time']}")
    lines.append("")
    lines.append("OEM / ODM:")
    for item in OEM_CAPABILITIES:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("Order flow:")
    for step in ORDER_STEPS:
        lines.append(f"- {step}")
    lines.append("")
    lines.append(f"Retail product: {RETAIL_PRODUCT['name']} (SKU {RETAIL_PRODUCT['sku']}, {RETAIL_PRODUCT['retail_price']} retail, {RETAIL_PRODUCT['session']})")
    for feature in RETAIL_PRODUCT["features"]:
        lines.append(f"- {feature}")
    lines.append("")
    lines.append("Compliance posture (must be reflected truthfully, never softened):")
    for rule in COMPLIANCE_RULES:
        lines.append(f"- {rule}")
    lines.append("")
    lines.append(f"Pricing posture: {PRICING_POSTURE}")
    lines.append("")
    lines.append("Links:")
    lines.append(f"- Wholesale programme: {WHOLESALE_URL}")
    lines.append(f"- Retail product page: {PRODUCT_URL}")
    lines.append(f"- Wholesale enquiry form: {WHOLESALE_ENQUIRY_URL}")
    lines.append("")
    lines.append("Legal entity: " + LEGAL_ENTITY + ", " + LEGAL_ADDRESS)
    return "\n".join(lines)


def forbidden_claims_note() -> str:
    """Prompt line listing the claims the factory has not verified."""
    return (
        "Do NOT claim: CE certification, FCC certification, FDA registration or clearance, "
        "any warranty length, an MOQ other than 50 units, or any medical/detox outcome. "
        "The factory only supplies a spec sheet and a compliant wording guide and does not authorise "
        "unsupported certification or body-removal claims. Describe the product as a general wellness "
        "device. If the customer asks about certifications, say the spec sheet and compliant wording "
        "guide ship with every order and offer to send them."
    )


#: Disclaimer phrasing the factory itself uses. The compliance wording
#: guide SHIPS these sentences with every order, so the guard must not
#: flag them — otherwise the factory's own disclaimer would be rejected as
#: a medical claim. Strip these before scanning, so that a reply which
#: quotes the disclaimer still passes.
_DISCLAIMER_STRIP_PATTERNS: tuple[str, ...] = (
    r"not intended to diagnose, treat, cure, or prevent any disease[^.]*",
    r"these statements have not been evaluated by the FDA[^.]*",
    r"does not supply or authorise unsupported body-removal, medical-outcome or certification claims[^.]*",
    r"we do not supply or authorise unsupported body-removal, medical-outcome or certification claims[^.]*",
    r"will not put our name to a listing that breaks that rule[^.]*",
)


def _strip_disclaimers(text: str) -> str:
    """Remove the factory's own disclaimer sentences before scanning claims."""
    stripped = str(text or "")
    for pattern in _DISCLAIMER_STRIP_PATTERNS:
        stripped = re.sub(pattern, " ", stripped, flags=re.IGNORECASE)
    return stripped


def find_forbidden_claims(text: str) -> list[str]:
    """Return human-readable descriptions of forbidden claims found in text.

    The factory's own compliance disclaimers are stripped first — they quote
    the very words ("cure", "certification") that the guard looks for, and
    flagging them would reject a correctly-worded reply.
    """
    haystack = _strip_disclaimers(text)
    hits: list[str] = []
    for pattern in FORBIDDEN_CLAIM_PATTERNS:
        match = re.search(pattern, haystack, flags=re.IGNORECASE)
        if match:
            hits.append(match.group(0))

    # A MOQ that names a quantity other than the real one is a
    # violation, whatever sentence it sits in. Enumerating bad phrasings
    # only lists the ways a model can phrase a wrong number; comparing
    # the number against what the factory actually offers closes the
    # whole class.
    for match in MOQ_QUANTITY_PATTERN.finditer(haystack):
        quantity = match.group(1)
        if quantity not in ALLOWED_MOQ_QUANTITIES:
            hits.append(f"MOQ {quantity} units (only {', '.join(sorted(ALLOWED_MOQ_QUANTITIES))} is real)")

    return hits


def faq_answer_for(question: str) -> str:
    """Best-effort FAQ lookup for a customer question."""
    lowered = (question or "").lower()
    for keyword, answer in BUYER_FAQ:
        if keyword in lowered:
            return answer
    return ""
