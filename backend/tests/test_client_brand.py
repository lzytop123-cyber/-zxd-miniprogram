"""给其他客户单独部署时的品牌、空库和团购核销保护；以及知行岛默认值不变。"""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.config import Settings, settings
from app.services import yunlaoban

BACKEND = Path(__file__).resolve().parents[1]
CLIENT_ENV = {
    "BRAND_NAME": "晨光",
    "BRAND_FULL_NAME": "晨光自习室",
    "ASSISTANT_NAME": "小晨",
    "INVITE_CODE_PREFIX": "CG",
    "KNOWLEDGE_FILE": "./data/knowledge.md",
}


def run_python(tmp_path, code, extra):
    env = {k: v for k, v in os.environ.items() if k not in CLIENT_ENV}
    env.update(extra, PYTHONPATH=str(BACKEND), DATABASE_URL=f"sqlite:///{tmp_path}/t.db", PYTHONIOENCODING="utf-8")
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout


SHOW = """
import json
from types import SimpleNamespace
from app.main import app
from app.api.routes import admin, user
from app.api.routes.assistant import intro
from app.services import assistant, douyin, points
u = SimpleNamespace(id=7, invite_code=None, nickname="甲")
points.ensure_invite_code(SimpleNamespace(flush=lambda: None), u)
print(json.dumps([app.title, user.DEFAULT_NICKNAME, admin.DEFAULT_NICKNAME, u.invite_code,
    intro(u).data.greeting.split("\\n")[0], str(assistant.KNOWLEDGE_PATH.name), assistant.load_knowledge()[:12]]))
"""


def test_default_brand_is_unchanged(tmp_path):
    assert json.loads(run_python(tmp_path, SHOW, {})) == [
        "知行岛自习室预约系统 API", "知行岛学员", "知行岛学员", "ZXD00007",
        "Hi 甲，我是知行岛学习助手小岛 🌱", "zhixingdao_kb.md", "# 知行岛自习室 · 知",
    ]


def test_client_brand_replaces_every_name(tmp_path):
    assert json.loads(run_python(tmp_path, SHOW, CLIENT_ENV)) == [
        "晨光自习室预约系统 API", "晨光学员", "晨光学员", "CG00007",
        "Hi 甲，我是晨光学习助手小晨 🌱", "knowledge.md", "",
    ]


SEED_WITH_MAP = """
from pathlib import Path
from scripts import seed
from app.services import store_seat_maps
seed.CLIENT_SEAT_MAP = Path("seat_map")
seed.UPLOADS_DIR = store_seat_maps.UPLOADS_DIR = Path("uploads").resolve()
seed.seed(); seed.seed()
"""


def test_client_seat_map_is_created_once_and_store_stays_closed(tmp_path):
    source = tmp_path / "seat_map"
    source.mkdir()
    (source / "floor.png").write_bytes(b"png")
    zones = [
        {"name": "大厅", "seats": [{"code": "1", "x": 50, "y": 25}, {"code": "2", "x": 100, "y": 25}]},
        {"name": "隔间", "seats": [{"code": "3-4", "type": "double", "orient": "down", "x": 150, "y": 75}]},
    ]
    (source / "seat_map.json").write_text(json.dumps({"width": 200, "height": 100, "zones": zones}), encoding="utf-8")
    run_python(tmp_path, SEED_WITH_MAP, CLIENT_ENV)

    db = sqlite3.connect(tmp_path / "t.db")
    seats = db.execute("select s.id, s.seat_code, s.seat_type, z.name from seats s join zones z on z.id = s.zone_id order by s.id").fetchall()
    assert [row[1:] for row in seats] == [
        ("1", "standard", "大厅"), ("2", "standard", "大厅"), ("3-4", "double", "隔间")]
    [(state, image, markers)] = db.execute("select state, image_path, markers from store_seat_maps").fetchall()
    assert state == "published"
    assert (tmp_path / "uploads" / image.removeprefix("/static/")).read_bytes() == b"png"
    assert [(m["seat_id"], m["x_pct"], m["y_pct"]) for m in json.loads(markers)] == [
        (seats[0][0], 25, 25), (seats[1][0], 50, 25), (seats[2][0], 75, 75)]
    assert [m["orient"] for m in json.loads(markers)] == ["up", "up", "down"]
    assert db.execute("select status, seat_map_mode from stores").fetchall() == [(0, "image")]


