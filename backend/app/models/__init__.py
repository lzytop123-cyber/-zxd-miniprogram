import enum
from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import (
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base


class BillType(str, enum.Enum):
    hourly = "hourly"
    daily = "daily"
    weekly = "weekly"
    monthly = "monthly"
    quarterly = "quarterly"
    night = "night"
    night_monthly = "night_monthly"
    session = "session"
    custom = "custom"


class PayType(str, enum.Enum):
    balance = "balance"
    wechat = "wechat"
    period_card = "period_card"
    admin = "admin"


class CardType(str, enum.Enum):
    hourly = "hourly"
    daily = "daily"
    weekly = "weekly"
    monthly = "monthly"
    quarterly = "quarterly"
    night_monthly = "night_monthly"
    session = "session"
    custom = "custom"


class CardSource(str, enum.Enum):
    purchase = "purchase"
    meituan = "meituan"
    douyin = "douyin"
    admin = "admin"
    gift = "gift"


class LockType(str, enum.Enum):
    door = "door"
    cabinet = "cabinet"


class KeyType(str, enum.Enum):
    permanent = "permanent"
    timed = "timed"
    one_time = "one_time"


class OpenType(str, enum.Enum):
    ble = "ble"
    admin = "admin"
    auto = "auto"
    remote = "remote"


class MeituanOrderStatus(str, enum.Enum):
    pending = "pending"
    verified = "verified"
    refunded = "refunded"


class RewardType(str, enum.Enum):
    hours = "hours"
    day_pass = "day_pass"
    week_pass = "week_pass"
    month_pass = "month_pass"
    quarter_pass = "quarter_pass"
    night_monthly = "night_monthly"
    session = "session"
    custom = "custom"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index("ix_users_invited_by", "invited_by"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    openid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    nickname: Mapped[str | None] = mapped_column(String(50))
    avatar_url: Mapped[str | None] = mapped_column(String(500))
    phone: Mapped[str | None] = mapped_column(String(20))
    real_name: Mapped[str | None] = mapped_column(String(50))
    face_image: Mapped[str | None] = mapped_column(String(500))
    title: Mapped[str | None] = mapped_column(String(20), default="小白")
    study_goal: Mapped[str | None] = mapped_column(String(20))
    balance: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"))
    total_points: Mapped[int] = mapped_column(Integer, default=0)
    invite_code: Mapped[str | None] = mapped_column(String(20), unique=True)
    invited_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    # 上岸集市（不影响预约；可空以兼容旧库）
    market_banned: Mapped[int] = mapped_column(Integer, default=0)
    market_ban_reason: Mapped[str | None] = mapped_column(String(200))
    market_ban_until: Mapped[datetime | None] = mapped_column(DateTime)
    market_violation_count: Mapped[int] = mapped_column(Integer, default=0)
    market_wechat_id: Mapped[str | None] = mapped_column(String(64))
    preferred_store_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("stores.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now
    )


class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(200), nullable=False)
    name: Mapped[str | None] = mapped_column(String(50))
    role: Mapped[str] = mapped_column(String(20), default="hq")  # hq | store
    store_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("stores.id"))
    permissions: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class PayAccount(Base):
    """门店可绑定的微信支付收款账户（对应不同对公结算户）。"""

    __tablename__ = "pay_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    mchid: Mapped[str] = mapped_column(String(32), nullable=False)
    serial_no: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    api_v3_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    cert_path: Mapped[str | None] = mapped_column(String(500))
    key_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    public_key_id: Mapped[str | None] = mapped_column(String(128))
    public_key_path: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Store(Base):
    __tablename__ = "stores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    address: Mapped[str | None] = mapped_column(String(500))
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7))
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7))
    open_time: Mapped[time | None] = mapped_column(Time)
    close_time: Mapped[time | None] = mapped_column(Time)
    cover_images: Mapped[list | None] = mapped_column(JSON)
    floor_plan: Mapped[str | None] = mapped_column(String(500))
    wifi_name: Mapped[str | None] = mapped_column(String(100))
    wifi_password: Mapped[str | None] = mapped_column(String(100))
    meituan_shop_id: Mapped[str | None] = mapped_column(String(100))
    meituan_auth_token: Mapped[str | None] = mapped_column(String(500))
    # 美团券核销通道：空/yunlaoban=云老板（门店 ID 用 meituan_shop_id）；yunfei=云飞（用 yunfei_shop_id）
    coupon_provider: Mapped[str | None] = mapped_column(String(20))
    # 抖音券核销通道，与美团分开：空=原有通道（抖音官方或云老板）；yunfei=云飞
    douyin_coupon_provider: Mapped[str | None] = mapped_column(String(20))
    # 云飞门店 ID（opPoiId）。通道切换前就可以先填，用来同步团购列表
    yunfei_shop_id: Mapped[str | None] = mapped_column(String(100))
    pay_account_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("pay_accounts.id"))
    benefits_isolated: Mapped[int] = mapped_column(Integer, default=0)
    seat_map_mode: Mapped[str] = mapped_column(String(20), default="legacy")
    status: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    zones: Mapped[list["Zone"]] = relationship(back_populates="store")
    seats: Mapped[list["Seat"]] = relationship(back_populates="store")


