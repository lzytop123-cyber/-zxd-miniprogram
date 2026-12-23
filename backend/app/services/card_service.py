from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    BillType,
    CardPackage,
    CardSource,
    CardType,
    MeituanDealMapping,
    PeriodCard,
    PricingRule,
    RewardType,
    Store,
)
from app.services.pass_days_parser import parse_pass_days_from_name
from app.services.store_hours import (
    OFFICE_NIGHT_BOOKING_HINT,
    OFFICE_NIGHT_USAGE_RULE,
    OFFICE_NIGHT_WEEKDAY_END,
    OFFICE_NIGHT_WEEKDAY_START,
    night_seat_block_window_for_date,
    night_window_for_date,
)

MULTI_USE_HOURLY_THRESHOLD = Decimal("50")
OFFICE_NIGHT_MAX_DAYS = 30
OFFICE_NIGHT_BILL_TYPES = frozenset({BillType.night, BillType.night_monthly})

# 卡面效期（自然日，含兑换日）。详见 app/data/deal_templates.py
HOURLY_VALIDITY_DAYS: dict[int, int] = {4: 90, 50: 180}
DEFAULT_HOURLY_VALIDITY_DAYS = 90
SESSION_VALIDITY_DAYS: dict[int, int] = {10: 90, 30: 360}
DEFAULT_SESSION_VALIDITY_DAYS = 90
DAILY_PASS_VALIDITY_DAYS = 90
MULTI_DAY_PASS_VALIDITY_DAYS = 15
WEEKLY_PASS_VALIDITY_DAYS = 90
WEEKLY_PASS_CONSECUTIVE_DAYS = 7
MONTHLY_PASS_VALIDITY_DAYS = 180
MONTHLY_PASS_CONSECUTIVE_DAYS = 30
QUARTERLY_PASS_VALIDITY_DAYS = 180
NIGHT_MONTHLY_VALIDITY_DAYS = 90
LEGACY_FIXED_USAGE_WINDOW_MAX_DAYS = 7


def validity_days_for_reward(reward_type: RewardType, value: int) -> int | None:
    """兑换后卡面效期天数（None 表示不写日期）。"""
    if reward_type == RewardType.hours:
        return HOURLY_VALIDITY_DAYS.get(value, DEFAULT_HOURLY_VALIDITY_DAYS)
    if reward_type == RewardType.session:
        return SESSION_VALIDITY_DAYS.get(value, DEFAULT_SESSION_VALIDITY_DAYS)
    if reward_type == RewardType.day_pass:
        return MULTI_DAY_PASS_VALIDITY_DAYS if value > 1 else DAILY_PASS_VALIDITY_DAYS
    if reward_type == RewardType.week_pass:
        return WEEKLY_PASS_VALIDITY_DAYS
    if reward_type == RewardType.month_pass:
        return MONTHLY_PASS_VALIDITY_DAYS
    if reward_type == RewardType.quarter_pass:
        return QUARTERLY_PASS_VALIDITY_DAYS
    if reward_type == RewardType.night_monthly:
        return NIGHT_MONTHLY_VALIDITY_DAYS
    return None


def _set_card_validity(card: PeriodCard, today: date, valid_days: int) -> None:
    card.start_date = today
    card.end_date = today + timedelta(days=valid_days - 1)


def card_validity_api_fields(card: PeriodCard, today: date | None = None) -> dict:
    """卡面效期字段，供小程序/后台展示。"""
    today = today or date.today()
    start = str(card.start_date) if card.start_date else None
    end = str(card.end_date) if card.end_date else None
    remain = (card.end_date - today).days if card.end_date else None
    if start and end:
        validity_range = f"{start} ~ {end}"
    elif end:
        validity_range = f"至 {end}"
    elif start:
        validity_range = f"{start} 起"
    else:
        validity_range = None
    return {
        "validity_range": validity_range,
        "validity_days_remaining": remain,
    }


def validate_office_night_reservation(start_time: datetime, end_time: datetime) -> None:
    """夜读/上班族月卡：须一次预约连续 30 天；每日可用时段在入座/开门时校验。"""
    if end_time <= start_time:
        raise ValueError("结束日期须晚于开始日期")
    days = (end_time.date() - start_time.date()).days + 1
    if days != OFFICE_NIGHT_MAX_DAYS:
        raise ValueError(f"夜读月卡须预约连续 {OFFICE_NIGHT_MAX_DAYS} 天")


def _normalize_card_name(name: str | None) -> str:
    return (name or "").replace(" ", "").replace("　", "")


def infer_pass_days_from_card_name(name: str | None) -> int | None:
    """从卡名解析连续天数（兜底；优先使用团购映射写入的 total_sessions）。"""
    return parse_pass_days_from_name(name)


