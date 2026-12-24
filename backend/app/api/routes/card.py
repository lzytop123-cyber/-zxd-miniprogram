from datetime import datetime
from decimal import Decimal
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.prod import block_mock_in_production
from app.db.session import get_db
from app.models import (
    BillType,
    CardPackage,
    CardPurchaseOrder,
    CardType,
    PayType,
    PeriodCard,
    PricingRule,
    Store,
    User,
)
from app.schemas.common import ResponseModel
from app.services.booking import add_wallet_log
from app.services.card_service import (
    BILL_TYPE_LABELS,
    CARD_TYPE_TO_BILL,
    PURCHASABLE_BILL_TYPES,
    PURCHASABLE_CARD_TYPES,
    effective_package_valid_days,
    fulfill_card_purchase,
    hourly_allows_multi_booking,
)
from app.services.pay_account import assert_store_allows_pay_type, resolve_pay_account
from app.services.wechat_pay import WechatPayService, resolve_account_for_mchid

router = APIRouter(prefix="/card", tags=["期限卡"])
logger = logging.getLogger(__name__)


class CardPurchaseRequest(BaseModel):
    store_id: int
    package_id: int | None = None
    bill_type: BillType | None = None
    pay_type: PayType = PayType.wechat


def _time_hm(value) -> str | None:
    return value.strftime("%H:%M") if value else None


def _package_item(pkg: CardPackage) -> dict:
    ct = pkg.card_type
    quota = int(pkg.quota_value or 1)
    valid_days = effective_package_valid_days(ct, quota, pkg.valid_days)
    return {
        "id": pkg.id,
        "package_id": pkg.id,
        # 兼容旧前端 wx:key="pricing_rule_id" 与 bill_type 路由跳转
        "pricing_rule_id": pkg.id,
        "name": pkg.name,
        "label": pkg.name,
        "card_type": ct.value,
        "bill_type": ct.value,
        "price": float(pkg.price),
        "original_price": float(pkg.original_price) if pkg.original_price is not None else None,
        "quota_value": quota,
        "hours": quota if ct == CardType.hourly else None,
        "session_count": quota if ct == CardType.session else None,
        "pass_days": quota if ct in (CardType.daily, CardType.weekly, CardType.monthly, CardType.quarterly, CardType.night_monthly) else None,
        "valid_days": valid_days,
        "allow_multi_use": bool(pkg.allow_multi_use) if ct == CardType.hourly else None,
        "night_start": _time_hm(pkg.night_start),
        "night_end": _time_hm(pkg.night_end),
        "badge": pkg.badge,
        "remark": pkg.remark,
        "is_featured": bool(getattr(pkg, "is_featured", 0)),
        "sort_order": pkg.sort_order,
    }


def _card_purchase_result_fields(card: PeriodCard | None) -> dict:
    if not card:
        return {}
    is_hourly = card.card_type == CardType.hourly
    return {
        "card_id": card.id,
        "card_name": card.card_name,
        "card_type": card.card_type.value,
        "hours": float(card.total_hours) if is_hourly and card.total_hours is not None else None,
        "allow_multi_use": hourly_allows_multi_booking(card) if is_hourly else None,
    }


@router.get("/packages", response_model=ResponseModel)
def list_card_packages(
    store_id: int = Query(...),
    db: Session = Depends(get_db),
):
    store = db.get(Store, store_id)
    if not store or store.status != 1:
        raise HTTPException(status_code=404, detail="门店不存在")
    pkgs = db.scalars(
        select(CardPackage)
        .where(
            CardPackage.store_id == store_id,
            CardPackage.is_active == 1,
            CardPackage.card_type.in_(list(PURCHASABLE_CARD_TYPES)),
        )
        .order_by(CardPackage.is_featured.desc(), CardPackage.sort_order, CardPackage.id)
    ).all()
    return ResponseModel(
        data={
            "store_id": store_id,
            "store_name": store.name,
            "items": [_package_item(p) for p in pkgs],
        }
    )


