import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import MeituanDealMapping, PendingDealMapping, RewardType
from app.services.pass_days_parser import parse_pass_days_from_name
from app.services.card_service import get_mapping_by_deal_id


_CN_DIGITS = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100}
_VENUE_HOUR_PREFIXES = ("自习", "营业", "开放", "无人", "空间", "门店", "畅学空间")
_HOURS_RE = re.compile(
    r"(?:(?<![.\d])(\d+)个?(?:小时|[hH](?![a-zA-Z]))|([一二两三四五六七八九十百]+)个?小时)"
)


def _parse_cn_number(text: str | None) -> int | None:
    """解析常见中文正整数（如 三、十二、二十、五十、一百）。"""
    raw = (text or "").strip()
    if not raw:
        return None
    if raw in _CN_DIGITS:
        return _CN_DIGITS[raw]
    total = 0
    current = 0
    seen = False
    for ch in raw:
        if ch in _CN_DIGITS:
            if current:
                return None
            current = _CN_DIGITS[ch]
            seen = True
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if unit == 100 and total % 100 != 0:
                return None
            total += (current or 1) * unit
            current = 0
            seen = True
        else:
            return None
    val = total + current
    return val if seen and val > 0 else None


def parse_hours_from_name(name: str | None) -> int | None:
    """从团购名称提取小时数，支持阿拉伯数字/中文数字/h，并跳过「24小时自习室」等门店前缀。"""
    text = (name or "").replace(" ", "").replace("　", "")
    if not text:
        return None
    for m in _HOURS_RE.finditer(text):
        if m.group(1):
            val = int(m.group(1))
        else:
            val = _parse_cn_number(m.group(2))
        if not val or val <= 0:
            continue
        tail = text[m.end() :]
        if val == 24 and any(tail.startswith(prefix) for prefix in _VENUE_HOUR_PREFIXES):
            continue
        return val
    return None


def sync_mapping_hours_from_title(mapping: MeituanDealMapping, ticket_name: str) -> bool:
    """标题中的小时数变化或曾命中中文数字兜底(4小时)时，安全同步小时卡数值；不覆盖人工特设数值。"""
    if mapping.reward_type != RewardType.hours:
        return False
    title = (ticket_name or "").strip()
    if not title:
        return False
    new_hours = parse_hours_from_name(title)
    if not new_hours:
        return False
    old_name = (mapping.deal_name or "").strip()
    if mapping.reward_value == new_hours:
        if not old_name:
            mapping.deal_name = title
            return True
        return False
    old_hours = parse_hours_from_name(old_name)
    # 场景 A：商家在平台改了商品标题中的小时数（如 2小时 -> 3小时），且原配置与旧标题一致
    if old_name != title and old_hours is not None and old_hours == mapping.reward_value:
        mapping.deal_name = title
        mapping.reward_value = new_hours
        return True
    # 场景 B：历史中文标题（如「三小时」）曾被兜底成 4 小时，按新解析结果纠偏
    if (
        mapping.reward_value == 4
        and new_hours != 4
        and (old_hours == new_hours or not old_name)
    ):
        if not old_name:
            mapping.deal_name = title
        mapping.reward_value = new_hours
        return True
    return False


_GENERIC_UPSTREAM_TITLES = frozenset({"抖音团购", "美团团购"})


def sync_mapping_from_title(mapping: MeituanDealMapping, ticket_name: str) -> bool:
    """核销时自动刷新上游最新团购名称；小时卡同时在安全条件下同步小时数，不覆盖人工特设数值。"""
    changed = sync_mapping_hours_from_title(mapping, ticket_name)
    title = (ticket_name or "").strip()[:200]
    if not title:
        return changed
    old_name = (mapping.deal_name or "").strip()
    if old_name and title in _GENERIC_UPSTREAM_TITLES:
        return changed
    if old_name != title:
        mapping.deal_name = title
        changed = True
    return changed


def guess_reward_from_name(name: str) -> tuple[RewardType, int]:
    """根据团购名称推断权益类型（供后台待配置项及新团购自动建映射参考）。"""
    if not name:
        return RewardType.hours, 4
    norm = name.replace(" ", "").replace("　", "")
    pass_days = parse_pass_days_from_name(name)
    if "季卡" in norm or "季度卡" in norm:
        return RewardType.quarter_pass, pass_days or 90
    if "晚自习" in norm or (
        any(k in norm for k in ("上班族", "晚间", "夜")) and "月" in norm
    ):
        return RewardType.night_monthly, pass_days or 30
    if "周卡" in norm or "双周" in norm or (pass_days and "周" in norm):
        return RewardType.week_pass, pass_days or 7
    if "半年" in norm:
        return RewardType.month_pass, pass_days or 180
    if pass_days and "月" in norm:
        return RewardType.month_pass, pass_days
    if "月卡" in norm or re.search(r"\d+个?月", norm):
        return RewardType.month_pass, pass_days or 30
    if "三天" in norm or "3天" in norm:
        return RewardType.day_pass, 3
    if "日卡" in norm or "单日卡" in norm or "一天卡" in norm or "1天卡" in norm:
        return RewardType.day_pass, 1
    session_match = re.search(r"(\d+)次", norm)
    if session_match:
        return RewardType.session, int(session_match.group(1))
    if "次卡" in norm:
        cn_sess = re.search(r"([一二两三四五六七八九十百]+)次卡", norm)
        sess_val = _parse_cn_number(cn_sess.group(1)) if cn_sess else None
        return RewardType.session, sess_val or 10
    parsed_hours = parse_hours_from_name(name)
    if parsed_hours:
        return RewardType.hours, parsed_hours
    if pass_days:
        if pass_days >= 90:
            return RewardType.quarter_pass, pass_days
        if pass_days >= 28:
            return RewardType.month_pass, pass_days
        if pass_days >= 7:
            return RewardType.week_pass, pass_days
        return RewardType.day_pass, pass_days
    if "小时" in norm:
        return RewardType.hours, 4
    return RewardType.day_pass, 1


