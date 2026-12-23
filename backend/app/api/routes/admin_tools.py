"""后台 P2/P3 扩展 API。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.db.session import get_db
from app.services.admin_access import (
    assert_store_access,
    assert_store_related_user,
    is_store_admin,
    require_store_bound,
    scope_store_id,
    store_related_user_ids,
)
from app.models import (
    AdminOperationLog,
    AdminUser,
    BillType,
    CardType,
    PayType,
    PendingDealMapping,
    PeriodCard,
    PricingRule,
    Reservation,
    Seat,
    Store,
    StoreCalendarDay,
    SystemAnnouncement,
    User,
    Zone,
)

_BILL_LABELS: dict = {
    BillType.hourly: "按小时",
    BillType.daily: "天卡",
    BillType.weekly: "周卡",
    BillType.monthly: "月卡",
    BillType.quarterly: "季卡",
    BillType.night: "夜读",
    BillType.night_monthly: "夜读月卡",
    BillType.session: "次卡",
}
from app.schemas.common import PageResult, ResponseModel
from app.services.admin_audit import log_admin_action
from app.services.csv_export import export_reservations_csv, export_study_stats_csv, export_wallet_logs_csv
from app.services.deal_template_service import import_deal_templates, list_deal_templates
from app.services.points import adjust_points
from app.core.static_url import public_static_url
from app.services.reservation_cancel import is_unused_paid, settle_refund_offline
from app.services.seat_setup import seat_code_to_slot, store_seat_summary
from app.services.store_seat_maps import get_published_map, is_image_mode
from app.services.subscribe_notify import (
    _build_template_data,
    _card_type_label,
    _has_accept_subscription,
)

router = APIRouter(prefix="/admin", tags=["后台扩展"])


def _parse_time(value: str | None) -> time | None:
    if not value or not str(value).strip():
        return None
    parts = str(value).strip().split(":")
    h, m = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
    return time(h, m)


def _time_to_str(value: time | None) -> str | None:
    return value.strftime("%H:%M") if value else None


class DealImportRequest(BaseModel):
    store_id: int = 1
    platform: int = Field(default=1, ge=1, le=2)
    overwrite: bool = False


class SeatCreateRequest(BaseModel):
    store_id: int
    zone_id: int
    seat_code: str
    seat_type: str = "standard"
    has_outlet: int = 1
    has_curtain: int = 0
    pos_x: int | None = None
    pos_y: int | None = None
    status: int = 1


class SeatUpdateRequest(BaseModel):
    zone_id: int | None = None
    seat_code: str | None = None
    seat_type: str | None = None
    has_outlet: int | None = None
    has_curtain: int | None = None
    pos_x: int | None = None
    pos_y: int | None = None
    status: int | None = None


class PricingCopyRequest(BaseModel):
    overwrite: bool = False


class RefundMarkRequest(BaseModel):
    remark: str = Field(min_length=1, max_length=200)
    # 微信退款一直没有结果、店里已经另外退给用户时传 true
    settled_offline: bool = False


class PointsAdjustRequest(BaseModel):
    delta: int
    remark: str = "管理员调整积分"


class AnnouncementCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1)
    link_path: str | None = None
    show_on_home: int = 1
    popup_once: int = 1
    priority: int = 0
    is_active: int = 1
    start_at: datetime | None = None
    end_at: datetime | None = None


class AnnouncementUpdateRequest(BaseModel):
    title: str | None = None
    content: str | None = None
    link_path: str | None = None
    show_on_home: int | None = None
    popup_once: int | None = None
    priority: int | None = None
    is_active: int | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None


class CalendarDayRequest(BaseModel):
    day: date
    is_closed: int = 0
    open_time: str | None = None
    close_time: str | None = None
    remark: str | None = None


def _announcement_dict(row: SystemAnnouncement) -> dict:
    return {
        "id": row.id,
        "title": row.title,
        "content": row.content,
        "link_path": row.link_path,
        "show_on_home": row.show_on_home,
        "popup_once": row.popup_once,
        "priority": row.priority,
        "is_active": row.is_active,
        "start_at": row.start_at.isoformat() if row.start_at else None,
        "end_at": row.end_at.isoformat() if row.end_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _calendar_dict(row: StoreCalendarDay) -> dict:
    return {
        "id": row.id,
        "store_id": row.store_id,
        "day": row.day.isoformat(),
        "is_closed": row.is_closed,
        "open_time": _time_to_str(row.open_time),
        "close_time": _time_to_str(row.close_time),
        "remark": row.remark,
    }


@router.get("/stats/todos", response_model=ResponseModel)
def admin_stats_todos(
    store_id: int | None = None,
    admin: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    sid = scope_store_id(admin, store_id)
    unpaid_q = [
        Reservation.pay_status == 0,
        Reservation.status != 3,
    ]
    if sid:
        unpaid_q.append(Reservation.store_id == sid)
    unpaid_count = db.scalar(select(func.count()).where(*unpaid_q)) or 0
    # pending_deal_mapping 无 store_id，仍返回全局待配置数
    pending_deals = db.scalar(
        select(func.count()).where(PendingDealMapping.status == "pending")
    ) or 0
    from app.models import BleBatteryAlert, BleLock

    low_q = [BleBatteryAlert.is_read == 0]
    if sid:
        low_q.append(
            BleBatteryAlert.lock_id.in_(select(BleLock.id).where(BleLock.store_id == sid))
        )
    low_battery = db.scalar(select(func.count()).where(*low_q)) or 0
    incomplete_stores: list[dict] = []
    store_q = select(Store).where(Store.status == 1)
    if sid:
        store_q = store_q.where(Store.id == sid)
    for store in db.scalars(store_q).all():
        summary = store_seat_summary(db, store.id)
        if not summary["is_complete"]:
            incomplete_stores.append(summary)
    active_announcements = db.scalar(
        select(func.count()).where(SystemAnnouncement.is_active == 1)
    ) or 0
    # 7 天内到期的有效期限卡（便于跟进续费）
    today_d = date.today()
    exp_q = [
        PeriodCard.status == 1,
        PeriodCard.end_date.is_not(None),
        PeriodCard.end_date >= today_d,
        PeriodCard.end_date <= today_d + timedelta(days=7),
    ]
    if sid:
        exp_q.append(PeriodCard.store_id == sid)
    expiring_cards = db.scalar(select(func.count()).where(*exp_q)) or 0
    # 待核对收款/核销（缺收款日期 + 退款待核实 + 平台核销待核对）
    receipts_to_review = 0
    try:
        from app.models.receipts import Receipt
        from app.services import platform_receipts as platform_svc

        missing_q = [Receipt.received_on.is_(None)]
        refund_q = [Receipt.source_refunded == True]  # noqa: E712
        if sid:
            missing_q.append(Receipt.store_id == sid)
            refund_q.append(Receipt.store_id == sid)
        missing_dates = db.scalar(select(func.count()).where(*missing_q)) or 0
        refund_review = db.scalar(select(func.count()).where(*refund_q)) or 0
        plat_items = platform_svc.candidates(db)
        if sid:
            plat_items = [x for x in plat_items if x.get("store_id") == sid]
        receipts_to_review = int(missing_dates) + int(refund_review) + len(plat_items)
    except Exception:
        receipts_to_review = 0
    return ResponseModel(
        data={
            "unpaid_orders": unpaid_count,
            "pending_deal_mappings": pending_deals,
            "incomplete_seat_stores": incomplete_stores,
            "unread_battery_alerts": low_battery,
            "active_announcements": active_announcements,
            "expiring_cards": int(expiring_cards),
            "receipts_to_review": int(receipts_to_review),
        }
    )


@router.get("/deal-mappings/templates", response_model=ResponseModel)
def get_deal_templates(_: object = Depends(get_current_admin)):
    return ResponseModel(data=list_deal_templates())


@router.post("/deal-mappings/import-templates", response_model=ResponseModel)
def post_import_deal_templates(
    body: DealImportRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, body.store_id)
    try:
        result = import_deal_templates(
            db, body.store_id, platform=body.platform, overwrite=body.overwrite
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    log_admin_action(
        db,
        admin,
        "import_deal_templates",
        target_type="store",
        target_id=body.store_id,
        detail=f"platform={body.platform}, added={result['added']}",
    )
    db.commit()
    return ResponseModel(message="模板导入完成", data=result)


@router.post("/seats", response_model=ResponseModel)
def create_seat_admin(
    body: SeatCreateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, body.store_id)
    store = db.get(Store, body.store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    zone = db.get(Zone, body.zone_id)
    if not zone or zone.store_id != body.store_id:
        raise HTTPException(status_code=400, detail="区域不存在或不属于该门店")
    exists = db.scalar(
        select(Seat).where(Seat.store_id == body.store_id, Seat.seat_code == body.seat_code.strip())
    )
    if exists:
        raise HTTPException(status_code=400, detail="座位编号已存在")
    seat = Seat(
        store_id=body.store_id,
        zone_id=body.zone_id,
        seat_code=body.seat_code.strip(),
        seat_type=body.seat_type,
        has_outlet=body.has_outlet,
        has_curtain=body.has_curtain,
        pos_x=body.pos_x,
        pos_y=body.pos_y,
        status=body.status,
    )
    db.add(seat)
    log_admin_action(db, admin, "create_seat", target_type="seat", target_id=body.seat_code)
    db.commit()
    db.refresh(seat)
    return ResponseModel(message="座位已创建", data={"id": seat.id})


@router.patch("/seats/{seat_id}", response_model=ResponseModel)
def update_seat_admin(
    seat_id: int,
    body: SeatUpdateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    seat = db.get(Seat, seat_id)
    if not seat:
        raise HTTPException(status_code=404, detail="座位不存在")
    assert_store_access(admin, seat.store_id)
    data = body.model_dump(exclude_unset=True)
    if "zone_id" in data:
        zone = db.get(Zone, data["zone_id"])
        if not zone or zone.store_id != seat.store_id:
            raise HTTPException(status_code=400, detail="区域无效")
    if "seat_code" in data and data["seat_code"]:
        data["seat_code"] = data["seat_code"].strip()
        dup = db.scalar(
            select(Seat).where(
                Seat.store_id == seat.store_id,
                Seat.seat_code == data["seat_code"],
                Seat.id != seat.id,
            )
        )
        if dup:
            raise HTTPException(status_code=400, detail="座位编号已存在")
    for key, value in data.items():
        setattr(seat, key, value)
    log_admin_action(db, admin, "update_seat", target_type="seat", target_id=seat_id)
    db.commit()
    return ResponseModel(message="座位已更新")


@router.delete("/seats/{seat_id}", response_model=ResponseModel)
def delete_seat_admin(
    seat_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    seat = db.get(Seat, seat_id)
    if not seat:
        raise HTTPException(status_code=404, detail="座位不存在")
    assert_store_access(admin, seat.store_id)
    used = db.scalar(select(func.count()).where(Reservation.seat_id == seat_id)) or 0
    if used:
        raise HTTPException(status_code=400, detail="该座位有关联订单，请改为停用而非删除")
    db.delete(seat)
    log_admin_action(db, admin, "delete_seat", target_type="seat", target_id=seat_id)
    db.commit()
    return ResponseModel(message="座位已删除")


@router.get("/stores/{store_id}/seats/layout", response_model=ResponseModel)
def store_seats_layout(
    store_id: int,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    zones = {
        z.id: {"id": z.id, "name": z.name, "type": z.type}
        for z in db.scalars(select(Zone).where(Zone.store_id == store_id)).all()
    }
    seats = db.scalars(
        select(Seat)
        .where(Seat.store_id == store_id, Seat.is_buffer == 0)
        .order_by(Seat.seat_code)
    ).all()
    return ResponseModel(
        data={
            "store_id": store_id,
            "floor_plan": store.floor_plan,
            "zones": list(zones.values()),
            "seats": [
                {
                    "id": s.id,
                    "seat_code": s.seat_code,
                    "zone_id": s.zone_id,
                    "zone_name": zones.get(s.zone_id, {}).get("name", "-"),
                    "seat_type": s.seat_type,
                    "pos_x": s.pos_x,
                    "pos_y": s.pos_y,
                    "status": s.status,
                    "has_outlet": s.has_outlet,
                    "has_curtain": s.has_curtain,
                }
                for s in seats
            ],
        }
    )


def _format_period(bill_type: "BillType", start: datetime, end: datetime) -> str:
    """按预约类型格式化时段：按小时→时段；夜读→当晚时段；卡类→日期区间。"""
    if bill_type == BillType.hourly:
        return f"{start.strftime('%H:%M')} - {end.strftime('%H:%M')}"
    if bill_type == BillType.night:
        return f"{start.strftime('%m月%d日')} 夜读 {start.strftime('%H:%M')}-{end.strftime('%H:%M')}"
    # 天卡/月卡/季卡/周卡/次卡/夜读月卡：显示日期区间
    s = start.strftime("%Y-%m-%d")
    e = end.strftime("%Y-%m-%d")
    if s == e:
        return start.strftime("%Y年%m月%d日")
    return f"{start.strftime('%m月%d日')} → {end.strftime('%m月%d日')}"


@router.get("/stores/{store_id}/live-board", response_model=ResponseModel)
def store_live_board(
    store_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """实时占座大屏数据：每个座位当前状态 + 汇总。"""
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    now = datetime.now()
    zones = {
        z.id: z.name
        for z in db.scalars(select(Zone).where(Zone.store_id == store_id)).all()
    }
    seats_raw = db.scalars(
        select(Seat)
        .where(Seat.store_id == store_id, Seat.is_buffer == 0)
        .order_by(Seat.seat_code, Seat.id)
    ).all()
    image_mode = is_image_mode(store)
    published = get_published_map(db, store_id) if image_mode else None
    positions: dict[int, tuple[float, float]] = {}
    for marker in (published.markers or []) if published else []:
        try:
            positions[int(marker["seat_id"])] = (float(marker["x_pct"]), float(marker["y_pct"]))
        except (KeyError, TypeError, ValueError):
            continue
    # 历史 A01~D03 与新编号 1~28 指向同一 slot，按 slot 去重
    # 优先启用 + 有坐标的；无 slot 映射的直接丢弃（视为脏数据）
    def _score(s: Seat) -> int:
        return (2 if s.status == 1 else 0) + (1 if s.pos_x is not None and s.pos_y is not None else 0)
    dedup: dict[int, Seat] = {}
    for s in ([] if image_mode else seats_raw):
        slot = seat_code_to_slot(s.seat_code)
        if slot is None:
            continue
        cur = dedup.get(slot)
        if cur is None or _score(s) > _score(cur):
            dedup[slot] = s
    if image_mode:
        seats = [s for s in seats_raw if not published or s.id in positions]
    else:
        seats = [dedup[k] for k in sorted(dedup.keys())]
    # 当前时刻有效的预约（已支付、未取消、未离座、时间窗口覆盖 now）
    rows = db.execute(
        select(Reservation, User)
        .join(User, User.id == Reservation.user_id)
        .where(
            Reservation.store_id == store_id,
            Reservation.pay_status == 1,
            Reservation.status.in_((0, 1)),
            Reservation.start_time <= now,
            Reservation.end_time > now,
            Reservation.actual_end_time.is_(None),
        )
    ).all()
    active_by_seat: dict[int, tuple[Reservation, User]] = {}
    for r, u in rows:
        active_by_seat[r.seat_id] = (r, u)

    # 今日稍后开始的已支付预约（start_time > now 且在今日内）
    tomorrow_start = datetime.combine(now.date() + timedelta(days=1), time.min)
    upcoming_rows = db.execute(
        select(Reservation, User)
        .join(User, User.id == Reservation.user_id)
        .where(
            Reservation.store_id == store_id,
            Reservation.pay_status == 1,
            Reservation.status.in_((0, 1)),
            Reservation.start_time > now,
            Reservation.start_time < tomorrow_start,
            Reservation.actual_end_time.is_(None),
        )
        .order_by(Reservation.start_time.asc())
    ).all()
    upcoming_by_seat: dict[int, list[dict]] = {}
    for r, u in upcoming_rows:
        bt_label = _BILL_LABELS.get(r.bill_type, str(r.bill_type))
        upcoming_by_seat.setdefault(r.seat_id, []).append(
            {
                "reservation_id": r.id,
                "user_id": u.id,
                "user": u.nickname or f"用户{u.id}",
                "phone": u.phone or "",
                "bill_type": bt_label,
                "is_hourly": r.bill_type == BillType.hourly,
                "period": _format_period(r.bill_type, r.start_time, r.end_time),
                "today_hours": f"{r.start_time.strftime('%H:%M')}-{r.end_time.strftime('%H:%M')}",
                "start_at": r.start_time.strftime("%H:%M"),
                "leave_at": r.end_time.strftime("%H:%M"),
                "order_no": r.order_no,
            }
        )

    seat_items = []
    counts = {"free": 0, "booked": 0, "occupied": 0, "disabled": 0}
    upcoming_free_seats = 0
    # ponytail: seed 存 900×700 画布像素，前端按百分比渲染；直接在后端归一化
    def _pct(x: int | None, denom: int) -> float | None:
        if x is None:
            return None
        return round(x / denom * 100, 3)
    for s in seats:
        upcoming = upcoming_by_seat.get(s.id, []) if s.status == 1 else []
        if s.status != 1:
            state = "disabled"
            info = None
        elif s.id in active_by_seat:
            r, u = active_by_seat[s.id]
            state = "occupied" if r.check_in_time else "booked"
            bt_label = _BILL_LABELS.get(r.bill_type, str(r.bill_type))
            is_hourly = r.bill_type == BillType.hourly
            info = {
                "reservation_id": r.id,
                "user_id": u.id,
                "user": u.nickname or f"用户{u.id}",
                "phone": u.phone or "",
                "bill_type": bt_label,
                "is_hourly": is_hourly,
                "period": _format_period(r.bill_type, r.start_time, r.end_time),
                "today_hours": f"{r.start_time.strftime('%H:%M')}-{r.end_time.strftime('%H:%M')}",
                "leave_at": r.end_time.strftime("%H:%M"),
                "check_in": r.check_in_time.strftime("%m-%d %H:%M") if r.check_in_time else None,
                "checked_in": bool(r.check_in_time),
                "order_no": r.order_no,
            }
        else:
            state = "free"
            info = None
            if upcoming:
                upcoming_free_seats += 1
        counts[state] += 1
        left_pct, top_pct = positions.get(s.id, (None, None)) if image_mode else (
            _pct(s.pos_x, 900), _pct(s.pos_y, 700)
        )
        seat_items.append(
            {
                "id": s.id,
                "seat_code": s.seat_code,
                "zone_name": zones.get(s.zone_id, "-"),
                "left_pct": left_pct,
                "top_pct": top_pct,
                "state": state,
                "info": info,
                "upcoming": upcoming,
            }
        )

    total_active = counts["free"] + counts["booked"] + counts["occupied"]
    occupancy = round(
        (counts["occupied"] + counts["booked"]) / max(total_active, 1) * 100, 1
    )
    return ResponseModel(
        data={
            "store_id": store_id,
            "store_name": store.name,
            "map_mode": "image" if image_mode else "legacy",
            "map_image_url": public_static_url(published.image_path) if published and published.image_path else None,
            "map_aspect_ratio": float(published.aspect_ratio) if published and published.aspect_ratio is not None else None,
            "server_time": now.strftime("%Y-%m-%d %H:%M:%S"),
            "counts": counts,
            "upcoming_free_seats": upcoming_free_seats,
            "occupancy_rate": occupancy,
            "seats": seat_items,
        }
    )


@router.get("/stores/{store_id}/expiring-cards", response_model=ResponseModel)
def store_expiring_cards(
    store_id: int,
    days: int = Query(7, ge=1, le=60, description="未来 N 天内到期"),
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """扫描即将到期的期限卡：按日期临期、次数临近、时长临近三种。"""
    assert_store_access(admin, store_id)
    today = date.today()
    deadline = today + timedelta(days=days)
    cards = db.scalars(
        select(PeriodCard).where(
            PeriodCard.status == 1,
            (PeriodCard.store_id == store_id) | (PeriodCard.store_id.is_(None)),
        )
    ).all()
    items = []
    for c in cards:
        reason = None
        days_left = None
        if c.end_date and today <= c.end_date <= deadline:
            reason = "date"
            days_left = (c.end_date - today).days
        elif c.remaining_sessions is not None and 0 < c.remaining_sessions <= 3:
            reason = "sessions"
        elif c.remaining_hours is not None and 0 < float(c.remaining_hours) <= 5:
            reason = "hours"
        if not reason:
            continue
        u = db.get(User, c.user_id)
        if not u:
            continue
        items.append(
            {
                "card_id": c.id,
                "user_id": u.id,
                "user_name": u.nickname or f"用户{u.id}",
                "phone": u.phone or "",
                "card_name": _card_type_label(c),
                "reason": reason,
                "end_date": c.end_date.isoformat() if c.end_date else None,
                "days_left": days_left,
                "remaining_sessions": c.remaining_sessions,
                "remaining_hours": float(c.remaining_hours) if c.remaining_hours is not None else None,
                "reminded_at": c.expire_reminded_at.strftime("%m-%d %H:%M") if c.expire_reminded_at else None,
            }
        )
    items.sort(key=lambda x: (x["days_left"] if x["days_left"] is not None else 9999, x["card_id"]))
    return ResponseModel(data={"items": items, "count": len(items)})


@router.post("/period-cards/{card_id}/remind", response_model=ResponseModel)
def remind_period_card(
    card_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """管理员手动触发单张卡的到期提醒（订阅消息 + 记录时间戳）。"""
    from app.core.config import settings
    from app.services.business import WechatService
    import asyncio

    card = db.get(PeriodCard, card_id)
    if not card:
        raise HTTPException(status_code=404, detail="期限卡不存在")
    assert_store_access(admin, card.store_id)
    user = db.get(User, card.user_id)
    if not user or not user.openid:
        raise HTTPException(status_code=400, detail="用户未绑定微信")
    tmpl_id = (settings.wx_subscribe_card_expire_tmpl_id or "").strip()
    if not tmpl_id:
        raise HTTPException(status_code=400, detail="未配置到期订阅模板 ID")
    if not _has_accept_subscription(db, user.id, tmpl_id):
        raise HTTPException(status_code=400, detail="用户未授权订阅消息，无法推送")
    try:
        asyncio.run(
            WechatService.send_subscribe_message(
                openid=user.openid,
                template_id=tmpl_id,
                data=_build_template_data(card),
                page="pages/packages/index",
            )
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"发送失败：{exc}")
    card.expire_reminded_at = datetime.now()
    log_admin_action(db, admin, "remind_period_card", target_type="period_card", target_id=card.id)
    db.commit()
    return ResponseModel(message="已发送到期提醒")


@router.post("/stores/{source_id}/pricing/copy-to/{target_id}", response_model=ResponseModel)
def copy_pricing_to_store(
    source_id: int,
    target_id: int,
    body: PricingCopyRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if source_id == target_id:
        raise HTTPException(status_code=400, detail="源门店与目标门店不能相同")
    source = db.get(Store, source_id)
    target = db.get(Store, target_id)
    if not source or not target:
        raise HTTPException(status_code=404, detail="门店不存在")
    source_rules = db.scalars(select(PricingRule).where(PricingRule.store_id == source_id)).all()
    added = 0
    updated = 0
    for rule in source_rules:
        existing = db.scalar(
            select(PricingRule).where(
                PricingRule.store_id == target_id,
                PricingRule.bill_type == rule.bill_type,
                PricingRule.seat_type == rule.seat_type,
            )
        )
        if existing:
            if body.overwrite:
                existing.price = rule.price
                existing.min_hours = rule.min_hours
                existing.max_hours = rule.max_hours
                existing.valid_days = rule.valid_days
                existing.night_start = rule.night_start
                existing.night_end = rule.night_end
                existing.remark = rule.remark
                existing.sort_order = rule.sort_order
                existing.is_active = rule.is_active
                updated += 1
            continue
        db.add(
            PricingRule(
                store_id=target_id,
                bill_type=rule.bill_type,
                seat_type=rule.seat_type,
                price=rule.price,
                min_hours=rule.min_hours,
                max_hours=rule.max_hours,
                valid_days=rule.valid_days,
                night_start=rule.night_start,
                night_end=rule.night_end,
                remark=rule.remark,
                sort_order=rule.sort_order,
                is_active=rule.is_active,
            )
        )
        added += 1
    log_admin_action(
        db,
        admin,
        "copy_pricing",
        target_type="store",
        target_id=target_id,
        detail=f"from={source_id}, added={added}, updated={updated}",
    )
    db.commit()
    return ResponseModel(message="定价已复制", data={"added": added, "updated": updated})


@router.get("/export/reservations")
def export_reservations(
    store_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    store_id = scope_store_id(admin, store_id)
    filename, content = export_reservations_csv(db, store_id=store_id)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export/wallet-logs")
def export_wallet_logs(
    user_id: int | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    user_ids = None
    if is_store_admin(admin):
        related = store_related_user_ids(db, require_store_bound(admin))
        if user_id is not None:
            assert_store_related_user(db, admin, user_id)
        else:
            user_ids = related
    filename, content = export_wallet_logs_csv(db, user_id=user_id, user_ids=user_ids)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export/study-stats")
def export_study_stats(
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    filename, content = export_study_stats_csv(db)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/reservations/{reservation_id}/mark-refund", response_model=ResponseModel)
def mark_reservation_refund(
    reservation_id: int,
    body: RefundMarkRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    assert_store_access(admin, reservation.store_id)
    if body.settled_offline:
        message = settle_refund_offline(db, reservation, body.remark.strip())
        log_admin_action(
            db,
            admin,
            "settle_refund_offline",
            target_type="reservation",
            target_id=reservation.order_no,
            detail=body.remark,
        )
        db.commit()
        return ResponseModel(message=message)
    db.refresh(reservation, with_for_update=True)
    if (
        reservation.status == 3
        and reservation.pay_status == 1
        and reservation.pay_type == PayType.wechat
        and not is_unused_paid(reservation)
    ):
        raise HTTPException(status_code=409, detail="微信退款待确认，请使用重试退款核对实际结果")
    if reservation.pay_status != 1:
        raise HTTPException(status_code=400, detail="仅已付款订单可登记退款")
    reservation.pay_status = 2
    reservation.refund_remark = body.remark.strip()
    reservation.refunded_at = datetime.now()
    if reservation.status in (0, 1):
        reservation.status = 3
    log_admin_action(
        db,
        admin,
        "mark_refund",
        target_type="reservation",
        target_id=reservation.order_no,
        detail=body.remark,
    )
    db.commit()
    return ResponseModel(message="已登记退款")


@router.post("/users/{user_id}/adjust-points", response_model=ResponseModel)
def admin_adjust_points(
    user_id: int,
    body: PointsAdjustRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_related_user(db, admin, user_id)
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    try:
        adjust_points(db, user, body.delta, body.remark)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    log_admin_action(
        db,
        admin,
        "adjust_points",
        target_type="user",
        target_id=user_id,
        detail=f"delta={body.delta}, remark={body.remark}",
    )
    db.commit()
    db.refresh(user)
    return ResponseModel(
        message="积分已调整",
        data={"id": user.id, "total_points": user.total_points},
    )


@router.get("/operation-logs", response_model=ResponseModel)
def list_operation_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    action: str | None = None,
    _: object = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = select(AdminOperationLog)
    if action:
        query = query.where(AdminOperationLog.action.contains(action.strip()))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(
        query.order_by(AdminOperationLog.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = [
        {
            "id": r.id,
            "admin_id": r.admin_id,
            "admin_username": r.admin_username,
            "action": r.action,
            "target_type": r.target_type,
            "target_id": r.target_id,
            "detail": r.detail,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
    return ResponseModel(data=PageResult(items=items, total=total or 0, page=page, page_size=page_size))


@router.get("/announcements", response_model=ResponseModel)
def list_announcements_admin(_: object = Depends(get_current_admin), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(SystemAnnouncement).order_by(SystemAnnouncement.priority.desc(), SystemAnnouncement.id.desc())
    ).all()
    return ResponseModel(data=[_announcement_dict(r) for r in rows])


@router.post("/announcements", response_model=ResponseModel)
def create_announcement(
    body: AnnouncementCreateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    row = SystemAnnouncement(**body.model_dump())
    db.add(row)
    log_admin_action(db, admin, "create_announcement", target_type="announcement", detail=body.title)
    db.commit()
    db.refresh(row)
    from app.api.routes.home import invalidate_home_cache

    invalidate_home_cache()
    return ResponseModel(message="公告已创建", data=_announcement_dict(row))


@router.patch("/announcements/{announcement_id}", response_model=ResponseModel)
def update_announcement(
    announcement_id: int,
    body: AnnouncementUpdateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    row = db.get(SystemAnnouncement, announcement_id)
    if not row:
        raise HTTPException(status_code=404, detail="公告不存在")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    log_admin_action(db, admin, "update_announcement", target_type="announcement", target_id=announcement_id)
    db.commit()
    from app.api.routes.home import invalidate_home_cache

    invalidate_home_cache()
    return ResponseModel(message="公告已更新", data=_announcement_dict(row))


@router.delete("/announcements/{announcement_id}", response_model=ResponseModel)
def delete_announcement(
    announcement_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    row = db.get(SystemAnnouncement, announcement_id)
    if not row:
        raise HTTPException(status_code=404, detail="公告不存在")
    db.delete(row)
    log_admin_action(db, admin, "delete_announcement", target_type="announcement", target_id=announcement_id)
    db.commit()
    from app.api.routes.home import invalidate_home_cache

    invalidate_home_cache()
    return ResponseModel(message="公告已删除")


@router.get("/stores/{store_id}/calendar", response_model=ResponseModel)
def list_store_calendar(
    store_id: int,
    from_day: date | None = None,
    to_day: date | None = None,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    query = select(StoreCalendarDay).where(StoreCalendarDay.store_id == store_id)
    if from_day:
        query = query.where(StoreCalendarDay.day >= from_day)
    if to_day:
        query = query.where(StoreCalendarDay.day <= to_day)
    rows = db.scalars(query.order_by(StoreCalendarDay.day)).all()
    return ResponseModel(data=[_calendar_dict(r) for r in rows])


@router.put("/stores/{store_id}/calendar/{day_str}", response_model=ResponseModel)
def upsert_store_calendar_day(
    store_id: int,
    day_str: str,
    body: CalendarDayRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    try:
        day = date.fromisoformat(day_str)
    except ValueError:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD")
    row = db.scalar(
        select(StoreCalendarDay).where(StoreCalendarDay.store_id == store_id, StoreCalendarDay.day == day)
    )
    if not row:
        row = StoreCalendarDay(store_id=store_id, day=day)
        db.add(row)
    row.is_closed = body.is_closed
    row.open_time = _parse_time(body.open_time)
    row.close_time = _parse_time(body.close_time)
    row.remark = body.remark
    log_admin_action(db, admin, "upsert_calendar", target_type="store", target_id=store_id, detail=day_str)
    db.commit()
    db.refresh(row)
    return ResponseModel(message="日历已保存", data=_calendar_dict(row))


@router.delete("/stores/{store_id}/calendar/{day_str}", response_model=ResponseModel)
def delete_store_calendar_day(
    store_id: int,
    day_str: str,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    try:
        day = date.fromisoformat(day_str)
    except ValueError:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD")
    row = db.scalar(
        select(StoreCalendarDay).where(StoreCalendarDay.store_id == store_id, StoreCalendarDay.day == day)
    )
    if not row:
        raise HTTPException(status_code=404, detail="日历记录不存在")
    db.delete(row)
    log_admin_action(db, admin, "delete_calendar", target_type="store", target_id=store_id, detail=day_str)
    db.commit()
    return ResponseModel(message="日历记录已删除")
