"""WiFi/登录防护、收款门店权限与营业时间的回归测试（全部使用虚构数据）。"""

import asyncio
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import admin_role_guard
from app.api.routes import reservation as reservation_routes
from app.core import redis_client
from app.core.security import create_access_token, hash_password
from app.db.session import Base, get_db
from app.main import app
from app.models import (
    AdminUser,
    BillType,
    MeituanOrder,
    MeituanOrderStatus,
    PayType,
    PricingRule,
    Reservation,
    Seat,
    Store,
    StoreCalendarDay,
    User,
    Zone,
)
from app.models.receipts import Receipt, ReceiptRefund
from app.schemas.reservation import ReservationCreateRequest, ReservationPayRequest
from app.services import login_guard
from app.services.booking import extend_reservation_with_balance
from app.services.receipts import today


@pytest.fixture()
def env(monkeypatch):
    memory = redis_client.MemoryRedis()
    monkeypatch.setattr(login_guard, "get_redis", lambda: memory)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    db = Session()
    user = User(openid="access-test", nickname="测试", balance=Decimal("1000"))
    store = Store(name="甲店", status=1, wifi_name="demo-wifi", wifi_password="demo-pass")
    other = Store(name="乙店", status=1)
    db.add_all([user, store, other])
    db.flush()
    zone = Zone(store_id=store.id, name="测试区")
    db.add(zone)
    db.flush()
    seat = Seat(store_id=store.id, zone_id=zone.id, seat_code="1", status=1)
    db.add_all([
        seat,
        PricingRule(store_id=store.id, bill_type=BillType.hourly, price=Decimal("10")),
        PricingRule(store_id=store.id, bill_type=BillType.daily, price=Decimal("30")),
        PricingRule(store_id=store.id, bill_type=BillType.weekly, price=Decimal("50")),
        AdminUser(username="boss", password_hash=hash_password("right-pass"), role="hq"),
        AdminUser(username="keeper", password_hash=hash_password("x"), role="store", store_id=store.id),
    ])
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(admin_role_guard, "SessionLocal", Session)
    yield db, user, store, other, seat
    app.dependency_overrides.clear()
    db.close()
    engine.dispose()


def _client(db=None, username=None):
    if username:
        admin = db.scalar(select(AdminUser).where(AdminUser.username == username))
        return TestClient(app, headers={"Authorization": f"Bearer {create_access_token(f'admin:{admin.id}')}"})
    return TestClient(app)


# ---------- 安全 ----------


def test_wifi_is_only_returned_to_logged_in_users(env):
    _, user, store, _, _ = env
    client = _client()
    url = f"/api/store/{store.id}"
    guest = client.get(url).json()["data"]
    assert guest["name"] == "甲店"
    assert guest["wifi_name"] is None and guest["wifi_password"] is None
    headers = {"Authorization": f"Bearer {create_access_token(f'user:{user.id}')}"}
    assert client.get(url, headers=headers).json()["data"]["wifi_password"] == "demo-pass"


def _login(client, password, username="boss", ip="203.0.113.1", **headers):
    return client.post(
        "/api/admin/login", json={"username": username, "password": password}, headers={"X-Real-IP": ip, **headers}
    ).status_code


def test_admin_login_is_limited_after_repeated_failures(env):
    client = _client()
    assert [_login(client, "bad", username=name) for name in ("boss", "BOSS", "boss", "Boss", "boss")] == [401] * 5
    # 达到上限后密码正确也要等；伪造 X-Forwarded-For 不能绕过
    assert _login(client, "right-pass", **{"X-Forwarded-For": "198.51.100.9"}) == 429
    # 其他来源不受影响，避免有人故意锁死老板账号
    assert _login(client, "right-pass", ip="203.0.113.2") == 200


def test_successful_login_resets_account_counter(env):
    client = _client()
    for _ in range(3):
        assert [_login(client, "bad") for _ in range(4)] == [401] * 4
        assert _login(client, "right-pass") == 200


def test_one_ip_cannot_try_unlimited_accounts(env):
    client = _client()
    codes = [_login(client, "bad", username=f"u{i}") for i in range(login_guard.MAX_PER_IP + 1)]
    assert codes[:-1] == [401] * login_guard.MAX_PER_IP and codes[-1] == 429


