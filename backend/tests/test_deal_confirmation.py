"""团购先由店长确认再兑换、美团和抖音分开设置通道、从云飞同步团购（全部使用虚构数据）。"""

import asyncio
import json
from datetime import datetime, time, timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import admin, exchange
from app.core import redis_client
from app.db.session import Base, take_sqlite_write_lock
from app.models import (
    AdminUser, MeituanDealMapping, MeituanOrder, MeituanOrderStatus, PendingDealMapping, PeriodCard,
    RewardType, Store, User, WaitingRedemption,
)
from app.services import deal_sync, schema_migrate, waiting_redemption, yunfei
from app.services.deal_mapping_service import guess_reward_from_name
from app.services.yunfei import YunfeiService

USED = ValueError("该券已核销")


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(redis_client, "_redis_client", redis_client.MemoryRedis())
    monkeypatch.setattr(waiting_redemption, "SessionLocal", Session)
    monkeypatch.setattr(deal_sync, "SessionLocal", Session)
    monkeypatch.setattr(deal_sync, "yunfei_configured", lambda: True)
    session = Session()
    session.add_all([
        Store(id=1, name="知行岛自习室（东街店）", status=1, meituan_shop_id="111",
              open_time=time(7), close_time=time(23)),
        Store(id=2, name="知行岛自习室（西街店）", status=1, coupon_provider="yunfei",
              douyin_coupon_provider="yunfei", yunfei_shop_id="222"),
        User(id=1, openid="deal-1"), User(id=2, openid="deal-2"),
        AdminUser(id=1, username="hq", password_hash="x", role="hq", status=1),
        AdminUser(id=2, username="mgr", password_hash="x", role="store", store_id=1, status=1),
    ])
    session.commit()
    yield session
    session.close()
    engine.dispose()


def _hq(db):
    return db.get(AdminUser, 1)


def _mapping(db, deal_id, name, value=30, kind=RewardType.month_pass, **extra):
    row = MeituanDealMapping(deal_id=deal_id, deal_name=name, reward_type=kind, reward_value=value,
                             **{"platform": 1, "is_active": 1, **extra})
    db.add(row)
    db.commit()
    return row


class Platform:
    """假的团购平台：记录请求走了哪个通道，以及实际核销了几次。"""

    def __init__(self, deal_id="D1", title="暑期畅学卡", prepare=None, consume=None):
        self.prepared = {"ticketInfo": "t", "ticketName": title, "ticketData": {"dealId": deal_id}}
        self.prepare = AsyncMock(side_effect=prepare or (lambda *a, **k: (self.prepared, None)))
        self.consume = AsyncMock(side_effect=consume or (lambda *a, **k: "true"))

    def __enter__(self):
        self.patches = [patch.object(exchange, "_prepare", self.prepare),
                        patch.object(exchange, "_consume", self.consume)]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *_):
        for p in self.patches:
            p.stop()

    def redeem(self, db, code="100000000001", user=1, store=1, platform=1):
        route = exchange.exchange_douyin if platform == 2 else exchange.exchange_meituan
        try:
            return 200, asyncio.run(route(code, store, db.get(User, user), db)).data
        except HTTPException as exc:
            return exc.status_code, exc.detail


def _deal(deal_id, title, group_id=None, on_sale=True, is_voucher=False, price="19.9"):
    return {"deal_id": deal_id, "group_id": group_id, "title": title, "price": price,
            "on_sale": on_sale, "is_voucher": is_voucher}


def _yunfei(*deals, name="云飞东街店", error=None):
    return patch.object(YunfeiService, "list_deals", AsyncMock(return_value=(name, list(deals)), side_effect=error))


def _pending(db):
    return {r.deal_id: r for r in db.scalars(
        select(PendingDealMapping).where(PendingDealMapping.status == "pending"))}


def _resolve(db, pending, **body):
    """店长点确认，并像线上一样在响应后执行自动兑换。"""
    background = BackgroundTasks()
    result = admin.resolve_pending_deal_mapping(
        pending.id, admin.PendingDealResolveRequest(**body), background, _hq(db), db)
    asyncio.run(background())
    db.expire_all()
    return result.data


# ---- 没确认的团购 ----

