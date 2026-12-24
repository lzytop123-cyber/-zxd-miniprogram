from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import logging
import uuid

from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin, get_current_user
from app.services.admin_access import (
    ROLE_HQ,
    ROLE_STORE,
    assert_store_access,
    assert_store_related_user,
    admin_role,
    is_hq,
    is_store_admin,
    require_store_bound,
    scope_store_id,
    store_related_user_ids,
)
from app.services.admin_permissions import (
    STORE_DEFAULT_PERMISSIONS,
    has_permission,
    normalize_permissions,
    permission_summary,
)
from app.core.config import settings
from app.core.redis_client import RedisLock
from app.core.static_url import public_static_path, public_static_url
from app.core.security import create_access_token, hash_password, verify_password
from app.core.worker_route import in_worker
from app.db.session import get_db
from app.models import (
    AdminOperationLog,
    AdminUser,
    AssistantChatLog,
    AssistantUsageDaily,
    BillType,
    CardPurchaseOrder,
    CardSource,
    CardType,
    Coupon,
    HomeBanner,
    HomeCarouselSetting,
    SiteBookingSetting,
    SiteContactSetting,
    MeituanDealMapping,
    MeituanOrder,
    MeituanOrderStatus,
    PendingDealMapping,
    WaitingRedemption,
    PayAccount,
    PayType,
    PeriodCard,
    RechargeOrder,
    PointLog,
    PricingRule,
    Reservation,
    RewardType,
    Seat,
    Store,
    StudyStat,
    User,
    WalletLog,
    Zone,
)
from app.schemas.common import PageParams, PageResult, ResponseModel
from app.schemas.reservation import ReservationItem
from app.schemas.user import STUDY_GOAL_LABELS
from app.services import assistant as assistant_service
from app.services import knowledge_rag
from app.services.admin_audit import log_admin_action
from app.services.admin_ops import (
    admin_force_checkout,
    admin_remote_unlock,
    delete_user_cascade,
    issue_admin_period_card,
    period_card_admin_dict,
    update_admin_period_card,
    user_overview,
)
from app.services.booking import (
    add_wallet_log,
    auto_checkin_reservation,
    BOOKING_START_MAX_ADVANCE_DAYS_DEFAULT,
    BOOKING_START_MAX_ADVANCE_DAYS_MAX,
    BOOKING_START_MAX_ADVANCE_DAYS_MIN,
    change_reservation_seat,
    clamp_booking_start_max_advance_days,
    swap_reservation_seats,
    finalize_expired_reservation,
    finalize_reservation_after_pay,
    seat_conflict_excluding,
    seat_options_for_change,
)
from app.services.business import find_busy_seat_ids, generate_order_no
from app.services.card_service import refund_period_card_consume, repair_misissued_card_validity
from app.services.card_service import BILL_TYPE_LABELS
from app.services.deal_mapping_service import (
    count_pending_deals,
    guess_limit_per_user_from_name,
    guess_reward_from_name,
    mapping_limit_per_user,
    mark_pending_resolved,
    pending_store_filter,
    resolve_pending_deal,
)
from app.services.deal_sync import PLATFORM_LABELS, sync_platforms, sync_store_deals
from app.services.exchange_setting import infer_store_from_deal_name
from app.services.waiting_redemption import PENDING_LOCK, decline_waiting, redeem_waiting
from app.services.schema_migrate import get_last_migration_result, run_schema_migrations
from app.services.login_guard import check_login_attempt, clear_login_attempts
from app.services.reservation_cancel import is_unused_paid
from app.services.seat_lock import lock_seats
from app.services.seat_setup import ensure_store_seats, migrate_store_seat_codes, seat_code_to_slot, store_seat_summary
from app.services.wechat_pay import WechatPayService

router = APIRouter(prefix="/admin", tags=["后台管理"])
logger = logging.getLogger(__name__)

BANNER_DIR = Path(__file__).resolve().parents[3] / "uploads" / "banners"
STORE_COVER_DIR = Path(__file__).resolve().parents[3] / "uploads" / "stores"
CONTACT_DIR = Path(__file__).resolve().parents[3] / "uploads" / "contact"
BANNER_IMAGE_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}


class AdminLoginRequest(BaseModel):
    username: str
    password: str


class AdminLoginResponse(BaseModel):
    token: str
    username: str
    role: str = ROLE_HQ
    store_id: int | None = None
    store_name: str | None = None
    name: str | None = None
    permissions: list[str] = []


def _admin_profile(db: Session, admin: AdminUser) -> dict:
    role = admin_role(admin)
    store_name = None
    if admin.store_id:
        store = db.get(Store, admin.store_id)
        store_name = store.name if store else None
    perms = normalize_permissions(role, getattr(admin, "permissions", None))
    return {
        "id": admin.id,
        "username": admin.username,
        "name": admin.name,
        "role": role,
        "store_id": admin.store_id if role == ROLE_STORE else None,
        "store_name": store_name if role == ROLE_STORE else None,
        "permissions": perms,
    }


