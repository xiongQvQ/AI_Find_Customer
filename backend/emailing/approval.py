"""Send-time approval state for queued email sequences.

A manual decision lives only on the generated sequence inside the hunt JSON
(``manual_review`` / ``auto_send_eligible``). The rows the scheduler sends
from carry no approval state: ``create_email_campaign`` reads the decision
once, when the campaign is created. A row queued from an approved sequence
therefore keeps sending after that sequence is rejected, and rows queued while
``EMAIL_REQUIRE_APPROVAL_BEFORE_SEND`` was off keep sending after it is turned
back on.

``queued_sequence_approval`` re-reads the hunt for every message the scheduler
is about to send and maps the queued row back to the sequence it was created
from. A row whose origin cannot be established is not treated as approved.
"""

from __future__ import annotations

from typing import Any

from emailing.policy import expand_email_targets

APPROVED = "approved"
REJECTED = "rejected"
UNVERIFIED = "unverified"


def _normalize_email(value: Any) -> str:
    return str(value or "").strip().lower()


def manual_decision(sequence: dict[str, Any]) -> str:
    manual_review = sequence.get("manual_review")
    if not isinstance(manual_review, dict):
        return ""
    return str(manual_review.get("decision", "") or "")


def hunt_sequence_is_send_approved(sequence: dict[str, Any], settings: Any) -> bool:
    """Whether a generated sequence may be sent.

    This is the rule behind the manual ``/send`` endpoint, named once so the
    scheduler cannot drift from it.
    """
    decision = manual_decision(sequence)
    if decision == APPROVED:
        return True
    if decision == REJECTED:
        return False
    if not bool(getattr(settings, "email_require_approval_before_send", True)):
        return True
    return bool(sequence.get("auto_send_eligible"))


def _recipient_emails(sequence: dict[str, Any]) -> set[str]:
    """Every address create_email_campaign may have queued for this sequence."""
    emails: set[str] = set()
    target = sequence.get("target")
    if isinstance(target, dict):
        emails.add(_normalize_email(target.get("target_email")))
    for item in sequence.get("targets") or []:
        if isinstance(item, dict):
            emails.add(_normalize_email(item.get("target_email")))
    lead = sequence.get("lead")
    for item in expand_email_targets(lead if isinstance(lead, dict) else {}):
        emails.add(_normalize_email(item.get("target_email")))
    emails.discard("")
    return emails


def _lead_key(sequence: dict[str, Any], recipient: str) -> str:
    # Built exactly the way create_email_campaign builds it for the row.
    lead = sequence.get("lead")
    if not isinstance(lead, dict):
        lead = {}
    return f"{str(lead.get('website') or lead.get('company_name') or '').lower()}|{recipient}"


def _same_template(sequence: dict[str, Any], row: dict[str, Any]) -> bool:
    """Narrow candidates by what create_email_campaign copied onto the row.

    One lead can get two generated sequences for the same address — the
    template is reused with the next usage index — and the operator may
    approve one and reject the other. The copied template fields are what
    tells them apart.
    """
    return (
        str(sequence.get("template_id") or "") == str(row.get("template_id") or "")
        and int(sequence.get("template_usage_index", 0) or 0) == int(row.get("template_usage_index", 0) or 0)
    )


def queued_sequence_approval(row: dict[str, Any], hunt: dict[str, Any] | None, settings: Any) -> str:
    """Approval state of the generated sequence a queued row was created from.

    Returns ``APPROVED`` or ``REJECTED`` when the matching sequences agree, and
    ``UNVERIFIED`` for everything else: no match, a match that was never
    reviewed, or matches that disagree. The scheduler sends on ``APPROVED``
    only, so a row that cannot be traced back to an approved sequence waits.
    """
    result = (hunt or {}).get("result")
    generated = result.get("email_sequences") if isinstance(result, dict) else None
    recipient = _normalize_email(row.get("lead_email"))
    candidates = [
        sequence
        for sequence in (generated if isinstance(generated, list) else [])
        if isinstance(sequence, dict) and recipient and recipient in _recipient_emails(sequence)
    ]
    # Narrow step by step, but never to nothing: a row that predates one of
    # these fields still has to be judged on the candidates that remain.
    same_lead = [sequence for sequence in candidates if _lead_key(sequence, recipient) == str(row.get("lead_key") or "")]
    if same_lead:
        candidates = same_lead
    same_template = [sequence for sequence in candidates if _same_template(sequence, row)]
    if same_template:
        candidates = same_template

    if candidates and all(manual_decision(sequence) == REJECTED for sequence in candidates):
        return REJECTED
    if not bool(getattr(settings, "email_require_approval_before_send", True)):
        return APPROVED
    if candidates and all(hunt_sequence_is_send_approved(sequence, settings) for sequence in candidates):
        return APPROVED
    return UNVERIFIED
