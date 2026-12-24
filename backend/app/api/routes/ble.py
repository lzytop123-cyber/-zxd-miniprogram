from datetime import datetime, timedelta
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin, get_current_user
from app.services.admin_access import assert_store_access, scope_store_id
from app.core.redis_client import cache_get, cache_set
from app.db.session import get_db
from app.models import BleBatteryAlert, BleKey, BleLock, DoorLog, OpenType, Reservation, User
from app.schemas.common import PageResult, ResponseModel
from app.core.config import settings
from app.core.worker_route import in_worker
from app.services import remote_door
from app.services.business import TTLockService
from app.services.booking import auto_checkin_reservation, reservation_unlock_allowed, reservation_unlock_message

router = APIRouter(tags=["蓝牙"])
logger = logging.getLogger(__name__)


class DoorLogRequest(BaseModel):
    reservation_id: int
    result: str
    error_code: str | None = None
    error_msg: str | None = None
    # 门锁上报的真实电量（0-100）；有值时以此为准，替代模拟递减
    battery_level: int | None = None
    stage: str | None = Field(None, max_length=24)
    duration_ms: int | None = Field(None, ge=0, le=86400000)
    client_system: str | None = Field(None, max_length=60)
    plugin_version: str | None = Field(None, max_length=20)


class RemoteUnlockRequest(BaseModel):
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)
    accuracy: float | None = None


class BleLockCreate(BaseModel):
    store_id: int
    lock_name: str
    lock_id: str
    mac_address: str | None = None
    lock_data: str | None = None


class BleLockUpdate(BaseModel):
    lock_name: str | None = None
    lock_id: str | None = None
    mac_address: str | None = None
    lock_data: str | None = None
    battery_level: int | None = None
    status: int | None = None


