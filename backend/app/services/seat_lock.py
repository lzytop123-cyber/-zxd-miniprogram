"""所有占用座位的操作（付款、代约、换座、续时、请假顺延）统一从这里排队。"""
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.redis_client import RedisLock
from app.models import Reservation, Seat

SEAT_LOCK_EXPIRE = 10
SEAT_LOCK_WAIT = 2.0


@contextmanager
def lock_seats(
    db: Session,
    *seat_ids: int,
    reservations: Iterable[Reservation] = (),
    busy_status: int = 409,
) -> Iterator[None]:
    """锁住给定座位和这些预约当前的座位，并保证之后查到的是最新数据。

    可重复读隔离级别下，请求一开始的查询会固定一份旧快照，之后即使拿到锁也看不到别人刚付款的
    预约。所以这里先提交、结束旧快照，再依次锁座位行和预约行，此后的冲突检查才可靠。
    Redis 锁负责排队；数据库行锁保证 Redis 锁过期或失效时仍不会重复售出。
    """
    rows = sorted({r.id: r for r in reservations}.values(), key=lambda r: r.id)
    ids = sorted({*seat_ids, *(r.seat_id for r in rows)})
    busy = HTTPException(status_code=busy_status, detail="座位正在处理中，请稍后重试")
    held = []
    # 排队前先放开已持有的行锁，否则会和正持有座位锁、等着这些行的请求互相等待
    db.commit()
    try:
        for seat_id in ids:
            lock = RedisLock(f"seat_lock:{seat_id}", expire=SEAT_LOCK_EXPIRE, wait=SEAT_LOCK_WAIT)
            acquired = lock.__enter__().acquired
            held.append(lock)
            if not acquired:
                raise busy
        db.execute(select(Seat.id).where(Seat.id.in_(ids)).order_by(Seat.id).with_for_update())
        for row in rows:
            db.refresh(row, with_for_update=True)
            if row.seat_id not in ids:
                # 等锁期间已被换到别的座位
                raise busy
        yield
    except BaseException:
        db.rollback()
        raise
    finally:
        for lock in reversed(held):
            lock.__exit__(None, None, None)