class StoreSeatMap(Base):
    """门店座位图版本：草稿 / 已发布 / 归档。"""

    __tablename__ = "store_seat_maps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    image_path: Mapped[str | None] = mapped_column(String(500))
    aspect_ratio: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    markers: Mapped[list | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    published_at: Mapped[datetime | None] = mapped_column(DateTime)


class Zone(Base):
    __tablename__ = "zones"
    __table_args__ = (
        Index("ix_zones_store_id", "store_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    name: Mapped[str | None] = mapped_column(String(50))
    type: Mapped[str | None] = mapped_column(String(20))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    store: Mapped["Store"] = relationship(back_populates="zones")
    seats: Mapped[list["Seat"]] = relationship(back_populates="zone")


class Seat(Base):
    __tablename__ = "seats"
    __table_args__ = (
        Index("ix_seats_store_id", "store_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    zone_id: Mapped[int] = mapped_column(Integer, ForeignKey("zones.id"), nullable=False)
    seat_code: Mapped[str] = mapped_column(String(20), nullable=False)
    seat_type: Mapped[str | None] = mapped_column(String(20), default="standard")
    has_outlet: Mapped[int] = mapped_column(Integer, default=1)
    has_curtain: Mapped[int] = mapped_column(Integer, default=0)
    qr_code: Mapped[str | None] = mapped_column(String(500))
    pos_x: Mapped[int | None] = mapped_column(Integer)
    pos_y: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[int] = mapped_column(Integer, default=1)
    is_buffer: Mapped[int] = mapped_column(Integer, default=0)

    store: Mapped["Store"] = relationship(back_populates="seats")
    zone: Mapped["Zone"] = relationship(back_populates="seats")


class PricingRule(Base):
    __tablename__ = "pricing_rules"
    __table_args__ = (
        Index("ix_pricing_rules_store_active", "store_id", "is_active"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    bill_type: Mapped[BillType] = mapped_column(Enum(BillType), nullable=False)
    seat_type: Mapped[str] = mapped_column(String(20), default="standard")
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    min_hours: Mapped[int | None] = mapped_column(Integer)
    max_hours: Mapped[int | None] = mapped_column(Integer)
    night_start: Mapped[time | None] = mapped_column(Time)
    night_end: Mapped[time | None] = mapped_column(Time)
    valid_days: Mapped[int | None] = mapped_column(Integer)
    daily_limit: Mapped[time | None] = mapped_column(Time)
    remark: Mapped[str | None] = mapped_column(String(200))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[int] = mapped_column(Integer, default=1)


class Reservation(Base):
    __tablename__ = "reservations"
    __table_args__ = (
        Index("ix_reservations_seat_time", "seat_id", "start_time", "end_time"),
        Index("ix_reservations_user", "user_id"),
        Index("ix_reservations_user_created", "user_id", "created_at"),
        Index("ix_reservations_status_end", "status", "end_time"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    seat_id: Mapped[int] = mapped_column(Integer, ForeignKey("seats.id"), nullable=False)
    bill_type: Mapped[BillType] = mapped_column(Enum(BillType), nullable=False)
    start_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    actual_end_time: Mapped[datetime | None] = mapped_column(DateTime)
    # 季卡 90 天约 2152 小时，两位小数需要 7 位精度
    duration_hours: Mapped[Decimal | None] = mapped_column(Numeric(7, 2))
    original_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    discount_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"))
    final_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    pay_type: Mapped[PayType | None] = mapped_column(Enum(PayType))
    pay_status: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[int] = mapped_column(Integer, default=0)
    check_in_time: Mapped[datetime | None] = mapped_column(DateTime)
    period_card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("period_cards.id"))
    coupon_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("coupons.id"))
    refund_remark: Mapped[str | None] = mapped_column(String(200))
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime)
    pay_mchid: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class PeriodCard(Base):
    __tablename__ = "period_cards"
    __table_args__ = (
        Index("ix_period_cards_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    store_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("stores.id"))
    card_name: Mapped[str | None] = mapped_column(String(100))
    card_type: Mapped[CardType] = mapped_column(Enum(CardType), nullable=False)
    total_sessions: Mapped[int | None] = mapped_column(Integer)
    remaining_sessions: Mapped[int | None] = mapped_column(Integer)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    remaining_hours: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    total_hours: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    # 小时卡是否支持分次预约扣减：NULL=按历史规则(>=50h可分次)；1=可分次；0=一次性核销
    allow_multi_use: Mapped[int | None] = mapped_column(Integer)
    daily_start: Mapped[time | None] = mapped_column(Time)
    daily_end: Mapped[time | None] = mapped_column(Time)
    source: Mapped[CardSource] = mapped_column(Enum(CardSource), default=CardSource.purchase)
    meituan_receipt: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[int] = mapped_column(Integer, default=1)
    remark: Mapped[str | None] = mapped_column(String(200))
    expire_reminded_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class CardPackage(Base):
    """小程序「套餐选购」独立可售卡套餐（与预约按需单价解耦，支持同卡种多档位）。"""

    __tablename__ = "card_packages"
    __table_args__ = (
        Index("ix_card_packages_store_active", "store_id", "is_active"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    card_type: Mapped[CardType] = mapped_column(Enum(CardType), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    original_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    # 额度：小时卡=小时数；次卡=次数；天/周/月/季/夜读卡=连续天数
    quota_value: Mapped[int] = mapped_column(Integer, default=1)
    # 卡面效期自然天数；为空时使用系统标准默认效期
    valid_days: Mapped[int | None] = mapped_column(Integer)
    # 仅小时卡生效：1=可分次按实际时长扣减，0=一次性核销
    allow_multi_use: Mapped[int] = mapped_column(Integer, default=0)
    night_start: Mapped[time | None] = mapped_column(Time)
    night_end: Mapped[time | None] = mapped_column(Time)
    badge: Mapped[str | None] = mapped_column(String(40))
    remark: Mapped[str | None] = mapped_column(String(200))
    is_featured: Mapped[int] = mapped_column(Integer, default=0)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now
    )


class CardPurchaseOrder(Base):
    """在线购买期限卡订单"""

    __tablename__ = "card_purchase_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    bill_type: Mapped[BillType] = mapped_column(Enum(BillType), nullable=False)
    package_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("card_packages.id"))
    package_name: Mapped[str | None] = mapped_column(String(100))
    pricing_rule_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("pricing_rules.id"))
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    pay_type: Mapped[PayType] = mapped_column(Enum(PayType), nullable=False)
    pay_status: Mapped[int] = mapped_column(Integer, default=0)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime)
    pay_mchid: Mapped[str | None] = mapped_column(String(32))
    period_card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("period_cards.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class RechargeOrder(Base):
    """余额充值订单（微信支付回调据此入账）"""

    __tablename__ = "recharge_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_no: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    pay_type: Mapped[PayType] = mapped_column(Enum(PayType), default=PayType.wechat)
    pay_status: Mapped[int] = mapped_column(Integer, default=0)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Coupon(Base):
    __tablename__ = "coupons"
    __table_args__ = (
        Index("ix_coupons_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    coupon_name: Mapped[str | None] = mapped_column(String(100))
    discount_type: Mapped[str | None] = mapped_column(String(20))
    discount_val: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    min_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"))
    expire_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[int] = mapped_column(Integer, default=0)
    # 0 可用 / 1 已使用 / 2 预支付占用；归属用于防止其他订单核销或退回。
    reserved_order_no: Mapped[str | None] = mapped_column(String(32))


class WalletLog(Base):
    __tablename__ = "wallet_logs"
    __table_args__ = (Index("ix_wallet_logs_user_created", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    balance_after: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    remark: Mapped[str | None] = mapped_column(String(200))
    ref_order: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class PointLog(Base):
    __tablename__ = "point_logs"
    __table_args__ = (
        Index("ix_point_logs_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    points: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    remark: Mapped[str | None] = mapped_column(String(200))
    ref_order: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class BleBatteryAlert(Base):
    __tablename__ = "ble_battery_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lock_id: Mapped[int] = mapped_column(Integer, ForeignKey("ble_locks.id"), nullable=False)
    battery_level: Mapped[int] = mapped_column(Integer, nullable=False)
    message: Mapped[str | None] = mapped_column(String(200))
    is_read: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class StudyStat(Base):
    __tablename__ = "study_stats"
    __table_args__ = (UniqueConstraint("user_id", "store_id", "stat_date", name="uk_user_store_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    store_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("stores.id"))
    stat_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_minutes: Mapped[int] = mapped_column(Integer, default=0)
    session_count: Mapped[int] = mapped_column(Integer, default=0)


class AssistantUsageDaily(Base):
    """AI 助手按日汇总：谁用了、用了几次。"""

    __tablename__ = "assistant_usage_daily"
    __table_args__ = (UniqueConstraint("user_id", "stat_date", name="uk_ai_user_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    stat_date: Mapped[date] = mapped_column(Date, nullable=False)
    chat_count: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)


class AssistantChatLog(Base):
    """AI 助手问答明细：一问一答。"""

    __tablename__ = "assistant_chat_logs"
    __table_args__ = (
        Index("ix_assistant_chat_logs_user_created", "user_id", "created_at"),
        Index("ix_assistant_chat_logs_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    reply: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class BleLock(Base):
    __tablename__ = "ble_locks"
    __table_args__ = (
        Index("ix_ble_locks_store_id", "store_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    lock_name: Mapped[str | None] = mapped_column(String(100))
    lock_type: Mapped[LockType] = mapped_column(Enum(LockType), default=LockType.door)
    brand: Mapped[str | None] = mapped_column(String(50), default="ttlock")
    lock_id: Mapped[str | None] = mapped_column(String(100))
    mac_address: Mapped[str | None] = mapped_column(String(20))
    lock_data: Mapped[str | None] = mapped_column(Text)
    battery_level: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now
    )


class BleKey(Base):
    __tablename__ = "ble_keys"
    __table_args__ = (
        Index("ix_ble_keys_res_user", "reservation_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lock_id: Mapped[int] = mapped_column(Integer, ForeignKey("ble_locks.id"), nullable=False)
    reservation_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("reservations.id"))
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    key_type: Mapped[KeyType] = mapped_column(Enum(KeyType), default=KeyType.timed)
    ttlock_key_id: Mapped[str | None] = mapped_column(String(100))
    lock_data: Mapped[str | None] = mapped_column(Text)
    start_time: Mapped[datetime | None] = mapped_column(DateTime)
    end_time: Mapped[datetime | None] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class DoorLog(Base):
    __tablename__ = "door_logs"
    __table_args__ = (
        Index("ix_door_logs_lock_opened", "lock_id", "opened_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    lock_id: Mapped[int] = mapped_column(Integer, ForeignKey("ble_locks.id"), nullable=False)
    user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    reservation_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("reservations.id"))
    open_type: Mapped[OpenType] = mapped_column(Enum(OpenType), default=OpenType.ble)
    result: Mapped[int] = mapped_column(Integer, default=1)
    fail_reason: Mapped[str | None] = mapped_column(String(200))
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class MeituanOrder(Base):
    __tablename__ = "meituan_orders"
    __table_args__ = (
        Index("uq_meituan_orders_coupon_code", "coupon_code", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    meituan_deal_id: Mapped[str | None] = mapped_column(String(100))
    meituan_order_id: Mapped[str | None] = mapped_column(String(100), unique=True)
    user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    coupon_code: Mapped[str | None] = mapped_column(String(100))
    deal_name: Mapped[str | None] = mapped_column(String(200))
    deal_type: Mapped[str | None] = mapped_column(String(50))
    hours_value: Mapped[int | None] = mapped_column(Integer)
    session_value: Mapped[int | None] = mapped_column(Integer)
    store_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("stores.id"))
    verify_code: Mapped[str | None] = mapped_column(String(50))
    deal_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    status: Mapped[MeituanOrderStatus] = mapped_column(
        Enum(MeituanOrderStatus), default=MeituanOrderStatus.pending
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    meituan_raw: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class MeituanDealMapping(Base):
    __tablename__ = "meituan_deal_mapping"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("stores.id"))
    deal_id: Mapped[str] = mapped_column(String(100), nullable=False)
    deal_name: Mapped[str | None] = mapped_column(String(200))
    reward_type: Mapped[RewardType] = mapped_column(Enum(RewardType), nullable=False)
    reward_value: Mapped[int | None] = mapped_column(Integer)
    night_start: Mapped[time | None] = mapped_column(Time)
    night_end: Mapped[time | None] = mapped_column(Time)
    platform: Mapped[int] = mapped_column(Integer, default=1)
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    # 同一小程序用户对该 deal 成功核销上限；0=不限，1=限兑一次（新客/限购券）
    limit_per_user: Mapped[int] = mapped_column(Integer, default=0)
    # 店长核对过权益的时间；空=旧数据（可能是早期按名称自动生成的）或标题改过，后台提示核对
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # 换核销通道后同一个团购的旧 deal_id，限兑次数要合并计算
    previous_deal_id: Mapped[str | None] = mapped_column(String(100))


class PendingDealMapping(Base):
    __tablename__ = "pending_deal_mapping"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    deal_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    deal_name: Mapped[str | None] = mapped_column(String(200))
    platform: Mapped[int] = mapped_column(Integer, default=1)
    last_coupon_code: Mapped[str | None] = mapped_column(String(50))
    ticket_snapshot: Mapped[dict | None] = mapped_column(JSON)
    suggested_reward_type: Mapped[RewardType | None] = mapped_column(Enum(RewardType))
    suggested_reward_value: Mapped[int | None] = mapped_column(Integer)
    hit_count: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    # 每家店各一条；空=旧数据，不分门店
    store_id: Mapped[int | None] = mapped_column(Integer)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    # 预填权益的依据：existing=现有映射；name=按名称识别；空=没有预填
    suggestion_from: Mapped[str | None] = mapped_column(String(20))
    previous_deal_id: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now
    )


class WaitingRedemption(Base):
    """顾客已提交、等店长确认团购权益的券。券还没有核销，确认后由系统自动兑换。"""

    __tablename__ = "waiting_redemptions"
    __table_args__ = (Index("ix_waiting_redemptions_deal", "status", "platform", "deal_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    platform: Mapped[int] = mapped_column(Integer, default=1)
    # 抖音可能是扫码链接，比数字券码长
    coupon_code: Mapped[str] = mapped_column(String(2048), nullable=False)
    deal_id: Mapped[str] = mapped_column(String(100), nullable=False)
    deal_name: Mapped[str | None] = mapped_column(String(200))
    # waiting / done / failed / expired / replaced
    status: Mapped[str] = mapped_column(String(20), default="waiting")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.now, onupdate=datetime.now
    )


class WechatSubscription(Base):
    __tablename__ = "wechat_subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    tmpl_id: Mapped[str | None] = mapped_column(String(100))
    scene: Mapped[str | None] = mapped_column(String(50))
    status: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_target_user", "target_user_id"),
        Index("ix_notifications_store", "store_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(20), default="system")  # system/reminder/promo
    target_type: Mapped[str] = mapped_column(String(10), default="all")  # all/user/store
    target_user_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id"))
    store_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("stores.id"))
    link_path: Mapped[str | None] = mapped_column(String(200))
    sent_by_admin_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("admin_users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class NotificationRead(Base):
    __tablename__ = "notification_reads"
    __table_args__ = (
        UniqueConstraint("notification_id", "user_id", name="uk_notification_user"),
        Index("ix_notification_reads_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    notification_id: Mapped[int] = mapped_column(Integer, ForeignKey("notifications.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    read_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class HomeBanner(Base):
    __tablename__ = "home_banners"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ribbon: Mapped[str | None] = mapped_column(String(50))
    title_line1: Mapped[str | None] = mapped_column(String(100))
    title_line2: Mapped[str | None] = mapped_column(String(100))
    date_label: Mapped[str | None] = mapped_column(String(30))
    date_range: Mapped[str | None] = mapped_column(String(50))
    cta_text: Mapped[str | None] = mapped_column(String(30), default="立即开启")
    layout_type: Mapped[str] = mapped_column(String(20), default="text")
    image_url: Mapped[str | None] = mapped_column(String(500))
    link_path: Mapped[str | None] = mapped_column(String(200))
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class HomeCarouselSetting(Base):
    __tablename__ = "home_carousel_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    autoplay: Mapped[int] = mapped_column(Integer, default=1)
    interval: Mapped[int] = mapped_column(Integer, default=5000)
    circular: Mapped[int] = mapped_column(Integer, default=1)
    indicator_dots: Mapped[int] = mapped_column(Integer, default=1)
    hero_height: Mapped[int] = mapped_column(Integer, default=680)
    hero_mode: Mapped[str] = mapped_column(String(20), default="fullscreen")
    share_title: Mapped[str | None] = mapped_column(String(100))
    share_image_url: Mapped[str | None] = mapped_column(String(500))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class StoreContactSetting(Base):
    __tablename__ = "store_contact_settings"

    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), primary_key=True)
    poster_url: Mapped[str | None] = mapped_column(String(500))
    title: Mapped[str | None] = mapped_column(String(50), default="联系店长")
    hint: Mapped[str | None] = mapped_column(String(100), default="长按识别二维码，添加店长微信咨询")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class SiteContactSetting(Base):
    """小程序「联系店长」海报（单行配置）。"""

    __tablename__ = "site_contact_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    poster_url: Mapped[str | None] = mapped_column(String(500))
    title: Mapped[str | None] = mapped_column(String(50), default="联系店长")
    hint: Mapped[str | None] = mapped_column(String(100), default="长按识别二维码，添加店长微信咨询")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class SiteBookingSetting(Base):
    """预约规则（单行配置）。"""

    __tablename__ = "site_booking_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 预约开始日最多可提前天数：暑期可设 3，淡季可设 7
    start_max_advance_days: Mapped[int] = mapped_column(Integer, default=3)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class SiteExchangeSetting(Base):
    """团购兑换规则（单行配置）。"""

    __tablename__ = "site_exchange_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 小程序未传门店时的默认兑换门店；空则仅在「唯一营业店」时自动落入
    default_store_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("stores.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class AdminOperationLog(Base):
    __tablename__ = "admin_operation_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    admin_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("admin_users.id"))
    admin_username: Mapped[str | None] = mapped_column(String(50))
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(30))
    target_id: Mapped[str | None] = mapped_column(String(50))
    detail: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class SystemAnnouncement(Base):
    __tablename__ = "system_announcements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    link_path: Mapped[str | None] = mapped_column(String(200))
    show_on_home: Mapped[int] = mapped_column(Integer, default=1)
    popup_once: Mapped[int] = mapped_column(Integer, default=1)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    start_at: Mapped[datetime | None] = mapped_column(DateTime)
    end_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)


class StoreCalendarDay(Base):
    __tablename__ = "store_calendar_days"
    __table_args__ = (UniqueConstraint("store_id", "day", name="uq_store_calendar_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    is_closed: Mapped[int] = mapped_column(Integer, default=0)
    open_time: Mapped[time | None] = mapped_column(Time)
    close_time: Mapped[time | None] = mapped_column(Time)
    remark: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ReservationLeave(Base):
    """月卡请假/停卡记录（每张月卡最多 3 次，方案 A：原订单顺延并排座）"""

    __tablename__ = "reservation_leaves"
    __table_args__ = (
        Index("ix_res_leaves_res_status", "reservation_id", "status"),
        Index("ix_res_leaves_card_status", "period_card_id", "status"),
        Index("ix_res_leaves_store_dates", "store_id", "start_date", "end_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reservation_id: Mapped[int] = mapped_column(Integer, ForeignKey("reservations.id"), nullable=False)
    period_card_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("period_cards.id"))
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)  # active / cancelled
    prev_end_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    new_end_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    original_seat_id: Mapped[int] = mapped_column(Integer, ForeignKey("seats.id"), nullable=False)
    target_seat_id: Mapped[int] = mapped_column(Integer, ForeignKey("seats.id"), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(200))
    created_by_admin_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("admin_users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)


# 上岸集市模型（独立模块）
from app.models.receipts import Receipt, ReceiptRefund  # noqa: E402
from app.models.wrongbook import WrongbookSubject, WrongQuestion  # noqa: E402
from app.models.market import (  # noqa: E402
    MarketCategory,
    MarketCategoryType,
    MarketContactRequest,
    MarketContactStatus,
    MarketFavorite,
    MarketListing,
    MarketListingStatus,
    MarketModerationLog,
    MarketReport,
    MarketReportStatus,
    MarketRevealType,
    MarketSensitiveWord,
)
