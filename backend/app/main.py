from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from app.api.admin_role_guard import AdminRoleGuardMiddleware
from app.api.routes import admin_manager
from app.api.routes import admin, admin_market, admin_packages, admin_seat_maps, admin_tools, admin_wrongbook, assistant, ble, card, exchange, home, market, notifications, payment, report, reservation, store, user, wrongbook
from app.core.config import settings
from app.db.session import get_db
from app.services.health import run_health_checks
from app.tasks.scheduler import start_scheduler
from app.api.routes import admin_receipts

UPLOADS_DIR = Path(__file__).resolve().parent.parent / "uploads"


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.core.config import settings
    from app.db.session import SessionLocal
    from app.services.schema_migrate import run_schema_migrations

    settings.validate_for_production()

    db = SessionLocal()
    try:
        run_schema_migrations(db)
    finally:
        db.close()
    start_scheduler()
    try:
        yield
    finally:
        from app.tasks.scheduler import stop_scheduler
        stop_scheduler()


app = FastAPI(
    title=f"{settings.brand_full}预约系统 API",
    description="微信小程序 + 后台管理系统后端",
    version="1.0.2",
    lifespan=lifespan,
)
_cors_origins = settings.cors_origin_list
app.add_middleware(AdminRoleGuardMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    # 通配来源时浏览器禁止携带凭证；本系统用 Bearer Token 鉴权，无需 cookie 凭证
    allow_credentials=_cors_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    logger.warning("validation error %s %s: %s", request.method, request.url.path, exc.errors())
    return JSONResponse(
        status_code=422,
        content={"code": 422, "message": "参数格式有误，请检查后重试", "data": None},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("unhandled exception %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"code": 500, "message": "服务暂时开小差了，请稍后重试", "data": None},
    )

app.include_router(user.router, prefix="/api")
app.include_router(store.router, prefix="/api")
app.include_router(reservation.router, prefix="/api")
app.include_router(ble.router, prefix="/api")
app.include_router(report.router, prefix="/api")
app.include_router(exchange.router, prefix="/api")
app.include_router(card.router, prefix="/api")
app.include_router(payment.router, prefix="/api")
app.include_router(assistant.router, prefix="/api")
app.include_router(home.router, prefix="/api")
app.include_router(market.router, prefix="/api")
app.include_router(wrongbook.router, prefix="/api")
app.include_router(admin.router, prefix="/api")
app.include_router(admin_manager.router, prefix="/api")
app.include_router(admin_packages.router, prefix="/api")
app.include_router(admin_seat_maps.router, prefix="/api")
app.include_router(admin_market.router, prefix="/api")
app.include_router(admin_tools.router, prefix="/api")
app.include_router(admin_wrongbook.router, prefix="/api")
app.include_router(admin_receipts.router, prefix="/api")
app.include_router(notifications.router, prefix="/api")

UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(UPLOADS_DIR)), name="static")


@app.get("/health")
def health(db: Session = Depends(get_db)):
    result = run_health_checks(db)
    return JSONResponse(result, status_code=200 if result["status"] == "ok" else 503)


@app.get("/health/live")
def health_live():
    return {"status": "ok"}
