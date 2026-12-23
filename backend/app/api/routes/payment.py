import asyncio
import logging
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.session import get_db
from app.models import CardPurchaseOrder, Coupon, PayType, RechargeOrder, Reservation, User
from app.schemas.common import ResponseModel
from app.services.booking import finalize_reservation_after_pay, fulfill_recharge_order, seat_conflict_excluding
from app.services.card_service import fulfill_card_purchase
from app.services.coupon_service import claim_reservation_coupon, refund_coupon_for_reservation
from app.services.reservation_cancel import REFUND_PENDING
from app.services.seat_lock import lock_seats
from app.services.pay_account import list_resolved_accounts_for_notify
from app.services.wechat_pay import WechatPayService, resolve_account_for_mchid
from app.services.receipts import payment_time

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/payment", tags=["支付"])


def _amount_ok(expected: Decimal | None, paid_fen) -> bool:
    """校验微信订单金额（分，含代金券抵扣部分）与本地订单金额一致；mock 或未提供金额时跳过。"""
    if paid_fen is None:
        return True
    try:
        return int((Decimal(str(expected or 0)) * 100).quantize(Decimal("1"))) == int(paid_fen)
    except Exception:
        return False


def _apply_coupon_from_attach(db: Session, reservation: Reservation, attach: str | None) -> None:
    # attach 是历史兼容字段；订单保存的券才是唯一依据。
    claim_reservation_coupon(db, reservation)


async def complete_reservation_wechat_payment(
    db: Session,
    reservation: Reservation,
    *,
    attach: str | None = None,
    paid_fen: int | None = None,
    success_time: str | None = None,
) -> str:
    """
    将预约标记为已支付并完成后续流程。
    返回: paid | conflict | amount_mismatch | already_paid
    """
    if reservation.pay_status in (1, 2):
        return "already_paid"
    if not _amount_ok(reservation.final_price, paid_fen):
        logger.error(
            "预约支付金额不符 %s 订单=%s 实付分=%s",
            reservation.order_no,
            reservation.final_price,
            paid_fen,
        )
        return "amount_mismatch"

    with lock_seats(db, reservations=[reservation], busy_status=503):
        if reservation.pay_status in (1, 2):
            return "already_paid"
        reservation.paid_at = payment_time(success_time)
        reservation.pay_type = PayType.wechat
        # 时段已结束才到账的订单无法使用，按冲突原路退款
        conflict = reservation.end_time <= datetime.now() or seat_conflict_excluding(
            db,
            reservation.seat_id,
            reservation.start_time,
            reservation.end_time,
            reservation.id,
        )
        coupon_error = None
        if not conflict and reservation.status != 3:
            try:
                _apply_coupon_from_attach(db, reservation, attach)
            except ValueError as exc:
                coupon_error = str(exc)
                logger.warning("reservation coupon conflict order_no=%s: %s", reservation.order_no, exc)
        if conflict or reservation.status == 3 or coupon_error:
            amount = reservation.final_price or Decimal("0")
            reservation.status = 3
            reservation.refund_remark = REFUND_PENDING
            db.commit()
            confirmed = amount <= 0
            try:
                if not confirmed:
                    pay_acc = resolve_account_for_mchid(db, reservation.pay_mchid)
                    if reservation.pay_mchid and pay_acc.mchid != reservation.pay_mchid:
                        raise ValueError("原收款商户不可用")
                    confirmed = WechatPayService.refund(
                        reservation.order_no,
                        amount,
                        amount,
                        "座位冲突自动退款",
                        pay_account=pay_acc,
                        confirmed_refund_no=f"RF_CONFLICT_{reservation.order_no}",
                    )
            except Exception:
                logger.exception("座位冲突自动退款失败 order_no=%s", reservation.order_no)
            if not confirmed:
                raise HTTPException(status_code=503, detail="预约已取消，退款结果待确认")
            reservation.pay_status = 2
            reservation.refunded_at = payment_time(None)
            reservation.refund_remark = "预约冲突或取消后到账，已原路退款"
            refund_coupon_for_reservation(db, reservation)
            db.commit()
            return "conflict"

        reservation.pay_status = 1
        reservation.pay_type = PayType.wechat
        db.commit()

    await finalize_reservation_after_pay(db, reservation)
    return "paid"


def _mchid_mismatch(order_mchid: str | None, notify_mchid: str | None) -> bool:
    if not order_mchid or not notify_mchid:
        return False
    return order_mchid != notify_mchid