def test_new_deal_is_not_consumed_until_the_manager_confirms(db):
    with Platform(title="月卡 60天") as p:
        status, detail = p.redeem(db)
        assert status == 400 and "店长确认" in detail and "没有核销" in detail
        assert p.consume.await_count == 0
        assert db.scalar(select(func.count(PeriodCard.id))) == 0
        assert db.scalar(select(func.count(MeituanDealMapping.id))) == 0
        assert db.scalar(select(func.count(MeituanOrder.id))) == 0

        p.redeem(db)
        assert db.scalar(select(func.count(WaitingRedemption.id))) == 1, "重复提交不重复登记"
        assert p.redeem(db, user=2)[0] == 409, "别人不能抢走等待中的券"

        item, = admin.list_pending_deal_mappings(1, None, _hq(db), db).data
        assert (item["suggested_reward_type"], item["suggested_reward_value"]) == ("month_pass", 60)
        assert item["waiting_count"] == 1

        # 名称只是预填，以店长填的为准
        _resolve(db, _pending(db)["D1"], reward_type="month_pass", reward_value=45)
        assert p.consume.await_count == 1

    card = db.scalar(select(PeriodCard))
    assert (card.user_id, card.card_type.value, card.total_sessions) == (1, "monthly", 45)
    assert db.scalar(select(MeituanDealMapping.reward_value)) == 45
    assert db.scalar(select(WaitingRedemption.status)) == "done"
    assert exchange.exchange_records(True, db.get(User, 1), db).data[0]["status"] == "verified"


def test_waiting_coupon_only_appears_when_the_client_asks(db):
    with Platform() as p:
        p.redeem(db)
    assert exchange.exchange_records(False, db.get(User, 1), db).data == []
    item, = exchange.exchange_records(True, db.get(User, 1), db).data
    assert item["status"] == "waiting"


def test_confirm_requires_a_card_type(db):
    with Platform() as p:
        p.redeem(db)
        assert _pending(db)["D1"].suggested_reward_type is None, "认不出的名称不预填"
        with pytest.raises(HTTPException) as err:
            _resolve(db, _pending(db)["D1"])
        assert err.value.status_code == 400
        assert p.consume.await_count == 0


def test_refunded_coupon_stops_after_three_tries(db):
    with Platform() as p:
        p.redeem(db)
        p.prepare.side_effect = ValueError("券已退款")
        _resolve(db, _pending(db)["D1"], reward_type="hours", reward_value=4)
        for _ in range(3):
            waiting_redemption.redeem_waiting()
        assert p.prepare.await_count == 4
    db.expire_all()
    row = db.scalar(select(WaitingRedemption))
    assert (row.status, row.message) == ("failed", "券已退款")


def test_platform_outage_keeps_the_coupon_waiting(db):
    with Platform() as p:
        p.redeem(db)
        p.prepare.side_effect = httpx.ConnectError("断网")
        _resolve(db, _pending(db)["D1"], reward_type="hours", reward_value=4)
        for _ in range(4):
            waiting_redemption.redeem_waiting()
        p.prepare.side_effect = lambda *a, **k: (p.prepared, None)
        assert waiting_redemption.redeem_waiting() == 1


def test_consume_timeout_during_auto_redeem_is_reissued(db):
    with Platform() as p:
        p.redeem(db)
        down = httpx.ReadTimeout("t")
        p.prepare.side_effect = [(p.prepared, None), down, USED]
        p.consume.side_effect = down
        _resolve(db, _pending(db)["D1"], reward_type="hours", reward_value=4)
        assert db.scalar(select(MeituanOrder.status)) == MeituanOrderStatus.pending
        assert waiting_redemption.redeem_waiting() == 1
        assert p.consume.await_count == 1, "平台已扣券，不能再核销一次"


def test_unconfirmed_deal_expires_after_a_week(db):
    with Platform() as p:
        p.redeem(db)
        row = db.scalar(select(WaitingRedemption))
        row.created_at = datetime.now() - timedelta(days=8)
        db.commit()
        waiting_redemption.redeem_waiting()
        db.expire_all()
        assert row.status == "expired"
        assert p.redeem(db)[0] == 400, "可以重新提交"
        assert db.scalar(select(func.count()).where(WaitingRedemption.status == "waiting")) == 1


def test_dismissed_deal_tells_the_customer_and_reopens_on_next_try(db):
    with Platform() as p, _yunfei(_deal("D1", "暑期畅学卡")):
        p.redeem(db)
        admin.dismiss_pending_deal_mapping(_pending(db)["D1"].id, None, _hq(db), db)
        assert db.scalar(select(WaitingRedemption.status)) == "failed"
        deal_sync.sync_store_deals(db, 1, 1, "999")
        assert _pending(db) == {}, "忽略过的团购不会因为同步又冒出来"
        p.redeem(db)
        assert set(_pending(db)) == {"D1"}


