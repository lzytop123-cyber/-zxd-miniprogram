"""门店营业状态、营业日历与各店营业时间对预约的约束。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BillType, Reservation, Store, StoreCalendarDay
from app.services.store_hours import STORE_OPEN_END, STORE_OPEN_START

# 按天扣费/扣次：范围内任何一天闭店都不可约。
# 周/月/季/夜读须连续预约，只要求首日营业，否则节假日前后将无法使用。
_PER_DAY_BILL_TYPES = (BillType.hourly, BillType.daily, BillType.session)


def _label(window: tuple[time, time]) -> str:
    return f"{window[0].strftime('%H:%M')}-{window[1].strftime('%H:%M')}"


def _day_window(store: Store, row: StoreCalendarDay | None) -> tuple[time, time] | None:
    """当日可预约时段，闭店返回 None。

    开门和选时统一以 7:30-23:30 为边界，门店与日历配置只能在此范围内收窄。
    """
    if row and row.is_closed:
        return None
    opened = (row.open_time if row else None) or store.open_time or STORE_OPEN_START
    closed = (row.close_time if row else None) or store.close_time or STORE_OPEN_END
    if opened == closed:
        # 开门与关门相同（如 00:00-00:00）视为未设置
        opened, closed = STORE_OPEN_START, STORE_OPEN_END
    elif closed < opened:
        closed = STORE_OPEN_END  # 营业到午夜或次日凌晨
    window = max(opened, STORE_OPEN_START), min(closed, STORE_OPEN_END)
    return window if window[0] < window[1] else None


def _calendar(db: Session, store_id: int, first: date, last: date) -> dict[date, StoreCalendarDay]:
    rows = db.scalars(
        select(StoreCalendarDay).where(
            StoreCalendarDay.store_id == store_id,
            StoreCalendarDay.day >= first,
            StoreCalendarDay.day <= last,
        )
    ).all()
    return {row.day: row for row in rows}


def _open_store(db: Session, store_id: int) -> Store:
    store = db.get(Store, store_id)
    if not store:
        raise ValueError("门店不存在")
    if store.status != 1:
        raise ValueError("门店已停业，暂不可预约")
    return store


def validate_store_open(
    db: Session, store_id: int, bill_type: BillType, start: datetime, end: datetime
) -> tuple[time, time]:
    """校验门店未停业且预约日期营业，返回首日的营业时段。"""
    store = _open_store(db, store_id)
    first, last = start.date(), end.date()
    if bill_type not in _PER_DAY_BILL_TYPES:
        last = first
    calendar = _calendar(db, store_id, first, last)
    windows = []
    day = first
    while day <= last:
        window = _day_window(store, calendar.get(day))
        if window is None:
            raise ValueError(f"门店 {day.strftime('%m月%d日')} 不营业，请选择其他日期")
        windows.append(window)
        day += timedelta(days=1)
    return windows[0]


def apply_store_schedule(
    db: Session, store_id: int, bill_type: BillType, start: datetime, end: datetime
) -> tuple[datetime, datetime]:
    """校验营业安排，返回预约时段（单日的天卡、次卡会收窄到当日营业时间）。"""
    window = validate_store_open(db, store_id, bill_type, start, end)
    if start.date() == end.date() and bill_type in _PER_DAY_BILL_TYPES:
        opened = datetime.combine(start.date(), window[0])
        closed = datetime.combine(start.date(), window[1])
        if bill_type != BillType.hourly:
            # 小程序的天卡、次卡默认提交 7:30-23:30，按当日营业时间收窄而不是拒绝
            start, end = max(start, opened), min(end, closed)
            if start >= end:
                raise ValueError(f"所选时段不在当日营业时间 {_label(window)} 内")
        elif start < opened or end > closed:
            raise ValueError(f"当日营业时间为 {_label(window)}，请调整预约时段")
    return start, end


def validate_extension_schedule(db: Session, reservation: Reservation, new_end: datetime) -> None:
    """续时不得超过当日打烊时间。"""
    store = _open_store(db, reservation.store_id)
    day = reservation.end_time.date()
    window = _day_window(store, _calendar(db, store.id, day, day).get(day))
    if window is None:
        raise ValueError("门店当日不营业，无法续时")
    if new_end > datetime.combine(day, window[1]):
        raise ValueError(f"续时不能超过打烊时间 {window[1].strftime('%H:%M')}")
