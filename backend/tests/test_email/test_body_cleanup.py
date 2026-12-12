from __future__ import annotations

import pytest

from emailing.body_cleanup import (
    clean_email_body,
    find_placeholders,
    has_placeholder,
    strip_invented_identity,
)
from emailing.product_facts import find_forbidden_claims

KNOWN_EMAILS = {"sales@somwynsleep.com"}

# A signature the craft agent invented. Every line of it is false, and
# the domain belongs to an unrelated third-party site — mail sent to
# that address reaches a stranger.
INVENTED_SIGNATURE = """Dear Homecare Wholesale Team,

Here are the details you asked for.

Kind regards,
Alex Thompson
Business Development
Healcity
Phone: (555) 123-4567
Email: alex.thompson@healcity.com
Website: www.healcity.com
"""


def test_find_placeholders_detects_common_ones():
    body = "Best regards,\n[Your Name]\n[Your Title]\n[Phone Number]\n[Email Address]"
    found = find_placeholders(body)
    assert "[Your Name]" in found
    assert "[Phone Number]" in found
    assert len(found) == 4


def test_find_placeholders_is_case_insensitive():
    assert find_placeholders("[your name]") == ["[your name]"]
    assert find_placeholders("[YOUR PHONE]") == ["[YOUR PHONE]"]


def test_find_placeholders_ignores_normal_bracketed_text():
    assert find_placeholders("Our MOQ [50 units] and lead time [2 weeks]") == []
    assert not has_placeholder("Our MOQ [50 units]")


def test_clean_removes_unfillable_signature_lines():
    body = (
        "Dear team,\n\nWe supply wholesale units.\n\n"
        "Best regards,\n[Your Name]\n[Your Title]\nHealcity\n"
        "[Phone Number]\n[Email Address]"
    )
    cleaned, removed = clean_email_body(body)
    assert "[Your Name]" not in cleaned
    assert "[Your Title]" not in cleaned
    assert "[Phone Number]" not in cleaned
    assert "[Email Address]" not in cleaned
    # The brand line is real content and must survive.
    assert "Healcity" in cleaned
    assert "Best regards," in cleaned
    assert not has_placeholder(cleaned)
    assert len(removed) == 4


def test_clean_keeps_body_content():
    body = (
        "Dear Discount Spa Equipment team,\n\n"
        "I noticed your company specializes in wellness equipment.\n\n"
        "Best regards,\n[Your Name]\nHealcity"
    )
    cleaned, _ = clean_email_body(body)
    assert "Dear Discount Spa Equipment team," in cleaned
    assert "I noticed your company specializes in wellness equipment." in cleaned


def test_clean_drops_placeholder_inside_body_text():
    body = "Dear team,\n\nSend pricing to [Your Email].\n\nBest regards,\nSomwyn"
    cleaned, removed = clean_email_body(body)
    assert "[Your Email]" not in cleaned
    # The sentence that carried it is gone rather than half-filled.
    assert "Send pricing to" not in cleaned
    assert "Best regards," in cleaned
    assert "Somwyn" in cleaned
    assert removed == ["[Your Email]"]


def test_clean_handles_single_line_signature():
    body = "Hello,\n\nWe supply units.\n\nBest regards,\n[Your Name] | [Title] | Healcity | [Phone] | [Email]"
    cleaned, removed = clean_email_body(body)
    assert not has_placeholder(cleaned)
    assert "Hello," in cleaned
    assert "We supply units." in cleaned
    assert len(removed) == 4


def test_clean_handles_labeled_signature_lines():
    body = (
        "Hello,\n\nWe supply units.\n\n"
        "Best regards,\n[Your Name]\nProduct Sourcing Specialist\n"
        "Healcity Wholesale Division\nEmail: [Your Email]\nPhone: [Your Phone]"
    )
    cleaned, _ = clean_email_body(body)
    assert not has_placeholder(cleaned)
    assert "Product Sourcing Specialist" in cleaned
    assert "Healcity Wholesale Division" in cleaned


def test_clean_leaves_clean_body_untouched():
    body = "Dear team,\n\nWe supply units.\n\nBest regards,\nSomwyn Team"
    cleaned, removed = clean_email_body(body)
    assert cleaned == body
    assert removed == []


