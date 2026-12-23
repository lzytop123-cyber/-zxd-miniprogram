"""退款核对、付款确认延迟、套餐删除、无定价持卡预约、过期时段与 0 元订单的回归测试（全部使用虚构数据）。"""

import asyncio
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import admin_packages, payment, reservation as routes
from app.core import redis_client
from app.db.session import Base
from app.models import (
    AdminUser, BillType, CardPackage, CardPurchaseOrder, CardType, Coupon, PayType,
    PricingRule, Reservation, Seat, Store, User, Zone,
)
from app.schemas.reservation import ReservationCreateRequest, ReservationPayRequest
from app.services.booking import reservation_status_display
from app.services.card_service import fulfill_card_purchase, issue_period_card_from_package
from app.services.reservation_cancel import REFUND_PENDING
from app.services.wechat_pay import WechatPayService
from app.tasks import scheduler


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(redis_client, "_redis_client", redis_client.MemoryRedis())
    monkeypatch.setattr(scheduler, "SessionLocal", Session)
    monkeypatch.setattr(routes, "finalize_reservation_after_pay", AsyncMock())
    monkeypatch.setattr(payment, "finalize_reservation_after_pay", AsyncMock())
    db = Session()
    user = User(openid="lost-order", nickname="测试", balance=Decimal("1000"))
    store = Store(name="测试店", status=1, open_time=time(7, 30), close_time=time(23, 30))
    db.add_all([user, store])
    db.flush()
    zone = Zone(store_id=store.id, name="测试区")
    db.add(zone)
    db.flush()
    seat = Seat(store_id=store.id, zone_id=zone.id, seat_code="1", status=1)
    db.add_all([seat, PricingRule(store_id=store.id, bill_type=BillType.hourly, price=Decimal("10"))])
    db.commit()
    yield db, user, store, seat
    db.close()
    engine.dispose()


def _start(days=1):
    return (datetime.now() + timedelta(days=days)).replace(hour=10, minute=0, second=0, microsecond=0)


def _create(env, bill_type=BillType.hourly, start=None, end=None, coupon_id=None):
    db, user, store, seat = env
    start = start or _start()
    item = routes.create(ReservationCreateRequest(
        store_id=store.id, seat_id=seat.id, bill_type=bill_type, start_time=start,
        end_time=end or start + timedelta(hours=2), coupon_id=coupon_id,
    ), user, db).data
    return db.get(Reservation, item.id)


def _pay(env, order, pay_type, **extra):
    db, user, *_ = env
    return asyncio.run(routes.pay(
        ReservationPayRequest(order_no=order.order_no, pay_type=pay_type, **extra), user, db))


def _coupon(env, value):
    db, user, *_ = env
    coupon = Coupon(user_id=user.id, coupon_name="测试券", discount_type="amount",
                    discount_val=Decimal(value), min_amount=Decimal("0"), status=0)
    db.add(coupon)
    db.commit()
    return coupon


def _wechat_order(env, *, paid, age_minutes=0, **extra):
    db = env[0]
    order = _create(env, **extra)
    order.pay_type = PayType.wechat
    order.pay_status = 1 if paid else 0
    order.created_at = datetime.now() - timedelta(minutes=age_minutes)
    db.commit()
    return order


def test_processing_refund_is_settled_by_job(env):
    db, user, *_ = env
    order = _wechat_order(env, paid=True)
    with patch.object(WechatPayService, "refund", return_value=False) as refund:
        result = routes.cancel(order.id, user, db)
        assert result.data == {"refund_pending": True}
        assert (order.status, order.pay_status, order.refund_remark) == (3, 1, REFUND_PENDING)
        assert reservation_status_display(order)[0] == "退款处理中"
        scheduler.settle_pending_refunds()
        scheduler.settle_pending_refunds()
        assert refund.call_count == 2, "第二次任务应在间隔内跳过"
        assert len({c.kwargs["confirmed_refund_no"] for c in refund.call_args_list}) == 1
    redis_client.cache_delete(f"refund_poll:{order.id}")
    with patch.object(WechatPayService, "refund", return_value=True):
        scheduler.settle_pending_refunds()
    db.refresh(order)
    assert order.pay_status == 2


def test_refund_job_ignores_expired_paid_orders(env):
    db = env[0]
    order = _wechat_order(env, paid=True)
    order.status = 3
    db.commit()
    with patch.object(WechatPayService, "refund") as refund:
        scheduler.settle_pending_refunds()
    refund.assert_not_called()