def card_face_validity_days(card: PeriodCard) -> int | None:
    """卡面效期自然日数（含首尾）。"""
    if card.start_date and card.end_date:
        return (card.end_date - card.start_date).days + 1
    return None


def repair_monthly_pass_days_from_name(card: PeriodCard) -> bool:
    if card.card_type != CardType.monthly or is_office_night_monthly_card(card):
        return False
    parsed = infer_pass_days_from_card_name(card.card_name)
    if not parsed or card.total_sessions == parsed:
        return False
    # 映射已明确配置非默认规格时，以映射为准
    if card.total_sessions and card.total_sessions > MONTHLY_PASS_CONSECUTIVE_DAYS:
        return False
    card.total_sessions = parsed
    return True


def is_office_night_monthly_card(card: PeriodCard) -> bool:
    """上班族/晚自习月卡（含历史误发为 monthly 的同名额卡）。"""
    if card.card_type == CardType.night_monthly:
        return True
    if card.card_type != CardType.monthly:
        return False
    name = _normalize_card_name(card.card_name)
    if any(k in name for k in ("上班族", "晚自习", "夜读", "晚间月卡", "晚间学习月卡", "夜间月卡")):
        return True
    # 误发为 monthly 的夜读卡兑换时会写入 daily_start
    return card.daily_start is not None


def ensure_office_night_card_type(db: Session | None, card: PeriodCard) -> None:
    """将误发为 monthly 的上班族/夜读月卡纠正为 night_monthly。"""
    if card.card_type != CardType.monthly or not is_office_night_monthly_card(card):
        return
    card.card_type = CardType.night_monthly
    if not card.daily_start:
        card.daily_start = OFFICE_NIGHT_WEEKDAY_START
    if not card.daily_end:
        card.daily_end = OFFICE_NIGHT_WEEKDAY_END
    if db is not None:
        db.flush()


REWARD_TO_CARD: dict[RewardType, CardType] = {
    RewardType.hours: CardType.hourly,
    RewardType.day_pass: CardType.daily,
    RewardType.week_pass: CardType.weekly,
    RewardType.month_pass: CardType.monthly,
    RewardType.quarter_pass: CardType.quarterly,
    RewardType.night_monthly: CardType.night_monthly,
    RewardType.session: CardType.session,
}


def repair_misissued_card_validity(card: PeriodCard) -> bool:
    """老数据：效期被误写成预约跨度（7/30天），导致无法在效期内约满连续天数。"""
    if not card.start_date or not card.end_date or card.status != 1:
        return False
    window = (card.end_date - card.start_date).days + 1
    expected: int | None = None
    need_span = 1
    if is_office_night_monthly_card(card) or card.card_type == CardType.night_monthly:
        expected = NIGHT_MONTHLY_VALIDITY_DAYS
        need_span = OFFICE_NIGHT_MAX_DAYS
    elif card.card_type == CardType.monthly:
        expected = MONTHLY_PASS_VALIDITY_DAYS
        need_span = monthly_pass_days(card) or MONTHLY_PASS_CONSECUTIVE_DAYS
    elif card.card_type == CardType.weekly:
        expected = WEEKLY_PASS_VALIDITY_DAYS
        need_span = WEEKLY_PASS_CONSECUTIVE_DAYS
    else:
        return False
    if window >= expected:
        return False
    # 效期窗口不足以完成一次预约，或误把「连续天数」当成效期
    if window < need_span or window <= need_span + 1:
        card.end_date = card.start_date + timedelta(days=expected - 1)
        return True
    return False


def issue_period_card(
    db: Session,
    user_id: int,
    mapping: MeituanDealMapping,
    source: CardSource,
    receipt: str | None = None,
    store_id: int | None = None,
) -> PeriodCard:
    today = date.today()
    card_type = REWARD_TO_CARD.get(mapping.reward_type, CardType.custom)
    value = mapping.reward_value or 1

    card = PeriodCard(
        user_id=user_id,
        store_id=store_id or mapping.store_id,
        card_name=mapping.deal_name or mapping.reward_type.value,
        card_type=card_type,
        source=source,
        meituan_receipt=receipt,
        status=1,
    )

    if mapping.reward_type == RewardType.hours:
        hours = Decimal(str(value))
        card.remaining_hours = hours
        card.total_hours = hours
        days = validity_days_for_reward(RewardType.hours, value)
        if days:
            _set_card_validity(card, today, days)
    elif mapping.reward_type == RewardType.session:
        card.total_sessions = value
        card.remaining_sessions = value
        days = validity_days_for_reward(RewardType.session, value)
        if days:
            _set_card_validity(card, today, days)
    elif mapping.reward_type == RewardType.night_monthly:
        days = validity_days_for_reward(RewardType.night_monthly, value)
        if days:
            _set_card_validity(card, today, days)
        card.total_sessions = value or OFFICE_NIGHT_MAX_DAYS
        card.daily_start = mapping.night_start or OFFICE_NIGHT_WEEKDAY_START
        card.daily_end = mapping.night_end
    elif mapping.reward_type in (
        RewardType.day_pass,
        RewardType.week_pass,
        RewardType.month_pass,
        RewardType.quarter_pass,
    ):
        days = validity_days_for_reward(mapping.reward_type, value)
        if days:
            _set_card_validity(card, today, days)
        if mapping.reward_type == RewardType.day_pass and value > 1:
            card.total_sessions = value
        elif mapping.reward_type == RewardType.week_pass:
            card.total_sessions = value or WEEKLY_PASS_CONSECUTIVE_DAYS
        elif mapping.reward_type == RewardType.month_pass:
            card.total_sessions = value or MONTHLY_PASS_CONSECUTIVE_DAYS
        elif mapping.reward_type == RewardType.quarter_pass:
            card.total_sessions = value or 90
    else:
        _set_card_validity(card, today, 30)

    db.add(card)
    db.flush()
    return card


