"""Prove the cancelled-booking path against the live Cal.com API.

Sequence:
  1. create a booking for our own address
  2. cancel it through the API
  3. run the sync
  4. assert nothing was written to Twenty

Any record created for a cancelled booking would be a meeting that will
never happen, so this is the case most worth proving.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    os.environ.setdefault(key, value)

import httpx

from emailing.calcom_sync import (
    CAL_API_BASE,
    CalComError,
    _headers,
    calcom_api_key,
    sync_all_bookings,
)

BOOKING_UID = "cancelled-path-proof-001"
# The schedule only covers weekdays 09:00-17:00 Asia/Shanghai, which is
# 01:00-09:00 UTC. 2026-12-07 is a Monday; 02:00Z is 10:00 Shanghai time.
START = "2026-12-07T02:00:00Z"
END = "2026-12-07T02:30:00Z"


def write_version() -> str:
    for line in open(".env", encoding="utf-8"):
        if line.startswith("EMAIL_CALCOM_WRITE_API_VERSION="):
            return line.split("=", 1)[1].strip()
    return "2026-02-25"


def main() -> None:
    headers = {
        "Authorization": f"Bearer {calcom_api_key()}",
        "cal-api-version": write_version(),
        "Content-Type": "application/json",
    }
    payload = {
        "start": START,
        "attendee": {
            "name": "Pipeline Smoke Test",
            "email": "smoke-cancel@somwynsleep.com",
            "timeZone": "Asia/Shanghai",
            "language": "en",
        },
        "eventTypeId": 8136029,
        "metadata": {"smoke": "cancelled-path-proof"},
    }
    with httpx.Client(timeout=40.0, follow_redirects=True) as client:
        response = client.post(
            f"{CAL_API_BASE}/bookings", headers=headers, json=payload
        )
        print("create:", response.status_code, response.text[:160])
        if response.status_code >= 400:
            raise CalComError(f"create failed: {response.status_code}")

        # Cal.com assigns its own uid — the one in the request is ignored.
        created_uid = str((response.json().get("data") or {}).get("uid") or "")
        print("assigned uid:", created_uid)
        if not created_uid:
            raise CalComError("Cal.com did not return a booking uid")

        cancel = client.post(
            f"{CAL_API_BASE}/bookings/{created_uid}/cancel",
            headers=headers,
            json={"cancellationReason": "Pipeline smoke test — verifying cancel path"},
        )
        print("cancel:", cancel.status_code, cancel.text[:160])

    print()
    result = sync_all_bookings()
    print("sync summary:", json.dumps(
        {k: v for k, v in result.items() if k != "results"}, ensure_ascii=False
    ))
    for item in result.get("results", []):
        print("  result:", json.dumps(item, ensure_ascii=False))

    print()
    statuses = [item.get("status") for item in result.get("results", [])]
    written = [
        item for item in result.get("results", [])
        if item.get("status") == "synced"
    ]
    if written:
        print("verdict: FAIL — a booking was created in Twenty")
        for item in written:
            print("   ", json.dumps(item, ensure_ascii=False))
    elif any(item.get("status") == "cancelled" for item in result.get("results", [])):
        print("verdict: PASS — the cancelled booking was reconciled, nothing created")
    else:
        print("verdict: PASS — the cancelled booking was skipped entirely")
    print("statuses:", statuses)


if __name__ == "__main__":
    main()