# ---- 平台已经扣掉的券 ----

def _consumed_order(db, **raw):
    prepared = {"ticketInfo": "t", "ticketName": "月卡 30天", "ticketData": {"dealId": "D1"}}
    db.add(MeituanOrder(user_id=1, store_id=1, coupon_code="100000000001", status=MeituanOrderStatus.pending,
                        meituan_raw={"store_id": 1, "prepared": prepared, "douyin_raw": None, **raw}))
    db.commit()


def test_consumed_coupon_is_reissued_even_if_the_mapping_was_disabled(db):
    row = _mapping(db, "D1", "月卡 30天", is_active=0)
    _consumed_order(db, mapping_id=row.id)
    with Platform(prepare=USED) as p:
        assert p.redeem(db)[0] == 200
    assert db.scalar(select(PeriodCard.total_sessions)) == 30


def test_consumed_coupon_without_mapping_keeps_its_record_until_confirmed(db):
    _consumed_order(db)
    with Platform(prepare=USED) as p:
        status, detail = p.redeem(db)
        assert status == 400 and "已在平台核销" in detail and "店长确认" in detail
        assert db.scalar(select(MeituanOrder.status)) == MeituanOrderStatus.pending
        db.scalar(select(WaitingRedemption)).created_at = datetime.now() - timedelta(days=30)
        db.commit()
        waiting_redemption.redeem_waiting()
        admin.dismiss_pending_deal_mapping(_pending(db)["D1"].id, None, _hq(db), db)
        db.expire_all()
        assert db.scalar(select(WaitingRedemption.status)) == "waiting", "已扣的券不能过期或放弃"

        p.redeem(db)
        _resolve(db, _pending(db)["D1"], reward_type="month_pass", reward_value=30)
        assert p.consume.await_count == 0
    assert db.scalar(select(MeituanOrder.status)) == MeituanOrderStatus.verified
    assert db.scalar(select(func.count(PeriodCard.id))) == 1


# ---- 限兑 ----

def test_limit_follows_the_deal_across_a_channel_switch(db):
    old = _mapping(db, "OLD", "体验券", 3, RewardType.hours, limit_per_user=1, confirmed_at=datetime.now())
    with Platform("OLD", "体验券") as p:
        assert p.redeem(db)[0] == 200
    with _yunfei(_deal("NEW", "体验券")):
        deal_sync.sync_store_deals(db, 1, 1, "999")
    item, = admin.list_pending_deal_mappings(1, None, _hq(db), db).data
    assert (item["suggestion_from"], item["suggested_reward_value"], item["suggested_limit"]) == ("existing", 3, 1)
    _resolve(db, _pending(db)["NEW"], reward_type="hours", reward_value=3, limit_per_user=1)
    with Platform("NEW", "体验券") as p:
        status, detail = p.redeem(db, code="100000000002")
        assert status == 400 and "限兑" in detail
        assert p.consume.await_count == 0
    assert db.get(MeituanDealMapping, old.id).is_active == 1, "旧编号保留，方便切回原通道"


def test_manager_can_lift_a_limit_suggested_by_the_name(db):
    row = _mapping(db, "D1", "新客专享 4小时", 4, RewardType.hours)
    listed, = admin.list_deal_mappings(1, None, _hq(db), db).data
    assert (listed["confirmed"], listed["limit_per_user"]) == (False, 1)
    admin.update_deal_mapping(row.id, admin.DealMappingUpdateRequest(reward_value=4, limit_per_user=0),
                              BackgroundTasks(), _hq(db), db)
    with Platform("D1", "新客专享 4小时") as p:
        assert [p.redeem(db, code=f"10000000000{i}")[0] for i in (1, 2)] == [200, 200]


def test_bulk_confirm_keeps_the_limit_that_was_in_effect(db):
    row = _mapping(db, "D1", "新客专享 4小时", 4, RewardType.hours)
    admin.confirm_deal_mappings(admin.DealMappingConfirmRequest(ids=[row.id]), _hq(db), db)
    assert row.confirmed_at and row.limit_per_user == 1


# ---- 美团和抖音分开设置通道 ----

