"""云飞 API（来客核销）团购验券/核销、门店团购列表。

文档：https://doc.yunfeiapi.com/8949219m0
团购列表：https://doc.yunfeiapi.com/9034922m0
验券用于美团或抖音通道设为云飞的门店；团购列表只要填了云飞门店 ID 就能同步。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_token_cache: dict[str, Any] = {"access_token": "", "expires_at": 0.0}

# 云飞首次同步一家店约需 10 秒，期间可能返回空列表
FIRST_SYNC_WAIT_SEC = 12
_MAX_DEAL_PAGES = 20


def yunfei_configured() -> bool:
    return bool((settings.yunfei_app_id or "").strip() and (settings.yunfei_app_secret or "").strip())


def _platform_name(platform: int) -> str:
    return "douyin" if int(platform) == 2 else "meituan"


def _base() -> str:
    return (settings.yunfei_base_url or "http://wspacebot.yunfeiwork.com").rstrip("/")


def _raise_biz(data: dict) -> None:
    code = data.get("code")
    if code in (200, "200", "SUCCESS"):
        return
    msg = data.get("msg") or data.get("message") or "云飞接口调用失败"
    raise ValueError(str(msg))


class YunfeiService:
    @staticmethod
    async def _get_access_token(client: httpx.AsyncClient) -> str:
        now = time.time()
        cached = (_token_cache.get("access_token") or "").strip()
        expires_at = float(_token_cache.get("expires_at") or 0)
        # 提前 1 天刷新（官方建议）
        if cached and expires_at - now > 86400:
            return cached

        if not yunfei_configured():
            raise ValueError("未配置云飞 appId/appSecret，请在环境变量中填写 YUNFEI_APP_ID / YUNFEI_APP_SECRET")

        resp = await client.post(
            f"{_base()}/wspace-openapi/oauth/token",
            headers={"Content-Type": "application/json"},
            json={
                "appId": settings.yunfei_app_id.strip(),
                "appSecret": settings.yunfei_app_secret.strip(),
            },
        )
        data = resp.json()
        _raise_biz(data)
        payload = data.get("data") or {}
        token = (payload.get("accessToken") or payload.get("access_token") or "").strip()
        if not token:
            raise ValueError("云飞 accessToken 为空")
        expires_in = int(payload.get("expiresIn") or payload.get("expires_in") or 2592000)
        _token_cache["access_token"] = token
        _token_cache["expires_at"] = now + max(expires_in - 86400, 3600)
        return token

    @staticmethod
    def _normalize_prepare(code: str, data: dict, op_poi_id: str) -> dict:
        """整理成与云老板 prepare 相近的结构，供兑换发卡逻辑复用。"""
        result0: dict = {}
        results = data.get("result")
        if isinstance(results, list) and results and isinstance(results[0], dict):
            result0 = results[0]

        deal_id = data.get("dealId") or result0.get("dealId") or data.get("skuId") or result0.get("skuId") or ""
        deal_title = data.get("dealTitle") or result0.get("dealTitle") or ""
        deal_price = result0.get("dealPrice")
        if deal_price is None and data.get("payAmount") is not None:
            try:
                # 云飞示例 payAmount 多为分
                pay_raw = float(data.get("payAmount"))
                deal_price = pay_raw / 100.0 if pay_raw >= 100 else pay_raw
            except (TypeError, ValueError):
                deal_price = None

        verify_count = int(data.get("verifyCount") or 1)
        receipt_code = data.get("receiptCode") or result0.get("receiptCode") or code
        ticket_info = json.dumps(
            {
                "opPoiId": op_poi_id,
                "receiptCode": receipt_code,
                "verifyCount": verify_count,
            },
            ensure_ascii=False,
        )
        pay_amount = deal_price
        if pay_amount is None and data.get("payAmount") is not None:
            try:
                raw = float(data["payAmount"])
                pay_amount = raw / 100.0 if raw >= 100 else raw
            except (TypeError, ValueError):
                pay_amount = None

        return {
            "ticketInfo": ticket_info,
            "ticketName": str(deal_title or ""),
            "ticketData": {
                "dealId": str(deal_id),
                "dealTitle": str(deal_title or ""),
                "dealGroupId": data.get("dealGroupId") or result0.get("dealGroupId"),
                "receiptCode": str(receipt_code),
                "receiptEndDate": data.get("receiptEndDate"),
                "dealPrice": deal_price,
                "orderId": data.get("orderId") or result0.get("orderId"),
            },
            "payAmount": pay_amount,
            "_yunfei_prepare": data,
            "_yunfei_op_poi_id": op_poi_id,
            "_yunfei_verify_count": verify_count,
        }

    @staticmethod
    async def _receipt(
        client: httpx.AsyncClient,
        *,
        code: str,
        op_poi_id: str,
        platform: int,
        typ: str,
        verify_count: int | None = None,
    ) -> dict:
        body: dict[str, Any] = {
            "opPoiId": str(op_poi_id).strip(),
            "receiptCode": code,
            "platform": _platform_name(platform),
            "type": str(typ),
        }
        if typ == "2":
            body["verifyCount"] = int(verify_count or 1)
        data = await YunfeiService._call(client, "receipt/consume", body)
        payload = data.get("data")
        if not isinstance(payload, dict):
            raise ValueError(data.get("msg") or "云飞返回数据异常")
        return payload

    @staticmethod
    async def _call(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> dict:
        token = await YunfeiService._get_access_token(client)
        resp = await client.post(
            f"{_base()}/wspace-openapi/partner/tuangou/{path}",
            params={"access_token": token},
            headers={"Content-Type": "application/json"},
            json=body,
        )
        data = resp.json()
        _raise_biz(data)
        return data

    @staticmethod
    async def store_authorization(client: httpx.AsyncClient, op_poi_id: str, platform: int) -> str:
        """返回云飞侧的门店名；门店不存在或该平台未授权时抛出 ValueError。"""
        data = await YunfeiService._call(
            client, "pageQueryPoiList", {"page": 1, "limit": 10, "opPoiId": op_poi_id}
        )
        poi = next(
            (p for p in data.get("data") or [] if str(p.get("opPoiId") or "").strip() == op_poi_id), None
        )
        if poi is None:
            raise ValueError(f"云飞里没有找到门店 ID {op_poi_id}，请核对“来客核销”小程序里的门店 ID")
        name = str(poi.get("name") or op_poi_id)
        authorized = {
            p.get("platform") for p in poi.get("authorizePlatforms") or [] if str(p.get("status")) == "1"
        }
        if _platform_name(platform) not in authorized:
            label = "抖音" if int(platform) == 2 else "美团"
            raise ValueError(f"云飞门店“{name}”的{label}还没有授权，或授权已过期")
        return name

    @staticmethod
    def _normalize_deal(raw: dict) -> dict:
        """团购列表里的一项。接口只有名称、价格和售卖状态，没有卡能用几天。"""
        return {
            "deal_id": str(raw.get("dealId") or raw.get("skuId") or "").strip(),
            "group_id": str(raw.get("dealGroupId") or "").strip() or None,
            "title": str(raw.get("title") or "").strip(),
            "price": raw.get("price"),
            # 3=售卖结束（仅美团返回）；2=代金券，不对应任何卡
            "on_sale": str(raw.get("saleStatus") or "") != "3",
            "is_voucher": str(raw.get("dealType") or "") == "2",
        }

    @staticmethod
    async def _deal_pages(client: httpx.AsyncClient, op_poi_id: str, platform: int) -> list[dict]:
        rows: dict[str, dict] = {}
        cursor = None
        for page in range(1, _MAX_DEAL_PAGES + 1):
            body: dict[str, Any] = {"page": page, "opPoiId": op_poi_id, "platform": _platform_name(platform)}
            if cursor:
                body["cursor"] = cursor
            data = await YunfeiService._call(client, "queryshopdeal", body)
            before = len(rows)
            for raw in data.get("data") or []:
                deal = YunfeiService._normalize_deal(raw)
                if deal["deal_id"]:
                    rows.setdefault(deal["deal_id"], deal)
            cursor = data.get("nextCursor")
            # 美团按总数翻页，抖音按游标翻页；没有新数据时一律停止
            has_more = bool(cursor) if int(platform) == 2 else len(rows) < int(data.get("count") or 0)
            if len(rows) == before or not has_more:
                return list(rows.values())
        raise ValueError("云飞返回的团购太多，没有同步完整")

    @staticmethod
    async def list_deals(op_poi_id: str, platform: int) -> tuple[str, list[dict]]:
        """返回（云飞侧门店名，团购列表）。未授权、读取失败时抛出 ValueError。"""
        async with httpx.AsyncClient(timeout=settings.yunfei_timeout_ms / 1000.0) as client:
            name = await YunfeiService.store_authorization(client, op_poi_id, platform)
            rows = await YunfeiService._deal_pages(client, op_poi_id, platform)
            if not rows:
                await asyncio.sleep(FIRST_SYNC_WAIT_SEC)
                rows = await YunfeiService._deal_pages(client, op_poi_id, platform)
        return name, rows

    @staticmethod
    async def prepare(platform: int, code: str, op_poi_id: str) -> dict:
        oid = (op_poi_id or "").strip()
        if not oid:
            raise ValueError("该门店未配置云飞门店 ID（opPoiId），请在后台门店资料里填写")
        timeout = settings.yunfei_timeout_ms / 1000.0
        async with httpx.AsyncClient(timeout=timeout) as client:
            raw = await YunfeiService._receipt(
                client, code=code, op_poi_id=oid, platform=platform, typ="1"
            )
            return YunfeiService._normalize_prepare(code, raw, oid)

    @staticmethod
    async def consume(platform: int, code: str, prepared: dict) -> str:
        oid = (prepared.get("_yunfei_op_poi_id") or "").strip()
        if not oid:
            try:
                info = json.loads(prepared.get("ticketInfo") or "{}")
                oid = str(info.get("opPoiId") or "").strip()
            except Exception:
                oid = ""
        if not oid:
            raise ValueError("云飞核销缺少门店 opPoiId，请重新验券")
        verify_count = prepared.get("_yunfei_verify_count")
        if verify_count is None:
            try:
                info = json.loads(prepared.get("ticketInfo") or "{}")
                verify_count = info.get("verifyCount") or 1
            except Exception:
                verify_count = 1
        timeout = settings.yunfei_timeout_ms / 1000.0
        async with httpx.AsyncClient(timeout=timeout) as client:
            raw = await YunfeiService._receipt(
                client,
                code=code,
                op_poi_id=oid,
                platform=platform,
                typ="2",
                verify_count=int(verify_count or 1),
            )
            return json.dumps(raw, ensure_ascii=False)
