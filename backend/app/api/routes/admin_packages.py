"""后台小程序套餐商品管理 API（独立于按需预约定价，支持多档位与小时卡核销开关）。"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.db.session import get_db
from app.models import AdminUser, CardPackage, CardPurchaseOrder, CardType, Store
from app.schemas.common import ResponseModel
from app.services.admin_access import assert_store_access
from app.services.admin_audit import log_admin_action
from app.services.card_service import (
    CARD_PACKAGE_TEMPLATES,
    CARD_TYPE_LABELS,
    DEFAULT_QUOTA_BY_CARD_TYPE,
    PURCHASABLE_CARD_TYPES,
    effective_package_valid_days,
    validate_package_spec,
)

router = APIRouter(prefix="/admin", tags=["后台管理-小程序套餐"])


def _time_to_str(value: time | None) -> str | None:
    return value.strftime("%H:%M") if value else None


def _parse_time(value: str | None) -> time | None:
    if value is None or value == "":
        return None
    parts = value.strip().split(":")
    if len(parts) < 2:
        raise ValueError("时间格式应为 HH:MM")
    return time(int(parts[0]), int(parts[1]))


def _package_to_admin_dict(pkg: CardPackage) -> dict:
    ct = pkg.card_type
    quota = int(pkg.quota_value or 1)
    effective_days = effective_package_valid_days(ct, quota, pkg.valid_days)
    return {
        "id": pkg.id,
        "store_id": pkg.store_id,
        "name": pkg.name,
        "card_type": ct.value,
        "card_type_label": CARD_TYPE_LABELS.get(ct, ct.value),
        "price": float(pkg.price),
        "original_price": float(pkg.original_price) if pkg.original_price is not None else None,
        "quota_value": quota,
        "valid_days": pkg.valid_days,
        "effective_valid_days": effective_days,
        "allow_multi_use": bool(pkg.allow_multi_use) if ct == CardType.hourly else False,
        "night_start": _time_to_str(pkg.night_start),
        "night_end": _time_to_str(pkg.night_end),
        "badge": pkg.badge,
        "remark": pkg.remark,
        "is_featured": bool(getattr(pkg, "is_featured", 0)),
        "sort_order": pkg.sort_order,
        "is_active": pkg.is_active,
        "created_at": pkg.created_at.isoformat() if pkg.created_at else None,
        "updated_at": pkg.updated_at.isoformat() if pkg.updated_at else None,
    }


class AdminCardPackageCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    card_type: CardType
    price: float = Field(..., ge=0)
    original_price: float | None = Field(None, ge=0)
    quota_value: int | None = Field(None, ge=1)
    valid_days: int | None = Field(None, ge=1)
    allow_multi_use: bool = False
    night_start: str | None = None
    night_end: str | None = None
    badge: str | None = Field(None, max_length=40)
    remark: str | None = Field(None, max_length=200)
    is_featured: bool = False
    sort_order: int = 0
    is_active: int = 1


class AdminCardPackageUpdateRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    card_type: CardType | None = None
    price: float | None = Field(None, ge=0)
    original_price: float | None = Field(None, ge=0)
    quota_value: int | None = Field(None, ge=1)
    valid_days: int | None = Field(None, ge=1)
    allow_multi_use: bool | None = None
    night_start: str | None = None
    night_end: str | None = None
    badge: str | None = Field(None, max_length=40)
    remark: str | None = Field(None, max_length=200)
    is_featured: bool | None = None
    sort_order: int | None = None
    is_active: int | None = None


class AdminImportTemplatesRequest(BaseModel):
    keys: list[str] | None = None
    is_active: int = 1
    overwrite: bool = False


class AdminCopyPackagesRequest(BaseModel):
    overwrite: bool = False


@router.get("/card-packages/templates", response_model=ResponseModel)
def list_card_package_templates(
    admin: AdminUser = Depends(get_current_admin),
):
    items = []
    for tpl in CARD_PACKAGE_TEMPLATES:
        ct = tpl["card_type"]
        items.append({
            "key": tpl["key"],
            "name": tpl["name"],
            "card_type": ct.value,
            "card_type_label": CARD_TYPE_LABELS.get(ct, ct.value),
            "price": float(tpl["price"]),
            "quota_value": tpl["quota_value"],
            "valid_days": tpl["valid_days"],
            "allow_multi_use": bool(tpl["allow_multi_use"]),
            "badge": tpl["badge"],
            "remark": tpl["remark"],
            "is_featured": bool(tpl.get("is_featured", 0)),
            "sort_order": tpl["sort_order"],
        })
    return ResponseModel(data=items)


@router.get("/stores/{store_id}/card-packages", response_model=ResponseModel)
def list_store_card_packages(
    store_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")
    pkgs = db.scalars(
        select(CardPackage)
        .where(CardPackage.store_id == store_id)
        .order_by(CardPackage.is_featured.desc(), CardPackage.sort_order, CardPackage.id)
    ).all()
    return ResponseModel(data=[_package_to_admin_dict(p) for p in pkgs])


@router.post("/stores/{store_id}/card-packages", response_model=ResponseModel)
def create_store_card_package(
    store_id: int,
    body: AdminCardPackageCreateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")

    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="套餐名称不能为空")
    quota = body.quota_value if body.quota_value is not None else DEFAULT_QUOTA_BY_CARD_TYPE.get(body.card_type, 1)
    try:
        validate_package_spec(body.card_type, quota, body.valid_days)
        night_start = _parse_time(body.night_start)
        night_end = _parse_time(body.night_end)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if body.is_featured:
        db.execute(
            update(CardPackage)
            .where(CardPackage.store_id == store_id, CardPackage.is_featured == 1)
            .values(is_featured=0)
        )

    pkg = CardPackage(
        store_id=store_id,
        name=name,
        card_type=body.card_type,
        price=Decimal(str(body.price)),
        original_price=Decimal(str(body.original_price)) if body.original_price is not None else None,
        quota_value=quota,
        valid_days=body.valid_days,
        allow_multi_use=(1 if body.allow_multi_use else 0) if body.card_type == CardType.hourly else 0,
        night_start=night_start if body.card_type == CardType.night_monthly else None,
        night_end=night_end if body.card_type == CardType.night_monthly else None,
        badge=(body.badge or "").strip() or None,
        remark=(body.remark or "").strip() or None,
        is_featured=1 if body.is_featured else 0,
        sort_order=body.sort_order,
        is_active=1 if body.is_active else 0,
    )
    db.add(pkg)
    db.flush()
    log_admin_action(
        db,
        admin,
        "create_card_package",
        target_type="card_package",
        target_id=pkg.id,
        detail=f"store={store_id}, name={pkg.name}, type={pkg.card_type.value}, price={pkg.price}",
    )
    db.commit()
    db.refresh(pkg)
    return ResponseModel(message="已添加套餐", data=_package_to_admin_dict(pkg))


@router.patch("/card-packages/{package_id}", response_model=ResponseModel)
def update_card_package(
    package_id: int,
    body: AdminCardPackageUpdateRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    pkg = db.get(CardPackage, package_id)
    if not pkg:
        raise HTTPException(status_code=404, detail="套餐不存在")
    assert_store_access(admin, pkg.store_id)

    data = body.model_dump(exclude_unset=True)
    if "name" in data:
        name = (data["name"] or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="套餐名称不能为空")
        data["name"] = name

    next_type = data.get("card_type", pkg.card_type)
    next_quota = data.get("quota_value", pkg.quota_value)
    next_valid_days = data["valid_days"] if "valid_days" in data else pkg.valid_days
    try:
        validate_package_spec(next_type, int(next_quota or 1), next_valid_days)
        for field in ("night_start", "night_end"):
            if field in data:
                data[field] = _parse_time(data[field])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if "price" in data and data["price"] is not None:
        data["price"] = Decimal(str(data["price"]))
    if "original_price" in data:
        data["original_price"] = (
            Decimal(str(data["original_price"])) if data["original_price"] is not None else None
        )
    if "allow_multi_use" in data and data["allow_multi_use"] is not None:
        data["allow_multi_use"] = 1 if data["allow_multi_use"] else 0
    if "is_featured" in data and data["is_featured"] is not None:
        feat = 1 if data["is_featured"] else 0
        if feat == 1:
            db.execute(
                update(CardPackage)
                .where(
                    CardPackage.store_id == pkg.store_id,
                    CardPackage.id != pkg.id,
                    CardPackage.is_featured == 1,
                )
                .values(is_featured=0)
            )
        data["is_featured"] = feat
    if "is_active" in data and data["is_active"] is not None:
        data["is_active"] = 1 if data["is_active"] else 0
    if "badge" in data:
        data["badge"] = (data["badge"] or "").strip() or None
    if "remark" in data:
        data["remark"] = (data["remark"] or "").strip() or None

    for key, value in data.items():
        setattr(pkg, key, value)

    if pkg.card_type != CardType.hourly:
        pkg.allow_multi_use = 0
    if pkg.card_type != CardType.night_monthly:
        pkg.night_start = None
        pkg.night_end = None

    log_admin_action(
        db,
        admin,
        "update_card_package",
        target_type="card_package",
        target_id=pkg.id,
        detail=f"name={pkg.name}, price={pkg.price}, active={pkg.is_active}",
    )
    db.commit()
    db.refresh(pkg)
    return ResponseModel(message="已更新套餐", data=_package_to_admin_dict(pkg))


@router.delete("/card-packages/{package_id}", response_model=ResponseModel)
def delete_card_package(
    package_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    pkg = db.get(CardPackage, package_id)
    if not pkg:
        raise HTTPException(status_code=404, detail="套餐不存在")
    assert_store_access(admin, pkg.store_id)

    # 微信预支付单两小时内仍可付款，回调还可能延迟；此时删除会导致付款后发不了卡
    pending = db.scalar(
        select(CardPurchaseOrder.id).where(
            CardPurchaseOrder.package_id == package_id,
            CardPurchaseOrder.pay_status == 0,
            CardPurchaseOrder.created_at >= datetime.now() - timedelta(hours=24),
        ).limit(1)
    )
    if pending is not None:
        pkg.is_active = 0
        log_admin_action(
            db,
            admin,
            "deactivate_card_package",
            target_type="card_package",
            target_id=pkg.id,
            detail=f"store={pkg.store_id}, name={pkg.name}, 有未完成购卡单暂不删除",
        )
        db.commit()
        return ResponseModel(
            message="套餐已下架。24 小时内有用户下单但未完成付款，请过后再删除",
            data={"deleted": False},
        )

    # 保留历史订单的 package_name 快照，解除外键后再删商品
    db.execute(
        update(CardPurchaseOrder)
        .where(CardPurchaseOrder.package_id == package_id)
        .values(package_id=None)
    )
    log_admin_action(
        db,
        admin,
        "delete_card_package",
        target_type="card_package",
        target_id=pkg.id,
        detail=f"store={pkg.store_id}, name={pkg.name}",
    )
    db.delete(pkg)
    db.commit()
    return ResponseModel(message="已删除套餐", data={"deleted": True})


@router.post("/stores/{store_id}/card-packages/import-templates", response_model=ResponseModel)
def import_card_package_templates(
    store_id: int,
    body: AdminImportTemplatesRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    assert_store_access(admin, store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(status_code=404, detail="门店不存在")

    selected_keys = set(body.keys) if body.keys else None
    templates = [
        t for t in CARD_PACKAGE_TEMPLATES
        if selected_keys is None or t["key"] in selected_keys
    ]
    if not templates:
        raise HTTPException(status_code=400, detail="请至少选择一个模板")

    existing_rows = db.scalars(
        select(CardPackage).where(CardPackage.store_id == store_id)
    ).all()
    existing_by_name = {r.name: r for r in existing_rows}

    added = 0
    updated = 0
    skipped = 0
    active_flag = 1 if body.is_active else 0

    has_featured = any(getattr(r, "is_featured", 0) == 1 for r in existing_rows)

    for tpl in templates:
        tpl_feat = 1 if tpl.get("is_featured") and not has_featured else 0
        existing = existing_by_name.get(tpl["name"])
        if existing:
            if body.overwrite:
                existing.card_type = tpl["card_type"]
                existing.price = tpl["price"]
                existing.quota_value = tpl["quota_value"]
                existing.valid_days = tpl["valid_days"]
                existing.allow_multi_use = tpl["allow_multi_use"]
                existing.badge = tpl["badge"]
                existing.remark = tpl["remark"]
                existing.sort_order = tpl["sort_order"]
                existing.is_active = active_flag
                updated += 1
            else:
                skipped += 1
            continue
        if tpl_feat:
            has_featured = True
        db.add(
            CardPackage(
                store_id=store_id,
                name=tpl["name"],
                card_type=tpl["card_type"],
                price=tpl["price"],
                quota_value=tpl["quota_value"],
                valid_days=tpl["valid_days"],
                allow_multi_use=tpl["allow_multi_use"],
                badge=tpl["badge"],
                remark=tpl["remark"],
                is_featured=tpl_feat,
                sort_order=tpl["sort_order"],
                is_active=active_flag,
            )
        )
        added += 1

    log_admin_action(
        db,
        admin,
        "import_card_package_templates",
        target_type="store",
        target_id=store_id,
        detail=f"added={added}, updated={updated}, skipped={skipped}",
    )
    db.commit()
    return ResponseModel(
        message="模板导入完成",
        data={"added": added, "updated": updated, "skipped": skipped},
    )


@router.post("/stores/{store_id}/card-packages/copy-to/{target_id}", response_model=ResponseModel)
def copy_card_packages_to_store(
    store_id: int,
    target_id: int,
    body: AdminCopyPackagesRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if store_id == target_id:
        raise HTTPException(status_code=400, detail="源门店与目标门店不能相同")
    source = db.get(Store, store_id)
    target = db.get(Store, target_id)
    if not source or not target:
        raise HTTPException(status_code=404, detail="门店不存在")

    source_pkgs = db.scalars(
        select(CardPackage)
        .where(CardPackage.store_id == store_id)
        .order_by(CardPackage.sort_order, CardPackage.id)
    ).all()
    target_pkgs = db.scalars(
        select(CardPackage).where(CardPackage.store_id == target_id)
    ).all()
    target_by_key = {(p.name, p.card_type): p for p in target_pkgs}

    added = 0
    updated = 0
    for pkg in source_pkgs:
        if pkg.card_type not in PURCHASABLE_CARD_TYPES:
            continue
        existing = target_by_key.get((pkg.name, pkg.card_type))
        if existing:
            if body.overwrite:
                existing.price = pkg.price
                existing.original_price = pkg.original_price
                existing.quota_value = pkg.quota_value
                existing.valid_days = pkg.valid_days
                existing.allow_multi_use = pkg.allow_multi_use
                existing.night_start = pkg.night_start
                existing.night_end = pkg.night_end
                existing.badge = pkg.badge
                existing.remark = pkg.remark
                existing.is_featured = pkg.is_featured
                existing.sort_order = pkg.sort_order
                existing.is_active = pkg.is_active
                updated += 1
            continue
        db.add(
            CardPackage(
                store_id=target_id,
                name=pkg.name,
                card_type=pkg.card_type,
                price=pkg.price,
                original_price=pkg.original_price,
                quota_value=pkg.quota_value,
                valid_days=pkg.valid_days,
                allow_multi_use=pkg.allow_multi_use,
                night_start=pkg.night_start,
                night_end=pkg.night_end,
                badge=pkg.badge,
                remark=pkg.remark,
                is_featured=pkg.is_featured,
                sort_order=pkg.sort_order,
                is_active=pkg.is_active,
            )
        )
        added += 1

    log_admin_action(
        db,
        admin,
        "copy_card_packages",
        target_type="store",
        target_id=target_id,
        detail=f"from={store_id}, added={added}, updated={updated}",
    )
    db.commit()
    return ResponseModel(message="套餐已复制", data={"added": added, "updated": updated})