def test_each_platform_uses_its_own_channel(db):
    store = db.get(Store, 1)
    store.coupon_provider, store.yunfei_shop_id = "yunfei", "999"
    for platform in (1, 2):
        _mapping(db, "D1", "月卡", platform=platform)
    with Platform("D1", "月卡") as p:
        for store_id in (1, 2):
            for platform in (1, 2):
                assert p.redeem(db, f"10000000{store_id}{platform}", store=store_id, platform=platform)[0] == 200
        used = [(c.kwargs["channel"], c.kwargs["shop_id"]) for c in p.consume.await_args_list]
    assert used == [("yunfei", "999"), ("yunlaoban", "111"), ("yunfei", "222"), ("yunfei", "222")]


def test_migration_keeps_existing_yunfei_store_on_yunfei_for_both_platforms(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    new_columns = {
        "stores": ["douyin_coupon_provider", "yunfei_shop_id"],
        "meituan_deal_mapping": ["confirmed_at", "previous_deal_id"],
        "pending_deal_mapping": ["store_id", "price", "suggestion_from", "previous_deal_id"],
    }
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE waiting_redemptions"))
        for table, columns in new_columns.items():
            for column in columns:
                conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        conn.execute(text(
            "INSERT INTO stores (id, name, status, coupon_provider, meituan_shop_id, benefits_isolated, seat_map_mode,"
            " created_at) VALUES (1, 'a', 1, NULL, '111', 0, 'legacy', '2026-01-01 00:00:00'),"
            " (2, 'b', 1, 'yunfei', '222', 0, 'legacy', '2026-01-01 00:00:00')"
        ))
    monkeypatch.setattr(schema_migrate, "engine", engine)
    with sessionmaker(bind=engine)() as session:
        for _ in range(2):
            schema_migrate.run_schema_migrations(session)
        rows = session.execute(select(
            Store.id, Store.coupon_provider, Store.douyin_coupon_provider, Store.meituan_shop_id, Store.yunfei_shop_id,
        ).order_by(Store.id)).all()
        assert [tuple(r) for r in rows] == [
            (1, None, None, "111", None), (2, "yunfei", "yunfei", "222", "222"),
        ]
        # 总部把抖音改回原通道后，重启不能再改回云飞
        session.get(Store, 2).douyin_coupon_provider = None
        session.commit()
        schema_migrate.run_schema_migrations(session)
        session.expire_all()
        assert session.get(Store, 2).douyin_coupon_provider is None
    assert "waiting_redemptions" in inspect(engine).get_table_names()
    engine.dispose()


# ---- 同步 ----

def test_sync_lists_only_deals_the_store_must_confirm(db):
    _mapping(db, "OK", "周卡", 7, RewardType.week_pass)
    _mapping(db, "GROUP-9", "旧名称", 60)
    deals = (
        _deal("OK", "周卡"), _deal("N1", "开业特惠", group_id="GROUP-9"), _deal("N2", "季卡 送30天"),
        _deal("N3", "4小时卡"), _deal("END", "下架月卡", on_sale=False), _deal("CASH", "50元代金券", is_voucher=True),
        _deal("OTHER", "西街店日卡"),
    )
    with _yunfei(*deals):
        result = deal_sync.sync_store_deals(db, 1, 1, "999")
        again = deal_sync.sync_store_deals(db, 1, 1, "999")
    assert (result["added"], result["pending"], result["on_sale"]) == (3, 3, 4)
    assert (again["added"], again["pending"]) == (0, 3)
    rows = {k: (r.suggestion_from, r.suggested_reward_value) for k, r in _pending(db).items()}
    assert rows == {"N1": ("existing", 60), "N2": (None, None), "N3": ("name", 4)}
    assert db.scalar(select(func.count(MeituanDealMapping.id))) == 2, "同步不会自己生成映射"


def test_ended_deal_leaves_the_list_unless_someone_is_waiting(db):
    with _yunfei(_deal("A", "月卡"), _deal("B", "周卡")):
        deal_sync.sync_store_deals(db, 1, 1, "999")
    with Platform("A", "月卡") as p:
        p.redeem(db)
    with _yunfei(_deal("A", "月卡", on_sale=False), _deal("B", "周卡", on_sale=False)):
        deal_sync.sync_store_deals(db, 1, 1, "999")
    assert set(_pending(db)) == {"A"}


@pytest.mark.parametrize("reply", [[], ValueError("美团还没有授权"), httpx.ConnectError("断网")])
def test_failed_sync_changes_nothing(db, reply):
    with _yunfei(_deal("A", "月卡")):
        deal_sync.sync_store_deals(db, 1, 1, "999")
    with _yunfei(error=reply or None), pytest.raises(ValueError):
        deal_sync.sync_store_deals(db, 1, 1, "999")
    assert set(_pending(db)) == {"A"}


def test_same_deal_in_two_stores_is_confirmed_once_by_hq(db):
    with _yunfei(_deal("A", "月卡")):
        for store_id in (1, 2):
            deal_sync.sync_store_deals(db, store_id, 1, "x")
    item, = admin.list_pending_deal_mappings(1, None, _hq(db), db).data
    assert len(item["store_names"]) == 2 and item["suggested_store_id"] is None
    manager = db.get(AdminUser, 2)
    own, = admin.list_pending_deal_mappings(1, None, manager, db).data
    assert own["suggested_store_id"] == 1 and len(own["store_names"]) == 1
    _resolve(db, db.get(PendingDealMapping, item["id"]), reward_type="month_pass", reward_value=30)
    assert _pending(db) == {}


def test_store_manager_cannot_touch_other_stores(db):
    with _yunfei(_deal("A", "月卡")):
        deal_sync.sync_store_deals(db, 2, 1, "x")
    manager, row = db.get(AdminUser, 2), _pending(db)["A"]
    assert admin.list_pending_deal_mappings(1, None, manager, db).data == []
    calls = [
        lambda: admin.dismiss_pending_deal_mapping(row.id, None, manager, db),
        lambda: admin.sync_deal_mappings(admin.DealSyncRequest(store_id=2), manager, db),
        lambda: admin.resolve_pending_deal_mapping(
            row.id, admin.PendingDealResolveRequest(store_id=2, reward_type="hours", reward_value=1),
            BackgroundTasks(), manager, db),
        lambda: admin.confirm_deal_mappings(
            admin.DealMappingConfirmRequest(ids=[_mapping(db, "Z", "月卡", store_id=2).id]), manager, db),
    ]
    for call in calls:
        with pytest.raises(HTTPException):
            call()
    assert set(_pending(db)) == {"A"}


def test_sync_covers_douyin_only_when_the_store_uses_yunfei_for_it(db):
    db.get(Store, 1).yunfei_shop_id = "999"
    db.commit()
    with _yunfei(_deal("A", "月卡")) as listed:
        rows = admin.sync_deal_mappings(admin.DealSyncRequest(), _hq(db), db).data
    assert [(r["store_id"], r["platform"]) for r in rows] == [(1, 1), (2, 1), (2, 2)]
    assert [c.args for c in listed.await_args_list] == [("999", 1), ("222", 1), ("222", 2)]


# ---- 切换到云飞 ----

def _save_store(db, **body):
    data = admin.update_store_admin(1, admin.AdminStoreUpdateRequest(**body), _hq(db), db).data
    db.expire_all()
    return data


def test_switch_to_yunfei_waits_until_every_deal_is_confirmed(db):
    _mapping(db, "OLD", "月卡 30天")
    with _yunfei(_deal("NEW", "月卡 30天")):
        saved = _save_store(db, coupon_provider="yunfei", yunfei_shop_id=" 999 ", wifi_name="新WiFi")
        assert saved["coupon_provider"] is None and "没有切换" in saved["notice"] and "云飞东街店" in saved["notice"]
        assert (saved["yunfei_shop_id"], saved["wifi_name"]) == ("999", "新WiFi")
        _resolve(db, _pending(db)["NEW"], reward_type="month_pass", reward_value=30)
        saved = _save_store(db, coupon_provider="yunfei", yunfei_shop_id="999")
    assert saved["coupon_provider"] == "yunfei" and "已改用云飞" in saved["notice"]
    assert (saved["douyin_coupon_provider"], saved["meituan_shop_id"]) == (None, "111"), "抖音不受影响"
    assert _save_store(db, coupon_provider="yunfei", yunfei_shop_id="999", wifi_name="b")["notice"] is None
    assert _save_store(db, coupon_provider="")["coupon_provider"] is None, "可以随时切回"


def test_switch_is_refused_when_yunfei_cannot_be_read(db):
    with _yunfei(error=ValueError("云飞门店“云飞东街店”的美团还没有授权，或授权已过期")):
        saved = _save_store(db, coupon_provider="yunfei", yunfei_shop_id="999")
    assert saved["coupon_provider"] is None and "还没有授权" in saved["notice"]


def test_changing_the_id_of_a_store_in_use_is_checked_first(db):
    store = db.get(Store, 1)
    store.coupon_provider, store.yunfei_shop_id = "yunfei", "999"
    db.commit()
    with _yunfei(error=ValueError("云飞里没有找到门店 ID 998")):
        saved = _save_store(db, coupon_provider="yunfei", yunfei_shop_id="998")
    assert (saved["coupon_provider"], saved["yunfei_shop_id"]) == ("yunfei", "999")


@pytest.mark.parametrize("body, reason", [
    ({"coupon_provider": "yunfei"}, "请填写云飞门店 ID"),
    ({"yunfei_shop_id": "222"}, "已用于"),
    ({"douyin_coupon_provider": "other"}, "仅支持"),
])
def test_bad_channel_settings_are_rejected(db, body, reason):
    with pytest.raises(HTTPException) as err:
        _save_store(db, **body)
    assert reason in err.value.detail


# ---- 云飞接口 ----

def _yunfei_server(poi, pages):
    calls = []

    def handler(request):
        import json
        path, body = request.url.path, json.loads(request.content or b"{}")
        calls.append((path.rsplit("/", 1)[-1], body))
        if path.endswith("pageQueryPoiList"):
            return httpx.Response(200, json={"code": 200, "data": poi})
        return httpx.Response(200, json={"code": 200, **pages[min(len(calls) - 2, len(pages) - 1)]})

    real = httpx.AsyncClient
    return calls, patch.object(yunfei.httpx, "AsyncClient",
                               lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def _list_deals(poi, pages, platform=1):
    calls, client = _yunfei_server(poi, pages)
    with client, patch.object(YunfeiService, "_get_access_token", AsyncMock(return_value="tok")), \
         patch.object(yunfei.asyncio, "sleep", AsyncMock()):
        return calls, asyncio.run(YunfeiService.list_deals("999", platform))


POI = [{"opPoiId": "999", "name": "东街", "authorizePlatforms": [{"platform": "MEITUAN", "status": 1}]}]


def test_deal_list_reads_every_page_and_normalizes(db):
    poi = [{**POI[0], "authorizePlatforms": [{"platform": yunfei._platform_name(p), "status": 1} for p in (1, 2)]}]
    first = {"dealId": 1, "dealGroupId": 9, "title": " 月卡 ", "price": 99, "saleStatus": 2, "dealType": 1}
    second = {"dealId": 2, "title": "代金券", "saleStatus": 3, "dealType": 2}
    _, (name, deals) = _list_deals(poi, [{"data": [first], "count": 2}, {"data": [second], "count": 2}])
    assert name == "东街"
    assert deals == [
        {"deal_id": "1", "group_id": "9", "title": "月卡", "price": 99, "on_sale": True, "is_voucher": False},
        {"deal_id": "2", "group_id": None, "title": "代金券", "price": None, "on_sale": False, "is_voucher": True},
    ]
    calls, (_, deals) = _list_deals(poi, [{"data": [{"skuId": 1, "title": "a"}], "nextCursor": "c2"},
                                          {"data": [{"skuId": 2, "title": "b"}], "nextCursor": None}], platform=2)
    assert [d["deal_id"] for d in deals] == ["1", "2"] and calls[2][1]["cursor"] == "c2"


def test_first_sync_is_retried_once_when_yunfei_is_still_loading(db):
    poi = [{**POI[0], "authorizePlatforms": [{"platform": yunfei._platform_name(1), "status": 1}]}]
    calls, (_, deals) = _list_deals(poi, [{"data": [], "count": 0}, {"data": [{"dealId": 1, "title": "a"}], "count": 1}])
    assert len(deals) == 1 and len(calls) == 3


@pytest.mark.parametrize("poi, reason", [([], "没有找到"), ([{**POI[0], "authorizePlatforms": []}], "没有授权")])
def test_wrong_or_unauthorized_store_is_reported(db, poi, reason):
    with pytest.raises(ValueError, match=reason):
        _list_deals(poi, [{"data": []}])


# ---- 名称只用来预填 ----

@pytest.mark.parametrize("title, expected", [
    ("4小时体验卡（90天内有效）", (RewardType.hours, 4)),
    ("月卡", (RewardType.month_pass, 30)),
    ("十次卡", (RewardType.session, 10)),
    ("月卡 加赠3天", None), ("季卡 送30天", None), ("30天内任选10天", None), ("两周年庆日卡", None),
    ("半日卡", None), ("包月", None), ("次卡", None), ("", None), (None, None),
])
def test_uncertain_names_give_no_suggestion(title, expected):
    assert guess_reward_from_name(title) == expected


# ---- 提前建好的团购 ----

def _create(db, admin_id=1, **body):
    background = BackgroundTasks()
    admin.create_deal_mapping(
        admin.DealMappingCreateRequest(**{"reward_type": "month_pass", "reward_value": 45, **body}),
        background, db.get(AdminUser, admin_id), db)
    asyncio.run(background())
    db.expire_all()


@pytest.mark.parametrize("platform", [1, 2])
def test_prebuilt_deal_is_redeemed_without_any_confirmation(db, platform):
    _create(db, deal_id=" D1 ", deal_name="月卡", platform=platform)
    assert admin.list_deal_mappings(platform, None, _hq(db), db).data[0]["confirmed"] is True
    with Platform("D1", "月卡 加赠3天") as p:
        assert p.redeem(db, platform=platform)[0] == 200
        assert p.consume.await_count == 1
    assert db.scalar(select(PeriodCard.total_sessions)) == 45
    assert _pending(db) == {} and db.scalar(select(func.count(WaitingRedemption.id))) == 0


def test_creating_a_deal_by_hand_redeems_the_coupon_already_waiting(db):
    with Platform("D1", "月卡") as p:
        p.redeem(db)
        _create(db, deal_id="D1", deal_name="月卡")
        assert p.consume.await_count == 1
    assert _pending(db) == {}


@pytest.mark.parametrize("platform, field", [(1, "dealGroupId"), (2, "product_id")])
def test_prebuilt_deal_accepts_the_product_id_shown_to_merchants(db, platform, field):
    _create(db, deal_id="P1", deal_name="月卡", platform=platform, limit_per_user=1)
    with Platform("SKU1", "月卡") as p:
        p.prepared["ticketData"][field] = "P1"
        assert p.redeem(db, platform=platform)[0] == 200
        assert "限兑" in p.redeem(db, code="100000000002", platform=platform)[1]
    mapping = db.scalar(select(MeituanDealMapping))
    assert (mapping.deal_id, mapping.previous_deal_id, mapping.reward_value) == ("SKU1", "P1", 45)
    # 同一个商品的另一个套餐不能跟着发同一张卡
    with Platform("SKU2", "季卡") as p:
        p.prepared["ticketData"][field] = "P1"
        assert "店长确认" in p.redeem(db, code="100000000003", user=2, platform=platform)[1]


def test_product_id_is_not_reused_when_the_package_looks_different(db):
    _create(db, deal_id="P1", deal_name="月卡 30天", reward_value=30)
    with Platform("SKU2", "季卡 90天") as p:
        p.prepared["ticketData"]["dealGroupId"] = "P1"
        assert "店长确认" in p.redeem(db)[1]
        assert p.consume.await_count == 0


def test_sync_recognizes_prebuilt_deals_and_lists_upcoming_ones(db):
    _create(db, deal_id="P1", deal_name="月卡")
    _create(db, deal_id="P2", deal_name="套餐")
    with _yunfei(_deal("S1", "月卡", group_id="P1"), _deal("S2", "套餐 A", group_id="P2"),
                 _deal("S3", "套餐 B", group_id="P2")):
        deal_sync.sync_store_deals(db, 1, 1, "999")
    assert set(_pending(db)) == {"S2", "S3"}, "一个团购有几个套餐时要分别设置"
    upcoming = YunfeiService._normalize_deal({"dealId": 5, "title": "新品", "saleStatus": 1})
    assert upcoming["on_sale"] is True


# ---- 云飞核销 ----

def _yunfei_api(*replies):
    """依次返回给定结果的假云飞，记录每次请求。"""
    calls, queue = [], list(replies)

    def handler(request):
        if request.url.path.endswith("oauth/token"):
            token = f"t{sum(c[0] == 'token' for c in calls) + 1}"
            calls.append(("token", None))
            return httpx.Response(200, json={"code": 200, "data": {"accessToken": token, "expiresIn": 2592000}})
        calls.append((request.url.params["access_token"], json.loads(request.content)))
        return httpx.Response(200, json=queue.pop(0))

    real = httpx.AsyncClient
    return calls, patch.object(yunfei.httpx, "AsyncClient",
                               lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


@pytest.fixture()
def yunfei_token(monkeypatch):
    monkeypatch.setattr(yunfei, "_token_cache", {"access_token": "", "expires_at": 0.0})
    monkeypatch.setattr(yunfei, "yunfei_configured", lambda: True)


def test_one_code_uses_only_one_coupon_of_a_multi_coupon_order(yunfei_token):
    # verifyCount 是同一订单里还没用的张数，不能原样拿去核销
    data = {"dealId": 1, "dealTitle": "月卡", "receiptCode": "c1", "verifyCount": 3}
    calls, api = _yunfei_api({"code": 200, "data": data}, {"code": 200, "data": {**data, "verifyCount": 1}})
    with api:
        prepared = asyncio.run(YunfeiService.prepare(1, "c1", "222"))
        asyncio.run(YunfeiService.consume(1, "c1", prepared))
    assert [(body["type"], body.get("verifyCount")) for _, body in calls[1:]] == [("1", None), ("2", 1)]


def test_expired_yunfei_token_is_renewed_once(yunfei_token):
    expired = {"code": 11004, "msg": "token已失效"}
    good = {"code": 200, "data": {"dealId": 1, "receiptCode": "c1"}}
    calls, api = _yunfei_api(expired, good)
    with api:
        asyncio.run(YunfeiService.prepare(1, "c1", "222"))
    assert [c[0] for c in calls] == ["token", "t1", "token", "t2"]

    calls, api = _yunfei_api(expired, expired)
    with api, pytest.raises(ValueError, match="token已失效"):
        asyncio.run(YunfeiService.prepare(1, "c1", "222"))


def test_deal_settings_are_saved_one_at_a_time(db):
    body = {"deal_id": "D1", "deal_name": "月卡", "reward_type": "month_pass", "reward_value": 30, "platform": 1}
    with redis_client.RedisLock(waiting_redemption.PENDING_LOCK), patch.object(redis_client.time, "sleep"), \
            patch.object(redis_client.time, "monotonic", side_effect=[0, 9]), pytest.raises(HTTPException) as busy:
        admin.create_deal_mapping(admin.DealMappingCreateRequest(**body), BackgroundTasks(), _hq(db), db)
    assert busy.value.status_code == 409

    with Platform() as p:
        p.redeem(db)
        pending = _pending(db)["D1"]
        _resolve(db, pending, reward_type="month_pass", reward_value=30)
        with pytest.raises(HTTPException) as done:
            _resolve(db, pending, reward_type="month_pass", reward_value=30)
    assert done.value.status_code == 404
    assert db.scalar(select(func.count(MeituanDealMapping.id))) == 1


# ---- 线上的 SQLite 文件库：请求团购平台时不能占着写锁 ----

def test_nobody_waits_while_a_platform_is_slow(db, tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'live.db'}", connect_args={"check_same_thread": False, "timeout": 0})
    event.listen(engine, "before_execute", take_sqlite_write_lock)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(waiting_redemption, "SessionLocal", Session)
    monkeypatch.setattr(deal_sync, "SessionLocal", Session)
    checked = []

    def write(step):
        with Session() as other:
            other.get(Store, 1).address = f"{step}{len(checked)}"
            other.commit()
        checked.append(step)

    with Session() as live:
        live.add_all([
            Store(id=1, name="知行岛自习室（东街店）", status=1, meituan_shop_id="111", yunfei_shop_id="222"),
            User(id=1, openid="live"), AdminUser(id=1, username="hq", password_hash="x", role="hq", status=1),
        ])
        live.commit()
        prepared = {"ticketInfo": "t", "ticketName": "月卡", "ticketData": {"dealId": "D1"}}

        async def list_deals(*_):
            write("list")
            return "云飞东街店", [_deal("D1", "月卡")]

        with patch.object(YunfeiService, "list_deals", list_deals), Platform(
            prepare=lambda *a, **k: (write("prepare"), (prepared, None))[1],
            consume=lambda *a, **k: (write("consume"), "true")[1],
        ) as p:
            assert p.redeem(live)[0] == 400
            deal_sync.sync_all_deals()
            _resolve(live, _pending(live)["D1"], reward_type="month_pass", reward_value=30)
            assert p.redeem(live, code="100000000002")[0] == 200
            body = admin.AdminStoreUpdateRequest(coupon_provider="yunfei")
            assert admin.update_store_admin(1, body, _hq(live), live).data["coupon_provider"] == "yunfei"
        assert live.scalar(select(func.count(PeriodCard.id))) == 2
    engine.dispose()
    assert checked == ["prepare", "list", "prepare", "consume", "prepare", "consume", "list"]
