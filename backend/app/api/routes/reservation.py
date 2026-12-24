from datetime import datetime, timedelta
from decimal import Decimal
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.prod import block_mock_in_production
from app.core.worker_route import in_worker
from app.db.session import get_db
from app.models import BillType, Coupon, PayType, PeriodCard, PricingRule, Reservation, Seat, Store, User, Zone
from app.schemas.common import ResponseModel
from app.schemas.reservation import (
    ReservationCreateRequest,
    ReservationItem,
    ReservationPayRequest,
    ReservationPayResponse,
    ReservationPreviewRequest,
    ReservationPreviewResponse,
    WechatPayParams,
)
from app.services.business import (
    calc_price,
    find_available_seat,
    generate_order_no,
)
from app.services.booking import (
    add_wallet_log,
    auto_checkin_reservation,
    change_reservation_seat,
    extend_reservation_with_balance,
    finalize_expired_reservation,
    finalize_reservation_after_pay,
    get_booking_start_max_advance_days,
    record_study_on_checkout,
    reservation_display_meta,
    reservation_status_display,
    reservation_unlock_allowed,
    reservation_unlock_message,
    resolve_booking_window,
    seat_conflict_excluding,
    seat_options_for_change,
    validate_booking_start_advance,
    validate_flat_price_span,
    validate_seat_for_booking,
)
from app.services.card_service import (
    consume_period_card,
    is_period_card_active,
    refund_period_card_consume,
    validate_period_card_for_reservation,
)
from app.api.routes.payment import complete_reservation_wechat_payment
from app.services.coupon_service import apply_coupon, claim_reservation_coupon
from app.services.reservation_cancel import RefundPendingError, cancel_reservation
from app.services.seat_lock import lock_seats
from app.services.pay_account import assert_store_allows_pay_type, resolve_pay_account
from app.services.store_schedule import apply_store_schedule, validate_store_open
from app.services.wechat_pay import WechatPayService, resolve_account_for_mchid

router = APIRouter(prefix="/reservation", tags=["预约"])
logger = logging.getLogger(__name__)


def _has_active_price(db: Session, store_id: int, bill_type: BillType) -> bool:
    return db.scalar(
        select(PricingRule.id).where(
            PricingRule.store_id == store_id,
            PricingRule.bill_type == bill_type,
            PricingRule.seat_type == "standard",
            PricingRule.is_active == 1,
        ).limit(1)
    ) is not None


def _holds_card_for(db: Session, user: User, store_id: int, bill_type: BillType) -> bool:
    cards = db.scalars(select(PeriodCard).where(PeriodCard.user_id == user.id, PeriodCard.status == 1)).all()
    return any(
        card.card_type.value == bill_type.value
        and card.store_id in (None, store_id)
        and is_period_card_active(card)
        for card in cards
    )


def _prepare_booking(db: Session, body, require_seat: bool = False, user: User | None = None):
    """统一计算预约时段、价格、座位。

    夜读（bill_type=night）不售单次票，仅持晚自习月卡预约：无 night 价格规则时
    预览/下单价格为 0，支付阶段须用期限卡。套餐与预约定价分开配置，门店没有配置
    对应定价时，持卡用户同样按 0 元下单并只能用期限卡支付。
    """
    rule = None
    try:
        _, rule = calc_price(db, body.store_id, body.bill_type, Decimal("1"))
    except ValueError:
        if body.bill_type == BillType.night:
            rule = db.scalar(
                select(PricingRule).where(
                    PricingRule.store_id == body.store_id,
                    PricingRule.bill_type == BillType.night_monthly,
                    PricingRule.is_active == 1,
                )
            )
        else:
            pass
    try:
        start, end = resolve_booking_window(body.bill_type, body.start_time, body.end_time, rule)
        validate_booking_start_advance(start, get_booking_start_max_advance_days(db))
        start, end = apply_store_schedule(db, body.store_id, body.bill_type, start, end)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if end <= datetime.now():
        raise HTTPException(status_code=400, detail="所选时段已结束，请重新选择时间")
    if body.bill_type == BillType.session:
        duration = Decimal(str((end.date() - start.date()).days + 1))
    else:
        duration = Decimal(str((end - start).total_seconds() / 3600)).quantize(Decimal("0.01"))

    seat = None
    if body.seat_id:
        seat = db.get(Seat, body.seat_id)
    elif not require_seat:
        seat = find_available_seat(db, body.store_id, start, end)
    if require_seat and not body.seat_id:
        raise HTTPException(status_code=400, detail="请选择座位")
    if seat:
        try:
            seat = validate_seat_for_booking(db, seat, body.store_id, start, end)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    elif not require_seat:
        raise HTTPException(status_code=400, detail="暂无可用座位")

    day_count = (end.date() - start.date()).days + 1
    try:
        price, _ = calc_price(db, body.store_id, body.bill_type, duration, days=day_count)
    except ValueError as e:
        if body.bill_type == BillType.night:
            # 无单次夜读售价：持卡预约，金额在支付时用期限卡抵扣
            price = Decimal("0.00")
        elif (
            user is not None
            and not _has_active_price(db, body.store_id, body.bill_type)
            and _holds_card_for(db, user, body.store_id, body.bill_type)
        ):
            price = Decimal("0.00")
        else:
            raise HTTPException(status_code=400, detail=str(e))
    return start, end, duration, seat, price


