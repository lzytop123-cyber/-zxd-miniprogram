import json
import logging
import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.redis_client import RedisLock
from app.core.worker_route import in_worker
from app.db.session import get_db
from app.models import (
    CardSource,
    MeituanDealMapping,
    MeituanOrder,
    MeituanOrderStatus,
    PeriodCard,
    Store,
    User,
)
from app.schemas.common import ResponseModel
from app.services.card_service import card_validity_api_fields, get_mapping_by_deal_id, issue_period_card
from app.services.coupon_price import extract_deal_price
from app.services.deal_mapping_service import (
    guess_limit_per_user_from_name,
    guess_reward_from_name,
    mapping_limit_per_user,
    mark_pending_resolved_by_deal_id,
    record_pending_deal,
    sync_mapping_from_title,
    user_redeemed_deal_count,
)
from app.services.douyin import DouyinService, parse_douyin_voucher_expire_date, use_douyin_official
from app.services.exchange_setting import (
    infer_store_from_deal_name,
    resolve_exchange_store_id,
    store_short_name,
)
from app.services.yunfei import YunfeiService
from app.services.yunlaoban import YunlaobanService, parse_voucher_expire_date

router = APIRouter(prefix="/exchange", tags=["兑换"])
logger = logging.getLogger(__name__)

# 覆盖一次兑换里最多 4 次平台请求的超时时间
EXCHANGE_LOCK_EXPIRE = 120
# 平台表示这张券已经用掉
_ALREADY_USED = re.compile(r"已(?:经)?(?:被)?(?:核销|使用|验证|验券|消费|兑换)|重复核销")
# 平台虽然返回了失败，但说明不了券到底有没有核销
_UNCLEAR = re.compile(r"超时|繁忙|稍后|timeout", re.I)
CONSUME_UNCONFIRMED = "团购平台没有及时返回结果，暂时无法确认是否核销成功。请过几分钟用同一个券码再兑换一次，系统会自动核对并补发"


def _store_coupon_channel(store: Store) -> str:
    """门店核销通道：yunfei | yunlaoban（默认）。"""
    raw = (getattr(store, "coupon_provider", None) or "").strip().lower()
    if raw in ("yunfei", "yunlaoban"):
        return raw
    return "yunlaoban"


async def _prepare(
    platform: int,
    code: str,
    shop_id: str | None = None,
    *,
    channel: str = "yunlaoban",
) -> tuple[dict, dict | None]:
    """验券准备（不核销）。返回 (统一 prepared, 抖音官方 raw 或 None)。"""
    if channel == "yunfei":
        prepared = await YunfeiService.prepare(platform, code, op_poi_id=shop_id or "")
        return prepared, None
    if platform == 2 and use_douyin_official():
        import httpx
        from app.core.config import settings

        timeout = settings.yunlaoban_timeout_sec
        async with httpx.AsyncClient(timeout=timeout) as client:
            raw = await DouyinService._prepare_with_client(client, code)
        shape = {
            "ticketInfo": raw.get("verify_token") or "",
            "ticketName": raw.get("ticketName") or "",
            "ticketData": raw.get("ticketData") or {},
        }
        return shape, raw
    prepared = await YunlaobanService.prepare(platform, code, shop_id=shop_id)
    return prepared, None


async def _consume(
    platform: int,
    code: str,
    prepared: dict,
    douyin_raw: dict | None,
    shop_id: str | None = None,
    *,
    channel: str = "yunlaoban",
) -> str:
    """正式核销。"""
    if channel == "yunfei":
        return await YunfeiService.consume(platform, code, prepared)
    if platform == 2 and use_douyin_official():
        import httpx
        from app.core.config import settings

        if not douyin_raw:
            raise ValueError("抖音验券状态丢失，请重试")
        timeout = settings.yunlaoban_timeout_sec
        async with httpx.AsyncClient(timeout=timeout) as client:
            verified = await DouyinService._verify_with_client(client, douyin_raw)
        return json.dumps(verified, ensure_ascii=False)
    return await YunlaobanService.consume(
        platform, code, prepared["ticketInfo"], shop_id=shop_id
    )


def _parse_voucher_expire(ticket_data: dict | None, platform: int):
    if platform == 2 and use_douyin_official():
        return parse_douyin_voucher_expire_date(ticket_data)
    return parse_voucher_expire_date(ticket_data)


class ExchangeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=2048)
    store_id: int | None = None


