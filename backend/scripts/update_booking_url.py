"""Update the booking configuration after a Cal.com username change.

Renaming a Cal.com account changes every booking link under it, so the
backend's stored booking URL goes stale the moment the rename happens
and a customer would be handed a URL that 404s.

This script rewrites the configuration to match a username and verifies
the result against the live API — it does not trust the value it was
given. Run it after the rename is done in the Cal.com web UI:

    env -u PYTHONPATH .venv/bin/python scripts/update_booking_url.py \
        --username somwynsleep

It refuses to write a username that does not resolve to a working
booking page, because a wrong URL in production is worse than a stale
one: the customer would click it and see a 404.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import httpx

BACKEND_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_ROOT))

ENV_PATH = BACKEND_ROOT / ".env"

EVENT_TYPE_ID = "8136029"
EVENT_TYPE_SLUG = "somwyn-intro"
READ_API_VERSION = "2024-08-13"
EVENT_API_VERSION = "2024-06-14"


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value.strip()
    return values


def write_env_value(path: Path, key: str, value: str) -> None:
    """Replace one key in the env file, keeping the rest untouched."""
    lines = path.read_text(encoding="utf-8").splitlines()
    replaced = False
    for index, line in enumerate(lines):
        if line.strip().startswith(f"{key}="):
            lines[index] = f"{key}={value}"
            replaced = True
            break
    if not replaced:
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def booking_url(username: str, slug: str = EVENT_TYPE_SLUG) -> str:
    return f"https://cal.com/{username}/{slug}"


def verify(api_key: str, username: str, slug: str = EVENT_TYPE_SLUG) -> tuple[bool, str]:
    """Check the username resolves and the event type still exists."""
    with httpx.Client(timeout=25.0) as client:
        me = client.get(
            "https://api.cal.com/v2/me",
            headers={
                "cal-api-version": READ_API_VERSION,
                "Authorization": f"Bearer {api_key}",
            },
        )
        if me.status_code != 200:
            return False, f"/v2/me returned {me.status_code}"

        actual = me.json().get("data", {}).get("username", "")
        if actual != username:
            return False, f"account username is still '{actual}', not '{username}'"

        event = client.get(
            f"https://api.cal.com/v2/event-types/{EVENT_TYPE_ID}",
            headers={
                "cal-api-version": EVENT_API_VERSION,
                "Authorization": f"Bearer {api_key}",
            },
        )
        if event.status_code != 200:
            return False, f"event type {EVENT_TYPE_ID} returned {event.status_code}"
        if event.json().get("data", {}).get("slug") != slug:
            return False, f"event slug is not '{slug}'"

    # The public page must serve the booking form.
    with httpx.Client(timeout=25.0, follow_redirects=True) as client:
        page = client.get(booking_url(username, slug))
        if page.status_code != 200:
            return False, f"booking page returned {page.status_code}"

    return True, "username, event type and booking page all verified"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--username", required=True)
    parser.add_argument("--slug", default=EVENT_TYPE_SLUG)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    username = args.username.strip()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{1,30})[a-z0-9]", username):
        print(f"✗ '{username}' is not a valid Cal.com username")
        return 2

    env = read_env(ENV_PATH)
    api_key = env.get("EMAIL_CALCOM_API_KEY", "")
    if not api_key:
        print("✗ EMAIL_CALCOM_API_KEY not found in .env")
        return 2

    print(f"目标用户名: {username}")
    print(f"目标链接:   {booking_url(username, args.slug)}")
    print()

    ok, detail = verify(api_key, username, args.slug)
    if not ok:
        print(f"✗ 验证失败: {detail}")
        print("  未做任何修改。先在 Cal.com 网页端完成改名，再重跑本脚本。")
        return 1
    print(f"✓ 验证通过: {detail}")
    print()

    if args.dry_run:
        print("DRY RUN：未写 .env")
        return 0

    write_env_value(ENV_PATH, "EMAIL_CALCOM_USERNAME", username)
    write_env_value(ENV_PATH, "EMAIL_BOOKING_URL", booking_url(username, args.slug))
    print("已更新 .env:")
    print(f"  EMAIL_CALCOM_USERNAME={username}")
    print(f"  EMAIL_BOOKING_URL={booking_url(username, args.slug)}")
    print()
    print("下一步: 重启服务使配置生效")
    print("  systemctl --user restart ai-hunter-api.service")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
