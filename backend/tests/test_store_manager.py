from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.routes import admin_manager as api
from app.models import (BillType, CardPurchaseOrder, CardType, MeituanOrder, MeituanOrderStatus,
                        PayType, PeriodCard, Reservation, Seat, Store, StoreCalendarDay)
from app.models.receipts import Receipt
from app.services import assistant
from app.services.store_manager import make_report, model_facts


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (Store, Seat, StoreCalendarDay, Reservation, PeriodCard, MeituanOrder, CardPurchaseOrder, Receipt):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add_all([Store(id=1, name="测试店"), Store(id=2, name="其他门店")])
        session.commit()
        yield session
    engine.dispose()


def test_totals_and_window(db):
    now = datetime(2026, 12, 13, 14)
    for i, (sid, days, price) in enumerate([(1, 0, 10), (1, 1, 80), (1, 7, 20), (1, 8, 200), (2, 1, 900)]):
        stamp = now - timedelta(days=days)
        db.add(Receipt(source_key=str(i), store_id=sid, received_on=stamp.date(), channel="wechat_pay",
                       amount=price, refunded_amount=5 if i == 1 else 0))
        db.add(CardPurchaseOrder(store_id=sid, user_id=1, order_no=str(i), bill_type=BillType.daily,
                                 package_name="PRIVATE", amount=price, pay_type=PayType.wechat,
                                 paid_at=stamp, pay_status=0 if i == 2 else 1))
        db.add(MeituanOrder(store_id=sid, deal_name="PRIVATE", verified_at=stamp,
                            status=MeituanOrderStatus.verified if i != 1 else MeituanOrderStatus.pending))
        db.add(PeriodCard(user_id=1, store_id=sid, card_type=CardType.daily,
                          end_date=now.date()+timedelta(days=days)))
    db.flush()
    admin = SimpleNamespace(role="hq")
    report = make_report(db, admin, 1, "week", now)
    assert report["ledger"] == dict(received="100.00", refunded="5.00", net="95.00",
                                     previous="200.00", change="-105.00")
    assert report["expiring"] == 3
    assert report["cards"] == report["deals"] == [{"name": "PRIVATE", "count": 1}]
    assert "PRIVATE" not in str(model_facts(report))
    assert make_report(db, admin, 1, "today", now)["ledger"]["net"] == "10.00"
    assert make_report(db, admin, 1, "yesterday", now)["ledger"]["net"] == "75.00"
    assert make_report(db, admin, 1, "month", now)["ledger"]["net"] == "295.00"


def test_access_and_mock_model(db, monkeypatch):
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    admin = SimpleNamespace(id=12, store_id=1, role="store", permissions=["dashboard"])
    app.dependency_overrides[api.get_current_admin] = lambda: admin
    app.dependency_overrides[api.get_db] = lambda: db
    url = "/api/admin/stats/manager"
    client = TestClient(app)
    assert client.get(url+"?store_id=2").status_code == 403
    assert client.get(url+"?store_id=0").status_code == 422
    assert client.get(url+"?store_id=1&window=bad").status_code == 422
    report = client.get(url+"?store_id=1").json()["data"]
    assert not report["ai"]
    assert not set(report).intersection({"ledger", "booking", "cards", "deals", "expiring"})
    endpoint = url+"/analyze?store_id=1"
    assert client.post(endpoint).status_code == 403
    admin.role = "hq"
    monkeypatch.setattr(api, "settings", SimpleNamespace(assistant_configured=False))
    assert client.post(endpoint).status_code == 503
    api.settings.assistant_configured = True
    monkeypatch.setattr(api, "get_redis", lambda: SimpleNamespace(get=lambda k: None, set=lambda *a, **kw: True))
    calls = []
    def fake(prompt, history):
        calls.append(history[0]["content"])
        return "模拟建议"
    monkeypatch.setattr(assistant, "chat", fake)
    assert client.get(url+"?store_id=1").status_code == 200
    assert calls == []
    assert client.post(endpoint).json()["data"]["answer"] == "模拟建议"
    assert len(calls)==1 and "测试店" not in calls[0]