def _validate_reservation_within_card_period(
    card: PeriodCard,
    start_time: datetime,
    end_time: datetime,
) -> None:
    """预约整段须在卡有效期内（次卡/夜读/日卡等）。"""
    if not card.start_date and not card.end_date:
        return
    res_start = start_time.date()
    res_end = end_time.date()
    if card.start_date and res_start < card.start_date:
        raise ValueError(f"预约开始日期早于卡生效日（{card.start_date}）")
    if card.end_date and res_end > card.end_date:
        raise ValueError(f"预约结束日期超出卡有效期（{card.end_date}）")


def office_night_pass_days(card: PeriodCard) -> int:
    if not is_office_night_monthly_card(card):
        return 0
    if card.total_sessions and card.total_sessions > 1:
        return card.total_sessions
    return OFFICE_NIGHT_MAX_DAYS


def monthly_pass_days(card: PeriodCard) -> int:
    if card.card_type != CardType.monthly:
        return 0
    if card.total_sessions and card.total_sessions > 1:
        return card.total_sessions
    inferred = infer_pass_days_from_card_name(card.card_name)
    if inferred:
        return inferred
    return MONTHLY_PASS_CONSECUTIVE_DAYS


def quarterly_pass_days(card: PeriodCard) -> int:
    if card.card_type != CardType.quarterly:
        return 0
    if card.total_sessions and card.total_sessions > 1:
        return card.total_sessions
    inferred = infer_pass_days_from_card_name(card.card_name)
    if inferred:
        return inferred
    return 90


def weekly_pass_days(card: PeriodCard) -> int:
    if card.card_type != CardType.weekly:
        return 0
    if card.total_sessions and card.total_sessions > 1:
        return card.total_sessions
    inferred = infer_pass_days_from_card_name(card.card_name)
    if inferred:
        return inferred
    return WEEKLY_PASS_CONSECUTIVE_DAYS


def period_pass_days(card: PeriodCard) -> int:
    """周期卡须一次约满的连续自然日数（随团购映射 reward_value 变化）。"""
    if is_office_night_monthly_card(card) or card.card_type == CardType.night_monthly:
        return office_night_pass_days(card)
    if card.card_type == CardType.weekly:
        return weekly_pass_days(card)
    if card.card_type == CardType.monthly:
        return monthly_pass_days(card)
    if card.card_type == CardType.quarterly:
        return quarterly_pass_days(card)
    return 0


def _validate_consecutive_pass_in_validity(
    card: PeriodCard,
    start_time: datetime,
    end_time: datetime,
    span: int,
) -> None:
    """效期内须一次预约连续 span 天（三天卡、周卡）。"""
    today = date.today()
    if card.end_date and today > card.end_date:
        raise ValueError("期限卡已过期")
    days = _session_days(start_time, end_time)
    if days != span:
        raise ValueError(f"须预约连续 {span} 天")
    res_start = start_time.date()
    res_end = end_time.date()
    if card.start_date and res_start < card.start_date:
        raise ValueError(f"预约开始日期早于卡生效日（{card.start_date}）")
    if card.end_date and res_start > card.end_date:
        raise ValueError(f"须在 {card.end_date} 前开始预约")
    if card.end_date and res_end > card.end_date:
        raise ValueError(f"预约结束日期超出卡有效期（{card.end_date}）")


def _validate_booking_starts_within_validity(
    card: PeriodCard,
    start_time: datetime,
    now: datetime | None = None,
) -> None:
    """周/月/季卡：须在卡面有效期内开始预约；预约时长由套餐决定。"""
    now = now or datetime.now()
    today = now.date()
    res_start = start_time.date()
    if card.end_date and today > card.end_date:
        raise ValueError("期限卡已过期")
    if card.start_date and res_start < card.start_date:
        raise ValueError(f"预约开始日期早于卡生效日（{card.start_date}）")
    if card.end_date and res_start > card.end_date:
        raise ValueError(f"须在 {card.end_date} 前开始预约")


