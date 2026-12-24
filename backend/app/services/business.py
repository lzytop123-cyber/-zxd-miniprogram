import hashlib
import logging
import time
from datetime import datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.redis_client import cache_get, cache_set
from app.models import (
    BillType,
    BleKey,
    BleLock,
    PricingRule,
    Reservation,
    Seat,
    StudyStat,
    User,
)


logger = logging.getLogger(__name__)


class WechatService:
    @staticmethod
    async def code_to_openid(code: str) -> dict:
        use_dev_login = (
            settings.app_env == "development" and settings.wx_appid.startswith("your_")
        ) or (settings.pre_wechat_launch and not settings.wx_login_configured)
        if use_dev_login:
            # 固定 openid，避免每次 wx.login 换用户导致看不到自己的订单
            return {"openid": "dev_openid_local", "session_key": "dev_session"}

        url = "https://api.weixin.qq.com/sns/jscode2session"
        params = {
            "appid": settings.wx_appid,
            "secret": settings.wx_app_secret,
            "js_code": code,
            "grant_type": "authorization_code",
        }
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(url, params=params)
            data = resp.json()
        if "openid" not in data:
            raise ValueError(data.get("errmsg", "微信登录失败"))
        return data

    @staticmethod
    async def get_access_token() -> str:
        cached = cache_get("wx:access_token")
        if cached:
            return cached
        url = "https://api.weixin.qq.com/cgi-bin/token"
        params = {
            "grant_type": "client_credential",
            "appid": settings.wx_appid,
            "secret": settings.wx_app_secret,
        }
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(url, params=params)
            data = resp.json()
        token = data.get("access_token")
        if not token:
            raise ValueError(data.get("errmsg", "获取 access_token 失败"))
        cache_set("wx:access_token", token, 7000)
        return token

    @staticmethod
    async def get_phone_number(code: str) -> str:
        if settings.app_env == "development" or (
            settings.pre_wechat_launch and not settings.wx_login_configured
        ):
            return "13800000000"
        token = await WechatService.get_access_token()
        url = f"https://api.weixin.qq.com/wxa/business/getuserphonenumber?access_token={token}"
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, json={"code": code})
            data = resp.json()
        phone = data.get("phone_info", {}).get("phoneNumber")
        if not phone:
            raise ValueError(data.get("errmsg", "获取手机号失败"))
        return phone

    @staticmethod
    async def send_subscribe_message(
        *,
        openid: str,
        template_id: str,
        data: dict,
        page: str = "pages/packages/index",
        miniprogram_state: str = "formal",
    ) -> dict:
        """发送小程序订阅消息。"""
        if not openid or not template_id:
            raise ValueError("缺少 openid 或模板 ID")
        if settings.app_env == "development" and not settings.wx_login_configured:
            logger.info(
                "dev skip subscribe message openid=%s tmpl=%s data=%s",
                openid,
                template_id,
                data,
            )
            return {"errcode": 0, "errmsg": "ok", "mock": True}

        token = await WechatService.get_access_token()
        url = f"https://api.weixin.qq.com/cgi-bin/message/subscribe/send?access_token={token}"
        payload = {
            "touser": openid,
            "template_id": template_id,
            "page": page,
            "data": data,
            "miniprogram_state": miniprogram_state,
            "lang": "zh_CN",
        }
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, json=payload)
            result = resp.json()
        if result.get("errcode", 0) != 0:
            raise ValueError(result.get("errmsg", "订阅消息发送失败"))
        return result


