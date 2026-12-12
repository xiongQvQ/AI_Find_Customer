#!/usr/bin/env python3
"""List Twenty GraphQL mutations (and their argument signatures) from an
n8n execution that ran an introspection query.

Twenty's GraphQL schema is only reachable with the API key, which lives
encrypted inside n8n. Rather than decrypting it, we run the introspection
query through n8n itself and decode the execution blob here.

Usage:
    python3 scripts/n8n_tw_mutations.py <execution_data.json> [regex]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from n8n_exec_dump import unflatten  # noqa: E402


def type_name(node: dict | None) -> str:
    """Flatten a GraphQL type reference into a readable name."""
    if not node:
        return "?"
    if node.get("name"):
        return node["name"]
    of_type = node.get("ofType")
    if of_type:
        return type_name(of_type)
    return node.get("kind", "?")


def load_schema(path: str) -> dict:
    raw = open(path, encoding="utf-8", errors="replace").read().strip()
    root = unflatten(json.loads(raw))
    run_data = (root.get("resultData") or {}).get("runData") or {}
    for node_name, runs in run_data.items():
        for run in runs or []:
            for branch in (run.get("data") or {}).get("main", []) or []:
                for item in branch or []:
                    payload = item.get("json") or {}
                    schema = ((payload.get("data") or {}).get("__schema")) or {}
                    if schema:
                        return schema
    raise SystemExit("no __schema found in execution data")


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    schema = load_schema(sys.argv[1])
    pattern = re.compile(sys.argv[2], re.I) if len(sys.argv) > 2 else re.compile(".")

    for section in ("mutationType", "queryType"):
        block = schema.get(section) or {}
        fields = block.get("fields") or []
        print(f"===== {section} =====")
        for field in fields:
            if not pattern.search(field.get("name", "")):
                continue
            args = ", ".join(f"{a['name']}: {type_name(a.get('type'))}" for a in field.get("args") or [])
            print(f"{field['name']}({args}) -> {type_name(field.get('type'))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