def is_period_card_active(card: PeriodCard, today: date | None = None) -> bool:
    """卡是否仍可用于预约（已核销/已过期/额度用尽则不可用）。"""
    if card.status != 1:
        return False
    today = today or date.today()
    if card.end_date and card.end_date < today:
        return False
    if card.card_type == CardType.hourly:
        return bool(card.remaining_hours and card.remaining_hours > 0)
    if card.card_type == CardType.session:
        return bool(card.remaining_sessions and card.remaining_sessions > 0)
    return True


def _session_days(start_time: datetime, end_time: datetime) -> int:
    return (end_time.date() - start_time.date()).days + 1


def daily_pass_days(card: PeriodCard) -> int:
    """天卡单次可用连续自然日数（如三天卡为 3，日卡为 1）。"""
    if card.card_type != CardType.daily:
        return 0
    if card.total_sessions is not None and card.total_sessions >= 1:
        return card.total_sessions
    if card.start_date and card.end_date:
        span = (card.end_date - card.start_date).days + 1
        if span <= LEGACY_FIXED_USAGE_WINDOW_MAX_DAYS:
            return span
    return 1


def _validate_daily_pass_reservation(
    card: PeriodCard,
    start_time: datetime,
    end_time: datetime,
) -> None:
    span = daily_pass_days(card)
    res_start = start_time.date()
    res_end = end_time.date()
    if span > 1 and card.start_date and card.end_date:
        window = (card.end_date - card.start_date).days + 1
        if window > LEGACY_FIXED_USAGE_WINDOW_MAX_DAYS:
            _validate_consecutive_pass_in_validity(card, start_time, end_time, span)
            return
        if res_start != card.start_date or res_end != card.end_date:
            raise ValueError(
                f"该卡须连续使用 {span} 天（{card.start_date} 至 {card.end_date}），请按完整时段预约"
            )
        return
    if _session_days(start_time, end_time) != 1:
        raise ValueError("日卡须预约单日")
    _validate_reservation_within_card_period(card, start_time, end_time)


def _reservation_hours(start_time: datetime, end_time: datetime) -> Decimal:
    return Decimal(str((end_time - start_time).total_seconds() / 3600)).quantize(Decimal("0.1"))


def hourly_allows_multi_booking(card: PeriodCard) -> bool:
    """小时卡是否支持多次预约按实际时长扣减。

    优先读取卡面显式开关 allow_multi_use；历史卡/团购卡为 NULL 时按 50 小时阈值兜底。
    """
    explicit = getattr(card, "allow_multi_use", None)
    if explicit is not None:
        return bool(explicit)
    if card.total_hours is not None:
        return card.total_hours >= MULTI_USE_HOURLY_THRESHOLD
    remaining = card.remaining_hours or Decimal(0)
    if remaining >= MULTI_USE_HOURLY_THRESHOLD:
        return True
    name = card.card_name or ""
    return "50" in name and "小时" in name


def hourly_allows_partial_use(card: PeriodCard) -> bool:
    """兼容旧名：是否多次预约扣减。"""
    return hourly_allows_multi_booking(card)


