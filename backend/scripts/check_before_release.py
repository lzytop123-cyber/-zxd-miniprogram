"""上线前人工核对清单。只读：不改数据库，不提交退款，只向微信查询。

列出四件事：
1. 已取消但微信没确认退回的订单，以及显示已退款、微信却没有退过的订单；
2. 各门店营业时间和营业日历，新版会按它限制预约；
3. 历史核销和收款是否都写了门店；
4. 以后的预约里有没有同一座位重复卖出。

新旧版本的后端都能运行，不需要先部署。在服务器的 /opt/zxd-pro 目录执行：

    docker compose -f docker-compose.prod.yml --env-file .env.docker \
        exec -T api python - < check_before_release.py

输出含订单号、用户编号、手机尾号和加余额时填的备注，不含昵称和完整手机号。
"""
import json
import logging
import sys
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from app.db.session import engine
from app.services import booking, wechat_pay

OPEN, CLOSE = time(7, 30), time(23, 30)
SECOND_STORE_OPENED = datetime(2026, 11, 13)
STUCK = """r.status = 3 AND r.pay_type = 'wechat'
    AND (r.pay_status = 1 OR (r.pay_status = 0 AND r.paid_at IS NOT NULL))"""


def money(value) -> str:
    return f"{Decimal(value or 0):.2f} 元"


def moment(value) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else "未知时间"


def clock(value) -> time | None:
    """MySQL 的 TIME 列在原生查询里是 timedelta。"""
    return (datetime.min + value).time() if isinstance(value, timedelta) else value


def read_only_session() -> Session:
    connection = engine.connect()
    connection.execute(text("SET SESSION TRANSACTION READ ONLY"))
    connection.commit()
    return Session(bind=connection, autoflush=False)


# ---- 1 和 2. 退款 ----

def wechat_account(db: Session, order):
    account = wechat_pay.resolve_account_for_mchid(db, order.pay_mchid)
    if order.pay_mchid and account.mchid != order.pay_mchid:
        raise ValueError("原收款商户没有启用，查不了")
    if wechat_pay._use_mock(account):
        raise ValueError("没有配置微信支付，查不了")
    return account


def wechat_state(db: Session, order) -> tuple[str | None, str | None]:
    """返回（退款单状态，订单交易状态）。两个都是查询接口。"""
    account = wechat_account(db, order)
    prefix = "RF_CONFLICT_" if order.pay_status == 0 else "RF_CANCEL_"
    code, body = wechat_pay._client_for(account).query_refund(f"{prefix}{order.order_no}")
    if code not in (200, 404):
        raise ValueError(f"微信退款查询失败（{code}）")
    refund = json.loads(body).get("status") if code == 200 else None
    trade = wechat_pay.WechatPayService.query_order(order.order_no, pay_account=account)
    return refund, (trade or {}).get("trade_state")


def refund_advice(refund: str | None, trade: str | None) -> tuple[str, bool]:
    """返回（建议，是否可能还要从商户号退钱）。"""
    if refund == "SUCCESS":
        return "微信已经退成功。新版上线后会自动改成“已退款”，不用处理。", False
    if refund == "PROCESSING":
        return "微信正在处理，等结果，不要另外退。", False
    if refund:
        return f"微信退款单异常（{refund}），请到微信商户平台处理。", True
    if trade == "REFUND":
        return "这笔在商户平台退过款。核对金额后，新版上线后在后台登记“已线下退款”。", False
    if trade == "SUCCESS":
        return "微信没有退过。新版上线后，补偿过就登记“已线下退款”，没补偿过就点“重试退款”。", True
    return f"微信没有显示收款成功（{trade or '查不到'}），请到微信商户平台核对。", False


