"""The email background loops must not spam tracebacks for a config state.

`EMAIL_REPLY_DETECTION_ENABLED=true` with an untested IMAP made
`_email_reply_loop` raise every 60 seconds. The traceback repeated 14556
times and buried every real error in 16MB of uvicorn.log. An unverified
IMAP / unconfigured SMTP is a CONFIGURATION state — retrying cannot fix it,
so the loops must warn once and back off.
"""
import ast
import pathlib

import pytest

API_APP = pathlib.Path(__file__).resolve().parents[2] / "api" / "app.py"


def _loop_source(fn_name: str) -> str:
    src = API_APP.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == fn_name:
            return ast.get_source_segment(src, node)
    raise AssertionError(f"{fn_name} not found in {API_APP}")


def test_reply_loop_checks_readiness_before_raising():
    src = _loop_source("_email_reply_loop")
    # the non-raising probe must come BEFORE the raising check
    assert "imap_test_readiness" in src
    assert src.index("imap_test_readiness") < src.index("ensure_imap_tested")


def test_reply_loop_warns_once_and_backs_off():
    src = _loop_source("_email_reply_loop")
    assert "warned" in src, "the loop must remember that it already warned"
    # it must back off much longer than the normal poll interval
    assert "max(300" in src, "an unready IMAP must back off, not poll every 60s"


def test_scheduler_loop_checks_readiness_before_raising():
    src = _loop_source("_email_scheduler_loop")
    assert "smtp_readiness" in src
    assert src.index("smtp_readiness") < src.index("ensure_smtp_tested")
    assert "warned" in src