def _mark_pay_coupon(
    db: Session,
    user_id: int,
    coupon_id: int | None,
    reservation: Reservation,
) -> None:
    if coupon_id is not None and coupon_id != reservation.coupon_id:
        raise HTTPException(status_code=400, detail="优惠券与订单不一致，请重新下单")
    try:
        claim_reservation_coupon(db, reservation)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _resolve_coupon_price(
    db: Session,
    user_id: int,
    coupon_id: int | None,
    original_price: Decimal,
) -> tuple[Decimal, Decimal, Coupon | None]:
    if not coupon_id:
        return Decimal("0.00"), original_price, None
    coupon = db.get(Coupon, coupon_id)
    if not coupon or coupon.user_id != user_id:
        raise HTTPException(status_code=400, detail="优惠券不存在")
    try:
        discount, final_price = apply_coupon(original_price, coupon)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return discount, final_price, coupon


def _to_item(
    db: Session,
    r: Reservation,
    *,
    seats_map: dict[int, Seat] | None = None,
    stores_map: dict[int, Store] | None = None,
    zones_map: dict[int, Zone] | None = None,
    cards_map: dict[int, PeriodCard] | None = None,
) -> ReservationItem:
    seat = seats_map.get(r.seat_id) if seats_map is not None else db.get(Seat, r.seat_id)
    store = stores_map.get(r.store_id) if stores_map is not None else db.get(Store, r.store_id)
    label, hint = reservation_status_display(r)
    meta = reservation_display_meta(
        db, r, seat=seat, zones_map=zones_map, cards_map=cards_map
    )
    return ReservationItem(
        id=r.id,
        order_no=r.order_no,
        store_id=r.store_id,
        seat_id=r.seat_id,
        seat_code=seat.seat_code if seat else None,
        store_name=store.name if store else None,
        bill_type=r.bill_type,
        start_time=r.start_time,
        end_time=r.end_time,
        final_price=r.final_price,
        pay_status=r.pay_status,
        status=r.status,
        check_in_time=r.check_in_time,
        created_at=r.created_at,
        status_label=label,
        status_hint=hint,
        **meta,
    )