def validate_period_card_for_reservation(
    db: Session,
    card: PeriodCard,
    reservation_bill_type: BillType,
    start_time: datetime,
    end_time: datetime,
    store_id: int,
) -> None:
    repair_misissued_card_validity(card)
    if card.status != 1:
        raise ValueError("期限卡已失效")
    today = date.today()
    if card.end_date and today > card.end_date:
        raise ValueError("期限卡已过期")
    if card.store_id and card.store_id != store_id:
        raise ValueError("该卡不适用于当前门店")
    store = db.get(Store, store_id)
    if store and getattr(store, "benefits_isolated", 0):
        if not card.store_id:
            raise ValueError("该门店仅可使用本店期限卡")
        if card.store_id != store_id:
            raise ValueError("该卡不适用于当前门店")

    if card.card_type == CardType.hourly:
        if reservation_bill_type != BillType.hourly:
            raise ValueError("小时卡仅可用于按小时预约")
        if card.end_date and today > card.end_date:
            raise ValueError("小时卡已过期")
        hours = _reservation_hours(start_time, end_time)
        remaining = (card.remaining_hours or Decimal(0)).quantize(Decimal("0.1"))
        if hours <= 0:
            raise ValueError("预约时长须大于 0")
        if remaining < hours:
            raise ValueError(f"预约时长不能超过卡面余额（剩余 {remaining} 小时）")
        return

    if card.card_type == CardType.session:
        if reservation_bill_type != BillType.session:
            raise ValueError("次卡请使用「次卡」预约方式")
        if not card.remaining_sessions or card.remaining_sessions <= 0:
            raise ValueError("次卡次数已用完")
        if card.end_date and today > card.end_date:
            raise ValueError("次卡已过期")
        days = _session_days(start_time, end_time)
        if days < 1:
            raise ValueError("至少预约1天")
        if card.remaining_sessions < days:
            raise ValueError(f"次卡剩余 {card.remaining_sessions} 次，不足 {days} 天")
        _validate_reservation_within_card_period(card, start_time, end_time)
        return

    ensure_office_night_card_type(db, card)
    if is_office_night_monthly_card(card):
        if reservation_bill_type not in OFFICE_NIGHT_BILL_TYPES:
            raise ValueError("该月卡请使用「夜读」预约方式选座")
        _validate_consecutive_pass_in_validity(
            card, start_time, end_time, office_night_pass_days(card)
        )
        return

    if card.card_type == CardType.daily:
        if reservation_bill_type != BillType.daily:
            raise ValueError("天卡请使用「天卡」预约方式")
        _validate_daily_pass_reservation(card, start_time, end_time)
        return

    if card.card_type == CardType.weekly:
        if reservation_bill_type != BillType.weekly:
            raise ValueError("周卡请使用「周卡」预约方式")
        _validate_consecutive_pass_in_validity(
            card, start_time, end_time, weekly_pass_days(card)
        )
        return

    if card.card_type == CardType.monthly:
        if reservation_bill_type != BillType.monthly:
            raise ValueError("月卡请使用「月卡」预约方式")
        _validate_consecutive_pass_in_validity(
            card, start_time, end_time, monthly_pass_days(card)
        )
        return

    type_map = {
        CardType.daily: BillType.daily,
        CardType.monthly: BillType.monthly,
        CardType.weekly: BillType.weekly,
        CardType.quarterly: BillType.quarterly,
    }
    expected = type_map.get(card.card_type)
    if expected and reservation_bill_type != expected:
        if reservation_bill_type in OFFICE_NIGHT_BILL_TYPES:
            raise ValueError("该月卡请使用「夜读」预约方式选座")
        raise ValueError("期限卡类型与预约方式不匹配")
    if card.card_type == CardType.quarterly:
        if reservation_bill_type != BillType.quarterly:
            raise ValueError("季卡请使用「季卡」预约方式")
        span = quarterly_pass_days(card)
        if span > 1:
            _validate_consecutive_pass_in_validity(card, start_time, end_time, span)
        else:
            _validate_booking_starts_within_validity(card, start_time)
        return


def consume_period_card(
    db: Session,
    card: PeriodCard,
    reservation_bill_type: BillType,
    start_time: datetime,
    end_time: datetime,
    store_id: int,
) -> None:
    validate_period_card_for_reservation(
        db, card, reservation_bill_type, start_time, end_time, store_id
    )
    if card.card_type == CardType.hourly:
        if hourly_allows_multi_booking(card):
            hours = _reservation_hours(start_time, end_time)
            card.remaining_hours = (card.remaining_hours - hours).quantize(Decimal("0.1"))
        else:
            # 一次性小时卡：可约少于面额，核销后整张失效
            card.remaining_hours = Decimal("0")
    elif card.card_type == CardType.session:
        days = _session_days(start_time, end_time)
        card.remaining_sessions -= days
    elif card.card_type == CardType.daily:
        # 天卡单次预约即核销
        card.status = 0
    elif card.card_type == CardType.weekly:
        # 周卡：完成一次预约即核销
        card.status = 0
    elif is_office_night_monthly_card(card) or card.card_type == CardType.night_monthly:
        card.status = 0
    elif card.card_type == CardType.monthly:
        card.status = 0
    elif card.card_type == CardType.quarterly:
        card.status = 0
    if card.card_type == CardType.session and card.remaining_sessions <= 0:
        card.status = 0
    if card.card_type == CardType.hourly and card.remaining_hours <= 0:
        card.status = 0


def refund_period_card_consume(
    card: PeriodCard,
    reservation_bill_type: BillType,
    start_time: datetime,
    end_time: datetime,
) -> None:
    """取消预约时回滚期限卡消耗（与 consume_period_card 对应）。"""
    if card.card_type == CardType.hourly:
        if hourly_allows_multi_booking(card):
            hours = _reservation_hours(start_time, end_time)
            card.remaining_hours = ((card.remaining_hours or Decimal(0)) + hours).quantize(Decimal("0.1"))
            if card.status == 0 and card.remaining_hours > 0:
                card.status = 1
        else:
            card.remaining_hours = card.total_hours or card.remaining_hours
            card.status = 1
    elif card.card_type == CardType.session:
        days = _session_days(start_time, end_time)
        card.remaining_sessions = (card.remaining_sessions or 0) + days
        card.status = 1
    else:
        # 天/周/月/季/夜读月卡：单次预约即核销，取消后恢复可用
        card.status = 1


