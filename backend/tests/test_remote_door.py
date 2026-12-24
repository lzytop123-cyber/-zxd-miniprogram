"""客户版经网关远程开门：订单校验、在店附近、误开和失败处理；知行岛默认仍是蓝牙。全部用虚构数据。"""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import ble
from app.core import redis_client
from app.core.config import Settings
from app.db.session import Base
from app.models import BleKey, BillType, BleLock, DoorLog, Reservation, Seat, Store, User, Zone
from app.services import remote_door
from app.services.admin_ops import admin_remote_unlock
from app.services.business import TTLockError, TTLockService, create_ble_keys_for_reservation

LAT, LNG = 37.820712, 112.517856
HERE = dict(latitude=LAT, longitude=LNG, accuracy=30)


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(redis_client, "_redis_client", redis_client.MemoryRedis())
    s = remote_door.settings
    monkeypatch.setattr(s, "customer_unlock_mode", "remote")
    monkeypatch.setattr(s, "ttlock_remote_unlock_enabled", True)
    monkeypatch.setattr(s, "ttlock_client_id", "test")
    monkeypatch.setattr(ble, "reservation_unlock_allowed", lambda r: r.status in (0, 1))
    monkeypatch.setattr(remote_door, "auto_checkin_reservation",
                        lambda db, r, **k: setattr(r, "status", 1))
    db = sessionmaker(bind=engine, autoflush=False)()
    user, other = User(openid="a", nickname="甲"), User(openid="b", nickname="乙")
    store = Store(name="测试店", status=1, latitude=LAT, longitude=LNG)
    db.add_all([user, other, store])
    db.flush()
    zone = Zone(store_id=store.id, name="区")
    db.add(zone)
    db.flush()
    seat = Seat(store_id=store.id, zone_id=zone.id, seat_code="1", status=1)
    lock = BleLock(store_id=store.id, lock_name="大门", lock_id="8801", status=1)
    db.add_all([seat, lock])
    db.flush()
    now = datetime.now()
    order = Reservation(order_no="r1", user_id=user.id, store_id=store.id, seat_id=seat.id, bill_type=BillType.hourly,
                        start_time=now - timedelta(minutes=5), end_time=now + timedelta(hours=2),
                        duration_hours=2, final_price=10, pay_status=1, status=0)
    db.add(order)
    db.commit()
    yield db, user, other, store, order, lock
    db.close()
    engine.dispose()


def tap(env, place=HERE, user=None, unlock=None, token=None):
    """返回 (状态码, 提示, 发出的开锁次数)。"""
    db, owner, _, _, order, _ = env
    unlock = AsyncMock(side_effect=unlock, return_value={"errcode": 0})
    token = AsyncMock(side_effect=token, return_value="t")
    body = ble.RemoteUnlockRequest(**place) if place is not None else None
    with patch.object(TTLockService, "remote_unlock", unlock), patch.object(TTLockService, "get_access_token", token):
        try:
            asyncio.run(ble.remote_unlock_door(order.id, body, user or owner, db))
            return 200, "", unlock.await_count
        except HTTPException as e:
            return e.status_code, e.detail, unlock.await_count


def logs(env):
    return [(d.result, d.open_type.value) for d in env[0].scalars(select(DoorLog).order_by(DoorLog.id))]


def test_opens_and_checks_in_without_bluetooth_key(env):
    db, *_, order, lock = env
    assert asyncio.run(create_ble_keys_for_reservation(db, order)) == []
    assert tap(env) == (200, "", 1)
    assert order.status == 1 and logs(env) == [(1, "remote")]
    assert db.scalar(select(BleKey)) is None


def test_second_tap_does_not_send_again(env):
    assert tap(env)[0] == 200
    status, detail, sent = tap(env)
    assert (status, sent) == (409, 0) and "刚刚已经打开" in detail