@router.post("/wechat/notify")
async def wechat_pay_notify(request: Request, db: Session = Depends(get_db)):
    """微信支付结果回调（生产环境需配置商户平台 notify_url）。"""
    body = await request.body()
    # 入账要等座位锁和数据库行锁，不能占用事件循环
    return await run_in_threadpool(_handle_wechat_notify, db, dict(request.headers), body)


def _handle_wechat_notify(db: Session, headers: dict, body: bytes) -> dict:
    accounts = list_resolved_accounts_for_notify(db)
    result = WechatPayService.verify_notify(headers, body, accounts=accounts)
    if not result:
        raise HTTPException(status_code=400, detail="invalid notify")

    order_no = result.get("out_trade_no")
    paid_fen = result.get("amount_total")
    notify_mchid = result.get("mchid")
    if order_no and result.get("trade_state") == "SUCCESS":
        if str(order_no).startswith("CRD"):
            order = db.scalar(select(CardPurchaseOrder).where(CardPurchaseOrder.order_no == order_no))
            if order and order.pay_status != 1:
                if _mchid_mismatch(order.pay_mchid, notify_mchid):
                    logger.error(
                        "回调商户号不符 CRD %s order=%s notify=%s",
                        order_no,
                        order.pay_mchid,
                        notify_mchid,
                    )
                    return {"code": "SUCCESS", "message": "成功"}
                if not _amount_ok(order.amount, paid_fen):
                    logger.error("回调金额不符 CRD %s 订单=%s 实付分=%s", order_no, order.amount, paid_fen)
                    return {"code": "SUCCESS", "message": "成功"}
                fulfill_card_purchase(db, order, success_time=result.get("success_time"))
                db.commit()
            return {"code": "SUCCESS", "message": "成功"}

        if str(order_no).startswith("RCH"):
            order = db.scalar(select(RechargeOrder).where(RechargeOrder.order_no == order_no))
            if order and order.pay_status != 1:
                if not _amount_ok(order.amount, paid_fen):
                    logger.error("回调金额不符 RCH %s 订单=%s 实付分=%s", order_no, order.amount, paid_fen)
                    return {"code": "SUCCESS", "message": "成功"}
                fulfill_recharge_order(db, order, success_time=result.get("success_time"))
                db.commit()
            return {"code": "SUCCESS", "message": "成功"}

        reservation = db.scalar(select(Reservation).where(Reservation.order_no == order_no))
        if reservation and reservation.pay_status != 1:
            if _mchid_mismatch(reservation.pay_mchid, notify_mchid):
                logger.error(
                    "回调商户号不符 RES %s order=%s notify=%s",
                    order_no,
                    reservation.pay_mchid,
                    notify_mchid,
                )
                return {"code": "SUCCESS", "message": "成功"}
            asyncio.run(complete_reservation_wechat_payment(
                db,
                reservation,
                attach=result.get("attach"),
                paid_fen=paid_fen,
                success_time=result.get("success_time"),
            ))
    return {"code": "SUCCESS", "message": "成功"}


class ClientPayErrorReport(BaseModel):
    err_msg: str = Field(..., max_length=500)
    errno: int | None = None
    order_type: str | None = Field(default=None, max_length=32)
    order_no: str | None = Field(default=None, max_length=64)
    reservation_id: int | None = None
    store_id: int | None = None
    amount: str | None = Field(default=None, max_length=32)
    scene: int | None = None
    platform: str | None = Field(default=None, max_length=32)
    system: str | None = Field(default=None, max_length=64)
    brand_model: str | None = Field(default=None, max_length=128)
    wechat_version: str | None = Field(default=None, max_length=32)
    sdk_version: str | None = Field(default=None, max_length=32)
    page: str | None = Field(default=None, max_length=128)


@router.post("/client-error", response_model=ResponseModel)
def report_client_pay_error(
    body: ClientPayErrorReport,
    user: User = Depends(get_current_user),
):
    """记录小程序端 wx.requestPayment 失败的真实报错与入口诊断信息。"""
    logger.warning(
        "wechat_pay_client_error user_id=%s store_id=%s order_type=%s order_no=%s "
        "reservation_id=%s amount=%s scene=%s platform=%s system=%s model=%s "
        "wx_ver=%s sdk=%s page=%s errno=%s err_msg=%s",
        user.id,
        body.store_id,
        body.order_type,
        body.order_no,
        body.reservation_id,
        body.amount,
        body.scene,
        body.platform,
        body.system,
        body.brand_model,
        body.wechat_version,
        body.sdk_version,
        body.page,
        body.errno,
        body.err_msg,
    )
    return ResponseModel(data={"logged": True})
