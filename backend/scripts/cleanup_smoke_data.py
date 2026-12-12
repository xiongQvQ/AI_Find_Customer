"""Remove the smoke-test records created while verifying the pipeline.

Scope is deliberately narrow: only rows carrying an explicit smoke-test
marker are touched, and Twenty rows are soft-deleted (deletedAt) rather
than removed, so an audit trail survives.

Markers used:
  * Cal.com booking uid  ij9ayrcEsTCoYNnypPu2dy
  * person name         Pipeline Smoke Test
  * email               sales@somwynsleep.com
  * event / task title  Somwyn 30-minute intro call ...
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

WORKSPACE = "workspace_14g3g9n62pbz9hxhq9x42rwlo"
BOOKING_UID = "ij9ayrcEsTCoYNnypPu2dy"
EVENT_TITLE = "Somwyn 30-minute intro call"


def psql(sql: str) -> str:
    command = [
        "docker", "exec", "qiflow-twenty-db",
        "psql", "-U", "twenty", "-d", "twenty", "-tAqc", sql,
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip())
    return result.stdout.strip()


def main() -> None:
    print("=== 定位待清理记录 ===")
    events = [
        line for line in psql(
            f"""select id from {WORKSPACE}."calendarEvent"
                where "iCalUid" = 'cal-{BOOKING_UID}'
                   or title like '%{EVENT_TITLE}%'"""
        ).splitlines() if line
    ]
    print("calendarEvent:", events)

    participants = []
    targets = []
    tasks = []
    task_targets = []
    for event_id in events:
        participants += [
            line for line in psql(
                f"""select id from {WORKSPACE}."calendarEventParticipant"
                    where "calendarEventId" = '{event_id}'"""
            ).splitlines() if line
        ]
        targets += [
            line for line in psql(
                f"""select id from {WORKSPACE}."calendarEventTarget"
                    where "calendarEventId" = '{event_id}'"""
            ).splitlines() if line
        ]

    tasks = [
        line for line in psql(
            f"""select id from {WORKSPACE}."task"
                where title like '%{EVENT_TITLE}%' or title like '%Pipeline Smoke Test%'"""
        ).splitlines() if line
    ]
    for task_id in tasks:
        task_targets += [
            line for line in psql(
                f"""select id from {WORKSPACE}."taskTarget" where "taskId" = '{task_id}'"""
            ).splitlines() if line
        ]

    persons = [
        line for line in psql(
            f"""select id from {WORKSPACE}.person
                where "nameFirstName" = 'Pipeline Smoke Test'
                   or "emailsPrimaryEmail" = 'sales@somwynsleep.com'"""
        ).splitlines() if line
    ]
    print("participant:", participants)
    print("target:", targets)
    print("task:", tasks)
    print("taskTarget:", task_targets)
    print("person:", persons)
    print()

    print("=== 软删 (deletedAt) ===")
    now = "now()"
    for table, ids in [
        ("calendarEventParticipant", participants),
        ("calendarEventTarget", targets),
        ("taskTarget", task_targets),
        ("task", tasks),
        ("calendarEvent", events),
        ("person", persons),
    ]:
        if not ids:
            continue
        id_list = ",".join(f"'{value}'" for value in ids)
        psql(
            f"""update {WORKSPACE}."{table}" set "deletedAt" = {now} where id in ({id_list})"""
        )
        print(f"  {table}: soft-deleted {len(ids)}")

    print()
    print("=== 清理后核对 ===")
    remaining = psql(
        f"""select count(*) from {WORKSPACE}."calendarEvent"
            where "iCalUid" = 'cal-{BOOKING_UID}' and "deletedAt" is null"""
    )
    print("  active calendarEvent for smoke booking:", remaining)
    remaining_person = psql(
        f"""select count(*) from {WORKSPACE}.person
            where "emailsPrimaryEmail" = 'sales@somwynsleep.com' and "deletedAt" is null"""
    )
    print("  active person sales@somwynsleep.com:", remaining_person)

    print()
    print("=== 本地 email DB 清理 ===")
    import sqlite3

    connection = sqlite3.connect("email_automation.db")
    cursor = connection.cursor()
    cursor.execute(
        "DELETE FROM email_reply_responses WHERE lead_email = 'alex.buyer@spa-distribution.de'"
    )
    print("  email_reply_responses:", cursor.rowcount)
    cursor.execute(
        "DELETE FROM email_reply_events WHERE from_email = 'alex.buyer@spa-distribution.de'"
    )
    print("  email_reply_events:", cursor.rowcount)
    cursor.execute(
        "DELETE FROM email_messages WHERE id IN ("
        "SELECT m.id FROM email_messages m JOIN lead_email_sequences s"
        " ON m.sequence_id = s.id WHERE s.hunt_id = 'smoke-hunt-20261202')"
    )
    print("  email_messages:", cursor.rowcount)
    cursor.execute("DELETE FROM lead_email_sequences WHERE hunt_id = 'smoke-hunt-20261202'")
    print("  lead_email_sequences:", cursor.rowcount)
    cursor.execute("DELETE FROM email_campaigns WHERE hunt_id = 'smoke-hunt-20261202'")
    print("  email_campaigns:", cursor.rowcount)
    connection.commit()
    connection.close()

    print()
    print("=== 剩余本地记录核对 ===")
    connection = sqlite3.connect("email_automation.db")
    for table in [
        "email_campaigns", "lead_email_sequences", "email_messages",
        "email_reply_events", "email_reply_responses",
    ]:
        count = connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        print(f"  {table}: {count}")
    connection.close()


if __name__ == "__main__":
    main()
