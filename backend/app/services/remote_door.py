"""顾客通过通通锁网关远程开门（CUSTOMER_UNLOCK_MODE=remote）。

远程开门时手机不必在门口，所以除了订单、付款和时段，还要求手机定位在门店附近。
定位由手机上报，能防误开，防不了故意伪造定位的人；每次开门都有记录可查。
"""
from __future__ import annotations

import logging
import math
from datetime import datetime

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redis_client import RedisLock, cache_delete, cache_get, cache_set
from app.models import BleKey, BleLock, DoorLog, OpenType, Reservation, Store
from app.services.booking import auto_checkin_reservation
from app.services.business import TTLockError, TTLockService, calc_distance

logger = logging.getLogger(__name__)

# 室内定位有误差，最多按这么多米放宽；误差再大就说明没开精确定位
MAX_ACCURACY_ALLOWANCE_M = 100
COARSE_ACCURACY_M = 500
# 开门后这几秒内重复点不再发指令
COOLDOWN_SEC = 5

UNCONFIRMED = "门锁没有及时回应，不确定有没有打开。请先推一下门，没开再重试"
_SHOP_FIX = "请联系店长开门"
_MESSAGES = {
    -2012: f"门锁没有连接网关，{_SHOP_FIX}",
    -3002: f"店里的网关断网了，{_SHOP_FIX}",
    -3034: f"店里的网关断网了，{_SHOP_FIX}",
    -3003: "门锁正忙，请等几秒再试",
    -3036: f"门锁离线了，{_SHOP_FIX}",
    -3037: "门锁正忙，请等几秒再试",
    -3046: f"门锁还没有打开“远程开锁”功能，{_SHOP_FIX}",
    -4043: f"门锁还没有打开“远程开锁”功能，{_SHOP_FIX}",
}


def is_remote_mode() -> bool:
    return settings.customer_unlock_mode == "remote"


def lock_for_reservation(db: Session, reservation: Reservation) -> BleLock | None:
    """网关开门不需要蓝牙钥匙，直接用门店启用中的第一把锁。"""
    return db.scalar(
        select(BleLock)
        .where(BleLock.store_id == reservation.store_id, BleLock.status == 1)
        .order_by(BleLock.id)
    )


def check_near_store(store: Store | None, latitude, longitude, accuracy) -> int:
    """返回离店米数；不在附近或无法判断时拒绝。"""
    if not store or not store.latitude or not store.longitude:
        raise HTTPException(status_code=400, detail=f"门店还没有设置位置，{_SHOP_FIX}")
    if latitude is None or longitude is None:
        raise HTTPException(status_code=400, detail="需要确认你在门店附近，请允许使用定位后再开门")
    meters = int(calc_distance(latitude, longitude, float(store.latitude), float(store.longitude)) * 1000)
    accuracy = accuracy if accuracy and math.isfinite(accuracy) and accuracy > 0 else 0
    if meters - min(accuracy, MAX_ACCURACY_ALLOWANCE_M) <= settings.remote_unlock_radius_m:
        return meters
    if accuracy > COARSE_ACCURACY_M:
        raise HTTPException(status_code=400, detail="定位不够准，请在手机设置里给微信打开“精确位置”后再试")
    raise HTTPException(status_code=400, detail="你现在不在门店附近，到门口后再开门")


async def _unlock(lock_id: str) -> None:
    try:
        await TTLockService.remote_unlock(lock_id)
    except TTLockError as e:
        if e.code not in (10003, 10004):
            raise
        # 令牌提前失效：重新登录后再试一次，上一次没有开门
        cache_delete("ttlock:access_token")
        await TTLockService.remote_unlock(lock_id)


async def open_door(db: Session, reservation: Reservation, latitude, longitude, accuracy) -> dict:
    """调用前已经校验过订单归属、付款、请假和时段。"""
    lock = lock_for_reservation(db, reservation)
    lock_id = str(lock.lock_id or "").strip() if lock else ""
    if not lock_id:
        raise HTTPException(status_code=400, detail=f"门店还没有配置门锁，{_SHOP_FIX}")
    mock = lock_id.startswith("mock_") or not settings.ttlock_client_id
    if mock and settings.is_production:
        # 不能显示“开门成功”并入座，门其实没有开
        raise HTTPException(status_code=400, detail=f"门锁还没有接好，{_SHOP_FIX}")

    store = db.get(Store, reservation.store_id)
    meters = check_near_store(store, latitude, longitude, accuracy)
    reservation_id, user_id, door_id = reservation.id, reservation.user_id, lock.id

    def record(result: int, reason: str | None):
        db.add(DoorLog(lock_id=door_id, user_id=user_id, reservation_id=reservation_id,
                       open_type=OpenType.remote, result=result, fail_reason=(reason or "")[:200] or None))

    recent = f"remote_unlock_done:{reservation_id}"
    with RedisLock(f"remote_unlock:{reservation_id}", expire=90) as guard:
        if not guard.acquired:
            raise HTTPException(status_code=409, detail="正在开门，请稍候")
        if cache_get(recent):
            raise HTTPException(status_code=409, detail="门刚刚已经打开，没推开的话等几秒再试")
        # 等网关期间不占用数据库
        db.commit()
        sent = False
        try:
            if not mock:
                await TTLockService.get_access_token()
                sent = True
                await _unlock(lock_id)
        except Exception as e:
            code = getattr(e, "code", None)
            if not sent:
                detail = f"门锁平台暂时登录不上，请稍后重试；还是不行{_SHOP_FIX}"
            elif isinstance(e, TTLockError):
                detail = _MESSAGES.get(code, f"开门失败，请重试；还是不行{_SHOP_FIX}")
            elif isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
                detail = "连不上门锁平台，请稍后重试"
            else:
                # 超时、断线或看不懂的答复：指令可能已经到了门锁
                detail = UNCONFIRMED
            logger.warning("remote unlock failed lock=%s res=%s: %r", lock_id, reservation_id, e)
            record(0, f"{detail} | 代码:{code} 离店{meters}米 {e.__class__.__name__}")
            db.commit()
            raise HTTPException(status_code=502, detail=detail) from e
        cache_set(recent, "1", COOLDOWN_SEC)

    record(1, f"离店{meters}米")
    db.refresh(reservation)
    key = db.scalar(select(BleKey).where(BleKey.reservation_id == reservation_id, BleKey.status == 1))
    if key:
        key.used_at = datetime.now()
    auto_checkin_reservation(db, reservation, allow_early=True)
    db.commit()
    return {"lock_name": lock.lock_name}