def _to_items_batch(db: Session, rows: list[Reservation]) -> list[ReservationItem]:
    if not rows:
        return []
    seat_ids = {r.seat_id for r in rows if r.seat_id}
    store_ids = {r.store_id for r in rows if r.store_id}
    card_ids = {r.period_card_id for r in rows if r.period_card_id}

    seats_map = (
        {s.id: s for s in db.scalars(select(Seat).where(Seat.id.in_(seat_ids))).all()}
        if seat_ids
        else {}
    )
    stores_map = (
        {s.id: s for s in db.scalars(select(Store).where(Store.id.in_(store_ids))).all()}
        if store_ids
        else {}
    )
    zone_ids = {s.zone_id for s in seats_map.values() if s.zone_id}
    zones_map = (
        {z.id: z for z in db.scalars(select(Zone).where(Zone.id.in_(zone_ids))).all()}
        if zone_ids
        else {}
    )
    cards_map = (
        {c.id: c for c in db.scalars(select(PeriodCard).where(PeriodCard.id.in_(card_ids))).all()}
        if card_ids
        else {}
    )

    items: list[ReservationItem] = []
    for r in rows:
        try:
            items.append(
                _to_item(
                    db,
                    r,
                    seats_map=seats_map,
                    stores_map=stores_map,
                    zones_map=zones_map,
                    cards_map=cards_map,
                )
            )
        except Exception:
            logger.exception("reservation list item failed id=%s order=%s", r.id, r.order_no)
    return items


def _safe_to_item(db: Session, r: Reservation) -> ReservationItem | None:
    try:
        return _to_item(db, r)
    except Exception:
        logger.exception("reservation list item failed id=%s order=%s", r.id, r.order_no)
        return None


def _sync_user_active_reservations(
    db: Session,
    user: User,
    now: datetime | None = None,
) -> list[Reservation]:
    """完结已过期订单，返回用户全部进行中预约（按开始时间排序）。"""
    now = now or datetime.now()
    stale = db.scalars(
        select(Reservation).where(
            Reservation.user_id == user.id,
            Reservation.pay_status == 1,
            Reservation.status.in_([0, 1]),
            Reservation.end_time <= now,
        )
    ).all()
    changed = False
    for row in stale:
        if finalize_expired_reservation(db, row, now):
            changed = True

    rows = db.scalars(
        select(Reservation)
        .where(
            Reservation.user_id == user.id,
            Reservation.pay_status == 1,
            Reservation.status.in_([0, 1]),
            Reservation.end_time > now,
        )
        .order_by(Reservation.start_time)
    ).all()
    for row in rows:
        if auto_checkin_reservation(db, row, when=now):
            changed = True
    if changed:
        db.commit()
        for row in rows:
            db.refresh(row)
    return rows


def _assert_seat_available_for_pay(db: Session, reservation: Reservation) -> None:
    if reservation.status == 3 or reservation.pay_status == 2:
        raise HTTPException(status_code=409, detail="预约已取消，请重新预约")
    if reservation.end_time <= datetime.now():
        raise HTTPException(status_code=409, detail="预约时段已结束，请重新预约")
    conflict = seat_conflict_excluding(
        db,
        reservation.seat_id,
        reservation.start_time,
        reservation.end_time,
        reservation.id,
    )
    if conflict:
        raise HTTPException(status_code=409, detail="该座位已被他人预约，请重新选座")