class TTLockError(ValueError):
    """通通锁明确返回的失败，code 是它的错误码。"""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class TTLockService:
    BASE_URL = "https://cnapi.ttlock.com"

    @staticmethod
    def _password_md5(raw: str) -> str:
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _api_error(data: dict, default: str = "TTLock 请求失败") -> None:
        code = data.get("errcode", data.get("errorCode", 0))
        if code not in (0, None, "0"):
            try:
                number = int(code)
            except (TypeError, ValueError):
                number = None
            raise TTLockError(data.get("errmsg") or data.get("description") or default, number)

    @staticmethod
    async def get_access_token() -> str:
        cached = cache_get("ttlock:access_token")
        if cached:
            return cached
        if not settings.ttlock_client_id:
            return "mock_token"

        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{TTLockService.BASE_URL}/oauth2/token",
                data={
                    "grant_type": "password",
                    "clientId": settings.ttlock_client_id,
                    "clientSecret": settings.ttlock_client_secret,
                    "username": settings.ttlock_username,
                    "password": TTLockService._password_md5(settings.ttlock_password),
                },
            )
            data = resp.json()
        token = data.get("access_token")
        if not token:
            code = data.get("errcode", data.get("errorCode"))
            msg = data.get("errmsg") or data.get("description") or "TTLock 认证失败"
            if code:
                msg = f"[{code}] {msg}"
            raise ValueError(msg)
        cache_set("ttlock:access_token", token, 7000)
        return token

    @staticmethod
    async def get_ekey(lock_id: str) -> dict:
        """获取锁的电子钥匙信息（含 lockData）。"""
        if not settings.ttlock_client_id or not lock_id:
            return {}
        token = await TTLockService.get_access_token()
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{TTLockService.BASE_URL}/v3/key/get",
                data={
                    "clientId": settings.ttlock_client_id,
                    "accessToken": token,
                    "lockId": lock_id,
                    "date": int(time.time() * 1000),
                },
            )
            data = resp.json()
        TTLockService._api_error(data, "获取钥匙失败")
        return data

    @staticmethod
    async def remote_unlock(lock_id: str) -> dict:
        """通过 WiFi 网关远程开锁（个体户可用，无需小程序蓝牙插件）。"""
        if settings.is_production and not settings.ttlock_client_id:
            raise ValueError("还没有配置通通锁账号，门没有打开")
        if not settings.ttlock_client_id or not lock_id:
            return {"mock": True}
        token = await TTLockService.get_access_token()
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                f"{TTLockService.BASE_URL}/v3/lock/unlock",
                data={
                    "clientId": settings.ttlock_client_id,
                    "accessToken": token,
                    "lockId": lock_id,
                    "date": int(time.time() * 1000),
                },
            )
            data = resp.json()
        TTLockService._api_error(data, "远程开锁失败")
        return data

    @staticmethod
    async def send_key(lock: BleLock, start: datetime, end: datetime, key_name: str) -> dict:
        if not settings.ttlock_client_id or not lock.lock_id or str(lock.lock_id).startswith("mock_"):
            return {
                "keyId": f"mock_{lock.id}_{int(time.time())}",
                "lockData": lock.lock_data or f"mock_lock_data_{lock.id}",
            }

        token = await TTLockService.get_access_token()
        now_ms = int(time.time() * 1000)
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{TTLockService.BASE_URL}/v3/key/send",
                data={
                    "clientId": settings.ttlock_client_id,
                    "accessToken": token,
                    "lockId": lock.lock_id,
                    "receiverUsername": settings.ttlock_username,
                    "keyName": key_name,
                    "startDate": int(start.timestamp() * 1000),
                    "endDate": int(end.timestamp() * 1000),
                    "date": now_ms,
                },
            )
            data = resp.json()
        TTLockService._api_error(data, "发放蓝牙钥匙失败")

        lock_data = data.get("lockData") or lock.lock_data
        if not lock_data:
            ekey = await TTLockService.get_ekey(str(lock.lock_id))
            lock_data = ekey.get("lockData") or lock.lock_data
        return {
            "keyId": data.get("keyId", ""),
            "lockData": lock_data,
        }

    @staticmethod
    async def delete_key(key_id: str) -> None:
        if not settings.ttlock_client_id or not key_id or str(key_id).startswith("mock_"):
            return
        token = await TTLockService.get_access_token()
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{TTLockService.BASE_URL}/v3/key/delete",
                data={
                    "clientId": settings.ttlock_client_id,
                    "accessToken": token,
                    "keyId": key_id,
                    "date": int(time.time() * 1000),
                },
            )
            data = resp.json()
        TTLockService._api_error(data, "删除钥匙失败")


