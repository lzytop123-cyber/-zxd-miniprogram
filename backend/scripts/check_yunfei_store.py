"""核对一家店能不能改用云飞核销。只读：不改数据库，不核销任何券。

查五件事：
1. 云飞账号的余额；
2. 这家店在云飞里的名称和授权状态；
3. 云飞返回的团购，和后台“团购映射”里的编号对不对得上；
4. 加 --code 时，让云飞查一张没用过的券：只查询（type=1），券仍然可以用；
5. 以前走云飞的核销里，有没有一次用掉同一订单的多张券、却只发了一张卡。

新旧版本的后端都能运行，不需要先部署。在服务器的后端目录里，用后端自己的虚拟环境执行：

    cd /opt/zxd-pro/backend
    venv/bin/python -B - --store 1 --shop 21920 < /tmp/check_yunfei_store.py
    venv/bin/python -B - --store 1 --shop 21920 --code 券码 < /tmp/check_yunfei_store.py

部署新版以后，把最后的路径换成 scripts/check_yunfei_store.py。不带 --shop 时用后台已保存的云飞门店 ID。输出不含密钥、完整券码和顾客信息。
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
from sqlalchemy import inspect, text

from app.core.config import settings
from app.db.session import engine
from app.services.douyin import use_douyin_official

PLATFORMS = {1: ("meituan", "美团"), 2: ("douyin", "抖音")}
REWARDS = {
    "hours": "小时卡 {} 小时", "session": "次卡 {} 次", "day_pass": "天卡 {} 天", "week_pass": "周卡 {} 天",
    "month_pass": "月卡 {} 天", "quarter_pass": "季卡 {} 天", "night_monthly": "夜读月卡 {} 天",
}
SALE_STATUS = {"1": "未开售", "2": "售卖中", "3": "已结束"}
FIRST_SYNC_WAIT_SEC = 12


class Refused(Exception):
    """云飞明确返回了失败。"""


def call(client: httpx.Client, path: str, body: dict, token: str | None = None) -> dict:
    params = {"access_token": token} if token else None
    data = client.post(f"{settings.yunfei_base_url.rstrip('/')}/wspace-openapi/{path}", params=params, json=body).json()
    if str(data.get("code")) != "200":
        raise Refused(f"{data.get('msg') or '没有说明原因'}（{data.get('code')}）")
    return data


def attempt(label: str, action):
    """一项查不到时说明原因，继续查后面的。"""
    try:
        return action()
    except Refused as exc:
        print(f"  {label}失败：{exc}")
    except (httpx.HTTPError, ValueError) as exc:
        print(f"  {label}失败：连接或返回内容异常（{type(exc).__name__}）")
    return None


def reward_text(row) -> str:
    kind = str(row.reward_type)
    label = REWARDS.get(kind, kind + " {}").format(row.reward_value)
    return label if row.is_active else f"{label}，已停用"


def columns(table: str) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns(table)}


# ---- 1 和 2. 账号和授权 ----

def show_balance(client, token) -> None:
    print("\n一、云飞账号")
    data = attempt("查余额", lambda: call(client, "partner/apibalance", {}, token))
    if data:
        info = data.get("data") or {}
        prices = "、".join(
            f"{p.get('platform')} {p.get('price')} 元/张，约够 {p.get('count')} 张"
            for p in info.get("apiPrices") or [] if str(p.get("apiId")) == "1002"
        )
        print(f"  余额：{info.get('balance')} 元。{prices}")


def show_authorization(client, token, shop_id: str) -> set[int]:
    print("\n二、门店授权")
    data = attempt("查门店", lambda: call(
        client, "partner/tuangou/pageQueryPoiList", {"page": 1, "limit": 10, "opPoiId": shop_id}, token))
    if data is None:
        return set()
    poi = next((p for p in data.get("data") or [] if str(p.get("opPoiId")) == shop_id), None)
    if poi is None:
        print(f"  云飞里没有门店 ID {shop_id}，请核对“来客核销”小程序里的门店 ID。")
        return set()
    status = {p.get("platform"): str(p.get("status")) for p in poi.get("authorizePlatforms") or []}
    print(f"  云飞门店名称：{poi.get('name')}")
    for name, label in PLATFORMS.values():
        print(f"  {label}：{'已授权' if status.get(name) == '1' else f'没有授权（状态 {status.get(name)}）'}")
    return {platform for platform, (name, _) in PLATFORMS.items() if status.get(name) == "1"}


# ---- 3. 团购列表 ----

def fetch_deals(client, token, shop_id: str, platform: int) -> tuple[list[dict], object]:
    rows, cursor, total = [], None, None
    for page in range(1, 21):
        body = {"page": page, "opPoiId": shop_id, "platform": PLATFORMS[platform][0]}
        if cursor:
            body["cursor"] = cursor
        data = call(client, "partner/tuangou/queryshopdeal", body, token)
        batch = data.get("data") or []
        rows += batch
        cursor, total = data.get("nextCursor"), data.get("count")
        if not batch or (not cursor if platform == 2 else len(rows) >= int(total or 0)):
            break
    return rows, total


def show_deals(client, token, conn, store_id: int, shop_id: str, platform: int) -> dict[str, dict]:
    label = PLATFORMS[platform][1]
    print(f"\n三、云飞返回的{label}团购")
    result = attempt("拉团购", lambda: fetch_deals(client, token, shop_id, platform))
    if result is not None and not result[0]:
        print("  第一次同步还没有数据，等 12 秒再查一次。")
        time.sleep(FIRST_SYNC_WAIT_SEC)
        result = attempt("拉团购", lambda: fetch_deals(client, token, shop_id, platform))
    if result is None:
        return {}
    rows, total = result
    print(f"  共 {len(rows)} 个，云飞说总数是 {total}。")
    if rows:
        print(f"  返回的字段：{', '.join(f'{k}={type(v).__name__}' for k, v in sorted(rows[0].items()))}")
    mappings = {}
    for row in conn.execute(text(
        "SELECT deal_id, store_id, reward_type, reward_value, is_active FROM meituan_deal_mapping "
        "WHERE platform = :p AND (store_id IS NULL OR store_id = :s) ORDER BY is_active, store_id"
    ), {"p": platform, "s": store_id}):
        mappings[row.deal_id] = row
    deals = {}
    for raw in rows:
        deal_id = str(raw.get("dealId") or raw.get("skuId") or "")
        group_id = str(raw.get("dealGroupId") or "")
        deals[deal_id] = raw
        by_deal, by_group = mappings.get(deal_id), mappings.get(group_id)
        if by_deal:
            found = f"套餐 ID 对得上，{reward_text(by_deal)}"
        elif by_group:
            found = f"只有团购 ID 对得上，{reward_text(by_group)}"
        else:
            found = "后台没有"
        voucher = "，代金券" if str(raw.get("dealType") or "")[:1] == "2" else ""
        state = SALE_STATUS.get(str(raw.get("saleStatus") or "")[:1], f"状态 {raw.get('saleStatus')}")
        print(f"  [{state}{voucher}] {raw.get('title')}，{raw.get('price')} 元，套餐 ID {deal_id}，"
              f"团购 ID {group_id or '无'}：{found}")
    return deals


def show_recent(conn, store_id: int, deals: dict[str, dict]) -> None:
    """这家店以前核销过的编号，在云飞列表里还找不找得到。"""
    print("\n  这家店近 90 天核销过的美团团购，按编号核对：")
    groups = {str(raw.get("dealGroupId") or "") for raw in deals.values()}
    seen: dict[str, list] = {}
    since = datetime.fromtimestamp(time.time() - 90 * 86400).strftime("%Y-%m-%d %H:%M:%S")
    for row in conn.execute(text(
        "SELECT meituan_deal_id, deal_name, meituan_raw FROM meituan_orders "
        "WHERE store_id = :s AND status = 'verified' AND verified_at >= :since ORDER BY id"
    ), {"s": store_id, "since": since}):
        raw = json.loads(row.meituan_raw) if isinstance(row.meituan_raw, str) else row.meituan_raw or {}
        if raw.get("receipt_channel") != "meituan":
            continue
        entry = seen.setdefault(str(row.meituan_deal_id), [0, "", ""])
        entry[0] += 1
        entry[1], entry[2] = row.deal_name, raw.get("platform")
    if not seen:
        print("    没有记录。")
    for deal_id, (count, name, channel) in seen.items():
        match = "等于套餐 ID" if deal_id in deals else "等于团购 ID" if deal_id in groups else "云飞列表里没有"
        print(f"    编号 {deal_id}（{name}），{count} 张，通道 {channel}：{match}")


# ---- 4. 查一张券，不核销 ----

def show_coupon(client, token, shop_id: str, platform: int, code: str, deals: dict[str, dict]) -> None:
    print(f"\n四、查一张券（尾号 {code[-4:]}，只查询，不核销）")
    data = attempt("查券", lambda: call(client, "partner/tuangou/receipt/consume", {
        "opPoiId": shop_id, "receiptCode": code, "platform": PLATFORMS[platform][0], "type": "1"}, token))
    if data is None:
        return
    info = data.get("data") or {}
    first = (info.get("result") or [{}])[0]
    deal_id = str(info.get("dealId") or first.get("dealId") or info.get("skuId") or first.get("skuId") or "")
    group_id = str(info.get("dealGroupId") or first.get("dealGroupId") or "")
    print(f"  团购：{info.get('dealTitle') or first.get('dealTitle')}")
    print(f"  套餐 ID {deal_id or '没有返回'}，团购 ID {group_id or '没有返回'}")
    print(f"  payAmount={info.get('payAmount')}，dealPrice={first.get('dealPrice')}，"
          f"有效期 {info.get('receiptEndDate')}，这个订单还有 {info.get('verifyCount')} 张没用")
    if deal_id in deals:
        print("  结果：编号和上面的团购列表一致，按列表设置好的团购能认出这张券。")
    elif deals:
        print("  结果：编号不在上面的团购列表里，先不要切换到云飞，把这份输出发回来。")


# ---- 5. 以前一次用掉多张 ----

def show_multiple(conn) -> None:
    print("\n五、以前走云飞、一次用掉多张券的核销")
    checked, found = 0, []
    for row in conn.execute(text(
        "SELECT id, user_id, store_id, deal_name, verified_at, meituan_raw FROM meituan_orders "
        "WHERE status = 'verified' AND meituan_raw IS NOT NULL ORDER BY id"
    )):
        raw = json.loads(row.meituan_raw) if isinstance(row.meituan_raw, str) else row.meituan_raw
        if not isinstance(raw, dict) or raw.get("platform") != "yunfei":
            continue
        checked += 1
        try:
            result = json.loads(raw.get("result") or "{}")
        except ValueError:
            result = None
        result = result if isinstance(result, dict) else {}
        used = max(int(result.get("verifyCount") or 0), len(result.get("verifiedReceiptCodes") or []))
        if used > 1:
            found.append((row, used))
    print(f"  检查了 {checked} 笔，有问题的 {len(found)} 笔。")
    for row, used in found:
        print(f"    兑换记录 {row.id}，用户 {row.user_id}，门店 #{row.store_id}，{row.deal_name}，"
              f"{str(row.verified_at)[:16]}：用掉 {used} 张，只发了 1 张卡，要补 {used - 1} 张。")


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--store", type=int, default=1)
    parser.add_argument("--shop")
    parser.add_argument("--code")
    parser.add_argument("--platform", choices=["meituan", "douyin"], default="meituan")
    args = parser.parse_args()
    platform = 2 if args.platform == "douyin" else 1

    if not (settings.yunfei_app_id and settings.yunfei_app_secret):
        sys.exit("服务器还没有配置云飞的 App ID 和密钥。")
    if engine.dialect.name == "sqlite" and not Path(engine.url.database or "").is_file():
        sys.exit(f"找不到数据库文件 {engine.url.database}。请先进入后端目录再运行。")

    print(f"云飞门店核对，{datetime.now():%Y-%m-%d %H:%M}。只读，没有核销券，没有修改任何数据。")
    with engine.connect() as conn:
        if engine.dialect.name == "sqlite":
            conn.execute(text("PRAGMA query_only = ON"))
        # 旧版两个平台共用一个通道，云飞门店 ID 存在 meituan_shop_id 里
        split = "yunfei_shop_id" in columns("stores")
        shop_field, douyin_field = (
            ("yunfei_shop_id", "douyin_coupon_provider") if split else ("meituan_shop_id", "coupon_provider"))
        store = conn.execute(text(
            f"SELECT name, coupon_provider, {douyin_field} AS douyin_provider, {shop_field} AS shop_id "
            "FROM stores WHERE id = :id"), {"id": args.store}).first()
        if store is None:
            sys.exit(f"没有门店 #{args.store}。")
        usable = split or store.coupon_provider == "yunfei"
        shop_id = (args.shop or (store.shop_id if usable else "") or "").strip()
        if not shop_id:
            sys.exit("这家店还没有保存云飞门店 ID，请加上 --shop。")
        meituan = "云飞" if store.coupon_provider == "yunfei" else "云老板"
        douyin = "云飞" if store.douyin_provider == "yunfei" else "抖音官方" if use_douyin_official() else "云老板"
        print(f"门店 #{args.store} {store.name}，查询用的云飞门店 ID {shop_id}")
        print(f"后台现在的核销通道：美团走{meituan}，抖音走{douyin}")

        with httpx.Client(timeout=max(settings.yunfei_timeout_ms / 1000, 15)) as client:
            auth = attempt("登录云飞", lambda: call(client, "oauth/token", {
                "appId": settings.yunfei_app_id.strip(), "appSecret": settings.yunfei_app_secret.strip()}))
            token = ((auth or {}).get("data") or {}).get("accessToken")
            if not token:
                sys.exit("登录云飞没有成功，后面的没有查。")
            show_balance(client, token)
            show_authorization(client, token, shop_id)
            deals = show_deals(client, token, conn, args.store, shop_id, platform)
            if platform == 1:
                show_recent(conn, args.store, deals)
            if args.code:
                show_coupon(client, token, shop_id, platform, args.code.strip(), deals)
        show_multiple(conn)
    print("\n核对结束。")


if __name__ == "__main__":
    main()