def guess_limit_per_user_from_name(name: str) -> int:
    """根据商品名判断是否「每微信用户限兑1次」（新客/限购/暑期双月等）。"""
    n = name or ""
    if "限购" in n:
        return 1
    if "新客专享" in n or "新客" in n:
        return 1
    if "暑期" in n and "双月" in n:
        return 1
    return 0


def mapping_limit_per_user(mapping: MeituanDealMapping | None, deal_name: str = "") -> int:
    """映射表优先；未配置时用商品名启发式。"""
    if mapping is not None:
        flagged = int(getattr(mapping, "limit_per_user", 0) or 0)
        if flagged > 0:
            return flagged
    return guess_limit_per_user_from_name(deal_name or (mapping.deal_name if mapping else "") or "")


def user_redeemed_deal_count(db: Session, user_id: int, deal_id: str) -> int:
    """该用户对该 deal_id 已成功核销次数。"""
    if not deal_id:
        return 0
    from app.models import MeituanOrder, MeituanOrderStatus
    from sqlalchemy import func

    return (
        db.scalar(
            select(func.count()).where(
                MeituanOrder.user_id == user_id,
                MeituanOrder.meituan_deal_id == deal_id,
                MeituanOrder.status == MeituanOrderStatus.verified,
            )
        )
        or 0
    )

def record_pending_deal(
    db: Session,
    *,
    deal_id: str,
    deal_name: str,
    platform: int,
    coupon_code: str,
    ticket_data: dict | None = None,
) -> None:
    """兑换缺映射时记录待配置 dealId（不核销券）。"""
    if get_mapping_by_deal_id(db, deal_id):
        return

    reward_type, reward_value = guess_reward_from_name(deal_name)
    row = db.scalar(
        select(PendingDealMapping).where(
            PendingDealMapping.deal_id == deal_id,
            PendingDealMapping.status == "pending",
        )
    )
    if row:
        row.deal_name = deal_name or row.deal_name
        row.last_coupon_code = coupon_code
        row.hit_count = (row.hit_count or 0) + 1
        row.ticket_snapshot = ticket_data or row.ticket_snapshot
        row.suggested_reward_type = reward_type
        row.suggested_reward_value = reward_value
    else:
        db.add(
            PendingDealMapping(
                deal_id=deal_id,
                deal_name=deal_name,
                platform=platform,
                last_coupon_code=coupon_code,
                ticket_snapshot=ticket_data,
                suggested_reward_type=reward_type,
                suggested_reward_value=reward_value,
                hit_count=1,
                status="pending",
            )
        )
    db.commit()


def resolve_pending_deal(
    db: Session,
    pending_id: int,
    *,
    store_id: int | None,
    reward_type: RewardType,
    reward_value: int | None,
    deal_name: str | None = None,
) -> MeituanDealMapping:
    pending = db.get(PendingDealMapping, pending_id)
    if not pending or pending.status != "pending":
        raise ValueError("待配置项不存在或已处理")

    store_filter = (
        MeituanDealMapping.store_id == store_id
        if store_id is not None
        else MeituanDealMapping.store_id.is_(None)
    )
    existing = db.scalar(
        select(MeituanDealMapping).where(
            MeituanDealMapping.deal_id == pending.deal_id,
            store_filter,
            MeituanDealMapping.is_active == 1,
        )
    )
    if existing:
        pending.status = "resolved"
        db.commit()
        return existing

    mapping = MeituanDealMapping(
        store_id=store_id,
        deal_id=pending.deal_id,
        deal_name=deal_name or pending.deal_name,
        reward_type=reward_type,
        reward_value=reward_value,
        platform=pending.platform or 1,
        is_active=1,
        limit_per_user=guess_limit_per_user_from_name(deal_name or pending.deal_name or ""),
    )
    db.add(mapping)
    pending.status = "resolved"
    db.commit()
    db.refresh(mapping)
    return mapping


def mark_pending_resolved_by_deal_id(db: Session, deal_id: str) -> None:
    rows = db.scalars(
        select(PendingDealMapping).where(
            PendingDealMapping.deal_id == str(deal_id),
            PendingDealMapping.status == "pending",
        )
    ).all()
    for row in rows:
        row.status = "resolved"
    if rows:
        db.commit()
