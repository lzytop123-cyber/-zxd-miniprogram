"""支付入账、套餐天数、续时退款与代金券金额的回归测试（全部使用虚构数据）。"""

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import reservation as reservation_routes
from app.api.routes.payment import _amount_ok
from app.db.session import Base
from app.models import (
    BillType,
    CardPackage,
    CardPurchaseOrder,
    CardType,
    PayType,
    PeriodCard,
    PricingRule,
    RechargeOrder,
    Reservation,
    Seat,
    Store,
    User,
    WalletLog,
    Zone,
)
from app.models.receipts import Receipt
from app.schemas.reservation import ReservationCreateRequest, ReservationPayRequest
from app.services import wechat_pay
from app.services.booking import extend_reservation_with_balance, fulfill_recharge_order
from app.services.card_service import fulfill_card_purchase
from app.services.receipts import sync_wechat
from app.services.reservation_cancel import cancel_reservation


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    db = Session()
    user = User(openid="money-test", nickname="测试", balance=Decimal("1000"))
    store = Store(name="测试店", status=1)
    db.add_all([user, store])
    db.flush()
    zone = Zone(store_id=store.id, name="测试区")
    db.add(zone)
    db.flush()
    seat = Seat(store_id=store.id, zone_id=zone.id, seat_code="1", status=1)
    db.add_all([
        seat,
        PricingRule(store_id=store.id, bill_type=BillType.hourly, price=Decimal("10")),
        PricingRule(store_id=store.id, bill_type=BillType.weekly, price=Decimal("50")),
        PricingRule(store_id=store.id, bill_type=BillType.monthly, price=Decimal("100"), valid_days=30),
        PricingRule(store_id=store.id, bill_type=BillType.quarterly, price=Decimal("250")),
        PricingRule(store_id=store.id, bill_type=BillType.night, price=Decimal("80")),
    ])
    db.commit()
    yield Session, db, user, store, seat
    db.close()
    engine.dispose()


def _start():
    return (datetime.now() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)


def _paid_order(env, pay_type, price="20", **extra):
    _, db, user, store, seat = env
    start = _start()
    order = Reservation(
        order_no="MONEY1", user_id=user.id, store_id=store.id, seat_id=seat.id,
        bill_type=BillType.hourly, start_time=start, end_time=start + timedelta(hours=2),
        duration_hours=Decimal("2"), original_price=Decimal(price), final_price=Decimal(price),
        pay_type=pay_type, pay_status=1, status=0, **extra,
    )
    db.add(order)
    db.commit()
    return order


def _extend(env, order, hours=1):
    _, db, user, _, _ = env
    extend_reservation_with_balance(db, order, user, hours)
    db.commit()


def test_recharge_is_credited_once_for_two_confirmations(env):
    Session, db, user, _, _ = env
    order = RechargeOrder(order_no="RCH1", user_id=user.id, amount=Decimal("50"), pay_status=0)
    db.add(order)
    db.commit()
    with Session() as a, Session() as b:
        # 两边都先读到“未支付”，再先后入账
        in_a, in_b = a.get(RechargeOrder, order.id), b.get(RechargeOrder, order.id)
        assert fulfill_recharge_order(a, in_a) is True
        a.commit()
        assert fulfill_recharge_order(b, in_b) is False
        b.commit()
    db.refresh(user)
    assert user.balance == Decimal("1050")
    assert len(db.scalars(select(WalletLog)).all()) == 1


def test_card_is_issued_once_for_two_confirmations(env):
    Session, db, user, store, _ = env
    pkg = CardPackage(store_id=store.id, name="天卡", card_type=CardType.daily,
                      price=Decimal("58"), quota_value=1, is_active=1)
    db.add(pkg)
    db.flush()
    order = CardPurchaseOrder(
        order_no="CRD1", user_id=user.id, store_id=store.id, bill_type=BillType.daily,
        package_id=pkg.id, package_name="天卡", amount=Decimal("58"), pay_type=PayType.wechat, pay_status=0,
    )
    db.add(order)
    db.commit()
    with Session() as a, Session() as b:
        in_a, in_b = a.get(CardPurchaseOrder, order.id), b.get(CardPurchaseOrder, order.id)
        first = fulfill_card_purchase(a, in_a).id
        a.commit()
        assert fulfill_card_purchase(b, in_b).id == first
        b.commit()
    assert len(db.scalars(select(PeriodCard)).all()) == 1


