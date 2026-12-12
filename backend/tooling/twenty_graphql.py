#!/usr/bin/env python3
"""Talk to Twenty from this backend.

Read paths use the database directly (read-only SQL, no state to keep
consistent). Write paths go through Twenty's GraphQL API so the
denormalised ``searchVector`` stays in sync.

The GraphQL path does NOT decrypt the Twenty API key here. n8n holds that
credential; a small n8n workflow proxies the request and injects the
header. This module only sends the GraphQL body and reads the response.

Writing through n8n also keeps one rule intact: CRM writes happen in n8n,
not in this backend's process.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

N8N_BASE_URL = os.environ.get("N8N_BASE_URL", "http://127.0.0.1:15678")
N8N_CONTAINER = os.environ.get("N8N_CONTAINER", "qiflow-n8n")
N8N_DB_CONTAINER = os.environ.get("N8N_DB_CONTAINER", "qiflow-n8n-db")
TWENTY_DB_CONTAINER = os.environ.get("TWENTY_DB_CONTAINER", "qiflow-twenty-db")
TWENTY_DB_USER = os.environ.get("TWENTY_DB_USER", "twenty")
TWENTY_DB_NAME = os.environ.get("TWENTY_DB_NAME", "twenty")
WORKSPACE = "workspace_14g3g9n62pbz9hxhq9x42rwlo"

#: The n8n workflow that proxies GraphQL calls to Twenty.
PROXY_WORKFLOW_NAME = "QFtwGraphqlProxy · Twenty 写代理"
PROXY_WEBHOOK_PATH = "qf-tw-graphql"


def _resolve_proxy_token() -> str:
    """Resolve the token for the qf-tw-graphql webhook.

    The webhook has required httpHeaderAuth (``X-QF-TWPROXY-TOKEN``) since
    2026-12-06. The token lives in ``backend/.env`` (git-ignored) and is
    exported into the process environment by ``start_backend.sh``.

    It is deliberately not hardcoded here: a literal in this module would
    land in git history. Resolution is lazy so an unrelated import of this
    module never fails on a missing token — only an actual proxy call does.
    """
    token = os.environ.get("QF_TWPROXY_TOKEN", "").strip()
    if token:
        return token
    env_path = Path(__file__).resolve().parent.parent / ".env"
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("QF_TWPROXY_TOKEN="):
                value = line.split("=", 1)[1].strip().strip('"').strip("'")
                if value:
                    return value
    except OSError:
        pass
    raise RuntimeError(
        "QF_TWPROXY_TOKEN is not set. Add it to backend/.env "
        "(start_backend.sh exports it into the environment)."
    )


def _run(cmd: list[str], *, timeout: int = 60) -> str:
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(
            f"command failed ({' '.join(cmd[:4])}...): {result.stderr.strip()[:400]}"
        )
    return result.stdout


def twenty_query(sql: str) -> list[dict[str, Any]]:
    """Run a read-only SQL query against the Twenty database.

    psql's JSON output is used rather than a delimited format: note bodies
    contain newlines and pipes, which silently corrupt column alignment in
    a ``|``-separated dump.
    """
    out = _run([
        "docker", "exec", TWENTY_DB_CONTAINER,
        "psql", "-U", TWENTY_DB_USER, "-d", TWENTY_DB_NAME, "-tAqc",
        f"select coalesce(json_agg(t), '[]'::json) from ({sql}) t",
    ])
    text = out.strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def run_graphql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute a GraphQL operation against Twenty through the n8n proxy.

    The proxy workflow's HTTP node reads ``query`` and ``variables`` from
    the webhook payload's top level, so they are sent there directly.

    As of 2026-12-06, the qf-tw-graphql webhook requires httpHeaderAuth
    (X-QF-TWPROXY-TOKEN) to prevent unauthenticated access.
    """
    token = _resolve_proxy_token()
    payload = json.dumps({"query": query, "variables": variables or {}})
    out = _run([
        "curl", "-s", "-m", "90", "-X", "POST",
        f"{N8N_BASE_URL}/webhook/{PROXY_WEBHOOK_PATH}",
        "-H", "Content-Type: application/json",
        "-H", f"X-QF-TWPROXY-TOKEN: {token}",
        "-d", payload,
    ], timeout=120)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"raw": out[:2000], "error": "non_json_response"}


def update_note_body(note_id: str, markdown: str) -> dict[str, Any]:
    """Replace a note's markdown body through Twenty's GraphQL API."""
    query = (
        "mutation U($id: UUID!, $body: String!) { "
        "updateNote(id: $id, data: { bodyV2: { markdown: $body } }) { id } }"
    )
    return run_graphql(query, {"id": note_id, "body": markdown})


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "query":
        print(json.dumps(run_graphql(sys.argv[2]), ensure_ascii=False, indent=2))
    elif len(sys.argv) > 1 and sys.argv[1] == "sql":
        print(json.dumps(twenty_query(sys.argv[2]), ensure_ascii=False, indent=2))
    else:
        print("usage: twenty_graphql.py query '<graphql>' | sql '<select>'")
