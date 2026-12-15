# -*- coding: utf-8 -*-
"""FactSales 按主体键的只读查询面（AI Hunt 端）。

**为什么有它**：FactSales 的删除流与抑制流要问外部端两件事——「这个主体还在不在」
「这个主体在你那边标勿扰了吗」。AI Hunt 引擎此前只有 run/job 列表面，**没有按主体键的
查询面** ⇒ FactSales 侧只能恒记「未确认」（能力缺，非故障）。本模块补上**只读**查询面：
把引擎**本地存储**（hunt 结果 JSON ＋ email 库）里的主体记录变成可查的事实。

**纪律（不可放宽）**：
1. **只读**：只扫描 hunt 结果 JSON 与 email 库（sqlite 以 ``mode=ro`` 打开），
   **不写**任何文件、**不写**任何库、**不触发**任何检索/外呼/邮件发送。
2. **认证**：``X-Internal-Token`` 必须等于 ``FACTSALES_HUNT_INTERNAL_TOKEN``
   （两侧已有的同一把密钥，无需新密钥）；未配置 ⇒ 503，不匹配 ⇒ 401。
3. **零 PII 回传**：回执只带命中种类、运行 id、时间戳、计数与主体键指纹
   （sha256 前 16 位），**不回传**邮箱/电话/姓名/公司名。
4. **不猜**：查不到就是查不到。否定结论只覆盖**本引擎的本地存储**，**不等于**
   「该主体从未在互联网上出现过」——FactSales 侧据此的判定由它自己的 fail-closed 规则决定。
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import urllib.parse
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, status

from config.settings import get_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/factsales", tags=["factsales"])

KIND_HUNT_LEAD = "hunt_lead"
KIND_SEQUENCE = "lead_sequence"
KIND_SUPPRESSION = "suppression"


# ── 归一化 ────────────────────────────────────────────────────────────────

def normalize_email(value: Any) -> str:
    """邮箱归一：trim ＋ 小写（与 FactSales 的 normalized_subject 同口径）。"""
    if not isinstance(value, str):
        return ""
    return value.strip().lower()


def normalize_phone(value: Any) -> str:
    """电话归一：**只留数字**（去掉 ＋ 与分隔符）。

    只做**精确**比对：宁可查不到（下游＝未确认）也不误判命中——命中会被下游读成
    「该端确实留着这条记录」，误判会把无关主体拖进删除/退订流程。
    """
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isdigit())


def subject_fingerprint(email: str, phone: str) -> str:
    """主体键指纹（sha256 前 16 位）——回执用它代替主体键本身。"""
    raw = "email:" + email if email else "phone:" + phone
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ── 只读扫描 ──────────────────────────────────────────────────────────────

def _lead_emails(lead: dict) -> list[str]:
    out: list[str] = []
    for raw in lead.get("emails") or []:
        if isinstance(raw, str) and raw.strip():
            out.append(raw.strip())
    for dm in lead.get("decision_makers") or []:
        if isinstance(dm, dict):
            value = dm.get("email")
            if isinstance(value, str) and value.strip():
                out.append(value.strip())
    return out


def _lead_phones(lead: dict) -> list[str]:
    out: list[str] = []
    for raw in lead.get("phone_numbers") or []:
        if isinstance(raw, str) and raw.strip():
            out.append(raw.strip())
    return out


def scan_hunt_files(hunts_dir: Path, email: str, phone: str) -> tuple[list[dict], dict]:
    """扫 hunt 结果 JSON（只读）：命中即「引擎的猎获线索里留着这个主体」。"""
    matches: list[dict] = []
    scanned = {"hunt_files": 0, "hunt_leads": 0}
    if not hunts_dir.exists():
        return matches, scanned
    for path in sorted(hunts_dir.glob("*.json")):
        scanned["hunt_files"] += 1
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # 单个坏文件不拖垮整次查询
            logger.warning("[FactSales] hunt file unreadable: %s (%s)", path.name, type(exc).__name__)
            continue
        if not isinstance(data, dict):
            continue
        hunt_id = str(data.get("hunt_id") or path.stem)
        completed_at = str(data.get("completed_at") or "")
        result = data.get("result")
        leads = (result.get("leads") if isinstance(result, dict) else None) or []
        for lead in leads:
            if not isinstance(lead, dict):
                continue
            scanned["hunt_leads"] += 1
            hit = False
            if email:
                hit = any(normalize_email(candidate) == email for candidate in _lead_emails(lead))
            if not hit and phone:
                hit = any(normalize_phone(candidate) == phone for candidate in _lead_phones(lead))
            if hit:
                matches.append({
                    "kind": KIND_HUNT_LEAD,
                    "hunt_id": hunt_id,
                    "completed_at": completed_at,
                })
    return matches, scanned


def scan_email_db(db_path: str, email: str) -> tuple[list[dict], dict, str]:
    """扫 email 库（sqlite **只读**）：已触达序列与退订名单。

    返回 (matches, counts, note)。库不存在 ⇒ 空结果 ＋ 一句说明（不是错误）。
    """
    matches: list[dict] = []
    counts = {"sequences": 0, "suppressions": 0}
    note = ""
    if not email:
        return matches, counts, note
    path = Path(db_path)
    if not path.exists():
        return matches, counts, "email 库不存在（该端无邮件侧记录）"
    uri = "file:" + urllib.parse.quote(str(path)) + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except Exception as exc:
        return matches, counts, "email 库不可读（%s）" % type(exc).__name__
    try:
        try:
            rows = conn.execute(
                "select id, hunt_id, lead_email, status from lead_email_sequences"
            ).fetchall()
        except Exception:
            rows = []
        for row in rows:
            counts["sequences"] += 1
            if normalize_email(row[2]) == email:
                matches.append({
                    "kind": KIND_SEQUENCE,
                    "sequence_id": row[0],
                    "hunt_id": row[1],
                    "status": row[3],
                })
        try:
            rows = conn.execute(
                "select id, email, reason, source from email_suppressions"
            ).fetchall()
        except Exception:
            rows = []
        for row in rows:
            counts["suppressions"] += 1
            if normalize_email(row[1]) == email:
                matches.append({
                    "kind": KIND_SUPPRESSION,
                    "suppression_id": row[0],
                    "source": row[3],
                })
    finally:
        conn.close()
    return matches, counts, note


# ── 只读查询面 ────────────────────────────────────────────────────────────

@router.get("/subject")
def factsales_subject(
    email: str = Query(default=""),
    phone: str = Query(default=""),
    x_internal_token: str = Header(default=""),
) -> dict:
    """按主体键查本引擎的本地存储（只读）。

    回执字段：
      - ``present``：引擎本地是否还留着该主体的任何记录（猎获线索／已触达序列／退订名单）
      - ``suppressed``：该主体是否在引擎的退订名单里
      - ``contacted``：该主体是否在已触达序列里
      - ``matches``：命中明细（种类 ＋ 运行 id／记录 id／时间戳，**零 PII**）
      - ``scanned``：本次扫描面（文件数／线索数／序列数／退订条数）
      - ``subject_fingerprint``：主体键指纹（sha256 前 16 位），替代主体键本身
    """
    settings = get_settings()
    expected = (settings.factsales_hunt_internal_token or "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="FactSales internal token is not configured",
        )
    if (x_internal_token or "").strip() != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal token",
        )

    norm_email = normalize_email(email)
    norm_phone = normalize_phone(phone)
    if not norm_email and not norm_phone:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="email or phone is required",
        )

    hunt_matches, scanned = scan_hunt_files(Path(settings.hunts_dir), norm_email, norm_phone)
    db_matches, db_counts, note = scan_email_db(settings.email_db_path, norm_email)
    scanned.update(db_counts)

    matches = hunt_matches + db_matches
    suppressed = any(item.get("kind") == KIND_SUPPRESSION for item in matches)
    contacted = any(item.get("kind") == KIND_SEQUENCE for item in matches)

    payload = {
        "present": bool(matches),
        "suppressed": suppressed,
        "contacted": contacted,
        "matches": matches,
        "scanned": scanned,
        "subject_fingerprint": subject_fingerprint(norm_email, norm_phone),
    }
    if note:
        payload["note"] = note
    logger.info(
        "[FactSales] subject lookup: present=%s suppressed=%s scanned_files=%s",
        payload["present"], suppressed, scanned.get("hunt_files"),
    )
    return payload
