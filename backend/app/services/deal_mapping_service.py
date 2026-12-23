import re
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import (
    MeituanDealMapping,
    MeituanOrder,
    MeituanOrderStatus,
    PendingDealMapping,
    RewardType,
)
from app.services.pass_days_parser import _normalize_name, parse_pass_days_from_name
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


_GENERIC_UPSTREAM_TITLES = frozenset({"抖音团购", "美团团购"})


def refresh_mapping_title(mapping: MeituanDealMapping, ticket_name: str) -> bool:
    """更新团购名称，不改动权益。名称里的天数、次数等变了时标为未核对，提醒店长看一眼。"""
    title = (ticket_name or "").strip()[:200]
    old_name = (mapping.deal_name or "").strip()
    if not title or old_name == title or (old_name and title in _GENERIC_UPSTREAM_TITLES):
        return False
    if old_name and guess_reward_from_name(old_name) != guess_reward_from_name(title):
        mapping.confirmed_at = None
    mapping.deal_name = title
    return True


# 赠送、任选、周年等写法里的数字不是卡的天数，交给店长填
_AMBIGUOUS_NAME = re.compile(r"[赠送]|加\d|天内|周年|半日|半天")


def guess_reward_from_name(name: str | None) -> tuple[RewardType, int] | None:
    """按团购名称识别权益，只用来给店长预填和提示，不能直接用来发卡。认不准时返回 None。"""
    norm = (name or "").replace(" ", "").replace("　", "")
    # 「90天内有效」说的是券的有效期，不影响识别
    if not norm or _AMBIGUOUS_NAME.search(re.sub(r"\d+天内(?:有效|可用|兑|使用|核销)", "", norm)):
        return None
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
    cn_sess = re.search(r"([一二两三四五六七八九十百]+)次卡", norm)
    sess_val = _parse_cn_number(cn_sess.group(1)) if cn_sess else None
    if sess_val:
        return RewardType.session, sess_val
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
    return None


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


def mapping_limit_per_user(mapping: MeituanDealMapping, deal_name: str = "") -> int:
    """店长核对过的以映射为准；没核对过的旧映射仍用商品名兜底。"""
    flagged = int(mapping.limit_per_user or 0)
    if flagged > 0 or mapping.confirmed_at:
        return flagged
    return guess_limit_per_user_from_name(deal_name or mapping.deal_name or "")


def user_redeemed_deal_count(db: Session, user_id: int, deal_ids: list[str | None]) -> int:
    """该用户已成功核销这个团购的次数；换过通道的团购要带上旧 deal_id。"""
    ids = [d for d in deal_ids if d]
    if not ids:
        return 0
    return (
        db.scalar(
            select(func.count()).where(
                MeituanOrder.user_id == user_id,
                MeituanOrder.meituan_deal_id.in_(ids),
                MeituanOrder.status == MeituanOrderStatus.verified,
            )
        )
        or 0
    )


def configured_mapping(db: Session, *, platform: int, deal_id: str, store_id: int) -> MeituanDealMapping | None:
    """本店能用的映射：本店专属或全门店通用。"""
    mapping = get_mapping_by_deal_id(db, deal_id, store_id=store_id, platform=platform)
    return mapping if mapping and mapping.store_id in (None, store_id) else None


def ticket_group_id(ticket_data: dict | None) -> str | None:
    """验券结果里比 deal_id 高一级的编号：美团的团购 ID、抖音的商品 ID。"""
    data = ticket_data or {}
    return str(data.get("dealGroupId") or data.get("product_id") or "").strip() or None


def adopt_group_mapping(
    db: Session, *, platform: int, store_id: int, deal_id: str, group_id: str | None, title: str
) -> MeituanDealMapping | None:
    """店长提前建卡时填的可能是商家后台显示的上一级编号，验券返回的却是套餐编号。

    第一次遇到时把映射换成实际编号，不提交事务。一个团购可能有几个套餐，下面几种情况不自动沿用，
    留给店长确认：映射没核对过、原编号已经实际兑换过、名称里的权益与建卡时不一致。
    """
    if not group_id or group_id == deal_id:
        return None
    mapping = configured_mapping(db, platform=platform, deal_id=group_id, store_id=store_id)
    if mapping is None or not mapping.confirmed_at:
        return None
    used = db.scalar(
        select(MeituanOrder.id).where(MeituanOrder.meituan_deal_id == group_id).limit(1)
    )
    expected = (None, (mapping.reward_type, mapping.reward_value), guess_reward_from_name(mapping.deal_name))
    if used or guess_reward_from_name(title) not in expected:
        return None
    mapping.previous_deal_id = group_id
    mapping.deal_id = deal_id
    db.flush()
    return mapping


def _prefill(db: Session, *, platform: int, deal_id: str, group_id: str | None, title: str) -> dict:
    """给待确认团购预填权益：优先沿用现有映射，其次按名称识别，都不行就留空。"""
    rows = db.scalars(
        select(MeituanDealMapping).where(
            MeituanDealMapping.platform == platform, MeituanDealMapping.is_active == 1
        )
    ).all()
    name = _normalize_name(title)
    # 依次比对：别的门店配过同一个团购；换通道后编号不同，但团购组 ID 或名称相同
    for same_deal in (
        lambda m: m.deal_id == deal_id,
        lambda m: group_id and m.deal_id == group_id,
        lambda m: name and _normalize_name(m.deal_name) == name,
    ):
        matches = [m for m in rows if same_deal(m)]
        if matches:
            break
    if matches and len({(m.reward_type, m.reward_value) for m in matches}) == 1:
        found = matches[0]
        return {
            "suggested_reward_type": found.reward_type,
            "suggested_reward_value": found.reward_value,
            "suggestion_from": "existing",
            "previous_deal_id": found.deal_id,
        }
    guess = guess_reward_from_name(title)
    return {
        "suggested_reward_type": guess[0] if guess else None,
        "suggested_reward_value": guess[1] if guess else None,
        "suggestion_from": "name" if guess else None,
        "previous_deal_id": None,
    }


