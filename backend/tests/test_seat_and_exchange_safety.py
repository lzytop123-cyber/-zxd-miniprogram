"""重复占座、后端卡住、对调撞座、团购核销超时、旧退款人工确认的回归测试（全部使用虚构数据）。

真正的并发要在 MySQL 上验证；这里覆盖加锁顺序、状态流转和不该发生的外部请求。
"""

import asyncio
import inspect
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import admin, admin_tools, ble, exchange, payment, reservation as routes
from app.core import redis_client
from app.core.worker_route import in_worker
from app.db.session import Base
from app.main import app
from app.models import (
    AdminOperationLog, AdminUser, BillType, BleLock, DoorLog, MeituanDealMapping, MeituanOrder,
    MeituanOrderStatus, PayType, PeriodCard, Reservation, RewardType, Seat, Store, User, Zone,
)
from app.services import platform_receipts, receipts, schema_migrate, seat_lock
from app.services.reservation_cancel import LEGACY_REFUND_PENDING, REFUND_PENDING
from app.services.wechat_pay import WechatPayService
from app.tasks import scheduler


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(redis_client, "_redis_client", redis_client.MemoryRedis())
    monkeypatch.setattr(seat_lock, "SEAT_LOCK_WAIT", 0)
    monkeypatch.setattr(scheduler, "SessionLocal", Session)
    db = Session()
    users = [User(openid=f"safety-{i}", nickname=f"用户{i}", balance=Decimal("500")) for i in range(3)]
    store = Store(name="测试店", status=1, open_time=time(7, 30), close_time=time(23, 30))
    hq = AdminUser(username="hq", password_hash="x", role="hq", status=1)
    db.add_all([*users, store, hq])
    db.flush()
    zone = Zone(store_id=store.id, name="测试区")
    db.add(zone)
    db.flush()
    seats = [Seat(store_id=store.id, zone_id=zone.id, seat_code=str(i + 1), status=1) for i in range(3)]
    db.add_all(seats)
    db.commit()
    yield db, users, store, seats, hq
    db.close()
    engine.dispose()


