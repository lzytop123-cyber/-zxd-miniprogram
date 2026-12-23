"""Per-store operations. Only numeric summaries may leave the application."""
from datetime import datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.models import CardPurchaseOrder, MeituanOrder, MeituanOrderStatus, PeriodCard, Store
from app.services import receipts
from app.services.admin_access import is_hq
from app.services.admin_permissions import has_permission
from app.services.booking_digest import booking_digest


def _sales(db, store_id, start, end, model, timestamp, name, paid):
    query = (select(name, func.count(model.id).label("units"))
             .where(model.store_id == store_id, paid, timestamp >= start, timestamp < end)
             .group_by(name).order_by(func.count(model.id).desc(), name))
    return [{"name": label or "未命名套餐", "count": count} for label, count in db.execute(query)]


def make_report(db, admin, store_id, window, now):
    store = db.scalar(select(Store.name).where(Store.id == store_id))
    if store is None:
        return None
    today = now.date()
    days = {"today": 1, "yesterday": 1, "week": 7, "month": 30}[window]
    end = today + timedelta(days=int(window == "today"))
    start = end - timedelta(days=days)
    left, right = (datetime.combine(d, time.min) for d in (start, end))
    report = dict(store=store, window=window, start=str(start), end=str(end - timedelta(days=1)),
                  updated=now.strftime("%Y-%m-%d %H:%M"), tips=[])
    tips = report["tips"]

    def allowed(key):
        return is_hq(admin) or has_permission(admin, key)

    if allowed("receipts"):
        ledger = receipts.totals(db, start, end, store_id=store_id)
        report["ledger"] = ledger
        if window != "today":
            previous = receipts.totals(db, start - timedelta(days=days), start, store_id=store_id)
            ledger["previous"] = previous["net"]
            change = Decimal(ledger["net"]) - Decimal(previous["net"])
            ledger["change"] = receipts.money(change)
            if change < 0:
                tips.append(f"净收款较上一等长周期少 {abs(change):.2f} 元，先核对台账同步和退款。")
    if allowed("card_orders"):
        report["cards"] = _sales(db, store_id, left, right, CardPurchaseOrder,
                                  CardPurchaseOrder.paid_at, CardPurchaseOrder.package_name,
                                  CardPurchaseOrder.pay_status == 1)
    if allowed("exchange"):
        report["deals"] = _sales(db, store_id, left, right, MeituanOrder,
                                  MeituanOrder.verified_at, MeituanOrder.deal_name,
                                  MeituanOrder.status == MeituanOrderStatus.verified)
    if allowed("period_cards"):
        report["expiring"] = db.scalar(select(func.count(PeriodCard.id)).where(
            PeriodCard.store_id == store_id, PeriodCard.status == 1,
            PeriodCard.end_date.between(today, today + timedelta(days=7))))
        if report["expiring"]:
            tips.append(f"今天至第 7 天有 {report['expiring']} 张有效卡到期，请核对剩余额度及已预约时段。")
    if allowed("reservations"):
        report["booking"] = booking_digest(db, store_id, today)
        if report["booking"]:
            current = report["booking"][0]
            if current.get("peak") and current["peak"] >= current["seats"] * 0.9:
                tips.append(f"今天 {current['peak_at']} 预约达到 {current['peak']} 席，建议核对余座后再接受团体预约。")
    return report


def model_facts(report):
    # A strict allowlist excludes user-entered names, free text and identifiers.
    facts = {"区间": [report["start"], report["end"]], "统计时点": report["updated"]}
    if "ledger" in report:
        ledger = report["ledger"]
        facts["台账净收款元"] = ledger["net"]
        facts["归原收款日退款元"] = ledger["refunded"]
        if "previous" in ledger:
            facts["上一等长周期净收款元"] = ledger["previous"]
    for key, label in (("cards", "购卡"), ("deals", "团购核销")):
        if key in report:
            counts = [item["count"] for item in report[key]]
            facts[label + "笔数"] = sum(counts)
            facts[label + "前三款各自笔数"] = counts[:3]
    if "expiring" in report:
        facts["今天至七天后到期卡数"] = report["expiring"]
    if "booking" in report:
        facts["今昨预约"] = [{k: row[k] for k in ("date", "seats", "hours", "rate", "peak", "peak_at")
                           if k in row} for row in report["booking"]]
    return facts