@in_worker(router.post("/meituan/{code}", response_model=ResponseModel))
async def exchange_meituan(
    code: str = Path(..., min_length=6, max_length=32, description="团购券码"),
    store_id: int | None = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return await _exchange(
        ExchangeRequest(code=code, store_id=store_id), user, db, platform=1, source=CardSource.meituan
    )


@in_worker(router.post("/douyin/{code}", response_model=ResponseModel))
async def exchange_douyin(
    code: str = Path(..., min_length=6, max_length=2048, description="团购券码或抖音扫码链接"),
    store_id: int | None = Query(None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return await _exchange(
        ExchangeRequest(code=code, store_id=store_id), user, db, platform=2, source=CardSource.douyin
    )


@in_worker(router.post("/douyin", response_model=ResponseModel))
async def exchange_douyin_body(
    body: ExchangeRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """抖音扫码链接较长，推荐走 JSON body。"""
    return await _exchange(body, user, db, platform=2, source=CardSource.douyin)


def _consume_rejected(exc: Exception) -> bool:
    """平台明确答复没有核销。超时、断线、返回非 JSON 时券可能已经用掉，不能当作失败。"""
    # 各渠道用 ValueError 传递平台的失败说明；JSON 解析错误是它的子类，要排除
    return type(exc) is ValueError and not _UNCLEAR.search(str(exc))


async def _confirm_consumed(platform: int, code: str, shop_id: str | None, channel: str) -> str | None:
    """核销请求没有得到答复时再查一次券：平台说已用掉，就是刚才那次核销成功了。"""
    try:
        await _prepare(platform, code, shop_id=shop_id, channel=channel)
    except ValueError as e:
        if _ALREADY_USED.search(str(e)):
            return f"核销结果未返回，查询确认：{e}"
    except Exception:
        logger.exception("exchange recheck failed code=%s", code)
    return None


async def _exchange(
    body: ExchangeRequest,
    user: User,
    db: Session,
    platform: int,
    source: CardSource,
):
    # 同一用户的兑换逐个处理：连点不会重复提交，每人限兑的次数也不会被同时兑换绕过
    with RedisLock(f"exchange_user:{user.id}", expire=EXCHANGE_LOCK_EXPIRE) as lock:
        if not lock.acquired:
            raise HTTPException(status_code=409, detail="上一张券正在兑换中，请稍后重试")
        # 结束加锁前的读快照
        db.commit()
        return await _exchange_locked(body, user, db, platform, source)


async def _exchange_locked(
    body: ExchangeRequest,
    user: User,
    db: Session,
    platform: int,
    source: CardSource,
):
    code = body.code.strip()
    store_id = resolve_exchange_store_id(db, body.store_id)
    store = db.get(Store, store_id)
    if not store or store.status != 1:
        raise HTTPException(status_code=404, detail="门店不存在或已停业")
    channel = _store_coupon_channel(store)
    # 云老板：本店 meituan_shop_id 优先，否则全局默认；云飞：meituan_shop_id = opPoiId（必填）
    shop_id = (store.meituan_shop_id or "").strip() or None
    if channel == "yunfei" and not shop_id:
        raise HTTPException(status_code=400, detail="该门店未配置云飞门店 ID（opPoiId），请联系店长")
    order = db.scalar(select(MeituanOrder).where(MeituanOrder.coupon_code == code))
    if order and order.status != MeituanOrderStatus.pending:
        raise HTTPException(status_code=400, detail="该券码已兑换")
    if order and order.user_id != user.id:
        raise HTTPException(status_code=409, detail="该券码正在兑换中，请稍后重试")
    # 上次已向平台提交核销但没拿到结果时，当时的验券数据保存在这里
    saved = order.meituan_raw if order and isinstance(order.meituan_raw, dict) else None
    if saved and saved.get("store_id") not in (None, store_id):
        raise HTTPException(status_code=409, detail="该券上次在另一家门店兑换且结果未确认，请切换到原门店重试")

    # 1) 仅 prepare，拿到 deal 信息后再决定是否正式核销（避免限兑用户把券核废）
    consume_result = None
    # 请求平台期间不占用数据库连接
    db.commit()
    try:
        prepared, douyin_raw = await _prepare(
            platform, code, shop_id=shop_id, channel=channel
        )
    except ValueError as e:
        if not (saved and _ALREADY_USED.search(str(e))):
            raise HTTPException(status_code=400, detail=str(e))
        # 上次提交的核销其实已经成功，按当时的验券数据补发
        prepared, douyin_raw = saved["prepared"], saved.get("douyin_raw")
        consume_result = f"核销结果未返回，查询确认：{e}"
        logger.warning("exchange recovered code=%s: %s", code, e)

    def reject(detail: str):
        """本次不核销：清掉占位后返回原因。"""
        if order:
            db.delete(order)
        db.commit()
        raise HTTPException(status_code=400, detail=detail)

    deal_id = str((prepared.get("ticketData") or {}).get("dealId", ""))
    ticket_name = prepared.get("ticketName") or (prepared.get("ticketData") or {}).get("dealTitle", "")
    open_stores = list(db.scalars(select(Store).where(Store.status == 1).order_by(Store.id)).all())
    named_store = infer_store_from_deal_name(open_stores, ticket_name)
    # 补发的券在提交核销前已通过下面的门店和限兑检查，平台已扣券，不能再拒绝
    recovered = consume_result is not None
    if named_store and named_store.id != store_id and not recovered:
        reject(f"该团购券仅适用于{store_short_name(named_store.name)}，请切换到该门店后再兑换")
    mapping = get_mapping_by_deal_id(
        db, deal_id, store_id=store_id, platform=platform
    )
    if named_store and mapping and mapping.store_id != named_store.id:
        mapping.store_id = named_store.id
        db.flush()
    elif mapping and mapping.store_id and mapping.store_id != store_id and not recovered:
        reject("该团购券不适用于当前门店，请切换到对应门店兑换")
    if not mapping:
        reward_type, reward_value = guess_reward_from_name(ticket_name)
        if named_store:
            auto_store_id = named_store.id
        elif platform == 1 or channel == "yunfei":
            # 美团（云老板/云飞）及云飞渠道在上游已按门店 shopId/opPoiId 验券，标题未点名门店时不锁死单店
            auto_store_id = None
        else:
            auto_store_id = store_id
        mapping = MeituanDealMapping(
            store_id=auto_store_id,
            deal_id=deal_id,
            deal_name=ticket_name,
            reward_type=reward_type,
            reward_value=reward_value,
            platform=platform,
            is_active=1,
            limit_per_user=guess_limit_per_user_from_name(ticket_name),
        )
        db.add(mapping)
        record_pending_deal(
            db,
            deal_id=deal_id,
            deal_name=ticket_name,
            platform=platform,
            coupon_code=code,
            ticket_data=prepared.get("ticketData"),
        )
        mark_pending_resolved_by_deal_id(db, deal_id)
        db.flush()
        db.refresh(mapping)
    else:
        if sync_mapping_from_title(mapping, ticket_name):
            db.flush()
        if not getattr(mapping, "limit_per_user", 0) and guess_limit_per_user_from_name(
            ticket_name or mapping.deal_name or ""
        ):
            # 存量映射补标限兑
            mapping.limit_per_user = 1
            db.flush()

    limit_n = mapping_limit_per_user(mapping, ticket_name or mapping.deal_name or "")
    if limit_n > 0 and deal_id and not recovered:
        redeemed = user_redeemed_deal_count(db, user.id, deal_id)
        if redeemed >= limit_n:
            reject("该优惠每人限兑 1 次，您已兑换过。换手机号购买的券也无法重复兑换到同一微信账号。")

    # 2) 正式核销（须与 prepare 使用同一通道/门店）
    if not recovered:
        if order is None:
            order = MeituanOrder(user_id=user.id, coupon_code=code)
            db.add(order)
        # 核销前先落库：coupon_code 唯一索引挡住别人同时兑换；平台扣了券却没返回时也留有记录
        order.store_id = store_id
        order.meituan_deal_id = deal_id
        order.deal_name = ticket_name or mapping.deal_name
        order.status = MeituanOrderStatus.pending
        order.meituan_raw = {"store_id": store_id, "prepared": prepared, "douyin_raw": douyin_raw}
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=409, detail="该券码正在兑换中，请稍后重试")
        try:
            consume_result = await _consume(
                platform, code, prepared, douyin_raw, shop_id=shop_id, channel=channel
            )
        except Exception as e:
            if _consume_rejected(e):
                reject(str(e))
            logger.exception("exchange consume unconfirmed code=%s", code)
            consume_result = await _confirm_consumed(platform, code, shop_id, channel)
            if consume_result is None:
                raise HTTPException(status_code=503, detail=CONSUME_UNCONFIRMED) from e

    ticket_data = prepared.get("ticketData") or {}
    voucher_expire = _parse_voucher_expire(ticket_data, platform)

    card = issue_period_card(
        db,
        user.id,
        mapping,
        source=source,
        receipt=code,
        store_id=store_id,
    )

    order.meituan_deal_id = deal_id
    order.deal_name = prepared.get("ticketName") or mapping.deal_name
    order.deal_type = mapping.reward_type.value
    order.store_id = store_id or mapping.store_id
    order.status = MeituanOrderStatus.verified
    order.verified_at = datetime.now()
    order.deal_price = extract_deal_price(
        ticket_data=ticket_data,
        prepared=prepared,
        douyin_raw=douyin_raw,
        consume_result=consume_result,
    )
    if order.deal_price is None and douyin_raw and douyin_raw.get("deal_price") is not None:
        from decimal import Decimal

        try:
            order.deal_price = Decimal(str(douyin_raw["deal_price"]))
        except Exception:
            pass
    if order.deal_price is None and prepared.get("payAmount") is not None:
        from decimal import Decimal

        try:
            order.deal_price = Decimal(str(prepared["payAmount"]))
        except Exception:
            pass
    channel_label = (
        "yunfei" if channel == "yunfei" else ("douyin_official" if douyin_raw else "yunlaoban")
    )
    raw_payload: dict = {
        "receipt_channel": source.value,
        "result": consume_result,
        "ticketData": ticket_data,
        "voucherExpireDate": str(voucher_expire) if voucher_expire else None,
        "payAmount": prepared.get("payAmount"),
        "deal_price": float(order.deal_price) if order.deal_price is not None else None,
        "platform": channel_label,
    }
    if prepared.get("_yunfei_prepare"):
        raw_payload["raw_prepare"] = prepared.get("_yunfei_prepare")
    if douyin_raw:
        raw_payload["raw_prepare"] = douyin_raw.get("raw_prepare") or douyin_raw
        if douyin_raw.get("encrypted_code"):
            raw_payload["encrypted_code"] = douyin_raw.get("encrypted_code")
    order.meituan_raw = raw_payload
    db.commit()
    db.refresh(card)

    validity = card_validity_api_fields(card)

    return ResponseModel(
        message=f"已成功兑换 {mapping.deal_name}",
        data={
            "card_id": card.id,
            "card_name": card.card_name,
            "card_type": card.card_type.value,
            "source": source.value,
            "start_date": str(card.start_date) if card.start_date else None,
            "end_date": str(card.end_date) if card.end_date else None,
            **validity,
            "voucher_expire_date": str(voucher_expire) if voucher_expire else None,
            "remaining_hours": float(card.remaining_hours) if card.remaining_hours else None,
            "total_hours": float(card.total_hours) if card.total_hours else None,
            "remaining_sessions": card.remaining_sessions,
        },
    )


@router.get("/records", response_model=ResponseModel)
def exchange_records(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(MeituanOrder)
        .where(MeituanOrder.user_id == user.id)
        .order_by(MeituanOrder.created_at.desc())
        .limit(30)
    ).all()
    items = []
    for r in rows:
        card = db.scalar(
            select(PeriodCard).where(
                PeriodCard.user_id == user.id,
                PeriodCard.meituan_receipt == r.coupon_code,
            )
        )
        validity = card_validity_api_fields(card) if card else {}
        voucher_expire = None
        if r.meituan_raw and isinstance(r.meituan_raw, dict):
            voucher_expire = r.meituan_raw.get("voucherExpireDate")
            if not voucher_expire and r.meituan_raw.get("ticketData"):
                vd = parse_voucher_expire_date(r.meituan_raw["ticketData"])
                voucher_expire = str(vd) if vd else None
        items.append(
            {
                "id": r.id,
                "deal_name": r.deal_name,
                "coupon_code": r.coupon_code,
                "status": r.status.value,
                "verified_at": r.verified_at.isoformat() if r.verified_at else None,
                "card_id": card.id if card else None,
                "start_date": str(card.start_date) if card and card.start_date else None,
                "end_date": str(card.end_date) if card and card.end_date else None,
                **validity,
                "voucher_expire_date": voucher_expire,
            }
        )
    return ResponseModel(data=items)