def _resolve_purchase_target(
    db: Session,
    store_id: int,
    package_id: int | None,
    bill_type: BillType | None,
) -> tuple[CardPackage | None, PricingRule | None]:
    """解析购买目标：优先按 package_id 查独立套餐表，旧客户端未传时按 bill_type 兼容回退。"""
    if package_id is not None:
        pkg = db.scalar(
            select(CardPackage).where(
                CardPackage.id == package_id,
                CardPackage.store_id == store_id,
                CardPackage.is_active == 1,
            )
        )
        if not pkg:
            raise HTTPException(status_code=404, detail="该套餐已下架或不存在")
        if pkg.card_type not in PURCHASABLE_CARD_TYPES:
            raise HTTPException(status_code=400, detail="该套餐不支持在线购买")
        return pkg, None

    if bill_type is None:
        raise HTTPException(status_code=400, detail="请选择要购买的套餐")

    try:
        target_card_type = CardType(bill_type.value)
    except ValueError:
        target_card_type = None

    if target_card_type and target_card_type in PURCHASABLE_CARD_TYPES:
        pkg = db.scalar(
            select(CardPackage)
            .where(
                CardPackage.store_id == store_id,
                CardPackage.card_type == target_card_type,
                CardPackage.is_active == 1,
            )
            .order_by(CardPackage.sort_order, CardPackage.id)
        )
        if pkg:
            return pkg, None

    if bill_type not in PURCHASABLE_BILL_TYPES:
        raise HTTPException(status_code=400, detail="该套餐不支持在线购买")

    rule = db.scalar(
        select(PricingRule).where(
            PricingRule.store_id == store_id,
            PricingRule.bill_type == bill_type,
            PricingRule.is_active == 1,
        )
    )
    if not rule:
        raise HTTPException(status_code=404, detail="该门店暂无此套餐定价")
    return None, rule


@router.post("/purchase", response_model=ResponseModel)
def purchase_card(
    body: CardPurchaseRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    store = db.get(Store, body.store_id)
    if not store or store.status != 1:
        raise HTTPException(status_code=404, detail="门店不存在")

    pkg, rule = _resolve_purchase_target(db, body.store_id, body.package_id, body.bill_type)

    try:
        assert_store_allows_pay_type(store, body.pay_type.value)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if pkg is not None:
        amount = Decimal(str(pkg.price))
        order_bill_type = CARD_TYPE_TO_BILL.get(pkg.card_type, BillType.custom)
        label = pkg.name
        order_package_id = pkg.id
        order_pricing_rule_id = None
    else:
        assert rule is not None
        amount = Decimal(str(rule.price))
        order_bill_type = rule.bill_type
        label = BILL_TYPE_LABELS.get(rule.bill_type, rule.bill_type.value)
        order_package_id = None
        order_pricing_rule_id = rule.id

    order_no = f"CRD{datetime.now().strftime('%Y%m%d%H%M%S')}{user.id}{uuid.uuid4().hex[:4].upper()}"
    order = CardPurchaseOrder(
        order_no=order_no,
        user_id=user.id,
        store_id=body.store_id,
        bill_type=order_bill_type,
        package_id=order_package_id,
        package_name=label,
        pricing_rule_id=order_pricing_rule_id,
        amount=amount,
        pay_type=body.pay_type,
        pay_status=0,
    )
    db.add(order)
    db.flush()

    description = f"{settings.brand_name}{label}-{store.name}"

    if body.pay_type == PayType.balance:
        if user.balance < amount:
            raise HTTPException(status_code=400, detail="余额不足")
        try:
            add_wallet_log(db, user, "consume", amount, f"购买{label}", order_no)
        except ValueError:
            raise HTTPException(status_code=400, detail="余额不足")
        card = fulfill_card_purchase(db, order)
        db.commit()
        return ResponseModel(
            message="购买成功",
            data={
                "order_no": order_no,
                "pay_type": PayType.balance.value,
                "label": label,
                **_card_purchase_result_fields(card),
            },
        )

    if body.pay_type != PayType.wechat:
        raise HTTPException(status_code=400, detail="暂不支持该支付方式")

    try:
        pay_account = resolve_pay_account(db, store)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e)) from e
    order.pay_mchid = pay_account.mchid
    # 先提交再请求微信：等微信时不能占着数据库写锁
    db.commit()

    try:
        pay_params = WechatPayService.create_jsapi_order(
            order_no,
            amount,
            user.openid,
            description,
            attach=f"card_purchase={order.id}",
            pay_account=pay_account,
        )
    except Exception as e:
        logger.exception("card wechat pay create_jsapi_order failed order_no=%s", order_no)
        db.delete(order)
        db.commit()
        raise HTTPException(status_code=502, detail="微信支付下单失败，请稍后重试或联系店长") from e

    # 前端不需要 mchid
    client_pay = {k: v for k, v in pay_params.items() if k != "mchid"}
    return ResponseModel(
        data={
            "order_no": order_no,
            "amount": float(amount),
            "pay_type": PayType.wechat.value,
            "wechat_pay": client_pay,
            "label": label,
            "card_type": order_bill_type.value,
            "hours": int(pkg.quota_value) if pkg and pkg.card_type == CardType.hourly else None,
            "allow_multi_use": bool(pkg.allow_multi_use) if pkg and pkg.card_type == CardType.hourly else None,
        }
    )


