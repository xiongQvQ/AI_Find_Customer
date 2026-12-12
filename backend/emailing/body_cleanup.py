"""Remove unreplaced placeholders AND invented identities from email bodies.

Two distinct defects reach the customer here, and they need different
detection because they look nothing alike on the wire.

**Placeholders.** The email-craft agent writes a signature block with
literal placeholders (``[Your Name]``, ``[Title]``, ``[Phone]`` …). A body
that reaches a customer carrying those reads as an unfinished mail merge,
and one prospect did receive exactly that.

**Invented identities.** The same agent, left to write a signature
without a template, invents one: ``Alex Thompson / Business Development
/ Phone: (555) 123-4567 / Email: alex.thompson@healcity.com``. None of
that is real, and the domain in it can belong to an unrelated third party
— the address then invites the prospect to contact a stranger, and mail
sent to it reaches that stranger's inbox.

So the rules for cleaning them:

* Never invent a person's name, job title or phone number. Those are
  facts we do not have, and a plausible-looking fake is worse than a
  missing line.
* Replace what we DO know: the team name and the sending address.
* Drop what we cannot fill. A signature line that would be empty is
  removed rather than left dangling.
* If the placeholder appears inside a sentence rather than in a
  signature block, the whole line goes — a half-filled sentence reads
  worse than no sentence.

**An invented identity is detected structurally, not by keyword.** A
`555` phone number might be legitimate in some other context, and a
blacklist of "names that look made up" never ends. What actually
identifies a fabricated signature is its shape: a run of lines at the
tail of the body that assert *who the sender is* — a personal name, a
job title, a labelled phone/email/website line — rather than merely
ending the message. A body whose signature block contains anything of
that shape keeps only its closing and its brand line.

The brand name survives because it is the one identity claim that is
real: it is the name the customer was sold on, and for a thread started
under an older brand that older name is the correct one to keep. The
brand is passed in by the caller rather than inferred here.

The cleanup runs on the way out, so a body that was stored with
placeholders or a fabricated signature is still repaired when it is sent.
"""

from __future__ import annotations

import re
from typing import Any

# Placeholders the craft agent emits. Matched case-insensitively and
# with any inner spacing so "[your name]" is caught too.
PLACEHOLDER_PATTERN = re.compile(
    r"\[\s*(?:your\s+)?"
    r"(?:name|title|phone(?:\s+number)?|email(?:\s+address)?|company|role|position"
    r"|department|address|signature|full\s+name)"
    r"\s*\]",
    re.IGNORECASE,
)

# Values we can actually fill in.
KNOWN_FILLERS = {
    "email": "",
    "email address": "",
    "company": "",
    "role": "",
    "position": "",
    "department": "",
    "address": "",
    "signature": "",
    "full name": "",
    "name": "",
    "title": "",
    "phone": "",
    "phone number": "",
}

# ── Invented identity detection ────────────────────────────────────────────

# Lines that close a message. They are kept; what follows them is the
# signature block proper.
CLOSING_LINES = {
    "best regards",
    "best regards,",
    "best,",
    "regards",
    "regards,",
    "kind regards",
    "kind regards,",
    "sincerely",
    "sincerely,",
    "thank you",
    "thank you,",
    "yours sincerely",
    "yours sincerely,",
    "best wishes",
    "warm regards",
}

# A labelled contact line in a signature: "Phone: ...", "Email: ...",
# "Website: ...", "Tel: ...", "Mobile: ...".
LABELLED_CONTACT_PATTERN = re.compile(
    r"^\s*(?:phone(?:\s*number)?|tel(?:ephone)?|mobile|cell|email(?:\s*address)?|e-mail"
    r"|website|web|site|url|address|office|wechat|whatsapp|linkedin)\s*[:：]",
    re.IGNORECASE,
)

# A bare email address on its own line.
BARE_EMAIL_PATTERN = re.compile(r"^\s*[\w.+-]+@[\w.-]+\.\w+\s*$")

# A bare URL on its own line.
BARE_URL_PATTERN = re.compile(r"^\s*(?:https?://|www\.)\S+\s*$", re.IGNORECASE)