@pytest.mark.parametrize("state,expected", [("SUCCESS", (0, 1)), ("NOTPAY", (3, 0)), ("USERPAYING", (0, 0))])
def test_timeout_job_checks_wechat_before_cancelling(env, state, expected):
    db = env[0]
    order = _wechat_order(env, paid=False, age_minutes=20)
    order.pay_mchid = "m1"
    db.commit()
    query = {"trade_state": state, "amount_total": 2000}
    with patch.object(WechatPayService, "query_order", return_value=query):
        scheduler.cancel_unpaid_orders()
    db.refresh(order)
    assert (order.status, order.pay_status) == expected


@pytest.mark.parametrize("age,status", [(20, 0), (90, 3)])
def test_timeout_job_waits_when_query_fails(env, age, status):
    db = env[0]
    order = _wechat_order(env, paid=False, age_minutes=age)
    order.pay_mchid = "m1"
    db.commit()
    with patch.object(WechatPayService, "query_order", side_effect=RuntimeError("网络异常")):
        scheduler.cancel_unpaid_orders()
    db.refresh(order)
    assert order.status == status


def _package(env, card_type=CardType.weekly):
    db, _, store, _ = env
    package = CardPackage(store_id=store.id, name="测试周卡", card_type=card_type, price=Decimal("100"), quota_value=7)
    db.add(package)
    db.commit()
    return package


def test_delete_package_keeps_it_for_pending_purchase(env):
    db, user, store, _ = env
    package = _package(env)
    order = CardPurchaseOrder(order_no="CRD1", user_id=user.id, store_id=store.id, bill_type=BillType.weekly,
                              package_id=package.id, package_name=package.name, amount=package.price,
                              pay_type=PayType.wechat, pay_status=0)
    admin = AdminUser(username="t", password_hash="x", role="super", status=1)
    db.add_all([order, admin])
    db.commit()
    assert admin_packages.delete_card_package(package.id, admin, db).data == {"deleted": False}
    assert package.is_active == 0
    assert fulfill_card_purchase(db, order).card_type == CardType.weekly
    db.commit()
    assert admin_packages.delete_card_package(package.id, admin, db).data == {"deleted": True}


def test_card_holder_can_book_without_pricing_but_only_by_card(env):
    db, user, store, _ = env
    end = _start(7)
    with pytest.raises(HTTPException, match="未配置价格规则"):
        _create(env, BillType.weekly, end=end)
    card = issue_period_card_from_package(db, user.id, store.id, _package(env))
    db.commit()
    order = _create(env, BillType.weekly, end=end)
    for pay_type in (PayType.balance, PayType.wechat):
        with pytest.raises(HTTPException, match="期限卡") as err:
            _pay(env, order, pay_type)
        assert err.value.status_code == 400
    _pay(env, order, PayType.period_card, period_card_id=card.id)
    assert order.pay_status == 1 and order.period_card_id == card.id


def test_finished_slot_cannot_be_booked_or_paid(env):
    db, *_ = env
    with pytest.raises(HTTPException, match="已结束"):
        _create(env, start=_start(-1))
    order = _create(env)
    order.start_time, order.end_time = _start(-1), _start(-1) + timedelta(hours=2)
    db.commit()
    with pytest.raises(HTTPException, match="已结束"):
        _pay(env, order, PayType.balance)


def test_payment_arriving_after_slot_end_is_refunded(env):
    db, *_ = env
    order = _wechat_order(env, paid=False)
    order.start_time, order.end_time = _start(-1), _start(-1) + timedelta(hours=2)
    db.commit()
    with patch.object(WechatPayService, "refund", return_value=True):
        assert asyncio.run(payment.complete_reservation_wechat_payment(db, order, paid_fen=2000)) == "conflict"
    assert (order.status, order.pay_status) == (3, 2)


def test_zero_amount_wechat_order_completes_without_prepay(env):
    db, user, *_ = env
    coupon = _coupon(env, "50")
    order = _create(env, coupon_id=coupon.id)
    with patch.object(WechatPayService, "create_jsapi_order") as prepay, \
            patch.object(WechatPayService, "refund") as refund:
        assert _pay(env, order, PayType.wechat, coupon_id=coupon.id).data.wechat_pay is None
        db.refresh(coupon)
        assert (order.pay_status, coupon.status) == (1, 1)
        routes.cancel(order.id, user, db)
        prepay.assert_not_called()
        refund.assert_not_called()
    db.refresh(coupon)
    assert (order.pay_status, coupon.status) == (2, 0)
