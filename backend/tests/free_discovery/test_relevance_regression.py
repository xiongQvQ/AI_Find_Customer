"""Relevance-filter regression — offline, no API calls, no spend.

The relevance filter is the thing that decides whether a found company
is a real buyer of the target device or a juice-cleanse brand that
happened to say "detox". Getting it wrong is expensive: every false
positive costs an email-enrichment call and a slot in the CRM.

The captured live results in relevance_capture.json are hand-labelled
and replayed through the CURRENT filter. Tune the filter here, not by
burning API budget on live runs.

    pytest tests/free_discovery/test_relevance_regression.py -q
"""
import json
import os

import pytest

from tools.free_discovery import (
    FreeDiscoveryTool,
    _is_relevant_device_company,
    _roster_mentions_product,
)

HERE = os.path.dirname(os.path.abspath(__file__))
CAPTURE = os.path.join(HERE, "relevance_capture.json")

ROSTER = ("free_exhibitors", "free_b2b")

# Hand-labelled: 1 = real buyer of the device, 0 = not.
LABELS = {
    "ionic cleanse foot bath": {
        "new breath of life": 1, "Aqua Chi Foot Bath": 1, "Esl Works": 1,
        "A Major Difference": 1, "cell-spa.com": 1, "The ionSpa": 1,
        "body balance system": 1, "OPTIMUM Detox Footbath\u2122": 1,
        "Aqua Chi Machine: Premium Ionic Deto": 1,
        "Most effective full body Ionic Detox": 1, "Ionic Detox Products": 1,
        "simplethcdetox.com": 0, "\u00ae": 0, "easeyseries.com": 0,
        "Ritualcleanse": 0, "Vice President of Inches and Pounds,": 0,
        "Ejuva": 0, "Salutem Solutions": 0, "Dietox United States": 0,
        "Perfect Source Nutritional Supplemen": 0, "Puree Artisan Juice Bar": 0,
        "Doc of Detox": 0, "Colascorner": 0, "pure sunshine supplements": 0,
        "Original Thought - Herban Market": 0,
    },
    "detox footspa": {
        "Aqua Chi Foot Bath": 1, "new breath of life": 1, "cell-spa.com": 1,
        "Detox Foot Pads": 1, "Esl Works": 1, "Purify Your Body": 1,
        "The ionSpa": 1, "body balance system": 1, "HYMBAS": 1,
        "LavaBene Natural Detox Spa": 1,
        "ion-detox-foot-spa-wth-102-oelcueler": 1,
        '"Wholesale Detox Foot SPA"': 1,
        "Detox Foot Spa & Ionic Foot Detox Wh": 1,
        "List of Global Health & Medicines ,": 0,
        "Nondi's Naturals": 0, "vibrant hydration & wellness": 0,
        "Cliniko": 0, "ACE Feet In Motion": 0, "Lymphoedema Support Network": 0,
        "Bailey Instruments": 0, "Podiatech \u2013 Sidas Medical": 0,
        "WriteUpp": 0, "ToeFX": 0, "TDO THERAPY LTD": 0, "EthicaCBD": 0,
    },
}


def _judge(row, keyword):
    """Replay the current filter for this row's source."""
    title = row.get("title") or ""
    source = row.get("source") or ""
    website = row.get("website") or ""

    if source in ROSTER:
        # Replay the roster pipeline faithfully:
        #   1. the roster PAGE must pass the product gate, else the whole
        #      page is dropped before it is ever scraped;
        #   2. each row is then screened for service businesses.
        if not _roster_mentions_product(
            row.get("page_title") or "", row.get("page_snippet") or "", keyword
        ):
            return False
        if FreeDiscoveryTool._roster_row_is_service(title, website):
            return False
        return True

    if source == "free_serp":
        # The search engine already filtered by the product.
        return _is_relevant_device_company(
            title, row.get("snippet") or "", website, keyword,
            require_product=False,
        )

    return _is_relevant_device_company(
        title, row.get("description") or "", website, keyword,
        require_product=True,
    )


def _cases():
    data = json.load(open(CAPTURE, encoding="utf-8"))
    out = []
    for keyword, rows in data.items():
        labels = LABELS.get(keyword, {})
        for row in rows:
            title = row.get("title") or ""
            if title not in labels:
                continue
            out.append((keyword, title, row, labels[title]))
    return out


CASES = _cases()


def test_capture_has_coverage():
    assert len(CASES) >= 40, "relevance capture shrank — regression coverage lost"


@pytest.mark.parametrize(
    "keyword,title,row,expected",
    CASES,
    ids=[f"{k}|{t}" for k, t, _r, _e in CASES],
)
def test_relevance_label(keyword, title, row, expected):
    got = _judge(row, keyword)
    assert got == bool(expected), (
        f"{title!r} for {keyword!r}: expected {bool(expected)}, got {got}"
    )


def test_precision_and_recall():
    tp = fp = fn = tn = 0
    for keyword, title, row, expected in CASES:
        got = _judge(row, keyword)
        if got and expected:
            tp += 1
        elif got and not expected:
            fp += 1
        elif not got and expected:
            fn += 1
        else:
            tn += 1
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    assert fn == 0, f"false negatives: {fn} — real buyers are being lost"
    assert precision >= 0.95, f"precision {precision:.3f} — noise is reaching the CRM"
    assert f1 >= 0.95, f"f1 {f1:.3f}"
