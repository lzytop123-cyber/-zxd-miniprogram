"""收款的来源同步、日期口径与汇总。所有金额计算保留两位小数。"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import String, and_, func, literal, or_, select, type_coerce
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql import ColumnElement

from app.models import CardPurchaseOrder, MeituanOrder, PayType, RechargeOrder, Reservation, User
from app.models.receipts import Receipt, ReceiptRefund


def prefixed_key(prefix: str, value_col):
    """拼出与 receipts.source_key 比较的键。

    不能用 CAST(... AS CHAR)：它在 MySQL 里带连接的排序规则，和列的排序规则不同时会报
    “Illegal mix of collations”。直接拼接时结果跟随被比较的列。
    """
    return literal(prefix) + type_coerce(value_col, String)


def _prefixed_keys(prefix: str, value_col, store_col, store_id: int):
    return select(prefixed_key(prefix, value_col)).where(store_col == store_id)

CHANNELS = {"meituan": "美团", "douyin": "抖音", "wechat_pay": "小程序微信支付", "wechat_transfer": "微信转账"}
BEIJING = timezone(timedelta(hours=8))


def today() -> date:
    return datetime.now(BEIJING).date()


def payment_time(success_time: str | None = None) -> datetime:
    """统一为北京时间墙钟；无平台时间时用确认时间。"""
    if success_time:
        value = datetime.fromisoformat(success_time.replace("Z", "+00:00"))
        if value.tzinfo is not None:
            return value.astimezone(BEIJING).replace(tzinfo=None)
        return value
    return datetime.now(BEIJING).replace(tzinfo=None)


def money(value) -> str:
    return format(Decimal(value or 0), ".2f")


def receipt_item(row: Receipt) -> dict:
    return {
        "id": row.id, "channel": row.channel, "amount": money(row.amount),
        "refunded_amount": money(row.refunded_amount),
        "remaining": money(row.amount - row.refunded_amount),
        "received_on": row.received_on, "customer": row.customer,
        "reference": row.reference, "remark": row.remark,
        "store_id": row.store_id,
        "automatic": not row.source_key.startswith("manual:"),
        "source_label": "核销同步" if row.source_key.startswith("platform:") else ("手工登记" if row.source_key.startswith("manual:") else "微信同步"),
        "refund_needs_review": row.source_refunded and row.refunded_amount < row.amount,
    }


def refund_item(row: ReceiptRefund, receipt: Receipt) -> dict:
    return {
        "id": row.id, "receipt_id": row.receipt_id, "amount": money(row.amount),
        "refunded_on": row.refunded_on, "reason": row.reason, "status": "completed",
        "channel": receipt.channel, "customer": receipt.customer, "reference": receipt.reference,
    }


def period(year: int, month: int | None = None) -> tuple[date, date]:
    start = date(year, month or 1, 1)
    end = date(year + 1, 1, 1) if month is None or month == 12 else date(year, month + 1, 1)
    return start, end


def store_scope_clause(store_id: int) -> ColumnElement[bool]:
    """单店合计按收款自己的 store_id。

    回填前的旧行 store_id 仍为空，这时才退回关联预约/购卡/核销订单。
    已经写上门店的行不再走关联，避免同一笔在回填后被另一家店再算一次。
    """
    linked_to_store = or_(
        Receipt.source_key.in_(_prefixed_keys("platform:", MeituanOrder.id, MeituanOrder.store_id, store_id)),
        Receipt.source_key.in_(
            _prefixed_keys("reservation:", Reservation.order_no, Reservation.store_id, store_id)
        ),
        Receipt.source_key.in_(
            _prefixed_keys("card:", CardPurchaseOrder.order_no, CardPurchaseOrder.store_id, store_id)
        ),
    )
    return or_(Receipt.store_id == store_id, and_(Receipt.store_id.is_(None), linked_to_store))


def apply_store_scope(query, store_id: int | None):
    if store_id:
        return query.where(store_scope_clause(store_id))
    return query


def totals(
    db: Session,
    start: date,
    end: date,
    channel: str | None = None,
    store_id: int | None = None,
) -> dict:
    """月汇总跟收款走：退款从原收款所在月份扣除，不记到退款当天。"""
    query = select(
        func.coalesce(func.sum(Receipt.amount), 0),
        func.coalesce(func.sum(Receipt.refunded_amount), 0),
    ).where(Receipt.received_on >= start, Receipt.received_on < end)
    if channel:
        query = query.where(Receipt.channel == channel)
    query = apply_store_scope(query, store_id)
    received, refunded = db.execute(query).one()
    return {"received": money(received), "refunded": money(refunded), "net": money(received - refunded)}


def sync_wechat(db: Session) -> int:
    """显式同步：只导入成功现金支付，唯一来源键保证重试/并发不重复。"""
    from app.services.booking import extension_charges

    added = 0
    for model, prefix, label in (
        (Reservation, "reservation:", "预约支付"),
        (CardPurchaseOrder, "card:", "套餐购买"),
        (RechargeOrder, "recharge:", "余额充值"),
    ):
        amount_col = model.final_price if model is Reservation else model.amount
        source_key = prefix + model.order_no
        query = (
            select(model, User.nickname, Receipt)
            .outerjoin(User, User.id == model.user_id)
            .outerjoin(Receipt, Receipt.source_key == source_key)
            .where(model.pay_type == PayType.wechat, model.pay_status.in_([1, 2]), amount_col > 0)
            .where(or_(Receipt.id.is_(None), (model.pay_status == 2) & (Receipt.source_refunded == False), Receipt.received_on.is_(None)))
        )
        for order, nickname, existing in db.execute(query).all():
            fallback = order.paid_at or order.created_at
            order_store = getattr(order, "store_id", None)
            if existing:
                existing.source_refunded = order.pay_status == 2
                if existing.received_on is None and fallback:
                    existing.received_on = fallback.date()
                if existing.store_id is None and order_store:
                    existing.store_id = order_store
                continue
            amount = order.final_price if model is Reservation else order.amount
            if model is Reservation:
                # 续时用余额支付，不属于微信收款
                amount -= extension_charges(db, order)[0]
                if amount <= 0:
                    continue
            row = Receipt(
                source_key=prefix + order.order_no, channel="wechat_pay",
                amount=amount,
                received_on=fallback.date() if fallback else None,
                customer=nickname or f"用户 {order.user_id}", reference=order.order_no,
                remark=label, source_refunded=order.pay_status == 2,
                store_id=order_store,
            )
            try:
                with db.begin_nested():
                    db.add(row)
                    db.flush()
                added += 1
            except IntegrityError:
                # A parallel sync may already have inserted the same source.
                if not db.scalar(select(Receipt.id).where(Receipt.source_key == row.source_key)):
                    raise
    return added