def generate_order_no() -> str:
    return datetime.now().strftime("%Y%m%d%H%M%S") + str(int(time.time() * 1000))[-6:]


def calc_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    from math import asin, cos, radians, sin, sqrt

    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return round(6371 * 2 * asin(sqrt(a)), 2)


NIGHT_BILL_TYPES = frozenset({BillType.night, BillType.night_monthly})


def _intervals_overlap(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and a_end > b_start


def _date_in_leaves(day, leave_ranges: list[tuple] | None) -> bool:
    if not leave_ranges:
        return False
    return any(s <= day <= e for s, e in leave_ranges)


def reservation_blocks_interval(
    reservation: Reservation,
    query_start: datetime,
    query_end: datetime,
    leave_ranges: list[tuple] | None = None,
) -> bool:
    """该预约是否在 query 时段内占用座位（夜读按每日可用时段；请假停卡日自动释放座位）。"""
    if not _intervals_overlap(
        reservation.start_time, reservation.end_time, query_start, query_end
    ):
        return False
    if reservation.bill_type in NIGHT_BILL_TYPES:
        return _night_reservation_blocks_interval(
            reservation, query_start, query_end, leave_ranges=leave_ranges
        )
    if not leave_ranges:
        return True
    overlap_start = max(reservation.start_time, query_start)
    overlap_end = min(reservation.end_time, query_end)
    if overlap_start >= overlap_end:
        return False
    day = overlap_start.date()
    # overlap_end 刚好落在 00:00:00 时不算占用当天
    last_day = (overlap_end - timedelta(microseconds=1)).date()
    while day <= last_day:
        if not _date_in_leaves(day, leave_ranges):
            return True
        day += timedelta(days=1)
    return False


def _night_reservation_blocks_interval(
    reservation: Reservation,
    query_start: datetime,
    query_end: datetime,
    leave_ranges: list[tuple] | None = None,
) -> bool:
    from app.services.store_hours import night_seat_block_window_for_date

    overlap_start = max(reservation.start_time.date(), query_start.date())
    overlap_end = min(reservation.end_time.date(), query_end.date())
    if overlap_start > overlap_end:
        return False

    day = overlap_start
    while day <= overlap_end:
        if not _date_in_leaves(day, leave_ranges):
            win_start, win_end, _ = night_seat_block_window_for_date(day)
            block_start = datetime.combine(day, win_start)
            block_end = datetime.combine(day, win_end)
            if _intervals_overlap(block_start, block_end, query_start, query_end):
                return True
        day += timedelta(days=1)
    return False


def _seat_conflict_query(seat_id: int, start: datetime, end: datetime):
    """SQL 粗筛候选预约；精确冲突请用 find_seat_conflict。"""
    now = datetime.now()
    return select(Reservation).where(
        Reservation.seat_id == seat_id,
        Reservation.status.in_([0, 1]),
        Reservation.pay_status == 1,
        Reservation.end_time > now,
        Reservation.start_time < end,
        Reservation.end_time > start,
    )


def find_seat_conflict(
    db: Session,
    seat_id: int,
    start: datetime,
    end: datetime,
    exclude_reservation_id: int | None = None,
) -> Reservation | None:
    """查找与时段真正冲突的已支付预约。"""
    from app.services.reservation_leave import get_active_leaves_map

    query = _seat_conflict_query(seat_id, start, end)
    if exclude_reservation_id:
        query = query.where(Reservation.id != exclude_reservation_id)
    rows = db.scalars(query).all()
    leaves_map = get_active_leaves_map(db, [r.id for r in rows])
    for reservation in rows:
        if reservation_blocks_interval(
            reservation, start, end, leave_ranges=leaves_map.get(reservation.id)
        ):
            return reservation
    return None


def find_busy_seat_ids(
    db: Session,
    seat_ids: list[int],
    start: datetime,
    end: datetime,
) -> set[int]:
    """批量判断哪些座位在时段内被占用。"""
    from app.services.reservation_leave import get_active_leaves_map

    if not seat_ids:
        return set()
    now = datetime.now()
    reservations = db.scalars(
        select(Reservation).where(
            Reservation.seat_id.in_(seat_ids),
            Reservation.status.in_([0, 1]),
            Reservation.pay_status == 1,
            Reservation.end_time > now,
            Reservation.start_time < end,
            Reservation.end_time > start,
        )
    ).all()
    leaves_map = get_active_leaves_map(db, [r.id for r in reservations])
    busy: set[int] = set()
    for reservation in reservations:
        if reservation_blocks_interval(
            reservation, start, end, leave_ranges=leaves_map.get(reservation.id)
        ):
            busy.add(reservation.seat_id)
    return busy


def get_seat_status(db: Session, seat_id: int, at: datetime | None = None) -> str:
    from app.services.reservation_leave import get_active_leaves_map

    at = at or datetime.now()
    seat = db.get(Seat, seat_id)
    if not seat or seat.status != 1:
        return "disabled"

    candidates = db.scalars(
        select(Reservation).where(
            Reservation.seat_id == seat_id,
            Reservation.pay_status == 1,
            Reservation.status.in_([0, 1]),
            Reservation.end_time > at,
            Reservation.start_time < at + timedelta(hours=2),
            Reservation.end_time > at,
        )
    ).all()
    leaves_map = get_active_leaves_map(db, [r.id for r in candidates])

    moment_end = at + timedelta(seconds=1)
    for reservation in candidates:
        if reservation_blocks_interval(
            reservation, at, moment_end, leave_ranges=leaves_map.get(reservation.id)
        ):
            return "occupied" if reservation.status == 1 else "reserved"

    for reservation in candidates:
        if reservation.status != 0:
            continue
        if reservation_blocks_interval(
            reservation, at, at + timedelta(hours=2), leave_ranges=leaves_map.get(reservation.id)
        ):
            return "reserved"

    return "available"


def get_seats_status_map(
    db: Session, seats: list[Seat], at: datetime | None = None
) -> dict[int, str]:
    """批量计算多个座位在指定时刻的状态（消除逐座 N+1 查询）。"""
    from app.services.reservation_leave import get_active_leaves_map

    at = at or datetime.now()
    result: dict[int, str] = {}
    active_ids: list[int] = []
    for seat in seats:
        if seat.status != 1:
            result[seat.id] = "disabled"
        else:
            active_ids.append(seat.id)
    if not active_ids:
        return result

    window_end = at + timedelta(hours=2)
    candidates = db.scalars(
        select(Reservation).where(
            Reservation.seat_id.in_(active_ids),
            Reservation.pay_status == 1,
            Reservation.status.in_([0, 1]),
            Reservation.end_time > at,
            Reservation.start_time < window_end,
        )
    ).all()
    leaves_map = get_active_leaves_map(db, [r.id for r in candidates])

    by_seat: dict[int, list[Reservation]] = {}
    for res in candidates:
        by_seat.setdefault(res.seat_id, []).append(res)

    moment_end = at + timedelta(seconds=1)
    for sid in active_ids:
        rows = by_seat.get(sid)
        if not rows:
            result[sid] = "available"
            continue
        status = "available"
        for res in rows:
            if reservation_blocks_interval(
                res, at, moment_end, leave_ranges=leaves_map.get(res.id)
            ):
                status = "occupied" if res.status == 1 else "reserved"
                break
        if status == "available":
            for res in rows:
                if res.status == 0 and reservation_blocks_interval(
                    res, at, window_end, leave_ranges=leaves_map.get(res.id)
                ):
                    status = "reserved"
                    break
        result[sid] = status
    return result


def find_available_seat(
    db: Session, store_id: int, start: datetime, end: datetime, seat_type: str | None = None
) -> Seat | None:
    from app.models import Store
    from app.services.store_seat_maps import list_bookable_seats

    store = db.get(Store, store_id)
    if not store:
        return None
    seats = list_bookable_seats(db, store)
    if seat_type:
        seats = [s for s in seats if s.seat_type == seat_type]
    if not seats:
        return None

    busy = find_busy_seat_ids(db, [s.id for s in seats], start, end)
    for seat in seats:
        if seat.id not in busy:
            return seat
    return None


def calc_price(
    db: Session,
    store_id: int,
    bill_type: BillType,
    duration_hours: Decimal,
    seat_type: str = "standard",
    days: int | None = None,
) -> tuple[Decimal, PricingRule | None]:
    rule = db.scalar(
        select(PricingRule).where(
            PricingRule.store_id == store_id,
            PricingRule.bill_type == bill_type,
            PricingRule.seat_type == seat_type,
            PricingRule.is_active == 1,
        )
    )
    if not rule:
        raise ValueError("未配置价格规则")

    if bill_type in (BillType.hourly, BillType.session):
        if bill_type == BillType.session:
            days = int(duration_hours)
            if days < 1:
                raise ValueError("至少预约1天")
            price = rule.price * days
        else:
            if rule.min_hours and duration_hours < rule.min_hours:
                raise ValueError(f"最少预约 {rule.min_hours} 小时")
            if rule.max_hours and duration_hours > rule.max_hours:
                raise ValueError(f"最多预约 {rule.max_hours} 小时")
            price = rule.price * duration_hours
    elif bill_type == BillType.daily:
        # 天卡按自然日计价：跨天预约须按天数乘算，单日为 1 天
        day_count = days if days and days > 0 else 1
        price = rule.price * day_count
    else:
        price = rule.price
    return price, rule


def update_study_title(user: User, total_minutes: int) -> None:
    hours = total_minutes / 60
    if hours < 10:
        user.title = "小白"
    elif hours < 50:
        user.title = "学徒"
    elif hours < 200:
        user.title = "学者"
    elif hours < 500:
        user.title = "学霸"
    else:
        user.title = "大师"


async def create_ble_keys_for_reservation(db: Session, reservation: Reservation) -> list[BleKey]:
    if settings.customer_unlock_mode == "remote":
        return []  # 网关开门用不到蓝牙钥匙
    locks = db.scalars(
        select(BleLock).where(BleLock.store_id == reservation.store_id, BleLock.status == 1)
    ).all()
    if not locks:
        return []

    keys: list[BleKey] = []
    key_start = reservation.start_time - timedelta(minutes=15)
    key_end = reservation.end_time + timedelta(minutes=15)
    for lock in locks:
        try:
            result = await TTLockService.send_key(
                lock,
                key_start,
                key_end,
                f"{settings.brand_name}-{reservation.order_no}",
            )
        except ValueError as e:
            if not lock.lock_data:
                continue
            result = {
                "keyId": f"fallback_{lock.id}_{int(time.time())}",
                "lockData": lock.lock_data,
            }
        lock_data = result.get("lockData")
        if not lock_data:
            continue
        ble_key = BleKey(
            lock_id=lock.id,
            reservation_id=reservation.id,
            user_id=reservation.user_id,
            ttlock_key_id=str(result.get("keyId", "")),
            lock_data=lock_data,
            start_time=key_start,
            end_time=key_end,
        )
        db.add(ble_key)
        keys.append(ble_key)
        expire = int((reservation.end_time - datetime.now()).total_seconds()) + 3600
        if expire > 0:
            cache_set(
                f"ble_key:{reservation.id}",
                {"lockData": lock_data, "lockName": lock.lock_name},
                expire,
            )
    if keys:
        db.commit()
    return keys