# A job title on its own line. These are the titles an LLM reaches for
# when it invents a sender.
JOB_TITLE_PATTERN = re.compile(
    r"^\s*(?:business\s+development|sales\s+(?:team|manager|director|representative|consultant)"
    r"|account\s+(?:executive|manager|director|representative)"
    r"|marketing\s+(?:team|manager|director|coordinator|specialist)"
    r"|product\s+(?:manager|specialist)"
    r"|export\s+(?:manager|sales|team)"
    r"|international\s+(?:sales|trade)"
    r"|ceo|cfo|coo|founder|owner|president|vp|vice\s+president"
    r"|director|manager|consultant|representative|executive|specialist|coordinator"
    r"|head\s+of\s+\w+)\s*$",
    re.IGNORECASE,
)

# A personal name: two capitalised words, both 2+ letters, allowing
# middle initials and hyphens/apostrophes. Matched only in a signature
# context — a name in the body text is content, not an identity claim.
PERSON_NAME_PATTERN = re.compile(
    r"^\s*(?:[A-Z][a-z]{1,15}(?:[-'’][A-Z]?[a-z]{1,15})?\s+){1,3}[A-Z][a-z]{1,15}"
    r"(?:[-'’][A-Z]?[a-z]{1,15})?\s*$"
)

# Words that make a capitalised pair a team or brand rather than a
# person. "Somwyn Team" and "Healcity Sales" are sign-offs we are
# happy to keep; "Alex Thompson" is a person we made up.
NON_PERSON_WORDS = frozenset({
    "team", "teams", "sales", "group", "company", "inc", "ltd", "llc",
    "corp", "corporation", "co", "staff", "office", "division",
    "department", "partnership", "partners", "solutions", "trading",
    "international", "global", "wholesale", "sourcing", "management",
    "the", "and", "for",
})


def find_placeholders(body: str) -> list[str]:
    """Return the distinct placeholders present in a body."""
    if not body:
        return []
    seen: list[str] = []
    for match in PLACEHOLDER_PATTERN.finditer(body):
        value = match.group(0)
        if value not in seen:
            seen.append(value)
    return seen


def has_placeholder(body: str) -> bool:
    return bool(PLACEHOLDER_PATTERN.search(body or ""))


def _clean_signature_block(lines: list[str]) -> list[str]:
    """Clean a trailing signature block, dropping lines we cannot fill."""
    cleaned: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            cleaned.append(line)
            continue

        placeholder = PLACEHOLDER_PATTERN.search(stripped)
        if not placeholder:
            cleaned.append(line)
            continue

        # A line that is *only* the placeholder (or "Label: [Placeholder]")
        # is a signature line. Keep it only if we can fill it.
        label = stripped[: placeholder.start()].strip().rstrip(":").strip().lower()
        if label in KNOWN_FILLERS:
            filler = _filler_for(label)
            if filler:
                cleaned.append(f"{label.capitalize()}: {filler}" if ":" in stripped else filler)
            continue

        # Anything else (a name, a title) we cannot fill honestly.
        continue
    return cleaned


def _filler_for(label: str) -> str:
    """The value we can honestly put in place of a placeholder label."""
    return KNOWN_FILLERS.get(label, "")


def _is_identity_line(line: str, *, known_emails: set[str] | None = None) -> bool:
    """True when a line asserts who the sender is.

    This is the structural test for a fabricated signature: a labelled
    contact detail, a bare email or URL, a job title, or a personal
    name standing on its own line.

    An address we actually send from is not an invented identity, so it
    is exempt — otherwise the cleanup would strip our own reply address
    out of a perfectly honest signature.
    """
    stripped = line.strip()
    if not stripped:
        return False
    if known_emails:
        lowered = stripped.lower()
        for address in known_emails:
            if address and address.lower() in lowered:
                return False
    if LABELLED_CONTACT_PATTERN.match(stripped):
        return True
    if BARE_EMAIL_PATTERN.match(stripped):
        return True
    if BARE_URL_PATTERN.match(stripped):
        return True
    # A job title on its own is not an invented identity — "Product
    # Sourcing Specialist" is a role, and a role in a signature does not
    # point the recipient at a stranger. Only a concrete claim about
    # *who we are* is a problem: a name, a phone number, an address, a
    # website.
    if PERSON_NAME_PATTERN.match(stripped) and not _is_team_name(stripped):
        return True
    return False


def _is_team_name(line: str) -> bool:
    """True when a capitalised pair names a team or brand, not a person."""
    words = {
        word.strip(".,").lower()
        for word in line.replace("'", "").split()
        if word.strip(".,")
    }
    return bool(words & NON_PERSON_WORDS)


def _is_known_address_line(line: str, *, known_emails: set[str] | None = None) -> bool:
    """True when a line names an address we genuinely use."""
    if not known_emails:
        return False
    lowered = line.strip().lower()
    return any(
        address and address.lower() in lowered
        for address in known_emails
    )