@pytest.mark.parametrize("place,words", [
    (None, "允许使用定位"),
    (dict(latitude=LAT + 0.01, longitude=LNG, accuracy=30), "不在门店附近"),
    # 误差报得再大也不能放宽到把远处算成附近
    (dict(latitude=LAT + 0.01, longitude=LNG, accuracy=5000), "精确位置"),
    (dict(latitude=LAT + 0.01, longitude=LNG, accuracy=float("inf")), "不在门店附近"),
    (dict(latitude=LAT + 0.01, longitude=LNG, accuracy=float("nan")), "不在门店附近"),
])
def test_far_or_unknown_location_never_reaches_the_lock(env, place, words):
    status, detail, sent = tap(env, place)
    assert (status, sent) == (400, 0) and words in detail
    assert env[4].status == 0


def test_indoor_error_of_a_hundred_meters_is_tolerated(env):
    assert tap(env, dict(latitude=LAT + 0.0025, longitude=LNG, accuracy=120))[0] == 200  # 约 278 米


def test_store_without_coordinates_is_refused(env):
    env[3].latitude = None
    env[0].commit()
    status, detail, sent = tap(env)
    assert (status, sent) == (400, 0) and "没有设置位置" in detail


@pytest.mark.parametrize("change", [dict(pay_status=0), dict(status=2), dict(status=3)])
def test_unpaid_or_finished_orders_cannot_open(env, change):
    for k, v in change.items():
        setattr(env[4], k, v)
    env[0].commit()
    status, _, sent = tap(env)
    assert (status, sent) == (400, 0)


def test_other_customer_cannot_open(env):
    status, _, sent = tap(env, user=env[2])
    assert (status, sent) == (404, 0)


@pytest.mark.parametrize("error,words", [
    (TTLockError("x", -3002), "网关断网"),
    (TTLockError("x", -4043), "远程开锁"),
    (TTLockError("x", -3046), "远程开锁"),
    (TTLockError("x", 999), "开门失败"),
    (httpx.ConnectTimeout("x"), "连不上"),
    (httpx.ReadTimeout("x"), "先推一下门"),
    (ValueError("not json"), "先推一下门"),
])
def test_failures_are_explained_logged_and_do_not_check_in(env, error, words):
    status, detail, _ = tap(env, unlock=[error])
    assert status == 502 and words in detail
    assert env[4].status == 0 and logs(env) == [(0, "remote")]
    assert tap(env)[0] == 200, "失败后可以马上重试"


def test_login_failure_never_says_the_door_may_be_open(env):
    status, detail, sent = tap(env, token=httpx.ReadTimeout("x"))
    assert (status, sent) == (502, 0) and "登录不上" in detail


def test_expired_token_logs_in_again_once(env):
    redis_client.cache_set("ttlock:access_token", "old", 100)
    assert tap(env, unlock=[TTLockError("x", 10004), {"errcode": 0}]) == (200, "", 2)
    assert redis_client.cache_get("ttlock:access_token") is None


@pytest.mark.parametrize("client_id,lock_id", [("", "8801"), ("test", "mock_1")])
def test_production_never_fakes_success(env, monkeypatch, client_id, lock_id):
    monkeypatch.setattr(remote_door.settings, "app_env", "production")
    monkeypatch.setattr(remote_door.settings, "ttlock_client_id", client_id)
    env[5].lock_id = lock_id
    env[0].commit()
    status, detail, _ = tap(env)
    assert status == 400 and "还没有接好" in detail and env[4].status == 0


def test_admin_can_open_for_an_order_without_bluetooth_key(env, monkeypatch):
    monkeypatch.setattr("app.services.admin_ops.reservation_unlock_allowed", lambda r: True)
    with patch.object(TTLockService, "remote_unlock", AsyncMock(return_value={})) as unlock:
        assert asyncio.run(admin_remote_unlock(env[0], env[4]))["lock_name"] == "大门"
    unlock.assert_awaited_once_with("8801")


def test_zhixingdao_default_stays_bluetooth(env, monkeypatch):
    assert Settings(_env_file=None).customer_unlock_mode == "ble"
    monkeypatch.setattr(remote_door.settings, "customer_unlock_mode", "ble")
    # 蓝牙模式下没有蓝牙钥匙就不能走这个接口
    assert tap(env)[:2] == (404, "钥匙不存在")