def test_login_still_works_when_cache_is_down(env, monkeypatch):
    def broken():
        raise ConnectionError

    monkeypatch.setattr(login_guard, "get_redis", broken)
    assert _login(_client(), "right-pass") == 200


# ---------- 门店权限 ----------


def _platform_order(db, user, store_id, code):
    order = MeituanOrder(
        user_id=user.id, store_id=store_id, coupon_code=code, status=MeituanOrderStatus.verified,
        deal_price=Decimal("20"), verified_at=datetime.now() - timedelta(days=1),
        meituan_raw={"receipt_channel": "meituan"},
    )
    db.add(order)
    db.commit()
    return order


def _receipt(db, key, store_id, received_on=None):
    row = Receipt(
        source_key=key, store_id=store_id, channel="meituan", amount=Decimal("20"),
        received_on=received_on, reference=key,
    )
    db.add(row)
    db.commit()
    return row


def test_store_admin_only_sees_and_confirms_own_platform_orders(env):
    db, user, store, other, _ = env
    mine, theirs = _platform_order(db, user, store.id, "A1"), _platform_order(db, user, other.id, "B1")
    unassigned = _platform_order(db, user, None, "C1")
    client = _client(db, "keeper")
    base = "/api/admin/receipts/platform-review"
    assert [i["id"] for i in client.get(base).json()["data"]["items"]] == [mine.id]
    body = {"channel": "meituan", "amount": "20", "received_on": str(today()), "confirmed": True}
    assert client.post(f"{base}/{theirs.id}/confirm", json=body).status_code == 403
    assert client.post(f"{base}/{unassigned.id}/confirm", json=body).status_code == 403
    assert client.post(f"{base}/{mine.id}/confirm", json=body).status_code == 200
    assert {i["id"] for i in _client(db, "boss").get(base).json()["data"]["items"]} == {theirs.id, unassigned.id}


def test_bulk_reconcile_by_store_admin_leaves_other_stores_alone(env):
    db, user, store, other, _ = env
    mine, _ = _platform_order(db, user, store.id, "A1"), _platform_order(db, user, other.id, "B1")
    client = _client(db, "keeper")
    path = next(r.path for r in app.routes if getattr(r, "name", "") == "bulk_reconcile")
    assert client.post(path).json()["data"]["inserted"] == 1
    assert db.scalars(select(Receipt.source_key)).all() == [f"platform:{mine.id}"]


def test_store_admin_cannot_change_other_store_receipts(env):
    db, user, store, other, _ = env
    legacy_order = _platform_order(db, user, store.id, "A1")
    theirs = _receipt(db, "manual:theirs", other.id)
    legacy = _receipt(db, f"platform:{legacy_order.id}", None)  # 尚未回填门店的旧记录
    client = _client(db, "keeper")

    def set_date(row):
        return client.patch(f"/api/admin/receipts/{row.id}/date", json={"received_on": str(today())}).status_code

    def refund(row):
        return client.post(f"/api/admin/receipts/{row.id}/refunds", json={
            "request_id": str(uuid.uuid4()), "amount": "5", "refunded_on": str(today()), "reason": "测试", "completed": True,
        }).status_code

    assert (set_date(theirs), refund(theirs)) == (403, 403)
    assert db.scalar(select(ReceiptRefund.id)) is None
    assert (set_date(legacy), refund(legacy)) == (200, 200)
    client = _client(db, "boss")
    assert (set_date(theirs), refund(theirs)) == (200, 200)


def test_store_admin_cannot_delete_other_store_calendar(env):
    db, _, store, other, _ = env
    day = today()
    db.add_all([StoreCalendarDay(store_id=s.id, day=day, is_closed=1) for s in (store, other)])
    db.commit()
    client = _client(db, "keeper")
    route = next(r.path for r in app.routes if getattr(r, "name", "") == "delete_store_calendar_day")
    assert client.delete(route.format(store_id=other.id, day_str=day)).status_code == 403
    assert client.delete(route.format(store_id=store.id, day_str=day)).status_code == 200


# ---------- 营业时间 ----------


def _at(hour, minute=0, days=1):
    return datetime.combine(datetime.now().date() + timedelta(days=days), time(hour, minute))


def _prepare(env, bill_type, start, end):
    db, _, store, _, seat = env
    body = ReservationCreateRequest(
        store_id=store.id, seat_id=seat.id, bill_type=bill_type, start_time=start, end_time=end
    )
    return reservation_routes._prepare_booking(db, body, require_seat=True)