def _order(env, user, seat, first, last, **extra):
    db, users, store, seats, _ = env
    day = (datetime.now() + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    values = dict(
        order_no=f"T{db.scalar(select(func.count(Reservation.id)))}", user_id=users[user].id, store_id=store.id,
        seat_id=seats[seat].id, bill_type=BillType.hourly, start_time=day.replace(hour=first),
        end_time=day.replace(hour=last), original_price=Decimal("30"), final_price=Decimal("30"),
        pay_type=PayType.balance, pay_status=1, status=0,
    )
    order = Reservation(**{**values, **extra})
    db.add(order)
    db.commit()
    return order


# ---- 占座 ----

def test_long_bookings_fit_the_duration_column():
    column = Reservation.__table__.c.duration_hours.type
    assert column.precision - column.scale >= 5, "90 天约 2152 小时"


def test_payment_rechecks_seat_after_locking(env):
    """等锁期间别人已付款时，后来的人必须看到冲突。"""
    db, users, _, _, _ = env
    mine = _order(env, 0, 0, 9, 12, pay_status=0, pay_type=None)
    real_lock = seat_lock.RedisLock

    class PaidWhileWaiting(real_lock):
        def __enter__(self):
            _order(env, 1, 0, 10, 11)
            return super().__enter__()

    body = routes.ReservationPayRequest(order_no=mine.order_no, pay_type=PayType.balance)
    with patch.object(seat_lock, "RedisLock", PaidWhileWaiting), pytest.raises(HTTPException) as err:
        asyncio.run(routes.pay(body, users[0], db))
    assert err.value.status_code == 409
    db.refresh(mine)
    assert mine.pay_status == 0
    assert db.get(User, users[0].id).balance == Decimal("500")


def test_seat_lock_ends_old_snapshot_before_waiting(env):
    db, _, _, seats, _ = env
    order = _order(env, 0, 0, 9, 12)
    calls = []
    real_lock = seat_lock.RedisLock

    class Recorder(real_lock):
        def __enter__(self):
            calls.append("wait")
            return super().__enter__()

    with patch.object(db, "commit", side_effect=lambda: calls.append("commit")), \
         patch.object(seat_lock, "RedisLock", Recorder):
        with seat_lock.lock_seats(db, seats[1].id, reservations=[order]):
            pass
    # 先放开行锁再排队；拿到锁之前不能再有查询
    assert calls == ["commit", "wait", "wait"]


def test_busy_seat_is_rejected_and_lock_kept_by_owner(env):
    db, _, _, seats, _ = env
    redis = redis_client.get_redis()
    redis.set(f"seat_lock:{seats[0].id}", "1")
    with pytest.raises(HTTPException) as err:
        with seat_lock.lock_seats(db, seats[0].id):
            pytest.fail("没拿到锁不能继续")
    assert err.value.status_code == 409
    assert redis.get(f"seat_lock:{seats[0].id}") == "1"


def test_admin_swap_refuses_third_person(env):
    db, _, _, seats, hq = env
    long, short, third = _order(env, 0, 0, 9, 14), _order(env, 1, 1, 9, 11), _order(env, 2, 1, 12, 14)
    for call in (
        lambda: admin.admin_swap_reservation_seats(
            long.id, admin.AdminSwapSeatsRequest(other_reservation_id=short.id), hq, db),
        lambda: admin.admin_change_reservation_seat(
            long.id, admin.AdminChangeSeatRequest(seat_id=seats[1].id), hq, db),
    ):
        with pytest.raises(HTTPException) as err:
            call()
        assert err.value.status_code == 400
    third.status = 3
    db.commit()
    admin.admin_swap_reservation_seats(
        long.id, admin.AdminSwapSeatsRequest(other_reservation_id=short.id), hq, db)
    assert (long.seat_id, short.seat_id) == (seats[1].id, seats[0].id)


# ---- 事件循环 ----

@pytest.mark.parametrize("path", [
    "/api/reservation/pay", "/api/reservation/{reservation_id}/confirm-pay", "/api/exchange/meituan/{code}",
    "/api/exchange/douyin", "/api/admin/reservations/create", "/api/ble/unlock/{reservation_id}",
    "/api/admin/locks/{lock_id}/remote-unlock", "/api/user/login",
])
def test_routes_waiting_on_locks_leave_the_event_loop(path):
    route = next(r for r in app.routes if getattr(r, "path", None) == path)
    assert not inspect.iscoroutinefunction(route.endpoint)
    assert not hasattr(route.endpoint, "__wrapped__"), "否则新版 FastAPI 会放回事件循环执行"


def test_worker_route_releases_locks_on_error():
    router, db = APIRouter(), Mock()

    @in_worker(router.get("/x"))
    async def handler(db=Depends(lambda: None)):
        raise HTTPException(status_code=400)

    with pytest.raises(HTTPException):
        router.routes[0].endpoint(db=db)
    db.rollback.assert_called_once()


# ---- 收款与开门 ----

def test_receipt_keys_follow_column_collation():
    keys = [
        platform_receipts.prefixed_key("platform:", MeituanOrder.id),
        receipts.store_scope_clause(1),
    ]
    for clause in keys:
        assert "CAST" not in str(clause.compile(dialect=mysql.dialect())).upper()


def test_admin_remote_unlock_is_logged(env):
    db, _, store, _, hq = env
    lock = BleLock(store_id=store.id, lock_name="大门", lock_id="mock_1", status=1)
    db.add(lock)
    db.commit()
    with patch.object(ble.settings, "ttlock_remote_unlock_enabled", True):
        result = asyncio.run(ble.admin_unlock_lock(lock.id, hq, db))
    assert "已远程开门" in result.message
    assert db.scalar(select(DoorLog.result)) == 1
    assert "大门" in db.scalar(select(AdminOperationLog.detail))


# ---- 团购兑换 ----

PREPARED = {
    "ticketInfo": "t", "ticketName": "测试4小时畅学券", "payAmount": 3900,
    "ticketData": {"dealId": "900001", "dealTitle": "测试4小时畅学券", "dealPrice": 39.0},
}
USED = ValueError("该券已核销")


def _exchange(env, user=0, code="100000000001", prepare=None, consume=None):
    db, users, store, *_ = env
    prepare = AsyncMock(side_effect=prepare or [(PREPARED, None)])
    consume = AsyncMock(side_effect=consume or ["true"])
    with patch.object(exchange, "_prepare", prepare), patch.object(exchange, "_consume", consume):
        try:
            asyncio.run(exchange.exchange_meituan(code, store.id, users[user], db))
            return 200, consume.await_count
        except HTTPException as exc:
            return exc.status_code, consume.await_count


@pytest.fixture()
def deal(env):
    """店长已确认过权益的团购。"""
    env[0].add(MeituanDealMapping(
        deal_id="900001", deal_name="测试4小时畅学券", platform=1, is_active=1,
        reward_type=RewardType.hours, reward_value=4, confirmed_at=datetime.now(),
    ))
    env[0].commit()


def _state(env):
    db = env[0]
    return db.scalar(select(MeituanOrder.status)), db.scalar(select(func.count(PeriodCard.id)))


def test_consume_timeout_is_confirmed_in_the_same_request(env, deal):
    assert _exchange(env, prepare=[(PREPARED, None), USED], consume=[httpx.ReadTimeout("t")]) == (200, 1)
    assert _state(env) == (MeituanOrderStatus.verified, 1)


def test_unconfirmed_consume_is_kept_and_recovered_on_retry(env, deal):
    down = httpx.ConnectError("断网")
    assert _exchange(env, prepare=[(PREPARED, None), down], consume=[httpx.ReadTimeout("t")]) == (503, 1)
    assert _state(env) == (MeituanOrderStatus.pending, 0)
    assert _exchange(env, user=1) == (409, 0), "别人不能拿走这张券"
    assert _exchange(env, prepare=[USED]) == (200, 0), "平台已扣券，只补发不再核销"
    assert _state(env) == (MeituanOrderStatus.verified, 1)
    assert _exchange(env)[0] == 400
    assert _state(env)[1] == 1


def test_unconfirmed_consume_that_never_happened_is_consumed_once(env, deal):
    broken_json = httpx.Response(502, text="<html>").json
    prepared = (PREPARED, None)

    def bad_gateway(*_, **__):
        broken_json()

    assert _exchange(env, prepare=[prepared, prepared], consume=bad_gateway) == (503, 1)
    assert _exchange(env) == (200, 1)
    assert _state(env) == (MeituanOrderStatus.verified, 1)


def test_rejected_consume_leaves_no_record(env, deal):
    assert _exchange(env, consume=[ValueError("核销失败")]) == (400, 1)
    assert _state(env) == (None, 0)
    assert _exchange(env, prepare=[USED]) == (400, 0), "没有未确认记录时，已用过的券不能补发"
    assert _state(env) == (None, 0)


# ---- 旧的卡住退款 ----

def _stuck(env, remark):
    return _order(env, 0, 0, 9, 11, pay_type=PayType.wechat, status=3, refund_remark=remark)


def test_legacy_refund_needs_admin_confirmation(env):
    db, users, _, _, hq = env
    order = _stuck(env, LEGACY_REFUND_PENDING)
    with patch.object(WechatPayService, "refund", return_value=True) as refund, \
         patch.object(WechatPayService, "refund_status", return_value=None):
        scheduler.settle_pending_refunds()
        assert routes.cancel(order.id, users[0], db).data == {"refund_pending": True}
        refund.assert_not_called()
        admin.admin_cancel_reservation(order.id, hq, db)
        refund.assert_called_once()
    db.refresh(order)
    assert order.pay_status == 2


def test_legacy_refund_already_done_in_wechat_is_closed_by_job(env):
    db = env[0]
    order = _stuck(env, LEGACY_REFUND_PENDING)
    with patch.object(WechatPayService, "refund_status", return_value="SUCCESS"), \
         patch.object(WechatPayService, "refund", return_value=True):
        scheduler.settle_pending_refunds()
    db.refresh(order)
    assert order.pay_status == 2


@pytest.mark.parametrize("remark", [LEGACY_REFUND_PENDING, REFUND_PENDING])
def test_offline_refund_can_be_registered(env, remark):
    db, _, _, _, hq = env
    order = _stuck(env, remark)
    body = admin_tools.RefundMarkRequest(remark="已转账 30 元", settled_offline=True)
    with patch.object(WechatPayService, "refund_status", return_value="PROCESSING"), \
         pytest.raises(HTTPException) as err:
        admin_tools.mark_reservation_refund(order.id, body, hq, db)
    assert err.value.status_code == 409
    with patch.object(WechatPayService, "refund_status", return_value=None), \
         patch.object(WechatPayService, "refund") as refund:
        admin_tools.mark_reservation_refund(order.id, body, hq, db)
        scheduler.settle_pending_refunds()
        refund.assert_not_called()
    db.refresh(order)
    assert order.pay_status == 2 and "已转账 30 元" in order.refund_remark


def test_user_cannot_refund_a_finished_no_show(env):
    db, users, *_ = env
    order = _order(env, 0, 0, 9, 11, pay_type=PayType.wechat, status=3)
    with patch.object(WechatPayService, "refund") as refund, pytest.raises(HTTPException) as err:
        routes.cancel(order.id, users[0], db)
    assert err.value.status_code == 400
    refund.assert_not_called()


def test_unused_paid_order_is_not_listed_as_pending_refund(env):
    """付了款没入座的订单没有申请过退款，后台不能显示成待退款。"""
    db, _, _, _, hq = env
    unused = _order(env, 0, 0, 9, 11, pay_type=PayType.wechat, status=3)
    asked = [_stuck(env, LEGACY_REFUND_PENDING), _stuck(env, REFUND_PENDING)]

    def listed(**filters):
        data = admin.admin_reservations(page=1, page_size=20, admin=hq, db=db, **filters).data
        return {item["order_no"]: item for item in data.items}

    assert set(listed(refund_pending=True)) == {order.order_no for order in asked}
    rows = listed()
    assert rows[unused.order_no]["refund_state"] == "unused"
    assert rows[unused.order_no]["status_label"] == "未入座"
    assert {rows[order.order_no]["refund_state"] for order in asked} == {"pending"}

    # 店里另外退了钱时仍可登记，不会向微信提交
    with patch.object(WechatPayService, "refund") as refund:
        admin_tools.mark_reservation_refund(
            unused.id, admin_tools.RefundMarkRequest(remark="店长同意退款，已转账"), hq, db)
        refund.assert_not_called()
    assert listed()[unused.order_no]["refund_state"] == "manual"


def test_late_payment_uses_the_auto_checked_remark():
    assert payment.REFUND_PENDING == REFUND_PENDING != LEGACY_REFUND_PENDING


def test_startup_keeps_late_verified_times(env, monkeypatch):
    """当天上午扫码、傍晚才核销成功的券，重启后核销时间不变；2026-09-20 以前的旧数据仍会纠正。"""
    db = env[0]
    for code, created in (("late", datetime(2026, 12, 20, 10)), ("old", datetime(2026, 8, 1, 10))):
        db.add(MeituanOrder(
            user_id=1, coupon_code=code, status=MeituanOrderStatus.verified, created_at=created,
            verified_at=created + timedelta(hours=8),
        ))
    db.commit()
    monkeypatch.setattr(schema_migrate, "engine", db.get_bind())
    for _ in range(2):
        assert not schema_migrate.run_schema_migrations(db).get("errors")
    db.expire_all()
    hours = dict(db.execute(select(MeituanOrder.coupon_code, MeituanOrder.verified_at)).all())
    assert hours == {"late": datetime(2026, 12, 20, 18), "old": datetime(2026, 8, 1, 10)}
