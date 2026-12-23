"""线上用 SQLite：它会忽略 FOR UPDATE，这里用真实文件和多线程验证写锁真的让请求排队。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker

from app.api.routes import card, reservation as routes, user as user_routes
from app.core import redis_client
from app.db.session import Base, take_sqlite_write_lock
from app.models import (
    BillType, CardPackage, CardPurchaseOrder, CardType, Coupon, PayType, PeriodCard, PricingRule, Reservation, Seat,
    Store, StudyStat, User, WalletLog, WechatSubscription, Zone,
)
from app.schemas.user import PointRedeemRequest
from app.services import booking, subscribe_notify
from app.services.reservation_cancel import cancel_reservation
from app.services.wechat_pay import WechatPayService

WORKERS = 5


@pytest.fixture()
def Session(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'live.db'}", connect_args={"check_same_thread": False, "timeout": 20}, pool_size=10
    )
    event.listen(engine, "before_execute", take_sqlite_write_lock)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(redis_client, "_redis_client", redis_client.MemoryRedis())
    factory = sessionmaker(bind=engine, autoflush=False)
    with factory() as db:
        user = User(openid="lite", nickname="用户", balance=Decimal("100"), total_points=50)
        store = Store(name="测试店", status=1)
        db.add_all([user, store])
        db.flush()
        zone = Zone(store_id=store.id, name="测试区")
        db.add(zone)
        db.flush()
        db.add_all([Seat(store_id=store.id, zone_id=zone.id, seat_code=str(i + 1), status=1) for i in range(WORKERS)])
        db.commit()
    yield factory
    engine.dispose()


def _order(Session, seat=1, **extra):
    start = datetime.now().replace(microsecond=0) + timedelta(days=1)
    values = dict(
        order_no=f"L{seat}", user_id=1, store_id=1, seat_id=seat, bill_type=BillType.hourly, start_time=start,
        end_time=start + timedelta(hours=3), original_price=Decimal("30"), final_price=Decimal("30"),
        pay_type=PayType.balance, pay_status=1, status=0,
    )
    with Session() as db:
        order = Reservation(**{**values, **extra})
        db.add(order)
        db.commit()
        return order.id


def _at_once(Session, action):
    """各用一个会话，先都读到旧数据，再同时执行。"""
    barrier = Barrier(WORKERS)

    def run(index):
        with Session() as db:
            user = db.get(User, 1)
            barrier.wait()
            try:
                return action(db, user, index)
            except (HTTPException, ValueError) as exc:
                return exc

    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(run, range(WORKERS)))


def test_repeated_cancel_refunds_once(Session):
    order_id = _order(Session)
    _at_once(Session, lambda db, user, _: cancel_reservation(db, db.get(Reservation, order_id), user, "用户取消"))
    with Session() as db:
        assert db.get(User, 1).balance == Decimal("130")
        assert db.scalar(select(func.count(WalletLog.id))) == 1


def test_one_card_cannot_pay_more_hours_than_it_has(Session):
    today = date.today()
    with Session() as db:
        db.add(PeriodCard(
            user_id=1, store_id=1, card_type=CardType.hourly, card_name="小时卡", start_date=today,
            end_date=today + timedelta(days=30), status=1, total_hours=7, remaining_hours=7, allow_multi_use=1,
        ))
        db.commit()
    ids = [_order(Session, seat=i + 1, pay_status=0, pay_type=None) for i in range(WORKERS)]

    def pay(db, user, index):
        order, period_card = db.get(Reservation, ids[index]), db.get(PeriodCard, 1)
        db.refresh(period_card, with_for_update=True)
        routes.consume_period_card(db, period_card, order.bill_type, order.start_time, order.end_time, 1)
        order.pay_status = 1
        db.commit()

    _at_once(Session, pay)
    with Session() as db:
        paid = db.scalar(select(func.count(Reservation.id)).where(Reservation.pay_status == 1))
        assert (paid, db.get(PeriodCard, 1).remaining_hours) == (2, 1)


def test_points_buy_one_coupon(Session):
    _at_once(Session, lambda db, user, _: user_routes.redeem_points(PointRedeemRequest(tier_code="coupon_5"), user, db))
    with Session() as db:
        assert db.scalar(select(func.count(Coupon.id))) == 1
        assert db.get(User, 1).total_points == 0


def test_repeated_checkout_counts_study_time_once(Session):
    now = datetime.now()
    order_id = _order(
        Session, status=1, start_time=now - timedelta(hours=2), check_in_time=now - timedelta(minutes=65),
        end_time=now + timedelta(hours=1),
    )
    results = _at_once(Session, lambda db, user, _: routes.checkout(order_id, user, db))
    assert sum(not isinstance(r, Exception) for r in results) == 1
    with Session() as db:
        assert db.scalar(select(func.sum(StudyStat.total_minutes))) == 65
        assert db.get(User, 1).total_points == 56


def _assert_writable(Session):
    """另开一个连接能马上写入，说明调用方没有占着写锁。"""
    with Session() as other:
        other.connection().exec_driver_sql("PRAGMA busy_timeout = 0")
        other.get(Store, 1).address = str(datetime.now())
        other.commit()
        other.connection().exec_driver_sql("PRAGMA busy_timeout = 20000")


def test_write_lock_is_released_while_waiting_for_wechat(Session, monkeypatch):
    sent = []

    async def send(**kwargs):
        _assert_writable(Session)
        sent.append(kwargs["openid"])

    monkeypatch.setattr(subscribe_notify.settings, "wx_subscribe_checkout_tmpl_id", "T")
    monkeypatch.setattr(subscribe_notify.WechatService, "send_subscribe_message", send)
    now = datetime.now()
    order_id = _order(
        Session, status=1, start_time=now - timedelta(hours=3), check_in_time=now - timedelta(hours=3),
        end_time=now - timedelta(minutes=1),
    )
    with Session() as db:
        db.add(WechatSubscription(user_id=1, tmpl_id="T", status=1))
        db.commit()
        assert booking.finalize_expired_reservation(db, db.get(Reservation, order_id), now)
        db.commit()
    assert sent == ["lite"]


@pytest.mark.parametrize("wechat_ok", [True, False])
def test_card_purchase_does_not_hold_the_lock_while_ordering(Session, wechat_ok):
    with Session() as db:
        db.add(CardPackage(
            store_id=1, name="月卡", card_type=CardType.monthly, price=Decimal("300"), quota_value=30, valid_days=30,
            is_active=1,
        ))
        db.commit()

    def create(order_no, *args, **kwargs):
        _assert_writable(Session)
        if not wechat_ok:
            raise RuntimeError("微信没有响应")
        return {"package": "prepay_id=x"}

    body = card.CardPurchaseRequest(store_id=1, package_id=1, pay_type="wechat")
    with Session() as db, patch.object(WechatPayService, "create_jsapi_order", create):
        if wechat_ok:
            card.purchase_card(body, db.get(User, 1), db)
        else:
            with pytest.raises(HTTPException) as error:
                card.purchase_card(body, db.get(User, 1), db)
            assert error.value.status_code == 502
    with Session() as db:
        assert db.scalar(select(func.count(CardPurchaseOrder.id))) == int(wechat_ok)


def test_reading_orders_does_not_wait_for_writers(Session):
    order_id = _order(Session)
    with Session() as writer, Session() as reader:
        writer.scalar(select(User).with_for_update())
        reader.connection().exec_driver_sql("PRAGMA busy_timeout = 0")
        assert not booking.finalize_expired_reservation(reader, reader.get(Reservation, order_id))