@router.get("/ble/key/{reservation_id}", response_model=ResponseModel)
def get_ble_key(
    reservation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    if reservation.pay_status != 1:
        raise HTTPException(status_code=400, detail="订单未支付")
    from app.services.reservation_leave import is_reservation_on_leave
    active_leave = is_reservation_on_leave(db, reservation.id)
    if active_leave:
        raise HTTPException(
            status_code=400,
            detail=f"该月卡当前处于请假停卡期（{active_leave.start_date} 至 {active_leave.end_date}），暂不可开门",
        )
    if not reservation_unlock_allowed(reservation):
        detail = reservation_unlock_message(reservation) or "当前无法开门"
        raise HTTPException(status_code=400, detail=detail)

    cached = cache_get(f"ble_key:{reservation_id}")
    if isinstance(cached, dict) and cached.get("lockData"):
        return ResponseModel(
            data={
                "reservationId": reservation_id,
                "lockData": cached["lockData"],
                "lockName": cached.get("lockName"),
                "blePlugin": True,
            }
        )
    if isinstance(cached, str) and cached:
        ble_key = db.scalar(
            select(BleKey).where(
                BleKey.reservation_id == reservation_id,
                BleKey.user_id == user.id,
                BleKey.status == 1,
            )
        )
        lock = db.get(BleLock, ble_key.lock_id) if ble_key else None
        lock_name = lock.lock_name if lock else None
        expire = int((reservation.end_time - datetime.now()).total_seconds()) + 3600
        if expire > 0:
            cache_set(f"ble_key:{reservation_id}", {"lockData": cached, "lockName": lock_name}, expire)
        return ResponseModel(
            data={
                "reservationId": reservation_id,
                "lockData": cached,
                "lockName": lock_name,
                "blePlugin": True,
            }
        )

    ble_key = db.scalar(
        select(BleKey).where(
            BleKey.reservation_id == reservation_id,
            BleKey.user_id == user.id,
            BleKey.status == 1,
        )
    )
    if not ble_key or not ble_key.lock_data:
        raise HTTPException(status_code=404, detail="蓝牙钥匙未生成")

    lock = db.get(BleLock, ble_key.lock_id)
    lock_name = lock.lock_name if lock else None
    expire = int((reservation.end_time - datetime.now()).total_seconds()) + 3600
    if expire > 0:
        cache_set(
            f"ble_key:{reservation_id}",
            {"lockData": ble_key.lock_data, "lockName": lock_name},
            expire,
        )
    return ResponseModel(
        data={
            "reservationId": reservation_id,
            "lockData": ble_key.lock_data,
            "lockName": lock_name,
            "blePlugin": True,
        }
    )


@in_worker(router.post("/ble/unlock/{reservation_id}", response_model=ResponseModel))
async def remote_unlock_door(
    reservation_id: int,
    body: RemoteUnlockRequest | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """通过 WiFi 网关远程开锁（需门锁绑定网关，默认关闭）。"""
    if not settings.ttlock_remote_unlock_enabled:
        raise HTTPException(status_code=501, detail="门店门锁不支持远程开门，请使用蓝牙开门")
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    if reservation.pay_status != 1:
        raise HTTPException(status_code=400, detail="订单未支付")

    from app.services.reservation_leave import is_reservation_on_leave
    active_leave = is_reservation_on_leave(db, reservation.id)
    if active_leave:
        raise HTTPException(
            status_code=400,
            detail=f"该月卡当前处于请假停卡期（{active_leave.start_date} 至 {active_leave.end_date}），暂不可开门",
        )

    if not reservation_unlock_allowed(reservation):
        detail = reservation_unlock_message(reservation) or "当前无法开门"
        raise HTTPException(status_code=400, detail=detail)

    if remote_door.is_remote_mode():
        place = body or RemoteUnlockRequest()
        data = await remote_door.open_door(db, reservation, place.latitude, place.longitude, place.accuracy)
        return ResponseModel(message="开门成功", data=data)

    ble_key = db.scalar(
        select(BleKey).where(
            BleKey.reservation_id == reservation_id,
            BleKey.user_id == user.id,
            BleKey.status == 1,
        )
    )
    if not ble_key:
        raise HTTPException(status_code=404, detail="钥匙不存在")

    lock = db.get(BleLock, ble_key.lock_id)
    if not lock or not lock.lock_id:
        raise HTTPException(status_code=400, detail="门店未配置门锁")

    try:
        if str(lock.lock_id).startswith("mock_"):
            result = {"mock": True}
        else:
            result = await TTLockService.remote_unlock(str(lock.lock_id))
    except Exception as e:
        logger.warning("ttlock remote_unlock failed lock_id=%s res=%s: %s", lock.lock_id, reservation_id, e)
        raise HTTPException(status_code=502, detail="远程开门失败，请检查门锁或联系店长") from e

    log = DoorLog(
        lock_id=ble_key.lock_id,
        user_id=user.id,
        reservation_id=reservation_id,
        open_type=OpenType.remote,
        result=1,
    )
    ble_key.used_at = datetime.now()
    auto_checkin_reservation(db, reservation, allow_early=True)
    db.add(log)
    db.commit()
    return ResponseModel(message="开门成功", data={"result": result})


@router.post("/ble/checkin/{reservation_id}", response_model=ResponseModel)
def report_door_log(
    reservation_id: int,
    body: DoorLogRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ble_key = db.scalar(
        select(BleKey).where(BleKey.reservation_id == reservation_id, BleKey.user_id == user.id)
    )
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")

    if body.result not in ("success", "fail"):
        raise HTTPException(status_code=400, detail="无效的开门结果")
    if body.result == "success" and not ble_key:
        raise HTTPException(status_code=404, detail="钥匙不存在")
    lock_id = ble_key.lock_id if ble_key else db.scalar(
        select(BleLock.id).where(BleLock.store_id == reservation.store_id).order_by(BleLock.id)
    )
    if lock_id is None:
        raise HTTPException(status_code=404, detail="门店未配置门锁")
    details = []
    for label, value in (("阶段", body.stage), ("代码", body.error_code),
                         ("耗时ms", body.duration_ms), ("系统", body.client_system),
                         ("插件", body.plugin_version)):
        if value is not None and value != "":
            details.append(f"{label}:{str(value)[:60]}")
    reason = (body.error_msg or "")[:90]
    if details:
        reason += " | " + " ".join(details)

    log = DoorLog(
        lock_id=lock_id,
        user_id=user.id,
        reservation_id=reservation_id,
        open_type=OpenType.ble,
        result=1 if body.result == "success" else 0,
        fail_reason=reason[:200] or None,
    )
    if body.result == "success":
        if reservation.pay_status != 1:
            raise HTTPException(status_code=400, detail="订单未支付")
        if not reservation_unlock_allowed(reservation):
            detail = reservation_unlock_message(reservation) or "当前无法开门"
            raise HTTPException(status_code=400, detail=detail)
        ble_key.used_at = datetime.now()
        lock = db.get(BleLock, ble_key.lock_id)
        if lock:
            reported = body.battery_level
            if reported is not None and 0 <= reported <= 100:
                # 真实门锁上报电量为准
                lock.battery_level = reported
            elif str(lock.lock_id or "").startswith("mock_") and lock.battery_level:
                # 仅模拟锁在无真实上报时递减，便于演示电量告警；真实锁不臆造电量
                lock.battery_level = max(lock.battery_level - 1, 0)
        if reservation:
            auto_checkin_reservation(db, reservation, allow_early=True)
    db.add(log)
    db.commit()
    return ResponseModel(message="记录成功")


def _lock_to_dict(lock: BleLock) -> dict:
    return {
        "id": lock.id,
        "store_id": lock.store_id,
        "lock_name": lock.lock_name,
        "lock_type": lock.lock_type.value if lock.lock_type else None,
        "brand": lock.brand,
        "lock_id": lock.lock_id,
        "mac_address": lock.mac_address,
        "battery_level": lock.battery_level,
        "status": lock.status,
    }


@router.get("/admin/locks", response_model=ResponseModel)
def admin_list_locks(
    store_id: int | None = None,
    admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, store_id)
    query = select(BleLock)
    if store_id:
        query = query.where(BleLock.store_id == store_id)
    locks = db.scalars(query).all()
    return ResponseModel(data=[_lock_to_dict(lock) for lock in locks])


_OPEN_TYPE_LABELS = {
    "ble": "蓝牙",
    "remote": "远程",
    "admin": "管理员",
    "auto": "自动",
}


@router.get("/admin/door-logs", response_model=ResponseModel)
def admin_list_door_logs(
    lock_id: int | None = None,
    store_id: int | None = None,
    result: int | None = Query(None, description="1成功 0失败"),
    date_from: str | None = Query(None, description="YYYY-MM-DD"),
    date_to: str | None = Query(None, description="YYYY-MM-DD"),
    keyword: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    sid = scope_store_id(admin, store_id)
    query = select(DoorLog)
    if lock_id is not None:
        query = query.where(DoorLog.lock_id == lock_id)
    if sid is not None:
        query = query.where(
            DoorLog.lock_id.in_(select(BleLock.id).where(BleLock.store_id == sid))
        )
    if result is not None:
        query = query.where(DoorLog.result == result)
    if keyword and keyword.strip():
        kw = keyword.strip()
        matched_user_ids = select(User.id).where(
            or_(User.phone.contains(kw), User.nickname.contains(kw))
        )
        query = query.where(DoorLog.user_id.in_(matched_user_ids))
    if date_from:
        try:
            start = datetime.strptime(date_from, "%Y-%m-%d")
        except ValueError as e:
            raise HTTPException(status_code=400, detail="date_from 格式应为 YYYY-MM-DD") from e
        query = query.where(DoorLog.opened_at >= start)
    if date_to:
        try:
            end = datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)
        except ValueError as e:
            raise HTTPException(status_code=400, detail="date_to 格式应为 YYYY-MM-DD") from e
        query = query.where(DoorLog.opened_at < end)

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(
        query.order_by(DoorLog.opened_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()

    items = []
    for log in rows:
        lock = db.get(BleLock, log.lock_id)
        user = db.get(User, log.user_id) if log.user_id else None
        reservation = db.get(Reservation, log.reservation_id) if log.reservation_id else None
        open_type = log.open_type.value if log.open_type else None
        items.append(
            {
                "id": log.id,
                "opened_at": log.opened_at.isoformat(sep=" ", timespec="seconds") if log.opened_at else None,
                "lock_id": log.lock_id,
                "lock_name": lock.lock_name if lock else None,
                "user_id": log.user_id,
                "user_nickname": user.nickname if user else None,
                "user_phone": user.phone if user else None,
                "reservation_id": log.reservation_id,
                "order_no": reservation.order_no if reservation else None,
                "open_type": open_type,
                "open_type_label": _OPEN_TYPE_LABELS.get(open_type or "", open_type),
                "result": log.result,
                "fail_reason": log.fail_reason,
            }
        )

    return ResponseModel(
        data=PageResult(items=items, total=total, page=page, page_size=page_size)
    )


@router.post("/admin/locks", response_model=ResponseModel)
def admin_create_lock(
    body: BleLockCreate,
    admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, body.store_id)
    lock = BleLock(**body.model_dump())
    db.add(lock)
    db.commit()
    db.refresh(lock)
    return ResponseModel(data=_lock_to_dict(lock))


@router.put("/admin/locks/{lock_id}", response_model=ResponseModel)
def admin_update_lock(
    lock_id: int,
    body: BleLockUpdate,
    admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    lock = db.get(BleLock, lock_id)
    if not lock:
        raise HTTPException(status_code=404, detail="门锁不存在")
    assert_store_access(admin, lock.store_id)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(lock, field, value)
    db.commit()
    db.refresh(lock)
    return ResponseModel(message="已更新", data=_lock_to_dict(lock))


@router.get("/admin/locks/alerts", response_model=ResponseModel)
def admin_lock_alerts(store_id: int | None = None, admin=Depends(get_current_admin), db: Session = Depends(get_db)):
    store_id = scope_store_id(admin, store_id)
    query = select(BleBatteryAlert).where(BleBatteryAlert.is_read == 0)
    if store_id is not None:
        query = query.where(
            BleBatteryAlert.lock_id.in_(select(BleLock.id).where(BleLock.store_id == store_id))
        )
    rows = db.scalars(query.order_by(BleBatteryAlert.created_at.desc()).limit(20)).all()
    data = []
    for alert in rows:
        lock = db.get(BleLock, alert.lock_id)
        data.append(
            {
                "id": alert.id,
                "lock_id": alert.lock_id,
                "lock_name": lock.lock_name if lock else None,
                "battery_level": alert.battery_level,
                "message": alert.message,
                "created_at": alert.created_at.isoformat() if alert.created_at else None,
            }
        )
    return ResponseModel(data=data)


@router.post("/admin/locks/alerts/{alert_id}/read", response_model=ResponseModel)
def read_lock_alert(
    alert_id: int,
    admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    alert = db.get(BleBatteryAlert, alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail="告警不存在")
    lock = db.get(BleLock, alert.lock_id)
    assert_store_access(admin, lock.store_id if lock else None)
    alert.is_read = 1
    db.commit()
    return ResponseModel(message="已标记已读")


@in_worker(router.post("/admin/locks/{lock_id}/refresh-battery", response_model=ResponseModel))
async def refresh_battery(
    lock_id: int,
    admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.services.business import TTLockService

    lock = db.get(BleLock, lock_id)
    if not lock:
        raise HTTPException(status_code=404, detail="门锁不存在")
    assert_store_access(admin, lock.store_id)

    ttlock_id = str(lock.lock_id or "").strip()
    if not ttlock_id or ttlock_id.startswith("mock_"):
        raise HTTPException(status_code=400, detail="模拟锁无法从通通锁拉取电量")

    try:
        ekey = await TTLockService.get_ekey(ttlock_id)
    except Exception as e:
        logger.warning("ttlock get_ekey failed lock_id=%s: %s", ttlock_id, e)
        raise HTTPException(status_code=502, detail="查询门锁电量失败，请稍后重试") from e

    level = ekey.get("electricQuantity")
    if level is None:
        raise HTTPException(status_code=502, detail="通通锁未返回电量")
    lock.battery_level = int(level)
    db.commit()
    return ResponseModel(data={"battery_level": lock.battery_level})


@in_worker(router.post("/admin/locks/{lock_id}/remote-unlock", response_model=ResponseModel))
async def admin_unlock_lock(
    lock_id: int,
    admin=Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """店长/管理员直接远程开门（不依赖订单，适用于保洁/维修/新客参观等场景）。"""
    from app.services.admin_audit import log_admin_action
    from app.services.business import TTLockService

    if not settings.ttlock_remote_unlock_enabled:
        raise HTTPException(status_code=400, detail="门店门锁未启用远程开门")
    lock = db.get(BleLock, lock_id)
    if not lock:
        raise HTTPException(status_code=404, detail="门锁不存在")
    assert_store_access(admin, lock.store_id)
    if lock.status != 1:
        raise HTTPException(status_code=400, detail="门锁已停用")

    ttlock_id = str(lock.lock_id or "").strip()
    if not ttlock_id:
        raise HTTPException(status_code=400, detail="门锁未配置通通锁 ID")
    try:
        if ttlock_id.startswith("mock_"):
            result = {"mock": True}
        else:
            result = await TTLockService.remote_unlock(ttlock_id)
    except Exception as e:
        logger.warning("admin remote_unlock lock_id=%s failed: %s", ttlock_id, e)
        db.add(
            DoorLog(
                lock_id=lock.id,
                user_id=None,
                reservation_id=None,
                open_type=OpenType.remote,
                result=0,
                fail_reason=f"管理员远程开门失败: {e}"[:200],
            )
        )
        db.commit()
        raise HTTPException(status_code=502, detail=f"远程开门失败：{e}") from e

    db.add(
        DoorLog(
            lock_id=lock.id,
            user_id=None,
            reservation_id=None,
            open_type=OpenType.remote,
            result=1,
            fail_reason=f"管理员({getattr(admin, 'username', 'admin')})远程开门"[:200],
        )
    )
    log_admin_action(
        db,
        admin,
        "remote_unlock_lock",
        target_type="ble_lock",
        target_id=lock.id,
        detail=f"{lock.lock_name or '门锁'} store={lock.store_id}",
    )
    db.commit()
    return ResponseModel(message=f"{lock.lock_name or '门锁'} 已远程开门", data={"result": result, "lock_name": lock.lock_name})