def check_refunds(db: Session) -> None:
    print("\n一、已取消但没确认退回的微信订单")
    orders = db.execute(text(f"""
        SELECT r.id, r.order_no, r.user_id, r.store_id, r.final_price, r.pay_status, r.paid_at, r.created_at,
               r.start_time, r.pay_mchid, r.refund_remark, u.phone
        FROM reservations r LEFT JOIN users u ON u.id = r.user_id
        WHERE {STUCK} ORDER BY r.created_at""")).all()
    asked = [o for o in orders if o.refund_remark]
    no_show = [o for o in orders if not o.refund_remark]
    print(f"申请过退款但没确认的有 {len(asked)} 笔，合计 {money(sum(o.final_price or 0 for o in asked))}。")
    needed = defaultdict(Decimal)
    for order in asked:
        extension = db.scalar(text("""
            SELECT SUM(amount) FROM wallet_logs WHERE ref_order = :no AND type = 'consume'"""), {"no": order.order_no}) or 0
        amount = Decimal(order.final_price or 0) - Decimal(extension)
        print(f"\n  订单 {order.order_no}，门店 #{order.store_id}，用户 #{order.user_id}"
              f"（手机尾号 {(order.phone or '')[-4:] or '无'}）")
        print(f"    微信应退 {money(amount)}，下单 {moment(order.created_at)}，预约 {moment(order.start_time)}")
        if extension:
            print(f"    另有续时扣的余额 {money(extension)}，退的是余额，不走微信。")
        try:
            advice, unpaid = refund_advice(*wechat_state(db, order))
        except Exception as exc:
            advice, unpaid = f"没查到微信状态：{exc if isinstance(exc, ValueError) else type(exc).__name__}。请到商户平台核对。", True
        if unpaid and (order.paid_at or order.created_at) < datetime.now() - timedelta(days=365):
            advice = "微信没有确认退回，付款又已超过一年，不能原路退。没补偿过就线下退，再登记“已线下退款”。"
        elif unpaid:
            needed[(order.pay_mchid or "默认")[-4:]] += amount
        print(f"    {advice}")
        for log in db.execute(text("""
            SELECT amount, remark, created_at FROM wallet_logs
            WHERE user_id = :user AND type = 'recharge' AND ref_order IS NULL AND created_at > :since
            ORDER BY created_at LIMIT 5"""), {"user": order.user_id, "since": order.created_at}):
            print(f"    下单后店里给这位用户加过余额：{moment(log.created_at)}，{money(log.amount)}，"
                  f"备注“{(log.remark or '')[:30]}”。请确认是不是补偿这一单。")
    for mchid, amount in needed.items():
        print(f"\n  商户号尾号 {mchid}：如果都要原路退，账户里至少要有 {money(amount)}。")
    print(f"\n付了款但没有申请过退款的有 {len(no_show)} 笔，合计 {money(sum(o.final_price or 0 for o in no_show))}。"
          "\n多数是没入座、时段已过的订单，不需要退款。线上现在也显示“退款待确认”，不要点“重试退款”。"
          "\n新版会显示“未入座”，不再有这个按钮。")


def check_false_refunds(db: Session) -> None:
    """2026-11-24 之前的版本不看微信的返回结果，退款被拒绝也会写成已退款。"""
    print("\n\n二、显示“已退款”，但微信没有退过的订单")
    orders = db.execute(text("""
        SELECT r.order_no, r.user_id, r.store_id, r.final_price, r.pay_mchid, r.refunded_at, r.refund_remark, u.phone
        FROM reservations r LEFT JOIN users u ON u.id = r.user_id
        WHERE r.pay_status = 2 AND r.pay_type = 'wechat' AND r.final_price > 0
          AND NOT EXISTS (SELECT 1 FROM admin_operation_logs l
                          WHERE l.target_type = 'reservation' AND l.target_id = r.order_no
                            AND l.action IN ('mark_refund', 'settle_refund_offline'))
        ORDER BY r.refunded_at""")).all()
    missing, unknown = [], []
    for order in orders:
        try:
            account = wechat_account(db, order)
            trade = wechat_pay.WechatPayService.query_order(order.order_no, pay_account=account)
            state = (trade or {}).get("trade_state")
        except Exception:
            state = None
        if state == "SUCCESS":
            missing.append(order)
        elif state != "REFUND":
            unknown.append(order)
    print(f"  检查了 {len(orders)} 笔，微信没有退过的 {len(missing)} 笔，"
          f"合计 {money(sum(o.final_price for o in missing))}；查不到结果的 {len(unknown)} 笔。")
    for order in missing:
        print(f"    订单 {order.order_no}，门店 #{order.store_id}，用户 #{order.user_id}"
              f"（手机尾号 {(order.phone or '')[-4:] or '无'}），{money(order.final_price)}，"
              f"系统记录的退款时间 {moment(order.refunded_at)}")
    if missing:
        print("  请先确认有没有另外补偿过。没有的话，用户可能还没收到钱，需要在微信商户平台退款。")
    if unknown:
        print("  查不到结果的订单：" + "、".join(o.order_no for o in unknown[:20])
              + ("等" if len(unknown) > 20 else "") + "。请到商户平台核对。")


# ---- 3. 营业时间和日历 ----

def window(opened, closed) -> tuple[time, time] | None:
    """和新版 store_schedule._day_window 的规则一致。"""
    opened, closed = opened or OPEN, closed or CLOSE
    if opened == closed:
        opened, closed = OPEN, CLOSE
    elif closed < opened:
        closed = CLOSE
    result = max(opened, OPEN), min(closed, CLOSE)
    return result if result[0] < result[1] else None


def label(value) -> str:
    return f"{value[0]:%H:%M}-{value[1]:%H:%M}" if value else "不营业"


def paid_on(db: Session, store_id: int, day) -> list:
    return db.execute(text("""
        SELECT id, order_no, bill_type, start_time, end_time FROM reservations
        WHERE store_id = :store AND status IN (0, 1) AND pay_status = 1
          AND start_time < :next_day AND end_time > :day"""),
        {"store": store_id, "day": datetime.combine(day, time()),
         "next_day": datetime.combine(day, time()) + timedelta(days=1)}).all()


