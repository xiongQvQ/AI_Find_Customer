import logging

import pytest

import api.app as app_module
from api.app import _send_feishu_safely, _warn_feishu_failure

WEBHOOK = "https://open.feishu.test/hook/abc"


@pytest.fixture(autouse=True)
def _fresh_failure_state():
    app_module._feishu_failure_state.update(at=0.0, error="")
    yield


@pytest.mark.asyncio
async def test_send_feishu_safely_returns_true_when_delivered(monkeypatch):
    sent = []

    monkeypatch.setattr("api.app.send_feishu_text", lambda webhook, text: sent.append((webhook, text)) or {"code": 0})

    assert await _send_feishu_safely(WEBHOOK, "hello", what="summary") is True
    assert sent == [(WEBHOOK, "hello")]


@pytest.mark.asyncio
async def test_send_feishu_safely_swallows_a_refusal_and_warns_once(monkeypatch, caplog):
    def refuse(webhook, text):
        raise RuntimeError("Feishu webhook rejected the message: code=19001 msg=token invalid")

    monkeypatch.setattr("api.app.send_feishu_text", refuse)

    with caplog.at_level(logging.WARNING, logger="api.app"):
        for _ in range(3):
            assert await _send_feishu_safely(WEBHOOK, "hello", what="summary") is False

    warnings = [record.getMessage() for record in caplog.records if "not delivered" in record.getMessage()]
    assert warnings == ["[AutomationNotify] summary not delivered: Feishu webhook rejected the message: code=19001 msg=token invalid"]


def test_warn_feishu_failure_repeats_when_the_error_changes_or_after_half_an_hour(caplog):
    error = RuntimeError("code=19001")

    with caplog.at_level(logging.WARNING, logger="api.app"):
        _warn_feishu_failure("summary", error)
        _warn_feishu_failure("summary", error)
        _warn_feishu_failure("alert", RuntimeError("code=19024"))
        app_module._feishu_failure_state["at"] -= 1801
        _warn_feishu_failure("summary", error)

    assert [record.getMessage() for record in caplog.records] == [
        "[AutomationNotify] summary not delivered: code=19001",
        "[AutomationNotify] alert not delivered: code=19024",
        "[AutomationNotify] summary not delivered: code=19001",
    ]