def get_mapping_by_deal_id(
    db: Session,
    deal_id: str,
    *,
    store_id: int | None = None,
    platform: int | None = None,
) -> MeituanDealMapping | None:
    """按 deal_id 查找有效映射：同平台下优先本店精确匹配，其次全门店通用(store_id=NULL)。"""
    key = str(deal_id or "").strip()
    if not key:
        return None
    rows = list(
        db.scalars(
            select(MeituanDealMapping)
            .where(
                MeituanDealMapping.deal_id == key,
                MeituanDealMapping.is_active == 1,
            )
            .order_by(MeituanDealMapping.id.asc())
        ).all()
    )
    if not rows:
        return None
    if platform is not None:
        same_platform = [r for r in rows if (getattr(r, "platform", None) or 1) == platform]
        if same_platform:
            rows = same_platform
    if store_id is not None:
        for r in rows:
            if r.store_id == store_id:
                return r
        for r in rows:
            if r.store_id is None:
                return r
        return rows[0]
    for r in rows:
        if r.store_id is None:
            return r
    return rows[0]


PURCHASABLE_BILL_TYPES = frozenset({
    BillType.daily,
    BillType.weekly,
    BillType.monthly,
    BillType.quarterly,
    BillType.session,
    BillType.night_monthly,
})

PURCHASABLE_CARD_TYPES = frozenset({
    CardType.hourly,
    CardType.daily,
    CardType.weekly,
    CardType.monthly,
    CardType.quarterly,
    CardType.session,
    CardType.night_monthly,
})

CARD_TYPE_TO_REWARD: dict[CardType, RewardType] = {
    CardType.hourly: RewardType.hours,
    CardType.daily: RewardType.day_pass,
    CardType.weekly: RewardType.week_pass,
    CardType.monthly: RewardType.month_pass,
    CardType.quarterly: RewardType.quarter_pass,
    CardType.night_monthly: RewardType.night_monthly,
    CardType.session: RewardType.session,
}

CARD_TYPE_TO_BILL: dict[CardType, BillType] = {
    CardType.hourly: BillType.hourly,
    CardType.daily: BillType.daily,
    CardType.weekly: BillType.weekly,
    CardType.monthly: BillType.monthly,
    CardType.quarterly: BillType.quarterly,
    CardType.session: BillType.session,
    CardType.night_monthly: BillType.night_monthly,
}

BILL_TYPE_LABELS = {
    BillType.hourly: "小时卡",
    BillType.daily: "天卡",
    BillType.weekly: "周卡",
    BillType.monthly: "月卡",
    BillType.quarterly: "季卡",
    BillType.session: "次卡",
    BillType.night_monthly: "夜读月卡",
}

CARD_TYPE_LABELS = {
    CardType.hourly: "小时卡",
    CardType.daily: "天卡",
    CardType.weekly: "周卡",
    CardType.monthly: "月卡",
    CardType.quarterly: "季卡",
    CardType.session: "次卡",
    CardType.night_monthly: "夜读月卡",
}

DEFAULT_QUOTA_BY_CARD_TYPE: dict[CardType, int] = {
    CardType.hourly: 4,
    CardType.daily: 1,
    CardType.weekly: 7,
    CardType.monthly: 30,
    CardType.quarterly: 90,
    CardType.session: 10,
    CardType.night_monthly: 30,
}