@pytest.mark.parametrize("bill_type,limit", [
    (BillType.weekly, 7), (BillType.monthly, 30), (BillType.quarterly, 90), (BillType.night, 30),
])
@pytest.mark.parametrize("pay_type", [PayType.balance, PayType.wechat])
def test_flat_price_booking_cannot_exceed_package_days(env, bill_type, limit, pay_type):
    _, db, user, store, seat = env

    def book_and_pay(days):
        item = reservation_routes.create(ReservationCreateRequest(
            store_id=store.id, seat_id=seat.id, bill_type=bill_type,
            start_time=_start(), end_time=_start() + timedelta(days=days - 1),
        ), user, db).data
        asyncio.run(reservation_routes.pay(
            ReservationPayRequest(order_no=item.order_no, pay_type=pay_type), user, db))
        return item

    with pytest.raises(HTTPException) as err:
        book_and_pay(limit + 1)
    assert err.value.status_code == 400
    assert f"{limit} 天" in err.value.detail
    assert user.balance == Decimal("1000")
    book_and_pay(limit)


def test_cancel_extended_wechat_order_splits_refund(env):
    _, db, user, _, _ = env
    order = _paid_order(env, PayType.wechat)
    _extend(env, order)
    assert user.balance == Decimal("990")
    with patch.object(wechat_pay.WechatPayService, "refund", return_value=False) as refund:
        with pytest.raises(HTTPException) as err:
            cancel_reservation(db, order, user, "测试")
        assert err.value.status_code == 503
    db.refresh(user)
    assert user.balance == Decimal("990")  # 微信未确认前不退余额
    with patch.object(wechat_pay.WechatPayService, "refund", return_value=True) as refund:
        cancel_reservation(db, order, user, "测试")
        cancel_reservation(db, order, user, "测试")
    assert refund.call_count == 1
    assert refund.call_args.args[1:3] == (Decimal("20"), Decimal("20"))
    db.refresh(user)
    assert user.balance == Decimal("1000")


def test_cancel_extended_card_order_returns_balance_and_only_card_hours(env):
    _, db, user, _, _ = env
    card = PeriodCard(user_id=user.id, card_type=CardType.hourly, card_name="50小时卡", status=1,
                      total_hours=Decimal("50"), remaining_hours=Decimal("48"), allow_multi_use=1)
    db.add(card)
    db.flush()
    order = _paid_order(env, PayType.period_card, price="0", period_card_id=card.id)
    _extend(env, order, 1)
    _extend(env, order, 2)
    assert user.balance == Decimal("970")
    cancel_reservation(db, order, user, "测试")
    db.refresh(user)
    db.refresh(card)
    assert user.balance == Decimal("1000")
    assert card.remaining_hours == Decimal("50")


@pytest.mark.parametrize("pay_type,expected", [(PayType.balance, "1020"), (PayType.admin, "1000")])
def test_cancel_extended_balance_and_counter_orders(env, pay_type, expected):
    # 余额单：预置订单未从 1000 中扣款，因此整单退回后为 1020
    _, db, user, _, _ = env
    order = _paid_order(env, pay_type)
    _extend(env, order)
    cancel_reservation(db, order, user, "测试")
    cancel_reservation(db, order, user, "测试")
    db.refresh(user)
    assert user.balance == Decimal(expected)


def test_cancelled_order_cannot_be_extended_from_stale_session(env):
    Session, db, user, _, _ = env
    order = _paid_order(env, PayType.balance)
    with Session() as stale:
        stale_order, stale_user = stale.get(Reservation, order.id), stale.get(User, user.id)
        cancel_reservation(db, order, user, "测试")
        with pytest.raises(ValueError):
            extend_reservation_with_balance(stale, stale_order, stale_user, 1)


def test_wechat_receipt_excludes_balance_extension(env):
    _, db, _, _, _ = env
    order = _paid_order(env, PayType.wechat)
    _extend(env, order)
    sync_wechat(db)
    assert db.scalar(select(Receipt.amount)) == Decimal("20")


def test_wechat_voucher_does_not_break_amount_check():
    parsed = wechat_pay._parse_notify_resource({
        "event_type": "TRANSACTION.SUCCESS",
        "resource": {"trade_state": "SUCCESS", "out_trade_no": "X", "amount": {"total": 2000, "payer_total": 1500}},
    })
    assert _amount_ok(Decimal("20"), parsed["amount_total"])
    assert not _amount_ok(Decimal("30"), parsed["amount_total"])


def test_wechat_voucher_amount_in_order_query():
    account = wechat_pay.default_pay_account()

    class Client:
        def query(self, **_):
            return 200, '{"trade_state":"SUCCESS","amount":{"total":2000,"payer_total":1500}}'

    with patch.object(wechat_pay, "_use_mock", return_value=False), \
            patch.object(wechat_pay, "_client_for", return_value=Client()):
        assert wechat_pay.WechatPayService.query_order("X", pay_account=account)["amount_total"] == 2000