def test_new_package_updates_the_map_only_when_untouched(tmp_path):
    source = tmp_path / "seat_map"
    source.mkdir()
    spot = {"code": "1", "x": 50, "y": 25}

    def install(floor, **changes):
        (source / "floor.png").write_bytes(floor)
        data = {"width": 200, "height": 100, "zones": [{"name": "大厅", "seats": [{**spot, **changes}]}]}
        (source / "seat_map.json").write_text(json.dumps(data), encoding="utf-8")
        run_python(tmp_path, SEED_WITH_MAP, CLIENT_ENV)
        db = sqlite3.connect(tmp_path / "t.db")
        [(image, markers)] = db.execute("select image_path, markers from store_seat_maps where state = 'published'").fetchall()
        assert db.execute("select count(*) from seats").fetchone()[0] == 1
        return db, (tmp_path / "uploads" / image.removeprefix("/static/")).read_bytes(), json.loads(markers)[0]

    install(b"old")
    db, floor, marker = install(b"new", orient="down")
    assert (floor, marker["orient"]) == (b"new", "down")

    # 店长在后台挪过座位后，新安装包不能覆盖
    moved = json.dumps([{**marker, "x_pct": 60}])
    db.execute("update store_seat_maps set markers = ? where state = 'published'", (moved,))
    db.commit()
    _, floor, marker = install(b"newer")
    assert (floor, marker["x_pct"]) == (b"new", 60)


def test_full_name_defaults_to_brand_name():
    assert Settings(_env_file=None, brand_name="晨光").brand_full == "晨光自习室"


def test_client_database_starts_empty_and_closed(tmp_path):
    seed = "from scripts.seed import seed; seed(); seed()"
    run_python(tmp_path, seed, CLIENT_ENV)
    db = sqlite3.connect(tmp_path / "t.db")
    assert db.execute("select name, address, wifi_password, status from stores").fetchall() == [("晨光自习室", None, None, 0)]
    for table in ("pricing_rules", "seats", "ble_locks", "meituan_deal_mapping", "home_banners"):
        assert db.execute(f"select count(*) from {table}").fetchone()[0] == 0, table
    assert db.execute("select count(*) from admin_users").fetchone()[0] == 1


@pytest.mark.parametrize("provider", ["auto", "meituan", "mock"])
def test_production_without_credentials_never_accepts_a_made_up_voucher(monkeypatch, provider):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "coupon_provider", provider)
    monkeypatch.setattr(settings, "yunlaoban_client_id", "")
    service = yunlaoban.YunlaobanService
    for call in (service.prepare(1, "1234567893"), service.consume(1, "1234567893", "x"), service.prepare_and_consume(1, "1234567893")):
        with pytest.raises(ValueError, match="还没有开通团购核销"):
            asyncio.run(call)


def test_development_keeps_mock_vouchers(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "yunlaoban_client_id", "")
    assert asyncio.run(yunlaoban.YunlaobanService.prepare(1, "1234567893"))


@pytest.mark.parametrize("brand, expected", [("知行岛", None), ("晨光", "大厅")])
def test_order_list_shows_the_clients_own_zone(monkeypatch, brand, expected):
    from types import SimpleNamespace

    from app.models import BillType
    from app.services.booking import reservation_display_meta
    from app.services.seat_setup import zone_name_by_slot

    monkeypatch.setattr(settings, "brand_name", brand)
    seat = SimpleNamespace(seat_code="1", zone_id=5)
    order = SimpleNamespace(bill_type=BillType.hourly, pay_status=0, pay_type=None, period_card_id=None, seat_id=1)
    meta = reservation_display_meta(None, order, seat=seat, zones_map={5: SimpleNamespace(name="大厅")}, cards_map={})
    assert meta["zone_name"] == (expected or zone_name_by_slot(1))