# 标准小程序套餐模板（供后台一键导入后按门店改价/上下架）
CARD_PACKAGE_TEMPLATES: tuple[dict, ...] = (
    {
        "key": "hourly_4",
        "name": "4小时畅学卡",
        "card_type": CardType.hourly,
        "price": Decimal("39.00"),
        "quota_value": 4,
        "valid_days": 90,
        "allow_multi_use": 0,
        "badge": "体验推荐",
        "remark": "全区域通用，可约 ≤4 小时，一次性核销",
        "sort_order": 10,
    },
    {
        "key": "hourly_50",
        "name": "50小时分次卡",
        "card_type": CardType.hourly,
        "price": Decimal("299.00"),
        "quota_value": 50,
        "valid_days": 180,
        "allow_multi_use": 1,
        "badge": "备考热选",
        "is_featured": 1,
        "remark": "180 天内可多次预约，按实际学习时长扣减",
        "sort_order": 20,
    },
    {
        "key": "daily_1",
        "name": "全日畅学日卡",
        "card_type": CardType.daily,
        "price": Decimal("58.00"),
        "quota_value": 1,
        "valid_days": 90,
        "allow_multi_use": 0,
        "badge": None,
        "remark": "全天不限时，效期内预约一次即核销",
        "sort_order": 30,
    },
    {
        "key": "daily_3",
        "name": "连续三天卡",
        "card_type": CardType.daily,
        "price": Decimal("128.00"),
        "quota_value": 3,
        "valid_days": 15,
        "allow_multi_use": 0,
        "badge": "短期冲刺",
        "remark": "15 天效期内须一次预约连续 3 天",
        "sort_order": 40,
    },
    {
        "key": "session_10",
        "name": "10次畅学卡",
        "card_type": CardType.session,
        "price": Decimal("388.00"),
        "quota_value": 10,
        "valid_days": 90,
        "allow_multi_use": 0,
        "badge": "灵活打卡",
        "remark": "按自然日扣次，有效期内可多次预约",
        "sort_order": 50,
    },
    {
        "key": "session_30",
        "name": "30次畅学卡",
        "card_type": CardType.session,
        "price": Decimal("998.00"),
        "quota_value": 30,
        "valid_days": 360,
        "allow_multi_use": 0,
        "badge": "全年通用",
        "remark": "360 天效期，按自然日扣次",
        "sort_order": 60,
    },
    {
        "key": "weekly_7",
        "name": "通坐周卡",
        "card_type": CardType.weekly,
        "price": Decimal("168.00"),
        "quota_value": 7,
        "valid_days": 90,
        "allow_multi_use": 0,
        "badge": None,
        "remark": "90 天效期内须一次预约连续 7 天",
        "sort_order": 70,
    },
    {
        "key": "monthly_30",
        "name": "通坐月卡",
        "card_type": CardType.monthly,
        "price": Decimal("498.00"),
        "quota_value": 30,
        "valid_days": 180,
        "allow_multi_use": 0,
        "badge": "备考热选",
        "remark": "180 天效期内须一次预约连续 30 天",
        "sort_order": 80,
    },
    {
        "key": "night_monthly_30",
        "name": "上班族夜读月卡",
        "card_type": CardType.night_monthly,
        "price": Decimal("298.00"),
        "quota_value": 30,
        "valid_days": 90,
        "allow_multi_use": 0,
        "badge": "下班充电",
        "remark": OFFICE_NIGHT_USAGE_RULE,
        "sort_order": 90,
    },
    {
        "key": "quarterly_90",
        "name": "通坐季卡",
        "card_type": CardType.quarterly,
        "price": Decimal("1298.00"),
        "quota_value": 90,
        "valid_days": 180,
        "allow_multi_use": 0,
        "badge": "长线备考",
        "remark": "180 天效期内须一次预约连续 90 天",
        "sort_order": 100,
    },
)


def effective_package_valid_days(
    card_type: CardType,
    quota_value: int,
    valid_days: int | None,
) -> int | None:
    if valid_days is not None and valid_days > 0:
        return int(valid_days)
    reward_type = CARD_TYPE_TO_REWARD.get(card_type)
    if not reward_type:
        return None
    return validity_days_for_reward(reward_type, quota_value or 1)


def validate_package_spec(
    card_type: CardType,
    quota_value: int,
    valid_days: int | None,
) -> None:
    if card_type not in PURCHASABLE_CARD_TYPES:
        raise ValueError("不支持的套餐卡类型")
    if quota_value < 1:
        raise ValueError("套餐额度须大于 0")
    if valid_days is not None and valid_days < 1:
        raise ValueError("卡面效期天数须大于 0")
    is_consecutive = card_type in (
        CardType.weekly,
        CardType.monthly,
        CardType.quarterly,
        CardType.night_monthly,
    ) or (card_type == CardType.daily and quota_value > 1)
    if is_consecutive and valid_days is not None and valid_days < quota_value:
        raise ValueError(f"卡面效期（{valid_days} 天）不能小于连续使用天数（{quota_value} 天）")


def _reward_from_pricing_rule(rule) -> tuple[RewardType, int]:
    bt = rule.bill_type
    if bt == BillType.daily:
        return RewardType.day_pass, rule.valid_days or 1
    if bt == BillType.weekly:
        return RewardType.week_pass, rule.valid_days or 7
    if bt == BillType.monthly:
        return RewardType.month_pass, rule.valid_days or 30
    if bt == BillType.quarterly:
        return RewardType.quarter_pass, rule.valid_days or 90
    if bt == BillType.session:
        return RewardType.session, rule.valid_days or 10
    if bt == BillType.night_monthly:
        return RewardType.night_monthly, rule.valid_days or 30
    raise ValueError("该套餐不支持在线购买")


