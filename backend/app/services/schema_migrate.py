"""轻量数据库结构升级（无需手工 SQL）。"""

from __future__ import annotations

import json
import logging

from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from app.db.session import engine

logger = logging.getLogger(__name__)

MIGRATION_STATEMENTS = [
    "ALTER TABLE coupons ADD COLUMN reserved_order_no VARCHAR(32)",
    "ALTER TABLE reservations ADD COLUMN paid_at DATETIME",
    "ALTER TABLE card_purchase_orders ADD COLUMN paid_at DATETIME",
    "ALTER TABLE users ADD COLUMN invite_code VARCHAR(20)",
    "ALTER TABLE users ADD COLUMN invited_by INTEGER",
    "ALTER TABLE users ADD COLUMN study_goal VARCHAR(20)",
    "ALTER TABLE users ADD COLUMN market_banned INTEGER DEFAULT 0",
    "ALTER TABLE users ADD COLUMN market_ban_reason VARCHAR(200)",
    "ALTER TABLE users ADD COLUMN market_ban_until DATETIME",
    "ALTER TABLE users ADD COLUMN market_violation_count INTEGER DEFAULT 0",
    "ALTER TABLE users ADD COLUMN market_wechat_id VARCHAR(64)",
    "ALTER TABLE users ADD COLUMN preferred_store_id INTEGER",
    "ALTER TABLE home_banners ADD COLUMN layout_type VARCHAR(20) DEFAULT 'text'",
    "ALTER TABLE home_banners ADD COLUMN image_url VARCHAR(500)",
    "ALTER TABLE home_banners ADD COLUMN link_path VARCHAR(200)",
    "ALTER TABLE home_carousel_settings ADD COLUMN hero_height INTEGER DEFAULT 520",
    "ALTER TABLE home_carousel_settings ADD COLUMN hero_mode VARCHAR(20) DEFAULT 'fullscreen'",
    "ALTER TABLE home_carousel_settings ADD COLUMN share_title VARCHAR(100)",
    "ALTER TABLE home_carousel_settings ADD COLUMN share_image_url VARCHAR(500)",
    "ALTER TABLE period_cards ADD COLUMN total_hours NUMERIC(5, 1)",
    "ALTER TABLE meituan_deal_mapping ADD COLUMN platform INTEGER DEFAULT 1",
    "ALTER TABLE reservations ADD COLUMN refund_remark VARCHAR(200)",
    "ALTER TABLE reservations ADD COLUMN refunded_at DATETIME",
    "ALTER TABLE reservations ADD COLUMN period_card_id INTEGER",
    "ALTER TABLE reservations ADD COLUMN coupon_id INTEGER",
    "ALTER TABLE period_cards ADD COLUMN expire_reminded_at DATETIME",
    "ALTER TABLE meituan_deal_mapping ADD COLUMN limit_per_user INTEGER DEFAULT 0",
    "ALTER TABLE meituan_orders ADD COLUMN deal_price NUMERIC(10, 2)",
    "ALTER TABLE stores ADD COLUMN pay_account_id INTEGER",
    "ALTER TABLE stores ADD COLUMN benefits_isolated INTEGER DEFAULT 0",
    "ALTER TABLE reservations ADD COLUMN pay_mchid VARCHAR(32)",
    "ALTER TABLE card_purchase_orders ADD COLUMN pay_mchid VARCHAR(32)",
    "ALTER TABLE admin_users ADD COLUMN role VARCHAR(20) DEFAULT 'hq'",
    "ALTER TABLE admin_users ADD COLUMN store_id INTEGER",
    "ALTER TABLE stores ADD COLUMN seat_map_mode VARCHAR(20) DEFAULT 'legacy'",
    "ALTER TABLE admin_users ADD COLUMN permissions JSON",
    "ALTER TABLE stores ADD COLUMN coupon_provider VARCHAR(20)",
    "ALTER TABLE period_cards ADD COLUMN allow_multi_use INTEGER",
    "ALTER TABLE card_purchase_orders ADD COLUMN package_id INTEGER",
    "ALTER TABLE card_purchase_orders ADD COLUMN package_name VARCHAR(100)",
    "ALTER TABLE card_packages ADD COLUMN is_featured INTEGER DEFAULT 0",
    "ALTER TABLE stores ADD COLUMN douyin_coupon_provider VARCHAR(20)",
    "ALTER TABLE stores ADD COLUMN yunfei_shop_id VARCHAR(100)",
    "ALTER TABLE meituan_deal_mapping ADD COLUMN confirmed_at DATETIME",
    "ALTER TABLE meituan_deal_mapping ADD COLUMN previous_deal_id VARCHAR(100)",
    "ALTER TABLE pending_deal_mapping ADD COLUMN store_id INTEGER",
    "ALTER TABLE pending_deal_mapping ADD COLUMN price NUMERIC(10, 2)",
    "ALTER TABLE pending_deal_mapping ADD COLUMN suggestion_from VARCHAR(20)",
    "ALTER TABLE pending_deal_mapping ADD COLUMN previous_deal_id VARCHAR(100)",
]

