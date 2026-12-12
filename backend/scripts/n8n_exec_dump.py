#!/usr/bin/env python3
"""Decode an n8n execution_data blob (flatted JSON) and print node outputs.

n8n stores execution data as a flatted array where indices reference other
indices. The MCP and DB both hand back this shape, so anything that wants to
inspect a node's actual output has to rebuild the object graph first.

Usage:
    python3 n8n_exec_dump.py <execution_data.json> [node_name_filter]
"""
from __future__ import annotations

import json
import sys


def unflatten(data: list) -> dict:
    """Rebuild the flatted structure into a plain dict.

    flatted stores every reference as a *string* holding the index of the
    target slot, so a string in the array is followed, not taken literally.
    A slot that itself holds a string is a literal value. The only genuine
    ambiguity is a literal that looks like a number — flatted escapes those
    as a JSON-quoted string, which is unwrapped here.
    """
    out: list = [None] * len(data)

    def resolve(index):
        if index is None:
            return None
        if out[index] is not None:
            return out[index]
        value = data[index]
        if isinstance(value, list):
            result = []
            out[index] = result
            for item in value:
                result.append(resolve(int(item)) if isinstance(item, str) and _is_ref(item, data) else item)
            return result
        if isinstance(value, dict):
            result = {}
            out[index] = result
            for key, item in value.items():
                result[key] = resolve(int(item)) if isinstance(item, str) and _is_ref(item, data) else item
            return result
        out[index] = value
        return value

    root = resolve(0)
    return _unwrap_literals(root)


def _is_ref(text: str, data: list) -> bool:
    """True when the string is a slot index rather than a literal."""
    if not text.isdigit():
        return False
    index = int(text)
    return 0 <= index < len(data)


def _unwrap_literals(value):
    """Unescape flatted's JSON-quoted numeric literals."""
    if isinstance(value, str):
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return value
    if isinstance(value, list):
        return [_unwrap_literals(item) for item in value]
    if isinstance(value, dict):
        return {key: _unwrap_literals(item) for key, item in value.items()}
    return value


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    raw = open(sys.argv[1], encoding="utf-8", errors="replace").read().strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"not JSON: {exc}")
        return 1
    if isinstance(data, dict):
        data = [data]
    root = unflatten(data)
    if not isinstance(root, dict):
        print("unexpected root")
        return 1

    run_data = root.get("resultData", {}).get("runData", {}) or {}
    wanted = sys.argv[2] if len(sys.argv) > 2 else ""
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 8000
    for node_name, runs in run_data.items():
        if wanted and wanted.lower() not in node_name.lower():
            continue
        print(f"=== {node_name} ===")
        for run in runs or []:
            for branch in (run.get("data") or {}).get("main", []) or []:
                for item in branch or []:
                    payload = json.dumps(item.get("json"), ensure_ascii=False, indent=2)
                    print(payload[:limit])
                    print("-" * 60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