def issue_period_card_from_package(
    db: Session,
    user_id: int,
    store_id: int,
    pkg: CardPackage,
    receipt: str | None = None,
) -> PeriodCard:
    from types import SimpleNamespace

    reward_type = CARD_TYPE_TO_REWARD.get(pkg.card_type)
    if not reward_type:
        raise ValueError("该套餐不支持在线购买")
    quota = pkg.quota_value or DEFAULT_QUOTA_BY_CARD_TYPE.get(pkg.card_type, 1)
    label = CARD_TYPE_LABELS.get(pkg.card_type, pkg.card_type.value)
    deal_name = (pkg.name or label).strip() or label
    mapping = SimpleNamespace(
        deal_name=deal_name,
        reward_type=reward_type,
        reward_value=quota,
        store_id=store_id,
        night_start=pkg.night_start,
        night_end=pkg.night_end,
    )
    card = issue_period_card(
        db,
        user_id,
        mapping,
        CardSource.purchase,
        receipt=receipt,
        store_id=store_id,
    )
    if pkg.card_type == CardType.hourly:
        card.allow_multi_use = 1 if pkg.allow_multi_use else 0
    if pkg.valid_days and pkg.valid_days > 0:
        _set_card_validity(card, card.start_date or date.today(), pkg.valid_days)
    db.flush()
    return card


def backfill_card_packages_from_pricing(db: Session) -> int:
    """首次升级平滑迁移：当 card_packages 为空时，将存量可购 pricing_rules 转为初始套餐。"""
    has_any = db.scalar(select(CardPackage.id).limit(1))
    if has_any is not None:
        return 0
    rules = db.scalars(
        select(PricingRule)
        .where(PricingRule.bill_type.in_(list(PURCHASABLE_BILL_TYPES)))
        .order_by(PricingRule.store_id, PricingRule.sort_order, PricingRule.id)
    ).all()
    if not rules:
        return 0

    bill_to_card = {
        BillType.daily: CardType.daily,
        BillType.weekly: CardType.weekly,
        BillType.monthly: CardType.monthly,
        BillType.quarterly: CardType.quarterly,
        BillType.session: CardType.session,
        BillType.night_monthly: CardType.night_monthly,
    }
    created = 0
    for rule in rules:
        card_type = bill_to_card.get(rule.bill_type)
        if not card_type:
            continue
        quota = rule.valid_days or DEFAULT_QUOTA_BY_CARD_TYPE.get(card_type, 1)
        default_label = CARD_TYPE_LABELS.get(card_type, card_type.value)
        if card_type == CardType.session:
            name = f"{quota}次卡"
        elif card_type == CardType.daily and quota > 1:
            name = f"{quota}天卡"
        else:
            name = default_label
        db.add(
            CardPackage(
                store_id=rule.store_id,
                name=name,
                card_type=card_type,
                price=rule.price,
                quota_value=quota,
                valid_days=effective_package_valid_days(card_type, quota, None),
                allow_multi_use=0,
                night_start=rule.night_start,
                night_end=rule.night_end,
                remark=rule.remark,
                sort_order=rule.sort_order,
                is_active=rule.is_active,
            )
        )
        created += 1
    db.flush()
    return created


def issue_period_card_from_pricing(
    db: Session,
    user_id: int,
    store_id: int,
    rule,
    receipt: str | None = None,
) -> PeriodCard:
    from types import SimpleNamespace

    reward_type, reward_value = _reward_from_pricing_rule(rule)
    label = BILL_TYPE_LABELS.get(rule.bill_type, rule.bill_type.value)
    deal_name = (rule.remark or label).strip() or label
    mapping = SimpleNamespace(
        deal_name=deal_name,
        reward_type=reward_type,
        reward_value=reward_value,
        store_id=store_id,
        night_start=rule.night_start,
        night_end=rule.night_end,
    )
    return issue_period_card(
        db,
        user_id,
        mapping,
        CardSource.purchase,
        receipt=receipt,
        store_id=store_id,
    )


def fulfill_card_purchase(db: Session, order, *, success_time: str | None = None) -> PeriodCard:
    """支付成功后发卡（幂等）。优先按 package_id 发卡，兼容旧 pricing_rule_id 订单。"""
    # 微信回调与客户端主动确认可能同时到达：锁定订单并重读，后到者直接返回已发的卡。
    db.refresh(order, with_for_update=True)
    if order.period_card_id:
        # 加锁读取，避免 MySQL 可重复读快照看不到另一请求刚提交的卡而重复发卡
        card = db.scalar(
            select(PeriodCard).where(PeriodCard.id == order.period_card_id).with_for_update()
        )
        if card:
            return card

    card: PeriodCard | None = None
    if getattr(order, "package_id", None):
        pkg = db.get(CardPackage, order.package_id)
        if not pkg:
            raise ValueError("套餐商品不存在")
        card = issue_period_card_from_package(
            db,
            order.user_id,
            order.store_id,
            pkg,
            receipt=order.order_no,
        )
    else:
        rule = db.get(PricingRule, order.pricing_rule_id) if order.pricing_rule_id else None
        if not rule:
            raise ValueError("定价规则不存在")
        card = issue_period_card_from_pricing(
            db,
            order.user_id,
            order.store_id,
            rule,
            receipt=order.order_no,
        )
    order.period_card_id = card.id
    order.pay_status = 1
    from app.services.receipts import payment_time
    order.paid_at = payment_time(success_time)
    return card
