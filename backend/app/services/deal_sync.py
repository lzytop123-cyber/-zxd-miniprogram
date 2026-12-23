"""从云飞同步门店在售团购。新团购进入「待确认」，由店长确认发什么卡之后才能兑换。

云飞只提供团购名称、价格和售卖状态，没有卡能用几天，所以权益必须由店长确认。
云老板和抖音官方没有团购列表接口，这类团购在第一次有人兑换时进入「待确认」。
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.redis_client import RedisLock
from app.db.session import SessionLocal
from app.models import PendingDealMapping, Store, WaitingRedemption
from app.services.deal_mapping_service import (
    adopt_group_mapping,
    configured_mapping,
    mark_pending_resolved,
    pending_store_filter,
    record_pending_deal,
)
from app.services.exchange_setting import infer_store_from_deal_name
from app.services.waiting_redemption import PENDING_LOCK
from app.services.yunfei import YunfeiService, yunfei_configured

logger = logging.getLogger(__name__)

PLATFORM_LABELS = {1: "美团", 2: "抖音"}


def sync_platforms(store: Store) -> list[int]:
    """能从云飞同步的平台。美团填了云飞门店 ID 就能同步（切换通道前要先确认好团购）；
    抖音只有通道设为云飞时才同步。"""
    if not (store.yunfei_shop_id or "").strip():
        return []
    return [1, 2] if (store.douyin_coupon_provider or "") == "yunfei" else [1]


def sync_store_deals(db: Session, store_id: int, platform: int, yunfei_shop_id: str) -> dict:
    """同步一家店一个平台的团购（含还没开售的）并提交事务。读取失败时抛出 ValueError，不改动任何数据。"""
    if not yunfei_configured():
        raise ValueError("服务器还没有配置云飞的 App ID 和密钥")
    label = PLATFORM_LABELS[platform]
    # 请求云飞期间不占用数据库连接
    db.commit()
    try:
        yunfei_name, deals = asyncio.run(YunfeiService.list_deals(yunfei_shop_id, platform))
    except ValueError as exc:
        # JSON 解析错误也是 ValueError，说明云飞返回的不是正常结果
        if type(exc) is not ValueError:
            raise ValueError(f"云飞返回异常，{label}团购没有同步，请稍后再试") from exc
        raise
    except Exception as exc:
        raise ValueError(f"连接云飞失败，{label}团购没有同步，请稍后再试") from exc
    if not deals:
        raise ValueError(f"云飞还没有返回这家店的{label}团购，请过几分钟再同步")

    added = on_sale = 0
    with RedisLock(PENDING_LOCK, expire=60, wait=10):
        # 结束等锁前的读快照
        db.commit()
        open_stores = list(db.scalars(select(Store).where(Store.status == 1)).all())
        pending = {
            row.deal_id: row
            for row in db.scalars(
                select(PendingDealMapping).where(
                    PendingDealMapping.platform == platform,
                    PendingDealMapping.status == "pending",
                    pending_store_filter(store_id),
                )
            ).all()
        }
        waiting = set(
            db.scalars(
                select(WaitingRedemption.deal_id).where(
                    WaitingRedemption.status == "waiting",
                    WaitingRedemption.platform == platform,
                    WaitingRedemption.store_id == store_id,
                )
            ).all()
        )
        packages = Counter(deal["group_id"] for deal in deals)
        for deal in deals:
            deal_id = deal["deal_id"]
            configured = configured_mapping(db, platform=platform, deal_id=deal_id, store_id=store_id)
            if configured is None and packages[deal["group_id"]] == 1:
                configured = adopt_group_mapping(
                    db,
                    platform=platform,
                    store_id=store_id,
                    deal_id=deal_id,
                    group_id=deal["group_id"],
                    title=deal["title"],
                )
            if configured:
                if deal_id in pending:
                    mark_pending_resolved(db, platform=platform, deal_id=deal_id, store_id=store_id)
                on_sale += deal["on_sale"]
                continue
            named_store = infer_store_from_deal_name(open_stores, deal["title"])
            for_other_store = named_store is not None and named_store.id != store_id
            if not deal["on_sale"] or deal["is_voucher"] or for_other_store:
                if deal_id in pending and deal_id not in waiting:
                    pending[deal_id].status = "expired"
                continue
            on_sale += 1
            row = record_pending_deal(
                db,
                deal_id=deal_id,
                deal_name=deal["title"],
                platform=platform,
                store_id=store_id,
                group_id=deal["group_id"],
                price=deal["price"],
            )
            if row is not None and deal_id not in pending:
                added += 1
        db.commit()
    left = db.scalar(
        select(func.count()).where(
            PendingDealMapping.platform == platform,
            PendingDealMapping.status == "pending",
            pending_store_filter(store_id),
        )
    )
    return {
        "store_id": store_id,
        "platform": platform,
        "yunfei_store_name": yunfei_name,
        "on_sale": on_sale,
        "added": added,
        "pending": left or 0,
    }


def sync_all_deals() -> None:
    """定时任务：同步所有营业门店。单店失败只记日志，不影响其他店。"""
    if not yunfei_configured():
        return
    db = SessionLocal()
    try:
        jobs = [
            (store.id, platform, store.yunfei_shop_id.strip())
            for store in db.scalars(select(Store).where(Store.status == 1).order_by(Store.id)).all()
            for platform in sync_platforms(store)
        ]
        for store_id, platform, shop_id in jobs:
            try:
                result = sync_store_deals(db, store_id, platform, shop_id)
                if result["added"]:
                    logger.info("deal sync: %s", result)
            except ValueError as exc:
                logger.warning("deal sync failed store=%s platform=%s: %s", store_id, platform, exc)
            except Exception:
                db.rollback()
                logger.exception("deal sync failed store=%s platform=%s", store_id, platform)
    finally:
        db.close()
