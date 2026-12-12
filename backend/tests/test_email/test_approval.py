from types import SimpleNamespace

from emailing.approval import (
    APPROVED,
    REJECTED,
    UNVERIFIED,
    hunt_sequence_is_send_approved,
    queued_sequence_approval,
)

REQUIRE = SimpleNamespace(email_require_approval_before_send=True)
NO_REQUIRE = SimpleNamespace(email_require_approval_before_send=False)


def _generated(decision=None, *, usage_index=1, recipient="buyer@acme.com", **overrides):
    """One generated sequence as the hunt result stores it."""
    sequence = {
        "lead": {"website": "acme.com", "company_name": "Acme"},
        "target": {"target_email": recipient},
        "template_id": "tpl_1",
        "template_usage_index": usage_index,
        "emails": [{"subject": "Hello"}],
    }
    if decision:
        sequence["manual_review"] = {"decision": decision}
        sequence["auto_send_eligible"] = decision == "approved"
    sequence.update(overrides)
    return sequence


def _row(**overrides):
    """One queued row as create_email_campaign writes it."""
    row = {
        "hunt_id": "hunt_1",
        "lead_key": "acme.com|buyer@acme.com",
        "lead_email": "buyer@acme.com",
        "template_id": "tpl_1",
        "template_usage_index": 1,
    }
    row.update(overrides)
    return row


def _hunt(*sequences):
    return {"result": {"email_sequences": list(sequences)}}


def test_approved_sequence_is_approved():
    assert queued_sequence_approval(_row(), _hunt(_generated("approved")), REQUIRE) == APPROVED


def test_unreviewed_sequence_is_held_when_approval_is_required():
    assert queued_sequence_approval(_row(), _hunt(_generated()), REQUIRE) == UNVERIFIED


def test_rejected_sequence_is_rejected_even_when_approval_is_not_required():
    assert queued_sequence_approval(_row(), _hunt(_generated("rejected")), REQUIRE) == REJECTED
    assert queued_sequence_approval(_row(), _hunt(_generated("rejected")), NO_REQUIRE) == REJECTED


def test_unreviewed_sequence_sends_when_approval_is_not_required():
    assert queued_sequence_approval(_row(), _hunt(_generated()), NO_REQUIRE) == APPROVED


def test_missing_hunt_is_held_not_assumed_approved():
    assert queued_sequence_approval(_row(), None, REQUIRE) == UNVERIFIED
    assert queued_sequence_approval(_row(), {"result": {}}, REQUIRE) == UNVERIFIED
    assert queued_sequence_approval(_row(), {"result": []}, REQUIRE) == UNVERIFIED


def test_recipient_absent_from_the_hunt_is_held():
    assert queued_sequence_approval(_row(lead_email="other@acme.com"), _hunt(_generated("approved")), REQUIRE) == UNVERIFIED


def test_auto_send_eligible_counts_as_approval():
    assert queued_sequence_approval(_row(), _hunt(_generated(auto_send_eligible=True)), REQUIRE) == APPROVED


def test_approved_twin_is_told_apart_from_rejected_twin():
    """One address, the same template used twice: the first use approved, the second rejected."""
    hunt = _hunt(_generated("approved", usage_index=1), _generated("rejected", usage_index=2))

    assert queued_sequence_approval(_row(template_usage_index=1), hunt, REQUIRE) == APPROVED
    assert queued_sequence_approval(_row(template_usage_index=2), hunt, REQUIRE) == REJECTED


def test_indistinguishable_sequences_with_split_decisions_are_held():
    hunt = _hunt(_generated("approved"), _generated("rejected"))

    assert queued_sequence_approval(_row(), hunt, REQUIRE) == UNVERIFIED


def test_row_that_predates_the_lead_and_template_fields_is_judged_on_what_remains():
    row = _row(lead_key="", template_id="", template_usage_index=0)

    assert queued_sequence_approval(row, _hunt(_generated("approved")), REQUIRE) == APPROVED
    assert queued_sequence_approval(row, _hunt(_generated("rejected")), REQUIRE) == REJECTED


def test_hunt_sequence_rule_is_the_one_the_manual_send_endpoint_uses():
    assert hunt_sequence_is_send_approved({"manual_review": {"decision": "approved"}}, REQUIRE) is True
    assert hunt_sequence_is_send_approved({"manual_review": {"decision": "rejected"}}, NO_REQUIRE) is False
    assert hunt_sequence_is_send_approved({"auto_send_eligible": False}, NO_REQUIRE) is True
    assert hunt_sequence_is_send_approved({"auto_send_eligible": False}, REQUIRE) is False
    assert hunt_sequence_is_send_approved({"auto_send_eligible": True}, REQUIRE) is True