@router.post("/preview", response_model=ResponseModel[ReservationPreviewResponse])
def preview(
    body: ReservationPreviewRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    start, end, duration, seat, price = _prepare_booking(db, body, user=user)
    discount, final_price, _ = _resolve_coupon_price(db, user.id, body.coupon_id, price)
    return ResponseModel(
        data=ReservationPreviewResponse(
            store_id=body.store_id,
            seat_id=seat.id,
            seat_code=seat.seat_code,
            bill_type=body.bill_type,
            start_time=start,
            end_time=end,
            duration_hours=duration,
            original_price=price,
            discount_price=discount,
            final_price=final_price,
        )
    )


@router.post("/create", response_model=ResponseModel[ReservationItem])
def create(
    body: ReservationCreateRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    start, end, duration, seat, price = _prepare_booking(
        db, body, require_seat=bool(body.seat_id), user=user
    )
    discount, final_price, coupon = _resolve_coupon_price(db, user.id, body.coupon_id, price)

    with lock_seats(db, seat.id):
        # 锁内二次校验，避免与已支付订单时段冲突（防超卖）
        if seat_conflict_excluding(db, seat.id, start, end):
            raise HTTPException(status_code=409, detail="该座位时段已被预约，请重新选座")

        # 幂等：同一用户对同座位同时段已有未支付单则直接复用，避免重复下单堆积
        existing = db.scalar(
            select(Reservation).where(
                Reservation.user_id == user.id,
                Reservation.seat_id == seat.id,
                Reservation.bill_type == body.bill_type,
                Reservation.start_time == start,
                Reservation.end_time == end,
                Reservation.status == 0,
                Reservation.pay_status == 0,
            ).with_for_update().execution_options(populate_existing=True)
        )
        if existing:
            if existing.pay_mchid:
                if existing.coupon_id != (coupon.id if coupon else None) or existing.final_price != final_price:
                    raise HTTPException(status_code=409, detail="订单已发起微信支付，请取消后重新下单")
                return ResponseModel(data=_to_item(db, existing))
            existing.original_price = price
            existing.discount_price = discount
            existing.final_price = final_price
            existing.coupon_id = coupon.id if coupon else None
            user.preferred_store_id = body.store_id
            db.commit()
            db.refresh(existing)
            return ResponseModel(data=_to_item(db, existing))

        user.preferred_store_id = body.store_id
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
            coupon_id=coupon.id if coupon else None,
            pay_status=0,
            status=0,
        )
        db.add(reservation)
        db.commit()
        db.refresh(reservation)
        return ResponseModel(data=_to_item(db, reservation))


def _assert_unpaid(reservation: Reservation, pay_type: PayType) -> None:
    if reservation.pay_status == 1:
        raise HTTPException(status_code=400, detail="订单已支付")
    if reservation.pay_mchid and pay_type != PayType.wechat:
        raise HTTPException(status_code=409, detail="订单已发起微信支付，请完成支付或取消后重新下单")


@in_worker(router.post("/pay", response_model=ResponseModel[ReservationPayResponse]))
async def pay(
    body: ReservationPayRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reservation = db.scalar(
        select(Reservation).where(
            Reservation.order_no == body.order_no, Reservation.user_id == user.id
        ).with_for_update().execution_options(populate_existing=True)
    )
    if not reservation:
        raise HTTPException(status_code=404, detail="订单不存在")
    _assert_unpaid(reservation, body.pay_type)
    if body.coupon_id is not None and body.coupon_id != reservation.coupon_id:
        raise HTTPException(status_code=400, detail="优惠券与订单不一致，请重新下单")

    _assert_seat_available_for_pay(db, reservation)

    store = db.get(Store, reservation.store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    try:
        # 时段在下单时已校验；付款前只确认门店没有临时停业或闭店
        validate_store_open(
            db, reservation.store_id, reservation.bill_type, reservation.start_time, reservation.end_time
        )
        assert_store_allows_pay_type(store, body.pay_type.value)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if getattr(store, "benefits_isolated", 0) and reservation.coupon_id:
        raise HTTPException(status_code=400, detail="该门店不可使用全局优惠券")

    # 夜读不售单次票：无 night 价格时只能用晚自习月卡支付
    if reservation.bill_type == BillType.night and body.pay_type != PayType.period_card:
        has_night_price = db.scalar(
            select(PricingRule.id).where(
                PricingRule.store_id == reservation.store_id,
                PricingRule.bill_type == BillType.night,
                PricingRule.is_active == 1,
            )
        )
        if not has_night_price:
            raise HTTPException(status_code=400, detail="夜读请使用晚自习月卡预约支付")

    if body.pay_type != PayType.period_card:
        try:
            validate_flat_price_span(db, reservation)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    # 门店未配置定价的 0 元订单只能由期限卡抵扣，不能当作免费订单付款
    if (
        body.pay_type != PayType.period_card
        and (reservation.original_price or Decimal("0")) <= 0
        and not _has_active_price(db, reservation.store_id, reservation.bill_type)
    ):
        raise HTTPException(status_code=400, detail="该预约请使用期限卡支付")

    if body.pay_type == PayType.period_card:
        if not body.period_card_id:
            raise HTTPException(status_code=400, detail="请选择期限卡")
        card = db.get(PeriodCard, body.period_card_id)
        if not card or card.user_id != user.id:
            raise HTTPException(status_code=404, detail="期限卡不存在")
        try:
            validate_period_card_for_reservation(
                db,
                card,
                reservation.bill_type,
                reservation.start_time,
                reservation.end_time,
                reservation.store_id,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        with lock_seats(db, reservations=[reservation]):
            _assert_unpaid(reservation, body.pay_type)
            _assert_seat_available_for_pay(db, reservation)
            # 锁住卡再扣减，避免同一张卡同时付两单
            db.refresh(card, with_for_update=True)
            # 持卡支付不消耗现金优惠券；解除订单绑定，防止取消时退回别单的券。
            reservation.coupon_id = None
            try:
                consume_period_card(
                    db,
                    card,
                    reservation.bill_type,
                    reservation.start_time,
                    reservation.end_time,
                    reservation.store_id,
                )
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from e
            reservation.pay_type = PayType.period_card
            reservation.pay_status = 1
            reservation.period_card_id = card.id
            reservation.final_price = Decimal("0.00")
            db.commit()
        await finalize_reservation_after_pay(db, reservation)
        return ResponseModel(
            data=ReservationPayResponse(order_no=body.order_no, pay_type=PayType.period_card)
        )

    if body.pay_type == PayType.balance:
        if user.balance < (reservation.final_price or Decimal("0")):
            raise HTTPException(status_code=400, detail="余额不足")
        with lock_seats(db, reservations=[reservation]):
            _assert_unpaid(reservation, body.pay_type)
            _assert_seat_available_for_pay(db, reservation)
            _mark_pay_coupon(db, user.id, body.coupon_id, reservation)
            try:
                add_wallet_log(
                    db, user, "consume", reservation.final_price or Decimal("0"),
                    f"预约消费-{reservation.order_no}", reservation.order_no,
                )
            except ValueError:
                raise HTTPException(status_code=400, detail="余额不足")
            reservation.pay_type = PayType.balance
            reservation.pay_status = 1
            db.commit()
        await finalize_reservation_after_pay(db, reservation)
        return ResponseModel(
            data=ReservationPayResponse(order_no=body.order_no, pay_type=PayType.balance)
        )

    if body.pay_type == PayType.wechat and (reservation.final_price or Decimal("0")) <= 0:
        # 微信不接受 0 元订单：优惠券全额抵扣时直接完成支付并核销优惠券
        outcome = await complete_reservation_wechat_payment(db, reservation)
        if outcome == "conflict":
            raise HTTPException(status_code=409, detail="座位或优惠券已不可用，请重新预约")
        return ResponseModel(
            data=ReservationPayResponse(order_no=body.order_no, pay_type=PayType.wechat)
        )

    if body.pay_type == PayType.wechat:
        try:
            pay_account = resolve_pay_account(db, store)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        try:
            claim_reservation_coupon(db, reservation, reserve=True)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        reservation.pay_type = PayType.wechat
        reservation.pay_mchid = pay_account.mchid
        db.commit()
        attach = f"coupon_id={reservation.coupon_id}" if reservation.coupon_id else None
        try:
            pay_params = WechatPayService.create_jsapi_order(
                body.order_no,
                reservation.final_price or Decimal("0"),
                user.openid,
                f"{settings.brand_full}-{reservation.order_no}",
                attach=attach,
                pay_account=pay_account,
            )
        except Exception as e:
            logger.exception("wechat pay create_jsapi_order failed order_no=%s", body.order_no)
            raise HTTPException(status_code=502, detail="微信支付下单失败，请稍后重试或联系店长") from e
        # WechatPayParams 可能不含 mchid 字段，剔除额外键
        wp = {k: v for k, v in pay_params.items() if k in WechatPayParams.model_fields}
        return ResponseModel(
            data=ReservationPayResponse(
                order_no=body.order_no,
                pay_type=PayType.wechat,
                wechat_pay=WechatPayParams(**wp),
            )
        )

    raise HTTPException(status_code=400, detail="不支持的支付方式")


@in_worker(router.post("/{reservation_id}/confirm-pay", response_model=ResponseModel[ReservationItem]))
async def confirm_pay(
    reservation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """微信支付客户端成功后主动确认入账（回调延迟时入座/订单页才能看到进行中预约）。"""
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    if reservation.pay_status == 1:
        return ResponseModel(data=_to_item(db, reservation))
    if reservation.pay_type != PayType.wechat:
        raise HTTPException(status_code=400, detail="订单尚未支付")

    pay_acc = resolve_account_for_mchid(db, reservation.pay_mchid)
    try:
        query = WechatPayService.query_order(reservation.order_no, pay_account=pay_acc)
    except Exception as e:
        logger.warning("wechat pay query_order failed order_no=%s: %s", reservation.order_no, e)
        raise HTTPException(status_code=502, detail="查询支付结果失败，请稍后重试") from e
    if not query or query.get("trade_state") != "SUCCESS":
        raise HTTPException(status_code=400, detail="支付尚未到账，请稍后再试")

    outcome = await complete_reservation_wechat_payment(
        db,
        reservation,
        attach=query.get("attach"),
        paid_fen=query.get("amount_total"),
        success_time=query.get("success_time"),
    )
    if outcome == "conflict":
        raise HTTPException(status_code=409, detail="座位已被占用，款项将原路退回")
    if outcome == "amount_mismatch":
        raise HTTPException(status_code=400, detail="支付金额异常，请联系店长")
    db.refresh(reservation)
    return ResponseModel(data=_to_item(db, reservation))


@in_worker(router.post("/{reservation_id}/mock-pay", response_model=ResponseModel))
async def mock_pay(
    reservation_id: int,
    coupon_id: int | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """开发环境模拟支付成功"""
    block_mock_in_production()
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    reservation.pay_status = 1
    reservation.pay_type = PayType.wechat
    _mark_pay_coupon(db, user.id, coupon_id, reservation)
    db.commit()
    await finalize_reservation_after_pay(db, reservation)
    return ResponseModel(message="模拟支付成功")


@router.get("/list", response_model=ResponseModel[list[ReservationItem]])
def list_reservations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    now = datetime.now()
    rows = db.scalars(
        select(Reservation)
        .where(Reservation.user_id == user.id)
        .order_by(Reservation.created_at.desc())
        .limit(50)
    ).all()
    changed = False
    for row in rows:
        try:
            if finalize_expired_reservation(db, row, now):
                changed = True
            elif auto_checkin_reservation(db, row, when=now):
                changed = True
        except Exception:
            logger.exception("reservation row sync skipped id=%s", row.id)
    if changed:
        try:
            db.commit()
            for row in rows:
                db.refresh(row)
        except Exception:
            logger.exception("reservation list commit failed user=%s", user.id)
            db.rollback()
    return ResponseModel(data=_to_items_batch(db, rows))


@router.get("/active/list", response_model=ResponseModel[list[ReservationItem]])
def list_active_reservations(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    now = datetime.now()
    rows = _sync_user_active_reservations(db, user, now)
    return ResponseModel(data=_to_items_batch(db, rows))


@router.get("/active", response_model=ResponseModel[ReservationItem | None])
def active_reservation(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    now = datetime.now()
    rows = _sync_user_active_reservations(db, user, now)
    for row in rows:
        if reservation_unlock_allowed(row, now):
            return ResponseModel(data=_to_item(db, row))
    return ResponseModel(data=None)


class ChangeSeatRequest(BaseModel):
    seat_id: int


class ExtendReservationRequest(BaseModel):
    extra_hours: int = Field(default=1, ge=1, le=12)
    pay_type: PayType = PayType.balance


def _assert_user_can_change_seat(reservation: Reservation) -> None:
    if reservation.pay_status != 1:
        raise HTTPException(status_code=400, detail="仅已付款订单可换座")
    if reservation.status not in (0, 1):
        raise HTTPException(status_code=400, detail="当前订单状态不可换座")
    if reservation.end_time <= datetime.now():
        raise HTTPException(status_code=400, detail="预约已结束，不可换座")


@router.get("/{reservation_id}/seat-options", response_model=ResponseModel)
def reservation_seat_options(
    reservation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    _assert_user_can_change_seat(reservation)

    current = db.get(Seat, reservation.seat_id)
    return ResponseModel(
        data={
            "reservation_id": reservation.id,
            "order_no": reservation.order_no,
            "store_id": reservation.store_id,
            "current_seat_id": reservation.seat_id,
            "current_seat_code": current.seat_code if current else None,
            "start_time": reservation.start_time.isoformat(),
            "end_time": reservation.end_time.isoformat(),
            "seats": seat_options_for_change(db, reservation),
        }
    )


@router.post("/{reservation_id}/change-seat", response_model=ResponseModel[ReservationItem])
def user_change_reservation_seat(
    reservation_id: int,
    body: ChangeSeatRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    _assert_user_can_change_seat(reservation)
    with lock_seats(db, body.seat_id, reservations=[reservation]):
        try:
            new_seat, old_seat = change_reservation_seat(db, reservation, body.seat_id)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        db.commit()
    db.refresh(reservation)
    return ResponseModel(
        message=f"已换座：{old_seat.seat_code} → {new_seat.seat_code}",
        data=_to_item(db, reservation),
    )


@router.post("/{reservation_id}/extend", response_model=ResponseModel)
def extend_reservation(
    reservation_id: int,
    body: ExtendReservationRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    if body.pay_type != PayType.balance:
        raise HTTPException(status_code=400, detail="当前仅支持余额续时，请先充值后再续时")

    with lock_seats(db, reservations=[reservation]):
        try:
            extra_amount = extend_reservation_with_balance(db, reservation, user, body.extra_hours)
        except ValueError as e:
            msg = str(e)
            status_code = 409 if "已被预约" in msg else 400
            raise HTTPException(status_code=status_code, detail=msg) from e
        db.commit()
    db.refresh(reservation)
    return ResponseModel(
        message=f"续时成功，已延长 {body.extra_hours} 小时",
        data={
            "reservation": _to_item(db, reservation).model_dump(),
            "extra_amount": float(extra_amount),
            "extra_hours": body.extra_hours,
        },
    )


@router.get("/{reservation_id}", response_model=ResponseModel[ReservationItem])
def get_reservation(
    reservation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    return ResponseModel(data=_to_item(db, reservation))


@router.post("/{reservation_id}/checkin", response_model=ResponseModel)
def checkin(
    reservation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    if reservation.pay_status != 1:
        raise HTTPException(status_code=400, detail="订单未支付")
    if reservation.status != 0:
        raise HTTPException(status_code=400, detail="当前状态不可入座")
    if not reservation_unlock_allowed(reservation):
        detail = reservation_unlock_message(reservation) or "当前无法入座"
        raise HTTPException(status_code=400, detail=detail)
    if not auto_checkin_reservation(db, reservation, allow_early=True):
        raise HTTPException(status_code=400, detail="当前无法入座")
    db.commit()
    return ResponseModel(message="入座成功")


@router.post("/{reservation_id}/checkout", response_model=ResponseModel)
def checkout(
    reservation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    # 连点或与自动离座同时发生时，只计一次学习时长和积分
    db.commit()
    db.refresh(reservation, with_for_update=True)
    db.refresh(user, with_for_update=True)
    if reservation.pay_status != 1:
        raise HTTPException(status_code=400, detail="订单未支付")
    if reservation.status != 1:
        raise HTTPException(status_code=400, detail="请先开门入座")
    reservation.status = 2
    reservation.actual_end_time = datetime.now()
    record_study_on_checkout(db, reservation, user)
    db.commit()
    return ResponseModel(message="已离座")


@router.post("/{reservation_id}/cancel", response_model=ResponseModel)
def cancel(
    reservation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    reservation = db.get(Reservation, reservation_id)
    if not reservation or reservation.user_id != user.id:
        raise HTTPException(status_code=404, detail="订单不存在")
    try:
        message = cancel_reservation(db, reservation, user, "用户取消预约")
    except RefundPendingError as exc:
        # 预约已取消、退款已提交或等待系统自动重试，对用户而言取消是成功的
        return ResponseModel(message=str(exc.detail), data={"refund_pending": True})
    return ResponseModel(message=message, data={"refund_pending": False})
