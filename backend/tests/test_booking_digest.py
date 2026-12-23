from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import BillType, Reservation, Seat, Store, StoreCalendarDay
from app.services.booking_digest import booking_digest, summarize


def test_hour_boundaries():
    start = datetime(2026, 12, 13, 7, 30)
    stop = start + timedelta(hours=16)
    mid = start + timedelta(hours=3)
    rows = [(1, start - timedelta(hours=1), mid), (1, start, mid),
            (2, mid, stop + timedelta(hours=1))]
    result = summarize(start.date(), start, stop, 28, rows)
    assert result["hours"] == 16
    assert result["capacity"] == 448
    assert result["peak"] == 1
    assert result["peak_at"] == "07:30"
    assert summarize(start.date(), start, stop, 0, rows)["hours"] is None


def test_daily_store_scope():
    engine = create_engine("sqlite://")
    for model in (Store, Seat, Reservation, StoreCalendarDay):
        model.__table__.create(engine)
    start = datetime(2026, 12, 13, 7, 30)
    today = start.date()
    with Session(engine) as db:
        db.add(Store(id=1, name="demo"))
        db.add(StoreCalendarDay(store_id=1, day=today - timedelta(days=1), is_closed=1))
        for idx in range(1, 5):
            db.add(Seat(id=idx, store_id=2 if idx == 4 else 1, zone_id=1,
                        seat_code=str(idx), is_buffer=int(idx == 3)))
        for i, (sid, seat, pay, status) in enumerate([
                (1, 1, 1, 2), (1, 2, 0, 0), (1, 2, 1, 3), (1, 2, 2, 2),
                (1, 3, 1, 1), (2, 4, 1, 1), (2, 2, 1, 1)]):
            db.add(Reservation(order_no=str(i), user_id=1, store_id=sid, seat_id=seat,
                               start_time=start, end_time=start + timedelta(hours=4),
                               pay_status=pay, status=status, bill_type=BillType.hourly))
        db.flush()
        assert booking_digest(db, None, today) == []
        current, previous = booking_digest(db, 1, today)
        assert current["seats"] == 2
        assert current["rate"] == 12.5
        assert previous["hours"] is None
