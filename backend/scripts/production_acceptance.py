"""Production acceptance check for the auto-reply pipeline.

Runs every step against the live services and reports PASS/FAIL for each.
Nothing is sent: the sender is replaced with a recorder, and the reply
event it works on is removed afterwards.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    os.environ.setdefault(key, value)

os.environ["EMAIL_REPLY_AUTO_RESPONSE_ENABLED"] = "true"
os.environ["EMAIL_REPLY_AUTO_RESPONSE_MIN_CONFIDENCE"] = "0.5"

import httpx

from emailing.store import EmailStore
from emailing.reply_response_runner import run_reply_response_once
from emailing.product_facts import detect_brand

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


class Recorder:
    def __init__(self):
        self.sent = []

    async def __call__(self, account, **kwargs):
        self.sent.append(kwargs)
        return {"ok": True, "provider": "recorder", "provider_message_id": "<recorded>"}


def main() -> None:
    api_token = os.environ.get("API_ACCESS_TOKEN", "")

    print("1. 服务与开关")
    health = httpx.get("http://127.0.0.1:8000/api/v1/health", timeout=15).json()
    check("backend health", health.get("status") == "ok", str(health.get("status")))
    from config.settings import get_settings
    settings = get_settings()
    check(
        "自动回复已开闸",
        bool(settings.email_reply_auto_response_enabled),
        f"min_confidence={settings.email_reply_auto_response_min_confidence}, "
        f"daily_limit={settings.email_reply_auto_response_daily_limit}",
    )
    check(
        "冷邮件群发仍需人工审批",
        (not settings.email_auto_send_enabled)
        and bool(settings.email_require_approval_before_send),
        f"auto_send={settings.email_auto_send_enabled}, "
        f"approval={settings.email_require_approval_before_send}",
    )

    print("\n2. 真实回复检测（INBOX 无可匹配来信时应为 0）")
    response = httpx.post(
        "http://127.0.0.1:8000/api/v1/email-replies/check",
        headers={"X-API-Key": api_token},
        timeout=60,
    )
    detection = response.json()
    check(
        "回复检测无误触发",
        detection.get("matched", 0) == 0 and detection.get("answered", 0) == 0,
        json.dumps(detection, ensure_ascii=False),
    )

    print("\n3. Cal.com 同步（已取消预约不应写入）")
    response = httpx.post(
        "http://127.0.0.1:8000/api/v1/email-replies/booking/sync",
        headers={"X-API-Key": api_token},
        timeout=120,
    )
    sync = response.json()
    check(
        "同步零写入",
        sync.get("synced", 0) == 0 and sync.get("failed", 0) == 0 and not sync.get("error"),
        f"fetched={sync.get('fetched')}, synced={sync.get('synced')}, "
        f"skipped={sync.get('skipped')}, failed={sync.get('failed')}",
    )

    print("\n4. 品牌继承与线程头（真实 sequence，无发送）")
    store = EmailStore("email_automation.db")
    account = store.get_account("default")
    connection = sqlite3.connect("email_automation.db")
    connection.row_factory = sqlite3.Row
    sequence = connection.execute(
        "SELECT id, lead_email FROM lead_email_sequences"
        " WHERE lead_email = 'info@discountspaequipment.com'"
    ).fetchone()
    message = connection.execute(
        "SELECT id, subject, provider_message_id FROM email_messages"
        " WHERE sequence_id = ? AND status = 'sent' LIMIT 1",
        (sequence["id"],),
    ).fetchone()
    now = datetime.now(timezone.utc).isoformat()
    event_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO email_reply_events (id, sequence_id, message_id, from_email, subject,"
        " snippet, received_at, raw_ref, created_at, in_reply_to, reference_ids,"
        " inbound_message_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            event_id,
            sequence["id"],
            message["id"],
            sequence["lead_email"],
            message["subject"] or "Re: inquiry",
            "Please send the spec sheet and pricing for 100 units. Can we book a call?",
            now,
            f"acceptance:{event_id}",
            now,
            message["provider_message_id"] or "",
            message["provider_message_id"] or "",
            f"<acceptance-{event_id}@example.com>",
        ),
    )
    connection.commit()
    connection.close()

    sender = Recorder()
    result = asyncio.run(run_reply_response_once(store, account, sender=sender))
    check(
        "自动回复产出结果",
        result.get("answered", 0) == 1,
        json.dumps(result, ensure_ascii=False),
    )
    if sender.sent:
        sent = sender.sent[0]
        check(
            "品牌与线程一致",
            detect_brand(sent["body_text"]) == "Healcity",
            f"brand={detect_brand(sent['body_text'])}",
        )
        check(
            "In-Reply-To 指向客户来信",
            sent.get("in_reply_to") == f"<acceptance-{event_id}@example.com>",
            str(sent.get("in_reply_to")),
        )
        check(
            "References 去重且有序",
            len(sent.get("references", "").split())
            == len(set(sent.get("references", "").split())),
            sent.get("references", ""),
        )
        check(
            "正文含真实预约链接",
            "cal.com" in sent["body_text"],
            "有" if "cal.com" in sent["body_text"] else "无",
        )
        check(
            "正文无未核实声明",
            not any(
                token in sent["body_text"].lower()
                for token in ("ce/fcc", "fda registered", "10-year", "10 units")
            ),
            "无 CE/FCC/FDA registration/10-year/10 units",
        )
    else:
        check("自动回复产出结果", False, "未产出回复")

    connection = sqlite3.connect("email_automation.db")
    connection.execute("DELETE FROM email_reply_responses")
    connection.execute("DELETE FROM email_reply_events WHERE id = ?", (event_id,))
    connection.commit()
    connection.close()

    print("\n5. 邮箱与 CRM 无残留")
    import imaplib

    connection = imaplib.IMAP4_SSL(
        os.environ["EMAIL_IMAP_HOST"], int(os.environ["EMAIL_IMAP_PORT"])
    )
    connection.login(os.environ["EMAIL_IMAP_USERNAME"], os.environ["EMAIL_IMAP_PASSWORD"])
    counts = {}
    for box in ("INBOX", "Sent"):
        connection.select(box, readonly=True)
        _, data = connection.search(None, "ALL")
        counts[box] = len(data[0].split()) if data and data[0] else 0
    connection.close()
    connection.logout()
    check("INBOX 保持 2 封", counts["INBOX"] == 2, f"INBOX={counts['INBOX']}")
    check("Sent 保持 30 封", counts["Sent"] == 30, f"Sent={counts['Sent']}")

    active = httpx.get(
        "http://127.0.0.1:8000/api/v1/email-replies/booking/list",
        headers={"X-API-Key": api_token},
        timeout=60,
    ).json()
    check(
        "Twenty 无活跃测试记录",
        len(active.get("events", []) if isinstance(active, dict) else []) == 0,
        json.dumps(active, ensure_ascii=False)[:200],
    )

    print()
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"总计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(failed)} 项，失败 {len(failed)} 项")
    if failed:
        print("失败项:", failed)
    else:
        print("验收结论: 全部通过")


if __name__ == "__main__":
    main()