def _set_hours(env, opened, closed):
    env[2].open_time, env[2].close_time = opened, closed
    env[0].commit()


def _calendar(env, days=1, **values):
    env[0].add(StoreCalendarDay(store_id=env[2].id, day=_at(0, days=days).date(), **values))
    env[0].commit()


def _order(env, start, end, bill_type=BillType.hourly, pay_status=1):
    db, user, store, _, seat = env
    order = Reservation(
        order_no="HOURS1", user_id=user.id, store_id=store.id, seat_id=seat.id, bill_type=bill_type,
        start_time=start, end_time=end, duration_hours=Decimal("2"), original_price=Decimal("20"),
        final_price=Decimal("20"), pay_type=PayType.balance, pay_status=pay_status, status=0,
    )
    db.add(order)
    db.commit()
    return order


def test_inactive_store_cannot_be_booked(env):
    env[2].status = 0
    env[0].commit()
    with pytest.raises(HTTPException, match="停业"):
        _prepare(env, BillType.hourly, _at(10), _at(12))


@pytest.mark.parametrize("bill_type", [BillType.hourly, BillType.daily, BillType.weekly])
def test_closed_day_cannot_be_booked(env, bill_type):
    _calendar(env, is_closed=1)
    end = _at(23, 30, days=7) if bill_type == BillType.weekly else _at(12)
    with pytest.raises(HTTPException, match="不营业"):
        _prepare(env, bill_type, _at(10), end)


def test_week_booking_survives_a_closed_day_in_the_middle(env):
    _calendar(env, days=3, is_closed=1)
    start, end, *_ = _prepare(env, BillType.weekly, _at(7, 30), _at(23, 30, days=7))
    assert (start, end) == (_at(7, 30), _at(23, 30, days=7))
    with pytest.raises(HTTPException, match="不营业"):
        _prepare(env, BillType.daily, _at(7, 30), _at(23, 30, days=4))


def test_store_hours_limit_hourly_and_narrow_daily(env):
    _set_hours(env, time(9), time(21))
    with pytest.raises(HTTPException, match="09:00-21:00"):
        _prepare(env, BillType.hourly, _at(20), _at(22))
    assert _prepare(env, BillType.hourly, _at(19), _at(21))[1] == _at(21)
    assert _prepare(env, BillType.daily, _at(7, 30), _at(23, 30))[:2] == (_at(9), _at(21))


def test_calendar_hours_override_store_hours(env):
    _set_hours(env, time(9), time(21))
    _calendar(env, open_time=time(12), close_time=time(18))
    with pytest.raises(HTTPException, match="12:00-18:00"):
        _prepare(env, BillType.hourly, _at(10), _at(13))


@pytest.mark.parametrize("hours", [(None, None), (time(0), time(0)), (time(7), time(0)), (time(7), time(2)), (None, time(0))])
def test_unset_or_past_midnight_hours_keep_default_window(env, hours):
    _set_hours(env, *hours)
    assert _prepare(env, BillType.hourly, _at(7, 30), _at(23, 30))[:2] == (_at(7, 30), _at(23, 30))


def test_pending_order_cannot_be_paid_after_store_closes_that_day(env):
    db, user, *_ = env
    order = _order(env, _at(10), _at(12), pay_status=0)
    _calendar(env, is_closed=1)
    body = ReservationPayRequest(order_no=order.order_no, pay_type=PayType.balance)
    with pytest.raises(HTTPException, match="不营业"):
        asyncio.run(reservation_routes.pay(body, user, db))
    db.refresh(user)
    assert user.balance == Decimal("1000")


def test_extension_stops_at_closing_time(env):
    db, user, *_ = env
    _set_hours(env, time(9), time(21))
    order = _order(env, _at(18), _at(20))
    with pytest.raises(ValueError, match="21:00"):
        extend_reservation_with_balance(db, order, user, 2)
    db.refresh(user)
    assert user.balance == Decimal("1000") and order.end_time == _at(20)
    extend_reservation_with_balance(db, order, user, 1)
    assert order.end_time == _at(21)


def test_extension_cannot_pass_default_closing_time(env):
    db, user, *_ = env
    order = _order(env, _at(20), _at(23))
    with pytest.raises(ValueError, match="23:30"):
        extend_reservation_with_balance(db, order, user, 1)
