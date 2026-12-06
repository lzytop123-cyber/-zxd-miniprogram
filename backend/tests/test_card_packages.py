"""独立小程序套餐商品（多档小时卡/次卡/期限卡、独立可分次开关）单元测试。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.admin_role_guard import _is_hard_denied
from app.api.deps import get_current_admin, get_current_user
from app.db.session import Base, get_db
from app.main import app
from app.models import (
    AdminUser,
    BillType,
    CardPackage,
    CardPurchaseOrder,
    CardType,
    PeriodCard,
    PricingRule,
    Store,
    User,
)
from app.services.admin_permissions import module_for_admin_path
from app.services.business import calc_price
from app.services.card_service import (
    backfill_card_packages_from_pricing,
    consume_period_card,
    hourly_allows_multi_booking,
    refund_period_card_consume,
)


@pytest.fixture()
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_store_and_users(db):
    store1 = Store(name="长风店", status=1)
    store2 = Store(name="理工大店", status=1)
    db.add_all([store1, store2])
    db.flush()

    # 预约按小时单价规则：15元/小时
    db.add(
        PricingRule(
            store_id=store1.id,
            bill_type=BillType.hourly,
            seat_type="standard",
            price=Decimal("15.00"),
            min_hours=2,
            max_hours=24,
            remark="按小时单价",
            sort_order=0,
            is_active=1,
        )
    )
    # 存量月卡规则（用于验证迁移）
    db.add(
        PricingRule(
            store_id=store1.id,
            bill_type=BillType.monthly,
            seat_type="standard",
            price=Decimal("498.00"),
            valid_days=30,
            remark="30天通坐月卡",
            sort_order=5,
            is_active=1,
        )
    )

    user = User(
        openid="openid_pkg_test_1",
        nickname="备考小王",
        balance=Decimal("1000.00"),
    )
    hq_admin = AdminUser(
        username="hq_pkg_test",
        password_hash="x",
        name="总部测试",
        role="hq",
        status=1,
    )
    db.add_all([user, hq_admin])
    db.commit()
    return store1, store2, user, hq_admin


@pytest.fixture()
def client_ctx(db_session, monkeypatch):
    import app.api.admin_role_guard as guard_mod

    store1, store2, user, hq_admin = _seed_store_and_users(db_session)
    monkeypatch.setattr(guard_mod, "_load_admin", lambda _req: hq_admin)

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_current_admin] = lambda: hq_admin
    client = TestClient(app)
    try:
        yield client, db_session, store1, store2, user, hq_admin
    finally:
        app.dependency_overrides.clear()


def test_backfill_from_pricing_is_idempotent(db_session):
    store1, _, _, _ = _seed_store_and_users(db_session)

    migrated = backfill_card_packages_from_pricing(db_session)
    db_session.commit()
    assert migrated == 1  # 仅迁移 monthly，不迁移 hourly 预约单价

    pkgs = db_session.scalars(select(CardPackage).where(CardPackage.store_id == store1.id)).all()
    assert len(pkgs) == 1
    assert pkgs[0].card_type == CardType.monthly
    assert pkgs[0].price == Decimal("498.00")
    assert pkgs[0].quota_value == 30
    assert pkgs[0].valid_days == 180

    # 二次调用幂等
    assert backfill_card_packages_from_pricing(db_session) == 0


def test_multi_tier_hourly_packages_and_independent_multi_use_switch(client_ctx):
    client, db, store1, _, user, _ = client_ctx

    # 1. 创建 4h 一次性、10h 可分次、50h 可分次、30次卡
    r4 = client.post(
        f"/api/admin/stores/{store1.id}/card-packages",
        json={
            "name": "4小时畅学卡",
            "card_type": "hourly",
            "price": 39,
            "original_price": 60,
            "quota_value": 4,
            "valid_days": 90,
            "allow_multi_use": False,
            "badge": "体验推荐",
            "remark": "一次核销",
            "sort_order": 1,
        },
    )
    assert r4.status_code == 200
    pkg4_id = r4.json()["data"]["id"]

    r10 = client.post(
        f"/api/admin/stores/{store1.id}/card-packages",
        json={
            "name": "10小时分次卡",
            "card_type": "hourly",
            "price": 99,
            "quota_value": 10,
            "valid_days": 90,
            "allow_multi_use": True,
            "badge": "可分次",
            "sort_order": 2,
        },
    )
    assert r10.status_code == 200
    pkg10_id = r10.json()["data"]["id"]

    r50 = client.post(
        f"/api/admin/stores/{store1.id}/card-packages",
        json={
            "name": "50小时分次卡",
            "card_type": "hourly",
            "price": 299,
            "quota_value": 50,
            "valid_days": 180,
            "allow_multi_use": True,
            "sort_order": 3,
        },
    )
    assert r50.status_code == 200

    # 2. 按小时预约单价完全不受套餐影响（仍为 15 * 3 = 45）
    booking_price, hourly_rule = calc_price(db, store1.id, BillType.hourly, Decimal("3"))
    assert booking_price == Decimal("45.00")
    assert hourly_rule.price == Decimal("15.00")

    # 3. 小程序拉取套餐列表包含全部 3 档小时卡及明确开关
    res_list = client.get(f"/api/card/packages?store_id={store1.id}")
    assert res_list.status_code == 200
    items = res_list.json()["data"]["items"]
    assert [it["name"] for it in items] == ["4小时畅学卡", "10小时分次卡", "50小时分次卡"]
    assert items[0]["allow_multi_use"] is False
    assert items[0]["original_price"] == 60.0
    assert items[1]["allow_multi_use"] is True
    assert items[1]["hours"] == 10
    assert items[2]["valid_days"] == 180

    # 4. 购买 10 小时可分次卡（余额支付）
    buy10 = client.post(
        "/api/card/purchase",
        json={"store_id": store1.id, "package_id": pkg10_id, "pay_type": "balance"},
    )
    assert buy10.status_code == 200
    buy10_data = buy10.json()["data"]
    assert buy10_data["card_name"] == "10小时分次卡"
    assert buy10_data["card_type"] == "hourly"
    assert buy10_data["hours"] == 10.0
    assert buy10_data["allow_multi_use"] is True

    card10 = db.get(PeriodCard, buy10_data["card_id"])
    assert card10 is not None
    assert card10.allow_multi_use == 1
    assert hourly_allows_multi_booking(card10) is True
    assert card10.total_hours == Decimal("10.0")
    assert card10.end_date == date.today() + timedelta(days=89)

    # 消费 3 小时：10h 可分次卡仅扣 3h，剩余 7h 且保持有效
    t0 = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
    t1 = t0 + timedelta(hours=3)
    consume_period_card(db, card10, BillType.hourly, t0, t1, store1.id)
    assert card10.remaining_hours == Decimal("7.0")
    assert card10.status == 1

    # 取消回滚：恢复到 10h
    refund_period_card_consume(card10, BillType.hourly, t0, t1)
    assert card10.remaining_hours == Decimal("10.0")
    assert card10.status == 1

    # 5. 购买 4 小时一次性卡（余额支付）
    buy4 = client.post(
        "/api/card/purchase",
        json={"store_id": store1.id, "package_id": pkg4_id, "pay_type": "balance"},
    )
    assert buy4.status_code == 200
    buy4_data = buy4.json()["data"]
    assert buy4_data["allow_multi_use"] is False
    card4 = db.get(PeriodCard, buy4_data["card_id"])
    assert card4.allow_multi_use == 0
    assert hourly_allows_multi_booking(card4) is False

    # 消费 3 小时：4h 一次性卡核销后整张失效
    consume_period_card(db, card4, BillType.hourly, t0, t1, store1.id)
    assert card4.remaining_hours == Decimal("0")
    assert card4.status == 0

    # 取消回滚：恢复到 4h 且有效
    refund_period_card_consume(card4, BillType.hourly, t0, t1)
    assert card4.remaining_hours == Decimal("4.0")
    assert card4.status == 1

    # 6. /user/cards 返回 allow_multi_use 字段
    cards_res = client.get("/api/user/cards")
    assert cards_res.status_code == 200
    by_id = {c["id"]: c for c in cards_res.json()["data"]}
    assert by_id[card10.id]["allow_multi_use"] is True
    assert by_id[card4.id]["allow_multi_use"] is False

    # 7. 删除已售出的套餐不会报错，且订单仍保留 package_name 快照
    del_res = client.delete(f"/api/admin/card-packages/{pkg4_id}")
    assert del_res.status_code == 200
    orders_res = client.get("/api/admin/card-purchase-orders")
    assert orders_res.status_code == 200
    labels = [o["bill_type_label"] for o in orders_res.json()["data"]["items"]]
    assert "4小时畅学卡" in labels
    assert "10小时分次卡" in labels


def test_template_import_copy_and_legacy_bill_type_purchase(client_ctx):
    client, db, store1, store2, _, _ = client_ctx

    # 1. 一键导入部分标准模板（4h、50h、10次）
    imp = client.post(
        f"/api/admin/stores/{store1.id}/card-packages/import-templates",
        json={"keys": ["hourly_4", "hourly_50", "session_10"], "is_active": 1},
    )
    assert imp.status_code == 200
    assert imp.json()["data"] == {"added": 3, "updated": 0, "skipped": 0}

    # 重复导入自动跳过
    imp2 = client.post(
        f"/api/admin/stores/{store1.id}/card-packages/import-templates",
        json={"keys": ["hourly_4", "hourly_50"], "is_active": 1},
    )
    assert imp2.status_code == 200
    assert imp2.json()["data"] == {"added": 0, "updated": 0, "skipped": 2}

    # 2. 复制到分店
    cp = client.post(
        f"/api/admin/stores/{store1.id}/card-packages/copy-to/{store2.id}",
        json={"overwrite": False},
    )
    assert cp.status_code == 200
    assert cp.json()["data"] == {"added": 3, "updated": 0}

    s2_pkgs = client.get(f"/api/card/packages?store_id={store2.id}").json()["data"]["items"]
    assert len(s2_pkgs) == 3

    # 3. 向下兼容：旧客户端仅传 bill_type="session" 仍可正常下单
    legacy_buy = client.post(
        "/api/card/purchase",
        json={"store_id": store1.id, "bill_type": "session", "pay_type": "balance"},
    )
    assert legacy_buy.status_code == 200
    assert legacy_buy.json()["data"]["card_name"] == "10次畅学卡"

    # 4. 主推开关：同一门店仅保留 1 张主推旗舰卡，且在小程序列表中置顶
    s1_pkgs = client.get(f"/api/card/packages?store_id={store1.id}").json()["data"]["items"]
    assert s1_pkgs[0]["name"] == "50小时分次卡"
    assert s1_pkgs[0]["is_featured"] is True
    pkg4 = next(p for p in s1_pkgs if p["name"] == "4小时畅学卡")
    feat_res = client.patch(f"/api/admin/card-packages/{pkg4['id']}", json={"is_featured": True})
    assert feat_res.status_code == 200
    s1_pkgs_after = client.get(f"/api/card/packages?store_id={store1.id}").json()["data"]["items"]
    assert s1_pkgs_after[0]["name"] == "4小时畅学卡"
    assert s1_pkgs_after[0]["is_featured"] is True
    assert sum(1 for p in s1_pkgs_after if p["is_featured"]) == 1


def test_validation_and_permission_guards(client_ctx):
    client, _, store1, _, _, _ = client_ctx

    # 连续三天卡效期不能小于 3 天
    bad = client.post(
        f"/api/admin/stores/{store1.id}/card-packages",
        json={
            "name": "异常三天卡",
            "card_type": "daily",
            "price": 99,
            "quota_value": 3,
            "valid_days": 2,
        },
    )
    assert bad.status_code == 400

    # 权限映射检查
    assert module_for_admin_path("GET", "/api/admin/stores/1/card-packages") == "card_orders"
    assert module_for_admin_path("PATCH", "/api/admin/card-packages/12") == "card_orders"
    assert module_for_admin_path("GET", "/api/admin/card-packages/templates") == "card_orders"
    assert _is_hard_denied("POST", "/api/admin/stores/1/card-packages/copy-to/2") is True
    assert _is_hard_denied("POST", "/api/admin/stores/1/card-packages") is False
