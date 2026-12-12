"""The lead-count target must not be satisfied by unreachable leads.

A people-search row has a company name and a contact person but often no
email, no website and no phone. Those rows used to satisfy
``target_lead_count``, which made lead_extract skip the extraction of
the company records that DO carry contact details — so the hunt ended
with a full list of leads that nobody could write to.
"""
import pytest

from agents.lead_extract_agent import _lead_is_contactable


def test_lead_with_email_is_contactable():
    assert _lead_is_contactable({"emails": ["a@b.com"]})


def test_lead_with_website_is_contactable():
    assert _lead_is_contactable({"website": "https://example.com"})


def test_lead_with_phone_is_contactable():
    assert _lead_is_contactable({"phone_numbers": ["+1 555 0100"]})


def test_lead_with_decision_maker_email_is_contactable():
    lead = {"decision_makers": [{"name": "X", "email": "x@y.com"}]}
    assert _lead_is_contactable(lead)


def test_lead_with_decision_maker_linkedin_is_contactable():
    lead = {"decision_makers": [{"name": "X", "linkedin": "https://linkedin.com/in/x"}]}
    assert _lead_is_contactable(lead)


def test_people_search_row_is_not_contactable():
    """The exact shape that caused the bug: a name and nothing else."""
    lead = {
        "company_name": "Enhanced Living USA",
        "website": "",
        "emails": [],
        "phone_numbers": [],
        "contact_person": "Enhanced Living Ionic Footbath",
        "description": "Decision maker found via treg people search",
        "decision_makers": [
            {"name": "Enhanced Living Ionic Footbath", "title": "Corporate Office",
             "email": "", "linkedin": "", "source_url": ""}
        ],
    }
    assert not _lead_is_contactable(lead)


def test_empty_and_malformed_leads():
    assert not _lead_is_contactable({})
    assert not _lead_is_contactable(None)
    assert not _lead_is_contactable("not a dict")
