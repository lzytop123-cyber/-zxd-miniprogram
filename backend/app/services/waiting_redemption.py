"""等店长确认的券：记录下来，店长确认团购权益后自动核销并发卡。"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.redis_client import RedisLock
from app.db.session import SessionLocal
from app.models import CardSource, MeituanOrder, MeituanOrderStatus, User, WaitingRedemption
from app.services.deal_mapping_service import configured_mapping, record_pending_deal

logger = logging.getLogger(__name__)

WAIT_DAYS = 7
MAX_ATTEMPTS = 3
# 登记待确认团购时使用，避免同时兑换和同步写出重复的待确认项
PENDING_LOCK = "pending_deals"
# 平台暂时答复不了，下一轮再试，不计入失败次数
_TEMPORARY = re.compile(r"超时|繁忙|稍后|网络|timeout", re.I)


def waiting_for_code(db: Session, platform: int, code: str) -> WaitingRedemption | None:
    return db.scalar(
        select(WaitingRedemption).where(
            WaitingRedemption.status == "waiting",
            WaitingRedemption.platform == platform,
            WaitingRedemption.coupon_code == code,
        )
    )


def wait_for_confirmation(
    db: Session,
    *,
    user_id: int,
    store_id: int,
    platform: int,
    code: str,
    deal_id: str,
    deal_name: str,
    group_id: str | None,
    ticket_data: dict | None,
) -> bool:
    """登记待确认团购和等待中的券并提交事务；券已由别人提交时返回 False。"""
    with RedisLock(PENDING_LOCK, expire=30, wait=5):
        # 结束等锁前的读快照
        db.commit()
        row = waiting_for_code(db, platform, code)
        if row and row.user_id != user_id:
            return False
        if row is None:
            row = WaitingRedemption(user_id=user_id, platform=platform, coupon_code=code)
            db.add(row)
        row.store_id = store_id
        row.deal_id = deal_id
        row.deal_name = (deal_name or "")[:200] or None
        record_pending_deal(
            db,
            deal_id=deal_id,
            deal_name=deal_name,
            platform=platform,
            store_id=store_id,
            group_id=group_id,
            coupon_code=code,
            ticket_data=ticket_data,
        )
        db.commit()
    return True


def finish_waiting(db: Session, platform: int, code: str) -> None:
    """券已兑换成功，不提交事务。"""
    row = waiting_for_code(db, platform, code)
    if row:
        row.status = "done"
        row.message = None


def decline_waiting(db: Session, *, platform: int, deal_id: str, store_id: int | None) -> int:
    """店长忽略了这个团购：告诉等待中的顾客不会自动兑换，不提交事务。已被平台扣券的继续等。"""
    unconfirmed = select(MeituanOrder.coupon_code).where(
        MeituanOrder.status == MeituanOrderStatus.pending
    )
    query = select(WaitingRedemption).where(
        WaitingRedemption.status == "waiting",
        WaitingRedemption.platform == platform,
        WaitingRedemption.deal_id == deal_id,
        WaitingRedemption.coupon_code.not_in(unconfirmed),
    )
    if store_id is not None:
        query = query.where(WaitingRedemption.store_id == store_id)
    rows = db.scalars(query).all()
    for row in rows:
        row.status = "failed"
        row.message = "门店暂不支持兑换这个团购，券没有核销，请联系店长"
    return len(rows)


def user_waiting_items(db: Session, user_id: int) -> list[dict]:
    """给小程序兑换记录用：等待中的，以及最近 30 天自动兑换没成功的。"""
    rows = db.scalars(
        select(WaitingRedemption)
        .where(
            WaitingRedemption.user_id == user_id,
            WaitingRedemption.status.in_(["waiting", "failed", "expired"]),
            WaitingRedemption.updated_at >= datetime.now() - timedelta(days=30),
        )
        .order_by(WaitingRedemption.id.desc())
    ).all()
    redeemed = set(
        db.scalars(
            select(MeituanOrder.coupon_code).where(
                MeituanOrder.coupon_code.in_([r.coupon_code for r in rows]),
                MeituanOrder.status == MeituanOrderStatus.verified,
            )
        ).all()
    ) if rows else set()
    seen: set[str] = set()
    items = []
    for row in rows:
        # 失败后重新提交过的，只显示最新一条
        if row.coupon_code in redeemed or row.coupon_code in seen:
            continue
        seen.add(row.coupon_code)
        items.append(
            {
                "id": f"waiting-{row.id}",
                "deal_name": row.deal_name,
                "coupon_code": row.coupon_code,
                "status": row.status,
                "message": row.message,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
        )
    return items


def _redeem_one(db: Session, row_id: int) -> bool:
    # 路由模块会引用本模块，放在函数里避免循环引用
    from app.api.routes.exchange import ExchangeRequest, _exchange

    row = db.get(WaitingRedemption, row_id, populate_existing=True)
    if row is None or row.status != "waiting":
        return False
    # 平台已扣券、结果还没核对完的券必须补发，不能过期或放弃
    must_finish = db.scalar(
        select(MeituanOrder.id).where(
            MeituanOrder.coupon_code == row.coupon_code,
            MeituanOrder.status == MeituanOrderStatus.pending,
        )
    )
    if not configured_mapping(db, platform=row.platform, deal_id=row.deal_id, store_id=row.store_id):
        if not must_finish and row.created_at < datetime.now() - timedelta(days=WAIT_DAYS):
            row.status = "expired"
            row.message = f"店长 {WAIT_DAYS} 天内没有确认，券没有核销，可以重新提交"
            db.commit()
        return False
    user = db.get(User, row.user_id)
    source = CardSource.douyin if row.platform == 2 else CardSource.meituan
    request = ExchangeRequest(code=row.coupon_code, store_id=row.store_id)
    platform = row.platform
    try:
        asyncio.run(_exchange(request, user, db, platform=platform, source=source))
        return True
    except HTTPException as exc:
        db.rollback()
        message = str(exc.detail)
        # 409 是同一用户正在兑换别的券，503 是平台没有返回结果
        if exc.status_code in (409, 503) or must_finish or _TEMPORARY.search(message):
            return False
    except Exception:
        db.rollback()
        logger.exception("waiting redemption failed id=%s", row_id)
        return False
    row = db.get(WaitingRedemption, row_id, populate_existing=True)
    if row.status == "waiting":
        row.attempts = (row.attempts or 0) + 1
        row.message = message[:500]
        if row.attempts >= MAX_ATTEMPTS:
            row.status = "failed"
        db.commit()
    return False


def redeem_waiting(platform: int | None = None, deal_id: str | None = None) -> int:
    """兑换已经确认好权益的等待中的券，返回成功张数。店长确认后立即执行，定时任务每 5 分钟补一次。"""
    db = SessionLocal()
    try:
        query = select(WaitingRedemption.id).where(WaitingRedemption.status == "waiting")
        if deal_id is not None:
            query = query.where(
                WaitingRedemption.platform == platform, WaitingRedemption.deal_id == deal_id
            )
        ids = db.scalars(query.order_by(WaitingRedemption.id)).all()
        done = 0
        for row_id in ids:
            db.commit()
            try:
                done += _redeem_one(db, row_id)
            except Exception:
                db.rollback()
                logger.exception("waiting redemption failed id=%s", row_id)
        if done:
            logger.info("waiting redemption: %s redeemed", done)
        return done
    finally:
        db.close()