def check_hours(db: Session) -> None:
    print("\n\n三、营业时间和营业日历（新版会按这里限制预约，请逐店确认）")
    today = datetime.now().date()
    stores = db.execute(text("SELECT id, name, status, open_time, close_time FROM stores ORDER BY id")).all()
    for store in stores:
        opened, closed = clock(store.open_time), clock(store.close_time)
        usual = window(opened, closed)
        setting = f"{opened:%H:%M}-{closed:%H:%M}" if opened and closed else "没有填完整"
        print(f"\n  门店 #{store.id} {store.name}")
        print(f"    后台填写：{setting}。新版可预约时段：{label(usual)}。")
        if store.status != 1:
            print("    [注意] 门店状态是停业，新版上线后不能预约。")
        if usual is None:
            print("    [注意] 按这个时间算，新版上线后每天都不能预约。")
        elif usual != (OPEN, CLOSE):
            print("    [注意] 比现在的 07:30-23:30 短。如果不是真实营业时间，请先在后台改好。")
        days = db.execute(text("""
            SELECT day, is_closed, open_time, close_time, remark FROM store_calendar_days
            WHERE store_id = :store AND day >= :today ORDER BY day"""), {"store": store.id, "today": today}).all()
        print(f"    今天起的日历设置：{len(days)} 天。")
        for row in days:
            hours = None if row.is_closed else window(clock(row.open_time) or opened, clock(row.close_time) or closed)
            booked = paid_on(db, store.id, row.day)
            print(f"      {row.day} {label(hours)}"
                  + (f"（{row.remark}）" if row.remark else "")
                  + (f"。[注意] 当天已有 {len(booked)} 个付过款的预约" if booked and hours is None else ""))


# ---- 4. 历史数据的门店 ----

def check_store_ownership(db: Session) -> None:
    print("\n\n四、历史核销和收款的门店")
    columns = {
        table: {c["name"] for c in inspect(db.connection()).get_columns(table)}
        if inspect(db.connection()).has_table(table) else set()
        for table in ("meituan_orders", "receipts")
    }
    if any("store_id" not in found for found in columns.values()):
        print("  线上数据库还没有门店字段，说明那一版还没部署，也没有补过历史数据。")
        return
    empty = 0
    for title, table, where in (
        ("已核销的团购订单", "meituan_orders", "status IN ('verified', 'refunded')"),
        ("收款记录", "receipts", "1 = 1"),
    ):
        row = db.execute(text(f"""
            SELECT COUNT(*) AS total, SUM(CASE WHEN store_id IS NULL THEN 1 ELSE 0 END) AS missing,
                   SUM(CASE WHEN store_id IS NULL AND created_at >= :opened THEN 1 ELSE 0 END) AS recent
            FROM {table} WHERE {where}"""), {"opened": SECOND_STORE_OPENED}).one()
        missing, recent = int(row.missing or 0), int(row.recent or 0)
        empty += missing
        print(f"  {title}：共 {row.total} 条，没写门店的 {missing} 条，其中 2026-11-13 以后的 {recent} 条。")
    if not empty:
        print("  都写了门店，不用再运行补数据脚本。")
        return
    print("  还有没写门店的记录，说明补数据脚本没运行过，或运行之后又有新的空记录。")
    print("  补数据脚本会把无法按订单判断的记录都记到 1 号店。理工大店开业后的记录请先确认是哪家店的。")


# ---- 5. 重复占座 ----

def check_double_booking(db: Session) -> None:
    print("\n\n五、以后的预约里同一座位重复卖出")
    orders = db.execute(text("""
        SELECT id, order_no, store_id, seat_id, start_time, end_time FROM reservations
        WHERE status IN (0, 1) AND pay_status = 1 AND end_time > :now ORDER BY start_time"""),
        {"now": datetime.now()}).all()
    pairs = {}
    for order in orders:
        other = booking.find_seat_conflict(db, order.seat_id, order.start_time, order.end_time, order.id)
        if other is not None and other.pay_status == 1 and other.end_time > datetime.now():
            pairs.setdefault(frozenset((order.id, other.id)), (order, other))
    print(f"  检查了 {len(orders)} 个付过款的预约，发现 {len(pairs)} 组重复。")
    for order, other in pairs.values():
        seat = db.execute(text("SELECT seat_code FROM seats WHERE id = :id"), {"id": order.seat_id}).scalar()
        print(f"    门店 #{order.store_id} 座位 {seat}：订单 {order.order_no}（{moment(order.start_time)} 开始）"
              f"和 {other.order_no}（{moment(other.start_time)} 开始）。请给其中一位换座。")


def main() -> int:
    logging.disable(logging.CRITICAL)
    print(f"上线前核对，{moment(datetime.now())}。只读，没有修改任何数据。")
    failed = 0
    db = read_only_session()
    try:
        for check in (check_refunds, check_false_refunds, check_hours, check_store_ownership, check_double_booking):
            try:
                check(db)
            except Exception as exc:
                failed += 1
                print(f"\n  [没查完] {check.__name__}：{type(exc).__name__}。请把这一行发给 Claude。")
            finally:
                db.rollback()
    finally:
        db.close()
        # 连接带着只读设置，不能还给连接池
        db.get_bind().invalidate()
    print("\n核对结束。")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
