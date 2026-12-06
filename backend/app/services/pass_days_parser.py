"""从团购/卡名解析周期卡连续可用天数（建议值与旧卡修复兜底）。"""
from __future__ import annotations

import re


def _normalize_name(name: str | None) -> str:
    return (name or "").replace(" ", "").replace("　", "")


_DAY_RE = re.compile(r"(\d+)天")
_VALIDITY_PREFIXES = ("有效期", "效期")
_VALIDITY_SUFFIXES = ("有效", "内有效", "内可用", "内兑", "内使用", "内核销")


def parse_pass_days_from_name(name: str | None) -> int | None:
    """
    解析名称中的连续自然日数。
    例：9月卡→270、双月卡→60、半年卡→180、双周卡→14、90天卡→90。
    跳过「有效期180天 / 90天内有效」等卡面效期描述。
    无匹配返回 None（由调用方使用 reward_value / 默认值）。
    """
    text = _normalize_name(name)
    if not text:
        return None
    if re.search(r"双月|两个月|2个月", text):
        return 60
    if "半年" in text:
        return 180
    month_match = re.search(r"(\d+)个?月", text)
    if month_match:
        months = int(month_match.group(1))
        if months > 0:
            return months * 30
    if re.search(r"双周|两周|2周", text):
        return 14
    week_match = re.search(r"(\d+)个?周", text)
    if week_match:
        weeks = int(week_match.group(1))
        if weeks > 0:
            return weeks * 7
    for m in _DAY_RE.finditer(text):
        days = int(m.group(1))
        if days <= 1:
            continue
        head = text[: m.start()]
        tail = text[m.end() :]
        if any(head.endswith(p) for p in _VALIDITY_PREFIXES):
            continue
        if any(tail.startswith(s) for s in _VALIDITY_SUFFIXES):
            continue
        return days
    return None