@router.post("/login", response_model=ResponseModel[AdminLoginResponse])
def admin_login(body: AdminLoginRequest, request: Request, db: Session = Depends(get_db)):
    check_login_attempt(request, body.username)
    admin = db.scalar(select(AdminUser).where(AdminUser.username == body.username))
    if not admin or not verify_password(body.password, admin.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    clear_login_attempts(request, body.username)
    if admin_role(admin) == ROLE_STORE and not admin.store_id:
        raise HTTPException(status_code=403, detail="店长账号未绑定门店，请联系总部")
    token = create_access_token(f"admin:{admin.id}")
    profile = _admin_profile(db, admin)
    return ResponseModel(
        data=AdminLoginResponse(
            token=token,
            username=profile["username"],
            role=profile["role"],
            store_id=profile["store_id"],
            store_name=profile["store_name"],
            name=profile["name"],
            permissions=profile["permissions"],
        )
    )


@router.get("/me", response_model=ResponseModel)
def admin_me(admin: AdminUser = Depends(get_current_admin), db: Session = Depends(get_db)):
    return ResponseModel(data=_admin_profile(db, admin))


@router.get("/system/coupon", response_model=ResponseModel)
def coupon_system_status(_: object = Depends(get_current_admin)):
    """检查云老板/美团核销配置（不暴露密钥）。"""
    from app.services.yunlaoban import _use_mock

    configured = bool(
        settings.yunlaoban_client_id and settings.yunlaoban_secret and settings.yunlaoban_shop_id
    )
    return ResponseModel(
        data={
            "coupon_provider": settings.coupon_provider,
            "yunlaoban_configured": configured,
            "use_mock": _use_mock(),
            "shop_id": settings.yunlaoban_shop_id or None,
            "base_url": settings.yunlaoban_base_url,
        }
    )


@router.get("/reservations", response_model=ResponseModel)
def admin_reservations(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    store_id: int | None = None,
    pay_status: int | None = None,
    refund_pending: bool = False,
    status: int | None = None,
    order_no: str | None = None,
    user_id: int | None = None,
    seat_code: str | None = None,
    keyword: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, store_id)
    query = select(Reservation)
    if store_id:
        query = query.where(Reservation.store_id == store_id)
    if pay_status is not None:
        query = query.where(Reservation.pay_status == pay_status)
        if pay_status == 0:
            query = query.where(or_(Reservation.status != 3, Reservation.paid_at.is_(None)))
    if refund_pending:
        query = query.where(
            Reservation.status == 3,
            or_(
                (Reservation.pay_status == 0) & Reservation.paid_at.is_not(None),
                # 申请过退款才会写 refund_remark；没入座的订单不算待退款
                (Reservation.pay_status == 1)
                & (Reservation.pay_type == PayType.wechat)
                & (func.coalesce(Reservation.refund_remark, "") != ""),
            ),
        )
    if status is not None:
        query = query.where(Reservation.status == status)
    if order_no:
        query = query.where(Reservation.order_no.contains(order_no.strip()))
    if user_id:
        query = query.where(Reservation.user_id == user_id)
    if seat_code and seat_code.strip():
        sc = seat_code.strip().lower()
        exact_q = select(Seat.id).where(func.lower(Seat.seat_code) == sc)
        if store_id:
            exact_q = exact_q.where(Seat.store_id == store_id)
        exact_ids = db.scalars(exact_q).all()
        if exact_ids:
            query = query.where(Reservation.seat_id.in_(exact_ids))
        else:
            fuzzy_q = select(Seat.id).where(func.lower(Seat.seat_code).contains(sc))
            if store_id:
                fuzzy_q = fuzzy_q.where(Seat.store_id == store_id)
            query = query.where(Reservation.seat_id.in_(fuzzy_q))
    if keyword and keyword.strip():
        kw = keyword.strip()
        matched_user_ids = select(User.id).where(
            or_(User.phone.contains(kw), User.nickname.contains(kw))
        )
        query = query.where(
            or_(
                Reservation.order_no.contains(kw),
                Reservation.user_id.in_(matched_user_ids),
            )
        )
    if date_from and date_from.strip():
        try:
            d_from = date.fromisoformat(date_from.strip())
            query = query.where(Reservation.end_time >= datetime.combine(d_from, datetime.min.time()))
        except ValueError:
            pass
    if date_to and date_to.strip():
        try:
            d_to = date.fromisoformat(date_to.strip())
            query = query.where(Reservation.start_time < datetime.combine(d_to + timedelta(days=1), datetime.min.time()))
        except ValueError:
            pass
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(Reservation.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()

    _sync_reservation_rows_on_read(db, rows)

    refunded_order_nos = [row.order_no for row in rows if row.pay_status == 2]
    manual_refunds = set(db.scalars(select(AdminOperationLog.target_id).where(
        AdminOperationLog.action.in_(("mark_refund", "settle_refund_offline")),
        AdminOperationLog.target_type == "reservation",
        AdminOperationLog.target_id.in_(refunded_order_nos),
    ))) if refunded_order_nos else set()
    items = []
    for r in rows:
        base = _reservation_admin_item(db, r)
        if base:
            if r.order_no in manual_refunds:
                base["refund_state"] = "manual"
            items.append(base)

    return ResponseModel(
        data=PageResult(items=items, total=total or 0, page=page, page_size=page_size)
    )


class AdminReservationPreviewBody(BaseModel):
    store_id: int
    bill_type: BillType = BillType.hourly
    start_time: datetime
    end_time: datetime | None = None
    seat_id: int | None = None


class AdminCreateReservationBody(BaseModel):
    user_id: int
    store_id: int
    bill_type: BillType = BillType.hourly
    start_time: datetime
    end_time: datetime | None = None
    seat_id: int
    final_price: Decimal | None = None


def _admin_available_seats(db: Session, store_id: int, start: datetime, end: datetime) -> list[dict]:
    from app.services.store_seat_maps import list_bookable_seats

    store = db.get(Store, store_id)
    if not store:
        return []
    seats = list_bookable_seats(db, store)
    busy_ids = find_busy_seat_ids(db, [s.id for s in seats], start, end)
    zones = {z.id: z.name for z in db.scalars(select(Zone).where(Zone.store_id == store_id)).all()}
    items = []
    for s in seats:
        items.append(
            {
                "id": s.id,
                "seat_code": s.seat_code,
                "zone_name": zones.get(s.zone_id) or "",
                "available": s.id not in busy_ids,
            }
        )
    items.sort(key=lambda x: (not x["available"], x["seat_code"]))
    return items


@router.post("/reservations/preview", response_model=ResponseModel)
def admin_preview_reservation(
    body: AdminReservationPreviewBody,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.api.routes.reservation import _prepare_booking

    assert_store_access(admin, body.store_id)
    start, end, duration, seat, price = _prepare_booking(db, body, require_seat=False)
    return ResponseModel(
        data={
            "store_id": body.store_id,
            "seat_id": seat.id if seat else None,
            "seat_code": seat.seat_code if seat else None,
            "bill_type": body.bill_type.value,
            "start_time": start,
            "end_time": end,
            "duration_hours": duration,
            "original_price": price,
            "final_price": price,
            "seats": _admin_available_seats(db, body.store_id, start, end),
        }
    )


@in_worker(router.post("/reservations/create", response_model=ResponseModel))
async def admin_create_reservation(
    body: AdminCreateReservationBody,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.api.routes.reservation import _prepare_booking

    assert_store_access(admin, body.store_id)
    user = db.get(User, body.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在，请先让同学在小程序登录")
    start, end, duration, seat, price = _prepare_booking(db, body, require_seat=True)
    if body.final_price is not None:
        if body.final_price < 0:
            raise HTTPException(status_code=400, detail="金额不能为负")
        final_price = body.final_price.quantize(Decimal("0.01"))
        discount = max(Decimal("0.00"), price - final_price)
    else:
        final_price = price
        discount = Decimal("0.00")

    with lock_seats(db, seat.id):
        if seat_conflict_excluding(db, seat.id, start, end):
            raise HTTPException(status_code=409, detail="该座位时段已被预约，请重新选座")
        reservation = Reservation(
            order_no=generate_order_no(),
            user_id=user.id,
            store_id=body.store_id,
            seat_id=seat.id,
            bill_type=body.bill_type,
            start_time=start,
            end_time=end,
            duration_hours=duration,
            original_price=price,
            discount_price=discount,
            final_price=final_price,
            pay_type=PayType.admin,
            pay_status=1,
            status=0,
        )
        db.add(reservation)
        db.commit()
        db.refresh(reservation)

    await finalize_reservation_after_pay(db, reservation)
    db.refresh(reservation)
    log_admin_action(
        db,
        admin,
        "create_reservation",
        target_type="reservation",
        target_id=reservation.id,
        detail=f"{reservation.order_no} user={user.id} {final_price}",
    )
    db.commit()
    return ResponseModel(message="已为同学预约并记为前台收款", data=_reservation_admin_item(db, reservation))


@router.get("/stats", response_model=ResponseModel)
def admin_stats(
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    today = date.today()
    today_start = datetime.combine(today, datetime.min.time())
    today_end = datetime.combine(today, datetime.max.time())
    sid = scope_store_id(admin, store_id)
    res_filters = [Reservation.pay_status == 1]
    if sid:
        res_filters.append(Reservation.store_id == sid)
    today_revenue = db.scalar(
        select(func.coalesce(func.sum(Reservation.final_price), 0)).where(
            *res_filters,
            Reservation.created_at >= today_start,
            Reservation.created_at <= today_end,
        )
    )
    active_q = [Reservation.status == 1, Reservation.pay_status == 1]
    if sid:
        active_q.append(Reservation.store_id == sid)
    active_count = db.scalar(select(func.count()).where(*active_q))
    if sid:
        store_count = 1
        total_seats = db.scalar(
            select(func.count()).select_from(Seat).where(
                Seat.store_id == sid, Seat.is_buffer == 0, Seat.status == 1
            )
        )
    else:
        store_count = db.scalar(select(func.count()).select_from(Store).where(Store.status == 1))
        total_seats = db.scalar(
            select(func.count()).select_from(Seat).where(Seat.is_buffer == 0, Seat.status == 1)
        )
    month_start = datetime.combine(today.replace(day=1), datetime.min.time())
    month_revenue = db.scalar(
        select(func.coalesce(func.sum(Reservation.final_price), 0)).where(
            *res_filters,
            Reservation.created_at >= month_start,
        )
    )
    verify_filters = [
        MeituanOrder.status == MeituanOrderStatus.verified,
        MeituanOrder.verified_at >= month_start,
    ]
    if sid:
        verify_filters.append(MeituanOrder.store_id == sid)
    month_verify_amount = db.scalar(
        select(func.coalesce(func.sum(MeituanOrder.deal_price), 0)).where(*verify_filters)
    )
    month_verify_count = db.scalar(select(func.count()).where(*verify_filters)) or 0
    new_users = 0 if sid else db.scalar(
        select(func.count()).select_from(User).where(User.created_at >= today_start)
    )
    occupancy = round((active_count or 0) / max(total_seats or 1, 1) * 100, 1)
    return ResponseModel(
        data={
            "today_revenue": float(today_revenue or 0),
            "month_revenue": float(month_revenue or 0),
            "month_verify_amount": float(month_verify_amount or 0),
            "month_verify_count": int(month_verify_count),
            "active_users": active_count or 0,
            "store_count": store_count or 0,
            "total_seats": total_seats or 0,
            "occupancy_rate": occupancy,
            "new_users_today": new_users or 0,
        }
    )


@router.get("/stats/revenue", response_model=ResponseModel)
def revenue_stats(
    days: int = Query(7, ge=1, le=30),
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    since = date.today() - timedelta(days=days - 1)
    sid = scope_store_id(admin, store_id)
    filters = [
        Reservation.pay_status == 1,
        Reservation.created_at >= datetime.combine(since, datetime.min.time()),
    ]
    if sid:
        filters.append(Reservation.store_id == sid)
    rows = db.execute(
        select(
            func.date(Reservation.created_at).label("day"),
            func.coalesce(func.sum(Reservation.final_price), 0).label("revenue"),
            func.count().label("orders"),
        )
        .where(*filters)
        .group_by(func.date(Reservation.created_at))
        .order_by(func.date(Reservation.created_at))
    ).all()
    return ResponseModel(
        data=[
            {"date": str(r.day), "revenue": float(r.revenue), "orders": r.orders}
            for r in rows
        ]
    )


class DealMappingItem(BaseModel):
    id: int
    store_id: int | None
    deal_id: str
    deal_name: str | None
    reward_type: str
    reward_value: int | None
    is_active: int

    model_config = {"from_attributes": True}


class DealMappingCreateRequest(BaseModel):
    store_id: int | None = None
    deal_id: str
    deal_name: str | None = None
    reward_type: RewardType
    reward_value: int | None = None
    platform: int = 1
    is_active: int = 1
    limit_per_user: int = 0


class DealMappingUpdateRequest(BaseModel):
    store_id: int | None = None
    deal_name: str | None = None
    reward_type: RewardType | None = None
    reward_value: int | None = None
    is_active: int | None = None
    limit_per_user: int | None = None


class PendingDealResolveRequest(BaseModel):
    store_id: int | None = None
    deal_name: str | None = None
    reward_type: RewardType | None = None
    reward_value: int | None = None
    limit_per_user: int | None = None


class DealMappingConfirmRequest(BaseModel):
    ids: list[int]


class DealSyncRequest(BaseModel):
    store_id: int | None = None


class CouponCreateRequest(BaseModel):
    user_id: int
    coupon_name: str
    discount_type: str = "amount"
    discount_val: float
    min_amount: float = 0
    expire_days: int = 30


class AdminStoreItem(BaseModel):
    id: int
    name: str
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    open_time: str | None = None
    close_time: str | None = None
    wifi_name: str | None = None
    wifi_password: str | None = None
    floor_plan: str | None = None
    cover_images: list[str] = []
    meituan_shop_id: str | None = None
    coupon_provider: str | None = None
    douyin_coupon_provider: str | None = None
    yunfei_shop_id: str | None = None
    pay_account_id: int | None = None
    benefits_isolated: int = 0
    status: int

    model_config = {"from_attributes": True}


class AdminStoreUpdateRequest(BaseModel):
    name: str | None = None
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    open_time: str | None = None
    close_time: str | None = None
    wifi_name: str | None = None
    wifi_password: str | None = None
    floor_plan: str | None = None
    cover_images: list[str] | None = None
    meituan_shop_id: str | None = None
    coupon_provider: str | None = None
    douyin_coupon_provider: str | None = None
    yunfei_shop_id: str | None = None
    pay_account_id: int | None = None
    benefits_isolated: int | None = None
    status: int | None = None


class AdminPricingCreateRequest(BaseModel):
    bill_type: BillType
    seat_type: str = "standard"
    price: float
    min_hours: int | None = None
    max_hours: int | None = None
    night_start: str | None = None
    night_end: str | None = None
    valid_days: int | None = None
    remark: str | None = None
    sort_order: int = 0
    is_active: int = 1


class AdminPricingUpdateRequest(BaseModel):
    price: float | None = None
    min_hours: int | None = None
    max_hours: int | None = None
    night_start: str | None = None
    night_end: str | None = None
    valid_days: int | None = None
    remark: str | None = None
    sort_order: int | None = None
    is_active: int | None = None


def _time_to_str(value: time | None) -> str | None:
    if value is None:
        return None
    return value.strftime("%H:%M")


def _parse_time(value: str | None) -> time | None:
    if value is None or value == "":
        return None
    parts = value.strip().split(":")
    if len(parts) < 2:
        raise ValueError("时间格式应为 HH:MM")
    return time(int(parts[0]), int(parts[1]), int(parts[2]) if len(parts) > 2 else 0)


def _cover_images_admin(store: Store) -> list[str]:
    if not store.cover_images:
        return []
    return [public_static_url(u) for u in store.cover_images if u]


def _cover_images_to_store(urls: list[str] | None) -> list | None:
    if urls is None:
        return None
    out: list[str] = []
    for url in urls:
        path = public_static_path(url)
        if path:
            out.append(path)
    return out


def _store_to_admin_item(store: Store) -> dict:
    return {
        "id": store.id,
        "name": store.name,
        "address": store.address,
        "latitude": float(store.latitude) if store.latitude is not None else None,
        "longitude": float(store.longitude) if store.longitude is not None else None,
        "open_time": _time_to_str(store.open_time),
        "close_time": _time_to_str(store.close_time),
        "wifi_name": store.wifi_name,
        "wifi_password": store.wifi_password,
        "floor_plan": store.floor_plan,
        "cover_images": _cover_images_admin(store),
        "meituan_shop_id": store.meituan_shop_id,
        "coupon_provider": (store.coupon_provider or "").strip() or None,
        "douyin_coupon_provider": (store.douyin_coupon_provider or "").strip() or None,
        "yunfei_shop_id": store.yunfei_shop_id,
        "pay_account_id": store.pay_account_id,
        "benefits_isolated": int(getattr(store, "benefits_isolated", 0) or 0),
        "seat_map_mode": getattr(store, "seat_map_mode", None) or "legacy",
        "status": store.status,
    }


def _pay_account_public(acc: PayAccount) -> dict:
    """列表/详情不返回 api_v3_key 明文。"""
    return {
        "id": acc.id,
        "name": acc.name,
        "mchid": acc.mchid,
        "serial_no": acc.serial_no,
        "cert_path": acc.cert_path,
        "key_path": acc.key_path,
        "public_key_id": acc.public_key_id,
        "public_key_path": acc.public_key_path,
        "has_api_v3_key": bool((acc.api_v3_key or "").strip()),
        "status": acc.status,
        "created_at": acc.created_at.isoformat() if acc.created_at else None,
    }


def _pricing_to_dict(rule: PricingRule) -> dict:
    return {
        "id": rule.id,
        "store_id": rule.store_id,
        "bill_type": rule.bill_type.value,
        "seat_type": rule.seat_type,
        "price": float(rule.price),
        "min_hours": rule.min_hours,
        "max_hours": rule.max_hours,
        "night_start": _time_to_str(rule.night_start),
        "night_end": _time_to_str(rule.night_end),
        "valid_days": rule.valid_days,
        "remark": rule.remark,
        "sort_order": rule.sort_order,
        "is_active": rule.is_active,
    }


def _name_hint(mapping: MeituanDealMapping) -> dict | None:
    """团购名称里的权益和配置不一致时返回名称里的权益，提醒店长核对。"""
    guess = guess_reward_from_name(mapping.deal_name)
    if guess is None or guess == (mapping.reward_type, mapping.reward_value):
        return None
    return {"reward_type": guess[0].value, "reward_value": guess[1]}


@router.get("/deal-mappings", response_model=ResponseModel)
def list_deal_mappings(
    platform: int | None = Query(None, ge=1, le=2),
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, store_id)
    query = select(MeituanDealMapping).order_by(MeituanDealMapping.id.desc())
    if store_id:
        query = query.where(
            or_(MeituanDealMapping.store_id == store_id, MeituanDealMapping.store_id.is_(None))
        )
    if platform is not None:
        query = query.where(MeituanDealMapping.platform == platform)
    rows = db.scalars(query).all()
    store_names = {s.id: s.name for s in db.scalars(select(Store)).all()}
    return ResponseModel(
        data=[
            {
                "id": r.id,
                "store_id": r.store_id,
                "store_name": store_names.get(r.store_id) if r.store_id else None,
                "deal_id": r.deal_id,
                "deal_name": r.deal_name,
                "reward_type": r.reward_type.value,
                "reward_value": r.reward_value,
                "platform": getattr(r, "platform", 1) or 1,
                "is_active": r.is_active,
                "limit_per_user": mapping_limit_per_user(r),
                "confirmed": r.confirmed_at is not None,
                "name_hint": _name_hint(r),
            }
            for r in rows
        ]
    )


@contextmanager
def _saving_deal(db: Session):
    """逐个保存：连点或两个人同时保存同一个团购，不会建出两条一样的配置。"""
    with RedisLock(PENDING_LOCK, expire=30, wait=5) as lock:
        if not lock.acquired:
            raise HTTPException(status_code=409, detail="正在处理其他团购，请稍后再试")
        # 结束等锁前的读快照
        db.commit()
        yield


@router.post("/deal-mappings", response_model=ResponseModel)
def create_deal_mapping(
    body: DealMappingCreateRequest,
    background: BackgroundTasks,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, body.store_id)
    if body.store_id is not None and not db.get(Store, body.store_id):
        raise HTTPException(status_code=404, detail="门店不存在")
    deal_id = (body.deal_id or "").strip()
    if not deal_id:
        raise HTTPException(status_code=400, detail="Deal ID 不能为空")
    store_filter = (
        MeituanDealMapping.store_id == body.store_id
        if body.store_id is not None
        else MeituanDealMapping.store_id.is_(None)
    )
    with _saving_deal(db):
        dup = db.scalar(
            select(MeituanDealMapping).where(
                MeituanDealMapping.deal_id == deal_id,
                MeituanDealMapping.platform == body.platform,
                MeituanDealMapping.is_active == 1,
                store_filter,
            )
        )
        if dup:
            raise HTTPException(status_code=400, detail="该适用范围下已存在相同 Deal ID 的映射，请直接编辑")
        limit = body.limit_per_user
        if "limit_per_user" not in body.model_fields_set:
            limit = guess_limit_per_user_from_name(body.deal_name or "")
        row = MeituanDealMapping(
            store_id=body.store_id,
            deal_id=deal_id,
            deal_name=body.deal_name,
            reward_type=body.reward_type,
            reward_value=body.reward_value,
            platform=body.platform,
            is_active=body.is_active,
            limit_per_user=limit,
            confirmed_at=datetime.now(),
        )
        db.add(row)
        if body.is_active:
            mark_pending_resolved(db, platform=body.platform, deal_id=deal_id, store_id=body.store_id)
        db.commit()
        db.refresh(row)
    background.add_task(redeem_waiting, row.platform, row.deal_id)
    return ResponseModel(message="已添加", data={"id": row.id})


@router.put("/deal-mappings/{mapping_id}", response_model=ResponseModel)
def update_deal_mapping(
    mapping_id: int,
    body: DealMappingUpdateRequest,
    background: BackgroundTasks,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    row = db.get(MeituanDealMapping, mapping_id)
    if not row:
        raise HTTPException(status_code=404, detail="映射不存在")
    assert_store_access(admin, row.store_id)
    if "store_id" in body.model_fields_set:
        if not is_hq(admin) and body.store_id != row.store_id:
            raise HTTPException(status_code=403, detail="仅总部可修改映射适用门店")
        if body.store_id is not None and not db.get(Store, body.store_id):
            raise HTTPException(status_code=404, detail="门店不存在")
        target_filter = (
            MeituanDealMapping.store_id == body.store_id
            if body.store_id is not None
            else MeituanDealMapping.store_id.is_(None)
        )
        dup = db.scalar(
            select(MeituanDealMapping).where(
                MeituanDealMapping.id != row.id,
                MeituanDealMapping.deal_id == row.deal_id,
                MeituanDealMapping.platform == (getattr(row, "platform", 1) or 1),
                MeituanDealMapping.is_active == 1,
                target_filter,
            )
        )
        if dup:
            raise HTTPException(status_code=400, detail="目标门店下已存在相同 Deal ID 的映射")
        row.store_id = body.store_id
    if body.deal_name is not None:
        row.deal_name = body.deal_name.strip() or row.deal_name
    if body.reward_type is not None:
        row.reward_type = body.reward_type
    if body.reward_value is not None:
        row.reward_value = body.reward_value
    if body.is_active is not None:
        row.is_active = body.is_active
    if body.limit_per_user is not None:
        row.limit_per_user = body.limit_per_user
    if body.reward_type is not None or body.reward_value is not None:
        if body.limit_per_user is None:
            row.limit_per_user = mapping_limit_per_user(row)
        row.confirmed_at = datetime.now()
    if row.is_active:
        mark_pending_resolved(db, platform=row.platform or 1, deal_id=row.deal_id, store_id=row.store_id)
    db.commit()
    db.refresh(row)
    # 改适用门店或重新启用后，可能有等待中的券可以兑换了
    background.add_task(redeem_waiting, row.platform or 1, row.deal_id)
    return ResponseModel(
        message="映射已更新",
        data={
            "id": row.id,
            "store_id": row.store_id,
            "deal_id": row.deal_id,
            "deal_name": row.deal_name,
            "reward_type": row.reward_type.value,
            "reward_value": row.reward_value,
            "is_active": row.is_active,
            "limit_per_user": row.limit_per_user,
        },
    )


@router.put("/deal-mappings/{mapping_id}/limit", response_model=ResponseModel)
def update_deal_mapping_limit(
    mapping_id: int,
    limit_per_user: int = Query(1, ge=0, le=10),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    row = db.get(MeituanDealMapping, mapping_id)
    if not row:
        raise HTTPException(status_code=404, detail="映射不存在")
    assert_store_access(admin, row.store_id)
    row.limit_per_user = limit_per_user
    db.commit()
    return ResponseModel(
        message="已更新限兑",
        data={"id": row.id, "limit_per_user": row.limit_per_user},
    )


@router.post("/deal-mappings/confirm", response_model=ResponseModel)
def confirm_deal_mappings(
    body: DealMappingConfirmRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """店长核对过，现有权益无误。"""
    rows = db.scalars(select(MeituanDealMapping).where(MeituanDealMapping.id.in_(body.ids))).all()
    for row in rows:
        assert_store_access(admin, row.store_id)
        # 没核对过的映射按名称限兑，核对后以这里的数值为准
        row.limit_per_user = mapping_limit_per_user(row)
        row.confirmed_at = datetime.now()
    db.commit()
    return ResponseModel(message=f"已核对 {len(rows)} 条", data={"count": len(rows)})


@router.post("/deal-mappings/sync", response_model=ResponseModel)
def sync_deal_mappings(
    body: DealSyncRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """从云飞同步团购列表，没建过卡的进入待确认。"""
    store_id = scope_store_id(admin, body.store_id)
    query = select(Store).where(Store.status == 1).order_by(Store.id)
    if store_id:
        query = query.where(Store.id == store_id)
    jobs = [
        (store.id, store.name, platform, store.yunfei_shop_id.strip())
        for store in db.scalars(query).all()
        for platform in sync_platforms(store)
    ]
    if not jobs:
        raise HTTPException(status_code=400, detail="还没有填写云飞门店 ID，请先到“门店管理”里填写")
    results = []
    for job_store_id, store_name, platform, shop_id in jobs:
        item = {"store_id": job_store_id, "store_name": store_name, "platform": platform}
        try:
            item.update(sync_store_deals(db, job_store_id, platform, shop_id))
        except ValueError as e:
            item["error"] = str(e)
        results.append(item)
    return ResponseModel(data=results)


@router.get("/deal-mappings/pending", response_model=ResponseModel)
def list_pending_deal_mappings(
    platform: int | None = Query(None, ge=1, le=2),
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """同一个团购在几家店都待确认时合并成一条。"""
    store_id = scope_store_id(admin, store_id)
    query = select(PendingDealMapping).where(PendingDealMapping.status == "pending")
    waiting_query = select(
        WaitingRedemption.platform, WaitingRedemption.deal_id, func.count()
    ).where(WaitingRedemption.status == "waiting")
    if platform is not None:
        query = query.where(PendingDealMapping.platform == platform)
    if store_id:
        query = query.where(pending_store_filter(store_id))
        waiting_query = waiting_query.where(WaitingRedemption.store_id == store_id)
    waiting = {
        (p, deal_id): count
        for p, deal_id, count in db.execute(
            waiting_query.group_by(WaitingRedemption.platform, WaitingRedemption.deal_id)
        ).all()
    }
    stores = db.scalars(select(Store).order_by(Store.id)).all()
    open_stores = [s for s in stores if s.status == 1]
    names = {s.id: s.name for s in stores}
    items: dict[tuple, dict] = {}
    for r in db.scalars(query.order_by(PendingDealMapping.id.desc())).all():
        key = (r.platform, r.deal_id)
        if key not in items:
            previous = r.previous_deal_id and db.scalar(
                select(MeituanDealMapping).where(
                    MeituanDealMapping.deal_id == r.previous_deal_id,
                    MeituanDealMapping.platform == r.platform,
                    MeituanDealMapping.is_active == 1,
                )
            )
            named = infer_store_from_deal_name(open_stores, r.deal_name or "")
            channel_store = db.get(Store, r.store_id) if r.store_id else None
            if store_id:
                scope = store_id
            elif named:
                scope = named.id
            elif r.platform == 1 or (channel_store and channel_store.douyin_coupon_provider == "yunfei"):
                # 平台验券时已经校验过门店，默认全门店通用
                scope = None
            else:
                scope = r.store_id
            items[key] = {
                "id": r.id,
                "deal_id": r.deal_id,
                "deal_name": r.deal_name,
                "platform": r.platform,
                "price": float(r.price) if r.price is not None else None,
                "suggested_reward_type": r.suggested_reward_type.value if r.suggested_reward_type else None,
                "suggested_reward_value": r.suggested_reward_value,
                "suggestion_from": r.suggestion_from,
                "suggested_limit": mapping_limit_per_user(previous)
                if previous
                else guess_limit_per_user_from_name(r.deal_name or ""),
                "suggested_store_id": scope,
                "store_names": [],
                "waiting_count": waiting.get(key, 0),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        if r.store_id in names:
            items[key]["store_names"].append(names[r.store_id])
    # 有顾客在等的排前面
    return ResponseModel(data=sorted(items.values(), key=lambda i: -i["waiting_count"]))


@router.post("/deal-mappings/pending/{pending_id}/resolve", response_model=ResponseModel)
def resolve_pending_deal_mapping(
    pending_id: int,
    body: PendingDealResolveRequest,
    background: BackgroundTasks,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, body.store_id)
    if body.store_id is not None and not db.get(Store, body.store_id):
        raise HTTPException(status_code=404, detail="门店不存在")
    if body.reward_type is None or not body.reward_value or body.reward_value < 1:
        raise HTTPException(status_code=400, detail="请选择发什么卡，并填写天数、小时数或次数")
    with _saving_deal(db):
        pending = db.get(PendingDealMapping, pending_id)
        if not pending or pending.status != "pending":
            raise HTTPException(status_code=404, detail="待确认的团购不存在或已处理")
        name = (body.deal_name or "").strip() or pending.deal_name
        limit = body.limit_per_user
        mapping = resolve_pending_deal(
            db,
            pending,
            store_id=body.store_id,
            reward_type=body.reward_type,
            reward_value=body.reward_value,
            limit_per_user=limit if limit is not None else guess_limit_per_user_from_name(name or ""),
            deal_name=name,
        )
        db.commit()
    background.add_task(redeem_waiting, mapping.platform, mapping.deal_id)
    return ResponseModel(
        message="已设置，等待中的券会自动兑换",
        data={
            "id": mapping.id,
            "deal_id": mapping.deal_id,
            "deal_name": mapping.deal_name,
            "reward_type": mapping.reward_type.value,
            "reward_value": mapping.reward_value,
            "limit_per_user": mapping.limit_per_user,
        },
    )


@router.post("/deal-mappings/pending/{pending_id}/dismiss", response_model=ResponseModel)
def dismiss_pending_deal_mapping(
    pending_id: int,
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, store_id)
    pending = db.get(PendingDealMapping, pending_id)
    if (
        not pending
        or pending.status != "pending"
        or (store_id and pending.store_id not in (None, store_id))
    ):
        raise HTTPException(status_code=404, detail="待确认的团购不存在或已处理")
    # 列表里几家店合并成一条，忽略时也一起忽略
    query = select(PendingDealMapping).where(
        PendingDealMapping.status == "pending",
        PendingDealMapping.platform == pending.platform,
        PendingDealMapping.deal_id == pending.deal_id,
    )
    if store_id:
        query = query.where(pending_store_filter(store_id))
    for row in db.scalars(query).all():
        row.status = "dismissed"
    decline_waiting(db, platform=pending.platform, deal_id=pending.deal_id, store_id=store_id)
    db.commit()
    return ResponseModel(message="已忽略")


@router.get("/coupons", response_model=ResponseModel)
def list_coupons(
    user_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = select(Coupon)
    related: set[int] | None = None
    if is_store_admin(admin):
        related = store_related_user_ids(db, require_store_bound(admin))
        if not related:
            return ResponseModel(data=[])
        query = query.where(Coupon.user_id.in_(related))
    if user_id:
        if related is not None and user_id not in related:
            return ResponseModel(data=[])
        query = query.where(Coupon.user_id == user_id)
    rows = db.scalars(query.order_by(Coupon.id.desc()).limit(100)).all()
    return ResponseModel(
        data=[
            {
                "id": c.id,
                "user_id": c.user_id,
                "coupon_name": c.coupon_name,
                "discount_type": c.discount_type,
                "discount_val": float(c.discount_val or 0),
                "min_amount": float(c.min_amount or 0),
                "expire_date": str(c.expire_date) if c.expire_date else None,
                "status": c.status,
            }
            for c in rows
        ]
    )


@router.post("/coupons", response_model=ResponseModel)
def create_coupon(
    body: CouponCreateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    _assert_store_related_user(db, admin, body.user_id)
    user = db.get(User, body.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    coupon = Coupon(
        user_id=body.user_id,
        coupon_name=body.coupon_name,
        discount_type=body.discount_type,
        discount_val=Decimal(str(body.discount_val)),
        min_amount=Decimal(str(body.min_amount)),
        expire_date=date.today() + timedelta(days=body.expire_days),
        status=0,
    )
    db.add(coupon)
    db.commit()
    db.refresh(coupon)
    return ResponseModel(message="已发放", data={"id": coupon.id})


@router.delete("/coupons/{coupon_id}", response_model=ResponseModel)
def delete_coupon(
    coupon_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    coupon = db.get(Coupon, coupon_id)
    if not coupon:
        raise HTTPException(status_code=404, detail="优惠券不存在")
    _assert_store_related_user(db, admin, coupon.user_id)
    if coupon.status == 1:
        raise HTTPException(status_code=400, detail="已使用的优惠券不可删除")
    db.delete(coupon)
    db.commit()
    return ResponseModel(message="已删除")


@router.get("/seats", response_model=ResponseModel)
def list_seats(
    store_id: int = Query(1),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, store_id) or store_id
    assert_store_access(admin, store_id)
    zones = {
        z.id: z.name
        for z in db.scalars(select(Zone).where(Zone.store_id == store_id)).all()
    }
    seats = list(
        db.scalars(
            select(Seat).where(Seat.store_id == store_id, Seat.is_buffer == 0)
        ).all()
    )
    seats.sort(key=lambda s: seat_code_to_slot(s.seat_code) or 9999)
    return ResponseModel(
        data=[
            {
                "id": s.id,
                "seat_code": s.seat_code,
                "zone_name": zones.get(s.zone_id, "-"),
                "seat_type": s.seat_type,
                "has_outlet": s.has_outlet,
                "has_curtain": s.has_curtain,
                "pos_x": s.pos_x,
                "pos_y": s.pos_y,
                "status": s.status,
            }
            for s in seats
        ]
    )


@router.patch("/seats/{seat_id}/status", response_model=ResponseModel)
def update_seat_status(
    seat_id: int,
    status: int = Query(..., ge=0, le=1),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    seat = db.get(Seat, seat_id)
    if not seat:
        raise HTTPException(status_code=404, detail="座位不存在")
    assert_store_access(admin, seat.store_id)
    seat.status = status
    db.commit()
    return ResponseModel(message="已更新")


@router.get("/stores/{store_id}/seats/summary", response_model=ResponseModel)
def admin_store_seats_summary(
    store_id: int,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    try:
        return ResponseModel(data=store_seat_summary(db, store_id))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/stores/{store_id}/ensure-seats", response_model=ResponseModel)
def admin_ensure_store_seats(
    store_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    if getattr(store, "seat_map_mode", "legacy") != "legacy":
        raise HTTPException(status_code=400, detail="图片座位图门店不能补全标准 1–28 座，请在座位图编辑器中配置")
    result = migrate_store_seat_codes(db, store)
    db.commit()
    summary = store_seat_summary(db, store_id)
    return ResponseModel(
        message=f"已补全座位，迁移 {result['renamed']} 个、新增 {result['added']} 个",
        data={**summary, "added": result["added"], "renamed": result["renamed"]},
    )


@router.get("/stores", response_model=ResponseModel)
def list_stores_admin(admin: AdminUser = Depends(get_current_admin), db: Session = Depends(get_db)):
    q = select(Store).order_by(Store.id)
    sid = scope_store_id(admin, None)
    if sid:
        q = q.where(Store.id == sid)
    stores = db.scalars(q).all()
    if not is_hq(admin) and not has_permission(admin, "stores"):
        return ResponseModel(data=[
            {
                "id": store.id,
                "name": store.name,
                "seat_map_mode": store.seat_map_mode or "legacy",
                "status": store.status,
            }
            for store in stores
        ])
    return ResponseModel(data=[_store_to_admin_item(s) for s in stores])


@router.get("/stores/{store_id}", response_model=ResponseModel)
def get_store_admin(
    store_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    return ResponseModel(data=_store_to_admin_item(store))


_CHANNEL_FIELDS = {1: "coupon_provider", 2: "douyin_coupon_provider"}


def _check_coupon_channels(db: Session, data: dict, store: Store | None = None) -> None:
    """整理并校验核销通道和门店 ID，结果写回 data。"""
    for field in _CHANNEL_FIELDS.values():
        if field in data:
            raw = (data[field] or "").strip().lower()
            if raw and raw not in ("yunlaoban", "yunfei"):
                raise HTTPException(status_code=400, detail="核销通道仅支持 yunlaoban 或 yunfei")
            data[field] = raw or None
    for field in ("meituan_shop_id", "yunfei_shop_id"):
        if field in data:
            data[field] = (data[field] or "").strip() or None

    def final(field: str):
        return data[field] if field in data else getattr(store, field, None)

    shop_id = final("yunfei_shop_id")
    if not shop_id:
        if "yunfei" in (final("coupon_provider"), final("douyin_coupon_provider")):
            raise HTTPException(status_code=400, detail="核销通道选了云飞，请填写云飞门店 ID")
        return
    query = select(Store.name).where(Store.yunfei_shop_id == shop_id)
    if store is not None:
        query = query.where(Store.id != store.id)
    used_by = db.scalar(query)
    if used_by:
        raise HTTPException(status_code=400, detail=f"云飞门店 ID {shop_id} 已用于“{used_by}”，请核对")


def _channels_to_check(store: Store, data: dict) -> list[int]:
    """这次保存后要新用上云飞（或更换云飞门店）的平台。"""
    id_changed = data.get("yunfei_shop_id", store.yunfei_shop_id) != store.yunfei_shop_id
    return [
        platform
        for platform, field in _CHANNEL_FIELDS.items()
        if data.get(field, getattr(store, field)) == "yunfei"
        and (getattr(store, field) != "yunfei" or id_changed)
    ]


def _check_yunfei_switch(
    db: Session, store_id: int, platforms: list[int], yunfei_shop_id: str
) -> tuple[bool, str]:
    """换到云飞后团购编号可能和原通道不同，在售团购都确认过才切换。返回（能否切换, 给店长的说明）。"""
    problems = []
    names = "、".join(PLATFORM_LABELS[p] for p in platforms)
    yunfei_name = ""
    for platform in platforms:
        label = PLATFORM_LABELS[platform]
        try:
            result = sync_store_deals(db, store_id, platform, yunfei_shop_id)
        except ValueError as e:
            problems.append(str(e))
            continue
        yunfei_name = result["yunfei_store_name"]
        if result["pending"]:
            problems.append(f"还有 {result['pending']} 个{label}团购没有设置发什么卡，请先到“团购映射”设置，再回来切换")
    shown = f"云飞里的门店是“{yunfei_name}”。" if yunfei_name else ""
    if problems:
        return False, f"{names}核销通道没有切换，仍用原来的通道。{shown}{'；'.join(problems)}"
    return True, f"{names}已改用云飞核销。{shown}请用一张真实的券试一次"


@router.put("/stores/{store_id}", response_model=ResponseModel)
def update_store_admin(
    store_id: int,
    body: AdminStoreUpdateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")

    data = body.model_dump(exclude_unset=True)
    # 店长不可改收款账户绑定 / 权益隔离（总部财务配置）
    if not is_hq(admin):
        data.pop("pay_account_id", None)
        data.pop("benefits_isolated", None)
    for field in ("open_time", "close_time"):
        if field in data:
            try:
                data[field] = _parse_time(data[field])
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
    if "cover_images" in data:
        data["cover_images"] = _cover_images_to_store(data["cover_images"])
    if "pay_account_id" in data and data["pay_account_id"] is not None:
        acc = db.get(PayAccount, data["pay_account_id"])
        if not acc or acc.status != 1:
            raise HTTPException(status_code=400, detail="收款账户不存在或已停用")
    if "benefits_isolated" in data:
        data["benefits_isolated"] = 1 if data["benefits_isolated"] else 0
    _check_coupon_channels(db, data, store)
    to_check = _channels_to_check(store, data)
    held = {}
    if to_check:
        # 改用云飞前要先确认团购，通道的改动等检查通过再生效
        shop_id = data.get("yunfei_shop_id", store.yunfei_shop_id)
        in_use = "yunfei" in (store.coupon_provider, store.douyin_coupon_provider)
        fields = [*_CHANNEL_FIELDS.values(), *(["yunfei_shop_id"] if in_use else [])]
        held = {field: data.pop(field) for field in fields if field in data}

    for key, value in data.items():
        if key in ("latitude", "longitude") and value is not None:
            setattr(store, key, Decimal(str(value)))
        else:
            setattr(store, key, value)

    db.commit()
    notice = None
    if to_check:
        ok, notice = _check_yunfei_switch(db, store_id, to_check, shop_id)
        if ok:
            for key, value in held.items():
                setattr(store, key, value)
            db.commit()
    db.refresh(store)
    from app.api.routes.store import invalidate_store_cache

    invalidate_store_cache(store.id)
    return ResponseModel(message="已保存", data={**_store_to_admin_item(store), "notice": notice})


@router.get("/stores/{store_id}/pricing", response_model=ResponseModel)
def list_store_pricing(
    store_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    rules = db.scalars(
        select(PricingRule)
        .where(PricingRule.store_id == store_id)
        .order_by(PricingRule.sort_order, PricingRule.id)
    ).all()
    return ResponseModel(data=[_pricing_to_dict(r) for r in rules])


@router.post("/stores/{store_id}/pricing", response_model=ResponseModel)
def create_store_pricing(
    store_id: int,
    body: AdminPricingCreateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")

    try:
        night_start = _parse_time(body.night_start)
        night_end = _parse_time(body.night_end)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    rule = PricingRule(
        store_id=store_id,
        bill_type=body.bill_type,
        seat_type=body.seat_type,
        price=Decimal(str(body.price)),
        min_hours=body.min_hours,
        max_hours=body.max_hours,
        night_start=night_start,
        night_end=night_end,
        valid_days=body.valid_days,
        remark=body.remark,
        sort_order=body.sort_order,
        is_active=body.is_active,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    from app.api.routes.store import invalidate_store_cache

    invalidate_store_cache(store_id)
    return ResponseModel(message="已添加", data=_pricing_to_dict(rule))


@router.patch("/pricing/{rule_id}", response_model=ResponseModel)
def update_pricing_rule(
    rule_id: int,
    body: AdminPricingUpdateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    rule = db.get(PricingRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="价格规则不存在")
    assert_store_access(admin, rule.store_id)

    data = body.model_dump(exclude_unset=True)
    for field in ("night_start", "night_end"):
        if field in data:
            try:
                data[field] = _parse_time(data[field])
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))

    if "price" in data and data["price"] is not None:
        data["price"] = Decimal(str(data["price"]))

    for key, value in data.items():
        setattr(rule, key, value)

    db.commit()
    db.refresh(rule)
    from app.api.routes.store import invalidate_store_cache

    invalidate_store_cache(rule.store_id)
    return ResponseModel(message="已更新", data=_pricing_to_dict(rule))


@router.delete("/pricing/{rule_id}", response_model=ResponseModel)
def delete_pricing_rule(
    rule_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    rule = db.get(PricingRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="价格规则不存在")
    assert_store_access(admin, rule.store_id)
    sid = rule.store_id
    db.delete(rule)
    db.commit()
    from app.api.routes.store import invalidate_store_cache

    invalidate_store_cache(sid)
    return ResponseModel(message="已删除")


class AdminBalanceAdjustRequest(BaseModel):
    amount: float
    remark: str = "管理员调整余额"


class AdminStudyGoalUpdateRequest(BaseModel):
    study_goal: str | None = None


DEFAULT_NICKNAME = settings.default_nickname


def _needs_profile_setup(user: User) -> bool:
    return not user.avatar_url or user.nickname in (None, "", DEFAULT_NICKNAME)


def _assert_store_related_user(db: Session, admin: AdminUser, user_id: int) -> None:
    assert_store_related_user(db, admin, user_id)


def _user_admin_item(user: User) -> dict:
    goal = user.study_goal if user.study_goal in STUDY_GOAL_LABELS else None
    return {
        "id": user.id,
        "nickname": user.nickname,
        "phone": user.phone,
        "avatar_url": user.avatar_url,
        "title": user.title,
        "balance": float(user.balance or 0),
        "total_points": user.total_points or 0,
        "invite_code": user.invite_code,
        "study_goal": goal,
        "study_goal_label": STUDY_GOAL_LABELS.get(goal) if goal else None,
        "needs_profile_setup": _needs_profile_setup(user),
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def _reservation_admin_item(db: Session, r: Reservation) -> dict | None:
    from app.api.routes.reservation import _safe_to_item

    item = _safe_to_item(db, r)
    if not item:
        return None
    base = item.model_dump()
    user = db.get(User, r.user_id)
    base["user_id"] = r.user_id
    base["user_nickname"] = user.nickname if user else None
    base["user_phone"] = user.phone if user else None
    base["pay_type"] = r.pay_type.value if r.pay_type else None
    base["refund_remark"] = r.refund_remark
    unused_paid = is_unused_paid(r)
    if unused_paid:
        base["status_label"] = "未入座"
        base["status_hint"] = "已付款，预约时段内没有入座；没有申请过退款"
    base["refund_state"] = (
        "unused" if unused_paid
        else "pending" if r.status == 3 and (
            (r.pay_status == 0 and r.paid_at) or (r.pay_status == 1 and r.pay_type == PayType.wechat)
        )
        else "wechat_confirmed" if r.pay_status == 2 and r.refund_remark == "预约冲突或取消后到账，已原路退款"
        else "recorded" if r.pay_status == 2
        else None
    )
    from app.services.reservation_leave import (
        MONTHLY_LEAVE_LIMIT,
        count_used_leaves,
        is_monthly_leave_eligible,
        is_reservation_on_leave,
    )
    leave_eligible = is_monthly_leave_eligible(r) and r.pay_status == 1 and r.status in (0, 1)
    base["leave_eligible"] = leave_eligible
    if is_monthly_leave_eligible(r):
        base["leave_used"] = count_used_leaves(db, r)
        base["leave_limit"] = MONTHLY_LEAVE_LIMIT
        today_leave = is_reservation_on_leave(db, r.id)
        base["on_leave_today"] = today_leave is not None
        base["active_leave_range"] = (
            f"{today_leave.start_date} ~ {today_leave.end_date}" if today_leave else None
        )
    else:
        base["leave_used"] = 0
        base["leave_limit"] = 0
        base["on_leave_today"] = False
        base["active_leave_range"] = None
    return base


def _sync_reservation_rows_on_read(db: Session, rows: list[Reservation]) -> None:
    """列表读取时同步过期/自动入座，失败时不阻断列表返回。"""
    now = datetime.now()
    changed = False
    for row in rows:
        try:
            if finalize_expired_reservation(db, row, now):
                changed = True
            elif auto_checkin_reservation(db, row, when=now):
                changed = True
        except Exception:
            continue
    if not changed:
        return
    try:
        db.commit()
        for row in rows:
            db.refresh(row)
    except Exception:
        db.rollback()


@router.post("/reservations/{reservation_id}/cancel", response_model=ResponseModel)
def admin_cancel_reservation(
    reservation_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    from app.services.reservation_cancel import cancel_reservation
    user = db.get(User, reservation.user_id)
    return ResponseModel(message=cancel_reservation(
        db, reservation, user, "管理员取消预约", confirmed_by_admin=True
    ))


class AdminChangeSeatRequest(BaseModel):
    seat_id: int


class AdminSwapSeatsRequest(BaseModel):
    other_reservation_id: int


@router.get("/reservations/{reservation_id}/seat-options", response_model=ResponseModel)
def admin_reservation_seat_options(
    reservation_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    if reservation.pay_status != 1:
        raise HTTPException(status_code=400, detail="仅已付款订单可换座")
    if reservation.status not in (0, 1):
        raise HTTPException(status_code=400, detail="当前订单状态不可换座")
    if reservation.end_time <= datetime.now():
        raise HTTPException(status_code=400, detail="预约已结束，不可换座")

    current = db.get(Seat, reservation.seat_id)
    seats = seat_options_for_change(db, reservation, for_admin=True)
    empty_count = sum(1 for s in seats if s.get("selectable") and not s.get("can_swap"))
    swap_count = sum(1 for s in seats if s.get("can_swap"))
    if empty_count:
        hint = f"该时段有 {empty_count} 个空座，已排在列表前面"
    elif swap_count:
        hint = f"该时段没有空座，可与 {swap_count} 个已占用座位对调（对方整段预约会换到当前座位）"
    else:
        hint = "该时段没有可换的座位"
    return ResponseModel(
        data={
            "reservation_id": reservation.id,
            "order_no": reservation.order_no,
            "store_id": reservation.store_id,
            "current_seat_id": reservation.seat_id,
            "current_seat_code": current.seat_code if current else None,
            "start_time": reservation.start_time.isoformat(),
            "end_time": reservation.end_time.isoformat(),
            "empty_count": empty_count,
            "swap_count": swap_count,
            "hint": hint,
            "seats": seats,
        }
    )


@router.post("/reservations/{reservation_id}/change-seat", response_model=ResponseModel)
def admin_change_reservation_seat(
    reservation_id: int,
    body: AdminChangeSeatRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    with lock_seats(db, body.seat_id, reservations=[reservation]):
        conflict = seat_conflict_excluding(
            db,
            body.seat_id,
            reservation.start_time,
            reservation.end_time,
            reservation.id,
        )
        try:
            if conflict:
                assert_store_access(admin, conflict.store_id)
                db.refresh(conflict, with_for_update=True)
                old_seat, new_seat = swap_reservation_seats(db, reservation, conflict)
                message = f"已对调：{old_seat.seat_code} ↔ {new_seat.seat_code}"
            else:
                new_seat, old_seat = change_reservation_seat(db, reservation, body.seat_id)
                message = f"已换座：{old_seat.seat_code} → {new_seat.seat_code}"
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        db.commit()
    db.refresh(reservation)
    return ResponseModel(
        message=message,
        data=_reservation_admin_item(db, reservation),
    )


@router.post("/reservations/{reservation_id}/swap-seats", response_model=ResponseModel)
def admin_swap_reservation_seats(
    reservation_id: int,
    body: AdminSwapSeatsRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    other = db.get(Reservation, body.other_reservation_id)
    if not reservation or not other:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    assert_store_access(admin, other.store_id)
    with lock_seats(db, reservations=[reservation, other]):
        try:
            seat_a, seat_b = swap_reservation_seats(db, reservation, other)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        log_admin_action(
            db,
            admin,
            "swap_reservation_seats",
            target_type="reservation",
            target_id=reservation.id,
            detail=f"{reservation.order_no}<->{other.order_no} {seat_a.seat_code}<->{seat_b.seat_code}",
        )
        db.commit()
    db.refresh(reservation)
    db.refresh(other)
    return ResponseModel(
        message=f"已对调：{seat_a.seat_code} ↔ {seat_b.seat_code}",
        data={
            "left": _reservation_admin_item(db, reservation),
            "right": _reservation_admin_item(db, other),
        },
    )


@in_worker(router.post("/reservations/{reservation_id}/remote-unlock", response_model=ResponseModel))
async def admin_reservation_remote_unlock(
    reservation_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    from app.services.reservation_leave import is_reservation_on_leave
    active_leave = is_reservation_on_leave(db, reservation.id)
    if active_leave:
        raise HTTPException(
            status_code=400,
            detail=f"该月卡当前处于请假停卡期（{active_leave.start_date} 至 {active_leave.end_date}），暂不可远程开门",
        )
    try:
        data = await admin_remote_unlock(db, reservation)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    db.commit()
    return ResponseModel(message="远程开门成功", data=data)


class AdminMonthlyLeavePreviewBody(BaseModel):
    start_date: date
    end_date: date


class AdminMonthlyLeaveCreateBody(BaseModel):
    start_date: date
    end_date: date
    target_seat_id: int | None = None
    reason: str | None = None


@router.get("/reservations/{reservation_id}/leaves", response_model=ResponseModel)
def admin_reservation_leaves(
    reservation_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    from app.services.reservation_leave import list_reservation_leaves_payload
    return ResponseModel(data=list_reservation_leaves_payload(db, reservation))


@router.post("/reservations/{reservation_id}/leaves/preview", response_model=ResponseModel)
def admin_reservation_leave_preview(
    reservation_id: int,
    body: AdminMonthlyLeavePreviewBody,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    from app.services.reservation_leave import preview_monthly_leave
    return ResponseModel(data=preview_monthly_leave(db, reservation, body.start_date, body.end_date))


@router.post("/reservations/{reservation_id}/leaves", response_model=ResponseModel)
def admin_reservation_leave_create(
    reservation_id: int,
    body: AdminMonthlyLeaveCreateBody,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    from app.services.reservation_leave import create_monthly_leave
    data = create_monthly_leave(
        db,
        reservation,
        start_date=body.start_date,
        end_date=body.end_date,
        admin=admin,
        target_seat_id=body.target_seat_id,
        reason=body.reason,
    )
    return ResponseModel(message="月卡请假已办理并顺延", data=data)


@router.post("/reservations/{reservation_id}/leaves/{leave_id}/cancel", response_model=ResponseModel)
def admin_reservation_leave_cancel(
    reservation_id: int,
    leave_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.models import ReservationLeave
    from app.services.reservation_leave import cancel_or_resume_monthly_leave

    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    leave = db.get(ReservationLeave, leave_id)
    if not leave or leave.reservation_id != reservation.id:
        raise HTTPException(status_code=404, detail="请假记录不存在")
    data = cancel_or_resume_monthly_leave(db, leave, admin)
    return ResponseModel(message=data["message"], data=data)


@router.post("/reservations/{reservation_id}/force-checkout", response_model=ResponseModel)
def admin_reservation_force_checkout(
    reservation_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    try:
        admin_force_checkout(db, reservation)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    db.commit()
    db.refresh(reservation)
    return ResponseModel(
        message="已强制离座",
        data=_reservation_admin_item(db, reservation),
    )


@router.get("/users", response_model=ResponseModel)
def list_users_admin(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: str | None = None,
    study_goal: str | None = Query(None, description="kaoyan|kaogong|other|unset"),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = select(User)
    if is_store_admin(admin):
        related = store_related_user_ids(db, require_store_bound(admin))
        if not related:
            return ResponseModel(
                data=PageResult(items=[], total=0, page=page, page_size=page_size)
            )
        query = query.where(User.id.in_(related))
    if keyword:
        kw = keyword.strip()
        if kw.isdigit():
            query = query.where(
                or_(User.id == int(kw), User.phone.contains(kw), User.invite_code.contains(kw))
            )
        else:
            query = query.where(or_(User.nickname.contains(kw), User.phone.contains(kw)))
    if study_goal == "unset":
        query = query.where(or_(User.study_goal.is_(None), User.study_goal == ""))
    elif study_goal in STUDY_GOAL_LABELS:
        query = query.where(User.study_goal == study_goal)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(User.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return ResponseModel(
        data=PageResult(
            items=[_user_admin_item(u) for u in rows],
            total=total or 0,
            page=page,
            page_size=page_size,
        )
    )


@router.get("/users/study-goal-stats", response_model=ResponseModel)
def user_study_goal_stats(
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = select(func.count()).select_from(User)
    goal_query = select(func.count())
    if is_store_admin(admin):
        related = store_related_user_ids(db, require_store_bound(admin))
        if not related:
            raise HTTPException(status_code=403, detail="无权访问其他门店用户")
        query = query.where(User.id.in_(related))
        goal_query = goal_query.where(User.id.in_(related))
    total = db.scalar(query) or 0
    breakdown = []
    filled = 0
    for key, label in STUDY_GOAL_LABELS.items():
        count = db.scalar(goal_query.where(User.study_goal == key)) or 0
        filled += count
        breakdown.append({"key": key, "label": label, "count": count})
    unset = total - filled
    breakdown.append({"key": "unset", "label": "未填写", "count": unset})
    return ResponseModel(
        data={
            "total": total,
            "filled": filled,
            "unset": unset,
            "breakdown": breakdown,
        }
    )


@router.get("/users/{user_id}", response_model=ResponseModel)
def get_user_admin(
    user_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    _assert_store_related_user(db, admin, user_id)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    order_count = db.scalar(
        select(func.count()).where(Reservation.user_id == user_id, Reservation.pay_status == 1)
    )
    card_count = db.scalar(
        select(func.count()).where(PeriodCard.user_id == user_id, PeriodCard.status == 1)
    )
    data = _user_admin_item(user)
    data["paid_order_count"] = order_count or 0
    data["active_card_count"] = card_count or 0
    return ResponseModel(data=data)


@router.get("/users/{user_id}/overview", response_model=ResponseModel)
def get_user_overview_admin(
    user_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    _assert_store_related_user(db, admin, user_id)
    try:
        data = user_overview(db, user_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    user = db.get(User, user_id)
    data["profile"] = _user_admin_item(user)
    data["profile"]["paid_order_count"] = db.scalar(
        select(func.count()).where(Reservation.user_id == user_id, Reservation.pay_status == 1)
    ) or 0
    data["profile"]["active_card_count"] = db.scalar(
        select(func.count()).where(PeriodCard.user_id == user_id, PeriodCard.status == 1)
    ) or 0
    return ResponseModel(data=data)


@router.post("/users/{user_id}/adjust-balance", response_model=ResponseModel)
def adjust_user_balance(
    user_id: int,
    body: AdminBalanceAdjustRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    _assert_store_related_user(db, admin, user_id)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    amount = Decimal(str(body.amount))
    if amount == 0:
        raise HTTPException(status_code=400, detail="调整金额不能为 0")
    if amount < 0 and user.balance + amount < 0:
        raise HTTPException(status_code=400, detail="余额不足，无法扣减")
    log_type = "recharge" if amount > 0 else "consume"
    try:
        add_wallet_log(db, user, log_type, abs(amount), body.remark)
    except ValueError:
        raise HTTPException(status_code=400, detail="余额不足，无法扣减")
    db.commit()
    db.refresh(user)
    return ResponseModel(message="余额已调整", data=_user_admin_item(user))


@router.put("/users/{user_id}/study-goal", response_model=ResponseModel)
def update_user_study_goal(
    user_id: int,
    body: AdminStudyGoalUpdateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    _assert_store_related_user(db, admin, user_id)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    if body.study_goal is not None and body.study_goal != "":
        if body.study_goal not in STUDY_GOAL_LABELS:
            raise HTTPException(status_code=400, detail="备考方向无效")
        user.study_goal = body.study_goal
    else:
        user.study_goal = None
    db.commit()
    db.refresh(user)
    return ResponseModel(message="备考方向已更新", data=_user_admin_item(user))


@router.delete("/users/{user_id}", response_model=ResponseModel)
def delete_user_admin(
    user_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """永久删除用户及预约/卡券/流水等关联数据（团购核销记录保留，仅解绑用户）。"""
    _assert_store_related_user(db, admin, user_id)
    try:
        summary = delete_user_cascade(db, user_id)
        db.commit()
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception:
        db.rollback()
        logging.getLogger(__name__).exception("delete user %s failed", user_id)
        raise HTTPException(status_code=500, detail="删除用户失败，请稍后重试") from None
    return ResponseModel(message="用户已删除", data=summary)


@router.get("/period-cards", response_model=ResponseModel)
def list_period_cards_admin(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user_id: int | None = None,
    keyword: str | None = None,
    card_type: str | None = None,
    expiring_days: int | None = Query(None, ge=1, le=90),
    status: int | None = None,
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, store_id)
    query = select(PeriodCard)
    if store_id:
        query = query.where(PeriodCard.store_id == store_id)
    if user_id:
        query = query.where(PeriodCard.user_id == user_id)
    if keyword and keyword.strip():
        kw = keyword.strip()
        user_conds = [User.phone.contains(kw), User.nickname.contains(kw)]
        if kw.isdigit():
            user_conds.append(User.id == int(kw))
        matched_user_ids = select(User.id).where(or_(*user_conds))
        card_conds = [
            PeriodCard.user_id.in_(matched_user_ids),
            PeriodCard.card_name.contains(kw),
        ]
        if kw.isdigit():
            card_conds.append(PeriodCard.user_id == int(kw))
        query = query.where(or_(*card_conds))
    if card_type:
        try:
            query = query.where(PeriodCard.card_type == CardType(card_type))
        except ValueError:
            pass
    if expiring_days is not None:
        today = date.today()
        query = query.where(
            PeriodCard.status == 1,
            PeriodCard.end_date.is_not(None),
            PeriodCard.end_date >= today,
            PeriodCard.end_date <= today + timedelta(days=expiring_days),
        )
    elif status is not None:
        query = query.where(PeriodCard.status == status)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(PeriodCard.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    today = date.today()
    repaired = False
    items = []
    for card in rows:
        if repair_misissued_card_validity(card):
            repaired = True
        items.append(period_card_admin_dict(db, card, today))
    if repaired:
        db.commit()
    return ResponseModel(
        data=PageResult(items=items, total=total or 0, page=page, page_size=page_size)
    )


class AdminIssuePeriodCardRequest(BaseModel):
    user_id: int
    card_type: str
    reward_value: int = 1
    store_id: int | None = None
    valid_days: int | None = None
    card_name: str | None = None
    remark: str | None = None
    allow_multi_use: bool | None = None


class AdminUpdatePeriodCardRequest(BaseModel):
    status: int | None = None
    card_type: str | None = None
    store_id: int | None = None
    end_date: date | None = None
    extend_days: int | None = None
    remaining_hours: float | None = None
    total_hours: float | None = None
    allow_multi_use: bool | None = None
    remaining_sessions: int | None = None
    total_sessions: int | None = None
    remark: str | None = None


@router.post("/period-cards", response_model=ResponseModel)
def issue_period_card_admin(
    body: AdminIssuePeriodCardRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, body.store_id)
    try:
        card_type = CardType(body.card_type)
    except ValueError as e:
        raise HTTPException(status_code=400, detail="卡类型无效") from e
    try:
        card = issue_admin_period_card(
            db,
            user_id=body.user_id,
            card_type=card_type,
            reward_value=body.reward_value,
            store_id=store_id,
            valid_days=body.valid_days,
            card_name=body.card_name,
            remark=body.remark,
            allow_multi_use=body.allow_multi_use,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    db.commit()
    db.refresh(card)
    return ResponseModel(message="期限卡已发放", data=period_card_admin_dict(db, card))


@router.patch("/period-cards/{card_id}", response_model=ResponseModel)
def update_period_card_admin(
    card_id: int,
    body: AdminUpdatePeriodCardRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    card = db.get(PeriodCard, card_id)
    if not card:
        raise HTTPException(status_code=404, detail="期限卡不存在")
    assert_store_access(admin, card.store_id)
    data = body.model_dump(exclude_unset=True)
    if "store_id" in data:
        new_store_id = data["store_id"]
        if new_store_id is not None:
            assert_store_access(admin, new_store_id)
            store = db.get(Store, new_store_id)
            if not store:
                raise HTTPException(status_code=404, detail="门店不存在")
        card.store_id = new_store_id
        if card.meituan_receipt:
            order = db.scalar(
                select(MeituanOrder).where(MeituanOrder.coupon_code == card.meituan_receipt)
            )
            if order:
                order.store_id = new_store_id
    try:
        card_type = CardType(body.card_type) if body.card_type else None
    except ValueError as e:
        raise HTTPException(status_code=400, detail="卡类型无效") from e
    try:
        update_admin_period_card(
            db,
            card,
            status=body.status,
            card_type=card_type,
            end_date=body.end_date,
            extend_days=body.extend_days,
            remaining_hours=Decimal(str(body.remaining_hours)) if body.remaining_hours is not None else None,
            total_hours=Decimal(str(body.total_hours)) if body.total_hours is not None else None,
            allow_multi_use=body.allow_multi_use,
            remaining_sessions=body.remaining_sessions,
            total_sessions=body.total_sessions,
            remark=body.remark,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    db.commit()
    db.refresh(card)
    return ResponseModel(message="期限卡已更新", data=period_card_admin_dict(db, card))


@router.get("/card-purchase-orders", response_model=ResponseModel)
def list_card_purchase_orders_admin(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user_id: int | None = None,
    store_id: int | None = None,
    pay_status: int | None = None,
    order_no: str | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, store_id)
    query = select(CardPurchaseOrder)
    if user_id:
        query = query.where(CardPurchaseOrder.user_id == user_id)
    if store_id:
        query = query.where(CardPurchaseOrder.store_id == store_id)
    if pay_status is not None:
        query = query.where(CardPurchaseOrder.pay_status == pay_status)
    if order_no:
        query = query.where(CardPurchaseOrder.order_no.contains(order_no.strip()))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(CardPurchaseOrder.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    items = []
    for order in rows:
        user = db.get(User, order.user_id)
        store = db.get(Store, order.store_id)
        card = db.get(PeriodCard, order.period_card_id) if order.period_card_id else None
        items.append({
            "id": order.id,
            "order_no": order.order_no,
            "user_id": order.user_id,
            "user_nickname": user.nickname if user else None,
            "user_phone": user.phone if user else None,
            "store_id": order.store_id,
            "store_name": store.name if store else None,
            "bill_type": order.bill_type.value,
            "bill_type_label": order.package_name or (card.card_name if card else None) or BILL_TYPE_LABELS.get(order.bill_type, order.bill_type.value),
            "package_id": order.package_id,
            "package_name": order.package_name,
            "amount": float(order.amount),
            "pay_type": order.pay_type.value if order.pay_type else None,
            "pay_status": order.pay_status,
            "period_card_id": order.period_card_id,
            "card_name": card.card_name if card else None,
            "created_at": order.created_at.isoformat() if order.created_at else None,
        })
    return ResponseModel(
        data=PageResult(items=items, total=total or 0, page=page, page_size=page_size)
    )


@router.get("/stats/verify-by-source", response_model=ResponseModel)
def verify_by_source(
    range: str = Query("30", description="7/30/90/365/month/all"),
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """按来源统计核销/入账金额：美团(含大众点评) / 抖音 / 微信支付(买卡+预约+充值)。"""
    today = date.today()
    sid = scope_store_id(admin, store_id)
    if range == "all":
        since = datetime(1970, 1, 1)
    elif range == "month":
        since = datetime.combine(today.replace(day=1), datetime.min.time())
    else:
        try:
            days = max(1, min(365, int(range)))
        except ValueError:
            days = 30
        since = datetime.combine(today - timedelta(days=days - 1), datetime.min.time())

    # 团购券核销 + 退款：join PeriodCard 拿 source
    mt_filters = [
        MeituanOrder.status.in_([MeituanOrderStatus.verified, MeituanOrderStatus.refunded]),
        MeituanOrder.verified_at >= since,
    ]
    if sid:
        mt_filters.append(MeituanOrder.store_id == sid)
    rows = db.execute(
        select(
            PeriodCard.source,
            MeituanOrder.status,
            func.coalesce(func.sum(MeituanOrder.deal_price), 0),
            func.count(MeituanOrder.id),
        )
        .join(PeriodCard, PeriodCard.meituan_receipt == MeituanOrder.coupon_code, isouter=True)
        .where(*mt_filters)
        .group_by(PeriodCard.source, MeituanOrder.status)
    ).all()
    meituan_amt = meituan_ref = 0.0
    meituan_cnt = meituan_ref_cnt = 0
    douyin_amt = douyin_ref = 0.0
    douyin_cnt = douyin_ref_cnt = 0
    for src, st, amt, cnt in rows:
        amt_f = float(amt or 0)
        cnt_i = int(cnt or 0)
        is_douyin = src == CardSource.douyin
        is_refund = st == MeituanOrderStatus.refunded
        if is_douyin and is_refund:
            douyin_ref += amt_f; douyin_ref_cnt += cnt_i
        elif is_douyin:
            douyin_amt += amt_f; douyin_cnt += cnt_i
        elif is_refund:
            meituan_ref += amt_f; meituan_ref_cnt += cnt_i
        else:
            meituan_amt += amt_f; meituan_cnt += cnt_i

    # 微信支付：买卡 + 预约 + 充值（pay_status: 1=已付, 2=已退）
    def _sum(model, amt_col, wechat_only=False, store_col=None):
        base = select(func.coalesce(func.sum(amt_col), 0), func.count()).where(
            model.created_at >= since
        )
        if wechat_only:
            base = base.where(model.pay_type == PayType.wechat)
        if sid and store_col is not None:
            base = base.where(store_col == sid)
        elif sid and model is RechargeOrder:
            # 充值无门店字段：按店筛选时不计入
            return (0.0, 0, 0.0, 0)
        paid = db.execute(base.where(model.pay_status == 1)).one()
        refunded = db.execute(base.where(model.pay_status == 2)).one()
        return (float(paid[0] or 0), int(paid[1] or 0), float(refunded[0] or 0), int(refunded[1] or 0))

    card_amt, card_cnt, card_ref, card_ref_cnt = _sum(
        CardPurchaseOrder, CardPurchaseOrder.amount, store_col=CardPurchaseOrder.store_id
    )
    resv_amt, resv_cnt, resv_ref, resv_ref_cnt = _sum(
        Reservation, Reservation.final_price, wechat_only=True, store_col=Reservation.store_id
    )
    recharge_amt, recharge_cnt, recharge_ref, recharge_ref_cnt = _sum(RechargeOrder, RechargeOrder.amount)
    wechat_amt = card_amt + resv_amt + recharge_amt
    wechat_cnt = card_cnt + resv_cnt + recharge_cnt
    wechat_ref = card_ref + resv_ref + recharge_ref
    wechat_ref_cnt = card_ref_cnt + resv_ref_cnt + recharge_ref_cnt

    gross = meituan_amt + douyin_amt + wechat_amt
    refund = meituan_ref + douyin_ref + wechat_ref
    net = gross - refund

    return ResponseModel(
        data={
            "range": range,
            "meituan": {"amount": round(meituan_amt, 2), "count": meituan_cnt,
                        "refund_amount": round(meituan_ref, 2), "refund_count": meituan_ref_cnt},
            "douyin": {"amount": round(douyin_amt, 2), "count": douyin_cnt,
                       "refund_amount": round(douyin_ref, 2), "refund_count": douyin_ref_cnt},
            "wechat_pay": {
                "amount": round(wechat_amt, 2), "count": wechat_cnt,
                "refund_amount": round(wechat_ref, 2), "refund_count": wechat_ref_cnt,
                "detail": {
                    "card_purchase": {"amount": card_amt, "count": card_cnt, "refund_amount": card_ref, "refund_count": card_ref_cnt},
                    "reservation": {"amount": resv_amt, "count": resv_cnt, "refund_amount": resv_ref, "refund_count": resv_ref_cnt},
                    "recharge": {"amount": recharge_amt, "count": recharge_cnt, "refund_amount": recharge_ref, "refund_count": recharge_ref_cnt},
                },
            },
            "refund": {"amount": round(refund, 2), "count": meituan_ref_cnt + douyin_ref_cnt + wechat_ref_cnt},
            "total": {"amount": round(net, 2), "gross": round(gross, 2), "count": meituan_cnt + douyin_cnt + wechat_cnt},
        }
    )


@router.get("/exchange-records", response_model=ResponseModel)
def list_exchange_records_admin(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user_id: int | None = None,
    keyword: str | None = None,
    status: str | None = None,
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, store_id)
    query = select(MeituanOrder)
    if store_id:
        query = query.where(MeituanOrder.store_id == store_id)
    if user_id:
        query = query.where(MeituanOrder.user_id == user_id)
    if keyword and keyword.strip():
        kw = keyword.strip()
        user_conds = [User.phone.contains(kw), User.nickname.contains(kw)]
        if kw.isdigit():
            user_conds.append(User.id == int(kw))
        matched_user_ids = select(User.id).where(or_(*user_conds))
        order_conds = [
            MeituanOrder.user_id.in_(matched_user_ids),
            MeituanOrder.coupon_code.contains(kw),
            MeituanOrder.deal_name.contains(kw),
        ]
        if kw.isdigit():
            order_conds.append(MeituanOrder.user_id == int(kw))
        query = query.where(or_(*order_conds))
    if status:
        query = query.where(MeituanOrder.status == status)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(MeituanOrder.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    month_start = datetime.combine(date.today().replace(day=1), datetime.min.time())
    month_conds = [
        MeituanOrder.status == MeituanOrderStatus.verified,
        MeituanOrder.verified_at >= month_start,
    ]
    if store_id:
        month_conds.append(MeituanOrder.store_id == store_id)
    month_verify_amount = db.scalar(
        select(func.coalesce(func.sum(MeituanOrder.deal_price), 0)).where(*month_conds)
    )
    month_verify_count = db.scalar(
        select(func.count()).where(*month_conds)
    ) or 0
    items = []
    for row in rows:
        user = db.get(User, row.user_id) if row.user_id else None
        items.append({
            "id": row.id,
            "user_id": row.user_id,
            "user_nickname": user.nickname if user else None,
            "user_phone": user.phone if user else None,
            "coupon_code": row.coupon_code,
            "deal_name": row.deal_name,
            "deal_type": row.deal_type,
            "deal_price": float(row.deal_price) if row.deal_price is not None else None,
            "status": row.status.value,
            "verified_at": row.verified_at.isoformat() if row.verified_at else None,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        })
    return ResponseModel(
        data={
            "items": items,
            "total": total or 0,
            "page": page,
            "page_size": page_size,
            "month_verify_amount": float(month_verify_amount or 0),
            "month_verify_count": int(month_verify_count),
        }
    )


@in_worker(router.post("/exchange-records/backfill-prices", response_model=ResponseModel))
async def backfill_exchange_prices(
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """从 meituan_raw / 核销 result 回填缺失的 deal_price；老抖音单再查一次 certificate/get。"""
    from app.services.coupon_price import extract_deal_price
    from app.services.douyin import DouyinService, use_douyin_official
    import httpx
    from app.core.config import settings

    rows = db.scalars(
        select(MeituanOrder).where(
            MeituanOrder.status == MeituanOrderStatus.verified,
            MeituanOrder.deal_price.is_(None),
        ).limit(3000)
    ).all()

    updated = 0
    client: httpx.AsyncClient | None = None
    try:
        for row in rows:
            raw = row.meituan_raw if isinstance(row.meituan_raw, dict) else None
            price = extract_deal_price(meituan_raw=raw)
            # 老抖音单：raw 无 amount 时用 encrypted_code 再查一次
            if price is None and isinstance(raw, dict) and use_douyin_official():
                encrypted_code = raw.get("encrypted_code")
                if not encrypted_code and isinstance(raw.get("raw_prepare"), dict):
                    rp = raw["raw_prepare"]
                    certs = rp.get("certificates_v2") or rp.get("certificates") or []
                    if certs and isinstance(certs[0], dict):
                        encrypted_code = certs[0].get("encrypted_code")
                if encrypted_code:
                    if client is None:
                        client = httpx.AsyncClient(timeout=settings.yunlaoban_timeout_sec)
                    try:
                        cert = await DouyinService._get_certificate(client, encrypted_code)
                    except Exception:
                        cert = None
                    if cert:
                        price = extract_deal_price(douyin_raw={"certificate": cert})
                        if price is not None and isinstance(raw, dict):
                            raw = dict(raw)
                            raw["_certificate_get"] = cert
            if price is None:
                continue
            row.deal_price = price
            if isinstance(raw, dict):
                raw = dict(raw)
                raw["deal_price"] = float(price)
                row.meituan_raw = raw
            updated += 1
    finally:
        if client is not None:
            await client.aclose()

    if updated:
        log_admin_action(
            db,
            admin,
            "exchange_price_backfill",
            target_type="meituan_order",
            detail=f"updated={updated}",
        )
        db.commit()
    return ResponseModel(message=f"已回填 {updated} 条", data={"updated": updated, "scanned": len(rows)})


@router.get("/wallet-logs", response_model=ResponseModel)
def list_wallet_logs_admin(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user_id: int | None = None,
    log_type: str | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = select(WalletLog)
    related: set[int] | None = None
    if is_store_admin(admin):
        related = store_related_user_ids(db, require_store_bound(admin))
        if not related:
            return ResponseModel(
                data=PageResult(items=[], total=0, page=page, page_size=page_size)
            )
        query = query.where(WalletLog.user_id.in_(related))
    if user_id:
        if related is not None and user_id not in related:
            return ResponseModel(
                data=PageResult(items=[], total=0, page=page, page_size=page_size)
            )
        query = query.where(WalletLog.user_id == user_id)
    if log_type:
        query = query.where(WalletLog.type == log_type)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(WalletLog.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    items = []
    for log in rows:
        user = db.get(User, log.user_id)
        items.append({
            "id": log.id,
            "user_id": log.user_id,
            "user_nickname": user.nickname if user else None,
            "type": log.type,
            "amount": float(log.amount or 0),
            "balance_after": float(log.balance_after or 0),
            "remark": log.remark,
            "created_at": log.created_at.isoformat() if log.created_at else None,
        })
    return ResponseModel(
        data=PageResult(items=items, total=total or 0, page=page, page_size=page_size)
    )


@router.get("/assistant/usage/daily", response_model=ResponseModel)
def assistant_usage_daily_admin(
    stat_date: date | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """某日 AI 使用汇总：谁用了、用了几次。"""
    day = stat_date or date.today()
    query = select(AssistantUsageDaily).where(AssistantUsageDaily.stat_date == day)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    chat_total = (
        db.scalar(
            select(func.coalesce(func.sum(AssistantUsageDaily.chat_count), 0)).where(
                AssistantUsageDaily.stat_date == day
            )
        )
        or 0
    )
    rows = db.scalars(
        query.order_by(AssistantUsageDaily.chat_count.desc(), AssistantUsageDaily.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = []
    for row in rows:
        user = db.get(User, row.user_id)
        items.append(
            {
                "id": row.id,
                "user_id": row.user_id,
                "user_nickname": user.nickname if user else None,
                "user_phone": user.phone if user else None,
                "stat_date": row.stat_date.isoformat(),
                "chat_count": int(row.chat_count or 0),
                "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
            }
        )
    return ResponseModel(
        data={
            "stat_date": day.isoformat(),
            "user_count": total,
            "chat_total": int(chat_total),
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )


@router.get("/assistant/chat-logs", response_model=ResponseModel)
def assistant_chat_logs_admin(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user_id: int | None = None,
    stat_date: date | None = None,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """AI 问答明细。"""
    query = select(AssistantChatLog)
    if user_id:
        query = query.where(AssistantChatLog.user_id == user_id)
    if stat_date:
        start = datetime.combine(stat_date, time.min)
        end = datetime.combine(stat_date, time.max)
        query = query.where(AssistantChatLog.created_at >= start, AssistantChatLog.created_at <= end)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(
        query.order_by(AssistantChatLog.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = []
    for row in rows:
        user = db.get(User, row.user_id)
        items.append(
            {
                "id": row.id,
                "user_id": row.user_id,
                "user_nickname": user.nickname if user else None,
                "user_phone": user.phone if user else None,
                "question": row.question,
                "reply": row.reply,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    return ResponseModel(
        data=PageResult(items=items, total=total, page=page, page_size=page_size)
    )


class KnowledgeUpdateRequest(BaseModel):
    content: str


@router.get("/knowledge", response_model=ResponseModel)
def get_knowledge_admin(_: object = Depends(get_current_admin)):
    content = assistant_service.load_knowledge()
    knowledge_rag.migrate_legacy_markdown_if_needed(assistant_service.load_knowledge)
    return ResponseModel(
        data={
            "content": content,
            "path": settings.knowledge_file or "backend/app/knowledge/zhixingdao_kb.md",
            "chars": len(content),
            "documents": knowledge_rag.list_documents(),
            "rag": knowledge_rag.rag_stats(),
        }
    )


@router.put("/knowledge", response_model=ResponseModel)
def update_knowledge_admin(
    body: KnowledgeUpdateRequest,
    _: object = Depends(get_current_admin),
):
    assistant_service.save_knowledge(body.content)
    if knowledge_rag.rag_available():
        knowledge_rag.sync_manual_document(body.content)
    content = assistant_service.load_knowledge()
    return ResponseModel(
        message="知识库已保存，AI 助手将使用最新内容",
        data={
            "chars": len(content),
            "documents": knowledge_rag.list_documents(),
            "rag": knowledge_rag.rag_stats(),
        },
    )


@router.post("/knowledge/upload", response_model=ResponseModel)
async def upload_knowledge_admin(
    file: UploadFile = File(...),
    mode: str = Query("replace", pattern="^(replace|append)$"),
    _: object = Depends(get_current_admin),
):
    """上传文档：RAG 模式下每份文档独立入库；关闭 RAG 时沿用覆盖/追加 Markdown。"""
    filename = (file.filename or "").strip()
    ext = Path(filename).suffix.lower()
    if ext not in assistant_service.KNOWLEDGE_ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="仅支持 .md / .txt / .docx 文档")

    raw = await file.read()
    if len(raw) > assistant_service.KNOWLEDGE_MAX_BYTES:
        raise HTTPException(status_code=400, detail="文档不能超过 2MB")
    if not raw.strip():
        raise HTTPException(status_code=400, detail="文件为空")

    try:
        text = assistant_service.parse_knowledge_upload(raw, ext=ext)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if knowledge_rag.rag_available():
        try:
            record = knowledge_rag.ingest_uploaded_file(
                filename=filename or f"document{ext}",
                ext=ext,
                raw=raw,
                text=text,
            )
            content = assistant_service.load_knowledge()
            return ResponseModel(
                message=f"文档已入库（{record['chunks']} 个片段）",
                data={
                    "chars": len(content),
                    "content": content,
                    "document": record,
                    "documents": knowledge_rag.list_documents(),
                    "rag": knowledge_rag.rag_stats(),
                    "filename": filename,
                },
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:
            # RAG 失败时回退到 Markdown，避免后台只看到 500
            logger.exception("知识库 RAG 入库失败，回退为普通保存: %s", e)
            try:
                merged = assistant_service.apply_knowledge_upload(text, mode=mode)
                assistant_service.save_knowledge(merged)
                content = assistant_service.load_knowledge()
                return ResponseModel(
                    message=f"向量入库失败，已改为普通知识库保存（{e}）",
                    data={
                        "content": content,
                        "chars": len(content),
                        "mode": mode,
                        "filename": filename,
                        "rag_fallback": True,
                        "rag_error": str(e),
                    },
                )
            except ValueError as ve:
                raise HTTPException(status_code=400, detail=str(ve)) from ve

    try:
        merged = assistant_service.apply_knowledge_upload(text, mode=mode)
        assistant_service.save_knowledge(merged)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    content = assistant_service.load_knowledge()
    return ResponseModel(
        message="知识库已从文档更新",
        data={
            "content": content,
            "chars": len(content),
            "mode": mode,
            "filename": filename,
        },
    )


@router.delete("/knowledge/documents/{doc_id}", response_model=ResponseModel)
def delete_knowledge_document_admin(
    doc_id: str,
    _: object = Depends(get_current_admin),
):
    if not knowledge_rag.delete_document(doc_id):
        raise HTTPException(status_code=404, detail="文档不存在")
    if doc_id == knowledge_rag.MANUAL_DOC_ID:
        assistant_service.save_knowledge("")
    return ResponseModel(
        message="文档已删除",
        data={
            "documents": knowledge_rag.list_documents(),
            "rag": knowledge_rag.rag_stats(),
        },
    )


@router.get("/knowledge/documents/{doc_id}", response_model=ResponseModel)
def get_knowledge_document_preview_admin(
    doc_id: str,
    _: object = Depends(get_current_admin),
):
    try:
        data = knowledge_rag.get_document_preview(
            doc_id,
            manual_loader=assistant_service.load_knowledge,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return ResponseModel(data=data)


@router.post("/system/migrate", response_model=ResponseModel)
def admin_run_schema_migrate(
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    result = run_schema_migrations(db)
    return ResponseModel(message="数据库结构检查完成", data=result)


@router.get("/system/status", response_model=ResponseModel)
def system_status_admin(_: object = Depends(get_current_admin), db: Session = Depends(get_db)):
    from app.services.yunlaoban import _use_mock

    pay_cert = Path(settings.wx_pay_key_path)
    kb_content = assistant_service.load_knowledge()
    rag_stats = knowledge_rag.rag_stats()
    yunlaoban_ok = bool(
        settings.yunlaoban_client_id and settings.yunlaoban_secret and settings.yunlaoban_shop_id
    )
    appid = (settings.wx_appid or "").strip()
    masked_appid = f"{appid[:6]}***" if len(appid) >= 6 else None
    migration = get_last_migration_result()

    unpaid_count = db.scalar(
        select(func.count()).where(
            Reservation.pay_status == 0,
            Reservation.status != 3,
        )
    ) or 0
    pending_deals = count_pending_deals(db)
    incomplete_stores: list[dict] = []
    for store in db.scalars(select(Store).where(Store.status == 1)).all():
        summary = store_seat_summary(db, store.id)
        if not summary["is_complete"]:
            incomplete_stores.append(summary)

    checks = [
        {
            "key": "wx_login",
            "name": "微信登录",
            "ok": settings.wx_login_configured or settings.pre_wechat_launch,
            "detail": "已配置 AppID" if settings.wx_login_configured else "审核期可用 dev 登录",
        },
        {
            "key": "wx_pay",
            "name": "微信支付",
            "ok": settings.wx_pay_configured and pay_cert.is_file(),
            "detail": "商户号+证书就绪" if settings.wx_pay_configured and pay_cert.is_file() else "未配置或证书缺失",
        },
        {
            "key": "ttlock",
            "name": "通通锁",
            "ok": bool((settings.ttlock_client_id or "").strip()),
            "detail": "已填凭证" if settings.ttlock_client_id else "未配置",
        },
        {
            "key": "yunlaoban",
            "name": "团购核销(云老板)",
            "ok": yunlaoban_ok and not _use_mock(),
            "detail": f"provider={settings.coupon_provider}, mock={_use_mock()}",
        },
        {
            "key": "yunfei",
            "name": "团购核销(云飞)",
            "ok": bool((settings.yunfei_app_id or "").strip() and (settings.yunfei_app_secret or "").strip()),
            "detail": "已填 YUNFEI_APP_ID/SECRET" if (settings.yunfei_app_id or "").strip() else "未配置",
        },
        {
            "key": "deepseek",
            "name": "AI 助手",
            "ok": settings.assistant_configured,
            "detail": "DeepSeek 已配置" if settings.assistant_configured else "缺少 DEEPSEEK_API_KEY",
        },
        {
            "key": "knowledge",
            "name": "AI 知识库",
            "ok": rag_stats.get("chunks", 0) > 0 or len(kb_content) > 100,
            "detail": f"RAG {rag_stats.get('documents', 0)} 文档 / {rag_stats.get('chunks', 0)} 片段"
            if rag_stats.get("enabled")
            else f"{len(kb_content)} 字",
        },
        {
            "key": "database",
            "name": "数据库结构",
            "ok": migration.get("status") in ("ok", "unknown") and not migration.get("errors"),
            "detail": f"回填小时卡 {migration.get('backfill_hours', 0)} 条"
            if migration.get("backfill_hours")
            else "结构已就绪",
        },
    ]

    return ResponseModel(
        data={
            "app_env": settings.app_env,
            "base_url": settings.base_url,
            "pre_wechat_launch": settings.pre_wechat_launch,
            "wx_appid": masked_appid,
            "checks": checks,
            "all_ok": all(c["ok"] for c in checks),
            "migration": migration,
            "ops_todos": {
                "unpaid_orders": unpaid_count,
                "pending_deal_mappings": pending_deals,
                "incomplete_seat_stores": incomplete_stores,
            },
            "health_alert_webhook": bool((settings.health_alert_webhook or "").strip()),
        }
    )


@router.get("/study/overview", response_model=ResponseModel)
def study_overview_admin(_: object = Depends(get_current_admin), db: Session = Depends(get_db)):
    today = date.today()
    week_since = today - timedelta(days=6)

    total_minutes = int(
        db.scalar(select(func.coalesce(func.sum(StudyStat.total_minutes), 0))) or 0
    )
    total_sessions = int(
        db.scalar(select(func.coalesce(func.sum(StudyStat.session_count), 0))) or 0
    )
    learner_count = db.scalar(select(func.count(func.distinct(StudyStat.user_id)))) or 0
    week_minutes = int(
        db.scalar(
            select(func.coalesce(func.sum(StudyStat.total_minutes), 0)).where(
                StudyStat.stat_date >= week_since
            )
        )
        or 0
    )
    week_learners = db.scalar(
        select(func.count(func.distinct(StudyStat.user_id))).where(StudyStat.stat_date >= week_since)
    ) or 0
    today_minutes = int(
        db.scalar(
            select(func.coalesce(func.sum(StudyStat.total_minutes), 0)).where(
                StudyStat.stat_date == today
            )
        )
        or 0
    )

    daily_rows = db.execute(
        select(
            StudyStat.stat_date,
            func.sum(StudyStat.total_minutes).label("minutes"),
            func.sum(StudyStat.session_count).label("sessions"),
        )
        .where(StudyStat.stat_date >= week_since)
        .group_by(StudyStat.stat_date)
        .order_by(StudyStat.stat_date)
    ).all()

    return ResponseModel(
        data={
            "total_minutes": total_minutes,
            "total_hours": total_minutes // 60,
            "total_sessions": total_sessions,
            "learner_count": learner_count,
            "week_minutes": week_minutes,
            "week_learners": week_learners,
            "today_minutes": today_minutes,
            "daily": [
                {
                    "date": str(r.stat_date),
                    "minutes": int(r.minutes or 0),
                    "sessions": int(r.sessions or 0),
                }
                for r in daily_rows
            ],
            "study_goal_breakdown": _study_goal_breakdown(db),
        }
    )


def _study_goal_breakdown(db: Session) -> list[dict]:
    items = []
    for key, label in STUDY_GOAL_LABELS.items():
        count = db.scalar(select(func.count()).where(User.study_goal == key)) or 0
        items.append({"key": key, "label": label, "count": count})
    unset = db.scalar(
        select(func.count()).where(or_(User.study_goal.is_(None), User.study_goal == ""))
    ) or 0
    items.append({"key": "unset", "label": "未填写", "count": unset})
    return items


@router.get("/study/leaderboard", response_model=ResponseModel)
def study_leaderboard_admin(
    days: int = Query(30, ge=1, le=365),
    store_id: int | None = None,
    limit: int = Query(50, ge=1, le=100),
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    since = date.today() - timedelta(days=days - 1)
    query = (
        select(
            StudyStat.user_id,
            func.sum(StudyStat.total_minutes).label("total_minutes"),
            func.sum(StudyStat.session_count).label("session_count"),
        )
        .where(StudyStat.stat_date >= since)
        .group_by(StudyStat.user_id)
    )
    if store_id:
        query = query.where(StudyStat.store_id == store_id)
    query = query.order_by(func.sum(StudyStat.total_minutes).desc()).limit(limit)
    rows = db.execute(query).all()

    items = []
    for i, row in enumerate(rows, 1):
        user = db.get(User, row.user_id)
        items.append({
            "rank": i,
            "user_id": row.user_id,
            "nickname": user.nickname if user else "学员",
            "phone": user.phone if user else None,
            "title": user.title if user else "小白",
            "study_goal": user.study_goal if user and user.study_goal in STUDY_GOAL_LABELS else None,
            "study_goal_label": (
                STUDY_GOAL_LABELS.get(user.study_goal)
                if user and user.study_goal in STUDY_GOAL_LABELS
                else None
            ),
            "total_minutes": int(row.total_minutes or 0),
            "session_count": int(row.session_count or 0),
        })
    return ResponseModel(data=items)


class AdminStoreCreateRequest(BaseModel):
    name: str
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    open_time: str | None = None
    close_time: str | None = None
    wifi_name: str | None = None
    wifi_password: str | None = None
    cover_images: list[str] | None = None
    meituan_shop_id: str | None = None
    coupon_provider: str | None = None
    douyin_coupon_provider: str | None = None
    yunfei_shop_id: str | None = None
    pay_account_id: int | None = None
    benefits_isolated: int = 0


class AdminPayAccountCreateRequest(BaseModel):
    name: str
    mchid: str
    serial_no: str
    api_v3_key: str
    key_path: str
    cert_path: str | None = None
    public_key_id: str | None = None
    public_key_path: str | None = None
    status: int = 1


class AdminPayAccountUpdateRequest(BaseModel):
    name: str | None = None
    mchid: str | None = None
    serial_no: str | None = None
    api_v3_key: str | None = None  # 空或省略表示不修改
    key_path: str | None = None
    cert_path: str | None = None
    public_key_id: str | None = None
    public_key_path: str | None = None
    status: int | None = None


class AdminBannerCreateRequest(BaseModel):
    ribbon: str | None = None
    title_line1: str | None = None
    title_line2: str | None = None
    date_label: str | None = None
    date_range: str | None = None
    cta_text: str | None = None
    layout_type: str = "text"
    image_url: str | None = None
    link_path: str | None = None
    is_active: int = 1
    sort_order: int = 0


class AdminBannerUpdateRequest(BaseModel):
    ribbon: str | None = None
    title_line1: str | None = None
    title_line2: str | None = None
    date_label: str | None = None
    date_range: str | None = None
    cta_text: str | None = None
    layout_type: str | None = None
    image_url: str | None = None
    link_path: str | None = None
    is_active: int | None = None
    sort_order: int | None = None


class AdminCreateRequest(BaseModel):
    username: str
    password: str
    name: str | None = None
    role: str = ROLE_HQ
    store_id: int | None = None
    permissions: list[str] | None = None


class AdminUpdateRequest(BaseModel):
    name: str | None = None
    role: str | None = None
    store_id: int | None = None
    password: str | None = None
    permissions: list[str] | None = None
    status: int | None = None


def _persist_permissions_for_role(
    role: str, raw: list[str] | None, actor: AdminUser | None = None
) -> list[str] | None:
    if role == ROLE_HQ:
        return None
    if raw is None:
        perms = list(STORE_DEFAULT_PERMISSIONS)
    else:
        perms = normalize_permissions(ROLE_STORE, raw)
    if actor is not None and is_store_admin(actor):
        allowed = set(normalize_permissions(admin_role(actor), getattr(actor, "permissions", None)))
        perms = [key for key in perms if key in allowed]
    return perms


def _banner_dict(row: HomeBanner) -> dict:
    return {
        "id": row.id,
        "ribbon": row.ribbon,
        "title_line1": row.title_line1,
        "title_line2": row.title_line2,
        "date_label": row.date_label,
        "date_range": row.date_range,
        "cta_text": row.cta_text,
        "layout_type": row.layout_type or "text",
        "image_url": public_static_url(row.image_url),
        "link_path": row.link_path,
        "is_active": row.is_active,
        "sort_order": row.sort_order,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.post("/stores", response_model=ResponseModel)
def create_store_admin(
    body: AdminStoreCreateRequest,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    try:
        open_time = _parse_time(body.open_time)
        close_time = _parse_time(body.close_time)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if body.pay_account_id:
        acc = db.get(PayAccount, body.pay_account_id)
        if not acc or acc.status != 1:
            raise HTTPException(status_code=400, detail="收款账户不存在或已停用")

    channels = body.model_dump(
        include={"meituan_shop_id", "yunfei_shop_id", *_CHANNEL_FIELDS.values()}
    )
    _check_coupon_channels(db, channels)
    store = Store(
        name=body.name.strip(),
        address=body.address,
        latitude=Decimal(str(body.latitude)) if body.latitude is not None else None,
        longitude=Decimal(str(body.longitude)) if body.longitude is not None else None,
        open_time=open_time,
        close_time=close_time,
        wifi_name=body.wifi_name,
        wifi_password=body.wifi_password,
        cover_images=_cover_images_to_store(body.cover_images or []),
        **channels,
        pay_account_id=body.pay_account_id,
        benefits_isolated=1 if body.benefits_isolated else 0,
        seat_map_mode="image",
        status=0,
    )
    db.add(store)
    db.commit()
    db.refresh(store)
    from app.api.routes.store import invalidate_store_cache

    invalidate_store_cache(store.id)
    return ResponseModel(message="门店已创建", data=_store_to_admin_item(store))


@router.get("/pay-accounts", response_model=ResponseModel)
def list_pay_accounts_admin(
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if is_store_admin(admin):
        sid = require_store_bound(admin)
        store = db.get(Store, sid)
        if not store or not store.pay_account_id:
            return ResponseModel(data=[])
        acc = db.get(PayAccount, store.pay_account_id)
        return ResponseModel(data=[_pay_account_public(acc)] if acc else [])
    rows = db.scalars(select(PayAccount).order_by(PayAccount.id)).all()
    return ResponseModel(data=[_pay_account_public(a) for a in rows])


@router.post("/pay-accounts", response_model=ResponseModel)
def create_pay_account_admin(
    body: AdminPayAccountCreateRequest,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    acc = PayAccount(
        name=body.name.strip(),
        mchid=body.mchid.strip(),
        serial_no=body.serial_no.strip(),
        api_v3_key=body.api_v3_key.strip(),
        key_path=body.key_path.strip(),
        cert_path=(body.cert_path or "").strip() or None,
        public_key_id=(body.public_key_id or "").strip() or None,
        public_key_path=(body.public_key_path or "").strip() or None,
        status=1 if body.status else 0,
    )
    if not acc.mchid or not acc.serial_no or not acc.api_v3_key or not acc.key_path:
        raise HTTPException(status_code=400, detail="商户号、证书序列号、APIv3密钥、私钥路径为必填")
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return ResponseModel(message="收款账户已创建", data=_pay_account_public(acc))


@router.put("/pay-accounts/{account_id}", response_model=ResponseModel)
def update_pay_account_admin(
    account_id: int,
    body: AdminPayAccountUpdateRequest,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    acc = db.get(PayAccount, account_id)
    if not acc:
        raise HTTPException(status_code=404, detail="收款账户不存在")
    data = body.model_dump(exclude_unset=True)
    if "api_v3_key" in data:
        key = (data.pop("api_v3_key") or "").strip()
        if key:
            acc.api_v3_key = key
    for k, v in data.items():
        if k in ("name", "mchid", "serial_no", "key_path") and isinstance(v, str):
            setattr(acc, k, v.strip())
        elif k in ("cert_path", "public_key_id", "public_key_path"):
            setattr(acc, k, (v or "").strip() or None)
        elif k == "status":
            acc.status = 1 if v else 0
    db.commit()
    db.refresh(acc)
    return ResponseModel(message="已保存", data=_pay_account_public(acc))


@router.post("/stores/upload-cover", response_model=ResponseModel)
async def upload_store_cover_admin(
    file: UploadFile = File(...),
    _: object = Depends(get_current_admin),
):
    """上传门店封面图，保存后写入 cover_images 列表。"""
    content_type = (file.content_type or "").lower()
    if content_type not in BANNER_IMAGE_TYPES:
        raise HTTPException(status_code=400, detail="仅支持 jpg / png / webp / gif")

    content = await file.read()
    if len(content) > 2_000_000:
        raise HTTPException(status_code=400, detail="图片不能超过 2MB")

    ext = BANNER_IMAGE_TYPES[content_type]
    STORE_COVER_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{ext}"
    (STORE_COVER_DIR / filename).write_bytes(content)

    return ResponseModel(
        data={
            "url": public_static_url(f"/static/stores/{filename}"),
            "path": f"/static/stores/{filename}",
        }
    )


class AdminCarouselSettingRequest(BaseModel):
    autoplay: bool = True
    interval: int = 5000
    circular: bool = True
    indicator_dots: bool = True
    hero_height: int = 680
    hero_mode: str = "fullscreen"
    share_title: str | None = None
    share_image_url: str | None = None


def _carousel_setting_dict(row: HomeCarouselSetting) -> dict:
    raw_share_img = (getattr(row, "share_image_url", None) or "").strip()
    return {
        "autoplay": bool(row.autoplay),
        "interval": row.interval,
        "circular": bool(row.circular),
        "indicator_dots": bool(row.indicator_dots),
        "hero_height": row.hero_height,
        "hero_mode": row.hero_mode or "fullscreen",
        "share_title": (getattr(row, "share_title", None) or "").strip(),
        "share_image_url": public_static_url(raw_share_img) if raw_share_img else "",
    }


def _get_or_create_carousel_setting(db: Session) -> HomeCarouselSetting:
    row = db.get(HomeCarouselSetting, 1)
    if row:
        return row
    row = HomeCarouselSetting(id=1)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/banners/carousel-settings", response_model=ResponseModel)
def get_carousel_settings_admin(_: object = Depends(get_current_admin), db: Session = Depends(get_db)):
    row = _get_or_create_carousel_setting(db)
    return ResponseModel(data=_carousel_setting_dict(row))


@router.put("/banners/carousel-settings", response_model=ResponseModel)
def update_carousel_settings_admin(
    body: AdminCarouselSettingRequest,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    row = _get_or_create_carousel_setting(db)
    row.autoplay = 1 if body.autoplay else 0
    row.interval = max(2000, min(body.interval, 20000))
    row.circular = 1 if body.circular else 0
    row.indicator_dots = 1 if body.indicator_dots else 0
    row.hero_height = max(360, min(body.hero_height, 880))
    row.hero_mode = body.hero_mode if body.hero_mode in ("fullscreen", "card") else "fullscreen"
    if body.share_title is not None:
        row.share_title = body.share_title.strip()[:100] or None
    if body.share_image_url is not None:
        row.share_image_url = body.share_image_url.strip()[:500] or None
    db.commit()
    db.refresh(row)
    from app.api.routes.home import invalidate_home_cache

    invalidate_home_cache()
    return ResponseModel(message="轮播设置已保存", data=_carousel_setting_dict(row))


@router.get("/banners", response_model=ResponseModel)
def list_banners_admin(_: object = Depends(get_current_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(HomeBanner).order_by(HomeBanner.sort_order, HomeBanner.id.desc())).all()
    return ResponseModel(data=[_banner_dict(r) for r in rows])


@router.post("/banners/upload-image", response_model=ResponseModel)
async def upload_banner_image_admin(
    file: UploadFile = File(...),
    _: object = Depends(get_current_admin),
):
    content_type = (file.content_type or "").lower()
    if content_type not in BANNER_IMAGE_TYPES:
        raise HTTPException(status_code=400, detail="仅支持 jpg / png / webp / gif")

    content = await file.read()
    if len(content) > 2_000_000:
        raise HTTPException(status_code=400, detail="图片不能超过 2MB")

    ext = BANNER_IMAGE_TYPES[content_type]
    BANNER_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{ext}"
    (BANNER_DIR / filename).write_bytes(content)

    base = settings.base_url.rstrip("/")
    return ResponseModel(data={"url": public_static_url(f"/static/banners/{filename}")})


@router.post("/banners", response_model=ResponseModel)
def create_banner_admin(
    body: AdminBannerCreateRequest,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    row = HomeBanner(**body.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    from app.api.routes.home import invalidate_home_cache

    invalidate_home_cache()
    return ResponseModel(message="已创建", data=_banner_dict(row))


@router.put("/banners/{banner_id}", response_model=ResponseModel)
def update_banner_admin(
    banner_id: int,
    body: AdminBannerUpdateRequest,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    row = db.get(HomeBanner, banner_id)
    if not row:
        raise HTTPException(status_code=404, detail="活动不存在")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    from app.api.routes.home import invalidate_home_cache

    invalidate_home_cache()
    return ResponseModel(message="已更新", data=_banner_dict(row))


@router.get("/point-logs", response_model=ResponseModel)
def list_point_logs_admin(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user_id: int | None = None,
    log_type: str | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = select(PointLog)
    related: set[int] | None = None
    if is_store_admin(admin):
        related = store_related_user_ids(db, require_store_bound(admin))
        if not related:
            return ResponseModel(
                data=PageResult(items=[], total=0, page=page, page_size=page_size)
            )
        query = query.where(PointLog.user_id.in_(related))
    if user_id:
        if related is not None and user_id not in related:
            return ResponseModel(
                data=PageResult(items=[], total=0, page=page, page_size=page_size)
            )
        query = query.where(PointLog.user_id == user_id)
    if log_type:
        query = query.where(PointLog.type == log_type)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(PointLog.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    type_labels = {
        "study": "自习",
        "invite": "邀请奖励",
        "invite_reward": "邀请好友",
        "exchange": "兑换",
    }
    items = []
    for log in rows:
        user = db.get(User, log.user_id)
        items.append({
            "id": log.id,
            "user_id": log.user_id,
            "user_nickname": user.nickname if user else None,
            "type": log.type,
            "type_label": type_labels.get(log.type, log.type),
            "points": log.points,
            "remark": log.remark,
            "created_at": log.created_at.isoformat() if log.created_at else None,
        })
    return ResponseModel(
        data=PageResult(items=items, total=total or 0, page=page, page_size=page_size)
    )


@router.get("/invites", response_model=ResponseModel)
def list_invites_admin(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = select(User).where(User.invited_by.isnot(None))
    related: set[int] | None = None
    if is_store_admin(admin):
        related = store_related_user_ids(db, require_store_bound(admin))
        if not related:
            return ResponseModel(
                data={
                    "stats": {"total_invites": 0, "inviter_count": 0},
                    "items": [],
                    "total": 0,
                    "page": page,
                    "page_size": page_size,
                }
            )
        query = query.where(or_(User.id.in_(related), User.invited_by.in_(related)))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(User.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    items = []
    for user in rows:
        inviter = db.get(User, user.invited_by) if user.invited_by else None
        items.append({
            "user_id": user.id,
            "nickname": user.nickname,
            "phone": user.phone,
            "invited_at": user.created_at.isoformat() if user.created_at else None,
            "inviter_id": inviter.id if inviter else None,
            "inviter_nickname": inviter.nickname if inviter else None,
            "inviter_code": inviter.invite_code if inviter else None,
        })

    if related is None:
        total_invites = db.scalar(select(func.count()).where(User.invited_by.isnot(None))) or 0
        inviter_count = db.scalar(
            select(func.count(func.distinct(User.invited_by))).where(User.invited_by.isnot(None))
        ) or 0
    else:
        total_invites = total or 0
        inviter_count = db.scalar(
            select(func.count(func.distinct(User.invited_by))).where(
                User.invited_by.isnot(None),
                or_(User.id.in_(related), User.invited_by.in_(related)),
            )
        ) or 0

    return ResponseModel(
        data={
            "stats": {
                "total_invites": total_invites,
                "inviter_count": inviter_count,
            },
            "items": items,
            "total": total or 0,
            "page": page,
            "page_size": page_size,
        }
    )


@router.get("/admins", response_model=ResponseModel)
def list_admins(actor: AdminUser = Depends(get_current_admin), db: Session = Depends(get_db)):
    if not has_permission(actor, "admins"):
        raise HTTPException(status_code=403, detail="无此模块权限")
    query = select(AdminUser)
    if is_store_admin(actor):
        sid = require_store_bound(actor)
        query = query.where(AdminUser.role == ROLE_STORE, AdminUser.store_id == sid)
    rows = db.scalars(query.order_by(AdminUser.id)).all()
    items = []
    for a in rows:
        store_name = None
        if a.store_id:
            st = db.get(Store, a.store_id)
            store_name = st.name if st else None
        role = admin_role(a)
        perms = normalize_permissions(role, getattr(a, "permissions", None))
        items.append({
            "id": a.id,
            "username": a.username,
            "name": a.name,
            "role": role,
            "store_id": a.store_id,
            "store_name": store_name,
            "status": a.status,
            "permissions": perms,
            "permission_summary": permission_summary(perms),
            "created_at": a.created_at.isoformat() if a.created_at else None,
        })
    return ResponseModel(data=items)


@router.post("/admins", response_model=ResponseModel)
def create_admin_user(
    body: AdminCreateRequest,
    actor: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if not has_permission(actor, "admins"):
        raise HTTPException(status_code=403, detail="无此模块权限")
    if len(body.password) < 6:
        raise HTTPException(status_code=400, detail="密码至少 6 位")
    exists = db.scalar(select(AdminUser).where(AdminUser.username == body.username))
    if exists:
        raise HTTPException(status_code=400, detail="用户名已存在")
    role = (body.role or ROLE_HQ).strip()
    if role not in (ROLE_HQ, ROLE_STORE):
        raise HTTPException(status_code=400, detail="角色无效")
    store_id = body.store_id
    if is_store_admin(actor):
        if role == ROLE_HQ:
            raise HTTPException(status_code=403, detail="店长不能创建总部账号")
        store_id = require_store_bound(actor)
    if role == ROLE_STORE:
        if not store_id:
            raise HTTPException(status_code=400, detail="店长必须绑定门店")
        if not db.get(Store, store_id):
            raise HTTPException(status_code=400, detail="门店不存在")
    else:
        store_id = None
    admin = AdminUser(
        username=body.username.strip(),
        password_hash=hash_password(body.password),
        name=body.name,
        role=role,
        store_id=store_id,
        permissions=_persist_permissions_for_role(role, body.permissions, actor),
        status=1,
    )
    db.add(admin)
    db.commit()
    db.refresh(admin)
    return ResponseModel(
        message="管理员已创建",
        data=_admin_profile(db, admin),
    )


@router.patch("/admins/{admin_id}", response_model=ResponseModel)
def update_admin_user(
    admin_id: int,
    body: AdminUpdateRequest,
    actor: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if not has_permission(actor, "admins"):
        raise HTTPException(status_code=403, detail="无此模块权限")
    admin = db.get(AdminUser, admin_id)
    if not admin:
        raise HTTPException(status_code=404, detail="管理员不存在")
    fields_set = body.model_fields_set

    if is_store_admin(actor):
        actor_sid = require_store_bound(actor)
        if admin_role(admin) != ROLE_STORE or int(admin.store_id or 0) != actor_sid:
            raise HTTPException(status_code=403, detail="无权编辑其他门店或总部账号")
        if "role" in fields_set and body.role is not None and body.role.strip() == ROLE_HQ:
            raise HTTPException(status_code=403, detail="店长不能将账号改为总部")

    role = admin_role(admin)
    if "role" in fields_set and body.role is not None:
        role = body.role.strip()
        if role not in (ROLE_HQ, ROLE_STORE):
            raise HTTPException(status_code=400, detail="角色无效")
        admin.role = role

    if is_store_admin(actor):
        store_id = require_store_bound(actor)
    elif "store_id" in fields_set:
        store_id = body.store_id
    else:
        store_id = admin.store_id
    if role == ROLE_STORE:
        if not store_id:
            raise HTTPException(status_code=400, detail="店长必须绑定门店")
        if not db.get(Store, store_id):
            raise HTTPException(status_code=400, detail="门店不存在")
        admin.store_id = store_id
    else:
        admin.store_id = None

    if "name" in fields_set:
        admin.name = body.name
    if "status" in fields_set and body.status is not None:
        admin.status = body.status
    if "password" in fields_set and body.password is not None:
        if len(body.password) < 6:
            raise HTTPException(status_code=400, detail="密码至少 6 位")
        admin.password_hash = hash_password(body.password)

    if role == ROLE_HQ:
        admin.permissions = None
    elif "permissions" in fields_set:
        admin.permissions = _persist_permissions_for_role(role, body.permissions, actor)
    elif "role" in fields_set:
        # Newly switched to store without explicit permissions → defaults.
        admin.permissions = _persist_permissions_for_role(role, None, actor)

    db.commit()
    db.refresh(admin)
    return ResponseModel(
        message="管理员已更新",
        data=_admin_profile(db, admin),
    )


def _get_or_create_contact_setting(db: Session) -> SiteContactSetting:
    row = db.get(SiteContactSetting, 1)
    if row:
        return row
    row = SiteContactSetting(
        id=1,
        title="联系店长",
        hint="长按识别二维码，添加店长微信咨询",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _contact_setting_dict(row: SiteContactSetting) -> dict:
    return {
        "poster_url": public_static_url(row.poster_url) if row.poster_url else None,
        "poster_path": row.poster_url,
        "title": row.title or "联系店长",
        "hint": row.hint or "长按识别二维码，添加店长微信咨询",
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


class AdminContactSettingRequest(BaseModel):
    poster_url: str | None = None
    title: str | None = None
    hint: str | None = None


@router.get("/contact-setting", response_model=ResponseModel)
def get_contact_setting_admin(store_id: int | None = None, admin: AdminUser = Depends(get_current_admin), db: Session = Depends(get_db)):
    from app.services.store_contact import contact_for_admin
    row = contact_for_admin(db, admin, store_id)
    return ResponseModel(data=_contact_setting_dict(row))


@router.put("/contact-setting", response_model=ResponseModel)
def update_contact_setting_admin(
    body: AdminContactSettingRequest,
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.services.store_contact import contact_for_admin
    row = contact_for_admin(db, admin, store_id)
    if body.poster_url is not None:
        raw = body.poster_url.strip()
        if raw == "":
            row.poster_url = None
        else:
            row.poster_url = public_static_path(raw) or raw
    if body.title is not None:
        row.title = body.title.strip()[:50] or "联系店长"
    if body.hint is not None:
        row.hint = body.hint.strip()[:100] or "长按识别二维码，添加店长微信咨询"
    db.commit()
    db.refresh(row)
    return ResponseModel(message="联系店长配置已保存", data=_contact_setting_dict(row))


@router.post("/contact-setting/upload", response_model=ResponseModel)
async def upload_contact_poster_admin(
    file: UploadFile = File(...),
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.services.store_contact import contact_for_admin
    row = contact_for_admin(db, admin, store_id)
    content_type = (file.content_type or "").lower()
    if content_type not in BANNER_IMAGE_TYPES:
        raise HTTPException(status_code=400, detail="仅支持 jpg / png / webp / gif")

    content = await file.read()
    if len(content) > 2_000_000:
        raise HTTPException(status_code=400, detail="图片不能超过 2MB")

    ext = BANNER_IMAGE_TYPES[content_type]
    CONTACT_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{ext}"
    (CONTACT_DIR / filename).write_bytes(content)
    path = f"/static/contact/{filename}"

    row.poster_url = path
    db.commit()
    db.refresh(row)

    return ResponseModel(
        message="海报已上传",
        data=_contact_setting_dict(row),
    )


def _get_or_create_booking_setting(db: Session) -> SiteBookingSetting:
    row = db.get(SiteBookingSetting, 1)
    if row:
        return row
    row = SiteBookingSetting(
        id=1,
        start_max_advance_days=BOOKING_START_MAX_ADVANCE_DAYS_DEFAULT,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _booking_setting_dict(row: SiteBookingSetting) -> dict:
    return {
        "start_max_advance_days": clamp_booking_start_max_advance_days(
            row.start_max_advance_days
            if row.start_max_advance_days is not None
            else BOOKING_START_MAX_ADVANCE_DAYS_DEFAULT
        ),
        "min_days": BOOKING_START_MAX_ADVANCE_DAYS_MIN,
        "max_days": BOOKING_START_MAX_ADVANCE_DAYS_MAX,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


class AdminBookingSettingRequest(BaseModel):
    start_max_advance_days: int


@router.get("/booking-setting", response_model=ResponseModel)
def get_booking_setting_admin(_: object = Depends(get_current_admin), db: Session = Depends(get_db)):
    row = _get_or_create_booking_setting(db)
    return ResponseModel(data=_booking_setting_dict(row))


@router.put("/booking-setting", response_model=ResponseModel)
def update_booking_setting_admin(
    body: AdminBookingSettingRequest,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    days = int(body.start_max_advance_days)
    if days < BOOKING_START_MAX_ADVANCE_DAYS_MIN or days > BOOKING_START_MAX_ADVANCE_DAYS_MAX:
        raise HTTPException(
            status_code=400,
            detail=f"可提前天数须在 {BOOKING_START_MAX_ADVANCE_DAYS_MIN}～{BOOKING_START_MAX_ADVANCE_DAYS_MAX} 之间",
        )
    row = _get_or_create_booking_setting(db)
    row.start_max_advance_days = days
    db.commit()
    db.refresh(row)
    return ResponseModel(message="预约规则已保存", data=_booking_setting_dict(row))


class AdminExchangeSettingRequest(BaseModel):
    default_store_id: int | None = None


@router.get("/exchange-setting", response_model=ResponseModel)
def get_exchange_setting_admin(_: object = Depends(get_current_admin), db: Session = Depends(get_db)):
    from app.services.exchange_setting import exchange_setting_dict, get_or_create_exchange_setting

    row = get_or_create_exchange_setting(db)
    return ResponseModel(data=exchange_setting_dict(db, row))


@router.put("/exchange-setting", response_model=ResponseModel)
def update_exchange_setting_admin(
    body: AdminExchangeSettingRequest,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    from app.services.exchange_setting import exchange_setting_dict, get_or_create_exchange_setting

    store_id = body.default_store_id
    if store_id is not None:
        store = db.get(Store, int(store_id))
        if not store:
            raise HTTPException(status_code=404, detail="门店不存在")
        if store.status != 1:
            raise HTTPException(status_code=400, detail="默认兑换门店须为营业中门店")
        store_id = int(store_id)

    row = get_or_create_exchange_setting(db)
    row.default_store_id = store_id
    db.commit()
    db.refresh(row)
    return ResponseModel(message="兑换规则已保存", data=exchange_setting_dict(db, row))