def test_clean_handles_empty_body():
    cleaned, removed = clean_email_body("")
    assert cleaned == ""
    assert removed == []


class TestInventedIdentity:
    """A signature that invents a sender must not reach the customer."""

    def test_removes_fabricated_signature(self):
        cleaned, removed = clean_email_body(
            INVENTED_SIGNATURE, brand="Healcity", known_emails=KNOWN_EMAILS
        )
        assert "Alex Thompson" not in cleaned
        assert "Business Development" not in cleaned
        assert "(555) 123-4567" not in cleaned
        assert "alex.thompson@healcity.com" not in cleaned
        assert "www.healcity.com" not in cleaned
        assert removed

    def test_keeps_closing_and_brand(self):
        cleaned, _ = clean_email_body(
            INVENTED_SIGNATURE, brand="Healcity", known_emails=KNOWN_EMAILS
        )
        assert "Kind regards," in cleaned
        assert "Healcity" in cleaned

    def test_keeps_body_copy(self):
        cleaned, _ = clean_email_body(
            INVENTED_SIGNATURE, brand="Healcity", known_emails=KNOWN_EMAILS
        )
        assert "Here are the details you asked for." in cleaned

    def test_removes_invented_contact_details(self):
        body = (
            "Dear team,\n\nFollowing up.\n\nBest regards,\n"
            "Healcity Sales Team\nHealcity\n"
            "Email: sales@healcity.com\nWebsite: www.healcity.com\n"
        )
        cleaned, _ = clean_email_body(body, brand="Healcity", known_emails=KNOWN_EMAILS)
        assert "sales@healcity.com" not in cleaned
        assert "www.healcity.com" not in cleaned

    def test_keeps_our_real_address(self):
        body = (
            "Dear team,\n\nFollowing up.\n\nBest regards,\n"
            "Cai (Tom) - Somwyn\nGuangdong Qingxian Technology Co., Ltd.\n"
            "sales@somwynsleep.com\n"
        )
        cleaned, removed = clean_email_body(
            body, brand="Healcity", known_emails=KNOWN_EMAILS
        )
        assert "sales@somwynsleep.com" in cleaned
        assert removed == []

    def test_keeps_labelled_real_address(self):
        body = (
            "Dear team,\n\nHi.\n\nBest regards,\nHealcity\n"
            "Email: sales@somwynsleep.com\nWebsite: www.healcity.com\n"
        )
        cleaned, _ = clean_email_body(body, brand="Healcity", known_emails=KNOWN_EMAILS)
        assert "sales@somwynsleep.com" in cleaned
        assert "www.healcity.com" not in cleaned

    def test_leaves_clean_signature_untouched(self):
        body = "Dear team,\n\nFollowing up.\n\nBest regards,\nHealcity\n"
        cleaned, removed = clean_email_body(body, brand="Healcity")
        assert cleaned.strip() == body.strip()
        assert removed == []

    def test_strip_is_a_no_op_without_a_closing(self):
        body = "Dear team,\n\nAlex Thompson\nBusiness Development\n"
        cleaned, removed = strip_invented_identity(body, brand="Healcity")
        assert cleaned == body
        assert removed == []


class TestMoqWhitelist:
    """The factory's minimum is 50 units; any other number is a lie."""

    @pytest.mark.parametrize(
        "text",
        [
            "Our standard wholesale MOQ is 10 units per order",
            "MOQ of 10 units",
            "MOQ starts at 10 pcs",
            "Our MOQ is 500 units",
        ],
    )
    def test_wrong_moq_is_rejected(self, text):
        assert find_forbidden_claims(text)

    @pytest.mark.parametrize(
        "text",
        [
            "Our standard wholesale MOQ is 50 units per order",
            "MOQ: 50 units",
            "Minimum order quantity is 50 pieces",
        ],
    )
    def test_real_moq_is_allowed(self, text):
        assert not find_forbidden_claims(text)

    def test_number_elsewhere_is_not_flagged(self):
        # A "10" that is not a minimum order quantity is not a claim.
        assert not find_forbidden_claims("We can ship within 10 business days.")
