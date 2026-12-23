import json
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.core.config import settings
from app.core.redis_client import get_redis
from app.db.session import get_db
from app.schemas.common import ResponseModel
from app.services.admin_access import is_hq, scope_store_id
from app.services.admin_permissions import has_permission
from app.services.store_manager import make_report, model_facts

router = APIRouter(prefix="/admin/stats/manager", tags=["智能店长"])
Window = Literal["today", "yesterday", "week", "month"]


def load_report(window, store_id, admin, db):
    if not is_hq(admin) and not has_permission(admin, "dashboard"):
        raise HTTPException(403, "无数据总览权限")
    sid = scope_store_id(admin, store_id)
    now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
    report = make_report(db, admin, sid, window, now)
    if report is None:
        raise HTTPException(404, "门店不存在")
    report["ai"] = is_hq(admin) and settings.assistant_configured
    return report


@router.get("", response_model=ResponseModel)
def summary(store_id: int = Query(gt=0), window: Window = "today",
            admin=Depends(get_current_admin), db: Session = Depends(get_db)):
    return ResponseModel(data=load_report(window, store_id, admin, db))


@router.post("/analyze", response_model=ResponseModel)
def analyze(store_id: int = Query(gt=0), window: Window = "today",
            admin=Depends(get_current_admin), db: Session = Depends(get_db)):
    if not is_hq(admin):
        raise HTTPException(403, "仅总部可调用模型")
    if not settings.assistant_configured:
        raise HTTPException(503, "未配置模型")
    from app.services.assistant import chat
    report = load_report(window, store_id, admin, db)
    admin_id = admin.id
    # Release the read transaction before waiting on the model.
    db.close()
    try:
        cache = get_redis()
        key = f"manager:analysis:{admin_id}"
        cache.get(key)  # also evicts expired keys in the local cache fallback
        acquired = cache.set(key, "1", nx=True, ex=30)
    except Exception as exc:
        raise HTTPException(503, "暂时无法调用模型") from exc
    if not acquired:
        raise HTTPException(429, "请间隔 30 秒再分析")
    prompt = (
        "你是自习室经营顾问。仅根据汇总数给出两条可核实的观察和一项明天可测试的行动，"
        "不超过220字，简体中文纯文本。预约仅为计划，rate 为全天预约座时百分比，"
        "peak 为最大同时预约席数。今昨预约和到期卡独立于所选区间。"
        "净收款不等于利润，禁止重复加总。当天尚未结束，样本不足须明确说明。"
        "不得推测套餐名称、归因、客户身份或承诺已执行操作。"
    )
    answer = chat(prompt, [{"role": "user", "content": json.dumps(model_facts(report), ensure_ascii=False)}])
    if not answer or answer.startswith(("AI 助手暂时不可用", "（助手没有返回内容")):
        raise HTTPException(502, "分析服务不可用")
    return ResponseModel(data={"report": report, "answer": answer})
