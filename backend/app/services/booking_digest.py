"""Read-only reservation totals for the selected store, in local business time."""
from datetime import datetime, timedelta

from sqlalchemy import select

from app.models import Reservation, Seat, Store, StoreCalendarDay
from app.services.store_hours import STORE_OPEN_END, STORE_OPEN_START


def summarize(day, start, end, seats, rows):
    result = {"date": day.isoformat(), "seats": seats, "hours": None}
    if end <= start or not seats:
        return result
    occupied = {}
    seconds = 0
    events = {}
    for seat, begin, finish in rows:
        begin, finish = max(begin, start), min(finish, end)
        if finish > begin:
            occupied.setdefault(seat, []).append((begin, finish))
    for intervals in occupied.values():
        cursor = start
        for left, right in sorted(intervals):
            left = max(left, cursor)
            if right <= left:
                continue
            seconds += (right - left).total_seconds()
            events[left] = events.get(left, 0) + 1
            events[right] = events.get(right, 0) - 1
            cursor = right
    peak = current = 0
    peak_at = None
    for moment, delta in sorted(events.items()):
        current += delta
        if current > peak:
            peak, peak_at = current, moment.strftime("%H:%M")
    capacity = (end - start).total_seconds() * seats
    result.update(hours=round(seconds / 3600, 2), capacity=round(capacity / 3600, 2),
                  rate=round(seconds * 100 / capacity, 2), peak=peak, peak_at=peak_at)
    return result


def booking_digest(db, store_id, today):
    if not store_id:
        return []
    store = db.execute(select(Store.open_time, Store.close_time).where(Store.id == store_id)).first()
    if not store:
        return []
    yesterday = today - timedelta(days=1)
    calendar = {d.day: d for d in db.scalars(select(StoreCalendarDay).where(
        StoreCalendarDay.store_id == store_id, StoreCalendarDay.day.in_([today, yesterday])
    ))}
    seat_ids = list(db.scalars(select(Seat.id).where(
        Seat.store_id == store_id, Seat.is_buffer == 0, Seat.status == 1
    )))
    rows = db.execute(select(Reservation.seat_id, Reservation.start_time, Reservation.end_time).where(
        Reservation.store_id == store_id, Reservation.seat_id.in_(seat_ids),
        Reservation.pay_status == 1, Reservation.status.in_([0, 1, 2]),
        Reservation.start_time < datetime.combine(today + timedelta(days=1), datetime.min.time()),
        Reservation.end_time > datetime.combine(yesterday, datetime.min.time()),
    )).all()
    reports = []
    for day in (today, yesterday):
        rule = calendar.get(day)
        start = datetime.combine(day, (rule and rule.open_time) or store.open_time or STORE_OPEN_START)
        end = datetime.combine(day, (rule and rule.close_time) or store.close_time or STORE_OPEN_END)
        if rule and rule.is_closed:
            end = start
        reports.append(summarize(day, start, end, len(seat_ids), rows))
    return reports