# 性能索引（存量库补建；已存在时忽略）
INDEX_STATEMENTS = [
    "CREATE INDEX ix_receipts_store_received ON receipts (store_id, received_on)",
    "CREATE INDEX ix_reservations_seat_time ON reservations (seat_id, start_time, end_time)",
    "CREATE INDEX ix_reservations_user ON reservations (user_id)",
    "CREATE INDEX ix_wallet_logs_user_created ON wallet_logs (user_id, created_at)",
]

_last_result: dict | None = None


def get_last_migration_result() -> dict:
    return _last_result or {"status": "unknown", "applied": [], "backfill_hours": 0}


def run_schema_migrations(db: Session) -> dict:
    global _last_result
    applied: list[str] = []
    errors: list[str] = []

    dialect = engine.dialect.name
    inspector = inspect(engine)
    period_columns = {c["name"] for c in inspector.get_columns("period_cards")} if inspector.has_table("period_cards") else set()

    with engine.begin() as conn:
        for stmt in MIGRATION_STATEMENTS:
            col_hint = stmt.split("ADD COLUMN")[-1].strip().split()[0] if "ADD COLUMN" in stmt else stmt[:40]
            if "period_cards" in stmt and "total_hours" in stmt and "total_hours" in period_columns:
                continue
            try:
                conn.execute(text(stmt))
                applied.append(col_hint)
            except Exception as exc:
                msg = str(exc).lower()
                if "duplicate" in msg or "already exists" in msg:
                    continue
                errors.append(f"{col_hint}: {exc.__class__.__name__}")

        # 收款门店列：只加结构，不在启动时改历史归属。数据回填见
        # scripts/backfill_receipt_stores.py，由运维在确认后单独执行。
        if inspector.has_table("receipts"):
            receipt_cols = {c["name"] for c in inspector.get_columns("receipts")}
            if "store_id" not in receipt_cols:
                try:
                    conn.execute(text("ALTER TABLE receipts ADD COLUMN store_id INTEGER"))
                    applied.append("receipts.store_id")
                except Exception as exc:
                    msg = str(exc).lower()
                    if "duplicate" not in msg and "already exists" not in msg:
                        errors.append(f"receipts.store_id: {exc.__class__.__name__}")

        # duration_hours 原为 DECIMAL(5,2)，最大 999.99 小时，约 42 天以上的预约写不进 MySQL。
        # SQLite 不校验精度，也不支持 MODIFY。
        if dialect == "mysql" and inspector.has_table("reservations"):
            hours_type = next(
                (c["type"] for c in inspector.get_columns("reservations") if c["name"] == "duration_hours"), None
            )
            if hours_type is not None and (getattr(hours_type, "precision", None) or 0) < 7:
                try:
                    conn.execute(text("ALTER TABLE reservations MODIFY COLUMN duration_hours DECIMAL(7, 2) NULL"))
                    applied.append("reservations.duration_hours")
                except Exception as exc:
                    errors.append(f"reservations.duration_hours: {exc.__class__.__name__}")

        backfill_hours = 0
        if inspector.has_table("period_cards"):
            try:
                result = conn.execute(
                    text(
                        "UPDATE period_cards SET total_hours = remaining_hours "
                        "WHERE card_type = 'hourly' AND total_hours IS NULL AND remaining_hours IS NOT NULL"
                    )
                )
                backfill_hours = result.rowcount or 0
            except Exception as exc:
                errors.append(f"backfill total_hours: {exc.__class__.__name__}")

        if inspector.has_table("admin_users"):
            try:
                conn.execute(
                    text(
                        "UPDATE admin_users SET role = 'hq' "
                        "WHERE role IS NULL OR role = ''"
                    )
                )
            except Exception as exc:
                errors.append(f"backfill admin role: {exc.__class__.__name__}")
            try:
                from app.services.admin_permissions import STORE_DEFAULT_PERMISSIONS

                conn.execute(
                    text(
                        "UPDATE admin_users SET permissions = :perms "
                        "WHERE role = 'store' AND "
                        "(permissions IS NULL OR permissions = 'null')"
                    ),
                    {"perms": json.dumps(STORE_DEFAULT_PERMISSIONS)},
                )
            except Exception as exc:
                errors.append(f"backfill admin permissions: {exc.__class__.__name__}")

        if inspector.has_table("stores"):
            try:
                # 旧版美团和抖音共用一个通道，云飞门店 ID 存在 meituan_shop_id 里。
                # 拆开后已在用云飞的门店两个平台都保持走云飞；原字段不清空，便于回退到旧版。
                conn.execute(
                    text(
                        "UPDATE stores SET yunfei_shop_id = meituan_shop_id, douyin_coupon_provider = 'yunfei' "
                        "WHERE coupon_provider = 'yunfei' AND (yunfei_shop_id IS NULL OR yunfei_shop_id = '')"
                    )
                )
            except Exception as exc:
                errors.append(f"backfill yunfei_shop_id: {exc.__class__.__name__}")
            try:
                conn.execute(
                    text(
                        "UPDATE stores SET seat_map_mode = 'legacy' "
                        "WHERE seat_map_mode IS NULL OR seat_map_mode = ''"
                    )
                )
                # 非首店（理工大等分店）默认走图片座位图，首店保持固定布局
                conn.execute(
                    text(
                        "UPDATE stores SET seat_map_mode = 'image' "
                        "WHERE id != 1 AND (seat_map_mode IS NULL OR seat_map_mode = 'legacy')"
                    )
                )
            except Exception as exc:
                errors.append(f"backfill seat_map_mode: {exc.__class__.__name__}")

    created_tables: list[str] = []
    try:
        from app.models.receipts import Receipt, ReceiptRefund
        for model in (Receipt, ReceiptRefund):
            model.__table__.create(bind=engine, checkfirst=True)
            created_tables.append(model.__tablename__)

        from app.models import (
            AdminOperationLog,
            AssistantChatLog,
            AssistantUsageDaily,
            CardPackage,
            MarketCategory,
            MarketContactRequest,
            MarketFavorite,
            MarketListing,
            MarketModerationLog,
            MarketReport,
            MarketSensitiveWord,
            Notification,
            NotificationRead,
            PayAccount,
            RechargeOrder,
            WrongbookSubject,
            WrongQuestion,
            SiteBookingSetting,
            SiteContactSetting,
            SiteExchangeSetting,
            StoreCalendarDay,
            StoreSeatMap,
            SystemAnnouncement,
            WaitingRedemption,
        )

        for model in (
            CardPackage,
            PayAccount,
            StoreSeatMap,
            AdminOperationLog,
            SystemAnnouncement,
            StoreCalendarDay,
            RechargeOrder,
            SiteContactSetting,
            SiteBookingSetting,
            SiteExchangeSetting,
            MarketCategory,
            MarketListing,
            MarketFavorite,
            MarketContactRequest,
            MarketReport,
            MarketSensitiveWord,
            MarketModerationLog,
            WrongbookSubject,
            WrongQuestion,
            Notification,
            NotificationRead,
            AssistantUsageDaily,
            AssistantChatLog,
            WaitingRedemption,
        ):
            model.__table__.create(bind=engine, checkfirst=True)
            if inspector.has_table(model.__tablename__):
                created_tables.append(model.__tablename__)

        try:
            from app.services.market_seed import ensure_market_categories

            ensure_market_categories(db)
        except Exception as exc:
            errors.append(f"seed market categories: {exc.__class__.__name__}")
        try:
            from app.services.card_service import backfill_card_packages_from_pricing

            migrated_pkgs = backfill_card_packages_from_pricing(db)
            if migrated_pkgs:
                db.commit()
                applied.append(f"backfill_card_packages:{migrated_pkgs}")
        except Exception as exc:
            db.rollback()
            errors.append(f"backfill card packages: {exc.__class__.__name__}")
    except Exception as exc:
        errors.append(f"create tables: {exc.__class__.__name__}")

    # 团购券码唯一索引（防并发重复兑换）。已存在重复数据时会失败，记录后跳过。
    index_stmts = [
        "CREATE UNIQUE INDEX uq_meituan_orders_coupon_code ON meituan_orders (coupon_code)",
        *INDEX_STATEMENTS,
    ]
    for stmt in index_stmts:
        idx_name = stmt.split("INDEX")[1].strip().split()[0]
        try:
            with engine.begin() as conn:
                conn.execute(text(stmt))
            applied.append(idx_name)
        except Exception as exc:
            msg = str(exc).lower()
            if not ("duplicate" in msg or "already exists" in msg or "exists" in msg):
                errors.append(f"{idx_name}: {exc.__class__.__name__}")

    seat_backfill = 0
    try:
        from app.models import Seat, Store
        from app.services.seat_setup import ensure_store_seats

        if inspector.has_table("stores") and inspector.has_table("seats"):
            for store in db.scalars(select(Store)).all():
                if getattr(store, "seat_map_mode", "legacy") != "legacy":
                    continue
                has_seat_28 = db.scalar(
                    select(Seat.id).where(
                        Seat.store_id == store.id,
                        Seat.seat_code == "28",
                        Seat.is_buffer == 0,
                    )
                )
                if has_seat_28 is None:
                    seat_backfill += ensure_store_seats(db, store)
            if seat_backfill:
                db.commit()
    except Exception as exc:
        db.rollback()
        errors.append(f"backfill seats: {exc.__class__.__name__}")

    # 核销时间曾用本地 now 写入，后台按 UTC+8 展示会多出约 8 小时；纠偏与 created_at 差约 8h 的旧数据。
    # 只处理 2026-09-20 以前的记录：之后写入的时间是对的，隔了约 8 小时才核销成功的券不能被改早。
    verified_tz_fix = 0
    try:
        if inspector.has_table("meituan_orders"):
            if dialect == "sqlite":
                result = db.execute(
                    text(
                        "UPDATE meituan_orders "
                        "SET verified_at = datetime(verified_at, '-8 hours') "
                        "WHERE verified_at IS NOT NULL AND created_at < '2026-09-20' "
                        "AND (strftime('%s', verified_at) - strftime('%s', created_at)) "
                        "BETWEEN 25200 AND 32400"
                    )
                )
            else:
                result = db.execute(
                    text(
                        "UPDATE meituan_orders "
                        "SET verified_at = DATE_SUB(verified_at, INTERVAL 8 HOUR) "
                        "WHERE verified_at IS NOT NULL AND created_at < '2026-09-20' "
                        "AND TIMESTAMPDIFF(SECOND, created_at, verified_at) "
                        "BETWEEN 25200 AND 32400"
                    )
                )
            verified_tz_fix = result.rowcount or 0
            if verified_tz_fix:
                db.commit()
                applied.append(f"fix_verified_at_tz:{verified_tz_fix}")
    except Exception as exc:
        db.rollback()
        errors.append(f"fix verified_at tz: {exc.__class__.__name__}")

    # 历史核销：从 meituan_raw.ticketData.dealPrice 回填 deal_price
    deal_price_backfill = 0
    try:
        if inspector.has_table("meituan_orders"):
            from app.models import MeituanOrder
            from app.services.coupon_price import extract_deal_price

            cols = {c["name"] for c in inspect(engine).get_columns("meituan_orders")}
            if "deal_price" in cols:
                rows = db.scalars(
                    select(MeituanOrder).where(
                        MeituanOrder.deal_price.is_(None),
                        MeituanOrder.meituan_raw.is_not(None),
                    ).limit(2000)
                ).all()
                for row in rows:
                    price = extract_deal_price(meituan_raw=row.meituan_raw if isinstance(row.meituan_raw, dict) else None)
                    if price is not None:
                        row.deal_price = price
                        deal_price_backfill += 1
                if deal_price_backfill:
                    db.commit()
                    applied.append(f"backfill_deal_price:{deal_price_backfill}")
    except Exception as exc:
        db.rollback()
        errors.append(f"backfill deal_price: {exc.__class__.__name__}")

    _last_result = {
        "status": "ok" if not errors else "partial",
        "dialect": dialect,
        "applied": applied,
        "backfill_hours": backfill_hours,
        "created_tables": created_tables,
        "seat_backfill": seat_backfill,
        "deal_price_backfill": deal_price_backfill,
        "verified_tz_fix": verified_tz_fix,
        "errors": errors,
    }
    if applied or backfill_hours:
        logger.info("schema migrate: applied=%s backfill_hours=%s", applied, backfill_hours)
    if errors:
        logger.warning("schema migrate errors: %s", errors)
    return _last_result
