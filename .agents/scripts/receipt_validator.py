#!/usr/bin/env python3
"""Shared approval receipt parser and validator for governance gates."""
import datetime
import re

REQUIRED_FIELDS = ("category", "targets", "impact", "rollback", "approver", "date")
CATEGORIES = ("deletion", "protected-change", "dependency", "gate-change", "eval-waiver")
BANNED_APPROVERS = {
    "",
    "agent",
    "ai",
    "self",
    "bot",
    "assistant",
    "auto",
    "claude",
    "codebuddy",
    "antigravity",
}


def parse_receipt_text(text):
    fields = {}
    for line in (text or "").splitlines():
        m = re.match(r"^\s*([a-z_]+)\s*:\s*(.+?)\s*$", line)
        if m:
            fields[m.group(1)] = m.group(2)
    return fields


def normalize_target_token(tok):
    cleaned = tok.strip().strip("`'\"()[]").replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def parse_target_tokens(targets_val):
    tokens = []
    for part in re.split(r"[\s,;]+", str(targets_val or "")):
        norm = normalize_target_token(part)
        if norm:
            tokens.append(norm)
    return tokens


def target_covered(req_path, target_tokens):
    req = normalize_target_token(req_path)
    for tok in target_tokens:
        if tok == req:
            return True
        if tok.endswith("/") and req.startswith(tok):
            return True
    return False


def validate_receipt_fields(
    fields,
    expected_category,
    required_targets=None,
    require_expires=False,
):
    req_keys = list(REQUIRED_FIELDS) + (["expires_at"] if require_expires else [])
    missing = [k for k in req_keys if not str(fields.get(k) or "").strip()]
    if missing:
        return False, "收据缺字段：%s" % ",".join(missing)

    cat = str(fields.get("category") or "").strip()
    if cat not in CATEGORIES:
        return False, "收据 category 非法：%s" % cat
    if expected_category and cat != expected_category:
        return False, "收据 category 须为 %s，当前：%s" % (expected_category, cat)

    approver = str(fields.get("approver") or "").strip().lower()
    if approver in BANNED_APPROVERS:
        return False, "收据 approver 必须为人类用户或工单号，禁止自签：%s" % (fields.get("approver") or "(空)")

    date_str = str(fields.get("date") or "").strip()
    try:
        datetime.date.fromisoformat(date_str)
    except ValueError:
        return False, "收据 date 非合法 ISO 日期：%s" % date_str

    expires_str = str(fields.get("expires_at") or "").strip()
    if expires_str:
        try:
            exp = datetime.date.fromisoformat(expires_str)
            if datetime.date.today() > exp:
                return False, "收据已过期（expires_at=%s）" % expires_str
        except ValueError:
            return False, "收据 expires_at 非合法 ISO 日期：%s" % expires_str

    if required_targets:
        tokens = parse_target_tokens(fields.get("targets", ""))
        uncovered = [r for r in required_targets if not target_covered(r, tokens)]
        if uncovered:
            return False, "收据 targets 未覆盖目标路径：%s" % ",".join(uncovered[:6])

    return True, "ok"
