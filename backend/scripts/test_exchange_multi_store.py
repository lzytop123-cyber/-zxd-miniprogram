"""双店共享团购映射、中文小时卡自愈与后台门店范围回归测试（内存 SQLite）。"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ["DATABASE_URL"] = "sqlite://"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.api.routes import admin, exchange  # noqa: E402
from app.db.session import Base  # noqa: E402
from app.models import (  # noqa: E402
    AdminUser,
    MeituanDealMapping,
    MeituanOrder,
    PeriodCard,
    RewardType,
    Store,
    User,
)


def _prepared_payload(deal_id: str, deal_title: str, code: str) -> dict:
    return {
        "ticketInfo": f"ticket_{code}",
        "ticketName": deal_title,
        "ticketData": {
            "dealId": deal_id,
            "dealTitle": deal_title,
            "receiptCode": code,
            "dealPrice": 19.9,
        },
        "payAmount": 19.9,
    }


class ExchangeMultiStoreTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.store1 = Store(id=1, name="知行岛自习室（千峰南路店）", status=1)
        self.store2 = Store(
            id=2,
            name="知行岛自习室（理工大店）",
            status=1,
            coupon_provider="yunfei",
            meituan_shop_id="21557",
        )
        self.user = User(id=1, openid="multi-store-user")
        self.hq = AdminUser(id=1, username="hq", password_hash="x", role="hq", status=1)
        self.mgr1 = AdminUser(
            id=2, username="mgr1", password_hash="x", role="store", store_id=1, status=1
        )
        self.db.add_all([self.store1, self.store2, self.user, self.hq, self.mgr1])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _redeem_meituan(self, code: str, store_id: int, deal_id: str, deal_title: str):
        prepared = _prepared_payload(deal_id, deal_title, code)
        with patch(
            "app.api.routes.exchange._prepare",
            new=AsyncMock(return_value=(prepared, None)),
        ), patch(
            "app.api.routes.exchange._consume",
            new=AsyncMock(return_value="ok"),
        ):
            return asyncio.run(
                exchange.exchange_meituan(
                    code=code, store_id=store_id, user=self.user, db=self.db
                )
            )

    def test_shared_meituan_deal_auto_creates_universal_and_redeems_both_stores(self):
        res2 = self._redeem_meituan("MT000001", 2, "300001", "「全区域通坐」三小时卡")
        self.assertEqual(res2.code, 0)
        self.assertEqual(res2.data["remaining_hours"], 3.0)

        mapping = self.db.scalar(
            select(MeituanDealMapping).where(MeituanDealMapping.deal_id == "300001")
        )
        self.assertIsNotNone(mapping)
        self.assertIsNone(mapping.store_id)
        self.assertEqual(mapping.reward_value, 3)

        res1 = self._redeem_meituan("MT000002", 1, "300001", "「全区域通坐」三小时卡")
        self.assertEqual(res1.code, 0)
        self.assertEqual(res1.data["remaining_hours"], 3.0)

        cards = list(self.db.scalars(select(PeriodCard).order_by(PeriodCard.id)).all())
        self.assertEqual([(c.store_id, float(c.remaining_hours)) for c in cards], [(2, 3.0), (1, 3.0)])
        orders = list(self.db.scalars(select(MeituanOrder).order_by(MeituanOrder.id)).all())
        self.assertEqual([o.store_id for o in orders], [2, 1])

    def test_duplicate_per_store_mappings_resolve_to_matching_store(self):
        self.db.add_all(
            [
                MeituanDealMapping(
                    store_id=2,
                    deal_id="300002",
                    deal_name="三小时卡",
                    reward_type=RewardType.hours,
                    reward_value=3,
                    platform=1,
                    is_active=1,
                ),
                MeituanDealMapping(
                    store_id=1,
                    deal_id="300002",
                    deal_name="三小时卡",
                    reward_type=RewardType.hours,
                    reward_value=3,
                    platform=1,
                    is_active=1,
                ),
            ]
        )
        self.db.commit()

        res1 = self._redeem_meituan("MT000011", 1, "300002", "三小时卡")
        res2 = self._redeem_meituan("MT000012", 2, "300002", "三小时卡")
        self.assertEqual(res1.data["remaining_hours"], 3.0)
        self.assertEqual(res2.data["remaining_hours"], 3.0)

    def test_single_store_restricted_mapping_still_rejects_other_store(self):
        self.db.add(
            MeituanDealMapping(
                store_id=2,
                deal_id="300003",
                deal_name="单店特惠三小时卡",
                reward_type=RewardType.hours,
                reward_value=3,
                platform=1,
                is_active=1,
            )
        )
        self.db.commit()

        with self.assertRaises(HTTPException) as ctx:
            self._redeem_meituan("MT000021", 1, "300003", "单店特惠三小时卡")
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("不适用于当前门店", str(ctx.exception.detail))

    def test_store_named_deal_rejects_wrong_store_and_binds_named_store(self):
        with self.assertRaises(HTTPException) as ctx:
            self._redeem_meituan("MT000031", 1, "300004", "理工大店三小时卡")
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("理工大店", str(ctx.exception.detail))

        res2 = self._redeem_meituan("MT000032", 2, "300004", "理工大店三小时卡")
        self.assertEqual(res2.data["remaining_hours"], 3.0)
        mapping = self.db.scalar(
            select(MeituanDealMapping).where(MeituanDealMapping.deal_id == "300004")
        )
        self.assertEqual(mapping.store_id, 2)

    def test_hours_self_heal_and_admin_override_preservation(self):
        m_stale = MeituanDealMapping(
            store_id=None,
            deal_id="300005",
            deal_name="自习室2小时",
            reward_type=RewardType.hours,
            reward_value=2,
            platform=1,
            is_active=1,
        )
        m_legacy_cn = MeituanDealMapping(
            store_id=None,
            deal_id="300006",
            deal_name="「全区域」三小时",
            reward_type=RewardType.hours,
            reward_value=4,
            platform=1,
            is_active=1,
        )
        m_custom = MeituanDealMapping(
            store_id=None,
            deal_id="300007",
            deal_name="特惠体验卡",
            reward_type=RewardType.hours,
            reward_value=5,
            platform=1,
            is_active=1,
        )
        self.db.add_all([m_stale, m_legacy_cn, m_custom])
        self.db.commit()

        r1 = self._redeem_meituan("MT000041", 2, "300005", "自习室3小时")
        self.assertEqual(r1.data["remaining_hours"], 3.0)
        self.db.refresh(m_stale)
        self.assertEqual(m_stale.reward_value, 3)
        self.assertEqual(m_stale.deal_name, "自习室3小时")

        r2 = self._redeem_meituan("MT000042", 1, "300006", "「全区域」三小时")
        self.assertEqual(r2.data["remaining_hours"], 3.0)
        self.db.refresh(m_legacy_cn)
        self.assertEqual(m_legacy_cn.reward_value, 3)

        r3 = self._redeem_meituan("MT000043", 1, "300007", "自习室3小时")
        self.assertEqual(r3.data["remaining_hours"], 5.0)
        self.db.refresh(m_custom)
        self.assertEqual(m_custom.reward_value, 5)
        self.assertEqual(m_custom.deal_name, "自习室3小时")

        r4 = self._redeem_meituan("MT000044", 1, "300007", "自习室4小时")
        self.assertEqual(r4.data["remaining_hours"], 5.0)
        self.db.refresh(m_custom)
        self.assertEqual(m_custom.reward_value, 5)
        self.assertEqual(m_custom.deal_name, "自习室4小时")

    def test_non_hourly_mapping_refreshes_latest_title_without_changing_reward(self):
        m_month = MeituanDealMapping(
            store_id=None,
            deal_id="5228034327",
            deal_name="开业特惠 | 专属月卡 | 位置不限",
            reward_type=RewardType.month_pass,
            reward_value=30,
            platform=1,
            is_active=1,
        )
        self.db.add(m_month)
        self.db.commit()

        new_title = "开业特惠月卡 | 全区域任选*限量*活动随时结束"
        res = self._redeem_meituan("MT000045", 2, "5228034327", new_title)
        self.assertEqual(res.data["card_name"], new_title)
        self.db.refresh(m_month)
        self.assertEqual(m_month.deal_name, new_title)
        self.assertEqual(m_month.reward_type, RewardType.month_pass)
        self.assertEqual(m_month.reward_value, 30)

        # 通用兜底占位名不覆盖已有真实商品名
        self._redeem_meituan("MT000046", 2, "5228034327", "美团团购")
        self.db.refresh(m_month)
        self.assertEqual(m_month.deal_name, new_title)

    def test_admin_deal_mapping_scope_and_universal_update(self):
        m_univ = MeituanDealMapping(
            store_id=None,
            deal_id="300010",
            deal_name="通用三小时卡",
            reward_type=RewardType.hours,
            reward_value=3,
            platform=1,
            is_active=1,
        )
        m_store1 = MeituanDealMapping(
            store_id=1,
            deal_id="300011",
            deal_name="千峰专属卡",
            reward_type=RewardType.hours,
            reward_value=4,
            platform=1,
            is_active=1,
        )
        m_store2 = MeituanDealMapping(
            store_id=2,
            deal_id="300012",
            deal_name="理工大专属卡",
            reward_type=RewardType.hours,
            reward_value=3,
            platform=1,
            is_active=1,
        )
        self.db.add_all([m_univ, m_store1, m_store2])
        self.db.commit()

        listed = admin.list_deal_mappings(
            platform=1, store_id=1, admin=self.hq, db=self.db
        ).data
        self.assertEqual({row["deal_id"] for row in listed}, {"300010", "300011"})

        # 店长不能编辑全门店通用映射，也不能修改门店归属
        with self.assertRaises(HTTPException) as ctx1:
            admin.update_deal_mapping(
                m_univ.id,
                admin.DealMappingUpdateRequest(reward_value=4),
                admin=self.mgr1,
                db=self.db,
            )
        self.assertEqual(ctx1.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx2:
            admin.update_deal_mapping(
                m_store1.id,
                admin.DealMappingUpdateRequest(store_id=None),
                admin=self.mgr1,
                db=self.db,
            )
        self.assertEqual(ctx2.exception.status_code, 403)

        # 总部可将单店映射改为全门店通用，也可改回单店
        upd1 = admin.update_deal_mapping(
            m_store2.id,
            admin.DealMappingUpdateRequest(store_id=None, reward_value=3),
            admin=self.hq,
            db=self.db,
        )
        self.assertIsNone(upd1.data["store_id"])
        self.db.refresh(m_store2)
        self.assertIsNone(m_store2.store_id)

        upd2 = admin.update_deal_mapping(
            m_store2.id,
            admin.DealMappingUpdateRequest(store_id=2),
            admin=self.hq,
            db=self.db,
        )
        self.assertEqual(upd2.data["store_id"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