def pending_store_filter(store_id: int):
    """本店的待确认项；store_id 为空的是旧版留下的，不分门店。"""
    return or_(PendingDealMapping.store_id == store_id, PendingDealMapping.store_id.is_(None))


def count_pending_deals(db: Session, store_id: int | None = None) -> int:
    """待确认的团购数；同一个团购在几家店都待确认时只算一个。"""
    query = select(PendingDealMapping.platform, PendingDealMapping.deal_id).where(
        PendingDealMapping.status == "pending"
    )
    if store_id:
        query = query.where(pending_store_filter(store_id))
    return db.scalar(select(func.count()).select_from(query.distinct().subquery())) or 0


def record_pending_deal(
    db: Session,
    *,
    deal_id: str,
    deal_name: str,
    platform: int,
    store_id: int,
    group_id: str | None = None,
    price=None,
    coupon_code: str | None = None,
    ticket_data: dict | None = None,
) -> PendingDealMapping | None:
    """登记本店一个等店长确认的团购，不提交事务。

    coupon_code 不为空表示有顾客正在兑换：即使店长忽略过这个团购也重新列出来。
    """
    row = db.scalar(
        select(PendingDealMapping)
        .where(
            PendingDealMapping.deal_id == deal_id,
            PendingDealMapping.platform == platform,
            PendingDealMapping.status.in_(["pending", "dismissed"]),
            pending_store_filter(store_id),
        )
        .order_by(PendingDealMapping.status.desc(), PendingDealMapping.id)
    )
    if row is not None and row.status == "dismissed" and not coupon_code:
        return None
    if row is None:
        row = PendingDealMapping(deal_id=deal_id, platform=platform, store_id=store_id, hit_count=0)
        db.add(row)
    row.status = "pending"
    title = (deal_name or "").strip()[:200]
    if title and not (row.deal_name and title in _GENERIC_UPSTREAM_TITLES):
        row.deal_name = title
    for key, value in _prefill(
        db, platform=platform, deal_id=deal_id, group_id=group_id, title=row.deal_name or ""
    ).items():
        setattr(row, key, value)
    if price is not None:
        row.price = Decimal(str(price))
    if coupon_code:
        row.last_coupon_code = coupon_code[:50]
        row.hit_count = (row.hit_count or 0) + 1
    if ticket_data:
        row.ticket_snapshot = ticket_data
    db.flush()
    return row


def resolve_pending_deal(
    db: Session,
    pending: PendingDealMapping,
    *,
    store_id: int | None,
    reward_type: RewardType,
    reward_value: int,
    limit_per_user: int,
    deal_name: str | None = None,
) -> MeituanDealMapping:
    """按店长确认的权益生成（或更新）映射，不提交事务。"""
    mapping = db.scalar(
        select(MeituanDealMapping).where(
            MeituanDealMapping.deal_id == pending.deal_id,
            MeituanDealMapping.platform == (pending.platform or 1),
            MeituanDealMapping.is_active == 1,
            MeituanDealMapping.store_id == store_id
            if store_id is not None
            else MeituanDealMapping.store_id.is_(None),
        )
    )
    if mapping is None:
        mapping = MeituanDealMapping(
            store_id=store_id, deal_id=pending.deal_id, platform=pending.platform or 1, is_active=1
        )
        db.add(mapping)
    mapping.deal_name = (deal_name or pending.deal_name or "")[:200] or None
    mapping.reward_type = reward_type
    mapping.reward_value = reward_value
    mapping.limit_per_user = limit_per_user
    mapping.confirmed_at = datetime.now()
    if pending.previous_deal_id and pending.previous_deal_id != pending.deal_id:
        mapping.previous_deal_id = pending.previous_deal_id
        previous = get_mapping_by_deal_id(
            db, pending.previous_deal_id, store_id=store_id, platform=pending.platform or 1
        )
        if previous and previous.reward_type == reward_type:
            # 晚自习卡的可用时段跟着旧映射走
            mapping.night_start, mapping.night_end = previous.night_start, previous.night_end
    mark_pending_resolved(db, platform=pending.platform or 1, deal_id=pending.deal_id, store_id=store_id)
    db.flush()
    return mapping


def mark_pending_resolved(db: Session, *, platform: int, deal_id: str, store_id: int | None) -> None:
    """映射生效后清掉对应的待确认项；只给一家店配置时，其他店的待确认项保留。"""
    query = select(PendingDealMapping).where(
        PendingDealMapping.deal_id == str(deal_id),
        PendingDealMapping.platform == platform,
        PendingDealMapping.status == "pending",
    )
    if store_id is not None:
        query = query.where(pending_store_filter(store_id))
    for row in db.scalars(query).all():
        row.status = "resolved"