@router.post("/purchase/{order_no}/mock", response_model=ResponseModel)
def mock_purchase_card(
    order_no: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    block_mock_in_production()
    order = db.scalar(
        select(CardPurchaseOrder).where(
            CardPurchaseOrder.order_no == order_no,
            CardPurchaseOrder.user_id == user.id,
        )
    )
    if not order:
        raise HTTPException(status_code=404, detail="订单不存在")
    if order.pay_status == 1:
        card = db.get(PeriodCard, order.period_card_id)
        return ResponseModel(
            message="已购买",
            data={
                "card_id": order.period_card_id,
                "card_name": card.card_name if card else order.package_name,
                **_card_purchase_result_fields(card),
            },
        )
    card = fulfill_card_purchase(db, order)
    db.commit()
    return ResponseModel(
        message="购买成功",
        data=_card_purchase_result_fields(card),
    )


@router.post("/purchase/{order_no}/confirm-pay", response_model=ResponseModel)
def confirm_purchase_card(
    order_no: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """微信支付客户端成功后主动确认发卡（回调延迟/失败时兜底）。"""
    order = db.scalar(
        select(CardPurchaseOrder).where(
            CardPurchaseOrder.order_no == order_no,
            CardPurchaseOrder.user_id == user.id,
        )
    )
    if not order:
        raise HTTPException(status_code=404, detail="订单不存在")
    if order.pay_status == 1 and order.period_card_id:
        card = db.get(PeriodCard, order.period_card_id)
        return ResponseModel(
            message="已购买",
            data={
                "order_no": order.order_no,
                "card_id": order.period_card_id,
                "card_name": card.card_name if card else order.package_name,
                **_card_purchase_result_fields(card),
            },
        )

    pay_acc = resolve_account_for_mchid(db, order.pay_mchid)
    try:
        query = WechatPayService.query_order(order.order_no, pay_account=pay_acc)
    except Exception as e:
        logger.warning("card wechat pay query_order failed order_no=%s: %s", order.order_no, e)
        raise HTTPException(status_code=502, detail="查询支付结果失败，请稍后重试") from e
    if not query or query.get("trade_state") != "SUCCESS":
        raise HTTPException(status_code=400, detail="支付尚未到账，请稍后再试")

    paid_fen = query.get("amount_total")
    if paid_fen is not None:
        expected = int((order.amount * 100).quantize(Decimal("1")))
        if int(paid_fen) != expected:
            raise HTTPException(status_code=400, detail="支付金额异常，请联系店长")

    card = fulfill_card_purchase(db, order, success_time=query.get("success_time"))
    db.commit()
    return ResponseModel(
        message="购买成功",
        data={
            "order_no": order.order_no,
            **_card_purchase_result_fields(card),
        },
    )