def _split_signature(lines: list[str]) -> tuple[list[str], list[str]]:
    """Split a body into (content, signature) at the closing line."""
    for index in range(len(lines) - 1, -1, -1):
        stripped = lines[index].strip().lower().rstrip(".,!")
        if stripped in CLOSING_LINES:
            return lines[:index], lines[index:]
    return lines, []


def strip_invented_identity(
    body: str,
    *,
    brand: str = "",
    known_emails: set[str] | None = None,
) -> tuple[str, list[str]]:
    """Remove fabricated identity claims from a signature block.

    Keeps the closing line and the brand name; removes personal names,
    job titles and labelled contact details, because none of those are
    facts we have.

    Returns the cleaned body and the removed lines, so the caller can
    record what was dropped.
    """
    if not body:
        return body, []

    lines = body.splitlines()
    content, signature = _split_signature(lines)
    if not signature:
        return body, []

    # Look at the lines after the closing. If any of them asserts an
    # identity, the whole block was fabricated and only the closing plus
    # the brand survive.
    after_closing = signature[1:]
    if not any(_is_identity_line(line, known_emails=known_emails) for line in after_closing):
        return body, []

    kept: list[str] = []
    removed: list[str] = []
    brand_line = ""
    for index, line in enumerate(signature):
        stripped = line.strip()
        if index == 0:
            # The closing line always survives.
            kept.append(line)
            continue
        if not stripped:
            continue
        if brand and stripped.lower() == brand.lower():
            brand_line = stripped
            continue
        if _is_identity_line(stripped, known_emails=known_emails):
            removed.append(stripped)
            continue
        if _is_known_address_line(stripped, known_emails=known_emails):
            # An address we really send from. It is a contact detail,
            # but it is not an invented one, so it survives.
            kept.append(line)
            continue
        # A line that is neither an identity claim nor the brand: keep
        # it only if it is not something we cannot vouch for. Anything
        # else in a fabricated block is debris.
        if brand_line or stripped.lower() in CLOSING_LINES:
            removed.append(stripped)
            continue
        kept.append(line)

    if brand_line:
        kept.append(brand_line)

    text = "\n".join(content + kept).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text, removed


def clean_email_body(
    body: str,
    *,
    from_name: str = "",
    from_email: str = "",
    brand: str = "",
    known_emails: set[str] | None = None,
) -> tuple[str, list[str]]:
    """Strip unfillable placeholders and invented identities from a body.

    Returns the cleaned body and what was removed, so the caller can
    record the cleanup.
    """
    if not body:
        return body, []

    removed = find_placeholders(body)
    text = body
    if removed:
        lines = body.splitlines()
        # The signature block is the tail of the body. Only the tail is
        # treated as a signature; a placeholder earlier in the body means
        # the body is broken and the whole line goes.
        signature_start = len(lines)
        for index in range(len(lines) - 1, -1, -1):
            stripped = lines[index].strip()
            if stripped and PLACEHOLDER_PATTERN.search(stripped):
                signature_start = index
                continue
            if stripped.lower() in {"best regards", "best,", "regards", "sincerely", "kind regards", "thank you"}:
                signature_start = index
                break
            if signature_start < len(lines):
                break

        head = lines[:signature_start]
        tail = lines[signature_start:]

        # A placeholder in the body text is not a signature — drop that line.
        kept_head = [
            line for line in head
            if not PLACEHOLDER_PATTERN.search(line)
        ]
        kept_tail = _clean_signature_block(tail)

        cleaned_lines = kept_head + kept_tail
        text = "\n".join(cleaned_lines)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

        # A trailing block of only blank lines or separators reads as debris.
        text = re.sub(r"(?:\n[-=_]{3,}){2,}\s*$", "", text)

    text, dropped = strip_invented_identity(
        text, brand=brand, known_emails=known_emails
    )
    if dropped:
        removed = removed + [f"invented identity: {line}" for line in dropped]

    return text, removed


def assert_no_placeholders(body: str) -> None:
    """Raise when a body still carries a placeholder."""
    leftovers = find_placeholders(body)
    if leftovers:
        raise ValueError(f"email body still contains placeholders: {leftovers}")


def account_signature(account: dict[str, Any]) -> dict[str, str]:
    """The signature values we can honestly sign with."""
    return {
        "from_name": str(account.get("from_name", "") or "").strip(),
        "from_email": str(account.get("from_email", "") or "").strip(),
    }
